"""Regression tests for R08 (bundle child FEFO) and R09 (persisted bundle component allocations, #1118)."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from alembic import command
from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.database import Base, Database
from cbpos.core.models import (
    CompositeItem,
    PaymentMethod,
    Permission,
    Product,
    ProductBatch,
    Role,
    Sale,
    SaleItem,
    SaleItemComponent,
    StockMovement,
    User,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.batch_service import ExpiredBatchError
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.refund_service import RefundLineRequest, RefundService
from cbpos.core.services.stock_service import StockService
from cbpos.core.services.transaction_service import TransactionService

_counter = 0


def _ensure_cashier(db_session):
    global _counter
    _counter += 1
    perms = []
    for code in (
        Permissions.SALES_VIEW,
        Permissions.SALES_ADD_ITEM,
        Permissions.SALES_VOID,
        Permissions.SALES_REFUND,
        Permissions.SALES_OVERRIDE_EXPIRED_BATCH,
    ):
        p = db_session.query(Permission).filter_by(code=code).first()
        if not p:
            p = Permission(code=code, description=code, group="Sales")
            db_session.add(p)
            db_session.flush()
        perms.append(p)
    role = Role(name=f"BundleCashier_{_counter}", permissions=perms)
    user = User(username=f"bundle_user_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()

    if not db_session.query(PaymentMethod).filter_by(name="Cash").first():
        db_session.add(PaymentMethod(name="Cash", kind="CASH", is_active=True))
        db_session.flush()

    return user


def _sell(user, items, total: Decimal):
    cart = CartService()
    for prod, qty, *rest in items:
        kwargs = rest[0] if rest else {}
        cart.add_item(prod, qty=Decimal(str(qty)), **kwargs)
    with patch.object(AuthService, "get_current_user", return_value=user):
        return TransactionService.process_sale(cart, [{"method": "Cash", "amount": total}])


def _make_bundle(
    db_session, barcode: str, price: str, parts: list[tuple[Product, str]]
) -> tuple[Product, list[CompositeItem]]:
    bundle = Product(
        name_en=f"Bundle {barcode}",
        price=Decimal(price),
        stock_qty=Decimal("0.000"),
        barcode=barcode,
        is_composite=True,
    )
    db_session.add(bundle)
    db_session.flush()
    recipes = []
    for child, qty in parts:
        rec = CompositeItem(parent_product_id=bundle.id, child_product_id=child.id, qty=Decimal(qty))
        db_session.add(rec)
        recipes.append(rec)
    db_session.commit()
    return bundle, recipes


@pytest.mark.domain
def test_partial_bundle_after_recipe_qty_change(db_session):
    """R09 (Spec #3): changing a bundle recipe after sale must not affect partial refund stock restoration.

    Sell 2 bundles containing 1 part each (stock 5 -> 3).
    Change recipe to 2 parts per bundle.
    Return 1 bundle -> stock must be 4 (not 5!).
    Second return of 1 bundle -> stock must be 5 and qty_returned == qty_deducted.
    """
    user = _ensure_cashier(db_session)
    unit = Product(name_en="Part", price=Decimal("10.00"), stock_qty=Decimal("5.000"), barcode="r09-part")
    db_session.add(unit)
    db_session.flush()
    bundle, [recipe] = _make_bundle(db_session, "r09-pack", "20.00", [(unit, "1.000")])

    sold = _sell(user, [(bundle, 2)], Decimal("40.00"))
    db_session.expire_all()
    assert db_session.get(Product, unit.id).stock_qty == Decimal("3.000")

    orig_item_id = db_session.query(SaleItem).filter_by(sale_id=sold.id).one().id
    comp_rows = db_session.query(SaleItemComponent).filter_by(sale_item_id=orig_item_id).all()
    assert len(comp_rows) == 1
    assert comp_rows[0].child_product_id == unit.id
    assert comp_rows[0].batch_id is None
    assert comp_rows[0].qty_per_unit == Decimal("1.000")
    assert comp_rows[0].qty_deducted == Decimal("2.000")
    assert comp_rows[0].qty_returned == Decimal("0.000")

    # Mutate live recipe after sale
    recipe = db_session.get(CompositeItem, recipe.id)
    recipe.qty = Decimal("2.000")
    db_session.commit()

    # First partial return (1 of 2 bundles)
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
        "Partial return 1",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, unit.id).stock_qty == Decimal("4.000")
    comp_row = db_session.query(SaleItemComponent).filter_by(sale_item_id=orig_item_id).one()
    assert comp_row.qty_returned == Decimal("1.000")

    # Second partial return (remaining 1 of 2 bundles)
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
        "Partial return 2",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, unit.id).stock_qty == Decimal("5.000")
    comp_row = db_session.query(SaleItemComponent).filter_by(sale_item_id=orig_item_id).one()
    assert comp_row.qty_returned == Decimal("2.000")
    assert comp_row.qty_returned == comp_row.qty_deducted


@pytest.mark.domain
def test_bundle_recipe_component_replaced_and_deleted_after_sale(db_session):
    """R09: replacing a component or clearing the recipe after sale still restores the original sold component."""
    user = _ensure_cashier(db_session)
    old_part = Product(name_en="Old Part", price=Decimal("10.00"), stock_qty=Decimal("10.000"), barcode="r09-old")
    new_part = Product(name_en="New Part", price=Decimal("15.00"), stock_qty=Decimal("10.000"), barcode="r09-new")
    db_session.add_all([old_part, new_part])
    db_session.flush()
    bundle, [recipe] = _make_bundle(db_session, "r09-replace", "25.00", [(old_part, "2.000")])

    sold = _sell(user, [(bundle, 2)], Decimal("50.00"))
    db_session.expire_all()
    assert db_session.get(Product, old_part.id).stock_qty == Decimal("6.000")
    assert db_session.get(Product, new_part.id).stock_qty == Decimal("10.000")

    # Swap recipe from old_part to new_part
    recipe = db_session.get(CompositeItem, recipe.id)
    recipe.child_product_id = new_part.id
    recipe.qty = Decimal("3.000")
    db_session.commit()

    orig_item_id = db_session.query(SaleItem).filter_by(sale_id=sold.id).one().id
    # Refund 1 bundle -> must restore 2 of old_part and 0 of new_part
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
        "Return after swap",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, old_part.id).stock_qty == Decimal("8.000")
    assert db_session.get(Product, new_part.id).stock_qty == Decimal("10.000")

    # Delete recipe entirely and flip is_composite=False
    db_session.delete(db_session.get(CompositeItem, recipe.id))
    b = db_session.get(Product, bundle.id)
    b.is_composite = False
    db_session.commit()

    # Refund remaining 1 bundle -> must restore last 2 of old_part, never invent stock on bundle
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
        "Return after recipe delete",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, old_part.id).stock_qty == Decimal("10.000")
    assert db_session.get(Product, new_part.id).stock_qty == Decimal("10.000")
    assert db_session.get(Product, bundle.id).stock_qty == Decimal("0.000")


@pytest.mark.domain
def test_bundle_shared_component_across_two_bundles_in_same_sale(db_session):
    """R09: two bundles sharing a component in the same sale track allocations per sale_item_id."""
    user = _ensure_cashier(db_session)
    shared = Product(name_en="Shared", price=Decimal("5.00"), stock_qty=Decimal("20.000"), barcode="r09-shared")
    db_session.add(shared)
    db_session.flush()
    b1, _ = _make_bundle(db_session, "r09-b1", "10.00", [(shared, "1.000")])
    b2, _ = _make_bundle(db_session, "r09-b2", "25.00", [(shared, "3.000")])

    # Sell 2 of b1 (2 shared) + 1 of b2 (3 shared) = 5 shared deducted
    sold = _sell(user, [(b1, 2), (b2, 1)], Decimal("45.00"))
    db_session.expire_all()
    assert db_session.get(Product, shared.id).stock_qty == Decimal("15.000")

    items = {it.product_id: it for it in db_session.query(SaleItem).filter_by(sale_id=sold.id).all()}
    assert len(items[b1.id].components) == 1
    assert items[b1.id].components[0].qty_deducted == Decimal("2.000")
    assert len(items[b2.id].components) == 1
    assert items[b2.id].components[0].qty_deducted == Decimal("3.000")

    # Refund 1 of b1 -> restores exactly 1 shared (15 -> 16)
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=items[b1.id].id, qty=Decimal("1.000"))],
        "Return 1 b1",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, shared.id).stock_qty == Decimal("16.000")
    assert db_session.query(SaleItemComponent).filter_by(sale_item_id=items[b1.id].id).one().qty_returned == Decimal(
        "1.000"
    )
    assert db_session.query(SaleItemComponent).filter_by(sale_item_id=items[b2.id].id).one().qty_returned == Decimal(
        "0.000"
    )

    # Refund b2 -> restores exactly 3 shared (16 -> 19)
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=items[b2.id].id, qty=Decimal("1.000"))],
        "Return b2",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, shared.id).stock_qty == Decimal("19.000")
    assert db_session.query(SaleItemComponent).filter_by(sale_item_id=items[b2.id].id).one().qty_returned == Decimal(
        "3.000"
    )


@pytest.mark.domain
def test_bundle_batch_tracked_child_fefo_split_and_partial_return_r08(db_session):
    """R08 + R09: batch-tracked bundle child allocates via FEFO across lots and restores exact lots on return."""
    user = _ensure_cashier(db_session)
    child = Product(
        name_en="Milk Powder",
        price=Decimal("100.00"),
        stock_qty=Decimal("7.000"),
        barcode="r08-milk",
        tracks_batches=True,
    )
    db_session.add(child)
    db_session.flush()

    lot_early = ProductBatch(
        product_id=child.id,
        batch_no="LOT-EARLY",
        expiry_date=date.today() + timedelta(days=30),
        qty_on_hand=Decimal("2.000"),
        is_active=True,
    )
    lot_late = ProductBatch(
        product_id=child.id,
        batch_no="LOT-LATE",
        expiry_date=date.today() + timedelta(days=180),
        qty_on_hand=Decimal("5.000"),
        is_active=True,
    )
    db_session.add_all([lot_early, lot_late])
    db_session.flush()

    bundle, [recipe] = _make_bundle(db_session, "r08-hamper", "220.00", [(child, "2.000")])

    # Sell 2 bundles (needs 4 units -> FEFO takes 2 from LOT-EARLY, 2 from LOT-LATE)
    sold = _sell(user, [(bundle, 2)], Decimal("440.00"))
    db_session.expire_all()
    assert db_session.get(Product, child.id).stock_qty == Decimal("3.000")
    assert db_session.get(ProductBatch, lot_early.id).qty_on_hand == Decimal("0.000")
    assert db_session.get(ProductBatch, lot_late.id).qty_on_hand == Decimal("3.000")

    sale_item = db_session.query(SaleItem).filter_by(sale_id=sold.id).one()
    comps = (
        db_session.query(SaleItemComponent)
        .filter_by(sale_item_id=sale_item.id)
        .order_by(SaleItemComponent.id.asc())
        .all()
    )
    assert [(c.batch_id, c.qty_per_unit, c.qty_deducted, c.qty_returned) for c in comps] == [
        (lot_early.id, Decimal("2.000"), Decimal("2.000"), Decimal("0.000")),
        (lot_late.id, Decimal("2.000"), Decimal("2.000"), Decimal("0.000")),
    ]
    sale_mvs = (
        db_session.query(StockMovement)
        .filter_by(document_id=sold.id, type="SALE", product_id=child.id)
        .order_by(StockMovement.id.asc())
        .all()
    )
    assert [(m.batch_id, m.qty_change) for m in sale_mvs] == [
        (lot_early.id, Decimal("-2.000")),
        (lot_late.id, Decimal("-2.000")),
    ]

    # Change live recipe after sale
    recipe = db_session.get(CompositeItem, recipe.id)
    recipe.qty = Decimal("5.000")
    db_session.commit()

    # Partial return 1 of 2 bundles -> restores 2 to LOT-EARLY
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=sale_item.id, qty=Decimal("1.000"))],
        "Return 1 hamper",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, child.id).stock_qty == Decimal("5.000")
    assert db_session.get(ProductBatch, lot_early.id).qty_on_hand == Decimal("2.000")
    assert db_session.get(ProductBatch, lot_late.id).qty_on_hand == Decimal("3.000")

    # Second return 1 of 2 bundles -> restores 2 to LOT-LATE
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=sale_item.id, qty=Decimal("1.000"))],
        "Return 2 hamper",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, child.id).stock_qty == Decimal("7.000")
    assert db_session.get(ProductBatch, lot_early.id).qty_on_hand == Decimal("2.000")
    assert db_session.get(ProductBatch, lot_late.id).qty_on_hand == Decimal("5.000")

    comps = (
        db_session.query(SaleItemComponent)
        .filter_by(sale_item_id=sale_item.id)
        .order_by(SaleItemComponent.id.asc())
        .all()
    )
    assert all(c.qty_returned == c.qty_deducted for c in comps)


@pytest.mark.domain
def test_bundle_batch_tracked_child_expired_blocks_without_override(db_session):
    """R08: selling a bundle with only expired child batch fails closed with ExpiredBatchError."""
    user = _ensure_cashier(db_session)
    child = Product(
        name_en="Expired Yogurt",
        price=Decimal("50.00"),
        stock_qty=Decimal("5.000"),
        barcode="r08-exp",
        tracks_batches=True,
    )
    db_session.add(child)
    db_session.flush()
    lot_exp = ProductBatch(
        product_id=child.id,
        batch_no="LOT-EXP",
        expiry_date=date.today() - timedelta(days=1),
        qty_on_hand=Decimal("5.000"),
        is_active=True,
    )
    db_session.add(lot_exp)
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r08-exp-b", "60.00", [(child, "1.000")])

    sales_before = db_session.query(Sale).count()
    with patch.object(
        ConfigService,
        "get",
        side_effect=lambda k, d=None: False if k == "allow_negative_stock" else ConfigService.get_all().get(k, d),
    ):
        with pytest.raises(ExpiredBatchError):
            _sell(user, [(bundle, 1)], Decimal("60.00"))

    db_session.expire_all()
    assert db_session.query(Sale).count() == sales_before
    assert db_session.query(SaleItemComponent).count() == 0
    assert db_session.get(Product, child.id).stock_qty == Decimal("5.000")
    assert db_session.get(ProductBatch, lot_exp.id).qty_on_hand == Decimal("5.000")


@pytest.mark.domain
def test_bundle_void_restores_components_and_marks_qty_returned(db_session):
    """Voiding a bundle sale restores exact lots from sale_item_components and marks qty_returned == qty_deducted."""
    user = _ensure_cashier(db_session)
    child = Product(
        name_en="Voidable Lot Item",
        price=Decimal("30.00"),
        stock_qty=Decimal("5.000"),
        barcode="r09-void-child",
        tracks_batches=True,
    )
    db_session.add(child)
    db_session.flush()
    lot1 = ProductBatch(
        product_id=child.id,
        batch_no="V1",
        expiry_date=date.today() + timedelta(days=10),
        qty_on_hand=Decimal("2.000"),
        is_active=True,
    )
    lot2 = ProductBatch(
        product_id=child.id,
        batch_no="V2",
        expiry_date=date.today() + timedelta(days=90),
        qty_on_hand=Decimal("3.000"),
        is_active=True,
    )
    db_session.add_all([lot1, lot2])
    db_session.flush()
    bundle, [recipe] = _make_bundle(db_session, "r09-void-b", "90.00", [(child, "3.000")])

    sold = _sell(user, [(bundle, 1)], Decimal("90.00"))
    db_session.expire_all()
    assert db_session.get(ProductBatch, lot1.id).qty_on_hand == Decimal("0.000")
    assert db_session.get(ProductBatch, lot2.id).qty_on_hand == Decimal("2.000")

    # Change live recipe before voiding
    db_session.get(CompositeItem, recipe.id).qty = Decimal("1.000")
    db_session.commit()

    assert TransactionService.void_sale(sold.id, user.id, "Mistake") is True
    db_session.expire_all()
    assert db_session.get(Product, child.id).stock_qty == Decimal("5.000")
    assert db_session.get(ProductBatch, lot1.id).qty_on_hand == Decimal("2.000")
    assert db_session.get(ProductBatch, lot2.id).qty_on_hand == Decimal("3.000")
    comps = db_session.query(SaleItemComponent).all()
    assert len(comps) == 2
    assert all(c.qty_returned == c.qty_deducted for c in comps)


@pytest.mark.domain
def test_bundle_mixed_with_plain_shared_product_void_no_double_restore(db_session):
    """Voiding a sale containing both a bundle and a plain line of the same product restores exact qty once."""
    user = _ensure_cashier(db_session)
    part = Product(name_en="DualUse", price=Decimal("10.00"), stock_qty=Decimal("10.000"), barcode="r09-dual")
    db_session.add(part)
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r09-dual-b", "15.00", [(part, "1.000")])

    # Sell 1 bundle (1 part) + 2 plain parts = 3 parts deducted (10 -> 7)
    sold = _sell(user, [(bundle, 1), (part, 2)], Decimal("35.00"))
    db_session.expire_all()
    assert db_session.get(Product, part.id).stock_qty == Decimal("7.000")

    assert TransactionService.void_sale(sold.id, user.id, "Cancel mixed") is True
    db_session.expire_all()
    assert db_session.get(Product, part.id).stock_qty == Decimal("10.000")
    void_mvs = db_session.query(StockMovement).filter_by(document_id=sold.id, type="VOID", product_id=part.id).all()
    assert sum((m.qty_change for m in void_mvs), Decimal("0.000")) == Decimal("3.000")


@pytest.mark.domain
def test_bundle_fractional_rounding_zero_residue(db_session):
    """Cumulative rounding across 3 partial returns of a multi-lot split leaves zero residue."""
    user = _ensure_cashier(db_session)
    child = Product(
        name_en="Spice",
        price=Decimal("100.00"),
        stock_qty=Decimal("5.000"),
        barcode="r09-spice",
        tracks_batches=True,
    )
    db_session.add(child)
    db_session.flush()
    lot1 = ProductBatch(
        product_id=child.id,
        batch_no="SP-1",
        expiry_date=date.today() + timedelta(days=20),
        qty_on_hand=Decimal("0.600"),
        is_active=True,
    )
    lot2 = ProductBatch(
        product_id=child.id,
        batch_no="SP-2",
        expiry_date=date.today() + timedelta(days=80),
        qty_on_hand=Decimal("4.400"),
        is_active=True,
    )
    db_session.add_all([lot1, lot2])
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r09-spice-b", "40.00", [(child, "0.333")])

    sold = _sell(user, [(bundle, 3)], Decimal("120.00"))
    db_session.expire_all()
    # 3 * 0.333 = 0.999 -> LOT-1: 0.600, LOT-2: 0.399
    assert db_session.get(ProductBatch, lot1.id).qty_on_hand == Decimal("0.000")
    assert db_session.get(ProductBatch, lot2.id).qty_on_hand == Decimal("4.001")

    sale_item_id = db_session.query(SaleItem).filter_by(sale_id=sold.id).one().id
    for idx in range(3):
        RefundService.refund(
            sold.id,
            [RefundLineRequest(sale_item_id=sale_item_id, qty=Decimal("1.000"))],
            f"Part {idx + 1}",
            user.id,
        )

    db_session.expire_all()
    assert db_session.get(Product, child.id).stock_qty == Decimal("5.000")
    assert db_session.get(ProductBatch, lot1.id).qty_on_hand == Decimal("0.600")
    assert db_session.get(ProductBatch, lot2.id).qty_on_hand == Decimal("4.400")
    comps = db_session.query(SaleItemComponent).filter_by(sale_item_id=sale_item_id).all()
    assert all(c.qty_returned == c.qty_deducted for c in comps)


@pytest.mark.domain
def test_bundle_rollback_on_failure_leaves_no_partial_state(db_session):
    """Failure mid-deduction on the second bundle component rolls back sale, movements, and component rows."""
    user = _ensure_cashier(db_session)
    c1 = Product(name_en="Comp1", price=Decimal("10.00"), stock_qty=Decimal("5.000"), barcode="r09-rb1")
    c2 = Product(name_en="Comp2", price=Decimal("10.00"), stock_qty=Decimal("5.000"), barcode="r09-rb2")
    db_session.add_all([c1, c2])
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r09-rb-b", "25.00", [(c1, "1.000"), (c2, "1.000")])

    real_record = StockService.record_movement
    call_count = {"n": 0}

    def fail_on_second(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise RuntimeError("injected stock failure")
        return real_record(*args, **kwargs)

    sales_before = db_session.query(Sale).count()
    mvs_before = db_session.query(StockMovement).count()
    with patch.object(StockService, "record_movement", side_effect=fail_on_second):
        with pytest.raises(RuntimeError, match="injected stock failure"):
            _sell(user, [(bundle, 1)], Decimal("25.00"))

    db_session.expire_all()
    assert db_session.query(Sale).count() == sales_before
    assert db_session.query(StockMovement).count() == mvs_before
    assert db_session.query(SaleItemComponent).count() == 0
    assert db_session.get(Product, c1.id).stock_qty == Decimal("5.000")
    assert db_session.get(Product, c2.id).stock_qty == Decimal("5.000")


@pytest.mark.domain
def test_bundle_legacy_sale_without_components_falls_back_safely(db_session):
    """Pre-migration bundle sale with no sale_item_components rows falls back to StockMovement restoration."""
    user = _ensure_cashier(db_session)
    unit = Product(name_en="LegacyPart", price=Decimal("10.00"), stock_qty=Decimal("5.000"), barcode="r09-leg")
    db_session.add(unit)
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r09-leg-b", "20.00", [(unit, "1.000")])

    sold = _sell(user, [(bundle, 2)], Decimal("40.00"))
    # Simulate pre-migration row state by deleting persisted component rows
    db_session.query(SaleItemComponent).delete()
    db_session.commit()
    db_session.expire_all()

    orig_item_id = db_session.query(SaleItem).filter_by(sale_id=sold.id).one().id
    RefundService.refund(
        sold.id,
        [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("2.000"))],
        "Legacy full return",
        user.id,
    )
    db_session.expire_all()
    assert db_session.get(Product, unit.id).stock_qty == Decimal("5.000")


@pytest.mark.domain
def test_bundle_sale_item_components_check_constraints(db_session):
    """Database check constraints enforce positive qty_per_unit/qty_deducted and 0 <= qty_returned <= qty_deducted."""
    user = _ensure_cashier(db_session)
    unit = Product(name_en="CkPart", price=Decimal("10.00"), stock_qty=Decimal("5.000"), barcode="r09-ck")
    db_session.add(unit)
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r09-ck-b", "20.00", [(unit, "1.000")])
    sold = _sell(user, [(bundle, 1)], Decimal("20.00"))
    si_id = db_session.query(SaleItem).filter_by(sale_id=sold.id).one().id

    bad_rows = [
        SaleItemComponent(
            sale_item_id=si_id,
            child_product_id=unit.id,
            qty_per_unit=Decimal("0.000"),
            qty_deducted=Decimal("1.000"),
            qty_returned=Decimal("0.000"),
        ),
        SaleItemComponent(
            sale_item_id=si_id,
            child_product_id=unit.id,
            qty_per_unit=Decimal("1.000"),
            qty_deducted=Decimal("0.000"),
            qty_returned=Decimal("0.000"),
        ),
        SaleItemComponent(
            sale_item_id=si_id,
            child_product_id=unit.id,
            qty_per_unit=Decimal("1.000"),
            qty_deducted=Decimal("1.000"),
            qty_returned=Decimal("-0.001"),
        ),
        SaleItemComponent(
            sale_item_id=si_id,
            child_product_id=unit.id,
            qty_per_unit=Decimal("1.000"),
            qty_deducted=Decimal("1.000"),
            qty_returned=Decimal("1.001"),
        ),
    ]
    for bad in bad_rows:
        with pytest.raises(IntegrityError):
            with db_session.begin_nested():
                db_session.add(bad)
                db_session.flush()


@pytest.mark.domain
def test_sale_item_components_migration_upgrade_downgrade(tmp_path, monkeypatch):
    """Alembic migration d8e9f0a1b2c3 upgrades cleanly from c7d8e9f0a1b2, downgrades, and re-upgrades on SQLite."""
    db_path = tmp_path / "test_r09_migration.db"
    uri = f"sqlite:///{db_path}"
    monkeypatch.setattr(Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Config, "DB_URI", uri)

    cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", uri)
    cfg.attributes["configure_logger"] = False

    engine = create_engine(uri)
    try:
        Base.metadata.create_all(engine)
        command.stamp(cfg, "head")
        command.downgrade(cfg, "c7d8e9f0a1b2")
        assert "sale_item_components" not in set(inspect(engine).get_table_names())

        command.upgrade(cfg, "head")
        insp = inspect(engine)
        assert "sale_item_components" in set(insp.get_table_names())
        cols = {c["name"] for c in insp.get_columns("sale_item_components")}
        assert {
            "id",
            "sale_item_id",
            "child_product_id",
            "batch_id",
            "qty_per_unit",
            "qty_deducted",
            "qty_returned",
        } <= cols
        indexes = {i["name"] for i in insp.get_indexes("sale_item_components")}
        assert {
            "ix_sale_item_components_sale_item_id",
            "ix_sale_item_components_child_product_id",
            "ix_sale_item_components_batch_id",
        } <= indexes
        checks = {c["name"] for c in insp.get_check_constraints("sale_item_components")}
        assert {
            "ck_sale_item_components_qty_per_unit_pos",
            "ck_sale_item_components_qty_deducted_pos",
            "ck_sale_item_components_qty_returned_nonneg",
            "ck_sale_item_components_qty_returned_le_deducted",
        } <= checks

        command.downgrade(cfg, "c7d8e9f0a1b2")
        assert "sale_item_components" not in set(inspect(engine).get_table_names())

        command.upgrade(cfg, "head")
        assert "sale_item_components" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


@pytest.mark.domain
def test_sale_item_components_for_update_pg_sql_has_no_outer_join(db_session):
    """Both void_sale and RefundService.refund emit PostgreSQL-valid FOR UPDATE SQL without LEFT OUTER JOIN."""
    user = _ensure_cashier(db_session)
    unit = Product(name_en="PgSqlPart", price=Decimal("10.00"), stock_qty=Decimal("10.000"), barcode="r09-pg")
    db_session.add(unit)
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r09-pg-b", "20.00", [(unit, "1.000")])
    sale1 = _sell(user, [(bundle, 1)], Decimal("20.00"))
    sale2 = _sell(user, [(bundle, 1)], Decimal("20.00"))

    real_get = db_session.get
    captured: list[tuple[str, dict]] = []
    label = {"name": ""}

    def mock_get(entity, ident, **kwargs):
        if entity is Sale and kwargs.get("with_for_update") is True:
            captured.append((label["name"], kwargs))
        return real_get(entity, ident, **kwargs)

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False
        with patch.object(db_session, "get", side_effect=mock_get):
            label["name"] = "refund"
            orig_item_id = db_session.query(SaleItem).filter_by(sale_id=sale1.id).one().id
            RefundService.refund(
                sale1.id,
                [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
                "PG SQL check",
                user.id,
            )
            label["name"] = "void"
            assert TransactionService.void_sale(sale2.id, user.id, "PG SQL check") is True

    assert {lbl for lbl, _ in captured} == {"refund", "void"}
    pg_dialect = postgresql.dialect()
    for lbl, kw in captured:
        stmt = select(Sale).where(Sale.id == 1).with_for_update()
        if kw.get("options"):
            stmt = stmt.options(*kw["options"])
        sql = str(stmt.compile(dialect=pg_dialect))
        assert "FOR UPDATE" in sql, f"{lbl}: missing FOR UPDATE in {sql}"
        assert "LEFT OUTER JOIN" not in sql, f"{lbl}: PG rejects FOR UPDATE on outer join: {sql}"


@pytest.mark.domain
def test_product_for_update_pg_sql_has_no_outer_join(db_session):
    """Product row-locks in _check_stock, _move_stock, and _restore_single_stock compile PG-safe FOR UPDATE SQL."""
    from cbpos.core.services.transaction_service import _PRODUCT_LOCK_OPTIONS

    pg_dialect = postgresql.dialect()
    direct_sql = str(
        select(Product)
        .where(Product.id.in_([1, 2]))
        .options(*_PRODUCT_LOCK_OPTIONS)
        .with_for_update()
        .compile(dialect=pg_dialect)
    )
    assert "FOR UPDATE" in direct_sql
    assert "LEFT OUTER JOIN" not in direct_sql

    user = _ensure_cashier(db_session)
    unit = Product(name_en="PgLockPart", price=Decimal("10.00"), stock_qty=Decimal("10.000"), barcode="r09-pglock")
    db_session.add(unit)
    db_session.flush()
    bundle, _ = _make_bundle(db_session, "r09-pglock-b", "20.00", [(unit, "1.000")])

    real_get = db_session.get
    real_query = db_session.query
    captured_stmts: list[tuple[str, str]] = []

    def mock_get(entity, ident, **kwargs):
        if entity is Product and kwargs.get("with_for_update") is True:
            stmt = select(Product).where(Product.id == ident).with_for_update()
            if kwargs.get("options"):
                stmt = stmt.options(*kwargs["options"])
            captured_stmts.append(("get", str(stmt.compile(dialect=pg_dialect))))
        return real_get(entity, ident, **kwargs)

    class _QueryProxy:
        def __init__(self, q):
            self._q = q

        def __getattr__(self, name):
            attr = getattr(self._q, name)
            if not callable(attr):
                return attr

            def _wrapped(*args, **kwargs):
                res = attr(*args, **kwargs)
                if name == "with_for_update":
                    captured_stmts.append(("query", str(res.statement.compile(dialect=pg_dialect))))
                if hasattr(res, "statement"):
                    return _QueryProxy(res)
                return res

            return _wrapped

    def mock_query(*entities, **kwargs):
        q = real_query(*entities, **kwargs)
        if len(entities) == 1 and entities[0] is Product:
            return _QueryProxy(q)
        return q

    with patch("cbpos.core.database.Database.get_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        mock_db.return_value.__exit__.return_value = False
        with (
            patch.object(db_session, "get", side_effect=mock_get),
            patch.object(db_session, "query", side_effect=mock_query),
        ):
            sold = _sell(user, [(bundle, 1)], Decimal("20.00"))
            orig_item_id = real_query(SaleItem).filter_by(sale_id=sold.id).one().id
            RefundService.refund(
                sold.id,
                [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
                "PG lock check",
                user.id,
            )

    sources = [src for src, _ in captured_stmts]
    assert sources.count("query") >= 1
    assert sources.count("get") >= 2
    for src, sql in captured_stmts:
        assert "FOR UPDATE" in sql, f"{src}: missing FOR UPDATE in {sql}"
        assert "LEFT OUTER JOIN" not in sql, f"{src}: PG rejects FOR UPDATE on outer join: {sql}"


@pytest.mark.postgres
def test_sale_item_components_postgres_upgrade_and_bundle_refund(pg_engine):
    """Verify migration d8e9f0a1b2c3, R08 FEFO split, and R09 partial refund on live PostgreSQL."""
    schema = "test_r09_" + uuid4().hex
    with pg_engine.begin() as conn:
        conn.execute(CreateSchema(schema))
    url = pg_engine.url.update_query_dict({"options": f"-csearch_path={schema}"})
    shop_engine = create_engine(url)
    Session = sessionmaker(bind=shop_engine, autocommit=False, autoflush=False, expire_on_commit=False)

    old_db = Database()
    old_engine, old_session_local, old_mode = old_db.engine, old_db.SessionLocal, old_db._db_mode
    try:
        cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
        cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
        cfg.attributes["configure_logger"] = False

        Base.metadata.create_all(shop_engine)
        command.stamp(cfg, "head")
        command.downgrade(cfg, "c7d8e9f0a1b2")
        assert "sale_item_components" not in set(inspect(shop_engine).get_table_names())

        command.upgrade(cfg, "head")
        assert "sale_item_components" in set(inspect(shop_engine).get_table_names())

        old_db.engine = shop_engine
        old_db.SessionLocal = Session
        old_db._db_mode = "network"

        with Session() as s:
            user = _ensure_cashier(s)
            child = Product(
                name_en="PG Milk",
                price=Decimal("100.00"),
                stock_qty=Decimal("5.000"),
                barcode="pg-r08-milk",
                tracks_batches=True,
            )
            s.add(child)
            s.flush()
            lot1 = ProductBatch(
                product_id=child.id,
                batch_no="PG-L1",
                expiry_date=date.today() + timedelta(days=15),
                qty_on_hand=Decimal("2.000"),
                is_active=True,
            )
            lot2 = ProductBatch(
                product_id=child.id,
                batch_no="PG-L2",
                expiry_date=date.today() + timedelta(days=90),
                qty_on_hand=Decimal("3.000"),
                is_active=True,
            )
            s.add_all([lot1, lot2])
            s.flush()
            bundle, [recipe] = _make_bundle(s, "pg-r08-pack", "220.00", [(child, "2.000")])
            user_id = user.id
            lot1_id = lot1.id
            lot2_id = lot2.id
            recipe_id = recipe.id
            sold = _sell(user, [(bundle, 2)], Decimal("440.00"))
            sold_id = sold.id
            s.expire_all()
            assert s.get(ProductBatch, lot1_id).qty_on_hand == Decimal("0.000")
            assert s.get(ProductBatch, lot2_id).qty_on_hand == Decimal("1.000")

            s.get(CompositeItem, recipe_id).qty = Decimal("4.000")
            s.commit()

            orig_item_id = s.query(SaleItem).filter_by(sale_id=sold_id).one().id
            s.rollback()
            RefundService.refund(
                sold_id,
                [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
                "PG partial 1",
                user_id,
            )
            s.expire_all()
            assert s.get(ProductBatch, lot1_id).qty_on_hand == Decimal("2.000")
            assert s.get(ProductBatch, lot2_id).qty_on_hand == Decimal("1.000")
            s.rollback()

            RefundService.refund(
                sold_id,
                [RefundLineRequest(sale_item_id=orig_item_id, qty=Decimal("1.000"))],
                "PG partial 2",
                user_id,
            )
            s.expire_all()
            assert s.get(ProductBatch, lot1_id).qty_on_hand == Decimal("2.000")
            assert s.get(ProductBatch, lot2_id).qty_on_hand == Decimal("3.000")

        command.downgrade(cfg, "c7d8e9f0a1b2")
        assert "sale_item_components" not in set(inspect(shop_engine).get_table_names())
        command.upgrade(cfg, "head")
        assert "sale_item_components" in set(inspect(shop_engine).get_table_names())
    finally:
        old_db.engine = old_engine
        old_db.SessionLocal = old_session_local
        old_db._db_mode = old_mode
        shop_engine.dispose()
        with pg_engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
