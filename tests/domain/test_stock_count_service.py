import itertools
from decimal import Decimal

import pytest

from cbpos.core.constants.status import MovementType
from cbpos.core.models import Category, Product, ProductBatch, StockCountItem, StockMovement
from cbpos.core.services.stock_count_service import StockCountService
from cbpos.core.services.stock_service import StockService
from tests.helpers.stock_take import stock_user

_test_counter = itertools.count(1)


def _next_suffix():
    return f"{next(_test_counter):04d}"


@pytest.fixture
def count_setup(db_session):
    suffix = _next_suffix()
    user = stock_user(db_session, f"user_stk_{suffix}")
    product = Product(
        barcode=f"STK-{suffix}",
        name_en=f"Counted Product {suffix}",
        price=Decimal("100.00"),
        cost=Decimal("50.00"),
        stock_qty=Decimal("10.000"),
    )
    db_session.add_all([user, product])
    db_session.commit()
    return user, product


class TestStockCountIssue861:
    def test_issue_861_sale_during_count_not_double_counted(self, count_setup, db_session):
        """#861: Load (10), sell 3, count shelf at 7, finalize, approve -> stock is 7."""
        user, product = count_setup
        sc = StockCountService.create_stock_count(user_id=user.id)
        item = StockCountService.add_single_item(sc.id, product.id)
        assert item.expected_qty == Decimal("10.000")

        # Sell 3 during the day
        StockService.record_movement(product.id, Decimal("-3"), MovementType.SALE, user.id)
        db_session.expire_all()
        p = db_session.get(Product, product.id)
        assert p.stock_qty == Decimal("7.000")

        # Count shelf at 7 (first count)
        updated_item = StockCountService.update_count(item.id, Decimal("7.000"))
        assert updated_item.expected_qty == Decimal("7.000")
        assert updated_item.counted_qty == Decimal("7.000")
        assert updated_item.variance_qty == Decimal("0.000")

        StockCountService.finalize_count(sc.id)
        StockCountService.approve_and_apply(sc.id, user.id)

        db_session.expire_all()
        refreshed = db_session.get(Product, product.id)
        assert refreshed.stock_qty == Decimal("7.000")

    def test_issue_861_grn_during_count_not_doubled(self, count_setup, db_session):
        """#861: Load (10), GRN 5, count shelf at 15, finalize, approve -> stock is 15."""
        user, product = count_setup
        sc = StockCountService.create_stock_count(user_id=user.id)
        item = StockCountService.add_single_item(sc.id, product.id)
        assert item.expected_qty == Decimal("10.000")

        # GRN received 5 during the day
        StockService.record_movement(product.id, Decimal("5"), MovementType.PURCHASE, user.id)
        db_session.expire_all()
        p = db_session.get(Product, product.id)
        assert p.stock_qty == Decimal("15.000")

        # Count shelf at 15 (first count)
        updated_item = StockCountService.update_count(item.id, Decimal("15.000"))
        assert updated_item.expected_qty == Decimal("15.000")
        assert updated_item.counted_qty == Decimal("15.000")
        assert updated_item.variance_qty == Decimal("0.000")

        StockCountService.finalize_count(sc.id)
        StockCountService.approve_and_apply(sc.id, user.id)

        db_session.expire_all()
        refreshed = db_session.get(Product, product.id)
        assert refreshed.stock_qty == Decimal("15.000")

    def test_issue_861_sale_after_counting_kept(self, count_setup, db_session):
        """#861: Load 10, count 10, sell 3 after counting, approve -> stock is 7."""
        user, product = count_setup
        sc = StockCountService.create_stock_count(user_id=user.id)
        item = StockCountService.add_single_item(sc.id, product.id)

        # Count shelf at 10
        updated_item = StockCountService.update_count(item.id, Decimal("10.000"))
        assert updated_item.expected_qty == Decimal("10.000")
        assert updated_item.variance_qty == Decimal("0.000")

        # Sell 3 after counting
        StockService.record_movement(product.id, Decimal("-3"), MovementType.SALE, user.id)
        db_session.expire_all()
        p = db_session.get(Product, product.id)
        assert p.stock_qty == Decimal("7.000")

        StockCountService.finalize_count(sc.id)
        StockCountService.approve_and_apply(sc.id, user.id)

        db_session.expire_all()
        refreshed = db_session.get(Product, product.id)
        assert refreshed.stock_qty == Decimal("7.000")

    def test_issue_861_approve_never_fails_insufficient_stock(self, count_setup, db_session):
        """#861: Variance adjustment never fails with Insufficient Stock on approve."""
        user, product = count_setup
        sc = StockCountService.create_stock_count(user_id=user.id)
        item = StockCountService.add_single_item(sc.id, product.id)

        # Count shelf at 2 (variance is -8)
        updated_item = StockCountService.update_count(item.id, Decimal("2.000"))
        assert updated_item.expected_qty == Decimal("10.000")
        assert updated_item.variance_qty == Decimal("-8.000")

        # Sell 5 after count, reducing stock to 5
        StockService.record_movement(product.id, Decimal("-5"), MovementType.SALE, user.id)
        db_session.expire_all()
        p = db_session.get(Product, product.id)
        assert p.stock_qty == Decimal("5.000")

        StockCountService.finalize_count(sc.id)
        # Even though 5 - 8 = -3, approval must succeed without raising Insufficient Stock
        StockCountService.approve_and_apply(sc.id, user.id)

        db_session.expire_all()
        refreshed = db_session.get(Product, product.id)
        assert refreshed.stock_qty == Decimal("-3.000")

    def test_issue_861_increment_count_snapshots_expected_qty_on_first_count(self, count_setup, db_session):
        """#861: increment_count on uncounted item snapshots expected_qty from current product stock."""
        user, product = count_setup
        sc = StockCountService.create_stock_count(user_id=user.id)
        item = StockCountService.add_single_item(sc.id, product.id)

        # Product stock changes before count
        StockService.record_movement(product.id, Decimal("-4"), MovementType.SALE, user.id)

        # First count via increment_count
        updated = StockCountService.increment_count(item.id, Decimal("1.000"))
        assert updated.expected_qty == Decimal("6.000")
        assert updated.counted_qty == Decimal("1.000")
        assert updated.variance_qty == Decimal("-5.000")


