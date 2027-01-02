"""
Tests for PaymentDialog's applied-payments list, specifically the "remove
payment" button (#219 area of payment_dialog.py).

The remove button used to build its icon from a raw SVG file path
(QIcon(str(path))), bypassing the app's centralized qtawesome icon system
(cbpos/ui/resources/icons.py) used by every other icon in the app. Switched
to Icons.get(Icons.CANCEL, ...) so it doesn't depend on Qt's SVG icon
engine plugin being present, and to match the established convention.
"""

from decimal import Decimal

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QPushButton

from cbpos.core.models import PaymentMethod
from cbpos.ui.dialogs.payment_dialog import PaymentDialog


@pytest.fixture
def cash_and_card_methods(db_session):
    """Idempotent: the shared in-memory test engine can carry state across
    tests in the same session despite db_session's per-test rollback, so
    this reuses an existing row rather than assuming a clean table."""
    cash = db_session.query(PaymentMethod).filter_by(name="Cash").first()
    if cash is None:
        cash = PaymentMethod(name="Cash", is_cash=True, is_active=True, shortcut="F12")
        db_session.add(cash)

    card = db_session.query(PaymentMethod).filter_by(name="Card").first()
    if card is None:
        card = PaymentMethod(name="Card", is_cash=False, is_active=True)
        db_session.add(card)

    db_session.commit()
    return cash, card


@pytest.fixture
def dialog(qapp, cash_and_card_methods):
    dlg = PaymentDialog(Decimal("600.00"))
    yield dlg
    dlg.deleteLater()


class TestRemovePaymentButton:
    def test_remove_button_has_a_non_null_icon(self, dialog):
        dialog.select_method(dialog.payment_methods[0], dialog._method_buttons[0][0])
        dialog.txt_amount.setText("500.00")
        dialog.add_payment()

        item = dialog.list_payments.item(0)
        widget = dialog.list_payments.itemWidget(item)
        btn_remove = widget.findChild(QPushButton, "BtnRemovePayment")

        assert btn_remove is not None
        assert not btn_remove.icon().isNull()
        assert not btn_remove.icon().pixmap(18, 18).isNull()

    def test_clicking_remove_deletes_the_row_and_recalculates_balance(self, dialog):
        dialog.select_method(dialog.payment_methods[0], dialog._method_buttons[0][0])
        dialog.txt_amount.setText("500.00")
        dialog.add_payment()

        card_method, card_btn = next((m, b) for b, m in dialog._method_buttons if m.name == "Card")
        dialog.select_method(card_method, card_btn)
        dialog.txt_amount.setText("100.00")
        dialog.add_payment()

        assert len(dialog.payments) == 2
        assert dialog.btn_finish.isEnabled()

        item0 = dialog.list_payments.item(0)
        widget0 = dialog.list_payments.itemWidget(item0)
        widget0.findChild(QPushButton, "BtnRemovePayment").click()

        assert len(dialog.payments) == 1
        assert dialog.payments[0]["method"] == "Card"
        assert dialog.list_payments.count() == 1
        assert not dialog.btn_finish.isEnabled()
        assert dialog.get_remaining_amount() == Decimal("500.00")

    def test_removing_all_payments_resets_to_initial_state(self, dialog):
        dialog.select_method(dialog.payment_methods[0], dialog._method_buttons[0][0])
        dialog.txt_amount.setText("600.00")
        dialog.add_payment()
        assert dialog.btn_finish.isEnabled()

        item0 = dialog.list_payments.item(0)
        widget0 = dialog.list_payments.itemWidget(item0)
        widget0.findChild(QPushButton, "BtnRemovePayment").click()

        assert dialog.payments == []
        assert not dialog.btn_finish.isEnabled()
        assert dialog.get_remaining_amount() == Decimal("600.00")


