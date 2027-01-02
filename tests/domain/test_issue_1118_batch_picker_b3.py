"""Domain regression tests for #1118 AU04 Batch 3 (Z02, D27, OPT-37)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Product, ProductBatch, Role, User
from cbpos.core.services.batch_service import BatchService, InsufficientStockError
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.inventory_service import InventoryService


@pytest.fixture
def stock_adjust_user(db_session):
    perm = db_session.query(Permission).filter_by(code=Permissions.INVENTORY_STOCK_ADJUST).first()
    if not perm:
        perm = Permission(
            code=Permissions.INVENTORY_STOCK_ADJUST,
            description="Adjust stock",
            group="Inventory",
        )
        db_session.add(perm)
    role = Role(name="AU04B3StockRole", permissions=[perm])
    user = User(username="au04_b3_stock_user", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


def test_issue_1118_z02_effective_batch_mrp_inherited_explicit_zero():
    """effective_batch_mrp preserves explicit zero, explicit price, and falls back only on None."""
    assert BatchService.effective_batch_mrp(None, Decimal("100.00")) == Decimal("100.00")
    assert BatchService.effective_batch_mrp(Decimal("125.50"), Decimal("100.00")) == Decimal("125.50")
    assert BatchService.effective_batch_mrp(Decimal("0.00"), Decimal("100.00")) == Decimal("0.00")
    assert BatchService.effective_batch_mrp(None, None) == Decimal("0.00")


def test_issue_1118_opt37_differing_mrps_projects_without_loading_batch_objects(db_session):
    """Checking differing MRPs plus fetching picker batches loads at most 20 ProductBatch objects."""
    prod = Product(
        barcode="OPT37-20-LOTS",
        name_en="Twenty Lot Product",
        price=Decimal("100.00"),
        cost=Decimal("60.00"),
        stock_qty=Decimal("20.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.flush()

    today = date.today()
    for i in range(20):
        # Mix inherited (None), explicit (120.00), and explicit zero (0.00)
        if i == 0:
            mrp = None
        elif i == 1:
            mrp = Decimal("0.00")
        elif i < 10:
            mrp = Decimal("100.00")
        else:
            mrp = Decimal("120.00")
        db_session.add(
            ProductBatch(
                product_id=prod.id,
                batch_no=f"OPT37-{i:02d}",
                expiry_date=today + timedelta(days=30 + (19 - i)),
                mrp=mrp,
                qty_on_hand=Decimal("1.000"),
                is_active=True,
            )
        )
    db_session.commit()
    db_session.expire_all()

    loaded_ids: list[int] = []

    def _on_load(target, context):
        loaded_ids.append(target.id)

    event.listen(ProductBatch, "load", _on_load)
    try:
        mrps = BatchService.get_active_differing_mrps(prod.id, session=db_session)
        batches = BatchService.get_batches_for_product(prod.id, session=db_session)
    finally:
        event.remove(ProductBatch, "load", _on_load)

    assert mrps == [Decimal("0.00"), Decimal("100.00"), Decimal("120.00")]
    assert len(batches) == 20
    assert len(loaded_ids) <= 20
    # FEFO expiry order preserved
    expiries = [b.expiry_date for b in batches]
    assert expiries == sorted(expiries)
    # Final stock validation preserved
    with pytest.raises(InsufficientStockError):
        BatchService.allocate_fefo_stock(
            prod.id,
            Decimal("21.000"),
            allow_negative_stock=False,
            session=db_session,
        )


def test_issue_1118_d27_blocks_enable_tracking_on_unallocated_discrepancy(db_session, stock_adjust_user):
    """Disabling tracking, removing 2 of 4 units, and re-enabling tracking must fail without negative lots."""
    ConfigService.set("allow_negative_stock", False)
    prod = Product(
        barcode="D27-FOUR-LOTS",
        name_en="D27 Four Lot Item",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        stock_qty=Decimal("4.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.flush()

    lots = [
        ProductBatch(
            product_id=prod.id,
            batch_no=f"D27-L{i}",
            expiry_date=date.today() + timedelta(days=30 + i),
            mrp=Decimal("100.00"),
            qty_on_hand=Decimal("1.000"),
            is_active=True,
        )
        for i in range(1, 5)
    ]
    db_session.add_all(lots)
    db_session.commit()

    inv = InventoryService()
    inv.update_product(prod.id, {"tracks_batches": False})
    inv.adjust_stock(prod.id, Decimal("-2.000"), "DAMAGED", stock_adjust_user.id)

    db_session.refresh(prod)
    assert prod.tracks_batches is False
    assert prod.stock_qty == Decimal("2.000")

    # Attempting to re-enable tracking with unallocated -2 discrepancy must raise
    with pytest.raises(ValueError, match=r"discrepancy|Allocate|exceed"):
        inv.update_product(prod.id, {"tracks_batches": True})

    # No partial state committed: tracking still False, no RECONCILE lot, no negative lot
    db_session.expire_all()
    prod_after = db_session.get(Product, prod.id)
    assert prod_after.tracks_batches is False
    assert prod_after.stock_qty == Decimal("2.000")

    all_batches = db_session.query(ProductBatch).filter_by(product_id=prod.id).all()
    assert len(all_batches) == 4
    assert all(b.batch_no != "RECONCILE" for b in all_batches)
    assert all(b.qty_on_hand >= Decimal("0.000") for b in all_batches)

    # Also verify auto_commit=False session does not leave product.tracks_batches dirty on failure
    with pytest.raises(ValueError, match=r"discrepancy|Allocate|exceed"):
        inv.update_product(prod.id, {"tracks_batches": True}, session=db_session)
    assert prod_after.tracks_batches is False

    # Once discrepancy is explicitly allocated to lots (sum == stock_qty == 2), enabling succeeds
    lots_fresh = db_session.query(ProductBatch).filter_by(product_id=prod.id).order_by(ProductBatch.id.asc()).all()
    lots_fresh[0].qty_on_hand = Decimal("0.000")
    lots_fresh[1].qty_on_hand = Decimal("0.000")
    db_session.commit()

    inv.update_product(prod.id, {"tracks_batches": True})
    db_session.refresh(prod_after)
    assert prod_after.tracks_batches is True

    selectable = BatchService.get_batches_for_product(prod.id, session=db_session)
    selectable_qty = sum((b.qty_on_hand for b in selectable), Decimal("0.000"))
    assert selectable_qty == prod_after.stock_qty == Decimal("2.000")
    assert all(b.qty_on_hand >= Decimal("0.000") for b in selectable)


def test_issue_1118_d27_blocks_opening_batch_going_negative(db_session, stock_adjust_user):
    """Enabling tracking when an OPENING batch cannot absorb negative discrepancy must fail closed."""
    prod = Product(
        barcode="D27-OPENING-NEG",
        name_en="D27 Opening Batch Item",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        stock_qty=Decimal("4.000"),
        tracks_batches=True,
    )
    db_session.add(prod)
    db_session.flush()

    db_session.add_all(
        [
            ProductBatch(
                product_id=prod.id,
                batch_no="OPENING",
                expiry_date=None,
                mrp=Decimal("100.00"),
                qty_on_hand=Decimal("1.000"),
                is_active=True,
            ),
            ProductBatch(
                product_id=prod.id,
                batch_no="LOT-2",
                expiry_date=date.today() + timedelta(days=30),
                mrp=Decimal("100.00"),
                qty_on_hand=Decimal("3.000"),
                is_active=True,
            ),
        ]
    )
    db_session.commit()

    inv = InventoryService()
    inv.update_product(prod.id, {"tracks_batches": False})
    inv.adjust_stock(prod.id, Decimal("-2.000"), "DAMAGED", stock_adjust_user.id)

    with pytest.raises(ValueError, match=r"discrepancy|Allocate|exceed"):
        inv.update_product(prod.id, {"tracks_batches": True})

    db_session.expire_all()
    opening = db_session.query(ProductBatch).filter_by(product_id=prod.id, batch_no="OPENING").one()
    assert opening.qty_on_hand == Decimal("1.000")
    assert db_session.get(Product, prod.id).tracks_batches is False


def test_issue_1118_d27_blocks_enable_tracking_with_negative_stock_and_no_batches(db_session):
    """Negative stock_qty with zero batches must fail closed without creating a negative OPENING lot."""
    prod = Product(
        barcode="D27-NEG-EMPTY",
        name_en="D27 Negative No Batches",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        stock_qty=Decimal("-2.000"),
        tracks_batches=False,
    )
    db_session.add(prod)
    db_session.commit()

    inv = InventoryService()
    with pytest.raises(ValueError, match=r"negative"):
        inv.update_product(prod.id, {"tracks_batches": True})

    db_session.expire_all()
    prod_after = db_session.get(Product, prod.id)
    assert prod_after.tracks_batches is False
    assert db_session.query(ProductBatch).filter_by(product_id=prod.id).count() == 0

    # Direct call to create_synthetic_opening_batch must also fail closed
    prod_after.tracks_batches = True
    with pytest.raises(ValueError, match=r"negative"):
        BatchService.create_synthetic_opening_batch(prod_after, session=db_session)
    assert db_session.query(ProductBatch).filter_by(product_id=prod.id).count() == 0
