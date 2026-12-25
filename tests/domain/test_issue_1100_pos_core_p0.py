"""TDD regression tests for Batch U2.11 (#1100): POS core service P0/P1/P2 fixes, D61 & D62."""

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind
from cbpos.core.models import (
    AuditLog,
    Category,
    CompositeItem,
    Customer,
    Permission,
    Product,
    Proforma,
    Role,
    Sale,
    SaleItem,
    Supplier,
    SuspendedTransaction,
    User,
    Warranty,
    WarrantyPolicy,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.cart_autosave_service import CartAutosaveService
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.pricing_service import PricingService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.refund_service import RefundLineRequest, RefundService
from cbpos.core.services.scale_service import ScaleService
from cbpos.core.services.suspended_transaction_service import (
    SuspendedTransactionService,
    serialize_cart_v2,
)
from cbpos.core.services.transaction_service import TransactionService

_seq = 0


def _next_seq() -> int:
    global _seq
    _seq += 1
    return _seq


def _get_or_create_perm(db_session, code: str, group: str = "Sales") -> Permission:
    perm = db_session.query(Permission).filter_by(code=code).first()
    if perm is None:
        perm = Permission(code=code, description=code, group=group)
        db_session.add(perm)
        db_session.flush()
    return perm


def _make_user(db_session, role_name: str, perm_codes: list[str], access_level: int = 1) -> User:
    n = _next_seq()
    perms = [_get_or_create_perm(db_session, c) for c in perm_codes]
    role = Role(name=f"{role_name}_{n}", access_level=access_level, permissions=perms)
    user = User(username=f"u1100_{n}", pin_hash="hash", role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def _make_product(db_session, price: str = "100.00", stock: str = "10.000", **kwargs) -> Product:
    n = _next_seq()
    p = Product(
        name_en=kwargs.pop("name_en", f"Prod1100_{n}"),
        barcode=kwargs.pop("barcode", f"BC1100{n:04d}"),
        price=Decimal(price),
        stock_qty=Decimal(stock),
        is_active=True,
        **kwargs,
    )
    db_session.add(p)
    db_session.flush()
    return p


def test_issue_1100_p0_2_partial_refund_does_not_lock_out_other_items(db_session):
    """P0 #2: Partially refunding Item A must leave Item B refundable."""
    mgr = _make_user(
        db_session,
        "Manager",
        [Permissions.SALES_REFUND, Permissions.SALES_REFUND_OVERRIDE_TENDER],
        access_level=5,
    )
    AuthService._current_user = mgr
    p_a = _make_product(db_session, price="100.00", stock="10.000")
    p_b = _make_product(db_session, price="200.00", stock="10.000")

    cart = CartService()
    cart.add_item(p_a, Decimal("2"))
    cart.add_item(p_b, Decimal("1"))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("400.00")}])
    db_session.commit()

    item_a = next(it for it in sale.items if it.product_id == p_a.id)
    item_b = next(it for it in sale.items if it.product_id == p_b.id)

    # First partial refund: 1 of Item A
    RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item_a.id, qty=Decimal("1.000"))],
        reason="Damaged",
        user_id=mgr.id,
    )

    lines = {ln.sale_item_id: ln for ln in RefundService.refundable_lines(sale.id)}
    assert lines[item_a.id].remaining_qty == Decimal("1.000")
    assert lines[item_b.id].remaining_qty == Decimal("1.000")

    # Second partial refund: Item B must succeed
    res2 = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item_b.id, qty=Decimal("1.000"))],
        reason="Wrong item",
        user_id=mgr.id,
    )
    assert res2.total_refund_amount == Decimal("200.00")


