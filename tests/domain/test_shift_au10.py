"""Regression and performance tests for AU10 (#1124) — ShiftService.

Covers:
- X01: preserve NULL actual_cash on force-close (distinct from explicit 0.00)
- X02: detect expected-cash changes at commit under lock (cash-in / payout between preview & close)
- C16: validate positive amounts, recognized movement types, and trimmed reasons before insert
- OPT-13: single finer-grained grouping for sales_by_method and kind totals (including legacy names)
- OPT-14: SQL GROUP BY for cash movements (preserving end_time cutoff and both payout codes)
- OPT-15: combined completed count and VAT/SSCL aggregate (voids kept separate)
- OPT-33: batched visible shift summaries (query count comparison for 1, 5, 50 rows; legacy terminal matching)
"""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind, ShiftStatus
from cbpos.core.database import Database
from cbpos.core.models import CashMovement, Permission, Role, Sale, SalePayment, Shift, User
from cbpos.core.services.shift_service import ShiftService

_counter = 0


def _next() -> int:
    global _counter
    _counter += 1
    return _counter


@pytest.fixture
def cashier(db_session):
    n = _next()
    role = Role(name=f"AU10CashierRole_{n}")
    user = User(username=f"au10_cashier_{n}", pin_hash="hash", role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.flush()
    return user


@pytest.fixture
def manager(db_session):
    n = _next()
    perm = db_session.query(Permission).filter_by(code=Permissions.SHIFT_FORCE_CLOSE).first()
    if not perm:
        perm = Permission(code=Permissions.SHIFT_FORCE_CLOSE, description="Force Close", group="Cash")
        db_session.add(perm)
        db_session.flush()
    role = Role(name=f"AU10ManagerRole_{n}", permissions=[perm])
    user = User(username=f"au10_manager_{n}", pin_hash="hash", role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def _count_selects(fn):
    """Run ``fn()`` while counting SQL SELECT statements on the active engine."""
    engine = Database().engine
    queries: list[str] = []

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)
    return result, len(queries), queries


def _add_sale(
    db_session,
    *,
    user_id: int,
    terminal_id: str,
    shift_id: int | None,
    payments: list[tuple[str, str, Decimal]],
    total: Decimal,
    vat: Decimal = Decimal("0.00"),
    sscl: Decimal = Decimal("0.00"),
    status: str = DocumentStatus.COMPLETED,
    date: datetime | None = None,
) -> Sale:
    n = _next()
    sale = Sale(
        document_number=f"AU10-INV-{n}",
        date=date or datetime.now(),
        total_amount=total,
        tax_vat=vat,
        tax_sscl=sscl,
        status=status,
        payment_method=payments[0][0] if payments else "Cash",
        user_id=user_id,
        terminal_id=terminal_id,
        shift_id=shift_id,
    )
    db_session.add(sale)
    db_session.flush()
    for method_name, method_kind, amount in payments:
        db_session.add(
            SalePayment(
                sale_id=sale.id,
                payment_method=method_name,
                method_kind=method_kind,
                amount=amount,
            )
        )
    db_session.flush()
    return sale


# ── X01: preserve NULL actual_cash vs explicit 0.00 ─────────────────────


@pytest.mark.domain
def test_x01_force_close_preserves_null_actual_cash_distinct_from_zero(db_session, cashier, manager):
    svc = ShiftService()
    s_null = svc.start_shift(cashier.id, Decimal("750.00"), terminal_id="TERM-X01-A")
    s_zero = svc.start_shift(cashier.id, Decimal("750.00"), terminal_id="TERM-X01-B")

    closed_null = svc.force_close_shift(
        s_null.id, counted_cash=None, reason="Drawer locked", closed_by_user_id=manager.id
    )
    closed_zero = svc.force_close_shift(
        s_zero.id, counted_cash=Decimal("0.00"), reason="Empty drawer", closed_by_user_id=manager.id
    )

    db_session.expire_all()
    row_null = db_session.get(Shift, closed_null.id)
    row_zero = db_session.get(Shift, closed_zero.id)

    assert row_null.actual_cash is None
    assert row_null.expected_cash == Decimal("750.00")
    assert row_zero.actual_cash == Decimal("0.00")
    assert row_zero.expected_cash == Decimal("750.00")


# ── X02: detect expected-cash change at commit ──────────────────────────


@pytest.mark.domain
def test_x02_close_shift_rejects_stale_expected_cash_on_cash_in(db_session, cashier):
    from cbpos.core.services.shift_service import ShiftExpectedCashChangedError

    svc = ShiftService()
    shift = svc.start_shift(cashier.id, Decimal("100.00"), terminal_id="TERM-X02-IN")
    preview = svc.get_shift_summary(shift.id)
    assert preview["expected_cash"] == Decimal("100.00")

    # Intervening cash-in between review and commit
    svc.record_cash_movement(shift.id, "IN", Decimal("25.00"), "Extra coins", cashier.id)

    with pytest.raises(ShiftExpectedCashChangedError) as exc_info:
        svc.close_shift(
            shift.id,
            counted_cash=Decimal("100.00"),
            notes="",
            reason_category=None,
            expected_cash=preview["expected_cash"],
        )

    assert exc_info.value.expected_cash == Decimal("100.00")
    assert exc_info.value.actual_expected_cash == Decimal("125.00")
    assert exc_info.value.summary["expected_cash"] == Decimal("125.00")

    db_session.expire_all()
    reloaded = db_session.get(Shift, shift.id)
    assert reloaded.status == ShiftStatus.OPEN
    assert reloaded.end_time is None
    assert reloaded.actual_cash is None

    # Confirming with the refreshed expected cash and reason closes cleanly
    closed = svc.close_shift(
        shift.id,
        counted_cash=Decimal("100.00"),
        notes="Short 25 after late cash-in",
        reason_category="MISCOUNTED",
        expected_cash=exc_info.value.actual_expected_cash,
    )
    assert closed["expected_cash"] == Decimal("125.00")
    assert closed["variance"] == Decimal("-25.00")


@pytest.mark.domain
def test_x02_close_shift_rejects_stale_expected_cash_on_payout(db_session, cashier):
    from cbpos.core.services.shift_service import ShiftExpectedCashChangedError

    svc = ShiftService()
    shift = svc.start_shift(cashier.id, Decimal("200.00"), terminal_id="TERM-X02-OUT")
    preview = svc.get_shift_summary(shift.id)

    # Intervening payout between review and commit
    svc.record_cash_movement(shift.id, "PAYOUT", Decimal("40.00"), "Vendor milk", cashier.id)

    with pytest.raises(ShiftExpectedCashChangedError) as exc_info:
        svc.close_shift(
            shift.id,
            counted_cash=Decimal("200.00"),
            notes="",
            expected_cash=preview["expected_cash"],
        )

    assert exc_info.value.actual_expected_cash == Decimal("160.00")
    db_session.expire_all()
    assert db_session.get(Shift, shift.id).status == ShiftStatus.OPEN


# ── C16: cash movement validation ───────────────────────────────────────


@pytest.mark.domain
@pytest.mark.parametrize(
    "movement_type, amount, reason",
    [
        ("OUT", Decimal("-10.00"), "Negative out"),
        ("IN", Decimal("0.00"), "Zero in"),
        ("IN", Decimal("-0.01"), "Negative in"),
        ("OUT", Decimal("0.001"), "Rounds to zero"),
        ("OUT", Decimal("NaN"), "NaN amount"),
        ("OUT", Decimal("Infinity"), "Inf amount"),
        ("OTHER", Decimal("25.00"), "Unknown type"),
        ("", Decimal("10.00"), "Empty type"),
        ("IN", Decimal("10.00"), ""),
        ("IN", Decimal("10.00"), "   "),
        ("PAYOUT", Decimal("10.00"), "\t\n"),
    ],
)
def test_c16_record_cash_movement_rejects_invalid_inputs_without_side_effects(
    db_session, cashier, movement_type, amount, reason
):
    svc = ShiftService()
    shift = svc.start_shift(cashier.id, Decimal("100.00"), terminal_id=f"TERM-C16-{_next()}")

    with pytest.raises(ValueError):
        svc.record_cash_movement(shift.id, movement_type, amount, reason, cashier.id)

    assert db_session.query(CashMovement).filter_by(shift_id=shift.id).count() == 0
    summary = svc.get_shift_summary(shift.id)
    assert summary["expected_cash"] == Decimal("100.00")
    assert summary["cash_in"] == Decimal("0.00")
    assert summary["cash_out"] == Decimal("0.00")


@pytest.mark.domain
def test_c16_record_cash_movement_trims_reason_and_normalizes_type(db_session, cashier):
    svc = ShiftService()
    shift = svc.start_shift(cashier.id, Decimal("100.00"), terminal_id="TERM-C16-OK")

    m = svc.record_cash_movement(shift.id, " payout ", Decimal("15.50"), "  Courier fee  ", cashier.id)
    assert m.type == "PAYOUT"
    assert m.reason == "Courier fee"
    assert m.amount == Decimal("15.50")

    summary = svc.get_shift_summary(shift.id)
    assert summary["cash_out"] == Decimal("15.50")
    assert summary["expected_cash"] == Decimal("84.50")


# ── OPT-13, OPT-14, OPT-15: single shift summary parity & query count ───


@pytest.mark.domain
def test_opt_13_14_15_summary_parity_and_select_count(db_session, cashier):
    svc = ShiftService()
    shift = svc.start_shift(cashier.id, Decimal("500.00"), terminal_id="TERM-OPT-1")

    # Sales across explicit kinds, legacy OTHER/NULL name inference, and void sale
    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id="TERM-OPT-1",
        shift_id=shift.id,
        payments=[
            ("Cash", PaymentMethodKind.CASH, Decimal("100.00")),
            ("Card", PaymentMethodKind.CARD, Decimal("200.00")),
        ],
        total=Decimal("300.00"),
        vat=Decimal("36.00"),
        sscl=Decimal("7.50"),
    )
    # Legacy row with OTHER kind & name "CASH" -> inferred CASH
    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id="TERM-OPT-1",
        shift_id=shift.id,
        payments=[("CASH", PaymentMethodKind.OTHER, Decimal("50.00"))],
        total=Decimal("50.00"),
        vat=Decimal("6.00"),
        sscl=Decimal("1.25"),
    )
    # Void sale must stay separate
    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id="TERM-OPT-1",
        shift_id=shift.id,
        payments=[("Cash", PaymentMethodKind.CASH, Decimal("999.00"))],
        total=Decimal("999.00"),
        vat=Decimal("99.00"),
        sscl=Decimal("19.00"),
        status=DocumentStatus.VOID,
    )
    # Movements covering IN, DROP, PAYOUT, OUT + one after cutoff (for closed shift check)
    t0 = datetime.now()
    db_session.add_all(
        [
            CashMovement(
                shift_id=shift.id, user_id=cashier.id, type="IN", amount=Decimal("80.00"), reason="in", timestamp=t0
            ),
            CashMovement(
                shift_id=shift.id, user_id=cashier.id, type="DROP", amount=Decimal("30.00"), reason="drop", timestamp=t0
            ),
            CashMovement(
                shift_id=shift.id,
                user_id=cashier.id,
                type="PAYOUT",
                amount=Decimal("20.00"),
                reason="pay1",
                timestamp=t0,
            ),
            CashMovement(
                shift_id=shift.id, user_id=cashier.id, type="OUT", amount=Decimal("10.00"), reason="pay2", timestamp=t0
            ),
            CashMovement(
                shift_id=shift.id,
                user_id=cashier.id,
                type="IN",
                amount=Decimal("5000.00"),
                reason="after close",
                timestamp=t0 + timedelta(hours=1),
            ),
        ]
    )
    shift.end_time = t0 + timedelta(minutes=5)
    shift_id = shift.id
    db_session.commit()

    summary, select_count, _ = _count_selects(lambda: svc.get_shift_summary(shift_id))

    assert summary["sales_by_method"] == {
        "Cash": Decimal("100.00"),
        "Card": Decimal("200.00"),
        "CASH": Decimal("50.00"),
    }
    assert summary["cash_sales"] == Decimal("150.00")
    assert summary["card_sales"] == Decimal("200.00")
    assert summary["total_sales"] == Decimal("350.00")
    assert summary["cash_in"] == Decimal("80.00")
    assert summary["cash_out"] == Decimal("60.00")
    assert summary["expected_cash"] == Decimal("670.00")  # 500 + 150 + 80 - 30 - 20 - 10
    assert summary["txn_count"] == 2
    assert summary["total_vat"] == Decimal("42.00")
    assert summary["total_sscl"] == Decimal("8.75")
    assert summary["void_count"] == 1
    assert summary["void_value"] == Decimal("999.00")

    # Optimized: Shift+User (1) + payments grouped (1) + moves grouped (1) + completed+tax (1) + void (1) = 5 SELECTs
    assert select_count <= 5, f"Expected <= 5 SELECTs for get_shift_summary, got {select_count}"