def test_issue_851_non_cash_amount_clamped_to_remaining(qapp, cash_and_card_methods):
    """Over-tender on non-cash method is clamped to remaining amount with an inline note."""
    dlg = PaymentDialog(Decimal("200.00"))
    dlg.show()
    card_method, card_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Card")
    dlg.select_method(card_method, card_btn)
    dlg.txt_amount.setText("1000.00")
    dlg.add_payment()

    assert len(dlg.payments) == 1
    assert dlg.payments[0]["method"] == "Card"
    assert dlg.payments[0]["amount"] == Decimal("200.00")
    assert dlg.get_remaining_amount() == Decimal("0.00")
    assert dlg.btn_finish.isEnabled()
    assert dlg.lbl_amount_note.isVisible()
    assert "200.00" in dlg.lbl_amount_note.text()

    # Cleared on the next input
    dlg.txt_amount.textEdited.emit("50")
    assert not dlg.lbl_amount_note.isVisible()
    assert dlg.lbl_amount_note.text() == ""

    dlg.deleteLater()


def test_issue_852_attached_customer_preselected_for_credit(qapp, db_session):
    """With an attached customer, Credit pre-selects them and locks the combo read-only."""
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import Customer
    from cbpos.core.models.feature_flag import FeatureFlag
    from cbpos.core.services.feature_flags import FeatureFlags

    FeatureFlags.invalidate_cache()
    db_session.merge(FeatureFlag(name="credit_book", enabled=True))

    c1 = Customer(name="Aaron", phone="0771111111")
    c2 = Customer(name="Zack", phone="0772222222")
    credit = db_session.query(PaymentMethod).filter_by(name="Credit").first()
    if not credit:
        credit = PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, is_active=True)
        db_session.add(credit)
    db_session.add_all([c1, c2])
    db_session.commit()

    dlg = PaymentDialog(Decimal("100.00"), customer=c2)
    dlg.show()
    credit_method, credit_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Credit")
    dlg.select_method(credit_method, credit_btn)

    assert dlg.cmb_customer.currentData() == c2.id
    assert not dlg.cmb_customer.isEnabled()

    dlg.txt_amount.setText("100.00")
    dlg.add_payment()

    _payments, customer_id = dlg.payment_data
    assert customer_id == c2.id
    dlg.deleteLater()


def test_issue_852_same_name_customers_charged_by_id(qapp, db_session):
    """Two customers with the exact same name are differentiated and selected by id."""
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import Customer
    from cbpos.core.models.feature_flag import FeatureFlag
    from cbpos.core.services.feature_flags import FeatureFlags

    FeatureFlags.invalidate_cache()
    db_session.merge(FeatureFlag(name="credit_book", enabled=True))

    c1 = Customer(name="Nimal SameName", phone="0771111111")
    c2 = Customer(name="Nimal SameName", phone="0772222222")
    credit = db_session.query(PaymentMethod).filter_by(name="Credit").first()
    if not credit:
        credit = PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, is_active=True)
        db_session.add(credit)
    db_session.add_all([c1, c2])
    db_session.commit()

    dlg = PaymentDialog(Decimal("100.00"), customer=None)
    dlg.show()
    credit_method, credit_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Credit")
    dlg.select_method(credit_method, credit_btn)

    assert dlg.cmb_customer.isEnabled()
    idx2 = dlg.cmb_customer.findData(c2.id)
    assert idx2 >= 0
    dlg.cmb_customer.setCurrentIndex(idx2)

    dlg.txt_amount.setText("100.00")
    dlg.add_payment()

    _payments, customer_id = dlg.payment_data
    assert customer_id == c2.id
    dlg.deleteLater()