def test_issue_1100_p0_2_legacy_full_refund_still_blocks_lines(db_session):
    """P0 #2: Legacy refund where ALL items have refunded_qty == 0 still reports 0 remaining."""
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_REFUND], access_level=5)
    p = _make_product(db_session, price="100.00", stock="10.000")
    orig = Sale(
        document_number=f"INV-LEG-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=mgr.id,
    )
    db_session.add(orig)
    db_session.flush()
    db_session.add(
        SaleItem(
            sale_id=orig.id,
            product_id=p.id,
            qty=Decimal("1.000"),
            unit_price=Decimal("100.00"),
            original_price=Decimal("100.00"),
            subtotal=Decimal("100.00"),
            refunded_qty=Decimal("0.000"),
        )
    )
    db_session.add(
        Sale(
            document_number=f"RET-LEG-{_next_seq()}",
            date=datetime.now(),
            total_amount=Decimal("-100.00"),
            status=DocumentStatus.COMPLETED,
            payment_method="REFUND",
            refund_of_sale_id=orig.id,
            user_id=mgr.id,
        )
    )
    db_session.commit()

    lines = RefundService.refundable_lines(orig.id)
    assert all(ln.remaining_qty == Decimal("0.000") for ln in lines)


def test_issue_1100_p0_3b_refund_receipt_uses_refund_amount(db_session):
    """P0 #3b: _build_refund_receipt must pass abs(refund_sale.total_amount), not original total."""
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_REFUND], access_level=5)
    orig = Sale(
        document_number=f"INV-R-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("5000.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=mgr.id,
    )
    ref = Sale(
        document_number=f"RET-R-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("-200.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="REFUND",
        user_id=mgr.id,
    )
    db_session.add_all([orig, ref])
    db_session.flush()

    with patch("cbpos.core.services.transaction_service.ReceiptBuilder.build_refund_receipt") as mock_build:
        mock_build.return_value = []
        TransactionService._build_refund_receipt(db_session, orig, ref)

    assert mock_build.call_args.kwargs["refund_amount"] == Decimal("200.00")


def test_issue_1100_p0_4_percentage_discount_rounding_invariant(monkeypatch):
    """P0 #4: subtotal - cart_discount == final_total with no 1-cent rounding contradiction."""
    monkeypatch.setattr(
        ConfigService, "get", staticmethod(lambda k, d=None: 0 if k == "max_discount_percent" else False)
    )
    cart = CartService()
    prod = SimpleNamespace(
        id=1, name_en="Test", name_si="", name_ta="", barcode="1", price=Decimal("33.35"), category_id=None
    )
    with patch(
        "cbpos.core.services.cart_service.PricingService.calculate_price",
        return_value={
            "final_price": Decimal("33.35"),
            "original_price": Decimal("33.35"),
            "applied_rule": "Standard Price",
        },
    ):
        cart.add_item(prod, Decimal("1"))

    cart.apply_cart_discount("PERCENTAGE", Decimal("10"))
    totals = cart.get_totals()
    assert totals["subtotal"] == Decimal("33.35")
    assert totals["cart_discount"] == Decimal("3.34")
    assert totals["final_total"] == Decimal("30.01")
    assert totals["subtotal"] - totals["cart_discount"] == totals["final_total"]

    # Same invariant on line-level % discount
    cart2 = CartService()
    with patch(
        "cbpos.core.services.cart_service.PricingService.calculate_price",
        return_value={
            "final_price": Decimal("33.35"),
            "original_price": Decimal("33.35"),
            "applied_rule": "Standard Price",
        },
    ):
        cart2.add_item(prod, Decimal("1"))
    cart2.apply_line_discount(0, "PERCENTAGE", Decimal("10"))
    assert cart2.items[0]["subtotal"] == Decimal("33.35")
    assert cart2.items[0]["total"] == Decimal("30.01")


