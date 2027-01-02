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
