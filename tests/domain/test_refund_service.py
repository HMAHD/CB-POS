"""
Domain tests for RefundService (#812).

Partial / item-level refunds and returns, proportional tax & tender allocation,
remainder rule over a series of partial refunds, permissions and audit trail.
"""

import sqlite3
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text

from alembic import command
from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind
from cbpos.core.database import Base
from cbpos.core.models import (
    AuditLog,
    Customer,
    Permission,
    Product,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    StockMovement,
    User,
)
from cbpos.core.services.refund_service import (
    RefundLineRequest,
    RefundService,
)

_counter = 0


def _get_or_create_permission(db_session, code, group="Sales"):
    p = db_session.query(Permission).filter_by(code=code).first()
    if not p:
        p = Permission(code=code, group=group)
        db_session.add(p)
        db_session.flush()
    return p


@pytest.fixture
def refund_user(db_session):
    """User with sales.refund and sales.refund_override_tender permissions."""
    global _counter
    _counter += 1
    p1 = _get_or_create_permission(db_session, Permissions.SALES_REFUND, group="Sales")
    p2 = _get_or_create_permission(db_session, Permissions.SALES_REFUND_OVERRIDE_TENDER, group="Sales")
    role = Role(name=f"RefundRole_{_counter}", permissions=[p1, p2])
    user = User(username=f"refund_user_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


@pytest.fixture
def non_manager_user(db_session):
    """User with only sales.refund (no override)."""
    global _counter
    _counter += 1
    p1 = _get_or_create_permission(db_session, Permissions.SALES_REFUND, group="Sales")
    role = Role(name=f"CashierRole_{_counter}", permissions=[p1])
    user = User(username=f"cashier_user_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def _create_product(db_session, name="Item", price=100.0, stock=10.0, is_weighted=False, is_service=False):
    global _counter
    _counter += 1
    p = Product(
        name_en=f"{name}_{_counter}",
        price=price,
        stock_qty=stock,
        barcode=f"BC{_counter:05d}",
        is_weighted=is_weighted,
        is_service=is_service,
    )
    db_session.add(p)
    db_session.flush()
    return p


def _create_sale_item(
    sale_id, product_id, qty, unit_price, subtotal, refunded_qty=Decimal("0.000"), original_price=None
):
    return SaleItem(
        sale_id=sale_id,
        product_id=product_id,
        qty=qty,
        unit_price=unit_price,
        original_price=original_price or unit_price,
        subtotal=subtotal,
        refunded_qty=refunded_qty,
    )


def test_issue_812_partial_refund_one_line(db_session, refund_user):
    """Sale of A*2 (100 each) and B*1 (50), total 250.
    Refund A*1 -> Value 100.00, stock A +1, VAT proportional, refund_state == "PARTIAL".
    """
    prod_a = _create_product(db_session, "A", price=100.0, stock=10.0)
    prod_b = _create_product(db_session, "B", price=50.0, stock=5.0)

    sale = Sale(
        document_number="INV-812-01",
        date=datetime.now(),
        total_amount=Decimal("250.00"),
        tax_vat=Decimal("25.00"),
        tax_sscl=Decimal("6.25"),
        net_revenue=Decimal("218.75"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    item_a = _create_sale_item(sale.id, prod_a.id, Decimal("2"), Decimal("100.00"), Decimal("200.00"))
    item_b = _create_sale_item(sale.id, prod_b.id, Decimal("1"), Decimal("50.00"), Decimal("50.00"))
    payment = SalePayment(
        sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("250.00")
    )
    db_session.add_all([item_a, item_b, payment])
    db_session.commit()

    # Initial stock before refund
    assert prod_a.stock_qty == Decimal("10.0")

    refundable = RefundService.refundable_lines(sale.id)
    assert len(refundable) == 2
    assert refundable[0].remaining_qty == Decimal("2")
    assert refundable[1].remaining_qty == Decimal("1")

    # Preview refunding A*1
    preview = RefundService.preview(
        sale.id,
        [RefundLineRequest(sale_item_id=item_a.id, qty=Decimal("1"))],
    )
    assert preview.total_refund_amount == Decimal("100.00")
    # Proportional VAT: 25.00 * (100 / 250) = 10.00
    assert preview.refund_vat == Decimal("10.00")
    # Proportional SSCL: 6.25 * (100 / 250) = 2.50
    assert preview.refund_sscl == Decimal("2.50")
    assert preview.refund_net == Decimal("87.50")

    # Execute refund
    res = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item_a.id, qty=Decimal("1"), reason="Damaged")],
        reason="Customer returned 1 item A",
        user_id=refund_user.id,
    )
    assert res.total_refund_amount == Decimal("100.00")

    # Verify database state
    db_session.refresh(prod_a)
    assert prod_a.stock_qty == Decimal("11.0")  # +1 restored

    db_session.refresh(item_a)
    assert item_a.refunded_qty == Decimal("1.000")

    # State should now be PARTIAL
    assert RefundService.refund_state(sale.id) == "PARTIAL"


def test_issue_812_cannot_refund_more_than_sold(db_session, refund_user):
    """Refund A*2, then attempting to refund A*1 raises qty_exceeds_remaining."""
    prod = _create_product(db_session, "A", price=100.0, stock=10.0)

    sale = Sale(
        document_number="INV-812-02",
        date=datetime.now(),
        total_amount=Decimal("200.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("200.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    item = _create_sale_item(sale.id, prod.id, Decimal("2"), Decimal("100.00"), Decimal("200.00"))
    payment = SalePayment(
        sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("200.00")
    )
    db_session.add_all([item, payment])
    db_session.commit()

    # Refund A*2
    RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("2"))],
        reason="Full return of line A",
        user_id=refund_user.id,
    )
    assert RefundService.refund_state(sale.id) == "FULL"

    # Attempting to refund A*1 must fail
    with pytest.raises(ValueError, match="qty_exceeds_remaining"):
        RefundService.refund(
            sale.id,
            [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
            reason="Over refund attempt",
            user_id=refund_user.id,
        )


def test_issue_812_series_of_partials_reverses_sale_exactly(db_session, refund_user):
    """Sale with awkward total (e.g. 333.33) and taxes refunded line by line.
    The remainder rule guarantees Σ refund totals == total_amount, VAT, SSCL and net to the cent.
    """
    p1 = _create_product(db_session, "P1", price=100.0)
    p2 = _create_product(db_session, "P2", price=100.0)
    p3 = _create_product(db_session, "P3", price=200.0)

    # Awkward numbers
    sale = Sale(
        document_number="INV-812-03",
        date=datetime.now(),
        total_amount=Decimal("333.33"),
        tax_vat=Decimal("33.33"),
        tax_sscl=Decimal("8.88"),
        net_revenue=Decimal("291.12"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    # Subtotals sum to 400.00, bill discount scaled it to 333.33
    i1 = _create_sale_item(sale.id, p1.id, Decimal("1"), Decimal("100.00"), Decimal("100.00"))
    i2 = _create_sale_item(sale.id, p2.id, Decimal("1"), Decimal("100.00"), Decimal("100.00"))
    i3 = _create_sale_item(sale.id, p3.id, Decimal("1"), Decimal("200.00"), Decimal("200.00"))
    pay = SalePayment(
        sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("333.33")
    )
    db_session.add_all([i1, i2, i3, pay])
    db_session.commit()

    # 1. Refund i1
    RefundService.refund(
        sale.id, [RefundLineRequest(sale_item_id=i1.id, qty=Decimal("1"))], reason="R1", user_id=refund_user.id
    )
    # 2. Refund i2
    RefundService.refund(
        sale.id, [RefundLineRequest(sale_item_id=i2.id, qty=Decimal("1"))], reason="R2", user_id=refund_user.id
    )
    # 3. Refund i3 (final refund!)
    RefundService.refund(
        sale.id, [RefundLineRequest(sale_item_id=i3.id, qty=Decimal("1"))], reason="R3", user_id=refund_user.id
    )

    assert RefundService.refund_state(sale.id) == "FULL"

    # Query all refund sales
    refunds = db_session.query(Sale).filter(Sale.refund_of_sale_id == sale.id).all()
    assert len(refunds) == 3

    total_refunded = sum(abs(r.total_amount) for r in refunds)
    total_vat = sum(abs(r.tax_vat) for r in refunds)
    total_sscl = sum(abs(r.tax_sscl) for r in refunds)
    total_net = sum(abs(r.net_revenue) for r in refunds)

    assert total_refunded == Decimal("333.33")
    assert total_vat == Decimal("33.33")
    assert total_sscl == Decimal("8.88")
    assert total_net == Decimal("291.12")


def test_issue_812_tender_allocation_proportional(db_session, refund_user):
    """Cash 600 + Credit 400 on 1000 sale.
    Refund 300 -> CASH 180, CREDIT 120, customer debt falls by 120.
    """
    cust = Customer(name="Perera", phone="0771234567", current_debt=Decimal("400.00"))
    db_session.add(cust)
    db_session.flush()

    prod = _create_product(db_session, "P", price=100.0, stock=20.0)

    sale = Sale(
        document_number="INV-812-04",
        date=datetime.now(),
        total_amount=Decimal("1000.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("1000.00"),
        payment_method="SPLIT",
        status="COMPLETED",
        user_id=refund_user.id,
        customer_id=cust.id,
    )
    db_session.add(sale)
    db_session.flush()

    item = _create_sale_item(sale.id, prod.id, Decimal("10"), Decimal("100.00"), Decimal("1000.00"))
    pay_cash = SalePayment(
        sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("600.00")
    )
    pay_credit = SalePayment(
        sale_id=sale.id, payment_method="Credit", method_kind=PaymentMethodKind.CREDIT, amount=Decimal("400.00")
    )
    db_session.add_all([item, pay_cash, pay_credit])
    db_session.commit()

    # Refund 3 units (value 300)
    preview = RefundService.preview(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("3"))],
    )
    assert preview.total_refund_amount == Decimal("300.00")
    tender_map = {t.kind: t.amount for t in preview.tenders}
    assert tender_map["CASH"] == Decimal("180.00")
    assert tender_map["CREDIT"] == Decimal("120.00")

    res = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("3"))],
        reason="Partial return",
        user_id=refund_user.id,
    )

    db_session.refresh(cust)
    # Debt was 400.00, reversed 120.00 -> 280.00
    assert cust.current_debt == Decimal("280.00")

    # Check refund sale payments
    refund_sale = db_session.get(Sale, res.refund_sale_id)
    rf_tenders = {p.method_kind: p.amount for p in refund_sale.payments}
    assert rf_tenders[PaymentMethodKind.CASH] == Decimal("-180.00")
    assert rf_tenders[PaymentMethodKind.CREDIT] == Decimal("-120.00")


