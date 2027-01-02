"""Customer identity must survive completion and payment posting."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.models import Customer, CustomerPayment, Role, User
from cbpos.ui.dialogs.receive_payment_dialog import ReceivePaymentDialog


@pytest.fixture
def unopened_dialog(qtbot, db_session):
    user = User(username="collector", pin_hash="x", role=Role(name="Collector"))
    db_session.add(user)
    db_session.add(Customer(name="Alice", current_debt=Decimal(100), credit_limit=Decimal(500)))
    for company in ("One", "Two"):
        db_session.add(
            Customer(name="Sample", company_name=company, current_debt=Decimal(100), credit_limit=Decimal(500))
        )
    db_session.commit()
    dialog = ReceivePaymentDialog(authorized_user=user)
    qtbot.addWidget(dialog)
    return dialog


@pytest.fixture
def payment_dialog(unopened_dialog, qtbot):
    unopened_dialog.show()
    qtbot.waitExposed(unopened_dialog)
    return unopened_dialog


@pytest.mark.parametrize("input_method", ["mouse", "keyboard", "immediate_mouse"])
def test_credit_picker_uses_clicked_identity(unopened_dialog, input_method, qtbot, db_session, qapp):
    dialog = unopened_dialog
    dialog.show()
    if input_method != "immediate_mouse":
        qtbot.waitExposed(dialog)
    editor = dialog.cmb_customer.lineEdit()
    qtbot.keyClicks(editor, "Sam")
    qapp.processEvents()
    popup = dialog.cmb_customer.completer().popup()
    qtbot.waitUntil(popup.isVisible)
    first, second = [popup.model().index(i, 0) for i in range(2)]
    other, chosen = [index.data(Qt.ItemDataRole.UserRole) for index in (first, second)]
    assert dialog.cmb_customer.findData(chosen) != second.row()
    company = db_session.get(Customer, chosen).company_name
    if input_method != "keyboard":
        qtbot.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton, pos=popup.visualRect(second).center())
    else:
        qtbot.keyClick(popup, Qt.Key.Key_Down)
        qtbot.keyClick(popup, Qt.Key.Key_Down)
        assert popup.currentIndex() == second
        qtbot.keyClick(popup, Qt.Key.Key_Return)

    qapp.processEvents()
    dialog.txt_amount.setText("25")
    with patch.object(QMessageBox, "information") as confirmation:
        dialog.btn_record.click()
    db_session.expire_all()
    payment = db_session.query(CustomerPayment).one()
    assert payment.customer_id == chosen
    assert payment.amount == 25
    assert db_session.get(Customer, other).current_debt == 100
    assert db_session.get(Customer, chosen).current_debt == 75
    for label in (editor.text(), confirmation.call_args.args[2]):
        assert company in label
        assert f"#{chosen}" in label


def test_edit_does_not_select_an_account_by_label(payment_dialog):
    dialog = payment_dialog
    combo = dialog.cmb_customer
    combo.setCurrentIndex(1)
    assert dialog.btn_record.isEnabled()
    combo.setEditText(combo.itemText(0))
    assert dialog.selected_customer_id is None
    assert not dialog.btn_record.isEnabled()
    assert not dialog.btn_pay_full.isEnabled()
    assert dialog.lbl_balance_placeholder.isVisible()


def test_identical_display_text_does_not_override_popup_identity(payment_dialog, qtbot):
    combo = payment_dialog.cmb_customer
    for row in range(2):
        combo.setItemText(row, "Sample")
    qtbot.keyClicks(combo.lineEdit(), "Sam")
    popup = combo.completer().popup()
    qtbot.waitUntil(popup.isVisible)
    second = popup.model().index(1, 0)
    chosen = second.data(Qt.ItemDataRole.UserRole)
    qtbot.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton, pos=popup.visualRect(second).center())
    assert payment_dialog.selected_customer_id == chosen
    assert combo.currentData() == chosen


@pytest.mark.parametrize("action", ["return", "focus"])
def test_dismissed_completion_cannot_authorize_payment(payment_dialog, qtbot, db_session, action):
    dialog = payment_dialog
    combo = dialog.cmb_customer
    combo.setCurrentIndex(0)
    dialog.txt_amount.setText("25")
    editor = combo.lineEdit()
    editor.setFocus()
    editor.selectAll()
    # Replace the selection in one edit, as a paste would, without touching the clipboard.
    editor.insert(combo.itemText(1))
    combo.completer().complete()
    popup = combo.completer().popup()
    qtbot.waitUntil(popup.isVisible)
    qtbot.keyClick(popup, Qt.Key.Key_Escape)
    assert dialog.selected_customer_id is None
    with patch.object(QMessageBox, "information"):
        if action == "return":
            qtbot.keyClick(editor, Qt.Key.Key_Return)
        else:
            dialog.txt_amount.setFocus()
    assert db_session.query(CustomerPayment).count() == 0
    assert dialog.selected_customer_id is None
    assert not dialog.btn_record.isEnabled()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_in_selected_account_never_submits(payment_dialog, qtbot, db_session, key):
    dialog = payment_dialog
    dialog.cmb_customer.setCurrentIndex(0)
    dialog.txt_amount.setText("25")
    assert dialog.btn_record.isEnabled()
    with patch.object(QMessageBox, "information"):
        qtbot.keyClick(dialog.cmb_customer, key)
    assert db_session.query(CustomerPayment).count() == 0