# ── OPT-33: batched shift summaries with legacy terminal matching ───────


@pytest.mark.domain
def test_opt_33_batched_summaries_constant_queries_and_legacy_matching(db_session, cashier):
    svc = ShiftService()

    # Empty input makes zero queries
    empty_res, empty_cnt, _ = _count_selects(lambda: svc.get_shift_summaries([]))
    assert empty_res == {}
    assert empty_cnt == 0

    now = datetime.now()
    shifts = []
    for i in range(50):
        s = Shift(
            user_id=cashier.id,
            terminal_id=f"TERM-BATCH-{i:02d}",
            start_time=now - timedelta(hours=2),
            starting_cash=Decimal("100.00") + Decimal(i),
            status=ShiftStatus.OPEN,
        )
        db_session.add(s)
        shifts.append(s)
    db_session.flush()

    # Give shift 0 a stamped sale and shift 1 a legacy (shift_id=None) sale
    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id=shifts[0].terminal_id,
        shift_id=shifts[0].id,
        payments=[("Cash", PaymentMethodKind.CASH, Decimal("50.00"))],
        total=Decimal("50.00"),
        date=now - timedelta(minutes=30),
    )
    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id=shifts[1].terminal_id,
        shift_id=None,
        payments=[("Cash", PaymentMethodKind.CASH, Decimal("75.00"))],
        total=Decimal("75.00"),
        date=now - timedelta(minutes=20),
    )
    # Legacy sale on TERM-BATCH-01 BEFORE shift 1 started -> must NOT match
    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id=shifts[1].terminal_id,
        shift_id=None,
        payments=[("Cash", PaymentMethodKind.CASH, Decimal("999.00"))],
        total=Decimal("999.00"),
        date=now - timedelta(hours=5),
    )
    shift_ids = [s.id for s in shifts]
    db_session.commit()

    res_1, cnt_1, _ = _count_selects(lambda: svc.get_shift_summaries(shift_ids[:1]))
    res_5, cnt_5, _ = _count_selects(lambda: svc.get_shift_summaries(shift_ids[:5]))
    res_50, cnt_50, _ = _count_selects(lambda: svc.get_shift_summaries(shift_ids))

    assert res_1[shift_ids[0]]["expected_cash"] == Decimal("150.00")
    assert res_5[shift_ids[1]]["expected_cash"] == Decimal("176.00")
    assert res_50[shift_ids[0]]["cash_sales"] == Decimal("50.00")
    assert res_50[shift_ids[0]]["expected_cash"] == Decimal("150.00")
    assert res_50[shift_ids[1]]["cash_sales"] == Decimal("75.00")
    assert res_50[shift_ids[1]]["expected_cash"] == Decimal("176.00")
    assert res_50[shift_ids[2]]["cash_sales"] == Decimal("0.00")
    assert res_50[shift_ids[2]]["expected_cash"] == Decimal("102.00")

    # Constant query count independent of N
    assert cnt_1 == cnt_5 == cnt_50, f"Query counts scaled with N: 1->{cnt_1}, 5->{cnt_5}, 50->{cnt_50}"
    assert cnt_50 <= 8


