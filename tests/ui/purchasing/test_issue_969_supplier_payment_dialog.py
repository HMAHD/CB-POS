"""Qt UI regression tests for Issue #969 (UM-3 SupplierPaymentDialog on FormDialog)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QDate, QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QLabel

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import PaymentMethodKind
from cbpos.core.models import (
    AuditLog,
    PaymentMethod,
    Permission,
    Role,
    Supplier,
    SupplierLedgerEntry,
    SupplierPayment,
    User,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.i18n import _t
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.dialogs.supplier_payment_dialog import SupplierPaymentDialog
from cbpos.ui.views.purchase_view import PurchaseView
from cbpos.ui.workers import SupplierPaymentWorker

pytestmark = [pytest.mark.usefixtures("qapp"), pytest.mark.ui]


def _seed_dialog_fixtures(db_session, *, payable: Decimal = Decimal("2500.00"), can_pay: bool = True):
    perms = []
    if can_pay:
        perm = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_MAKE_PAYMENT).first()
        if perm is None:
            perm = Permission(code=Permissions.PURCHASE_MAKE_PAYMENT)
            db_session.add(perm)
            db_session.flush()
        perms.append(perm)
    role = Role(name="PayDialogRole" if can_pay else "PayDialogDeniedRole", permissions=perms)
    user = User(username="pay_dlg_user" if can_pay else "pay_dlg_cashier", pin_hash="hash", role=role)
    supplier = Supplier(
        company_name="Ceylon Spice Supply", phone="0771234567", current_payable=payable, payment_terms=30
    )
    db_session.add_all([role, user, supplier])
    db_session.flush()

    for name, kind, is_cash in (
        ("Cash", PaymentMethodKind.CASH, True),
        ("Credit Card", PaymentMethodKind.CARD, False),
        ("Store Tab", PaymentMethodKind.CREDIT, False),
        ("Company Cheque", PaymentMethodKind.CHEQUE, False),
        ("Bank Transfer", PaymentMethodKind.TRANSFER, False),
    ):
        pm = db_session.query(PaymentMethod).filter_by(name=name).first()
        if pm is None:
            pm = PaymentMethod(name=name, kind=kind, is_cash=is_cash, is_active=True)
            db_session.add(pm)
        else:
            pm.kind = kind
            pm.is_cash = is_cash
            pm.is_active = True
    db_session.commit()
    return user, supplier


def test_issue_969_dialog_uses_form_dialog_single_title_and_link_pay_full(db_session, qtbot):
    """SupplierPaymentDialog inherits FormDialog with single title, footer buttons, and link Pay Full (#969)."""
    user, supplier = _seed_dialog_fixtures(db_session)
    AuthService._current_user = user
    dlg = SupplierPaymentDialog(supplier.id)
    qtbot.addWidget(dlg)

    assert isinstance(dlg, FormDialog)
    assert dlg.windowTitle() == _t("supplier_payment.title")
    duplicate_headings = [lbl for lbl in dlg.findChildren(QLabel) if lbl.property("class") == "dialog-title"]
    assert duplicate_headings == []
    assert dlg.btn_primary.objectName() == "BtnRecordPayment"
    assert dlg.btn_cancel.objectName() == "BtnCancel"
    assert dlg.btn_pay_full.property("class") == "link"
    assert dlg.btn_pay_full.text() == _t("supplier_payment.pay_full")


def test_issue_969_methods_filter_by_kind_never_display_name(db_session, qtbot, monkeypatch):
    """Method list excludes PaymentMethodKind.CREDIT even when CREDIT_BOOK is enabled and keeps 'Credit Card' (#969)."""
    user, supplier = _seed_dialog_fixtures(db_session)
    AuthService._current_user = user
    monkeypatch.setattr("cbpos.core.services.feature_flags.feature_visible", lambda _f: True)
    dlg = SupplierPaymentDialog(supplier.id)
    qtbot.addWidget(dlg)

    listed_names = [dlg.cmb_method.itemText(i) for i in range(dlg.cmb_method.count())]
    assert "Cash" in listed_names
    assert "Credit Card" in listed_names
    assert "Company Cheque" in listed_names
    assert "Bank Transfer" in listed_names
    assert "Store Tab" not in listed_names


def test_issue_969_reference_follows_method_kind_and_hides_for_cash(db_session, qtbot, monkeypatch):
    """Reference row hides for Cash, shows Cheque Number for CHEQUE, and Transfer Reference for TRANSFER (#969)."""
    user, supplier = _seed_dialog_fixtures(db_session)
    AuthService._current_user = user
    monkeypatch.setattr("cbpos.core.services.feature_flags.feature_visible", lambda _f: True)
    dlg = SupplierPaymentDialog(supplier.id)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)

    ref_entry = dlg._fields["reference"]

    # Cash hides reference
    dlg.cmb_method.setCurrentIndex(dlg.cmb_method.findText("Cash"))
    assert ref_entry.label_widget.isHidden() is True
    assert ref_entry.widget.isHidden() is True

    # Cheque shows "Cheque Number:"
    dlg.cmb_method.setCurrentIndex(dlg.cmb_method.findText("Company Cheque"))
    assert ref_entry.label_widget.isHidden() is False
    assert ref_entry.label_widget.text() == _t("supplier_payment.cheque_number_label")
    assert dlg.txt_reference.placeholderText() == _t("supplier_payment.cheque_number_placeholder")

    # Transfer shows "Transfer Reference:"
    dlg.cmb_method.setCurrentIndex(dlg.cmb_method.findText("Bank Transfer"))
    assert ref_entry.label_widget.isHidden() is False
    assert ref_entry.label_widget.text() == _t("supplier_payment.transfer_ref_label")
    assert dlg.txt_reference.placeholderText() == _t("supplier_payment.transfer_ref_placeholder")


