"""AU04 UI regression tests for StockTakeView: G02, G03, OPT-26."""

from datetime import datetime
from decimal import Decimal

import pytest
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.models import Product, ProductBatch, StockCount, StockCountItem
from cbpos.core.services.stock_count_service import StockCountService
from cbpos.ui.views.stock_take_view import StockCountItemModel, StockTakeView
from tests.helpers.stock_take import stock_user

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture
def fresh_reads(db_session, monkeypatch):
    original = StockCountService.get_stock_count

    def _get(stock_count_id):
        db_session.expunge_all()
        return original(stock_count_id)

    monkeypatch.setattr(StockCountService, "get_stock_count", staticmethod(_get))


@pytest.fixture
def quiet_dialogs(monkeypatch):
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)


class TestG02ReviewCountedAfterRestart:
    def test_g02_manager_can_review_and_approve_counted_from_history(self, db_session, fresh_reads, quiet_dialogs):
        mgr = stock_user(db_session, "g02_ui_mgr", [Permissions.STOCK_TAKE_CREATE, Permissions.STOCK_TAKE_APPROVE])
        product = Product(
            barcode="G02-UI-1",
            name_en="Finalized Item",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("10.000"),
        )
        db_session.add(product)
        db_session.flush()
        product_id = product.id

        sc = StockCountService.create_stock_count(mgr.id)
        sc_id = sc.id
        sc_num = sc.document_number
        item = StockCountService.add_single_item(sc_id, product_id)
        StockCountService.update_count(item.id, Decimal("8.000"))
        StockCountService.finalize_count(sc_id)

        # Simulate restart: fresh view instance
        view = StockTakeView()
        try:
            view.set_user(mgr)
            view.tabs.setCurrentWidget(view.history_tab)
            row = next(
                r for r in range(view.history_table.rowCount()) if view.history_table.item(r, 0).text() == sc_num
            )
            view.history_table.selectRow(row)

            assert view.btn_hist_review.isEnabled()
            view.btn_hist_review.click()

            assert view.tabs.currentWidget() is view.new_count_tab
            assert view.current_stock_count.id == sc_id
            assert view.btn_approve.isEnabled()
            assert view.btn_void.isEnabled()
            assert not view.btn_finalize.isEnabled()
            # Table must be read-only for COUNTED review
            assert not view.item_model._editable

            view.btn_approve.click()
            db_session.expire_all()
            assert StockCountService.get_stock_count(sc_id).status == DocumentStatus.COMPLETED
            assert db_session.get(Product, product_id).stock_qty == Decimal("8.000")
            assert view.current_stock_count is None
        finally:
            view.deleteLater()

    def test_g02_unauthorized_user_cannot_review_counted(self, db_session, fresh_reads, quiet_dialogs):
        mgr = stock_user(db_session, "g02_owner", [Permissions.STOCK_TAKE_CREATE, Permissions.STOCK_TAKE_APPROVE])
        product = Product(barcode="G02-UI-2", name_en="Denied Review", price=Decimal("100"), stock_qty=Decimal("5"))
        db_session.add(product)
        db_session.flush()
        sc = StockCountService.create_stock_count(mgr.id)
        item = StockCountService.add_single_item(sc.id, product.id)
        StockCountService.update_count(item.id, Decimal("4"))
        StockCountService.finalize_count(sc.id)

        viewer = stock_user(db_session, "g02_viewer", [Permissions.STOCK_TAKE_VIEW])
        view = StockTakeView()
        try:
            view.set_user(viewer)
            view.tabs.setCurrentWidget(view.history_tab)
            row = next(
                r
                for r in range(view.history_table.rowCount())
                if view.history_table.item(r, 0).text() == sc.document_number
            )
            view.history_table.selectRow(row)
            assert not view.btn_hist_review.isEnabled()
        finally:
            view.deleteLater()