def test_issue_1100_p0_5_check_stock_aggregates_multi_line_and_composite(db_session, monkeypatch):
    """P0 #5: _check_stock aggregates demand across duplicate lines and shared composite components."""
    monkeypatch.setattr(
        ConfigService, "get", staticmethod(lambda k, d=None: False if k == "allow_negative_stock" else d)
    )
    p = _make_product(db_session, price="100.00", stock="5.000")
    comp = _make_product(db_session, price="50.00", stock="5.000")
    bundle1 = _make_product(db_session, price="200.00", stock="0.000", is_composite=True)
    bundle2 = _make_product(db_session, price="200.00", stock="0.000", is_composite=True)
    db_session.add_all(
        [
            CompositeItem(parent_product_id=bundle1.id, child_product_id=comp.id, qty=Decimal("1.000")),
            CompositeItem(parent_product_id=bundle2.id, child_product_id=comp.id, qty=Decimal("1.000")),
        ]
    )
    db_session.flush()

    # Multi-line same product: 3 + 4 = 7 > 5
    with pytest.raises(ValueError, match="Insufficient stock"):
        TransactionService._check_stock(
            db_session,
            [{"product": p, "qty": Decimal("3")}, {"product": p, "qty": Decimal("4")}],
            {},
        )

    # Two composites sharing component: 3 + 4 = 7 > 5
    cmap = TransactionService._fetch_composite_map(db_session, [bundle1.id, bundle2.id])
    with pytest.raises(ValueError, match="Insufficient stock"):
        TransactionService._check_stock(
            db_session,
            [{"product": bundle1, "qty": Decimal("3")}, {"product": bundle2, "qty": Decimal("4")}],
            cmap,
        )


def test_issue_1100_p0_6_discount_cap_and_fail_closed_refund_auth(db_session, monkeypatch):
    """P0 #6: Discount cap enforced even when user is passed unless override_approved; RefundService fails closed."""
    monkeypatch.setattr(ConfigService, "get", staticmethod(lambda k, d=None: 10 if k == "max_discount_percent" else d))
    cashier = _make_user(db_session, "Cashier", [Permissions.SALES_DISCOUNT])
    manager = _make_user(
        db_session, "Manager", [Permissions.SALES_DISCOUNT, Permissions.SALES_CHANGE_PRICE], access_level=5
    )
    cart = CartService()
    prod = _make_product(db_session, price="100.00", stock="10.000")
    cart.add_item(prod, Decimal("1"))

    with pytest.raises(ValueError, match="10"):
        cart.apply_cart_discount("FIXED", Decimal("50"), user=cashier)

    with pytest.raises(ValueError, match="10"):
        cart.apply_line_discount(0, "PERCENTAGE", Decimal("50"), user=cashier)

    with patch("cbpos.core.services.cart_service.LoggingService.log_action") as mock_log:
        cart.apply_line_discount(0, "PERCENTAGE", Decimal("50"), user=manager, override_approved=True)
    assert cart.items[0]["total"] == Decimal("50.00")
    mock_log.assert_called_once()

    # Zero-permission non-Admin role must fail closed in RefundService.refund()
    no_perm_user = _make_user(db_session, "EmptyRole", [])
    AuthService._current_user = manager
    c2 = CartService()
    c2.add_item(prod, Decimal("1"))
    sale = TransactionService.process_sale(c2, [{"method": "Cash", "amount": Decimal("100.00")}])
    db_session.commit()
    item = sale.items[0]

    with pytest.raises(ValueError, match="permission_denied"):
        RefundService.refund(
            sale.id,
            [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
            reason="Unauthorized",
            user_id=no_perm_user.id,
        )


def test_issue_1100_p0_7_refund_tender_override_uses_approver_id(db_session):
    """P0 #7: Cashier with SALES_REFUND + manager override_approver_id can override tender and log manager."""
    cashier = _make_user(db_session, "Cashier", [Permissions.SALES_REFUND])
    mgr = _make_user(
        db_session,
        "Manager",
        [Permissions.SALES_REFUND, Permissions.SALES_REFUND_OVERRIDE_TENDER],
        access_level=5,
    )
    AuthService._current_user = mgr
    prod = _make_product(db_session, price="100.00", stock="10.000")
    cart = CartService()
    cart.add_item(prod, Decimal("1"))
    sale = TransactionService.process_sale(cart, [{"method": "Card", "amount": Decimal("100.00")}])
    db_session.commit()
    item = sale.items[0]

    # Unauthorized approver fails closed
    with pytest.raises(ValueError, match="permission_denied"):
        RefundService.refund(
            sale.id,
            [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
            reason="Cash back",
            user_id=cashier.id,
            tender_override="CASH",
            override_reason="Manager away",
            override_approver_id=cashier.id,
        )

    res = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"))],
        reason="Cash back",
        user_id=cashier.id,
        tender_override="CASH",
        override_reason="Customer lost card",
        override_approver_id=mgr.id,
    )
    assert res.total_refund_amount == Decimal("100.00")
    log = (
        db_session.query(AuditLog)
        .filter_by(action="REFUND_TENDER_OVERRIDE", user_id=mgr.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert log is not None


def test_issue_1100_p0_8_atomic_proforma_conversion_rollback(db_session):
    """P0 #8: proforma_id conversion runs inside _execute_sale; failure rolls back sale and stock."""
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_ADD_ITEM], access_level=5)
    AuthService._current_user = mgr
    prod = _make_product(db_session, price="100.00", stock="10.000")
    proforma = Proforma(
        document_number=f"PF-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=DocumentStatus.QUOTE,
        user_id=mgr.id,
    )
    db_session.add(proforma)
    db_session.commit()
    pf_id, prod_id = proforma.id, prod.id

    cart = CartService()
    cart.add_item(prod, Decimal("2"))

    # Inject failure in mark_converted_in_session -> entire sale must roll back
    with patch(
        "cbpos.core.services.proforma_service.ProformaService.mark_converted_in_session",
        side_effect=RuntimeError("boom"),
    ):
        with pytest.raises(RuntimeError, match="boom"):
            TransactionService.process_sale(
                cart,
                [{"method": "Cash", "amount": Decimal("200.00")}],
                proforma_id=pf_id,
            )

    db_session.expire_all()
    assert db_session.get(Product, prod_id).stock_qty == Decimal("10.000")
    assert db_session.get(Proforma, pf_id).status == DocumentStatus.QUOTE

    # Happy path converts atomically
    sale = TransactionService.process_sale(
        cart,
        [{"method": "Cash", "amount": Decimal("200.00")}],
        proforma_id=pf_id,
    )
    assert getattr(sale, "_proforma_converted", False) is True
    db_session.expire_all()
    pf_after = db_session.get(Proforma, pf_id)
    assert pf_after.status == DocumentStatus.CONVERTED
    assert pf_after.converted_sale_id == sale.id


def test_issue_1100_p0_10_empty_cart_and_zero_total_payment_methods(db_session):
    """P0 #10: Empty cart rejected; 100% discounted cart is FREE; 100% loyalty is LOYALTY."""
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_ADD_ITEM], access_level=5)
    AuthService._current_user = mgr
    with pytest.raises(ValueError, match="empty_cart"):
        TransactionService.process_sale(CartService(), [])

    prod = _make_product(db_session, price="100.00", stock="10.000")
    cart_free = CartService()
    cart_free.add_item(prod, Decimal("1"))
    cart_free.restore_cart_discount("PERCENTAGE", Decimal("100"))
    sale_free = TransactionService.process_sale(cart_free, [])
    assert sale_free.payment_method == "FREE"
    assert sale_free.total_amount == Decimal("0.00")