def test_issue_969_payment_date_calendar_max_today_and_wheel_guard(db_session, qtbot):
    """Payment date defaults to today, caps at today, uses grid calendar popup, and ignores wheel (#969)."""
    user, supplier = _seed_dialog_fixtures(db_session)
    AuthService._current_user = user
    dlg = SupplierPaymentDialog(supplier.id)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)

    assert dlg.date_payment.date() == QDate.currentDate()
    assert dlg.date_payment.maximumDate() == QDate.currentDate()
    assert dlg.date_payment.calendarPopup() is True
    assert dlg.date_payment.calendarWidget().isGridVisible() is True

    past = date.today() - timedelta(days=5)
    dlg.date_payment.setDate(QDate(past.year, past.month, past.day))
    wheel_event = QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, 120),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(dlg.date_payment, wheel_event)
    assert dlg.date_payment.date().toPyDate() == past


def test_issue_969_live_preview_overpay_warning_and_worker_commit(db_session, qtbot, monkeypatch):
    """Live preview & inline overpayment warning update live and worker commits negative balance + date (#969)."""
    user, supplier = _seed_dialog_fixtures(db_session, payable=Decimal("2500.00"))
    AuthService._current_user = user
    warnings = []
    monkeypatch.setattr(SupplierPaymentWorker, "start", SupplierPaymentWorker.run)
    monkeypatch.setattr("cbpos.ui.dialogs.supplier_payment_dialog.QMessageBox.information", lambda *a, **k: None)
    monkeypatch.setattr(
        "cbpos.ui.dialogs.supplier_payment_dialog.QMessageBox.warning",
        lambda _p, _t_arg, msg: warnings.append(("warning", msg)),
    )
    monkeypatch.setattr(
        "cbpos.ui.dialogs.supplier_payment_dialog.QMessageBox.critical",
        lambda _p, _t_arg, msg: warnings.append(("critical", msg)),
    )

    dlg = SupplierPaymentDialog(supplier.id)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)

    assert dlg.lbl_overpay_warning.isVisible() is False

    # Pay full link fills exact balance and leaves zero overpayment warning
    dlg.btn_pay_full.click()
    assert dlg.txt_amount.text() == "2500.00"
    assert "0.00" in dlg.lbl_balance_preview.text()
    assert dlg.lbl_overpay_warning.isVisible() is False

    # Enter overpayment (3000.00 -> excess 500.00)
    dlg.txt_amount.setText("3000.00")
    assert dlg.lbl_overpay_warning.isVisible() is True
    assert "500.00" in dlg.lbl_overpay_warning.text()

    chosen_date = date.today() - timedelta(days=2)
    dlg.date_payment.setDate(QDate(chosen_date.year, chosen_date.month, chosen_date.day))
    dlg.cmb_method.setCurrentIndex(dlg.cmb_method.findText("Bank Transfer"))
    dlg.txt_reference.setText("TRX-969-UI")
    dlg.txt_note.setText("Advance settlement")

    # Keyboard Enter triggers submit and runs background SupplierPaymentWorker
    qtbot.keyClick(dlg.txt_amount, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: not dlg._busy, timeout=4000)
    assert warnings == [], f"Unexpected dialog alerts: {warnings}"
    assert dlg.recorded_payment is not None

    db_session.refresh(supplier)
    assert supplier.current_payable == Decimal("-500.00")
    payment = db_session.query(SupplierPayment).filter_by(supplier_id=supplier.id).one()
    assert payment.payment_date == chosen_date
    assert payment.reference == "TRX-969-UI"
    assert db_session.query(SupplierLedgerEntry).filter_by(supplier_id=supplier.id, entry_type="PAYMENT").count() == 1
    assert db_session.query(AuditLog).filter_by(action="SUPPLIER_PAYMENT").count() == 1