def test_issue_1116_r07_credit_selector_starts_unselected_clears_on_edit_and_locks(qapp, db_session, monkeypatch):
    """R07: Editable Credit selector starts unselected, clears ID on editing 'Nobody', and locks while credit rows exist."""
    from unittest.mock import patch

    from PyQt6.QtWidgets import QMessageBox

    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import Customer
    from cbpos.core.models.feature_flag import FeatureFlag
    from cbpos.core.services.feature_flags import FeatureFlags

    FeatureFlags.invalidate_cache()
    db_session.merge(FeatureFlag(name="credit_book", enabled=True))

    c1 = Customer(name="First Customer", phone="0771000001", is_active=True)
    c2 = Customer(name="Second Customer", phone="0771000002", is_active=True)
    credit = db_session.query(PaymentMethod).filter_by(name="Credit").first()
    if not credit:
        credit = PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, is_active=True)
        db_session.add(credit)
    db_session.add_all([c1, c2])
    db_session.commit()

    dlg = PaymentDialog(Decimal("100.00"), customer=None)
    dlg.show()
    try:
        credit_method, credit_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Credit")
        dlg.select_method(credit_method, credit_btn)

        # Must start unselected — never silently defaulting to customer ID 1
        assert dlg.cmb_customer.currentIndex() == -1
        assert dlg.cmb_customer.currentText() == ""

        # Typing "Nobody" must be rejected and NOT add Rs 100 against customer ID 1
        dlg.cmb_customer.setEditText("Nobody")
        dlg.txt_amount.setText("100.00")
        with patch.object(QMessageBox, "warning") as warn:
            dlg.add_payment()
        assert warn.called
        assert dlg.payments == []
        assert dlg.customer_id is None

        # Select c2 then edit text to "Nobody" — stored ID must clear immediately
        idx2 = dlg.cmb_customer.findData(c2.id)
        assert idx2 >= 0
        dlg.cmb_customer.setCurrentIndex(idx2)
        dlg.cmb_customer.setEditText("Nobody")
        assert dlg.customer_id is None
        with patch.object(QMessageBox, "warning") as warn2:
            dlg.add_payment()
        assert warn2.called
        assert dlg.payments == []

        # Valid selection locks the selector while credit payment rows exist
        dlg.cmb_customer.setCurrentIndex(idx2)
        dlg.txt_amount.setText("40.00")
        dlg.add_payment()
        assert dlg.customer_id == c2.id
        assert not dlg.cmb_customer.isEnabled()

        # Switching away and back to Credit keeps the selector locked
        cash_method, cash_btn = next((m, b) for b, m in dlg._method_buttons if m.is_cash)
        dlg.select_method(cash_method, cash_btn)
        dlg.select_method(credit_method, credit_btn)
        assert not dlg.cmb_customer.isEnabled()

        # Removing the last credit row unlocks the selector again
        item0 = dlg.list_payments.item(0)
        widget0 = dlg.list_payments.itemWidget(item0)
        widget0.findChild(QPushButton, "BtnRemovePayment").click()
        assert dlg.customer_id is None
        assert dlg.cmb_customer.isEnabled()
    finally:
        dlg.deleteLater()


def test_issue_1116_r07_duplicate_customer_names_require_exact_model_selection(qapp, db_session):
    """R07: Duplicate customer names cannot be resolved by free-typed name alone."""
    from unittest.mock import patch

    from PyQt6.QtWidgets import QMessageBox

    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import Customer
    from cbpos.core.models.feature_flag import FeatureFlag
    from cbpos.core.services.feature_flags import FeatureFlags

    FeatureFlags.invalidate_cache()
    db_session.merge(FeatureFlag(name="credit_book", enabled=True))

    c1 = Customer(name="Duplicate Joe", phone=None, is_active=True)
    c2 = Customer(name="Duplicate Joe", phone=None, is_active=True)
    credit = db_session.query(PaymentMethod).filter_by(name="Credit").first()
    if not credit:
        credit = PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, is_active=True)
        db_session.add(credit)
    db_session.add_all([c1, c2])
    db_session.commit()

    dlg = PaymentDialog(Decimal("100.00"), customer=None)
    dlg.show()
    try:
        credit_method, credit_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Credit")
        dlg.select_method(credit_method, credit_btn)

        # Free-typing the ambiguous name must be rejected
        dlg.cmb_customer.setEditText("Duplicate Joe")
        dlg.txt_amount.setText("50.00")
        with patch.object(QMessageBox, "warning") as warn:
            dlg.add_payment()
        assert warn.called
        assert dlg.payments == []

        # Choosing the second row by model index resolves to c2 specifically
        idx2 = dlg.cmb_customer.findData(c2.id)
        assert idx2 >= 0
        dlg.cmb_customer.setCurrentIndex(idx2)
        dlg.txt_amount.setText("50.00")
        dlg.add_payment()
        assert dlg.customer_id == c2.id
        assert dlg.cmb_customer.itemText(idx2) != dlg.cmb_customer.itemText(dlg.cmb_customer.findData(c1.id))
    finally:
        dlg.deleteLater()