# ── Review #2: OPT-33 parity for terminal_id=None shifts ────────────────


@pytest.mark.domain
def test_opt_33_batched_summaries_matches_null_terminal_legacy_sales(db_session, cashier):
    svc = ShiftService()
    now = datetime.now()
    shift_null = Shift(
        user_id=cashier.id,
        terminal_id=None,
        start_time=now - timedelta(hours=2),
        starting_cash=Decimal("100.00"),
        status=ShiftStatus.OPEN,
    )
    shift_term = Shift(
        user_id=cashier.id,
        terminal_id="TERM-NONNULL",
        start_time=now - timedelta(hours=2),
        starting_cash=Decimal("50.00"),
        status=ShiftStatus.OPEN,
    )
    db_session.add_all([shift_null, shift_term])
    db_session.flush()

    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id=None,
        shift_id=None,
        payments=[("Cash", PaymentMethodKind.CASH, Decimal("45.00"))],
        total=Decimal("45.00"),
        date=now - timedelta(minutes=30),
    )
    _add_sale(
        db_session,
        user_id=cashier.id,
        terminal_id="TERM-NONNULL",
        shift_id=None,
        payments=[("Cash", PaymentMethodKind.CASH, Decimal("20.00"))],
        total=Decimal("20.00"),
        date=now - timedelta(minutes=25),
    )
    db_session.commit()

    single_null = svc.get_shift_summary(shift_null.id)
    single_term = svc.get_shift_summary(shift_term.id)
    batched = svc.get_shift_summaries([shift_null.id, shift_term.id])

    assert batched[shift_null.id]["cash_sales"] == single_null["cash_sales"] == Decimal("45.00")
    assert batched[shift_null.id]["expected_cash"] == single_null["expected_cash"] == Decimal("145.00")
    assert batched[shift_term.id]["cash_sales"] == single_term["cash_sales"] == Decimal("20.00")
    assert batched[shift_term.id]["expected_cash"] == single_term["expected_cash"] == Decimal("70.00")