def test_issue_969_inline_validation_and_escape_cancel_without_mutation(db_session, qtbot):
    """Invalid Enter marks inline [invalid=true] error; Escape cancels with zero DB mutations (#969)."""
    user, supplier = _seed_dialog_fixtures(db_session, payable=Decimal("1000.00"))
    AuthService._current_user = user
    dlg = SupplierPaymentDialog(supplier.id)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)

    dlg.txt_amount.setText("abc")
    assert dlg.submit() is False
    assert dlg.field_error("amount") == _t("supplier_payment.invalid_amount")
    assert dlg.txt_amount.property("invalid") == "true"

    qtbot.keyClick(dlg, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: dlg.result() == 0, timeout=1000)
    db_session.refresh(supplier)
    assert supplier.current_payable == Decimal("1000.00")
    assert db_session.query(SupplierPayment).filter_by(supplier_id=supplier.id).count() == 0


def test_issue_969_purchase_view_make_payment_allows_zero_payable_and_passes_override(db_session, monkeypatch):
    """PurchaseView.make_payment opens dialog even when balance <= 0 and passes override approver (#969)."""
    perm_view = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_VIEW).first()
    if perm_view is None:
        perm_view = Permission(code=Permissions.PURCHASE_VIEW)
        db_session.add(perm_view)
    perm_pay = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_MAKE_PAYMENT).first()
    if perm_pay is None:
        perm_pay = Permission(code=Permissions.PURCHASE_MAKE_PAYMENT)
        db_session.add(perm_pay)
    db_session.flush()
    mgr_role = Role(name="PayMgr969", permissions=[perm_view, perm_pay])
    cashier_role = Role(name="PayCashier969", permissions=[perm_view])
    manager = User(username="mgr_969", pin_hash="h", role=mgr_role)
    cashier = User(username="cashier_969", pin_hash="h", role=cashier_role)
    supplier = Supplier(company_name="Credit Supplier Zero", current_payable=Decimal("-150.00"))
    db_session.add_all([mgr_role, cashier_role, manager, cashier, supplier])
    db_session.commit()

    AuthService._current_user = cashier
    captured = {}

    class _FakeDialog:
        def __init__(self, supplier_id, parent=None, *, approved_by=None):
            captured["supplier_id"] = supplier_id
            captured["approved_by"] = approved_by

        def exec(self):
            return 0

    view = PurchaseView()
    view.set_user(cashier)
    view.selected_payable_supplier = supplier
    monkeypatch.setattr("cbpos.ui.views.purchase_view.check_permission_with_override", lambda _p, _w: manager)
    with patch("cbpos.ui.dialogs.supplier_payment_dialog.SupplierPaymentDialog", _FakeDialog):
        view.make_payment()

    assert captured == {"supplier_id": supplier.id, "approved_by": manager.id}