def test_issue_812_override_to_cash_requires_reason_and_audits(db_session, refund_user, non_manager_user):
    """Override tender to CASH sends full value to cash, requires reason, and writes AuditLog."""
    cust = Customer(name="Kamal", phone="0779998888", current_debt=Decimal("500.00"))
    prod = _create_product(db_session, "Item", price=500.0)
    db_session.add(cust)
    db_session.flush()

    sale = Sale(
        document_number="INV-812-05",
        date=datetime.now(),
        total_amount=Decimal("500.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("500.00"),
        payment_method="Credit",
        status="COMPLETED",
        user_id=refund_user.id,
        customer_id=cust.id,
    )
    db_session.add(sale)
    db_session.flush()

    item = _create_sale_item(sale.id, prod.id, Decimal("1"), Decimal("500.00"), Decimal("500.00"))
    pay = SalePayment(
        sale_id=sale.id, payment_method="Credit", method_kind=PaymentMethodKind.CREDIT, amount=Decimal("500.00")
    )
    db_session.add_all([item, pay])
    db_session.commit()

    # 1. Missing reason raises ValueError("override_needs_reason")
    with pytest.raises(ValueError, match="override_needs_reason"):
        RefundService.refund(
            sale.id,
            [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
            reason="Refund",
            user_id=refund_user.id,
            tender_override="CASH",
            override_reason="",
        )

    # 2. User without permission raises ValueError("permission_denied")
    with pytest.raises(ValueError, match="permission_denied"):
        RefundService.refund(
            sale.id,
            [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
            reason="Refund",
            user_id=non_manager_user.id,
            tender_override="CASH",
            override_reason="Manager authorized cash refund",
        )

    # 3. Valid override succeeds and writes AuditLog
    res = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
        reason="Refund",
        user_id=refund_user.id,
        tender_override="CASH",
        override_reason="Customer insisted on cash return",
    )
    assert res.total_refund_amount == Decimal("500.00")
    refund_sale = db_session.get(Sale, res.refund_sale_id)
    assert refund_sale.refund_tender_override == "CASH"

    # Customer debt unchanged since all was given back in CASH
    db_session.refresh(cust)
    assert cust.current_debt == Decimal("500.00")

    # Check AuditLog
    audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.action == "REFUND_TENDER_OVERRIDE")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None
    assert "Customer insisted on cash return" in audit.details


def test_issue_812_weighed_item_partial_qty(db_session, refund_user):
    """Weighed item with 3-decimal quantity: 1.250 kg sold, 0.500 refunded."""
    prod = _create_product(db_session, "Sugar", price=200.0, stock=50.0, is_weighted=True)

    sale = Sale(
        document_number="INV-812-06",
        date=datetime.now(),
        total_amount=Decimal("250.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("250.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    item = _create_sale_item(sale.id, prod.id, Decimal("1.250"), Decimal("200.00"), Decimal("250.00"))
    pay = SalePayment(
        sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("250.00")
    )
    db_session.add_all([item, pay])
    db_session.commit()

    res = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("0.500"))],
        reason="Weighed partial return",
        user_id=refund_user.id,
    )
    # 0.500 kg @ 200 = 100.00
    assert res.total_refund_amount == Decimal("100.00")

    db_session.refresh(prod)
    assert prod.stock_qty == Decimal("50.500")

    db_session.refresh(item)
    assert item.refunded_qty == Decimal("0.500")
    assert RefundService.refund_state(sale.id) == "PARTIAL"


