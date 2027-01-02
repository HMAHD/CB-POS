"""Regression tests for AU13 (#1127) ProformaService invariants.

Covers: R20, T10, G04, C05, C06, C07, C08, OPT-46.
"""

import threading
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import Database
from cbpos.core.models import (
    AuditLog,
    Customer,
    CustomerContact,
    Permission,
    Product,
    Proforma,
    Role,
    Sale,
    Unit,
    User,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.proforma_service import ProformaService

_SEQ = 0


def _next_seq() -> int:
    global _SEQ
    _SEQ += 1
    return _SEQ


def _make_user(db_session, perm_codes: list[str] | None = None) -> User:
    seq = _next_seq()
    role = Role(name=f"PF_Role_{seq}", access_level=5)
    db_session.add(role)
    db_session.flush()
    for code in perm_codes or []:
        perm = db_session.query(Permission).filter_by(code=code).first()
        if not perm:
            perm = Permission(code=code, description=code)
            db_session.add(perm)
            db_session.flush()
        role.permissions.append(perm)
    user = User(username=f"pf_user_{seq}", pin_hash="hash", role=role, is_active=True)
    db_session.add(user)
    db_session.commit()
    return user


def _make_unit(db_session, name: str, abbr: str, decimal_places: int) -> Unit:
    existing = db_session.query(Unit).filter_by(name=name).first()
    if existing:
        return existing
    u = Unit(name=name, abbreviation=abbr, decimal_places=decimal_places, is_active=True)
    db_session.add(u)
    db_session.commit()
    return u


def _make_product(
    db_session,
    price: str = "100.00",
    *,
    is_weighted: bool = False,
    unit: Unit | None = None,
    name_en: str | None = None,
    barcode: str | None = None,
) -> Product:
    seq = _next_seq()
    p = Product(
        barcode=barcode or f"PFBC-{seq}",
        name_en=name_en or f"PF Product {seq}",
        price=Decimal(price),
        cost=Decimal("50.00"),
        stock_qty=Decimal("100.000"),
        is_weighted=is_weighted,
        unit_id=unit.id if unit else None,
        is_active=True,
    )
    db_session.add(p)
    db_session.commit()
    return p


def _make_sale(db_session, user_id: int) -> Sale:
    seq = _next_seq()
    sale = Sale(
        document_number=f"INV-PF-{seq}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=user_id,
    )
    db_session.add(sale)
    db_session.commit()
    return sale


# --- R20: atomic QUOTE-only transition ---


@pytest.mark.parametrize(
    "status",
    [
        DocumentStatus.CONVERTED,
        DocumentStatus.VOID,
        DocumentStatus.EXPIRED,
        DocumentStatus.DRAFT,
        DocumentStatus.COMPLETED,
    ],
)
def test_issue_1127_r20_mark_converted_requires_quote_status(db_session, status):
    user = _make_user(db_session, [Permissions.DOCUMENTS_CONVERT_PROFORMA])
    sale = _make_sale(db_session, user.id)
    pf = Proforma(
        document_number=f"PRO-R20-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=status,
        user_id=user.id,
        expiry_date=date.today() + timedelta(days=5),
    )
    db_session.add(pf)
    db_session.commit()

    assert ProformaService.mark_converted_in_session(db_session, pf.id, sale.id) is False
    db_session.expire_all()
    refreshed = db_session.get(Proforma, pf.id)
    assert refreshed.status == status
    assert refreshed.converted_sale_id is None


def test_issue_1127_r20_two_cashiers_racing_convert_quote_once(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy import event as sa_event
    from sqlalchemy.orm import sessionmaker

    from cbpos.core.models import Base

    db_file = tmp_path / "proforma_race.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False, "timeout": 10})

    @sa_event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _conn_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    with Session() as seed:
        user = _make_user(seed, [Permissions.DOCUMENTS_CONVERT_PROFORMA])
        s1 = _make_sale(seed, user.id)
        s2 = _make_sale(seed, user.id)
        pf = Proforma(
            document_number=f"PRO-RACE-{_next_seq()}",
            date=datetime.now(),
            total_amount=Decimal("100.00"),
            status=DocumentStatus.QUOTE,
            user_id=user.id,
            expiry_date=date.today() + timedelta(days=7),
        )
        seed.add(pf)
        seed.commit()
        pf_id, s1_id, s2_id = pf.id, s1.id, s2.id

    barrier = threading.Barrier(2)
    results: list[tuple[int, bool]] = []
    lock = threading.Lock()

    def worker(sale_id: int) -> None:
        with Session() as sess:
            barrier.wait()
            try:
                ok = ProformaService.mark_converted_in_session(sess, pf_id, sale_id)
                if ok:
                    sess.commit()
                else:
                    sess.rollback()
            except Exception:
                sess.rollback()
                ok = False
        with lock:
            results.append((sale_id, ok))

    t1 = threading.Thread(target=worker, args=(s1_id,))
    t2 = threading.Thread(target=worker, args=(s2_id,))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    winners = [sid for sid, ok in results if ok]
    assert len(winners) == 1, f"Expected exactly 1 winner, got {results}"
    with Session() as verify:
        pf_after = verify.get(Proforma, pf_id)
        assert pf_after.status == DocumentStatus.CONVERTED
        assert pf_after.converted_sale_id == winners[0]
    engine.dispose()


# --- C05: validity_days validation in service ---


@pytest.mark.parametrize("bad_days", [0, -1, 366, 999, None, "", True, "30"])
def test_issue_1127_c05_create_proforma_rejects_invalid_validity_days(db_session, bad_days):
    user = _make_user(db_session, [Permissions.DOCUMENTS_CREATE_PROFORMA])
    prod = _make_product(db_session)
    with pytest.raises(ValueError, match="validity"):
        ProformaService.create_proforma(
            items=[
                {
                    "product_id": prod.id,
                    "product_name": prod.name_en,
                    "quantity": Decimal("1"),
                    "unit_price": prod.price,
                    "discount_type": "NONE",
                    "discount_value": Decimal("0.00"),
                    "line_total": prod.price,
                }
            ],
            validity_days=bad_days,
            acting_user_id=user.id,
        )


@pytest.mark.parametrize("good_days", [1, 365])
def test_issue_1127_c05_create_proforma_accepts_boundary_validity_days(db_session, good_days):
    user = _make_user(db_session, [Permissions.DOCUMENTS_CREATE_PROFORMA])
    prod = _make_product(db_session)
    pf = ProformaService.create_proforma(
        items=[
            {
                "product_id": prod.id,
                "product_name": prod.name_en,
                "quantity": Decimal("1"),
                "unit_price": prod.price,
                "discount_type": "NONE",
                "discount_value": Decimal("0.00"),
                "line_total": prod.price,
            }
        ],
        validity_days=good_days,
        acting_user_id=user.id,
    )
    assert pf is not None
    assert pf.validity_days == good_days
    assert pf.expiry_date == date.today() + timedelta(days=good_days)


# --- C06: expiry check on last valid day vs following day without sweep ---


def test_issue_1127_c06_expiry_checked_at_conversion_and_finalization(db_session):
    user = _make_user(
        db_session,
        [Permissions.DOCUMENTS_CREATE_PROFORMA, Permissions.DOCUMENTS_CONVERT_PROFORMA],
    )
    prod = _make_product(db_session, price="50.00")
    sale = _make_sale(db_session, user.id)

    pf = ProformaService.create_proforma(
        items=[
            {
                "product_id": prod.id,
                "product_name": prod.name_en,
                "quantity": Decimal("1"),
                "unit_price": Decimal("50.00"),
                "discount_type": "NONE",
                "discount_value": Decimal("0.00"),
                "line_total": Decimal("50.00"),
            }
        ],
        validity_days=1,
        acting_user_id=user.id,
    )
    assert pf is not None
    last_valid_day = pf.expiry_date
    following_day = last_valid_day + timedelta(days=1)

    # Last valid day succeeds (status still QUOTE, no sweep called)
    assert ProformaService.convert_to_sale(pf.id, acting_user_id=user.id, today=last_valid_day) is not None
    # Following day refused at conversion AND finalization without expire_overdue()
    assert ProformaService.convert_to_sale(pf.id, acting_user_id=user.id, today=following_day) is None
    assert ProformaService.mark_converted_in_session(db_session, pf.id, sale.id, today=following_day) is False
    # Last valid day succeeds at finalization
    assert ProformaService.mark_converted_in_session(db_session, pf.id, sale.id, today=last_valid_day) is True


# --- C07: single ROUND_HALF_UP policy; sum(lines) == header after reload ---


def test_issue_1127_c07_single_rounding_policy_and_header_reconciliation(db_session):
    user = _make_user(db_session, [Permissions.DOCUMENTS_CREATE_PROFORMA])
    kg = _make_unit(db_session, "PF_KG", "kg", 3)
    prod = _make_product(db_session, price="1.00", unit=kg, is_weighted=True)

    # Three lines of 0.334 * 1.00 = 0.334 -> each rounds to 0.33; header MUST be 0.99 (not 1.00!)
    items = [
        {
            "product_id": prod.id,
            "product_name": prod.name_en,
            "quantity": Decimal("0.334"),
            "unit_price": Decimal("1.00"),
            "discount_type": "NONE",
            "discount_value": Decimal("0.00"),
            # Intentionally tampered/unrounded line_total from caller
            "line_total": Decimal("999.99"),
        }
        for _ in range(3)
    ]
    pf = ProformaService.create_proforma(items=items, acting_user_id=user.id)
    assert pf is not None

    reloaded = ProformaService.get_proforma_details(pf.id)
    assert reloaded is not None
    line_sum = sum((it.line_total for it in reloaded.items), Decimal("0.00"))
    assert line_sum == reloaded.total_amount == Decimal("0.99")
    assert all(it.line_total == Decimal("0.33") for it in reloaded.items)


def test_issue_1127_c07_discounts_use_cart_service_rounding_policy(db_session):
    line_pct = ProformaService.calculate_line_total(
        quantity=Decimal("1.000"),
        unit_price=Decimal("100.05"),
        discount_type="PERCENTAGE",
        discount_value=Decimal("10"),
    )
    # 100.05 * 0.10 = 10.005 -> ROUND_HALF_UP 10.01 -> net 90.04
    assert line_pct["discount_amount"] == Decimal("10.01")
    assert line_pct["line_total"] == Decimal("90.04")

    line_fixed = ProformaService.calculate_line_total(
        quantity=Decimal("2.000"),
        unit_price=Decimal("50.00"),
        discount_type="FIXED",
        discount_value=Decimal("150.00"),
    )
    # Capped at gross (100.00)
    assert line_fixed["discount_amount"] == Decimal("100.00")
    assert line_fixed["line_total"] == Decimal("0.00")


def test_issue_1127_c07_rejects_unknown_discount_type_and_preserves_pct_precision(db_session):
    user = _make_user(db_session, [Permissions.DOCUMENTS_CREATE_PROFORMA])
    prod = _make_product(db_session, price="1000.00")

    with pytest.raises(ValueError, match="Invalid discount_type"):
        ProformaService.calculate_line_total(
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
            discount_type="BOGUS",
            discount_value=Decimal("10"),
        )

    with pytest.raises(ValueError, match="Invalid discount_type"):
        ProformaService.create_proforma(
            items=[
                {
                    "product_id": prod.id,
                    "product_name": prod.name_en,
                    "quantity": Decimal("1"),
                    "unit_price": prod.price,
                    "discount_type": "BOGUS",
                    "discount_value": Decimal("10"),
                }
            ],
            acting_user_id=user.id,
        )

    # 1000.00 * 12.555% = 125.55 (if pre-rounded to 12.56%, it would wrongly be 125.60)
    line_pct = ProformaService.calculate_line_total(
        quantity=Decimal("1"),
        unit_price=Decimal("1000.00"),
        discount_type="PERCENTAGE",
        discount_value=Decimal("12.555"),
    )
    assert line_pct["discount_amount"] == Decimal("125.55")
    assert line_pct["line_total"] == Decimal("874.45")

    pf = ProformaService.create_proforma(
        items=[
            {
                "product_id": prod.id,
                "product_name": prod.name_en,
                "quantity": Decimal("1"),
                "unit_price": Decimal("1000.00"),
                "discount_type": "PERCENTAGE",
                "discount_value": Decimal("12.555"),
            }
        ],
        acting_user_id=user.id,
    )
    assert pf is not None
    reloaded = ProformaService.get_proforma_details(pf.id)
    assert reloaded is not None
    assert reloaded.items[0].line_total == Decimal("874.45")
    assert reloaded.total_amount == Decimal("874.45")


def test_issue_1127_void_proforma_writes_audit_log(db_session):
    user = _make_user(
        db_session,
        [Permissions.DOCUMENTS_CREATE_PROFORMA, Permissions.DOCUMENTS_VOID],
    )
    prod = _make_product(db_session, price="75.00")
    pf = ProformaService.create_proforma(
        items=[
            {
                "product_id": prod.id,
                "product_name": prod.name_en,
                "quantity": Decimal("1"),
                "unit_price": prod.price,
            }
        ],
        acting_user_id=user.id,
    )
    assert pf is not None

    assert ProformaService.void_proforma(pf.id, acting_user_id=user.id) is True
    audit = (
        db_session.query(AuditLog)
        .filter_by(action="VOID_PROFORMA", user_id=user.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None
    assert audit.event_type == "TRANSACTION"
    assert pf.document_number in (audit.details or "")


# --- C08: product & unit precision enforced in service ---


def test_issue_1127_c08_service_enforces_unit_quantity_precision(db_session):
    user = _make_user(db_session, [Permissions.DOCUMENTS_CREATE_PROFORMA])
    pcs = _make_unit(db_session, "PF_PCS", "pcs", 0)
    kg = _make_unit(db_session, "PF_KG2", "kg", 3)
    piece_prod = _make_product(db_session, price="25.00", unit=pcs, is_weighted=False)
    weight_prod = _make_product(db_session, price="400.00", unit=kg, is_weighted=True)

    # Reject fractional qty for whole-piece product
    with pytest.raises(ValueError, match=r"precision|whole|decimal"):
        ProformaService.create_proforma(
            items=[
                {
                    "product_id": piece_prod.id,
                    "product_name": piece_prod.name_en,
                    "quantity": Decimal("1.5"),
                    "unit_price": piece_prod.price,
                }
            ],
            acting_user_id=user.id,
        )

    # Reject >3 decimals for kg product
    with pytest.raises(ValueError, match=r"precision|decimal"):
        ProformaService.create_proforma(
            items=[
                {
                    "product_id": weight_prod.id,
                    "product_name": weight_prod.name_en,
                    "quantity": Decimal("1.2505"),
                    "unit_price": weight_prod.price,
                }
            ],
            acting_user_id=user.id,
        )

    # Accept exact valid precisions
    pf = ProformaService.create_proforma(
        items=[
            {
                "product_id": piece_prod.id,
                "product_name": piece_prod.name_en,
                "quantity": Decimal("2"),
                "unit_price": piece_prod.price,
            },
            {
                "product_id": weight_prod.id,
                "product_name": weight_prod.name_en,
                "quantity": Decimal("1.250"),
                "unit_price": weight_prod.price,
            },
        ],
        acting_user_id=user.id,
    )
    assert pf is not None
    assert pf.total_amount == Decimal("550.00")


# --- G04: preserve quoted discounts/prices, report price diffs, carry authorized actor ---


def test_issue_1127_g04_convert_preserves_terms_diffs_and_actor(db_session):
    creator = _make_user(db_session, [Permissions.DOCUMENTS_CREATE_PROFORMA])
    approver = _make_user(db_session, [Permissions.DOCUMENTS_CONVERT_PROFORMA])
    prod = _make_product(db_session, price="100.00")

    pf = ProformaService.create_proforma(
        items=[
            {
                "product_id": prod.id,
                "product_name": prod.name_en,
                "quantity": Decimal("2"),
                "unit_price": Decimal("100.00"),
                "discount_type": "PERCENTAGE",
                "discount_value": Decimal("10.00"),
            }
        ],
        acting_user_id=creator.id,
    )
    assert pf is not None

    # Change live product price after quote creation
    prod.price = Decimal("125.00")
    db_session.commit()

    diffs = ProformaService.compare_quote_prices(pf.id)
    assert len(diffs) == 1
    assert diffs[0]["product_id"] == prod.id
    assert diffs[0]["quoted_unit_price"] == Decimal("100.00")
    assert diffs[0]["current_unit_price"] == Decimal("125.00")
    assert diffs[0]["price_difference"] == Decimal("25.00")

    cart_data = ProformaService.convert_to_sale(pf.id, acting_user_id=approver.id)
    assert cart_data is not None
    assert cart_data["proforma_id"] == pf.id
    assert cart_data["created_by_user_id"] == creator.id
    assert cart_data["authorized_by_user_id"] == approver.id
    assert cart_data["acting_user_id"] == approver.id
    assert cart_data["preserve_quoted_terms"] is True
    assert len(cart_data["price_differences"]) == 1

    line = cart_data["items"][0]
    assert line["quoted_unit_price"] == Decimal("100.00")
    assert line["current_unit_price"] == Decimal("125.00")
    assert line["price_difference"] == Decimal("25.00")
    assert line["discount_type"] == "PERCENTAGE"
    assert line["discount_value"] == Decimal("10.00")
    assert line["line_total"] == Decimal("180.00")


# --- T10: fail closed when no user is authenticated ---


def test_issue_1127_t10_convert_and_void_fail_closed_without_user(db_session, monkeypatch):
    user = _make_user(
        db_session,
        [Permissions.DOCUMENTS_CREATE_PROFORMA, Permissions.DOCUMENTS_CONVERT_PROFORMA, Permissions.DOCUMENTS_VOID],
    )
    prod = _make_product(db_session)
    pf = ProformaService.create_proforma(
        items=[
            {
                "product_id": prod.id,
                "product_name": prod.name_en,
                "quantity": Decimal("1"),
                "unit_price": prod.price,
            }
        ],
        acting_user_id=user.id,
    )
    monkeypatch.setattr(AuthService, "get_current_user", classmethod(lambda cls: None))

    with pytest.raises(PermissionError):
        ProformaService.convert_to_sale(pf.id)
    with pytest.raises(PermissionError):
        ProformaService.void_proforma(pf.id)


# --- OPT-46: lightweight active customers without loading contacts ---


def test_issue_1127_opt_46_active_customer_choices_skip_contacts(db_session):
    c1 = Customer(name="Amal Perera", phone=f"077{_next_seq():07d}", is_active=True)
    c2 = Customer(name="Amal Perera", phone=f"078{_next_seq():07d}", is_active=True)
    c_inactive = Customer(name="Inactive Co", phone=f"079{_next_seq():07d}", is_active=False)
    db_session.add_all([c1, c2, c_inactive])
    db_session.flush()
    db_session.add(CustomerContact(customer_id=c1.id, name="Contact 1", phone="0110000001"))
    db_session.commit()

    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    engine = Database().engine
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        choices = ProformaService.get_active_customer_choices()
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert not any("customer_contacts" in s for s in statements), f"Unexpected contact query: {statements}"
    ids = {cid for cid, _name in choices}
    assert c1.id in ids
    assert c2.id in ids
    assert c_inactive.id not in ids
    assert len([cid for cid, name in choices if name == "Amal Perera"]) == 2
