"""AU04 regression tests for StockService, StockCountService, BatchService: G02, D22, D29, W11, OPT-10."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest

from cbpos.core.constants.status import DocumentStatus, MovementType
from cbpos.core.models import Product, ProductBatch, StockMovement
from cbpos.core.services.batch_service import BatchService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.inventory_service import InventoryService
from cbpos.core.services.stock_count_service import StockCountService
from cbpos.core.services.stock_service import StockService
from tests.helpers.stock_take import stock_user


class TestG02CountedStockCountExactlyOnce:
    def test_g02_approve_counted_applies_exactly_once(self, db_session):
        user = stock_user(db_session, "g02_mgr_approve")
        product = Product(
            barcode="G02-P1",
            name_en="Counted Once",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("10.000"),
        )
        db_session.add(product)
        db_session.flush()

        sc = StockCountService.create_stock_count(user.id)
        item = StockCountService.add_single_item(sc.id, product.id)
        StockCountService.update_count(item.id, Decimal("8.000"))
        StockCountService.finalize_count(sc.id)

        # Simulate restart by expiring identity map
        db_session.expire_all()
        approved = StockCountService.approve_and_apply(sc.id, user.id)
        assert approved.status == DocumentStatus.COMPLETED

        # Second approve must fail cleanly without duplicating stock adjustment
        with pytest.raises(ValueError, match="COUNTED"):
            StockCountService.approve_and_apply(sc.id, user.id)

        # Void after approve must also fail
        with pytest.raises(ValueError, match="DRAFT or COUNTED"):
            StockCountService.void_stock_count(sc.id)

        db_session.expire_all()
        assert db_session.get(Product, product.id).stock_qty == Decimal("8.000")
        assert db_session.query(StockMovement).filter_by(document_id=sc.id).count() == 1

    def test_g02_void_counted_succeeds_once_and_blocks_approve(self, db_session):
        user = stock_user(db_session, "g02_mgr_void")
        product = Product(
            barcode="G02-P2",
            name_en="Voided Count",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("10.000"),
        )
        db_session.add(product)
        db_session.flush()

        sc = StockCountService.create_stock_count(user.id)
        item = StockCountService.add_single_item(sc.id, product.id)
        StockCountService.update_count(item.id, Decimal("5.000"))
        StockCountService.finalize_count(sc.id)

        db_session.expire_all()
        voided = StockCountService.void_stock_count(sc.id)
        assert voided.status == DocumentStatus.VOID

        with pytest.raises(ValueError, match="DRAFT or COUNTED"):
            StockCountService.void_stock_count(sc.id)
        with pytest.raises(ValueError, match="COUNTED"):
            StockCountService.approve_and_apply(sc.id, user.id)

        db_session.expire_all()
        assert db_session.get(Product, product.id).stock_qty == Decimal("10.000")
        assert db_session.query(StockMovement).filter_by(document_id=sc.id).count() == 0

    def test_g02_failed_approve_rolls_back_status_to_counted(self, db_session, monkeypatch):
        user = stock_user(db_session, "g02_mgr_rollback")
        product = Product(
            barcode="G02-P3",
            name_en="Rollback Count",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("10.000"),
        )
        db_session.add(product)
        db_session.flush()

        sc = StockCountService.create_stock_count(user.id)
        item = StockCountService.add_single_item(sc.id, product.id)
        StockCountService.update_count(item.id, Decimal("7.000"))
        StockCountService.finalize_count(sc.id)

        def _boom(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(StockService, "record_movement", staticmethod(_boom))
        with pytest.raises(RuntimeError, match="boom"):
            StockCountService.approve_and_apply(sc.id, user.id)

        db_session.expire_all()
        assert StockCountService.get_stock_count(sc.id).status == DocumentStatus.COUNTED
        assert db_session.get(Product, product.id).stock_qty == Decimal("10.000")


class TestW11StockHistoryPagination:
    def test_w11_pages_deterministically_by_timestamp_and_id(self, db_session):
        user = stock_user(db_session, "w11_user")
        product = Product(
            barcode="W11-P1",
            name_en="Paginated Item",
            price=Decimal("50.00"),
            stock_qty=Decimal("0.000"),
        )
        db_session.add(product)
        db_session.flush()

        same_ts = datetime(2026, 6, 1, 12, 0, 0)
        created_ids = []
        bal = Decimal("0.000")
        for _i in range(1, 8):
            bal += Decimal("1.000")
            m = StockMovement(
                product_id=product.id,
                user_id=user.id,
                timestamp=same_ts,
                qty_change=Decimal("1.000"),
                balance_after=bal,
                type=MovementType.PURCHASE,
            )
            db_session.add(m)
            db_session.flush()
            created_ids.append(m.id)
        db_session.commit()

        p1, total1 = StockService.get_history_page(product.id, limit=3, offset=0)
        p2, total2 = StockService.get_history_page(product.id, limit=3, offset=3)
        p3, total3 = StockService.get_history_page(product.id, limit=3, offset=6)

        assert (total1, total2, total3) == (7, 7, 7)
        seen_ids = [m.id for m in (*p1, *p2, *p3)]
        assert seen_ids == list(reversed(created_ids))
        assert [m.balance_after for m in (*p1, *p2, *p3)] == [Decimal(str(i)) for i in range(7, 0, -1)]


class TestOPT10NegativeStockSingleSetting:
    def test_opt10_deduction_does_not_call_config_get_all(self, db_session):
        user = stock_user(db_session, "opt10_user")
        product = Product(
            barcode="OPT10-P1",
            name_en="Fast Deduct",
            price=Decimal("10.00"),
            stock_qty=Decimal("100.000"),
        )
        db_session.add(product)
        db_session.commit()

        with (
            patch.object(ConfigService, "get_all", side_effect=AssertionError("get_all must not be called")),
            patch.object(ConfigService, "get", return_value=False) as mock_get,
        ):
            StockService.record_movement(product.id, Decimal("-1"), MovementType.SALE, user.id)
            StockService.record_movement(product.id, Decimal("-2"), MovementType.SALE, user.id)

        assert any(call.args == ("allow_negative_stock",) for call in mock_get.call_args_list)


class TestD22AndD29ServiceSupport:
    def test_d22_include_zero_stock_returns_depleted_active_lot(self, db_session):
        prod = Product(
            barcode="D22-SVC",
            name_en="Lot Item",
            price=Decimal("100.00"),
            stock_qty=Decimal("5.000"),
            tracks_batches=True,
        )
        db_session.add(prod)
        db_session.flush()
        active_ok = ProductBatch(product_id=prod.id, batch_no="OK", qty_on_hand=Decimal("5.000"), is_active=True)
        active_zero = ProductBatch(product_id=prod.id, batch_no="ZERO", qty_on_hand=Decimal("0.000"), is_active=True)
        inactive = ProductBatch(product_id=prod.id, batch_no="OFF", qty_on_hand=Decimal("0.000"), is_active=False)
        db_session.add_all([active_ok, active_zero, inactive])
        db_session.commit()

        removal_lots = {b.batch_no for b in BatchService.get_batches_for_product(prod.id, include_zero_stock=False)}
        addition_lots = {b.batch_no for b in BatchService.get_batches_for_product(prod.id, include_zero_stock=True)}
        assert removal_lots == {"OK"}
        assert addition_lots == {"OK", "ZERO"}

    def test_d29_adjust_stock_exposes_committed_balance_after_commit(self, db_session):
        user = stock_user(db_session, "d29_user")
        from cbpos.core.constants.permissions import ADMIN_ROLE_NAME
        from cbpos.core.models import Role

        admin_role = db_session.query(Role).filter_by(name=ADMIN_ROLE_NAME).first()
        if not admin_role:
            admin_role = Role(name=ADMIN_ROLE_NAME, access_level=9)
            db_session.add(admin_role)
            db_session.flush()
        user.role_id = admin_role.id
        prod = Product(barcode="D29-SVC", name_en="Commit Bal", price=Decimal("50.00"), stock_qty=Decimal("10.000"))
        db_session.add(prod)
        db_session.commit()

        movement = InventoryService().adjust_stock(prod.id, Decimal("4.000"), "FOUND", user.id)
        assert movement.balance_after == Decimal("14.000")
