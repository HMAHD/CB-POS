"""Regression tests for AU14 Batch 2 services: B08, B10, OPT-42, and limit+1."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import (
    AuditLog,
    Permission,
    Product,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    User,
    Warranty,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.receipt_reprint_service import ReceiptReprintService
from cbpos.core.services.sale_query_service import SaleQueryService

_seq = 0


@pytest.fixture
def auth_user(db_session):
    global _seq
    _seq += 1
    perm = db_session.query(Permission).filter_by(code=Permissions.SALES_REPRINT).first()
    if not perm:
        perm = Permission(code=Permissions.SALES_REPRINT)
        db_session.add(perm)
        db_session.flush()
    role = Role(name=f"B2SvcRole_{_seq}", permissions=[perm])
    user = User(username=f"b2_svc_user_{_seq}", pin_hash=AuthService.hash_pin("1234"), role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.commit()
    return user


@pytest.fixture
def product(db_session):
    global _seq
    _seq += 1
    prod = Product(
        name_en=f"B2 Item {_seq}",
        price=Decimal("100.00"),
        stock_qty=Decimal("50.000"),
        barcode=f"B2BC{_seq:05d}",
    )
    db_session.add(prod)
    db_session.commit()
    return prod


def test_b08_get_refund_states_batches_and_excludes_voided_returns(db_session, auth_user, product):
    """SaleQueryService.get_refund_states runs 1 query and ignores VOID credit notes."""
    now = datetime.now()
    s_none = Sale(
        document_number="INV-B08-NONE",
        date=now,
        total_amount=Decimal("100.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=auth_user.id,
    )
    s_partial = Sale(
        document_number="INV-B08-PART",
        date=now,
        total_amount=Decimal("200.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=auth_user.id,
    )
    s_full = Sale(
        document_number="INV-B08-FULL",
        date=now,
        total_amount=Decimal("100.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=auth_user.id,
    )
    s_void_cn_only = Sale(
        document_number="INV-B08-VOIDCN",
        date=now,
        total_amount=Decimal("100.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=auth_user.id,
    )
    db_session.add_all([s_none, s_partial, s_full, s_void_cn_only])
    db_session.flush()

    db_session.add_all(
        [
            SaleItem(
                sale_id=s_none.id,
                product_id=product.id,
                qty=Decimal("1.000"),
                refunded_qty=Decimal("0.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("100.00"),
            ),
            SaleItem(
                sale_id=s_partial.id,
                product_id=product.id,
                qty=Decimal("2.000"),
                refunded_qty=Decimal("1.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("200.00"),
            ),
            SaleItem(
                sale_id=s_full.id,
                product_id=product.id,
                qty=Decimal("1.000"),
                refunded_qty=Decimal("1.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("100.00"),
            ),
            SaleItem(
                sale_id=s_void_cn_only.id,
                product_id=product.id,
                qty=Decimal("1.000"),
                refunded_qty=Decimal("0.000"),
                unit_price=Decimal("100.00"),
                original_price=Decimal("100.00"),
                subtotal=Decimal("100.00"),
            ),
            # Voided credit note must NOT mark the original sale as FULL refunded
            Sale(
                document_number="CN-B08-VOID",
                date=now,
                total_amount=Decimal("-100.00"),
                payment_method="REFUND",
                status="VOID",
                user_id=auth_user.id,
                refund_of_sale_id=s_void_cn_only.id,
            ),
        ]
    )
    db_session.commit()

    sale_ids = [s_none.id, s_partial.id, s_full.id, s_void_cn_only.id]
    statements: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _count)
    try:
        states = SaleQueryService.get_refund_states(sale_ids)
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    assert len(statements) == 1
    assert states[sale_ids[0]] == "NONE"
    assert states[sale_ids[1]] == "PARTIAL"
    assert states[sale_ids[2]] == "FULL"
    assert states[sale_ids[3]] == "NONE"


def test_b08_resolve_display_status_shared_mapping():
    """Shared display status mapping handles VOID (incl. voided CN), refund doc, FULL, PARTIAL, COMPLETED."""
    from types import SimpleNamespace

    # Voided return document stays VOID (danger), never REFUNDED (warning)
    void_cn = SimpleNamespace(status="VOID", payment_method="REFUND", refund_of_sale_id=1, document_number="CN-1")
    assert SaleQueryService.resolve_display_status(void_cn, "NONE") == ("sale_history.status_void", "danger")

    # Active CN document detected by prefix even without payment_method == REFUND
    cn_prefix = SimpleNamespace(
        status="COMPLETED", payment_method="CASH", refund_of_sale_id=None, document_number="CN-2"
    )
    assert SaleQueryService.resolve_display_status(cn_prefix, "NONE") == ("sale_history.status_refunded", "warning")

    normal = SimpleNamespace(status="COMPLETED", payment_method="CASH", refund_of_sale_id=None, document_number="INV-1")
    assert SaleQueryService.resolve_display_status(normal, "FULL") == ("history.pill_refunded", "info")
    assert SaleQueryService.resolve_display_status(normal, "PARTIAL") == ("history.pill_part_refunded", "info")
    assert SaleQueryService.resolve_display_status(normal, "NONE") == ("sale_history.status_completed", "success")

    other = SimpleNamespace(status="ON_HOLD", payment_method="CASH", refund_of_sale_id=None, document_number="INV-2")
    assert SaleQueryService.resolve_display_status(other, "NONE") == ("ON_HOLD", "neutral")


def test_b10_reprint_logs_requested_and_outcome_separately(db_session, auth_user):
    """REPRINT_RECEIPT labels the request as requested/queued; outcomes write separate audit rows."""
    sale = Sale(
        document_number="INV-B10-001",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=auth_user.id,
    )
    db_session.add(sale)
    db_session.commit()

    ReceiptReprintService.reprint(sale.id, user_id=auth_user.id)

    req_log = db_session.query(AuditLog).filter_by(action="REPRINT_RECEIPT").order_by(AuditLog.id.desc()).first()
    assert req_log is not None
    assert "requested" in req_log.details.lower()
    assert "reprinted receipt" not in req_log.details.lower()
    assert "INV-B10-001" in req_log.details

    ReceiptReprintService.record_print_outcome(
        sale_id=sale.id,
        document_number="INV-B10-001",
        outcome="REJECTED",
        user_id=auth_user.id,
        error="printer queue full",
    )
    ReceiptReprintService.record_print_outcome(
        sale_id=sale.id,
        document_number="INV-B10-001",
        outcome="FAILED",
        user_id=auth_user.id,
        error="paper jam",
        job_id="job-fail",
    )
    ReceiptReprintService.record_print_outcome(
        sale_id=sale.id,
        document_number="INV-B10-001",
        outcome="COMPLETED",
        user_id=auth_user.id,
        job_id="job-ok",
    )

    outcomes = db_session.query(AuditLog).filter_by(action="REPRINT_RECEIPT_OUTCOME").order_by(AuditLog.id.asc()).all()
    assert len(outcomes) == 3
    assert "rejected" in outcomes[0].details.lower()
    assert "printer queue full" in outcomes[0].details
    assert "failed" in outcomes[1].details.lower()
    assert "paper jam" in outcomes[1].details
    assert "job-fail" in outcomes[1].details
    assert "completed" in outcomes[2].details.lower()
    assert "job-ok" in outcomes[2].details

    # REPRINT_RECEIPT count stays exactly 1
    assert (
        db_session.query(AuditLog)
        .filter_by(action="REPRINT_RECEIPT")
        .filter(AuditLog.details.contains("INV-B10-001"))
        .count()
        == 1
    )

    with pytest.raises(ValueError, match="invalid_reprint_outcome"):
        ReceiptReprintService.record_print_outcome(
            sale_id=sale.id,
            document_number="INV-B10-001",
            outcome="MAYBE",
            user_id=auth_user.id,
        )


def test_opt_42_sales_history_uses_selectinload_without_cartesian_product(db_session, auth_user, product):
    """8 items x 2 payments x 8 warranties loads exact counts via batched queries, not 128 joined rows."""
    now = datetime.now()
    sale = Sale(
        document_number="INV-OPT42-001",
        date=now,
        total_amount=Decimal("800.00"),
        payment_method="MIXED",
        status="COMPLETED",
        user_id=auth_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    items = []
    for _i in range(8):
        it = SaleItem(
            sale_id=sale.id,
            product_id=product.id,
            qty=Decimal("1.000"),
            unit_price=Decimal("100.00"),
            original_price=Decimal("100.00"),
            subtotal=Decimal("100.00"),
        )
        db_session.add(it)
        items.append(it)
    db_session.flush()

    db_session.add_all(
        [
            SalePayment(sale_id=sale.id, payment_method="Cash", amount=Decimal("500.00")),
            SalePayment(sale_id=sale.id, payment_method="Card", amount=Decimal("300.00")),
        ]
    )
    for idx, it in enumerate(items, start=1):
        db_session.add(
            Warranty(
                code=f"WAR-OPT42-{idx:02d}",
                unit_index=idx,
                sale_id=sale.id,
                sale_item_id=it.id,
                product_id=product.id,
                warranty_type="SHOP",
                duration=12,
                duration_unit="MONTHS",
                remedy="REPAIR_ONLY",
                start_date=date(2026, 1, 1),
                end_date=date(2027, 1, 1),
                status="ACTIVE",
            )
        )
    db_session.commit()

    # Record SELECT statements fetched by SQLAlchemy's SQL execution
    sale_id = sale.id
    product_name = product.name_en
    username = auth_user.username
    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        results = SaleQueryService.get_sales_history(now - timedelta(days=1), now + timedelta(days=1), limit=10)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    matched = [s for s in results if s.id == sale_id]
    assert len(matched) == 1
    detached = matched[0]

    # Exact counts with no duplication and safe detachment
    assert len(detached.items) == 8
    assert all(it.product.name_en == product_name for it in detached.items)
    assert sorted(p.amount for p in detached.payments) == [Decimal("300.00"), Decimal("500.00")]
    assert len(detached.warranties) == 8
    assert detached.user.username == username

    # Main sales query must NOT outer-join independent collections together
    main_sql = statements[0].lower()
    assert "join sale_items" not in main_sql
    assert "join sale_payments" not in main_sql
    assert "join warranties" not in main_sql
    # Batched selectinloads: items, warranties, payments (+ model-level SaleItem.warranties selectin)
    assert len(statements) == 5
