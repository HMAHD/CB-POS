"""Regression tests for AU14 V10, V11, V12 in LabelPrintDialog."""

from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.services.config_service import ConfigService
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.dialogs.label_print_dialog import LabelPrintDialog


def _make_product(pid: int = 1, name: str = "Ceylon Tea", barcode: str = "4006381333931"):
    p = MagicMock()
    p.id = pid
    p.name_en = name
    p.name_si = ""
    p.name_ta = ""
    p.barcode = barcode
    p.price = Decimal("250.00")
    p.get_display_name = lambda lang="en": name
    return p


@pytest.fixture
def dialog(qapp):
    dlg = LabelPrintDialog()
    dlg.show()
    yield dlg
    dlg.deleteLater()


def test_v10_blank_or_invalid_custom_fields_show_error_and_block_print(dialog):
    """Blank or non-numeric custom width/height must NOT silently fall back to 50x30."""
    p = _make_product()
    dialog.label_items = [{"product": p, "quantity": 1}]
    dialog._refresh_table()

    idx_custom = dialog.combo_size.findData("custom")
    dialog.combo_size.setCurrentIndex(idx_custom)

    with patch.object(PrintWorker, "add_job") as mock_add_job:
        for w, h in [("", "30"), ("50", ""), ("", ""), ("abc", "30"), ("50", "xyz")]:
            dialog.input_width.setText(w)
            dialog.input_height.setText(h)
            assert dialog.btn_print.isEnabled() is False, f"Expected disabled for ({w!r}, {h!r})"
            assert dialog.lbl_dimension_error.isVisible() is True, f"Expected inline error for ({w!r}, {h!r})"
            # Even direct call / Ctrl+P must be blocked
            dialog._print_labels()
            mock_add_job.assert_not_called()

        # Restoring valid numbers re-enables printing
        dialog.input_width.setText("50")
        dialog.input_height.setText("30")
        assert dialog.btn_print.isEnabled() is True
        assert dialog.lbl_dimension_error.isVisible() is False


def test_v11_overflow_barcode_warns_before_enqueueing(dialog, monkeypatch):
    """When a barcode exceeds narrower of label and printer width, warn before enqueueing."""
    monkeypatch.setattr(
        ConfigService,
        "get",
        classmethod(lambda cls, k, d=None: "58mm" if k == "paper_width" else ConfigService.DEFAULTS.get(k, d)),
    )
    p = _make_product(barcode="VERY-LONG-SKU-1234567890-ABCDEFGH")
    dialog.label_items = [{"product": p, "quantity": 1}]
    dialog._refresh_table()
    dialog.combo_size.setCurrentIndex(dialog.combo_size.findData("40x25"))

    assert dialog.lbl_dimension_error.isVisible() is True

    with (
        patch.object(PrintWorker, "add_job", return_value="job-overflow") as mock_add_job,
        patch(
            "cbpos.ui.dialogs.label_print_dialog.QMessageBox.warning",
            return_value=QMessageBox.StandardButton.No,
        ) as mock_warn,
    ):
        dialog._print_labels()
        mock_warn.assert_called_once()
        mock_add_job.assert_not_called()

    with (
        patch.object(PrintWorker, "add_job", return_value="job-overflow-ok") as mock_add_job,
        patch(
            "cbpos.ui.dialogs.label_print_dialog.QMessageBox.warning",
            return_value=QMessageBox.StandardButton.Yes,
        ),
    ):
        dialog._print_labels()
        mock_add_job.assert_called_once()