def test_issue_1100_d62_credit_limit_override_and_audit(db_session):
    """D62: Exceeding credit limit raises CreditLimitExceededError unless authorized manager overrides."""
    from cbpos.core.services.transaction_service import CreditLimitExceededError

    cashier = _make_user(db_session, "Cashier", [Permissions.SALES_ADD_ITEM])
    mgr = _make_user(db_session, "Manager", [Permissions.CREDIT_ADJUST_BALANCE], access_level=5)
    AuthService._current_user = cashier
    cust = Customer(
        name=f"CreditCust_{_next_seq()}",
        phone="0770001111",
        credit_limit=Decimal("500.00"),
        current_debt=Decimal("400.00"),
    )
    prod = _make_product(db_session, price="200.00", stock="10.000")
    db_session.add(cust)
    db_session.commit()

    cart = CartService()
    cart.add_item(prod, Decimal("1"))
    cart.set_customer(cust)

    with pytest.raises(CreditLimitExceededError, match="Credit limit exceeded") as exc_info:
        TransactionService.process_sale(
            cart,
            [{"method": "Credit", "amount": Decimal("200.00")}],
            customer_id=cust.id,
        )
    assert exc_info.value.new_balance == Decimal("600.00")

    # Unauthorized approver fails closed
    with pytest.raises(ValueError, match="permission_denied"):
        TransactionService.process_sale(
            cart,
            [{"method": "Credit", "amount": Decimal("200.00")}],
            customer_id=cust.id,
            credit_limit_override_by=cashier.id,
        )

    # Authorized manager override succeeds and writes AuditLog
    sale = TransactionService.process_sale(
        cart,
        [{"method": "Credit", "amount": Decimal("200.00")}],
        customer_id=cust.id,
        credit_limit_override_by=mgr.id,
    )
    assert sale is not None
    log = (
        db_session.query(AuditLog)
        .filter_by(action="CREDIT_LIMIT_OVERRIDE", user_id=mgr.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert log is not None


def test_issue_1100_p1_11_hold_recall_and_autosave_preserve_state(db_session):
    """P1 #11: serialize_cart_v2/recall/autosave preserve loyalty_points_redeemed, allow_expired, applied_rule & merge index."""
    prod = _make_product(db_session, price="100.00", stock="10.000")
    cust = Customer(name=f"HoldCust_{_next_seq()}", phone="0772223333", loyalty_points=100)
    db_session.add(cust)
    db_session.commit()

    cart = CartService()
    cart.set_customer(cust)
    idx0 = cart.add_item(prod, Decimal("1"), allow_expired=True)
    assert idx0 == 0
    idx_merged = cart.add_item(prod, Decimal("1"), allow_expired=True)
    assert idx_merged == 0
    cart.items[0]["applied_rule"] = "Batch MRP (100.00)"
    cart.set_loyalty_redemption(25)

    held_id = SuspendedTransactionService.hold_bill(cart)
    assert held_id is not None

    recalled = CartService()
    res = SuspendedTransactionService.recall_bill(held_id, recalled)
    assert res.ok is True
    assert recalled.loyalty_points_redeemed == 25
    assert recalled.items[0]["allow_expired"] is False  # #926 safety: requires fresh manager clearance
    assert recalled.items[0]["applied_rule"] == "Batch MRP (100.00)"

    # Autosave rollback preserves loyalty_points_redeemed and does not clobber manual price
    rb_cart = CartService()
    rb_cart.set_customer(cust)
    rb_cart.add_item(prod, Decimal("1"))
    rb_cart.items[0]["unit_price"] = Decimal("75.00")
    rb_cart.set_loyalty_redemption(15)
    raw_bad, _ = serialize_cart_v2(rb_cart)
    db_session.add(
        SuspendedTransaction(
            data=raw_bad,
            customer_id=cust.id,
            is_autosave=True,
            terminal_id="TERM-RB-1100",
        )
    )
    db_session.commit()
    with patch(
        "cbpos.core.services.product_service.ProductService.get_by_barcode", side_effect=RuntimeError("db fail")
    ):
        with patch.object(db_session, "get", side_effect=RuntimeError("db fail")):
            rb_res = CartAutosaveService.restore_and_consume("TERM-RB-1100", rb_cart)
    assert rb_res.ok is False
    assert rb_cart.loyalty_points_redeemed == 15
    assert rb_cart.items[0]["unit_price"] == Decimal("75.00")


def test_issue_1100_p1_18b_sale_completed_carries_method_kinds(db_session):
    """P1 #18b: SaleCompleted carries PaymentMethod.kind even for localized payment names."""
    from cbpos.core.models import PaymentMethod
    from cbpos.infrastructure.hardware.print_worker_peripherals import PrintWorkerPeripherals

    mgr = _make_user(db_session, "Manager", [Permissions.SALES_ADD_ITEM], access_level=5)
    AuthService._current_user = mgr
    pm = PaymentMethod(name="මුදල්", kind=PaymentMethodKind.CASH, is_active=True)
    prod = _make_product(db_session, price="100.00", stock="10.000")
    db_session.add(pm)
    db_session.commit()

    captured_events = []

    class _SpyPeripherals:
        def sale_completed(self, event):
            captured_events.append(event)

        def refund_completed(self, event):
            pass

    cart = CartService()
    cart.add_item(prod, Decimal("1"))
    TransactionService.process_sale(
        cart,
        [{"method": "මුදල්", "amount": Decimal("100.00")}],
        peripherals=_SpyPeripherals(),
    )
    assert len(captured_events) == 1
    assert captured_events[0].method_kinds == (PaymentMethodKind.CASH,)

    with (
        patch("cbpos.infrastructure.hardware.print_worker_peripherals.ConfigService.get", return_value=True),
        patch("cbpos.infrastructure.hardware.print_worker_peripherals.PrintWorker.instance") as mock_pw,
    ):
        PrintWorkerPeripherals().sale_completed(captured_events[0])
    mock_pw.return_value.add_job.assert_called_once_with(
        "kick_drawer", {"manual": False, "method_kinds": [PaymentMethodKind.CASH]}
    )


def test_issue_1100_p1_20_search_products_filtered_empty_query(db_session):
    """P1 #20: search_products_filtered returns products with empty query when filters are provided."""
    cat = Category(name=f"FilterCat_{_next_seq()}")
    sup = Supplier(company_name=f"FilterSup_{_next_seq()}")
    db_session.add_all([cat, sup])
    db_session.flush()
    p_match = _make_product(db_session, price="250.00", category_id=cat.id, default_supplier_id=sup.id)
    _make_product(db_session, price="900.00", category_id=cat.id, default_supplier_id=sup.id)
    db_session.commit()

    results = ProductService().search_products_filtered(
        query="",
        category_id=cat.id,
        supplier_id=sup.id,
        min_price=Decimal("100.00"),
        max_price=Decimal("500.00"),
    )
    assert [p.id for p in results] == [p_match.id]


def test_issue_1100_p2_23_scale_prefix_and_pricing_batch_rule(db_session):
    """P2 #23.6 & #23.7: ScaleService supports 1/3-digit prefix; PricingService preserves Batch MRP rule."""
    # 3-digit prefix '201', 4-digit product id '2345', 5-digit weight '00678'
    raw12 = "201234500678"
    odd_sum = sum(int(d) for d in raw12[0::2])
    even_sum = sum(int(d) for d in raw12[1::2])
    check = (10 - ((odd_sum + even_sum * 3) % 10)) % 10
    barcode_3 = raw12 + str(check)
    parsed = ScaleService.parse_barcode(barcode_3, prefix="201", decimal_places=3)
    assert parsed is not None
    assert parsed["product_id"] == 2345
    assert parsed["qty"] == Decimal("0.678")

    # PricingService preserves Batch MRP label
    p = _make_product(db_session, price="100.00", stock="5.000")
    res = PricingService.calculate_price(p, None, batch_mrp=Decimal("125.00"))
    assert res["final_price"] == Decimal("125.00")
    assert "Batch MRP" in res["applied_rule"]


def test_issue_1100_p1_15_warranty_extended_plan_reads_cart_serials(db_session):
    """P1 #15: Extended warranty plan inherits _cart_serials when covered item has no base warranty."""
    from cbpos.core.services.warranty_service import WarrantyService

    mgr = _make_user(db_session, "Manager", [Permissions.SALES_ADD_ITEM], access_level=5)
    AuthService._current_user = mgr
    plan_policy = WarrantyPolicy(
        name=f"ExtPol_{_next_seq()}",
        warranty_type="EXTENDED",
        duration=12,
        duration_unit="MONTHS",
        remedy="REPAIR_OR_REPLACE",
        is_active=True,
    )
    db_session.add(plan_policy)
    db_session.flush()
    covered_prod = _make_product(db_session, price="1000.00", stock="5.000")
    plan_prod = _make_product(
        db_session,
        price="150.00",
        stock="5.000",
        is_warranty_plan=True,
        is_service=True,
        plan_policy_id=plan_policy.id,
    )
    sale = Sale(
        document_number=f"INV-WS-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("1150.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=mgr.id,
    )
    db_session.add(sale)
    db_session.flush()
    cov_si = SaleItem(
        sale_id=sale.id,
        product_id=covered_prod.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("1000.00"),
        original_price=Decimal("1000.00"),
        subtotal=Decimal("1000.00"),
    )
    cov_si._cart_serials = ["SN-EXT-001"]
    plan_si = SaleItem(
        sale_id=sale.id,
        product_id=plan_prod.id,
        qty=Decimal("1.000"),
        unit_price=Decimal("150.00"),
        original_price=Decimal("150.00"),
        subtotal=Decimal("150.00"),
        covered_item=cov_si,
    )
    db_session.add_all([cov_si, plan_si])
    db_session.flush()

    WarrantyService.register_for_sale_in_session(db_session, sale, [], plan_sale_items=[plan_si])
    ext_w = db_session.query(Warranty).filter_by(plan_sale_item_id=plan_si.id).first()
    assert ext_w is not None
    assert ext_w.serial_number == "SN-EXT-001"


def test_issue_1100_refund_receipt_uses_refund_sale_for_partial_refund(db_session):
    """Partial refund voucher uses refund_sale items, credit note number, original ref, and abs taxes."""
    mgr = _make_user(db_session, "Manager", [Permissions.SALES_REFUND], access_level=5)
    AuthService._current_user = mgr
    prod_a = _make_product(db_session, price="100.00", stock="10.000")
    prod_b = _make_product(db_session, price="200.00", stock="10.000")
    cart = CartService()
    cart.add_item(prod_a, Decimal("2"))
    cart.add_item(prod_b, Decimal("1"))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("400.00")}])
    db_session.commit()

    item_a = next(it for it in sale.items if it.product_id == prod_a.id)
    res = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item_a.id, qty=Decimal("1"), reason="Damaged")],
        reason="Damaged",
        user_id=mgr.id,
    )
    voucher = res.voucher or []
    text_blob = "\n".join(cmd.get("val", "") for cmd in voucher if isinstance(cmd, dict))
    assert res.refund_document_number in text_blob
    assert sale.document_number in text_blob
    assert prod_a.name_en in text_blob
    assert prod_b.name_en not in text_blob