def test_issue_812_service_item_no_stock_movement(db_session, refund_user):
    """Service items (is_service=True) record no stock movements on refund."""
    prod = _create_product(db_session, "Delivery Fee", price=300.0, stock=0.0, is_service=True)

    sale = Sale(
        document_number="INV-812-07",
        date=datetime.now(),
        total_amount=Decimal("300.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("300.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    item = _create_sale_item(sale.id, prod.id, Decimal("1"), Decimal("300.00"), Decimal("300.00"))
    pay = SalePayment(
        sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("300.00")
    )
    db_session.add_all([item, pay])
    db_session.commit()

    movements_before = db_session.query(StockMovement).filter(StockMovement.product_id == prod.id).count()

    RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
        reason="Service not delivered",
        user_id=refund_user.id,
    )

    movements_after = db_session.query(StockMovement).filter(StockMovement.product_id == prod.id).count()
    assert movements_after == movements_before == 0


def test_issue_812_legacy_full_refund_counts_as_full(db_session, refund_user):
    """A historical sale that has a legacy full refund counts as FULL."""
    prod = _create_product(db_session, "Legacy Item", price=150.0)

    sale = Sale(
        document_number="INV-812-08",
        date=datetime.now(),
        total_amount=Decimal("150.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("150.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    # Line has refunded_qty=1 (set by backfill migration)
    item = _create_sale_item(
        sale.id,
        prod.id,
        Decimal("1"),
        Decimal("150.00"),
        Decimal("150.00"),
        refunded_qty=Decimal("1.000"),
    )
    db_session.add(item)

    legacy_refund = Sale(
        document_number="CN-812-LEGACY",
        date=datetime.now(),
        total_amount=Decimal("-150.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("-150.00"),
        payment_method="REFUND",
        status="COMPLETED",
        refund_of_sale_id=sale.id,
        user_id=refund_user.id,
    )
    db_session.add(legacy_refund)
    db_session.commit()

    assert RefundService.refund_state(sale.id) == "FULL"
    refundable = RefundService.refundable_lines(sale.id)
    assert len(refundable) == 1
    assert refundable[0].remaining_qty == Decimal("0.000")


def test_issue_812_failure_midway_leaves_nothing(db_session, refund_user):
    """Monkeypatch loyalty reversal to raise. Failure midway rolls back transaction cleanly:
    no refund Sale, no stock movement, no ledger row.
    """
    cust = Customer(name="Saman", phone="0770001111", current_debt=Decimal("0.00"))
    prod = _create_product(db_session, "FailItem", price=200.0, stock=10.0)
    db_session.add(cust)
    db_session.flush()

    sale = Sale(
        document_number="INV-812-09",
        date=datetime.now(),
        total_amount=Decimal("200.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("200.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
        customer_id=cust.id,
        loyalty_points_earned=20,
    )
    db_session.add(sale)
    db_session.flush()

    item = _create_sale_item(sale.id, prod.id, Decimal("1"), Decimal("200.00"), Decimal("200.00"))
    pay = SalePayment(
        sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("200.00")
    )
    db_session.add_all([item, pay])
    db_session.commit()

    with patch(
        "cbpos.core.services.loyalty_service.LoyaltyService.reverse_sale_points",
        side_effect=RuntimeError("Loyalty failure"),
    ):
        with pytest.raises(RuntimeError, match="Loyalty failure"):
            RefundService.refund(
                sale.id,
                [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
                reason="Midway fail",
                user_id=refund_user.id,
            )

    # Verify no refund sale created
    refunds = db_session.query(Sale).filter(Sale.refund_of_sale_id == sale.id).all()
    assert len(refunds) == 0

    # Stock unchanged
    db_session.refresh(prod)
    assert prod.stock_qty == Decimal("10.0")

    # Item refunded_qty unchanged
    db_session.refresh(item)
    assert item.refunded_qty == Decimal("0.000")


def test_issue_915_refund_states_batched(db_session, refund_user):
    """RefundService.refund_states correctly classifies sales in a single batch query (#915)."""
    p = _create_product(db_session, "BatchItem", price=100.0, stock=20.0)

    # Sale 1: no refund
    s1 = Sale(
        document_number="INV-915-01",
        date=datetime.now(),
        total_amount=Decimal("200.00"),
        status="COMPLETED",
        payment_method="CASH",
        user_id=refund_user.id,
    )
    db_session.add(s1)
    db_session.flush()
    i1 = _create_sale_item(s1.id, p.id, Decimal("2"), Decimal("100.00"), Decimal("200.00"))
    pay1 = SalePayment(
        sale_id=s1.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("200.00")
    )
    db_session.add_all([i1, pay1])

    # Sale 2: partial refund
    s2 = Sale(
        document_number="INV-915-02",
        date=datetime.now(),
        total_amount=Decimal("200.00"),
        status="COMPLETED",
        payment_method="CASH",
        user_id=refund_user.id,
    )
    db_session.add(s2)
    db_session.flush()
    i2 = _create_sale_item(s2.id, p.id, Decimal("2"), Decimal("100.00"), Decimal("200.00"))
    pay2 = SalePayment(
        sale_id=s2.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("200.00")
    )
    db_session.add_all([i2, pay2])

    # Sale 3: full refund
    s3 = Sale(
        document_number="INV-915-03",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status="COMPLETED",
        payment_method="CASH",
        user_id=refund_user.id,
    )
    db_session.add(s3)
    db_session.flush()
    i3 = _create_sale_item(s3.id, p.id, Decimal("1"), Decimal("100.00"), Decimal("100.00"))
    pay3 = SalePayment(
        sale_id=s3.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("100.00")
    )
    db_session.add_all([i3, pay3])
    db_session.commit()

    # Refund 1 qty on s2 (partial)
    RefundService.refund(
        s2.id,
        [RefundLineRequest(sale_item_id=i2.id, qty=Decimal("1"))],
        reason="Partial return",
        user_id=refund_user.id,
    )

    # Refund 1 qty on s3 (full)
    RefundService.refund(
        s3.id,
        [RefundLineRequest(sale_item_id=i3.id, qty=Decimal("1"))],
        reason="Full return",
        user_id=refund_user.id,
    )

    states = RefundService.refund_states([s1.id, s2.id, s3.id])
    assert states[s1.id] == "NONE"
    assert states[s2.id] == "PARTIAL"
    assert states[s3.id] == "FULL"


def test_refund_service_itemless_sale(db_session, refund_user):
    """Itemless sales (e.g. synthetic sync test sales or legacy entries) can be refunded fully."""
    sale = Sale(
        document_number="TEST-ITEMLESS-001",
        date=datetime.now(),
        user_id=refund_user.id,
        terminal_id="TERM-01",
        origin_terminal_id="TERM-01",
        total_amount=Decimal("300.00"),
        net_revenue=Decimal("300.00"),
        payment_method="CASH",
        status=DocumentStatus.COMPLETED,
    )
    db_session.add(sale)
    db_session.commit()

    preview = RefundService.preview(sale.id, [])
    assert preview.total_refund_amount == Decimal("300.00")
    assert preview.is_full_refund is True

    res = RefundService.refund(sale.id, [], "Customer refund", refund_user.id)
    assert res.total_refund_amount == Decimal("300.00")
    assert res.refund_sale.refund_of_sale_id == sale.id

    # Trying to refund again fails
    with pytest.raises(ValueError, match="qty_exceeds_remaining"):
        RefundService.refund(sale.id, [], "Customer refund again", refund_user.id)


@pytest.mark.domain
def test_migration_refund_lines(tmp_path, monkeypatch):
    """Alembic upgrade adds refund columns, check constraints, backfills legacy rows, and downgrades cleanly."""
    db_path = tmp_path / "cbpos.db"
    uri = f"sqlite:///{db_path}"
    engine = create_engine(uri)
    Base.metadata.create_all(engine)
    engine.dispose()
    monkeypatch.setattr(Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Config, "DB_URI", uri)

    cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
    cfg.attributes["configure_logger"] = False

    # 1. Stamp head and downgrade to 4a5b6c7d8e9f
    command.stamp(cfg, "head")
    command.downgrade(cfg, "4a5b6c7d8e9f")

    # 2. Insert older rows before the migration
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        # Roles and admin user
        conn.execute("INSERT OR IGNORE INTO roles (id, name) VALUES (1, 'Admin')")
        conn.execute("INSERT OR IGNORE INTO roles (id, name) VALUES (2, 'Manager')")
        conn.execute("INSERT OR IGNORE INTO users (id, username, role_id) VALUES (1, 'admin', 1)")

        # Product
        conn.execute(
            "INSERT INTO products (id, name_en, barcode, price, cost, stock_qty, is_weighted, is_composite, is_service, price_change_allowed, is_age_restricted, reorder_point, preferred_qty, is_active, version_id, last_modified) "
            "VALUES (1, 'Test Product', 'BAR-MIG-1', 100.0, 50.0, 10.0, 0, 0, 0, 1, 0, 0.0, 0.0, 1, 1, '2026-01-01 00:00:00')"
        )

        # Original sale & items (without refunded_qty / refund_of_item_id / refund_tender_override)
        conn.execute(
            "INSERT INTO documents (id, document_number, type, date, user_id, status, synced) "
            "VALUES (101, 'INV-MIG-1', 'SALE', '2026-01-01 10:00:00', 1, 'COMPLETED', 0)"
        )
        conn.execute(
            "INSERT INTO sales (id, total_amount, tax_vat, tax_sscl, net_revenue, "
            "additional_discount_type, additional_discount_value, loyalty_points_redeemed, loyalty_points_value, loyalty_points_earned, payment_method) "
            "VALUES (101, 200.0, 0.0, 0.0, 200.0, 'NONE', 0.0, 0, 0.0, 0, 'CASH')"
        )
        conn.execute(
            "INSERT INTO sale_items (id, sale_id, product_id, qty, unit_price, original_price, discount_type, discount_value, is_manual_price, subtotal) "
            "VALUES (201, 101, 1, 2.0, 100.0, 100.0, 'NONE', 0.0, 0, 200.0)"
        )

        # Legacy full refund sale referencing original sale 101
        conn.execute(
            "INSERT INTO documents (id, document_number, type, date, user_id, status, synced) "
            "VALUES (102, 'RET-MIG-1', 'SALE', '2026-01-01 11:00:00', 1, 'COMPLETED', 0)"
        )
        conn.execute(
            "INSERT INTO sales (id, total_amount, tax_vat, tax_sscl, net_revenue, "
            "additional_discount_type, additional_discount_value, loyalty_points_redeemed, loyalty_points_value, loyalty_points_earned, payment_method, refund_of_sale_id) "
            "VALUES (102, -200.0, 0.0, 0.0, -200.0, 'NONE', 0.0, 0, 0.0, 0, 'REFUND', 101)"
        )
        conn.commit()

    # 3. Upgrade to head
    command.upgrade(cfg, "head")

    # 4. Verify columns, backfill, and permissions
    engine = create_engine(uri)
    with engine.connect() as conn:
        # Check sales table has refund_tender_override
        sales_cols = [c[1] for c in conn.execute(text("PRAGMA table_info(sales)")).fetchall()]
        assert "refund_tender_override" in sales_cols

        # Check sale_items table has refund columns
        items_cols = [c[1] for c in conn.execute(text("PRAGMA table_info(sale_items)")).fetchall()]
        assert "refund_of_item_id" in items_cols
        assert "refund_reason" in items_cols
        assert "refunded_qty" in items_cols

        # Check backfill: original line 201 must have refunded_qty == 2.0
        row = conn.execute(text("SELECT refunded_qty FROM sale_items WHERE id = 201")).fetchone()
        assert row is not None and float(row[0]) == 2.0

        # Check permission sales.refund_override_tender is seeded
        perm = conn.execute(text("SELECT id FROM permissions WHERE code = 'sales.refund_override_tender'")).fetchone()
        assert perm is not None

    engine.dispose()

    # 5. Verify downgrade cleans up columns without error
    command.downgrade(cfg, "4a5b6c7d8e9f")
    engine = create_engine(uri)
    with engine.connect() as conn:
        sales_cols = [c[1] for c in conn.execute(text("PRAGMA table_info(sales)")).fetchall()]
        assert "refund_tender_override" not in sales_cols
        items_cols = [c[1] for c in conn.execute(text("PRAGMA table_info(sale_items)")).fetchall()]
        assert "refund_of_item_id" not in items_cols
    engine.dispose()


def test_issue_797_partial_refund_uses_line_flags(db_session, refund_user):
    """
    Partial refund calculates tax from refunded items' stored taxability (D24, #797).
    Refunding a VAT-exempt line yields 0 VAT refund, while refunding a taxable line yields line VAT.
    """
    prod_exempt = _create_product(db_session, "ExemptRice", price=100.0)
    prod_taxable = _create_product(db_session, "TaxableSoap", price=118.0)

    # Sale has 1 exempt item (100) and 1 taxable item (118 with 18 VAT)
    sale = Sale(
        document_number="INV-797-RF",
        date=datetime.now(),
        total_amount=Decimal("218.00"),
        tax_vat=Decimal("18.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("200.00"),
        vat_rate=Decimal("18.00"),
        vat_registered=True,
        taxable_amount=Decimal("118.00"),
        vat_exempt_amount=Decimal("100.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()

    item_exempt = SaleItem(
        sale_id=sale.id,
        product_id=prod_exempt.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("100.00"),
        original_price=Decimal("100.00"),
        subtotal=Decimal("100.00"),
        refunded_qty=Decimal("0.000"),
        vat_exempt=True,
        sscl_exempt=False,
    )
    item_taxable = SaleItem(
        sale_id=sale.id,
        product_id=prod_taxable.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("118.00"),
        original_price=Decimal("118.00"),
        subtotal=Decimal("118.00"),
        refunded_qty=Decimal("0.000"),
        vat_exempt=False,
        sscl_exempt=False,
    )
    pay = SalePayment(
        sale_id=sale.id,
        payment_method="Cash",
        method_kind=PaymentMethodKind.CASH,
        amount=Decimal("218.00"),
    )
    db_session.add_all([item_exempt, item_taxable, pay])
    db_session.commit()

    # Case 1: Refund ONLY the exempt item (Rs. 100)
    # Line taxability rule: since vat_exempt=True, refund_vat must be 0.00 (not proportional 8.26!)
    preview_exempt = RefundService.preview(
        sale.id,
        [RefundLineRequest(sale_item_id=item_exempt.id, qty=Decimal("1.000"))],
    )
    assert preview_exempt.total_refund_amount == Decimal("100.00")
    assert preview_exempt.refund_vat == Decimal("0.00")
    assert preview_exempt.refund_net == Decimal("100.00")

    # Case 2: Refund ONLY the taxable item (Rs. 118)
    preview_taxable = RefundService.preview(
        sale.id,
        [RefundLineRequest(sale_item_id=item_taxable.id, qty=Decimal("1.000"))],
    )
    assert preview_taxable.total_refund_amount == Decimal("118.00")
    assert preview_taxable.refund_vat == Decimal("18.00")
    assert preview_taxable.refund_net == Decimal("100.00")


def test_r06_partial_refund_honors_snapshotted_exemptions_vat_and_sscl(db_session, refund_user, monkeypatch):
    """R06: With item_tax_exemptions=False at sale time, category-exempt item still refunds VAT & SSCL across orders and config changes."""
    from cbpos.core.models import Category
    from cbpos.core.services.auth_service import AuthService
    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.config_service import ConfigService
    from cbpos.core.services.transaction_service import TransactionService

    sale_cfg = {
        **ConfigService.DEFAULTS,
        "vat_registered": True,
        "sscl_registered": True,
        "tax_vat_rate": 18.0,
        "tax_sscl_rate": 2.5,
        "sscl_turnover_preset": "RETAIL",
        "item_tax_exemptions": False,
    }
    monkeypatch.setattr(ConfigService, "get", lambda k, *a: sale_cfg.get(k, ConfigService.DEFAULTS.get(k)))
    monkeypatch.setattr(ConfigService, "get_all", lambda: sale_cfg)

    cat = Category(name="ExemptR06RF", tax_exempt=True, sscl_exempt=True)
    db_session.add(cat)
    db_session.flush()
    p_flag = _create_product(db_session, "Flagged", price=118.0, stock=10.0)
    p_flag.category_id = cat.id
    p_flag.category = cat
    p_other = _create_product(db_session, "Normal", price=118.0, stock=10.0)
    db_session.commit()

    def _sell():
        with patch.object(AuthService, "get_current_user", return_value=refund_user):
            cart = CartService()
            cart.add_item(p_flag)
            cart.add_item(p_other)
            return TransactionService.process_sale(
                cart.snapshot_for_checkout(),
                [{"method": "Cash", "amount": Decimal("236.00")}],
            )

    sale_a = _sell()
    sale_b = _sell()
    assert sale_a.tax_vat == Decimal("36.00")
    assert sale_a.tax_sscl == Decimal("2.50")

    # Change settings & category after sale
    later_cfg = {**sale_cfg, "item_tax_exemptions": True, "tax_vat_rate": 15.0, "tax_sscl_rate": 5.0}
    monkeypatch.setattr(ConfigService, "get", lambda k, *a: later_cfg.get(k, ConfigService.DEFAULTS.get(k)))
    monkeypatch.setattr(ConfigService, "get_all", lambda: later_cfg)

    # Order 1 (sale_a): flagged item first, then normal item
    flag_a = next(i for i in sale_a.items if i.product_id == p_flag.id)
    other_a = next(i for i in sale_a.items if i.product_id == p_other.id)
    prev_a1 = RefundService.preview(sale_a.id, [RefundLineRequest(flag_a.id, Decimal("1"))])
    assert prev_a1.refund_vat == Decimal("18.00")
    assert prev_a1.refund_sscl == Decimal("1.25")
    r_a1 = RefundService.refund(sale_a.id, [RefundLineRequest(flag_a.id, Decimal("1"))], "R1", refund_user.id)
    r_a2 = RefundService.refund(sale_a.id, [RefundLineRequest(other_a.id, Decimal("1"))], "R2", refund_user.id)
    assert abs(r_a1.refund_sale.tax_vat) + abs(r_a2.refund_sale.tax_vat) == sale_a.tax_vat
    assert abs(r_a1.refund_sale.tax_sscl) + abs(r_a2.refund_sale.tax_sscl) == sale_a.tax_sscl

    # Order 2 (sale_b): normal item first, then flagged item
    flag_b = next(i for i in sale_b.items if i.product_id == p_flag.id)
    other_b = next(i for i in sale_b.items if i.product_id == p_other.id)
    r_b1 = RefundService.refund(sale_b.id, [RefundLineRequest(other_b.id, Decimal("1"))], "R1", refund_user.id)
    r_b2 = RefundService.refund(sale_b.id, [RefundLineRequest(flag_b.id, Decimal("1"))], "R2", refund_user.id)
    assert abs(r_b1.refund_sale.tax_vat) == Decimal("18.00")
    assert abs(r_b2.refund_sale.tax_vat) == Decimal("18.00")
    assert abs(r_b1.refund_sale.tax_sscl) + abs(r_b2.refund_sale.tax_sscl) == sale_b.tax_sscl


def test_d11_partial_return_within_bill_and_multiple_orders(db_session, refund_user):
    """D11: Ten 0.01 lines with 0.05 total never refund > 0.05 and allow returning all remaining lines."""
    prods = [_create_product(db_session, f"Small_{i}", price=0.01, stock=10.0) for i in range(10)]
    sale = Sale(
        document_number="INV-D11-01",
        date=datetime.now(),
        total_amount=Decimal("0.05"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("0.05"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    items = [_create_sale_item(sale.id, p.id, Decimal("1"), Decimal("0.01"), Decimal("0.01")) for p in prods]
    db_session.add_all(items)
    db_session.add(
        SalePayment(sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("0.05"))
    )
    db_session.commit()

    r1 = RefundService.refund(
        sale.id, [RefundLineRequest(it.id, Decimal("1")) for it in items[:6]], "First 6", refund_user.id
    )
    assert r1.total_refund_amount <= sale.total_amount
    r2 = RefundService.refund(
        sale.id, [RefundLineRequest(it.id, Decimal("1")) for it in items[6:]], "Last 4", refund_user.id
    )
    assert r1.total_refund_amount + r2.total_refund_amount == Decimal("0.05")
    assert RefundService.refund_state(sale.id) == "FULL"


def test_d12_four_tender_split_partial_returns_reconcile(db_session, refund_user):
    """D12: Four 0.01 tenders for 2 units at 0.02 each reconcile per header and per tender across both returns."""
    prod = _create_product(db_session, "Split4", price=0.02, stock=10.0)
    sale = Sale(
        document_number="INV-D12-01",
        date=datetime.now(),
        total_amount=Decimal("0.04"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("0.04"),
        payment_method="SPLIT",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = _create_sale_item(sale.id, prod.id, Decimal("2"), Decimal("0.02"), Decimal("0.04"))
    db_session.add(item)
    for m, k in [
        ("Cash", PaymentMethodKind.CASH),
        ("Card", PaymentMethodKind.CARD),
        ("QR", PaymentMethodKind.QR),
        ("Bank", PaymentMethodKind.TRANSFER),
    ]:
        db_session.add(SalePayment(sale_id=sale.id, payment_method=m, method_kind=k, amount=Decimal("0.01")))
    db_session.commit()

    r1 = RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "P1", refund_user.id)
    ret1 = db_session.get(Sale, r1.refund_sale_id)
    assert sum((p.amount for p in ret1.payments), Decimal("0.00")) == ret1.total_amount

    r2 = RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "P2", refund_user.id)
    ret2 = db_session.get(Sale, r2.refund_sale_id)
    assert sum((p.amount for p in ret2.payments), Decimal("0.00")) == ret2.total_amount

    by_method: dict[str, Decimal] = {}
    for p in list(ret1.payments) + list(ret2.payments):
        by_method[p.payment_method] = by_method.get(p.payment_method, Decimal("0.00")) + abs(p.amount)
    assert by_method == {
        "Cash": Decimal("0.01"),
        "Card": Decimal("0.01"),
        "QR": Decimal("0.01"),
        "Bank": Decimal("0.01"),
    }


def test_d13_distinct_methods_same_kind_preserved(db_session, refund_user):
    """D13: Visa 40 + Master 60 keep distinct method names on partial and full refunds."""
    prod = _create_product(db_session, "TwoCards", price=50.0, stock=10.0)
    sale = Sale(
        document_number="INV-D13-01",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("100.00"),
        payment_method="SPLIT",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = _create_sale_item(sale.id, prod.id, Decimal("2"), Decimal("50.00"), Decimal("100.00"))
    db_session.add_all(
        [
            item,
            SalePayment(
                sale_id=sale.id, payment_method="Visa", method_kind=PaymentMethodKind.CARD, amount=Decimal("40.00")
            ),
            SalePayment(
                sale_id=sale.id, payment_method="Master", method_kind=PaymentMethodKind.CARD, amount=Decimal("60.00")
            ),
        ]
    )
    db_session.commit()

    r1 = RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "Half", refund_user.id)
    r2 = RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "Rest", refund_user.id)
    by_method: dict[str, Decimal] = {}
    for rs in (r1.refund_sale, r2.refund_sale):
        for p in rs.payments:
            by_method[p.payment_method] = by_method.get(p.payment_method, Decimal("0.00")) + abs(p.amount)
    assert by_method == {"Visa": Decimal("40.00"), "Master": Decimal("60.00")}


def test_r18_three_partial_returns_cash_credit_zero_debt(db_session, refund_user):
    """R18: 200 Cash + 100 Credit across three 100 returns leaves exactly 0.00 customer debt."""
    cust = Customer(name="R18Cust", phone="0770001818", current_debt=Decimal("100.00"))
    prod = _create_product(db_session, "R18Item", price=100.0, stock=10.0)
    db_session.add(cust)
    db_session.flush()
    sale = Sale(
        document_number="INV-R18-01",
        date=datetime.now(),
        total_amount=Decimal("300.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("300.00"),
        payment_method="SPLIT",
        status="COMPLETED",
        user_id=refund_user.id,
        customer_id=cust.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = _create_sale_item(sale.id, prod.id, Decimal("3"), Decimal("100.00"), Decimal("300.00"))
    db_session.add_all(
        [
            item,
            SalePayment(
                sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("200.00")
            ),
            SalePayment(
                sale_id=sale.id, payment_method="Credit", method_kind=PaymentMethodKind.CREDIT, amount=Decimal("100.00")
            ),
        ]
    )
    db_session.commit()

    cash_total = Decimal("0.00")
    credit_total = Decimal("0.00")
    for i in range(3):
        res = RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], f"Part {i + 1}", refund_user.id)
        for p in res.refund_sale.payments:
            if p.method_kind == PaymentMethodKind.CASH:
                cash_total += abs(p.amount)
            elif p.method_kind == PaymentMethodKind.CREDIT:
                credit_total += abs(p.amount)

    db_session.refresh(cust)
    assert cash_total == Decimal("200.00")
    assert credit_total == Decimal("100.00")
    assert cust.current_debt == Decimal("0.00")


def test_g05_zero_value_free_line_return_restores_stock_no_payout(db_session, refund_user):
    """G05: Returning a paid line first does not block returning a free line, with no cash payout row."""
    p_paid = _create_product(db_session, "PaidG05", price=100.0, stock=10.0)
    p_free = _create_product(db_session, "FreeG05", price=0.0, stock=10.0)
    sale = Sale(
        document_number="INV-G05-01",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("100.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    i_paid = _create_sale_item(sale.id, p_paid.id, Decimal("1"), Decimal("100.00"), Decimal("100.00"))
    i_free = _create_sale_item(sale.id, p_free.id, Decimal("1"), Decimal("0.00"), Decimal("0.00"))
    db_session.add_all(
        [
            i_paid,
            i_free,
            SalePayment(
                sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("100.00")
            ),
        ]
    )
    db_session.commit()

    RefundService.refund(sale.id, [RefundLineRequest(i_paid.id, Decimal("1"))], "Paid first", refund_user.id)
    assert RefundService.refund_state(sale.id) == "PARTIAL"

    r_free = RefundService.refund(sale.id, [RefundLineRequest(i_free.id, Decimal("1"))], "Free second", refund_user.id)
    assert r_free.total_refund_amount == Decimal("0.00")
    assert len(r_free.refund_sale.payments) == 0
    db_session.refresh(p_free)
    assert p_free.stock_qty == Decimal("11.000")
    assert RefundService.refund_state(sale.id) == "FULL"


def test_t25_cumulative_loyalty_points_earned_and_redeemed(db_session, refund_user):
    """T25: Two 150 refunds on a 1000 sale with 10 earned/redeemed pts reverse/return 3 total (matching single 300 refund)."""
    from cbpos.core.models import LoyaltyLedgerEntry

    def _make_sale(doc_no: str) -> tuple[Sale, SaleItem, Customer]:
        cust = Customer(name=f"Loy_{doc_no}", phone=f"077{doc_no[-7:]}", loyalty_points=100)
        prod = _create_product(db_session, f"LoyP_{doc_no}", price=50.0, stock=50.0)
        db_session.add(cust)
        db_session.flush()
        sale = Sale(
            document_number=doc_no,
            date=datetime.now(),
            total_amount=Decimal("1000.00"),
            tax_vat=Decimal("0.00"),
            tax_sscl=Decimal("0.00"),
            net_revenue=Decimal("1000.00"),
            payment_method="CASH",
            status="COMPLETED",
            user_id=refund_user.id,
            customer_id=cust.id,
            loyalty_points_earned=10,
            loyalty_points_redeemed=10,
        )
        db_session.add(sale)
        db_session.flush()
        item = _create_sale_item(sale.id, prod.id, Decimal("20"), Decimal("50.00"), Decimal("1000.00"))
        db_session.add_all(
            [
                item,
                SalePayment(
                    sale_id=sale.id,
                    payment_method="Cash",
                    method_kind=PaymentMethodKind.CASH,
                    amount=Decimal("1000.00"),
                ),
                LoyaltyLedgerEntry(
                    customer_id=cust.id, entry_type="EARN", points=10, balance_after=100, reference_id=sale.id
                ),
            ]
        )
        db_session.commit()
        return sale, item, cust

    # Split: 150 (3 units) + 150 (3 units)
    s_split, it_split, c_split = _make_sale("INV-T25-0001")
    RefundService.refund(s_split.id, [RefundLineRequest(it_split.id, Decimal("3"))], "S1", refund_user.id)
    RefundService.refund(s_split.id, [RefundLineRequest(it_split.id, Decimal("3"))], "S2", refund_user.id)

    rev_split = (
        db_session.query(LoyaltyLedgerEntry)
        .filter_by(customer_id=c_split.id, reference_id=s_split.id, entry_type="REVERSAL")
        .all()
    )
    assert sum(e.points for e in rev_split if e.points < 0) == -3
    assert sum(e.points for e in rev_split if e.points > 0) == 3

    # Grouped: 300 (6 units)
    s_grp, it_grp, c_grp = _make_sale("INV-T25-0002")
    RefundService.refund(s_grp.id, [RefundLineRequest(it_grp.id, Decimal("6"))], "G1", refund_user.id)
    rev_grp = (
        db_session.query(LoyaltyLedgerEntry)
        .filter_by(customer_id=c_grp.id, reference_id=s_grp.id, entry_type="REVERSAL")
        .all()
    )
    assert sum(e.points for e in rev_grp if e.points < 0) == -3
    assert sum(e.points for e in rev_grp if e.points > 0) == 3

    # Complete split return -> totals exactly -10 earned reversed, +10 redeemed returned
    RefundService.refund(s_split.id, [RefundLineRequest(it_split.id, Decimal("14"))], "S3", refund_user.id)
    rev_all = (
        db_session.query(LoyaltyLedgerEntry)
        .filter_by(customer_id=c_split.id, reference_id=s_split.id, entry_type="REVERSAL")
        .all()
    )
    assert sum(e.points for e in rev_all if e.points < 0) == -10
    assert sum(e.points for e in rev_all if e.points > 0) == 10


def test_d10_refund_rejects_stale_expected_preview_under_lock(db_session, refund_user):
    """D10: RefundService.refund rejects stale expected_total after an intervening partial refund."""
    prod = _create_product(db_session, "RaceD10", price=1.00, stock=10.0)
    sale = Sale(
        document_number="INV-D10-01",
        date=datetime.now(),
        total_amount=Decimal("1.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("1.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = _create_sale_item(sale.id, prod.id, Decimal("3"), Decimal("0.33"), Decimal("1.00"))
    db_session.add_all(
        [
            item,
            SalePayment(
                sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("1.00")
            ),
        ]
    )
    db_session.commit()

    stale_preview = RefundService.preview(sale.id, [RefundLineRequest(item.id, Decimal("1"))])
    assert stale_preview.total_refund_amount == Decimal("0.33")

    # One intervening return consumes 0.33, shifting the next unit's cumulative refund to 0.34
    RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "Intervene 1", refund_user.id)

    with pytest.raises(ValueError, match="refund_preview_changed"):
        RefundService.refund(
            sale.id,
            [RefundLineRequest(item.id, Decimal("1"))],
            "Stale confirm",
            refund_user.id,
            expected_total=stale_preview.total_refund_amount,
        )


def test_d18_refund_after_catalog_edit_restores_stock_once(db_session, refund_user):
    """D18: Stocked item edited to service after sale still restores stock to 100 on refund; service edited to stocked does not invent stock."""
    from cbpos.core.services.auth_service import AuthService
    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.inventory_service import InventoryService
    from cbpos.core.services.transaction_service import TransactionService

    stocked = _create_product(db_session, "StockedD18", price=100.0, stock=100.0, is_service=False)
    svc = _create_product(db_session, "ServiceD18", price=50.0, stock=0.0, is_service=True)
    db_session.commit()

    with patch.object(AuthService, "get_current_user", return_value=refund_user):
        cart = CartService()
        cart.add_item(stocked, qty=Decimal("1"))
        cart.add_item(svc, qty=Decimal("1"))
        sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("150.00")}])

    try:
        InventoryService().update_product(stocked.id, {"is_service": True})
    except ValueError:
        pass
    db_session.get(Product, svc.id).is_service = False
    db_session.commit()

    i_stocked = next(i for i in sale.items if i.product_id == stocked.id)
    i_svc = next(i for i in sale.items if i.product_id == svc.id)
    RefundService.refund(
        sale.id,
        [RefundLineRequest(i_stocked.id, Decimal("1")), RefundLineRequest(i_svc.id, Decimal("1"))],
        "After catalog edits",
        refund_user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, stocked.id).stock_qty == Decimal("100.000")
    assert db_session.get(Product, svc.id).stock_qty == Decimal("0.000")
    assert db_session.query(StockMovement).filter_by(product_id=stocked.id, type="RETURN").count() == 1
    assert db_session.query(StockMovement).filter_by(product_id=svc.id, type="RETURN").count() == 0


def test_opt_11_preview_queries_prev_refunds_once(db_session, refund_user):
    """OPT-11: _compute_preview executes only one query for prior refunds."""
    from sqlalchemy import event

    prod = _create_product(db_session, "Opt11", price=100.0, stock=10.0)
    sale = Sale(
        document_number="INV-OPT11",
        date=datetime.now(),
        total_amount=Decimal("200.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = _create_sale_item(sale.id, prod.id, Decimal("2"), Decimal("100.00"), Decimal("200.00"))
    db_session.add_all(
        [
            item,
            SalePayment(
                sale_id=sale.id, payment_method="Cash", method_kind=PaymentMethodKind.CASH, amount=Decimal("200.00")
            ),
        ]
    )
    db_session.commit()

    RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "First", refund_user.id)

    stmts: list[str] = []

    def _log(conn, cur, stmt, *args):
        lower = stmt.lstrip().lower()
        if lower.startswith("select") and "where sales.refund_of_sale_id" in lower:
            stmts.append(stmt)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _log)
    try:
        RefundService.preview(sale.id, [RefundLineRequest(item.id, Decimal("1"))])
    finally:
        event.remove(engine, "before_cursor_execute", _log)

    assert len(stmts) == 1


def test_opt_48_bulk_active_serials_single_query(db_session, refund_user):
    """OPT-48: get_active_serials_by_sale_item fetches serials for 12 rows in 1 SELECT."""
    from sqlalchemy import event

    prods = [_create_product(db_session, f"Opt48_{i}", price=10.0, stock=5.0) for i in range(12)]
    sale = Sale(
        document_number="INV-OPT48",
        date=datetime.now(),
        total_amount=Decimal("120.00"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    items = [_create_sale_item(sale.id, p.id, Decimal("1"), Decimal("10.00"), Decimal("10.00")) for p in prods]
    db_session.add_all(items)
    db_session.commit()
    item_ids = [it.id for it in items]

    stmts: list[str] = []

    def _log(conn, cur, stmt, *args):
        if stmt.lstrip().upper().startswith("SELECT") and "warranties" in stmt.lower():
            stmts.append(stmt)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _log)
    try:
        res = RefundService.get_active_serials_by_sale_item(item_ids, session=db_session)
    finally:
        event.remove(engine, "before_cursor_execute", _log)

    assert res == {}
    assert len(stmts) == 1


def test_d12_case_insensitive_tender_override_reconciliation(db_session, refund_user):
    """D12/D13/R18: Prior tender_override='CASH' reconciles case-insensitively with original 'CASH' tender."""
    cust = Customer(name="OverrideCaseCust", phone="0770002222", current_debt=Decimal("100.00"))
    prod = _create_product(db_session, "CaseItem", price=100.0, stock=10.0)
    db_session.add(cust)
    db_session.flush()
    sale = Sale(
        document_number="INV-CASE-OVR",
        date=datetime.now(),
        total_amount=Decimal("200.00"),
        tax_vat=Decimal("0.00"),
        tax_sscl=Decimal("0.00"),
        net_revenue=Decimal("200.00"),
        payment_method="SPLIT",
        status="COMPLETED",
        user_id=refund_user.id,
        customer_id=cust.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = _create_sale_item(sale.id, prod.id, Decimal("2"), Decimal("100.00"), Decimal("200.00"))
    db_session.add_all(
        [
            item,
            SalePayment(
                sale_id=sale.id,
                payment_method="CASH",
                method_kind=PaymentMethodKind.CASH,
                amount=Decimal("100.00"),
            ),
            SalePayment(
                sale_id=sale.id,
                payment_method="Credit",
                method_kind=PaymentMethodKind.CREDIT,
                amount=Decimal("100.00"),
            ),
        ]
    )
    db_session.commit()

    # Return 1 uses tender_override="CASH" (writes "Cash" 100.00, exhausting original "CASH" capacity)
    r1 = RefundService.refund(
        sale.id,
        [RefundLineRequest(item.id, Decimal("1"))],
        "Ovr cash",
        refund_user.id,
        tender_override="CASH",
        override_reason="Customer insisted on cash",
    )
    assert [(t.kind, t.amount) for t in r1.tenders] == [(PaymentMethodKind.CASH, Decimal("100.00"))]

    # Return 2 must draw strictly from remaining "Credit" 100.00, never over-refunding cash
    r2 = RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("1"))], "Rest", refund_user.id)
    assert [(t.kind, t.amount) for t in r2.tenders] == [(PaymentMethodKind.CREDIT, Decimal("100.00"))]
    db_session.refresh(cust)
    assert cust.current_debt == Decimal("0.00")


def test_d11_reversed_orig_items_produce_identical_allocations(db_session, refund_user):
    """D11: _allocate_sale_item_net_values sorts by SaleItem.id so MVCC order never changes tie-breaks."""
    prods = [_create_product(db_session, f"Ord_{i}", price=0.01, stock=10.0) for i in range(5)]
    sale = Sale(
        document_number="INV-ORD-D11",
        date=datetime.now(),
        total_amount=Decimal("0.03"),
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    items = [_create_sale_item(sale.id, p.id, Decimal("1"), Decimal("0.01"), Decimal("0.01")) for p in prods]
    db_session.add_all(items)
    db_session.commit()

    forward = RefundService._allocate_sale_item_net_values(sale, list(items))
    backward = RefundService._allocate_sale_item_net_values(sale, list(reversed(items)))
    assert forward == backward
    assert sum(forward.values(), Decimal("0.00")) == Decimal("0.03")


def test_d18_service_only_sale_flipped_to_stocked_invents_no_stock(db_session, refund_user):
    """D18: Refunding a service-only sale after flipping the product to stocked never invents phantom stock."""
    from cbpos.core.services.auth_service import AuthService
    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.transaction_service import TransactionService

    svc = _create_product(db_session, "SvcOnlyRF", price=50.0, stock=0.0, is_service=True)
    db_session.commit()

    with patch.object(AuthService, "get_current_user", return_value=refund_user):
        cart = CartService()
        cart.add_item(svc, qty=Decimal("2"))
        sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("100.00")}])

    db_session.get(Product, svc.id).is_service = False
    db_session.commit()

    item = sale.items[0]
    RefundService.refund(sale.id, [RefundLineRequest(item.id, Decimal("2"))], "Refund svc", refund_user.id)
    db_session.expire_all()
    assert db_session.get(Product, svc.id).stock_qty == Decimal("0.000")
    assert db_session.query(StockMovement).filter_by(product_id=svc.id, type="RETURN").count() == 0


def test_d11_non_final_partial_tax_capped_at_remaining_sale_tax(db_session, refund_user):
    """Non-final partial refund VAT/SSCL cannot exceed remaining unrefunded sale tax."""
    prod = _create_product(db_session, "TaxCap", price=100.0, stock=10.0)
    sale = Sale(
        document_number="INV-TAX-CAP",
        date=datetime.now(),
        total_amount=Decimal("300.00"),
        tax_vat=Decimal("10.00"),
        tax_sscl=Decimal("1.00"),
        net_revenue=Decimal("289.00"),
        vat_rate=Decimal("18.00"),
        sscl_rate=Decimal("2.50"),
        sscl_turnover_pct=Decimal("50.00"),
        vat_registered=True,
        sscl_registered=True,
        payment_method="CASH",
        status="COMPLETED",
        user_id=refund_user.id,
    )
    db_session.add(sale)
    db_session.flush()
    item = SaleItem(
        sale_id=sale.id,
        product_id=prod.id,
        qty=Decimal("3"),
        unit_price=Decimal("100.00"),
        original_price=Decimal("100.00"),
        subtotal=Decimal("300.00"),
        vat_exempt=False,
        sscl_exempt=False,
    )
    db_session.add_all(
        [
            item,
            SalePayment(
                sale_id=sale.id,
                payment_method="Cash",
                method_kind=PaymentMethodKind.CASH,
                amount=Decimal("300.00"),
            ),
        ]
    )
    db_session.commit()

    prev = RefundService.preview(sale.id, [RefundLineRequest(item.id, Decimal("1"))])
    assert prev.is_full_refund is False
    assert prev.refund_vat <= sale.tax_vat
    assert prev.refund_sscl <= sale.tax_sscl