def test_v12_reports_original_submitted_count_after_queue_mutation(dialog):
    """Altering or clearing the queue before job completion still reports the submitted count."""
    p = _make_product()
    dialog.label_items = [{"product": p, "quantity": 3}]
    dialog._refresh_table()

    with (
        patch.object(PrintWorker, "add_job", return_value="job-v12-1"),
        patch("cbpos.ui.dialogs.label_print_dialog.QMessageBox.information") as mock_info,
    ):
        dialog._print_labels()
        # Mutate queue AFTER submitting, BEFORE worker finishes
        dialog.label_items = [{"product": p, "quantity": 10}]
        dialog._refresh_table()

        PrintWorker.instance().job_result.emit("job-v12-1", True, "")
        mock_info.assert_called_once()
        msg = mock_info.call_args[0][2]
        assert "3" in msg
        assert "10" not in msg

    with (
        patch.object(PrintWorker, "add_job", return_value="job-v12-2"),
        patch("cbpos.ui.dialogs.label_print_dialog.QMessageBox.information") as mock_info,
    ):
        dialog.label_items = [{"product": p, "quantity": 4}]
        dialog._refresh_table()
        dialog._print_labels()
        # Clear queue completely before worker finishes
        dialog.label_items.clear()
        dialog._refresh_table()

        PrintWorker.instance().job_result.emit("job-v12-2", True, "")
        mock_info.assert_called_once()
        msg = mock_info.call_args[0][2]
        assert "4" in msg
        assert "0" not in msg


def test_v09_mouse_completer_activation_does_not_swallow_next_scanner_return(dialog, qtbot):
    """Real mouse click on QCompleter popup viewport must not swallow the next scanner Return."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    p1 = _make_product(pid=1, name="Ceylon Tea", barcode="111111")
    p2 = _make_product(pid=2, name="Green Tea", barcode="222222")
    dialog._on_products_loaded([p1, p2])

    # Trigger the real completer popup
    dialog.search_input.setFocus()
    dialog.search_input.setText("Ceylon")
    dialog.product_completer.setCompletionPrefix("Ceylon")
    dialog.product_completer.complete()
    popup = dialog.product_completer.popup()
    qtbot.waitUntil(lambda: popup.isVisible(), timeout=2000)

    first_index = popup.model().index(0, 0)
    rect = popup.visualRect(first_index)
    assert rect.isValid()

    # Real click hits popup.viewport(), matching production mouse selection
    QTest.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    qtbot.waitUntil(lambda: len(dialog.label_items) == 1, timeout=2000)
    assert dialog.label_items[0]["product"].id == 1

    # Immediately scan second product + Return (both with and without extra event loop tick)
    dialog.search_input.setText(p2.barcode)
    dialog.search_input.returnPressed.emit()
    assert [it["product"].id for it in dialog.label_items] == [1, 2]


def test_v09_non_activating_mouse_release_resets_flag(dialog, qtbot):
    """Mouse press/release that does not activate an item resets _completer_mouse_pressed on next tick."""
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    popup = dialog.product_completer.popup()
    popup.show()
    qtbot.waitUntil(lambda: popup.isVisible(), timeout=2000)
    QTest.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
    qtbot.waitUntil(lambda: dialog._completer_mouse_pressed is False, timeout=1000)
    assert dialog._completer_mouse_pressed is False
    popup.hide()


def test_v09_keyboard_completer_activation_suppresses_only_duplicate_return(dialog, qtbot):
    """Keyboard completion suppresses only its paired Return; subsequent scans add normally."""
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent

    p1 = _make_product(pid=1, name="Ceylon Tea", barcode="111111")
    p2 = _make_product(pid=2, name="Green Tea", barcode="222222")
    dialog._on_products_loaded([p1, p2])

    popup = dialog.product_completer.popup()
    key = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    dialog.eventFilter(popup, key)
    dialog.product_completer.activated.emit(f"{p1.name_en} [{p1.barcode}]")
    # Paired duplicate returnPressed from same completion event must not double-insert
    dialog.search_input.returnPressed.emit()
    assert len(dialog.label_items) == 1
    assert dialog.label_items[0]["quantity"] == 1

    # Next scanner entry works immediately
    dialog.search_input.setText(p2.barcode)
    dialog.search_input.returnPressed.emit()
    assert [it["product"].id for it in dialog.label_items] == [1, 2]

    # Keyboard completion without paired returnPressed also clears on next tick
    dialog.eventFilter(popup, key)
    dialog.product_completer.activated.emit(f"{p1.name_en} [{p1.barcode}]")
    assert dialog.label_items[0]["quantity"] == 2
    qtbot.wait(0)
    dialog.search_input.setText(p1.barcode)
    dialog.search_input.returnPressed.emit()
    assert dialog.label_items[0]["quantity"] == 3
