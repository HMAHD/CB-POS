import logging
from decimal import Decimal, InvalidOperation
from typing import Any

from PyQt6.QtCore import QEvent, QModelIndex, QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QFocusEvent
from PyQt6.QtWidgets import (
    QComboBox,
    QCompleter,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import PaymentMethodKind
from cbpos.core.services.customer_credit_service import CustomerCreditService
from cbpos.core.services.customer_service import CustomerService
from cbpos.core.services.payment_service import PaymentService, classify_method_name
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import format_currency
from cbpos.core.utils.money import round_money
from cbpos.core.utils.permission_helper import check_permission_with_override
from cbpos.i18n import _t
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.decimal_line_edit import DecimalLineEdit
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)


class _CustomerSearchEdit(QLineEdit):
    """Keep QComboBox from treating a pasted search label as a selection on blur."""

    def focusOutEvent(self, event: QFocusEvent) -> None:
        # QComboBox resolves editingFinished by text, even after dismissing the popup.
        with QSignalBlocker(self):
            super().focusOutEvent(event)


class ReceivePaymentDialog(QDialog):
    """Dialog to record a customer payment against their outstanding credit debt."""

    def __init__(
        self,
        customer_id: int | None = None,
        parent: object | None = None,
        *,
        authorized_user: Any = None,
    ):
        """Build the dialog, optionally pre-selecting a customer to receive payment from."""
        super().__init__(parent)
        self.customer_service = CustomerService()
        self.selected_customer_id: int | None = None
        self.recorded_payment = None
        self._authorized_user = authorized_user
        self._customers_by_id: dict[int, Any] = {}
        self._current_debt: Decimal = Decimal("0.00")
        self._current_limit: Decimal = Decimal("0.00")
        self._submitting: bool = False
        self._has_methods: bool = False

        self.setWindowTitle(_t("receive_payment.title"))
        self.setObjectName("ReceivePaymentDialog")
        self.setMinimumSize(540, 520)
        self.resize(600, 540)
        self.init_ui()

        if customer_id:
            self.load_customer(customer_id)
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

    def init_ui(self) -> None:
        """Build the customer selector, balance display, payment form, and action buttons."""
        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(24, 20, 24, 20)

        # Title
        self.title_label = QLabel("")
        self.title_label.setProperty("class", "dialog-title")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)

        # Customer Selector (searchable)
        customer_layout = QHBoxLayout()
        customer_layout.setSpacing(10)
        self.lbl_customer = QLabel("")
        self.lbl_customer.setProperty("class", "bold")
        self.cmb_customer = QComboBox()
        self.cmb_customer.setMinimumWidth(260)
        self.cmb_customer.setEditable(True)
        self.cmb_customer.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        editor = _CustomerSearchEdit(self.cmb_customer)
        self.cmb_customer.setLineEdit(editor)
        editor.setClearButtonEnabled(True)
        editor.installEventFilter(self)
        self.cmb_customer.installEventFilter(self)
        self._customer_completer = QCompleter(self.cmb_customer.model(), self.cmb_customer)
        self._customer_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._customer_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._customer_completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.cmb_customer.setCompleter(self._customer_completer)
        customer_layout.addWidget(self.lbl_customer)
        customer_layout.addWidget(self.cmb_customer, 1)
        layout.addLayout(customer_layout)

        # Outstanding Balance Display Card
        self.balance_frame = QFrame()
        self.balance_frame.setObjectName("BalanceFrame")
        balance_layout = QHBoxLayout(self.balance_frame)
        balance_layout.setContentsMargins(14, 12, 14, 12)
        self.lbl_balance_placeholder = QLabel("")
        self.lbl_balance_placeholder.setProperty("class", "muted")
        self.lbl_balance_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_balance_placeholder.setWordWrap(True)
        self.lbl_outstanding = QLabel("")
        self.lbl_outstanding.setProperty("class", "muted")
        self.lbl_limit = QLabel("")
        self.lbl_limit.setProperty("class", "muted")
        balance_layout.addWidget(self.lbl_balance_placeholder, 1)
        balance_layout.addWidget(self.lbl_outstanding)
        balance_layout.addStretch()
        balance_layout.addWidget(self.lbl_limit)
        layout.addWidget(self.balance_frame)

        # Unclipped inline warning banner (zero debt / overpayment / missing methods)
        self.lbl_amount_hint = QLabel("")
        self.lbl_amount_hint.setProperty("class", "warning-banner")
        self.lbl_amount_hint.setWordWrap(True)
        self.lbl_amount_hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.lbl_amount_hint.setVisible(False)
        layout.addWidget(self.lbl_amount_hint)

        # Form Fields
        form_layout = QFormLayout()
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form_layout.setSpacing(12)
        form_layout.setContentsMargins(0, 4, 0, 4)

        # Amount + Pay Full
        self.lbl_amount = QLabel("")
        amount_layout = QHBoxLayout()
        amount_layout.setSpacing(8)
        self.txt_amount = DecimalLineEdit(bottom=0.0, top=999999999.99, decimals=2, parent=self)
        self.txt_amount.textChanged.connect(self._update_action_state)
        amount_layout.addWidget(self.txt_amount, 1)

        self.btn_pay_full = QPushButton("")
        self.btn_pay_full.setProperty("class", "accent")
        self.btn_pay_full.setAutoDefault(False)
        self.btn_pay_full.clicked.connect(self.fill_full_amount)
        amount_layout.addWidget(self.btn_pay_full)

        form_layout.addRow(self.lbl_amount, amount_layout)

        # Payment Method (loaded from DB, excluding Credit kind)
        self.lbl_method = QLabel("")
        self.cmb_method = QComboBox()
        for m in PaymentService.get_active_methods():
            kind = getattr(m, "kind", None) or classify_method_name(m.name)
            if kind != PaymentMethodKind.CREDIT:
                self.cmb_method.addItem(m.name, m.name)
        self._has_methods = self.cmb_method.count() > 0
        form_layout.addRow(self.lbl_method, self.cmb_method)

        # Reference
        self.lbl_reference = QLabel("")
        self.txt_reference = QLineEdit()
        form_layout.addRow(self.lbl_reference, self.txt_reference)

        # Note
        self.lbl_note = QLabel("")
        self.txt_note = QLineEdit()
        form_layout.addRow(self.lbl_note, self.txt_note)

        layout.addLayout(form_layout)
        layout.addStretch()

        # Standardized Footer [Primary] [Cancel]
        footer_layout, self.btn_record, self.btn_cancel = make_dialog_footer(
            primary_key="receive_payment.btn_record",
            on_primary=self.validate_and_record,
            cancel_key="receive_payment.btn_cancel",
            on_cancel=self.reject,
        )
        layout.addLayout(footer_layout)

        # Connect signals and load data AFTER all widgets exist
        self._customer_completer.activated[QModelIndex].connect(self._on_completer_activated)
        self.cmb_customer.activated.connect(self.on_customer_changed)
        self.cmb_customer.currentIndexChanged.connect(self.on_customer_changed)
        self.cmb_customer.editTextChanged.connect(self._on_customer_text_edited)
        self.load_customers_with_debt()

        # Apply translations and sync button states
        self.retranslate_ui()
        self._update_action_state()

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t() without clobbering active balance."""
        self.setWindowTitle(_t("receive_payment.title"))
        self.title_label.setText(_t("receive_payment.title_alt"))
        self.lbl_customer.setText(_t("receive_payment.customer_label"))
        if self.cmb_customer.lineEdit() is not None:
            self.cmb_customer.lineEdit().setPlaceholderText(_t("receive_payment.search_customer_placeholder"))
        self.lbl_amount.setText(_t("receive_payment.amount_label"))
        self.lbl_method.setText(_t("receive_payment.method_label"))
        self.lbl_reference.setText(_t("receive_payment.reference_label"))
        self.lbl_note.setText(_t("receive_payment.note_label"))
        self.txt_amount.setPlaceholderText(_t("receive_payment.amount_placeholder"))
        self.txt_reference.setPlaceholderText(_t("receive_payment.reference_placeholder"))
        self.txt_note.setPlaceholderText(_t("receive_payment.note_placeholder"))
        self.btn_pay_full.setText(_t("receive_payment.btn_pay_full"))
        self.btn_record.setText(_t("receive_payment.btn_record"))
        self.btn_cancel.setText(_t("receive_payment.btn_cancel"))
        self._render_balance_labels()

    def _render_balance_labels(self) -> None:
        if not self.selected_customer_id:
            self.lbl_balance_placeholder.setText(_t("receive_payment.select_customer_prompt"))
            self.lbl_balance_placeholder.setVisible(True)
            self.lbl_outstanding.setVisible(False)
            self.lbl_limit.setVisible(False)
        else:
            self.lbl_balance_placeholder.setVisible(False)
            self.lbl_outstanding.setVisible(True)
            self.lbl_limit.setVisible(True)
            self.lbl_outstanding.setText(
                f"{_t('receive_payment.outstanding_label')} {format_currency(self._current_debt)}"
            )
            self.lbl_outstanding.setProperty("class", "debit" if self._current_debt > Decimal("0.00") else "muted")
            self.lbl_limit.setText(f"{_t('receive_payment.limit_label')} {format_currency(self._current_limit)}")
            refresh_style(self.lbl_outstanding)

    def _update_action_state(self) -> None:
        """Gate Pay Full / Record Payment and display inline validation hints."""
        has_customer = self.selected_customer_id is not None
        has_debt = has_customer and self._current_debt > Decimal("0.00")

        self.btn_pay_full.setEnabled(has_debt and not self._submitting)

        hint = ""
        can_record = has_debt and self._has_methods and not self._submitting
        if not self._has_methods:
            hint = _t("receive_payment.no_methods_error")
            can_record = False
        elif has_customer and not has_debt:
            hint = _t("receive_payment.no_debt_hint")
            can_record = False
        elif has_debt:
            raw = self.txt_amount.text().strip()
            if raw:
                try:
                    val = round_money(Decimal(raw))
                    if val > self._current_debt:
                        hint = _t(
                            "receive_payment.overpay_hint",
                            amount=format_currency(val),
                            debt=format_currency(self._current_debt),
                        )
                        can_record = False
                except (InvalidOperation, ValueError):
                    pass

        self.lbl_amount_hint.setText(hint)
        self.lbl_amount_hint.setVisible(bool(hint))
        self.btn_record.setEnabled(can_record)

    @staticmethod
    def _account_label(customer: Any) -> str:
        """Keep the account number visible even when the name is long."""
        company = f" · {customer.company_name}" if customer.company_name else ""
        return f"#{customer.id} · {customer.name}{company}"

    def load_customers_with_debt(self) -> None:
        """Load active customers into the searchable combo box, debtors first."""
        customers = self.customer_service.get_all_customers() or []
        customers = sorted(
            customers,
            key=lambda c: (0 if (c.current_debt or Decimal("0")) > 0 else 1, (c.name or "").lower()),
        )
        self._customers_by_id = {}
        self.cmb_customer.blockSignals(True)
        self.cmb_customer.clear()

        for customer in customers:
            self._customers_by_id[customer.id] = customer
            debt = Decimal(str(customer.current_debt or "0.00"))
            phone = f" · {customer.phone}" if getattr(customer, "phone", None) else ""
            debt_str = f" — {_t('receive_payment.debt_label')} {format_currency(debt)}" if debt > 0 else ""
            self.cmb_customer.addItem(f"{self._account_label(customer)}{phone}{debt_str}", customer.id)

        self.cmb_customer.setCurrentIndex(-1)
        if self.cmb_customer.lineEdit() is not None:
            self.cmb_customer.lineEdit().clear()
        self.cmb_customer.blockSignals(False)

        if self._customer_completer is not None:
            self._customer_completer.setModel(self.cmb_customer.model())

    def eventFilter(self, watched, event):
        """Return in the customer search must never trigger the default payment button."""
        if (
            event.type() == QEvent.Type.KeyPress
            and watched in (self.cmb_customer, self.cmb_customer.lineEdit())
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not self._customer_completer.popup().isVisible()
        ):
            return True
        return super().eventFilter(watched, event)

    def _on_completer_activated(self, index: QModelIndex) -> None:
        """Resolve the filtered popup row by account ID, independent of its label."""
        customer_id = index.data(Qt.ItemDataRole.UserRole)
        row = self.cmb_customer.findData(customer_id) if customer_id is not None else -1
        self.cmb_customer.setCurrentIndex(row)
        if row < 0 or self.selected_customer_id != customer_id:
            self.on_customer_changed(row)

    def _on_customer_text_edited(self, text: str) -> None:
        """Typing can invalidate a selection, but cannot identify an account."""
        if self.selected_customer_id is not None and text != self.cmb_customer.itemText(
            self.cmb_customer.currentIndex()
        ):
            self.on_customer_changed(-1)

    def load_customer(self, customer_id: int) -> None:
        """Pre-select a customer in the combo box."""
        for i in range(self.cmb_customer.count()):
            if self.cmb_customer.itemData(i) == customer_id:
                self.cmb_customer.setCurrentIndex(i)
                self.on_customer_changed(i)
                break
        self._reset_customer_cursor()

    def _reset_customer_cursor(self) -> None:
        from PyQt6 import sip

        line_edit = self.cmb_customer.lineEdit()
        if line_edit is not None and not sip.isdeleted(line_edit):
            line_edit.setCursorPosition(0)
            QTimer.singleShot(0, self._apply_customer_cursor_zero)

    def _apply_customer_cursor_zero(self) -> None:
        from PyQt6 import sip

        if sip.isdeleted(self):
            return
        line_edit = self.cmb_customer.lineEdit()
        if line_edit is not None and not sip.isdeleted(line_edit):
            line_edit.setCursorPosition(0)

    def on_customer_changed(self, index: int) -> None:
        """Update balance display when customer selection changes."""
        customer_id = self.cmb_customer.itemData(index) if index >= 0 else None
        if not customer_id:
            self.selected_customer_id = None
            self._current_debt = Decimal("0.00")
            self._current_limit = Decimal("0.00")
            self._render_balance_labels()
            self._update_action_state()
            return

        self.selected_customer_id = customer_id
        summary = None
        try:
            summary = CustomerCreditService.get_customer_summary(customer_id)
        except Exception as e:
            logger.warning("Failed to fetch credit summary for customer %s: %s", customer_id, e)
        if summary:
            self._current_debt = round_money(Decimal(str(summary.get("current_debt") or "0.00")))
            self._current_limit = round_money(Decimal(str(summary.get("credit_limit") or "0.00")))
        else:
            cached = self._customers_by_id.get(customer_id)
            self._current_debt = round_money(Decimal(str(getattr(cached, "current_debt", 0) or "0.00")))
            self._current_limit = round_money(Decimal(str(getattr(cached, "credit_limit", 0) or "0.00")))
        self._render_balance_labels()
        self._update_action_state()
        self._reset_customer_cursor()

    def fill_full_amount(self) -> None:
        """Fill the amount field with the full outstanding balance."""
        if not self.selected_customer_id or self._current_debt <= Decimal("0.00"):
            return
        self.txt_amount.setText(f"{self._current_debt:.2f}")

    def validate_and_record(self) -> None:
        """Validate permission and inputs, then record the payment."""
        if self._submitting:
            return

        if not self.selected_customer_id:
            QMessageBox.warning(
                self, _t("receive_payment.input_error_title"), _t("receive_payment.select_customer_error")
            )
            return

        if not self._has_methods:
            QMessageBox.warning(self, _t("common.error"), _t("receive_payment.no_methods_error"))
            return

        authorized_user = self._authorized_user
        if authorized_user is None:
            authorized_user = check_permission_with_override(Permissions.CREDIT_RECEIVE_PAYMENT, self)
        if not authorized_user:
            return

        amount_text = self.txt_amount.text().strip()
        if not amount_text:
            QMessageBox.warning(self, _t("receive_payment.input_error_title"), _t("receive_payment.enter_amount_error"))
            return

        try:
            raw = Decimal(amount_text)
            if not raw.is_finite():
                raise ValueError("Non-finite amount")
            amount = round_money(raw)
            if amount <= Decimal("0.00"):
                raise ValueError("Non-positive amount")
        except (InvalidOperation, ValueError):
            QMessageBox.warning(
                self, _t("receive_payment.input_error_title"), _t("receive_payment.invalid_amount_error")
            )
            return

        payment_method = self.cmb_method.currentData() or self.cmb_method.currentText().strip()
        if not payment_method:
            QMessageBox.warning(self, _t("common.error"), _t("receive_payment.no_methods_error"))
            return

        reference = self.txt_reference.text().strip() or None
        note = self.txt_note.text().strip() or None

        self._submitting = True
        self._update_action_state()
        try:
            payment = CustomerCreditService.record_payment(
                customer_id=self.selected_customer_id,
                amount=amount,
                payment_method=payment_method,
                user_id=authorized_user.id,
                reference=reference,
                note=note,
            )
            self.recorded_payment = payment
            cust = self._customers_by_id.get(self.selected_customer_id)
            customer_name = self._account_label(cust) if cust is not None else self.cmb_customer.currentText()
            QMessageBox.information(
                self,
                _t("receive_payment.success_title"),
                _t(
                    "receive_payment.success_message",
                    amount=format_currency(amount),
                    customer=customer_name,
                ),
            )
            self.accept()
        except ValueError as e:
            logger.warning("Receive payment validation error: %s", e)
            QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
        except Exception as e:
            logger.exception("Receive payment record failed: %s", e)
            QMessageBox.critical(
                self, _t("common.error"), _t("receive_payment.record_failed", error=translate_error(str(e)))
            )
        finally:
            self._submitting = False
            self._update_action_state()