class TestG03MultiBatchScanPrompt:
    def test_g03_scanning_lot2_prompts_and_leaves_lot1_unchanged(
        self, db_session, fresh_reads, quiet_dialogs, monkeypatch
    ):
        user = stock_user(db_session, "g03_user")
        prod = Product(
            barcode="G03-MULTI",
            name_en="Multi Lot Syrup",
            price=Decimal("200.00"),
            cost=Decimal("100.00"),
            stock_qty=Decimal("15.000"),
            tracks_batches=True,
        )
        db_session.add(prod)
        db_session.flush()
        b1 = ProductBatch(product_id=prod.id, batch_no="LOT-1", qty_on_hand=Decimal("10.000"), is_active=True)
        b2 = ProductBatch(product_id=prod.id, batch_no="LOT-2", qty_on_hand=Decimal("5.000"), is_active=True)
        db_session.add_all([b1, b2])
        db_session.commit()
        b1_id, b2_id = b1.id, b2.id

        sc = StockCountService.create_stock_count(user.id)
        sc_id = sc.id
        StockCountService.add_single_item(sc_id, prod.id, batch_id=b1_id)
        StockCountService.add_single_item(sc_id, prod.id, batch_id=b2_id)

        view = StockTakeView()
        try:
            view.set_user(user)
            view.resume_draft_count(sc_id)

            choices = iter([b1_id, b2_id, None])
            monkeypatch.setattr(view, "_choose_batch_for_count", lambda _p, _batches: next(choices))

            # Scan lot 1
            assert view._count_product("G03-MULTI") is True
            # Scan lot 2
            assert view._count_product("G03-MULTI") is True
            # Cancel scan 3 -> leaves both unchanged
            assert view._count_product("G03-MULTI") is False

            db_session.expire_all()
            items = {i.batch_id: i.counted_qty for i in StockCountService.get_stock_count(sc_id).items}
            assert items[b1_id] == Decimal("1.000")
            assert items[b2_id] == Decimal("1.000")
        finally:
            view.deleteLater()


class TestOPT26IncrementalRowScan:
    def test_opt26_repeat_scan_updates_single_row_without_full_reload(self, db_session, fresh_reads, quiet_dialogs):
        user = stock_user(db_session, "opt26_user")
        prods = [
            {
                "barcode": f"OPT26-{i:04d}",
                "name_en": f"Product {i:04d}",
                "price": Decimal("10.00"),
                "cost": Decimal("5.00"),
                "stock_qty": Decimal("10.000"),
            }
            for i in range(500)
        ]
        db_session.bulk_insert_mappings(Product, prods)
        db_session.flush()
        sc = StockCount(
            document_number="STK-OPT26",
            type="stock_count",
            date=datetime.now(),
            user_id=user.id,
            status=DocumentStatus.DRAFT,
            total_variance_value=Decimal("0.00"),
        )
        db_session.add(sc)
        db_session.flush()
        p_ids = [
            pid for (pid,) in db_session.query(Product.id).filter(Product.barcode.like("OPT26-%")).order_by(Product.id)
        ]
        db_session.bulk_insert_mappings(
            StockCountItem,
            [{"stock_count_id": sc.id, "product_id": pid, "expected_qty": Decimal("10.000")} for pid in p_ids],
        )
        db_session.commit()

        view = StockTakeView()
        try:
            view.set_user(user)
            view.resume_draft_count(sc.id)

            reloads = 0
            orig_reload = view._reload_items

            def _count_reload():
                nonlocal reloads
                reloads += 1
                return orig_reload()

            view._reload_items = _count_reload

            assert view.item_model.find_row(p_ids[-1], None) == 499
            assert view._count_product("OPT26-0499") is True
            assert view._count_product("OPT26-0499") is True
            assert reloads == 0

            row = view.item_model.find_row(p_ids[-1], None)
            assert view.item_model.items[row].counted_qty == Decimal("2.000")
            assert view.item_model.index(row, StockCountItemModel.COL_COUNTED).data() == "2"
        finally:
            view.deleteLater()


