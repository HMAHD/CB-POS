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