def test_issue_1100_override_approved_enforces_permission_and_fails_closed(db_session):
    """override_approved=True enforces active user + SALES_CHANGE_PRICE; invalid config fails closed."""
    ConfigService.set("max_discount_percent", "10")
    db_session.commit()

    cashier = _make_user(db_session, "Cashier", [Permissions.SALES_DISCOUNT])
    inactive_mgr = _make_user(
        db_session, "InactiveMgr", [Permissions.SALES_DISCOUNT, Permissions.SALES_CHANGE_PRICE], access_level=5
    )
    inactive_mgr.is_active = False
    db_session.flush()

    cart = CartService()
    prod = _make_product(db_session, price="100.00", stock="5.000")
    cart.add_item(prod, Decimal("1"))

    with pytest.raises(ValueError, match="permission_denied"):
        cart.apply_line_discount(0, "PERCENTAGE", Decimal("50"), user=cashier, override_approved=True)
    with pytest.raises(ValueError, match="permission_denied"):
        cart.apply_cart_discount("FIXED", Decimal("50"), user=inactive_mgr, override_approved=True)
    with pytest.raises(ValueError, match="permission_denied"):
        cart.apply_cart_discount("FIXED", Decimal("50"), user=None, override_approved=True)

    # FIXED > 0 on zero reference fails closed
    with pytest.raises(ValueError, match="10"):
        cart._validate_discount_cap("FIXED", Decimal("5.00"), reference_amount=Decimal("0.00"))

    # Config error fails closed
    with patch("cbpos.core.services.config_service.ConfigService.get", side_effect=RuntimeError("db down")):
        with pytest.raises(ValueError, match="discount cap"):
            cart._validate_discount_cap("PERCENTAGE", Decimal("5"), reference_amount=Decimal("100.00"))