# ── Review #3 & #7: strict decimal validation & ASCII regex ─────────────


@pytest.mark.domain
@pytest.mark.parametrize("raw", ["\u0661\u0662\u0663", "\u0967\u0968\u0969", "\uff11\uff10\uff10", "100.\u0661"])
def test_parse_currency_amount_rejects_non_ascii_digits(raw):
    from cbpos.core.services.shift_service import parse_currency_amount

    with pytest.raises(ValueError, match="Invalid currency amount"):
        parse_currency_amount(raw)


@pytest.mark.domain
@pytest.mark.parametrize("bad_val", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_shift_close_rejects_nonfinite_before_rounding(db_session, cashier, manager, bad_val):
    svc = ShiftService()
    shift = svc.start_shift(cashier.id, Decimal("100.00"), terminal_id=f"TERM-VAL-{_next()}")

    with pytest.raises(ValueError, match="finite"):
        svc.close_shift(shift.id, counted_cash=bad_val)

    with pytest.raises(ValueError, match="finite"):
        svc.close_shift(shift.id, counted_cash=Decimal("100.00"), expected_cash=bad_val)

    with pytest.raises(ValueError, match="finite"):
        svc.force_close_shift(shift.id, counted_cash=bad_val, reason="Test", closed_by_user_id=manager.id)


@pytest.mark.domain
@pytest.mark.parametrize("neg_val", [Decimal("-0.01"), Decimal("-0.001")])
def test_shift_close_rejects_negative_counted_but_allows_negative_expected(db_session, cashier, manager, neg_val):
    svc = ShiftService()
    shift = svc.start_shift(cashier.id, Decimal("100.00"), terminal_id=f"TERM-NEG-{_next()}")

    with pytest.raises(ValueError, match="negative"):
        svc.close_shift(shift.id, counted_cash=neg_val)

    with pytest.raises(ValueError, match="negative"):
        svc.force_close_shift(shift.id, counted_cash=neg_val, reason="Test", closed_by_user_id=manager.id)

    # Payout exceeding starting float legitimately yields negative expected_cash.
    svc.record_cash_movement(shift.id, "PAYOUT", Decimal("150.00"), "Vendor payout", cashier.id)
    closed = svc.close_shift(shift.id, counted_cash=Decimal("0.00"), expected_cash=Decimal("-50.00"))
    assert closed["expected_cash"] == Decimal("-50.00")
    assert closed["variance"] == Decimal("50.00")


# ── Spec #4: PG FOR UPDATE compiled SQL check (no outer join) ───────────


@pytest.mark.domain
def test_shift_lock_queries_emit_pg_for_update_without_outer_join(db_session, cashier, manager):
    from unittest.mock import patch

    from sqlalchemy.dialects import postgresql

    from cbpos.core.models import PaymentMethod, Product
    from cbpos.core.services.auth_service import AuthService
    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.transaction_service import TransactionService

    pg_dialect = postgresql.dialect()
    svc = ShiftService()
    s1 = svc.start_shift(cashier.id, Decimal("100.00"), terminal_id="TERM-PG-CHECK-1")
    s2 = svc.start_shift(cashier.id, Decimal("100.00"), terminal_id="TERM-PG-CHECK-2")

    captured: list[tuple[str, str]] = []
    real_get = db_session.get
    real_scalars = db_session.scalars

    def spy_get(entity, ident, **kwargs):
        if entity is Shift and kwargs.get("with_for_update"):
            opts = kwargs.get("options") or []
            assert not opts, f"Unexpected eager-load options on locked Shift get: {opts}"
            captured.append(("get_shift_locked", "FOR UPDATE"))
        return real_get(entity, ident, **kwargs)

    def spy_scalars(statement, *args, **kwargs):
        sql = str(statement.compile(dialect=pg_dialect))
        if "FROM shifts" in sql and "FOR UPDATE" in sql:
            captured.append(("scalars_shift", sql))
        return real_scalars(statement, *args, **kwargs)

    with (
        patch.object(db_session, "get", side_effect=spy_get),
        patch.object(db_session, "scalars", side_effect=spy_scalars),
    ):
        svc.record_cash_movement(s1.id, "IN", Decimal("10.00"), "Float topup", cashier.id)
        svc.close_shift(s1.id, counted_cash=Decimal("110.00"))
        svc.force_close_shift(s2.id, counted_cash=None, reason="Orphan", closed_by_user_id=manager.id)

        s3 = svc.start_shift(cashier.id, Decimal("50.00"), terminal_id="TERM-01")
        if not db_session.query(PaymentMethod).filter_by(name="Cash").first():
            db_session.add(PaymentMethod(name="Cash", kind=PaymentMethodKind.CASH, is_cash=True, is_builtin=True))
            db_session.flush()
        prod = Product(
            name_en="Lock Test Item", price=Decimal("25.00"), stock_qty=Decimal("10.000"), barcode="pg-lock-1"
        )
        db_session.add(prod)
        db_session.commit()
        cart = CartService()
        cart.add_item(prod, qty=Decimal("1"))
        with patch.object(AuthService, "get_current_user", return_value=cashier):
            sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("25.00")}])
        assert sale.shift_id == s3.id

    get_locks = [c for c in captured if c[0] == "get_shift_locked"]
    scalar_locks = [c for c in captured if c[0] == "scalars_shift"]
    assert len(get_locks) == 3  # record_cash_movement, close_shift, force_close_shift
    assert len(scalar_locks) >= 1  # sale posting shift lookup
    for _, sql in scalar_locks:
        assert "LEFT OUTER JOIN" not in sql


