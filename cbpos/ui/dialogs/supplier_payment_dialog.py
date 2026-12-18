"""Supplier payment dialog rebuilt on shared FormDialog (#965, #969 / UM-3)."""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal, InvalidOperation

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.status import PaymentMethodKind
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.payment_service import PaymentService
from cbpos.core.services.supplier_payable_service import SupplierPayableService
from cbpos.core.services.supplier_service import SupplierService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import format_currency
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.date_range_picker import configure_calendar_popup
from cbpos.ui.widgets.wheel_guard import install_wheel_guard
from cbpos.ui.workers import SupplierPaymentWorker, start_background_job

logger = logging.getLogger(__name__)


class SupplierPaymentDialog(FormDialog):
    """Modal FormDialog to record a payment made to a supplier (#969)."""

    def __init__(
        self,
        supplier_id: int,
        parent: QWidget | None = None,
        *,
        approved_by: int | None = None,
    ) -> None:
        """Build the payment form for `supplier_id` using shared FormDialog rules."""
        super().__init__(
            title=_t("supplier_payment.title"),
            primary_key="supplier_payment.record",
            cancel_key="common.cancel",
            primary_object_name="BtnRecordPayment",
            cancel_object_name="BtnCancel",
            min_width=520,
            parent=parent,
        )
        self.setObjectName("SupplierPaymentDialog")
        self.supplier_id = supplier_id
        self.approved_by = approved_by
        self.recorded_payment = None
        self.btn_record = self.btn_primary
        self._busy = False
        self._is_destroyed = False
        self._current_payable = Decimal("0.00")

        call_on_destroyed(self, self._mark_destroyed)
        self._build_content()
        install_wheel_guard(self)

    def _mark_destroyed(self) -> None:
        self._is_destroyed = True

    def _build_content(self) -> None:
        """Populate top supplier summary, FormDialog fields, live balance preview, and warning."""
        root = self.layout()
        header_box = QWidget(self)
        header_layout = QVBoxLayout(header_box)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        supplier = SupplierService.get_supplier_by_id(self.supplier_id)
        if supplier:
            self.lbl_supplier_name = QLabel(_t("supplier_payment.supplier_label", name=supplier.company_name))
            self.lbl_supplier_name.setProperty("class", "bold")
            header_layout.addWidget(self.lbl_supplier_name)

        self.balance_frame = QFrame()
        self.balance_frame.setObjectName("BalanceFrame")
        balance_layout = QHBoxLayout(self.balance_frame)
        balance_layout.setContentsMargins(12, 8, 12, 8)
        self.lbl_outstanding = QLabel(_t("supplier_payment.outstanding", amount="---"))
        self.lbl_outstanding.setProperty("class", "debit")
        self.lbl_terms = QLabel(_t("supplier_payment.terms", days="---"))
        self.lbl_terms.setProperty("class", "muted")
        balance_layout.addWidget(self.lbl_outstanding)
        balance_layout.addStretch()
        balance_layout.addWidget(self.lbl_terms)
        header_layout.addWidget(self.balance_frame)

        summary = SupplierPayableService.get_supplier_summary(self.supplier_id)
        if summary:
            bal = round_money(summary["current_payable"] or Decimal("0.00"))
            self._current_payable = bal
            if bal < 0:
                self.lbl_outstanding.setText(_t("supplier.credit_balance", amount=format_currency(abs(bal))))
            else:
                self.lbl_outstanding.setText(_t("supplier_payment.outstanding", amount=format_currency(bal)))
            terms = summary["payment_terms"]
            self.lbl_terms.setText(
                _t("supplier_payment.terms", days=str(terms)) if terms > 0 else _t("supplier_payment.terms_na")
            )
        else:
            self.lbl_terms.setText(_t("supplier_payment.terms_na"))

        root.insertWidget(0, header_box)

        # Amount + link-style "Pay full balance" action
        amount_container = QWidget()
        amount_row = QHBoxLayout(amount_container)
        amount_row.setContentsMargins(0, 0, 0, 0)
        amount_row.setSpacing(8)
        self.txt_amount = QLineEdit()
        self.txt_amount.setObjectName("TxtSupplierPayAmount")
        self.txt_amount.setPlaceholderText("0.00")
        self.txt_amount.textChanged.connect(self._on_amount_changed)

        self.btn_pay_full = QPushButton(_t("supplier_payment.pay_full"))
        self.btn_pay_full.setObjectName("BtnPayFullSupplier")
        self.btn_pay_full.setProperty("class", "link")
        self.btn_pay_full.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pay_full.setEnabled(self._current_payable > Decimal("0.00"))
        self.btn_pay_full.clicked.connect(self.fill_full_amount)

        amount_row.addWidget(self.txt_amount, 1)
        amount_row.addWidget(self.btn_pay_full)
        amount_container.setFocusProxy(self.txt_amount)
        self.add_field("amount", _t("supplier_payment.amount_label"), amount_container, required=True)

        # Payment Date (defaults to today, max today)
        self.date_payment = QDateEdit(QDate.currentDate())
        self.date_payment.setObjectName("SupplierPayDateEdit")
        configure_calendar_popup(self.date_payment)
        self.date_payment.setMaximumDate(QDate.currentDate())
        self.date_payment.dateChanged.connect(lambda _d: self.clear_field_error("payment_date"))
        self.add_field("payment_date", _t("supplier_payment.payment_date_label"), self.date_payment, required=True)

        # Payment Method (filtered strictly by PaymentMethodKind != CREDIT)
        self.cmb_method = QComboBox()
        self.cmb_method.setObjectName("CmbSupplierPayMethod")
        for method in PaymentService.get_active_methods():
            raw_kind = getattr(method, "kind", None)
            try:
                resolved_kind = PaymentMethodKind(str(raw_kind)) if raw_kind else PaymentMethodKind.OTHER
            except ValueError:
                resolved_kind = PaymentMethodKind.OTHER
            if resolved_kind == PaymentMethodKind.CREDIT:
                continue
            self.cmb_method.addItem(method.name, resolved_kind)
        self.cmb_method.currentIndexChanged.connect(self._on_method_changed)
        self.add_field("method", _t("supplier_payment.method_label"), self.cmb_method, required=True)

        # Method-aware Reference row (hidden for Cash)
        self.txt_reference = QLineEdit()
        self.txt_reference.setObjectName("TxtSupplierPayReference")
        self.add_field("reference", _t("supplier_payment.reference_label"), self.txt_reference)

        # Note
        self.txt_note = QLineEdit()
        self.txt_note.setObjectName("TxtSupplierPayNote")
        self.txt_note.setPlaceholderText(_t("supplier_payment.note_placeholder"))
        self.add_field("note", _t("supplier_payment.note_label"), self.txt_note)

        # Live after-balance preview + inline overpayment warning above footer
        preview_box = QWidget(self)
        preview_layout = QVBoxLayout(preview_box)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(6)

        self.lbl_balance_preview = QLabel()
        self.lbl_balance_preview.setObjectName("PayableAfterSummary")
        self.lbl_balance_preview.setWordWrap(True)
        preview_layout.addWidget(self.lbl_balance_preview)

        self.lbl_overpay_warning = QLabel()
        self.lbl_overpay_warning.setObjectName("PayableOverpayWarning")
        self.lbl_overpay_warning.setWordWrap(True)
        self.lbl_overpay_warning.setVisible(False)
        preview_layout.addWidget(self.lbl_overpay_warning)

        root.insertWidget(root.count() - 1, preview_box)

        self._update_reference_field_for_method()
        self._update_balance_preview()

    def _current_method_kind(self) -> PaymentMethodKind | None:
        data = self.cmb_method.currentData()
        if isinstance(data, PaymentMethodKind):
            return data
        if data is None:
            return None
        try:
            return PaymentMethodKind(str(data))
        except ValueError:
            return PaymentMethodKind.OTHER

    def _on_method_changed(self, _index: int = 0) -> None:
        self.clear_field_error("method")
        self._update_reference_field_for_method()

    def _update_reference_field_for_method(self) -> None:
        """Adapt reference label/placeholder/visibility to selected PaymentMethodKind."""
        kind = self._current_method_kind()
        entry = self._fields["reference"]
        if kind == PaymentMethodKind.CASH:
            self.txt_reference.setVisible(False)
            self._form_layout.setRowVisible(entry.label_widget, False)
            return

        self.txt_reference.setVisible(True)
        self._form_layout.setRowVisible(entry.label_widget, True)
        if kind == PaymentMethodKind.CHEQUE:
            entry.label_widget.setText(_t("supplier_payment.cheque_number_label"))
            self.txt_reference.setPlaceholderText(_t("supplier_payment.cheque_number_placeholder"))
        elif kind == PaymentMethodKind.TRANSFER:
            entry.label_widget.setText(_t("supplier_payment.transfer_ref_label"))
            self.txt_reference.setPlaceholderText(_t("supplier_payment.transfer_ref_placeholder"))
        else:
            entry.label_widget.setText(_t("supplier_payment.reference_label"))
            self.txt_reference.setPlaceholderText(_t("supplier_payment.reference_placeholder"))

    def _parse_amount(self) -> Decimal | None:
        raw = self.txt_amount.text().strip()
        if not raw:
            return None
        try:
            parsed = round_money(Decimal(raw))
        except (InvalidOperation, ValueError):
            return None
        return parsed if parsed > Decimal("0.00") else None

    def _on_amount_changed(self, _text: str = "") -> None:
        self.clear_field_error("amount")
        self._update_balance_preview()

    def _update_balance_preview(self) -> None:
        """Update the live after-balance summary and inline overpayment warning."""
        current = round_money(self._current_payable)
        amount = self._parse_amount() or Decimal("0.00")
        after = round_money(current - amount)

        if current < Decimal("0.00"):
            summary_text = _t(
                "supplier_payment.after_credit_summary",
                current=format_currency(abs(current)),
                after=format_currency(abs(after)),
            )
        elif after < Decimal("0.00"):
            summary_text = _t(
                "supplier_payment.after_balance_summary",
                current=format_currency(current),
                after=_t("supplier.credit_balance", amount=format_currency(abs(after))),
            )
        else:
            summary_text = _t(
                "supplier_payment.after_balance_summary",
                current=format_currency(current),
                after=format_currency(after),
            )
        self.lbl_balance_preview.setText(summary_text)

        owe_baseline = max(current, Decimal("0.00"))
        if amount > owe_baseline:
            excess = round_money(amount - owe_baseline)
            self.lbl_overpay_warning.setText(_t("supplier_payment.overpay_warning", excess=format_currency(excess)))
            self.lbl_overpay_warning.setVisible(True)
        else:
            self.lbl_overpay_warning.setVisible(False)

    def fill_full_amount(self) -> None:
        """Fill the amount field with the full outstanding balance."""
        if self._current_payable > Decimal("0.00"):
            self.txt_amount.setText(f"{round_money(self._current_payable):.2f}")

    def set_field_error(self, key: str, message: str) -> None:
        """Propagate inline invalid styling to `txt_amount` inside the composite amount row."""
        super().set_field_error(key, message)
        if key == "amount" and hasattr(self, "txt_amount"):
            self.txt_amount.setProperty("invalid", "true" if message else "false")
            refresh_style(self.txt_amount)

    def validate(self) -> bool:
        """Validate form fields inline before launching the background payment worker."""
        self.clear_errors()

        raw_amount = self.txt_amount.text().strip()
        if not raw_amount:
            self.set_field_error("amount", _t("supplier_payment.enter_amount"))
        elif self._parse_amount() is None:
            self.set_field_error("amount", _t("supplier_payment.invalid_amount"))

        if self.date_payment.date().toPyDate() > date.today():
            self.set_field_error("payment_date", _t("supplier_payment.future_date_error"))

        if self.cmb_method.count() == 0 or not self.cmb_method.currentText().strip():
            self.set_field_error("method", _t("supplier_payment.no_methods_error"))

        return not self.has_errors()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        enabled = not busy
        for widget in (
            self.txt_amount,
            self.date_payment,
            self.cmb_method,
            self.txt_reference,
            self.txt_note,
            self.btn_primary,
            self.btn_cancel,
        ):
            widget.setEnabled(enabled)
        self.btn_pay_full.setEnabled(enabled and self._current_payable > Decimal("0.00"))

    def submit(self) -> bool:
        """Validate form inputs and submit the supplier payment off the Qt UI thread."""
        if self._busy:
            return False

        if not self.validate():
            for key in self._field_order:
                if self._fields[key].error_text:
                    self._fields[key].widget.setFocus()
                    break
            return False

        current_user = AuthService.get_current_user()
        if not current_user:
            QMessageBox.warning(self, _t("common.error"), _t("supplier_payment.no_user"))
            return False

        amount = self._parse_amount()
        assert amount is not None
        payment_method = self.cmb_method.currentText().strip()
        method_kind = self._current_method_kind()
        reference = None if method_kind == PaymentMethodKind.CASH else (self.txt_reference.text().strip() or None)
        note = self.txt_note.text().strip() or None
        chosen_date = self.date_payment.date().toPyDate()

        self._set_busy(True)
        worker = SupplierPaymentWorker(
            self.supplier_id,
            amount,
            payment_method,
            current_user.id,
            reference=reference,
            note=note,
            payment_date=chosen_date,
            approved_by=self.approved_by,
            parent=self,
        )
        worker.finished_result.connect(self._on_payment_finished)
        start_background_job(worker)
        return True

    def validate_and_record(self) -> bool:
        """Backwards-compatible alias for ``submit()``."""
        return self.submit()

    def _on_payment_finished(self, status: str, payment: object, message: str) -> None:
        if self._is_destroyed:
            return
        self._set_busy(False)
        if status == "ok":
            self.recorded_payment = payment
            recorded_amount = getattr(payment, "amount", None) or self._parse_amount() or Decimal("0.00")
            QMessageBox.information(
                self,
                _t("common.success"),
                _t("supplier_payment.recorded_success", amount=format_currency(recorded_amount)),
            )
            self.accept()
            return

        if status == "value_error":
            logger.warning("Supplier payment validation error: %s", message)
            QMessageBox.warning(self, _t("common.warning"), translate_error(message))
            return

        if status == "permission_error":
            logger.warning("Supplier payment permission denied: %s", message)
            QMessageBox.warning(self, _t("common.warning"), translate_error(message))
            return

        logger.exception("Supplier payment record failed: %s", message)
        QMessageBox.critical(
            self,
            _t("common.error"),
            _t("supplier_payment.record_failed", error=translate_error(message)),
        )
