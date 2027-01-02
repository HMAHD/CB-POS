"""Regression tests for AU14 B02 & B05 in SaleHistoryDialog."""

from unittest.mock import patch

import pytest

from cbpos.i18n import _t
from cbpos.ui.dialogs.sale_history_dialog import SaleHistoryDialog


@pytest.fixture
def dialog(qapp, db_session):
    with patch("cbpos.ui.workers.start_background_job"):
        dlg = SaleHistoryDialog()
    yield dlg
    dlg.deleteLater()


def test_b02_sale_history_all_date_scope_visible_and_restored(dialog):
    """Non-empty search pauses period chips and reveals all-date scope banner; clearing restores chip."""
    with patch("cbpos.ui.workers.start_background_job"):
        dialog.search_input.setText("INV-100")
        dialog._load_sales()
        assert dialog.lbl_search_scope.isHidden() is False
        assert all(not b.isChecked() for b in dialog._filter_buttons.values())

        dialog._filter_buttons["this_week"].click()
        assert dialog._active_filter == "this_week"
        assert dialog.lbl_search_scope.isHidden() is False

        dialog.search_input.clear()
        dialog._load_sales()
        assert dialog.lbl_search_scope.isHidden() is True
        assert dialog._filter_buttons["this_week"].isChecked() is True


def test_b05_sale_history_error_state_distinct_from_empty_with_retry(dialog):
    """Failed load shows error banner + Retry instead of 'No sales found'; empty success restores normal empty state."""
    dialog._load_gen = 1
    dialog._on_sales_loaded(1, [], {}, "db offline")

    assert dialog.error_banner.isHidden() is False
    assert dialog.btn_retry.isHidden() is False
    assert _t("sale_history.no_sales_found") not in dialog.lbl_record_count.text()

    # Clicking Retry triggers a reload
    with patch("cbpos.ui.workers.start_background_job") as mock_start:
        dialog.btn_retry.click()
        mock_start.assert_called_once()
        assert dialog._load_gen == 2

    # Successful empty response clears error banner and shows ordinary empty state
    dialog._load_gen = 2
    dialog._on_sales_loaded(2, [], {}, "")
    assert dialog.error_banner.isHidden() is True
    assert dialog.lbl_record_count.text() == _t("sale_history.no_sales_found")
    assert dialog.sales_table.item(0, 0).text() == _t("sale_history.no_sales_found")


def test_b04_sale_history_filter_and_retry_stop_debounce_timer(dialog, qtbot):
    """Clicking a filter chip or Retry stops the pending debounce timer so only one load fires."""
    with patch("cbpos.ui.workers.start_background_job") as mock_start:
        dialog.search_input.setText("INV-42")
        assert dialog._search_timer.isActive() is True

        dialog._filter_buttons["yesterday"].click()
        assert dialog._search_timer.isActive() is False
        assert mock_start.call_count == 1

        qtbot.wait(400)
        assert mock_start.call_count == 1

        # Same guarantee when Retry is clicked while debounce timer is pending
        mock_start.reset_mock()
        dialog.search_input.setText("INV-43")
        assert dialog._search_timer.isActive() is True
        dialog.btn_retry.click()
        assert dialog._search_timer.isActive() is False
        assert mock_start.call_count == 1
        qtbot.wait(400)
        assert mock_start.call_count == 1