# ── Standards #2: SQLite Alembic migration test for is_builtin ──────────


@pytest.mark.domain
def test_payment_method_is_builtin_migration_sqlite(tmp_path):
    """Migration e9f0a1b2c3d4 upgrades from d8e9f0a1b2c3, backfills built-ins, downgrades, and re-upgrades."""
    from alembic.config import Config as AlembicConfig
    from sqlalchemy import create_engine, inspect, text

    from alembic import command
    from cbpos.config import Config
    from cbpos.core.database import Base

    db_path = tmp_path / "test_pm_builtin.db"
    uri = f"sqlite:///{db_path}"
    cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", uri)
    cfg.attributes["configure_logger"] = False

    engine = create_engine(uri)
    try:
        Base.metadata.create_all(engine)
        command.stamp(cfg, "head")
        command.downgrade(cfg, "d8e9f0a1b2c3")
        cols = {c["name"] for c in inspect(engine).get_columns("payment_methods")}
        assert "is_builtin" not in cols

        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO payment_methods (id, name, kind, is_cash, open_drawer, is_active, last_modified) "
                    "VALUES (2, 'Renamed Builtin', 'CARD', 0, 0, 1, '2026-01-01 00:00:00'), "
                    "(20, 'Card', 'CARD', 0, 0, 1, '2026-01-01 00:00:00'), "
                    "(21, 'Custom Wallet', 'OTHER', 0, 0, 1, '2026-01-01 00:00:00')"
                )
            )

        command.upgrade(cfg, "head")
        cols = {c["name"] for c in inspect(engine).get_columns("payment_methods")}
        assert "is_builtin" in cols

        with engine.connect() as conn:
            rows = dict(conn.execute(text("SELECT id, is_builtin FROM payment_methods")).all())
        assert bool(rows[2]) is True
        assert bool(rows[20]) is True
        assert bool(rows[21]) is False

        command.downgrade(cfg, "d8e9f0a1b2c3")
        assert "is_builtin" not in {c["name"] for c in inspect(engine).get_columns("payment_methods")}
        command.upgrade(cfg, "head")
        assert "is_builtin" in {c["name"] for c in inspect(engine).get_columns("payment_methods")}
    finally:
        engine.dispose()
