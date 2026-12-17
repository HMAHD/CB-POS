"""Tests for the shared FormDialog foundation (#965)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox, QDialog, QLabel, QLineEdit, QPlainTextEdit, QTextEdit

from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.components.form_dialog import FormDialog

REPO_ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.usefixtures("qapp")


def _cleanup(widget, qapp) -> None:
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


class TestFormDialog:
    def test_single_title_footer_and_form_structure(self, qapp):
        dlg = FormDialog("Supplier Payment")
        assert dlg.objectName() == "FormDialog"
        assert dlg.windowTitle() == "Supplier Payment"

        # Single-title contract: no in-body label duplicating the window title
        body_texts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
        assert "Supplier Payment" not in body_texts

        # Uses make_dialog_footer buttons cleanly
        assert dlg.btn_primary.objectName() == "BtnSave"
        assert dlg.btn_primary.property("class") == "primary"
        assert dlg.btn_primary.isDefault()
        assert dlg.btn_cancel.objectName() == "BtnCancel"
        assert dlg.btn_cancel.property("class") == "secondary"
        assert not dlg.btn_cancel.autoDefault()

        heading = dlg.add_section("Payment Details")
        assert heading.objectName() == "FormSectionHeading"

        inp_amount = QLineEdit()
        inp_method = QComboBox()
        inp_method.addItems(["Cash", "Bank Transfer"])
        dlg.add_field("amount", "Amount", inp_amount, required=True, hint="Enter positive amount")
        dlg.add_field("method", "Method", inp_method)
        assert dlg.field_widget("amount") is inp_amount

        dlg.resize(560, dlg.sizeHint().height())
        dlg.show()
        qapp.processEvents()
        assert inp_method.width() == inp_amount.width()

        with pytest.raises(ValueError, match="Duplicate"):
            dlg.add_field("amount", "Amount Again", QLineEdit())

        _cleanup(dlg, qapp)

    def test_inline_field_errors_and_clearing(self, qapp):
        dlg = FormDialog("Add Supplier")
        inp_name = QLineEdit()
        inp_phone = QLineEdit()
        dlg.add_field("name", "Company Name", inp_name, required=True)
        dlg.add_field("phone", "Phone", inp_phone)

        assert not dlg.has_errors()
        assert dlg.field_error("name") == ""

        dlg.set_field_error("name", "Company name is required.")
        assert dlg.has_errors()
        assert dlg.field_error("name") == "Company name is required."
        assert inp_name.property("invalid") == "true"

        err_labels = {lbl.property("field_key"): lbl for lbl in dlg.findChildren(QLabel, "FormFieldError")}
        assert not err_labels["name"].isHidden()
        assert err_labels["name"].text() == "Company name is required."
        assert err_labels["phone"].isHidden()

        dlg.clear_field_error("name")
        assert not dlg.has_errors()
        assert inp_name.property("invalid") == "false"
        assert err_labels["name"].isHidden()

        dlg.set_field_error("phone", "Invalid phone")
        dlg.clear_errors()
        assert not dlg.has_errors()
        assert inp_phone.property("invalid") == "false"

        with pytest.raises(KeyError):
            dlg.set_field_error("unknown", "nope")

        _cleanup(dlg, qapp)

    def test_keyboard_enter_submits_valid_and_focuses_invalid_while_multiline_inserts_newline(self, qtbot, qapp):
        dlg = FormDialog("Payment")
        inp_amount = QLineEdit()
        inp_notes = QPlainTextEdit()
        inp_rich = QTextEdit()
        dlg.add_field("amount", "Amount", inp_amount, required=True)
        dlg.add_field("notes", "Notes", inp_notes)
        dlg.add_field("rich", "Rich Notes", inp_rich)

        submitted = []

        def _validate() -> bool:
            dlg.clear_errors()
            if not inp_amount.text().strip():
                dlg.set_field_error("amount", "Required")
                return False
            submitted.append(inp_amount.text().strip())
            return True

        dlg.set_validator(_validate)
        qtbot.addWidget(dlg)
        dlg.show()
        qapp.processEvents()

        # Enter inside QPlainTextEdit inserts newline and does NOT submit
        inp_notes.setFocus()
        qapp.processEvents()
        qtbot.keyClick(inp_notes, Qt.Key.Key_A)
        qtbot.keyClick(inp_notes, Qt.Key.Key_Return)
        qtbot.keyClick(inp_notes, Qt.Key.Key_B)
        qapp.processEvents()
        assert dlg.result() == 0
        assert "\n" in inp_notes.toPlainText()
        assert submitted == []

        # Enter inside QTextEdit inserts newline and does NOT submit
        inp_rich.setFocus()
        qapp.processEvents()
        qtbot.keyClick(inp_rich, Qt.Key.Key_X)
        qtbot.keyClick(inp_rich, Qt.Key.Key_Return)
        qtbot.keyClick(inp_rich, Qt.Key.Key_Y)
        qapp.processEvents()
        assert dlg.result() == 0
        assert "\n" in inp_rich.toPlainText()

        # Enter on invalid single-line input keeps dialog open and focuses errored field
        inp_amount.setFocus()
        qapp.processEvents()
        qtbot.keyClick(inp_amount, Qt.Key.Key_Return)
        qapp.processEvents()
        assert dlg.result() == 0
        assert dlg.field_error("amount") == "Required"
        assert dlg.focusWidget() is inp_amount

        # Valid single-line input Enter accepts dialog
        inp_amount.setText("2500.00")
        qtbot.keyClick(inp_amount, Qt.Key.Key_Return)
        qapp.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert submitted == ["2500.00"]

        _cleanup(dlg, qapp)

    def test_escape_cancels_without_mutation(self, qtbot, qapp):
        dlg = FormDialog("Cancel Test")
        inp = QLineEdit()
        dlg.add_field("name", "Name", inp)
        submitted = False

        def _validate() -> bool:
            nonlocal submitted
            submitted = True
            return True

        dlg.set_validator(_validate)
        qtbot.addWidget(dlg)
        dlg.show()
        qapp.processEvents()

        qtbot.keyClick(inp, Qt.Key.Key_Escape)
        qapp.processEvents()
        assert dlg.result() == QDialog.DialogCode.Rejected
        assert not submitted

        _cleanup(dlg, qapp)

    @pytest.mark.parametrize("lang", ["en", "si", "ta"])
    def test_trilingual_sizing_fits_1366x768(self, qapp, lang):
        prev = get_language()
        try:
            set_language(lang)
            dlg = FormDialog(_t("purchase.btn_make_payment"))
            dlg.add_section(_t("purchase.payables_title"))
            dlg.add_field("amount", _t("purchase.payable_header_payable"), QLineEdit(), required=True)
            dlg.add_field("notes", _t("common.notes"), QPlainTextEdit())
            dlg.show()
            qapp.processEvents()

            assert dlg.width() <= 1366
            assert dlg.height() <= 768
            assert dlg.btn_primary.width() >= dlg.btn_primary.sizeHint().width()
            assert dlg.btn_cancel.width() >= dlg.btn_cancel.sizeHint().width()
            _cleanup(dlg, qapp)
        finally:
            set_language(prev)

    def test_form_dialog_source_uses_no_raw_hex_or_inline_stylesheet(self):
        src = (REPO_ROOT / "cbpos/ui/components/form_dialog.py").read_text(encoding="utf-8")
        assert re.findall(r"#[0-9A-Fa-f]{6}\b", src) == []
        assert "setStyleSheet" not in src
        assert "setFixedSize" not in src