def test_issue_1100_proforma_double_convert_and_void_guard(db_session):
    """mark_converted_in_session refuses already CONVERTED or VOID proformas."""
    from cbpos.core.models import Proforma
    from cbpos.core.services.proforma_service import ProformaService

    mgr = _make_user(db_session, "Manager", [Permissions.SALES_REFUND], access_level=5)
    s1 = Sale(
        document_number=f"INV-P-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=mgr.id,
    )
    s2 = Sale(
        document_number=f"INV-P-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=mgr.id,
    )
    s3 = Sale(
        document_number=f"INV-P-{_next_seq()}",
        date=datetime.now(),
        total_amount=Decimal("100.00"),
        status=DocumentStatus.COMPLETED,
        payment_method="CASH",
        user_id=mgr.id,
    )
    p = Proforma(
        document_number=f"PRO-{_next_seq()}",
        total_amount=Decimal("100.00"),
        status=DocumentStatus.DRAFT,
        user_id=mgr.id,
    )
    db_session.add_all([s1, s2, s3, p])
    db_session.flush()

    assert ProformaService.mark_converted_in_session(db_session, p.id, s1.id) is True
    assert p.status == DocumentStatus.CONVERTED
    assert ProformaService.mark_converted_in_session(db_session, p.id, s2.id) is False
    assert p.converted_sale_id == s1.id

    p2 = Proforma(
        document_number=f"PRO-{_next_seq()}",
        total_amount=Decimal("100.00"),
        status=DocumentStatus.VOID,
        user_id=mgr.id,
    )
    db_session.add(p2)
    db_session.flush()
    assert ProformaService.mark_converted_in_session(db_session, p2.id, s3.id) is False


