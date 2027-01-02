"""Phase 4 Exit Gate: Stock Invariants Integration Test.

Validates:
- Invariant 1: For every product, product.stock_qty == sum(StockMovement.qty_change).
- Invariant 2: When a GRN arrives against negative or zero stock,
  new product.cost == unit_cost (no distorted weighted average).

Covers the full inventory lifecycle:
- CSV import with opening stock (recording OPENING movements)
- Stock sales via StockService
- Customer refunds via StockService
- Inventory adjustment via InventoryService
- Stock take during trading with physical count application via StockCountService
- GRN receipt onto negative stock via PurchaseService.receive_goods
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cbpos.core.models import (
    Permission,
    Product,
    Role,
    StockMovement,
    Supplier,
    User,
)
from cbpos.core.services.import_service import ImportService
from cbpos.core.services.inventory_service import InventoryService
from cbpos.core.services.purchase_service import GrnLine, GrnRequest, PurchaseService
from cbpos.core.services.stock_count_service import StockCountService
from cbpos.core.services.stock_service import StockService

_counter = 0


def _uid() -> str:
    global _counter
    _counter += 1
    return str(_counter)


@pytest.fixture
def inv_admin(db_session):
    uid = _uid()
    perm_codes = [
        "inventory.edit",
        "inventory.stock_adjust",
        "inventory.manage",
        "purchase.create_grn",
        "stock_take.create",
        "stock_take.approve",
    ]
    perms = []
    for code in perm_codes:
        p = db_session.query(Permission).filter_by(code=code).first()
        if not p:
            p = Permission(code=code, description=code, group="Inventory")
            db_session.add(p)
        perms.append(p)

    role = Role(name=f"StockAdmin_{uid}", access_level=9, permissions=perms)
    user = User(username=f"admin_{uid}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.commit()
    from cbpos.core.services.auth_service import AuthService

    AuthService._current_user = user
    return user


def test_stock_invariants_lifecycle(db_session, inv_admin, tmp_path: Path):
    """Run full inventory operations and assert Invariant 1 and Invariant 2."""
    uid = _uid()

    # 1. CSV import with opening stock
    csv_file = tmp_path / f"import_{uid}.csv"
    csv_file.write_text(
        f"Barcode,Name,Selling Price,Cost Price,Stock\nINV{uid}01,Import Item A,150.00,100.00,20\nINV{uid}02,Import Item B,250.00,180.00,15\n",
        encoding="utf-8",
    )
    import_service = ImportService()
    res = import_service.import_products_from_csv(str(csv_file), acting_user_id=inv_admin.id)
    assert res["success"] == 2

    p_a = db_session.query(Product).filter_by(barcode=f"INV{uid}01").one()
    p_b = db_session.query(Product).filter_by(barcode=f"INV{uid}02").one()

    # 2. Sales: Sell 5 of A, 3 of B
    StockService.record_movement(
        product_id=p_a.id,
        qty_change=Decimal("-5.000"),
        movement_type="SALE",
        user_id=inv_admin.id,
        session=db_session,
    )
    StockService.record_movement(
        product_id=p_b.id,
        qty_change=Decimal("-3.000"),
        movement_type="SALE",
        user_id=inv_admin.id,
        session=db_session,
    )
    db_session.commit()

    # 3. Refund: Return 2 of A
    StockService.record_movement(
        product_id=p_a.id,
        qty_change=Decimal("2.000"),
        movement_type="RETURN",
        user_id=inv_admin.id,
        session=db_session,
    )
    db_session.commit()

    # 4. Inventory adjustment: Adjust B by -2 (Damaged)
    inv_service = InventoryService()
    inv_service.adjust_stock(
        product_id=p_b.id,
        qty_change=Decimal("-2.000"),
        reason="DAMAGED",
        user_id=inv_admin.id,
        note="Water damage in warehouse",
    )
    db_session.commit()

    # 5. Stock take during trading on A:
    # Physical count counts 19 items (expected is 17: 20 opening - 5 sold + 2 returned)
    count = StockCountService.create_stock_count(user_id=inv_admin.id, note="Midday count")
    item_a = StockCountService.add_single_item(count.id, p_a.id)
    StockCountService.update_count(item_a.id, Decimal("19.000"))
    StockCountService.finalize_count(count.id)
    StockCountService.approve_and_apply(count.id, user_id=inv_admin.id)
    db_session.commit()

    # 6. GRN onto negative stock:
    # Create product C with 0 stock, sell 4 without non-negative enforcement to put stock at -4
    p_c = Product(
        name_en=f"Negative Item C_{uid}",
        barcode=f"INV{uid}03",
        price=200.0,
        cost=Decimal("80.00"),
        stock_qty=Decimal("0.000"),
    )
    supplier = Supplier(company_name=f"Invariant Supplier_{uid}", current_payable=Decimal("0.00"))
    db_session.add_all([p_c, supplier])
    db_session.commit()

    StockService.record_movement(
        product_id=p_c.id,
        qty_change=Decimal("-4.000"),
        movement_type="SALE",
        user_id=inv_admin.id,
        enforce_non_negative=False,
        session=db_session,
    )
    db_session.commit()

    # Receive GRN for 10 units of C @ 120.00
    grn_req = GrnRequest(
        supplier_id=supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no=f"INV-GRN-{uid}",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=p_c.id, qty=Decimal("10.000"), unit_cost=Decimal("120.00"))],
        user_id=inv_admin.id,
    )
    PurchaseService.receive_goods(grn_req)
    db_session.commit()

    # ── VALIDATE INVARIANTS ──

    # Invariant 2 (GRN onto negative stock):
    # Because old_qty was <= 0 (-4), new cost MUST be exactly unit_cost (120.00), not distorted AVCO
    db_session.refresh(p_c)
    assert p_c.cost == Decimal("120.00"), f"Expected Invariant 2 cost 120.00, got {p_c.cost}"
    assert p_c.stock_qty == Decimal("6.000")

    # Invariant 1 (stock_qty == sum(StockMovement.qty_change)):
    # Verify for every single product involved
    for product in [p_a, p_b, p_c]:
        db_session.refresh(product)
        movements = db_session.query(StockMovement).filter(StockMovement.product_id == product.id).all()
        movement_sum = sum(m.qty_change for m in movements)
        assert product.stock_qty == movement_sum, (
            f"Invariant 1 violated for product {product.name_en} ({product.barcode}): "
            f"stock_qty={product.stock_qty} != sum(movements)={movement_sum}"
        )


def test_phase_10b_unit_conversion_and_batch_fefo_stock_invariants(db_session):
    """Phase 10B exit gate: unit-converted GRN (#937) and FEFO batch sales/refunds (#926) preserve stock and AVCO invariants."""
    from datetime import date, timedelta
    from unittest.mock import patch

    from cbpos.core.constants.features import Features
    from cbpos.core.constants.permissions import Permissions
    from cbpos.core.models import PaymentMethod, ProductBatch, Unit
    from cbpos.core.services.auth_service import AuthService
    from cbpos.core.services.batch_service import BatchService
    from cbpos.core.services.cart_service import CartService
    from cbpos.core.services.feature_flags import FeatureFlags
    from cbpos.core.services.refund_service import RefundLineRequest, RefundService
    from cbpos.core.services.transaction_service import TransactionService

    uid = _uid()
    perms = []
    for code in (
        Permissions.PURCHASE_CREATE_GRN,
        Permissions.INVENTORY_EDIT,
        Permissions.SALES_VIEW,
        Permissions.SALES_ADD_ITEM,
        Permissions.SALES_REFUND,
    ):
        p = db_session.query(Permission).filter_by(code=code).first()
        if not p:
            p = Permission(code=code, description=code)
            db_session.add(p)
        perms.append(p)
    role = Role(name=f"P10BStockRole_{uid}", permissions=perms)
    user = User(username=f"p10b_stock_{uid}", pin_hash="hash", role=role)
    supplier = Supplier(company_name=f"P10B Supplier {uid}", current_payable=Decimal("0.00"))
    pcs = Unit(name=f"Pcs_{uid}", abbreviation=f"p{uid}", decimal_places=0)
    box = Unit(name=f"Box_{uid}", abbreviation=f"b{uid}", decimal_places=0)
    db_session.add_all([role, user, supplier, pcs, box])
    db_session.flush()
    AuthService._current_user = user
    if not db_session.query(PaymentMethod).filter_by(name="CASH").first():
        db_session.add(PaymentMethod(name="CASH", kind="CASH", is_active=True))

    # 1. #937 Unit-conversion GRN: 10 pcs on hand @ 40.00; receive 2 boxes (=20 pcs) @ 700.00/box (=70.00/pc)
    # AVCO = ((10 * 40) + (20 * 70)) / 30 = 1800 / 30 = 60.00
    p_conv = Product(
        name_en=f"UnitConv Batch Med {uid}",
        barcode=f"P10B-CONV-{uid}",
        price=Decimal("100.00"),
        cost=Decimal("40.00"),
        stock_qty=Decimal("10.000"),
        unit_id=pcs.id,
        purchase_unit_id=box.id,
        purchase_factor=Decimal("10.000"),
        tracks_batches=True,
    )
    db_session.add(p_conv)
    db_session.flush()
    # Initial StockMovement + synthetic opening batch to keep baseline invariants clean
    StockService.record_movement(
        product_id=p_conv.id,
        qty_change=Decimal("0.000"),
        movement_type="ADJUSTMENT",
        user_id=user.id,
        session=db_session,
        enforce_non_negative=False,
        batch_id=BatchService.create_synthetic_opening_batch(p_conv, db_session).id,
    )
    # Seed explicit OPENING movement matching initial 10.000 stock for sum(StockMovement) equality
    opening_batch = db_session.query(ProductBatch).filter_by(product_id=p_conv.id).one()
    db_session.add(
        StockMovement(
            product_id=p_conv.id,
            batch_id=opening_batch.id,
            user_id=user.id,
            type="OPENING",
            qty_change=Decimal("10.000"),
            balance_after=Decimal("10.000"),
        )
    )
    db_session.flush()

    with patch.object(
        FeatureFlags,
        "is_on",
        side_effect=lambda name: name in (Features.UNIT_CONVERSION, Features.BATCHES, Features.EXPIRY_DATES),
    ):
        grn_req = GrnRequest(
            supplier_id=supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no=f"GRN-10B-{uid}",
            input_vat=Decimal("0.00"),
            lines=[
                GrnLine(
                    product_id=p_conv.id,
                    qty=Decimal("2.000"),
                    unit_cost=Decimal("700.00"),
                    mode="PURCHASE",
                    batch_no=f"BOX-LOT-{uid}",
                    expiry_date=date.today() + timedelta(days=90),
                    mrp=Decimal("100.00"),
                )
            ],
            user_id=user.id,
        )
        PurchaseService.receive_goods(grn_req)
        db_session.commit()

        db_session.refresh(p_conv)
        assert p_conv.stock_qty == Decimal("30.000")
        assert p_conv.cost == Decimal("60.00")

        # 2. #926 FEFO split sale across BOX-LOT (expiring in 90d -> FEFO first!) & OPENING (NULL expiry)
        # Sell 25 pcs: 20 from BOX-LOT, 5 from OPENING
        cart = CartService()
        cart.add_item(p_conv, qty=Decimal("25.000"))
        sale = TransactionService.process_sale(
            cart_service=cart,
            payments=[{"method": "CASH", "amount": Decimal("2500.00"), "tendered_amount": Decimal("2500.00")}],
        )
        assert sale is not None
        assert len(sale.items) == 2

        # 3. Refund 2 pcs from the first split line (BOX-LOT) -> goes strictly back to BOX-LOT
        RefundService.refund(
            sale_id=sale.id,
            lines=[RefundLineRequest(sale_item_id=sale.items[0].id, qty=Decimal("2.000"))],
            reason="Customer returned 2",
            user_id=user.id,
        )

    db_session.refresh(p_conv)
    batches = db_session.query(ProductBatch).filter_by(product_id=p_conv.id).all()
    movements = db_session.query(StockMovement).filter_by(product_id=p_conv.id).all()
    assert p_conv.stock_qty == Decimal("7.000")
    assert sum(b.qty_on_hand for b in batches) == p_conv.stock_qty
    assert sum(m.qty_change for m in movements) == p_conv.stock_qty