def test_category_then_all_applies_each_lot_once(count_setup, db_session):
    user, product = count_setup
    product.tracks_batches = True
    product.category = Category(name="Counted items")
    lot = ProductBatch(product_id=product.id, batch_no="B1", qty_on_hand=Decimal(10))
    db_session.add(lot)
    db_session.commit()
    count = StockCountService.create_stock_count(user.id)
    assert StockCountService.add_all_products(count.id, product.category_id) == 1
    row = db_session.query(StockCountItem).filter_by(stock_count_id=count.id).one()
    StockCountService.update_count(row.id, Decimal(9))
    assert StockCountService.add_all_products(count.id) == 0
    StockCountService.finalize_count(count.id)
    StockCountService.approve_and_apply(count.id, user.id)
    db_session.expire_all()
    assert product.stock_qty == lot.qty_on_hand == Decimal(9)
    assert db_session.query(StockMovement).filter_by(document_id=count.id).one().qty_change == -1


def test_load_adds_only_missing_lots(count_setup, db_session):
    user, product = count_setup
    product.tracks_batches = True
    lots = [ProductBatch(product_id=product.id, batch_no=str(i), qty_on_hand=Decimal(5)) for i in range(2)]
    db_session.add_all(lots)
    db_session.commit()
    count = StockCountService.create_stock_count(user.id)
    StockCountService.add_single_item(count.id, product.id, lots[0].id)
    assert StockCountService.add_all_products(count.id) == 1
    assert StockCountService.add_all_products(count.id) == 0
    assert sorted(i.batch_id for i in StockCountService.get_stock_count(count.id).items) == sorted(
        lot.id for lot in lots
    )


@pytest.mark.parametrize("counted", [False, True])
@pytest.mark.parametrize("tracked", [False, True])
def test_legacy_duplicate_blocks_posting(count_setup, db_session, counted, tracked):
    user, product = count_setup
    product.tracks_batches = tracked
    if tracked:
        db_session.add(ProductBatch(product_id=product.id, batch_no="L", qty_on_hand=Decimal(10)))
    db_session.commit()
    count = StockCountService.create_stock_count(user.id)
    item = StockCountService.add_single_item(count.id, product.id)
    StockCountService.update_count(item.id, Decimal(9))
    if counted:
        StockCountService.finalize_count(count.id)
    db_session.add(
        StockCountItem(
            stock_count_id=count.id,
            product_id=product.id,
            batch_id=item.batch_id,
            expected_qty=10,
            counted_qty=9,
            variance_qty=-1,
        )
    )
    db_session.commit()
    db_session.expire_all()
    with pytest.raises(ValueError, match="already in this stock count"):
        if counted:
            StockCountService.approve_and_apply(count.id, user.id)
        else:
            StockCountService.finalize_count(count.id)
    db_session.expire_all()
    assert product.stock_qty == 10
    assert not db_session.query(StockMovement).filter_by(document_id=count.id).count()


@pytest.mark.parametrize("explicit", [False, True])
def test_product_line_cannot_overlap_a_lot(count_setup, db_session, explicit):
    user, product = count_setup
    count = StockCountService.create_stock_count(user.id)
    item = StockCountService.add_single_item(count.id, product.id)
    StockCountService.update_count(item.id, Decimal(9))
    product.tracks_batches = True
    lot = ProductBatch(product_id=product.id, batch_no="B1", qty_on_hand=Decimal(10))
    db_session.add(lot)
    db_session.commit()
    assert StockCountService.add_all_products(count.id) == 0
    with pytest.raises(ValueError, match="already in this stock count"):
        StockCountService.add_single_item(count.id, product.id, lot.id if explicit else None)
    assert len(StockCountService.get_stock_count(count.id).items) == 1
    with pytest.raises(ValueError, match="stock_count_tracking_changed"):
        StockCountService.finalize_count(count.id)
    assert StockCountService.get_stock_count(count.id).status == "DRAFT"


@pytest.mark.parametrize(("size", "queries"), [(12, 1), (501, 2)])
def test_bulk_load_fetches_active_lots_together(count_setup, db_session, size, queries):
    from sqlalchemy import event

    user, _ = count_setup
    for index in range(size):
        product = Product(
            barcode=f"LOT-{index}",
            name_en=f"Tracked {index}",
            tracks_batches=True,
            price=Decimal(1),
            stock_qty=Decimal(1),
        )
        product.batches = [ProductBatch(batch_no="L", qty_on_hand=Decimal(1))]
        db_session.add(product)
    db_session.commit()
    count = StockCountService.create_stock_count(user.id)
    reads = []

    def record_reads(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT") and "FROM product_batches" in statement:
            reads.append(statement)

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", record_reads)
    try:
        assert StockCountService.add_all_products(count.id) == size + 1
    finally:
        event.remove(bind, "before_cursor_execute", record_reads)
    assert len(reads) == queries