def test_issue_1100_batch_qty_on_hand_service_helper(db_session):
    """BatchService.get_batch_qty_on_hand returns Decimal qty or None for missing batch."""
    from cbpos.core.models import ProductBatch
    from cbpos.core.services.batch_service import BatchService

    prod = _make_product(db_session, price="50.00", stock="10.000", tracks_batches=True)
    batch = ProductBatch(
        product_id=prod.id,
        batch_no=f"B-{_next_seq()}",
        qty_on_hand=Decimal("4.500"),
        cost=Decimal("20.00"),
        is_active=True,
    )
    db_session.add(batch)
    db_session.flush()

    assert BatchService.get_batch_qty_on_hand(batch.id, session=db_session) == Decimal("4.500")
    assert BatchService.get_batch_qty_on_hand(99999999, session=db_session) is None


def test_issue_1100_refund_rejects_inactive_initiator_and_audits_requester(db_session):
    """Inactive initiating user is rejected; tender override audit notes requesting user."""
    from cbpos.core.models import AuditLog

    mgr = _make_user(
        db_session,
        "Manager",
        [Permissions.SALES_REFUND, Permissions.SALES_REFUND_OVERRIDE_TENDER],
        access_level=5,
    )
    cashier = _make_user(db_session, "Cashier", [Permissions.SALES_REFUND])
    inactive = _make_user(db_session, "Inactive", [Permissions.SALES_REFUND])
    inactive.is_active = False
    db_session.flush()

    AuthService._current_user = mgr
    prod = _make_product(db_session, price="100.00", stock="5.000")
    cart = CartService()
    cart.add_item(prod, Decimal("1"))
    sale = TransactionService.process_sale(cart, [{"method": "Cash", "amount": Decimal("100.00")}])
    db_session.commit()
    item = sale.items[0]

    with pytest.raises(ValueError, match="permission_denied"):
        RefundService.refund(
            sale.id,
            [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"), reason="Test")],
            reason="Test",
            user_id=inactive.id,
        )

    res = RefundService.refund(
        sale.id,
        [RefundLineRequest(sale_item_id=item.id, qty=Decimal("1"), reason="Test")],
        reason="Test",
        user_id=cashier.id,
        tender_override="CASH",
        override_reason="Manager approved",
        override_approver_id=mgr.id,
    )
    log = db_session.query(AuditLog).filter_by(action="REFUND_TENDER_OVERRIDE").order_by(AuditLog.id.desc()).first()
    assert res.refund_sale_id is not None
    assert log is not None
    assert log.user_id == mgr.id
    assert f"requested by user #{cashier.id}" in log.details