class TestHistoryReviewI18n:
    @pytest.mark.parametrize("lang", ["en", "si", "ta"])
    def test_hist_btn_review_translated_in_all_languages(
        self, db_session, fresh_reads, quiet_dialogs, monkeypatch, lang
    ):
        from cbpos.i18n import _t, get_language, set_language

        prev_lang = get_language()
        set_language(lang)
        try:
            mgr = stock_user(
                db_session, f"g02_i18n_{lang}", [Permissions.STOCK_TAKE_CREATE, Permissions.STOCK_TAKE_APPROVE]
            )
            product = Product(
                barcode=f"G02-I18N-{lang}",
                name_en="I18n Review Item",
                price=Decimal("100.00"),
                stock_qty=Decimal("5.000"),
            )
            db_session.add(product)
            db_session.flush()
            sc = StockCountService.create_stock_count(mgr.id)
            item = StockCountService.add_single_item(sc.id, product.id)
            StockCountService.update_count(item.id, Decimal("4.000"))
            StockCountService.finalize_count(sc.id)

            view = StockTakeView()
            try:
                view.set_user(mgr)
                # Initial construction + retranslation path
                expected = _t("stock_take.hist_btn_review")
                assert expected != "stock_take.hist_btn_review"
                assert expected.strip() != ""
                assert view.btn_hist_review.text() == expected
                view.retranslate_ui()
                assert view.btn_hist_review.text() == expected

                # History context menu path (also exercises Icons.SUCCESS instead of missing Icons.CHECK)
                view.tabs.setCurrentWidget(view.history_tab)
                row = next(
                    r
                    for r in range(view.history_table.rowCount())
                    if view.history_table.item(r, 0).text() == sc.document_number
                )
                captured_actions = []

                class _FakeMenu:
                    def exec(self, _pos):
                        pass

                def _capture_menu(actions, *args, **kwargs):
                    captured_actions.extend(actions)
                    return _FakeMenu()

                monkeypatch.setattr("cbpos.ui.views.stock_take_view.build_menu", _capture_menu)
                pos = view.history_table.visualRect(view.history_table.model().index(row, 0)).center()
                view.show_history_context_menu(pos)

                labels = [a.label for a in captured_actions if a.visible]
                assert "stock_take.hist_btn_review" not in labels
                assert expected in labels

                # Ensure all AU04 stock_take / stock_adjust / stock_history keys resolve cleanly
                for key, kwargs in (
                    ("stock_take.review_failed", {}),
                    ("stock_take.select_batch_prompt", {"name": "Rice"}),
                    ("stock_adjust.stock_changed_refresh", {}),
                    ("stock_history.page_empty", {}),
                    ("stock_history.page_range", {"start": 1, "end": 50, "total": 55}),
                ):
                    translated = _t(key, **kwargs)
                    assert translated != key
                    assert translated.strip() != ""
            finally:
                view.deleteLater()
        finally:
            set_language(prev_lang)


class TestMeasuredItemStatsRefresh:
    def test_scanning_new_measured_item_updates_stats_and_disables_finalize(
        self, db_session, fresh_reads, quiet_dialogs
    ):
        from cbpos.i18n import _t

        user = stock_user(
            db_session, "meas_stats_user", [Permissions.STOCK_TAKE_CREATE, Permissions.STOCK_TAKE_APPROVE]
        )
        unit_item = Product(
            barcode="MEAS-UNIT-1",
            name_en="Biscuit Pack",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("5.000"),
            is_weighted=False,
        )
        measured_item = Product(
            barcode="MEAS-KG-1",
            name_en="Loose Rice",
            price=Decimal("250.00"),
            cost=Decimal("200.00"),
            stock_qty=Decimal("10.000"),
            is_weighted=True,
        )
        db_session.add_all([unit_item, measured_item])
        db_session.flush()

        sc = StockCountService.create_stock_count(user.id)
        item = StockCountService.add_single_item(sc.id, unit_item.id)
        StockCountService.update_count(item.id, Decimal("5.000"))

        view = StockTakeView()
        try:
            view.set_user(user)
            view.resume_draft_count(sc.id)
            assert view.lbl_items.text() == _t("stock_take.items_count", count=1)
            assert view.lbl_counted.text() == _t("stock_take.counted_progress", counted=1, total=1)
            assert view.btn_finalize.isEnabled()

            # Scan a brand-new measured item (added uncounted; awaits manual weight entry)
            assert view._count_product("MEAS-KG-1") is True
            assert view.lbl_items.text() == _t("stock_take.items_count", count=2)
            assert view.lbl_counted.text() == _t("stock_take.counted_progress", counted=1, total=2)
            assert not view.btn_finalize.isEnabled()
        finally:
            view.deleteLater()