def test_issue_1116_y17_payment_dialog_rejects_inactive_customer_for_credit(qapp, db_session):
    """Y17: PaymentDialog rejects adding a Credit row for a customer deactivated after loading."""
    from unittest.mock import patch

    from PyQt6.QtWidgets import QMessageBox

    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import Customer
    from cbpos.core.models.feature_flag import FeatureFlag
    from cbpos.core.services.feature_flags import FeatureFlags

    FeatureFlags.invalidate_cache()
    db_session.merge(FeatureFlag(name="credit_book", enabled=True))

    c1 = Customer(name="Going Inactive", phone="0779990001", is_active=True)
    credit = db_session.query(PaymentMethod).filter_by(name="Credit").first()
    if not credit:
        credit = PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, is_active=True)
        db_session.add(credit)
    db_session.add(c1)
    db_session.commit()

    dlg = PaymentDialog(Decimal("100.00"), customer=None)
    dlg.show()
    try:
        credit_method, credit_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Credit")
        dlg.select_method(credit_method, credit_btn)
        idx = dlg.cmb_customer.findData(c1.id)
        dlg.cmb_customer.setCurrentIndex(idx)

        # Deactivate after selection
        db_session.query(Customer).filter_by(id=c1.id).update({"is_active": False})
        db_session.commit()

        dlg.txt_amount.setText("100.00")
        with patch.object(QMessageBox, "warning") as warn:
            dlg.add_payment()
        assert warn.called
        assert dlg.payments == []
        assert dlg.customer_id is None
    finally:
        dlg.deleteLater()


def test_issue_1116_r07_switch_credit_customer_via_index_and_completer(qapp, qtbot, db_session):
    """R07: Switching an already-selected customer c1 -> c2 via setCurrentIndex or QCompleter succeeds."""
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.models import Customer
    from cbpos.core.models.feature_flag import FeatureFlag
    from cbpos.core.services.feature_flags import FeatureFlags

    FeatureFlags.invalidate_cache()
    db_session.merge(FeatureFlag(name="credit_book", enabled=True))

    c1 = Customer(name="Switch Alpha", phone="0778880001", is_active=True)
    c2 = Customer(name="Switch Beta", phone="0778880002", is_active=True)
    credit = db_session.query(PaymentMethod).filter_by(name="Credit").first()
    if not credit:
        credit = PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, is_active=True)
        db_session.add(credit)
    db_session.add_all([c1, c2])
    db_session.commit()

    # 1. Switch via setCurrentIndex
    dlg = PaymentDialog(Decimal("100.00"), customer=None)
    qtbot.addWidget(dlg)
    dlg.show()
    credit_method, credit_btn = next((m, b) for b, m in dlg._method_buttons if m.name == "Credit")
    dlg.select_method(credit_method, credit_btn)
    idx1 = dlg.cmb_customer.findData(c1.id)
    idx2 = dlg.cmb_customer.findData(c2.id)
    dlg.cmb_customer.setCurrentIndex(idx1)
    dlg.cmb_customer.setCurrentIndex(idx2)
    dlg.txt_amount.setText("50.00")
    dlg.add_payment()
    assert dlg.customer_id == c2.id
    assert len(dlg.payments) == 1
    assert dlg.payments[0]["amount"] == Decimal("50.00")

    # 2. Switch via QCompleter activated popup
    dlg2 = PaymentDialog(Decimal("100.00"), customer=None)
    qtbot.addWidget(dlg2)
    dlg2.show()
    credit_method2, credit_btn2 = next((m, b) for b, m in dlg2._method_buttons if m.name == "Credit")
    dlg2.select_method(credit_method2, credit_btn2)
    idx1_b = dlg2.cmb_customer.findData(c1.id)
    dlg2.cmb_customer.setCurrentIndex(idx1_b)
    completer = dlg2.cmb_customer.completer()
    editor = dlg2.cmb_customer.lineEdit()
    editor.selectAll()
    qtbot.keyClicks(editor, "Switch Beta")
    completer.complete()
    popup = completer.popup()
    qtbot.waitUntil(popup.isVisible)
    first_match = popup.model().index(0, 0)
    qtbot.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton, pos=popup.visualRect(first_match).center())
    qapp.processEvents()
    dlg2.txt_amount.setText("60.00")
    dlg2.add_payment()
    assert dlg2.customer_id == c2.id
    assert len(dlg2.payments) == 1
    assert dlg2.payments[0]["amount"] == Decimal("60.00")
