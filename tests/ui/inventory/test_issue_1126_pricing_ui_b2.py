"""UI regression tests for #1126 AU12 Batch 2."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QDate, Qt, QTime

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, PriceList, Product, Promotion, Role, Unit, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.price_board_service import PriceBoardItem
from cbpos.core.services.price_list_service import PriceListService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.unit_service import UnitService
from cbpos.i18n import _t
from cbpos.ui.dialogs.bulk_price_adjust_dialog import RULE_MARGIN_OVER_COST, BulkPriceAdjustDialog
from cbpos.ui.dialogs.price_board_dialog import PriceBoardDialog
from cbpos.ui.dialogs.price_list_dialog import PriceListDialog
from cbpos.ui.dialogs.promotion_dialog import PromotionDialog
from cbpos.ui.dialogs.set_item_price_dialog import SetItemPriceDialog
from cbpos.ui.dialogs.unit_manager import UnitManagerDialog
from cbpos.ui.views.pricelist_view import PriceListView, _validity
from cbpos.ui.views.promotion_view import PromotionView

pytestmark = pytest.mark.usefixtures("qapp")


def _sfx() -> str:
    return uuid.uuid4().hex[:8]


def _make_editor(db_session) -> User:
    perm = db_session.query(Permission).filter(Permission.code == Permissions.INVENTORY_EDIT).first()
    if perm is None:
        perm = Permission(code=Permissions.INVENTORY_EDIT, description="Edit inventory")
        db_session.add(perm)
        db_session.flush()
    role = Role(name=f"B2UIRole_{_sfx()}", permissions=[perm])
    db_session.add(role)
    db_session.flush()
    user = User(username=f"b2_ui_{_sfx()}", pin_hash=f"pin_{_sfx()}", role_id=role.id, is_active=True)
    db_session.add(user)
    db_session.flush()
    return user


class TestW05SetItemPriceDialogUI:
    @pytest.mark.parametrize("bad_text", ["0.001", "1e-4", "0", "0.00"])
    def test_issue_1126_w05_rejects_bad_input_via_ok_and_return(self, qtbot, bad_text):
        dlg = SetItemPriceDialog("Sugar", Decimal("100.00"))
        qtbot.addWidget(dlg)
        dlg.price_input.setText(bad_text)

        with patch("cbpos.ui.dialogs.set_item_price_dialog.QMessageBox.warning") as mock_warn:
            dlg.btn_ok.click()
            assert dlg.result() == 0
            assert mock_warn.call_count == 1

            dlg.price_input.returnPressed.emit()
            assert dlg.result() == 0
            assert mock_warn.call_count == 2

    def test_issue_1126_w05_accepts_one_cent(self, qtbot):
        dlg = SetItemPriceDialog("Sugar", Decimal("100.00"))
        qtbot.addWidget(dlg)
        dlg.price_input.setText("0.01")
        with patch("cbpos.ui.dialogs.set_item_price_dialog.QMessageBox.warning") as mock_warn:
            dlg.btn_ok.click()
        mock_warn.assert_not_called()
        assert dlg.result() == 1
        assert dlg.get_price() == Decimal("0.01")


class TestA01A02PriceListDialogDates:
    def test_issue_1126_a01_exclusive_midnight_displays_inclusive_and_repeated_saves_idempotent(self, qtbot):
        pl = PriceList(
            name=f"A01Dlg_{_sfx()}",
            start_date=datetime(2026, 1, 1, 0, 0, 0),
            end_date=datetime(2026, 2, 1, 0, 0, 0),
            is_active=True,
        )
        # Display converts exclusive Feb 1 midnight back to Jan 31
        assert "31" in _validity(pl) and "2026" in _validity(pl)

        for _ in range(3):
            dlg = PriceListDialog(price_list=pl)
            qtbot.addWidget(dlg)
            assert dlg.end_date.date() == QDate(2026, 1, 31)
            _name, start, end, _active = dlg.get_data()
            assert start == datetime(2026, 1, 1, 0, 0, 0)
            assert end == datetime(2026, 2, 1, 0, 0, 0)
            pl.start_date, pl.end_date = start, end

    def test_issue_1126_a01_preserves_explicit_noon_timestamp_on_unchanged_save(self, qtbot):
        pl = PriceList(
            name=f"A01Noon_{_sfx()}",
            start_date=datetime(2026, 1, 1, 9, 30, 0),
            end_date=datetime(2026, 1, 31, 12, 0, 0),
            is_active=True,
        )
        dlg = PriceListDialog(price_list=pl)
        qtbot.addWidget(dlg)
        assert dlg.end_date.date() == QDate(2026, 1, 31)
        _, start, end, _ = dlg.get_data()
        assert start == datetime(2026, 1, 1, 9, 30, 0)
        assert end == datetime(2026, 1, 31, 12, 0, 0)

    @pytest.mark.parametrize(
        ("start_dt", "end_dt"),
        [
            (None, None),
            (datetime(2026, 1, 1, 0, 0, 0), None),
            (None, datetime(2026, 2, 1, 0, 0, 0)),
            (datetime(2026, 1, 1, 0, 0, 0), datetime(2026, 2, 1, 0, 0, 0)),
        ],
    )
    def test_issue_1126_a02_round_trips_all_four_open_bound_combinations(self, qtbot, start_dt, end_dt):
        pl = PriceList(name=f"A02_{_sfx()}", start_date=start_dt, end_date=end_dt, is_active=True)
        dlg = PriceListDialog(price_list=pl)
        qtbot.addWidget(dlg)
        dlg.name_input.setText(f"{pl.name}_Renamed")
        name, out_start, out_end, _ = dlg.get_data()
        assert name == f"{pl.name}_Renamed"
        assert out_start == start_dt
        assert out_end == end_dt


class TestA03A04A07Opt39Opt40BulkAdjustDialog:
    def test_issue_1126_a03_caps_percent_off_at_100_and_flags_zero_outcome(self, db_session, qtbot):
        p = Product(barcode=f"BA03-{_sfx()}", name_en="Freeable", price=Decimal("100.00"), cost=Decimal("0.00"))
        db_session.add(p)
        db_session.commit()
        pl = PriceListService().create_price_list(f"BA03_{_sfx()}")

        dlg = BulkPriceAdjustDialog(pl.id, pl.name, selected_product_ids=[p.id])
        qtbot.addWidget(dlg)
        assert dlg.spin_value.maximum() == 100.0

        # 100% off produces 0.00 and must be flagged/confirmed even with unknown cost
        dlg.spin_value.setValue(100.0)
        assert dlg.current_preview_items[0].new_list_price == Decimal("0.00")
        assert dlg.below_cost_count == 1
        assert not dlg.banner_below_cost.isHidden()

        # Switching to MARGIN_OVER_COST allows > 100%
        dlg.combo_rule_type.setCurrentIndex(dlg.combo_rule_type.findData(RULE_MARGIN_OVER_COST))
        assert dlg.spin_value.maximum() == 1000.0

    def test_issue_1126_a07_failed_preview_distinct_from_empty_and_offers_retry(self, db_session, qtbot):
        p = Product(barcode=f"BA07-{_sfx()}", name_en="Item", price=Decimal("100.00"), cost=Decimal("50.00"))
        db_session.add(p)
        db_session.commit()
        pl = PriceListService().create_price_list(f"BA07_{_sfx()}")

        dlg = BulkPriceAdjustDialog(pl.id, pl.name, selected_product_ids=[p.id])
        qtbot.addWidget(dlg)

        with patch.object(dlg.price_list_service, "calculate_preview", side_effect=RuntimeError("DB timeout")):
            dlg.refresh_preview()

        assert not dlg.btn_apply.isEnabled()
        assert not dlg.btn_retry_preview.isHidden()
        assert not dlg.banner_preview_error.isHidden()

        # Retry succeeds and re-enables Apply
        dlg.btn_retry_preview.click()
        assert dlg.btn_retry_preview.isHidden()
        assert dlg.banner_preview_error.isHidden()
        assert dlg.btn_apply.isEnabled()

    def test_issue_1126_opt39_and_opt40_sql_count_and_single_refresh(self, db_session, qtbot):
        products = [
            Product(barcode=f"O39-{i}-{_sfx()}", name_en=f"P{i}", price=Decimal("100.00"), cost=Decimal("50.00"))
            for i in range(5)
        ]
        inactive = Product(
            barcode=f"O39X-{_sfx()}",
            name_en="Inactive",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            is_active=False,
        )
        db_session.add_all([*products, inactive])
        db_session.commit()
        pl = PriceListService().create_price_list(f"O39_{_sfx()}")

        with patch.object(ProductService, "get_all_products") as mock_get_all:
            dlg = BulkPriceAdjustDialog(pl.id, pl.name, selected_product_ids=[products[0].id])
            qtbot.addWidget(dlg)
            mock_get_all.assert_not_called()

        assert dlg.table_preview.rowCount() == 1
        assert "5" in dlg.radio_all.text()

        # OPT-40: toggling Selected -> All and All -> Selected calls calculate_preview once each
        with patch.object(
            dlg.price_list_service, "calculate_preview", wraps=dlg.price_list_service.calculate_preview
        ) as spy:
            dlg.radio_all.setChecked(True)
            assert spy.call_count == 1
            dlg.radio_selected.setChecked(True)
            assert spy.call_count == 2


class TestT23A08A10PromotionsUI:
    def test_issue_1126_t23_overnight_allowed_and_equal_rejected(self, qtbot, db_session):
        dlg = PromotionDialog()
        qtbot.addWidget(dlg)
        dlg.name_input.setText("Night Offer")
        dlg.value_input.setValue(15)
        dlg.chk_daily_window.setChecked(True)
        dlg.daily_start_time.setTime(QTime(22, 0))
        dlg.daily_end_time.setTime(QTime(4, 0))

        # Next-day indicator visible for overnight window
        assert not dlg.lbl_next_day.isHidden()

        with patch("cbpos.ui.dialogs.promotion_dialog.QMessageBox.warning") as mock_warn:
            dlg.validate_and_accept()
        mock_warn.assert_not_called()
        assert dlg.result() == 1

        # Equal endpoints still rejected
        dlg2 = PromotionDialog()
        qtbot.addWidget(dlg2)
        dlg2.name_input.setText("Same Time")
        dlg2.value_input.setValue(15)
        dlg2.chk_daily_window.setChecked(True)
        dlg2.daily_start_time.setTime(QTime(14, 0))
        dlg2.daily_end_time.setTime(QTime(14, 0))
        with patch("cbpos.ui.dialogs.promotion_dialog.QMessageBox.warning") as mock_warn:
            dlg2.validate_and_accept()
        mock_warn.assert_called_once()
        assert dlg2.result() == 0

    def test_issue_1126_a08_status_distinguishes_excluded_weekday_and_outside_hours(self):
        # Monday 2026-10-12 10:00
        promo_tue = Promotion(
            name="TueOnly",
            type="PERCENTAGE",
            value=Decimal("10"),
            start_time=datetime(2026, 10, 1, 0, 0),
            end_time=datetime(2026, 10, 31, 0, 0),
            days_of_week="1",  # Tuesday only
            is_active=True,
        )
        with patch("cbpos.ui.views.promotion_view.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 10, 12, 10, 0)
            label, _ = PromotionView._get_promotion_status(promo_tue)
        assert label != _t("common.active")

    def test_issue_1126_a10_preserves_and_displays_seconds_precision(self, qtbot, db_session):
        start = datetime(2026, 10, 1, 9, 0, 48)
        end = datetime(2026, 10, 2, 18, 30, 15)
        promo = Promotion(
            name="Precise",
            type="PERCENTAGE",
            value=Decimal("10"),
            start_time=start,
            end_time=end,
            is_active=True,
        )
        dlg = PromotionDialog(promotion=promo)
        qtbot.addWidget(dlg)
        assert "ss" in dlg.start_dt.displayFormat()
        assert "ss" in dlg.end_dt.displayFormat()
        data = dlg.get_data()
        assert data["start_time"] == start
        assert data["end_time"] == end


class TestC13C14UnitManagerUI:
    def test_issue_1126_c13_filter_hiding_selected_row_clears_selection(self, db_session, qtbot, monkeypatch):
        editor = _make_editor(db_session)
        AuthService._current_user = editor
        monkeypatch.setattr("cbpos.ui.dialogs.unit_manager.catalog_is_read_only", lambda: False)

        u1 = Unit(name=f"Metres_{_sfx()}", abbreviation="m", decimal_places=2, is_active=True)
        u2 = Unit(name=f"Litres_{_sfx()}", abbreviation="L", decimal_places=3, is_active=True)
        db_session.add_all([u1, u2])
        db_session.commit()

        dlg = UnitManagerDialog()
        qtbot.addWidget(dlg)
        # Select Metres
        metres_row = next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 1).text() == u1.name)
        dlg.table.setCurrentCell(metres_row, 1)
        assert dlg._editing_id == u1.id

        # Filter to Litres (hides Metres) -> selection must clear!
        dlg.txt_search.setText("Litres")
        assert dlg._editing_id is None
        assert not dlg.btn_delete.isEnabled()

        # Filter to nonsense (0 matches)
        dlg.txt_search.setText("ZZZZ_NO_MATCH")
        assert dlg._editing_id is None
        assert not dlg.btn_delete.isEnabled()
        assert dlg.btn_reactivate.isHidden()

    def test_issue_1126_c14_ui_rename_sends_only_changed_fields(self, db_session, qtbot, monkeypatch):
        editor = _make_editor(db_session)
        AuthService._current_user = editor
        monkeypatch.setattr("cbpos.ui.dialogs.unit_manager.catalog_is_read_only", lambda: False)

        unit = Unit(name=f"MetresOld_{_sfx()}", abbreviation="m", decimal_places=2, is_active=True)
        db_session.add(unit)
        db_session.commit()

        dlg = UnitManagerDialog()
        qtbot.addWidget(dlg)
        row = next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 1).text() == unit.name)
        dlg.table.setCurrentCell(row, 1)

        # Concurrent edit changes abbr and precision
        UnitService.update(unit.id, abbreviation="mt", decimal_places=3, acting_user_id=editor.id)

        # User renames only
        dlg.txt_name.setText(f"MetersNew_{_sfx()}")
        dlg._save_unit()

        fresh = UnitService.get_by_id(unit.id)
        assert fresh.abbreviation == "mt"
        assert fresh.decimal_places == 3


class TestOpt31Opt32PriceBoardDialog:
    def _items(self, n: int) -> list[PriceBoardItem]:
        return [
            PriceBoardItem(
                id=i + 1,
                name_en=f"Item {i}",
                name_si=None,
                name_ta=None,
                barcode=f"PB{i:04}",
                current_price=Decimal("100.00"),
                version_id=1,
            )
            for i in range(n)
        ]

    def test_issue_1126_opt31_collect_updates_is_linear_in_rows(self, qtbot):
        class _CountingItem(PriceBoardItem):
            reads = 0

            @property
            def id(self):
                type(self).reads += 1
                return self._id

            @id.setter
            def id(self, v):
                self._id = v

        def _measure(n: int) -> int:
            _CountingItem.reads = 0
            items = [
                _CountingItem(
                    id=i + 1,
                    name_en=f"P{i}",
                    name_si=None,
                    name_ta=None,
                    barcode=f"B{i}",
                    current_price=Decimal("10.00"),
                    version_id=1,
                )
                for i in range(n)
            ]
            dlg = PriceBoardDialog(acting_user_id=1, initial_items=items)
            qtbot.addWidget(dlg)
            with patch("cbpos.ui.dialogs.price_board_dialog.QMessageBox.information"):
                dlg._execute_save()
            return _CountingItem.reads

        r20 = _measure(20)
        r40 = _measure(40)
        assert r40 <= r20 * 2 + 10, f"Expected linear ID reads, got r20={r20}, r40={r40}"

    def test_issue_1126_opt32_styling_does_not_recurse_summary_and_tracks_changed_ids(self, qtbot):
        dlg = PriceBoardDialog(acting_user_id=1, initial_items=self._items(10))
        qtbot.addWidget(dlg)

        with patch.object(dlg, "_update_summary", wraps=dlg._update_summary) as spy:
            cell = dlg.table.item(0, 3)
            cell.setData(Qt.ItemDataRole.UserRole, Decimal("125.00"))
            assert spy.call_count == 1
            assert dlg._changed_ids == {1}

            # Reverting to original price clears changed_ids
            cell.setData(Qt.ItemDataRole.UserRole, Decimal("100.00"))
            assert spy.call_count == 2
            assert dlg._changed_ids == set()


class TestOpt38Opt41PriceListView:
    def test_issue_1126_opt38_and_opt41_minimal_loads_and_in_place_refresh(self, db_session, qtbot):
        products = [
            Product(barcode=f"PLV-{i}-{_sfx()}", name_en=f"Prod {i:02}", price=Decimal("100.00"), cost=Decimal("50.00"))
            for i in range(5)
        ]
        db_session.add_all(products)
        db_session.commit()
        service = PriceListService()
        pl = service.create_price_list(f"PLV_{_sfx()}")
        service.set_item_price(pl.id, products[0].id, Decimal("90.00"))

        view = PriceListView()
        qtbot.addWidget(view)
        view.show()
        with patch.object(PriceListService, "get_items") as mock_get_items:
            view._open_by_id(pl.id)
            mock_get_items.assert_not_called()

        # Single item price edit must NOT call get_all_products or load_lists
        fake_dlg = MagicMock()
        fake_dlg.exec.return_value = 1
        fake_dlg.get_price.return_value = Decimal("85.00")
        with (
            patch("cbpos.ui.views.pricelist_view.SetItemPriceDialog", return_value=fake_dlg),
            patch.object(ProductService, "get_all_products") as mock_prods,
            patch.object(view, "load_lists") as mock_load_lists,
        ):
            view._edit_item_price_row(0)
            mock_prods.assert_not_called()
            mock_load_lists.assert_not_called()

        assert view.table.item(0, 3).data(Qt.ItemDataRole.UserRole) == Decimal("85.00")
        assert view._price_map[products[0].id] == Decimal("85.00")
