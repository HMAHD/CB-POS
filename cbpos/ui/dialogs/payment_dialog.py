import itertools
import logging
from collections.abc import Callable
from decimal import Decimal

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.customer_service import CustomerService
from cbpos.core.services.payment_service import RESERVED_SHORTCUTS, PaymentService, normalize_shortcut
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.formatters import format_currency
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t
from cbpos.ui.dialogs.input_parsing import (
    PRICE_MAX_VALUE,
    PRICE_MIN_VALUE,
    make_decimal_validator,
    parse_strict_decimal,
)
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)


class PaymentDialog(QDialog):
    """Dialog for splitting checkout payment across one or more methods (cash, card, credit, etc.) and confirming
    the sale."""

    def __init__(
        self,
        total_amount: Decimal,
        parent=None,
        customer=None,
        on_finish: Callable[["PaymentDialog"], bool | None] | None = None,
    ):
        """Initialize the dialog for the given total, load payment methods, and disable the parent's Enter
        shortcuts while this dialog is open."""
        super().__init__(parent)
        self.total_amount = total_amount
        self.customer = customer
        self._initial_customer = customer
        self.customer_id = customer.id if customer else None
        self._credit_combo_customer_id: int | None = self.customer_id
        self._credit_signals_connected = False
        self._on_finish = on_finish
        self._committing = False
        self._loyalty_points_redeemed = 0
        self._loyalty_discount_value = Decimal("0.00")
        self._tax_invoice_details: dict | None = None
        self.payments = []  # List of {'method': str, 'amount': Decimal}
        self.payment_methods = []

        self.setWindowTitle(_t("payment.title"))
        screen = QApplication.primaryScreen().availableGeometry()
        width = min(920, int(screen.width() * 0.90))
        height = min(700, int(screen.height() * 0.90))
        self.resize(width, height)
        self.setMinimumSize(640, 520)
        self.setObjectName("PaymentDialog")

        self.load_payment_methods()
        self.init_ui()
        self.setup_shortcuts()

        # Disable parent Enter shortcuts while this dialog is open
        self._disabled_shortcuts: list[QShortcut] = []
        if parent is not None:
            for attr_name in ("shortcut_enter", "shortcut_num_enter"):
                shortcut = getattr(parent, attr_name, None)
                if shortcut and shortcut.isEnabled():
                    shortcut.setEnabled(False)
                    self._disabled_shortcuts.append(shortcut)
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

    def done(self, result: int) -> None:
        """Re-enable parent shortcuts before closing."""
        for shortcut in self._disabled_shortcuts:
            shortcut.setEnabled(True)
        self._disabled_shortcuts.clear()
        super().done(result)

    def reject(self) -> None:
        """Ignore Escape / Cancel dismissal while a background checkout commit is running."""
        if self._committing:
            return
        super().reject()

    def closeEvent(self, event) -> None:
        """Keep dialog open while an async checkout commit is in flight."""
        if self._committing:
            event.ignore()
            return
        super().closeEvent(event)

    def set_committing(self, committing: bool) -> None:
        """Lock/unlock dialog controls while the sale commit runs off the UI thread."""
        self._committing = committing
        enabled = not committing
        self.btn_cancel.setEnabled(enabled)
        self.btn_add.setEnabled(enabled)
        self.txt_amount.setEnabled(enabled)
        self.list_payments.setEnabled(enabled)
        for btn, _ in getattr(self, "_method_buttons", []):
            btn.setEnabled(enabled)
        if committing:
            self.btn_finish.setEnabled(False)
        else:
            self.update_balance()

    def complete_commit(self, success: bool) -> None:
        """Finalize an async ``_on_finish`` commit on the UI thread."""
        self._committing = False
        if success:
            self.accept()
        else:
            self.set_committing(False)

    def load_payment_methods(self):
        """Load the active payment methods from PaymentService."""
        self.payment_methods = PaymentService.get_active_methods()

    def init_ui(self):
        """Build the method tiles, applied-payments list, numpad, and action buttons."""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(12)

        # ── Top Banner ───────────────────────────────────────────
        self.lbl_remaining = QLabel("")
        self.lbl_remaining.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_remaining.setWordWrap(True)
        self.lbl_remaining.setObjectName("PaymentRemainingLabel")
        main_layout.addWidget(self.lbl_remaining)

        # ── Scrollable Content Area (Left: Methods + List | Right: Numpad) ──
        # Pinning top balance banner and bottom action bar outside the scroll area
        # keeps Balance and Finish always visible on narrow screens / si / ta (#1123 U13).
        self._content_scroll = QScrollArea()
        self._content_scroll.setWidgetResizable(True)
        self._content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content_container = QWidget()
        content_layout = QHBoxLayout(content_container)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(16)

        # --- LEFT COLUMN: Method Tiles + Applied Payments ---
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(10)

        # Section Header: Payment Method
        self.lbl_methods = QLabel("")
        self.lbl_methods.setObjectName("PaymentMethodsHeader")
        left_layout.addWidget(self.lbl_methods)

        # Method Tiles — build rows of 2 with explicit HBox spacing
        self._method_buttons = []
        current_row_layout = None
        for i, method in enumerate(self.payment_methods):
            if i % 2 == 0:
                current_row_layout = QHBoxLayout()
                current_row_layout.setSpacing(12)
                left_layout.addLayout(current_row_layout)

            btn = QPushButton()
            btn.setFixedHeight(56)
            btn.setObjectName("PayMethodBtn")
            btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

            if method.is_cash:
                btn.setProperty("methodType", "cash")
            else:
                btn.setProperty("methodType", "other")

            btn_inner = QVBoxLayout(btn)
            btn_inner.setContentsMargins(6, 4, 6, 4)
            btn_inner.setSpacing(0)

            # Shortcut badge in top-right corner
            if method.shortcut:
                lbl_sc = QLabel(method.shortcut)
                lbl_sc.setObjectName("PayMethodShortcut")
                lbl_sc.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
                btn_inner.addWidget(lbl_sc)
            else:
                btn_inner.addStretch()

            lbl_name = QLabel(method.name.upper())
            lbl_name.setObjectName("PayMethodName")
            lbl_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            btn_inner.addWidget(lbl_name)
            btn_inner.addStretch()

            btn.clicked.connect(lambda checked, m=method, b=btn: self.select_method(m, b))
            current_row_layout.addWidget(btn)
            self._method_buttons.append((btn, method))

        # Pad last row if odd number of methods
        if len(self.payment_methods) % 2 == 1 and current_row_layout:
            current_row_layout.addStretch()

        # Customer Combo (shown only for CREDIT)
        self.lbl_customer = QLabel("")
        self.lbl_customer.setObjectName("PaymentFieldLabel")
        self.cmb_customer = QComboBox()
        self.cmb_customer.setObjectName("PaymentCustomerCombo")
        self._customers_loaded = False
        self.lbl_customer.setVisible(False)
        self.cmb_customer.setVisible(False)
        left_layout.addWidget(self.lbl_customer)
        left_layout.addWidget(self.cmb_customer)

        # Loyalty Redemption Panel (ADR-0002)

        self.loyalty_frame = QFrame()
        self.loyalty_frame.setObjectName("PaymentLoyaltyFrame")
        loyalty_layout = QVBoxLayout(self.loyalty_frame)
        loyalty_layout.setContentsMargins(10, 8, 10, 8)
        loyalty_layout.setSpacing(6)

        self.lbl_loyalty_header = QLabel(_t("payment.loyalty_section"))
        self.lbl_loyalty_header.setObjectName("PaymentMethodsHeader")
        loyalty_layout.addWidget(self.lbl_loyalty_header)

        self._loyalty_row_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._loyalty_row_layout.setSpacing(8)

        self.lbl_loyalty_info = QLabel("")
        self.lbl_loyalty_info.setObjectName("PaymentLoyaltyInfo")
        self.lbl_loyalty_info.setWordWrap(True)
        self._loyalty_row_layout.addWidget(self.lbl_loyalty_info, stretch=1)

        self.lbl_redeemed = QLabel("")
        self.lbl_redeemed.setObjectName("PaymentLoyaltyRedeemed")
        self.lbl_redeemed.setWordWrap(True)
        self.lbl_redeemed.setVisible(False)
        self._loyalty_row_layout.addWidget(self.lbl_redeemed)

        self.btn_redeem = QPushButton(_t("payment.loyalty_redeem_btn"))
        self.btn_redeem.setObjectName("BtnRedeemLoyalty")
        self.btn_redeem.setMinimumHeight(34)
        self.btn_redeem.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.btn_redeem.clicked.connect(self._on_redeem_clicked)
        self._loyalty_row_layout.addWidget(self.btn_redeem)

        self.btn_cancel_redeem = QPushButton(_t("payment.loyalty_cancel_redeem"))
        self.btn_cancel_redeem.setObjectName("BtnCancelLoyalty")
        self.btn_cancel_redeem.setMinimumHeight(34)
        self.btn_cancel_redeem.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.btn_cancel_redeem.setVisible(False)
        self.btn_cancel_redeem.clicked.connect(self.cancel_loyalty_redemption)
        self._loyalty_row_layout.addWidget(self.btn_cancel_redeem)

        loyalty_layout.addLayout(self._loyalty_row_layout)
        left_layout.addWidget(self.loyalty_frame)
        self._update_loyalty_display()

        # Tax Invoice Section (#814)
        self._tax_invoice_row_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._tax_invoice_row_layout.setSpacing(8)
        self.chk_tax_invoice = QCheckBox(_t("tax_invoice.issue_tax_invoice_checkbox"))
        self.chk_tax_invoice.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.chk_tax_invoice.toggled.connect(self._on_tax_invoice_toggled)

        self.btn_tax_invoice_details = QPushButton(_t("tax_invoice.edit_buyer_details"))
        self.btn_tax_invoice_details.setObjectName("BtnTaxInvoiceDetails")
        self.btn_tax_invoice_details.setMinimumHeight(28)
        self.btn_tax_invoice_details.setVisible(False)
        self.btn_tax_invoice_details.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.btn_tax_invoice_details.clicked.connect(self._edit_buyer_details)

        self._tax_invoice_row_layout.addWidget(self.chk_tax_invoice)
        self._tax_invoice_row_layout.addWidget(self.btn_tax_invoice_details)
        self._tax_invoice_row_layout.addStretch()
        left_layout.addLayout(self._tax_invoice_row_layout)

        self._check_tax_invoice_eligibility()

        # Section Header: Applied Payments
        self.lbl_applied = QLabel("")
        self.lbl_applied.setObjectName("PaymentMethodsHeader")
        left_layout.addWidget(self.lbl_applied)

        # Payment List — compact, grows only as needed. The cap is raised
        # to fit 4-5 typical split payments (#267): 160px only ever fit
        # ~2.5 rows, so a 3rd+ payment scrolled internally and the row
        # sitting right at the 160px cutoff got visually clipped mid-render.
        # The trailing stretch that used to follow this list handed any
        # leftover vertical space to empty space below instead of the list
        # itself -- giving the list its own layout stretch factor instead
        # makes it the thing that grows into freed-up space, up to the cap.
        self.list_payments = QListWidget()
        self.list_payments.setObjectName("PaymentList")
        self.list_payments.setAccessibleName(_t("payment.applied_label"))
        self.list_payments.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.list_payments.setMaximumHeight(280)
        self.list_payments.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.list_payments.installEventFilter(self)
        left_layout.addWidget(self.list_payments, 1)

        content_layout.addWidget(left_widget, stretch=4)

        # --- RIGHT COLUMN: Amount Input + Numpad + Add Button ---
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        # Selected method label
        self.lbl_selected_method = QLabel("")
        self.lbl_selected_method.setObjectName("PaymentMethodLabel")
        self.lbl_selected_method.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_layout.addWidget(self.lbl_selected_method)

        # Amount Input (single C-locale policy matching add_payment validation)
        self.txt_amount = QLineEdit()
        self.txt_amount.setObjectName("PaymentAmountInput")
        self.txt_amount.setPlaceholderText("")
        self.txt_amount.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.txt_amount.setValidator(make_decimal_validator(PRICE_MIN_VALUE, PRICE_MAX_VALUE, 2, self))
        self.txt_amount.textEdited.connect(self._clear_amount_note)
        right_layout.addWidget(self.txt_amount)

        # Inline amount note (e.g. non-cash clamped warning)
        self.lbl_amount_note = QLabel("")
        self.lbl_amount_note.setObjectName("PaymentAmountNote")
        self.lbl_amount_note.setProperty("class", "warning-hint")
        self.lbl_amount_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_amount_note.setWordWrap(True)
        self.lbl_amount_note.setVisible(False)
        right_layout.addWidget(self.lbl_amount_note)

        # Numpad Grid — wrapped in container to prevent stretching
        # Sized from the dialog's own height (computed from screen geometry
        # above, before any numpad button exists) rather than a fixed 72px,
        # so it doesn't overflow a small/low-res window (#210). Read at
        # construction time only — not a live resizeEvent — since the
        # buttons are setFixedSize themselves and would create a circular
        # "panel can't shrink below what the buttons already need" loop if
        # this were recomputed off their own container's size later.
        _BTN_SIZE = max(48, min(56, (min(self.height(), 620) - 310) // 4))
        _SPACING = 6
        numpad_widget = QWidget()
        numpad_widget.setObjectName("PaymentListItemWidget")
        numpad_w = _BTN_SIZE * 3 + _SPACING * 2
        numpad_h = _BTN_SIZE * 4 + _SPACING * 3
        numpad_widget.setFixedSize(numpad_w, numpad_h)
        numpad_grid = QGridLayout(numpad_widget)
        numpad_grid.setContentsMargins(0, 0, 0, 0)
        numpad_grid.setHorizontalSpacing(_SPACING)
        numpad_grid.setVerticalSpacing(_SPACING)

        numpad_keys = [
            ("7", 0, 0),
            ("8", 0, 1),
            ("9", 0, 2),
            ("4", 1, 0),
            ("5", 1, 1),
            ("6", 1, 2),
            ("1", 2, 0),
            ("2", 2, 1),
            ("3", 2, 2),
            ("C", 3, 0),
            ("0", 3, 1),
            (".", 3, 2),
        ]

        for key, r, c in numpad_keys:
            btn = QPushButton(key)
            btn.setObjectName("NumpadBtn")
            btn.setFixedSize(_BTN_SIZE, _BTN_SIZE)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

            if key == "C":
                btn.setProperty("btnType", "clear")
                btn.clicked.connect(self._on_numpad_clear)
            elif key == ".":
                btn.clicked.connect(self._on_numpad_dot)
            else:
                btn.clicked.connect(lambda checked, d=key: self._on_numpad_digit(d))

            numpad_grid.addWidget(btn, r, c)

        # Center the numpad
        numpad_wrapper = QHBoxLayout()
        numpad_wrapper.addStretch()
        numpad_wrapper.addWidget(numpad_widget)
        numpad_wrapper.addStretch()
        right_layout.addLayout(numpad_wrapper)

        # Add Payment Button
        self.btn_add = QPushButton("")
        self.btn_add.setObjectName("BtnAddPayment")
        self.btn_add.setFixedHeight(44)
        self.btn_add.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.btn_add.clicked.connect(self.add_payment)
        right_layout.addWidget(self.btn_add)

        right_layout.addStretch()
        content_layout.addWidget(right_widget, stretch=5)

        self._content_scroll.setWidget(content_container)
        main_layout.addWidget(self._content_scroll, stretch=1)

        # ── Bottom Action Bar ────────────────────────────────────
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setObjectName("PaymentSeparator")
        main_layout.addWidget(separator)

        self.lbl_f12_hint = QLabel("")
        self.lbl_f12_hint.setObjectName("PaymentF12Hint")
        self.lbl_f12_hint.setProperty("class", "muted")
        self.lbl_f12_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_f12_hint.setWordWrap(True)
        main_layout.addWidget(self.lbl_f12_hint)

        action_layout = QHBoxLayout()
        action_layout.setSpacing(12)

        self.btn_cancel = QPushButton("")
        self.btn_cancel.setObjectName("BtnCancel")
        self.btn_cancel.setProperty("class", "secondary")
        self.btn_cancel.setFixedHeight(48)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_finish = QPushButton("")
        self.btn_finish.setObjectName("BtnFinishSale")
        self.btn_finish.setProperty("class", "primary")
        self.btn_finish.setFixedHeight(48)
        self.btn_finish.setEnabled(False)
        self.btn_finish.setToolTip(_t("payment.finish_tooltip_remaining", amount=format_currency(self.total_amount)))
        self.btn_finish.clicked.connect(self._finish_sale)

        action_layout.addWidget(self.btn_finish, stretch=2)
        action_layout.addWidget(self.btn_cancel, stretch=1)
        main_layout.addLayout(action_layout)

        # Explicit keyboard tab sequence (#1123 U09)
        tab_chain: list[QWidget] = [self.txt_amount, self.btn_add]
        tab_chain.extend(btn for btn, _ in self._method_buttons)
        tab_chain.extend(
            [
                self.cmb_customer,
                self.btn_redeem,
                self.btn_cancel_redeem,
                self.chk_tax_invoice,
                self.btn_tax_invoice_details,
                self.list_payments,
                self.btn_finish,
                self.btn_cancel,
            ]
        )
        for prev_w, next_w in itertools.pairwise(tab_chain):
            QWidget.setTabOrder(prev_w, next_w)

        # Auto-select first method
        self.current_method = None
        self._active_btn = None
        if self.payment_methods:
            first_btn = self._method_buttons[0][0]
            self.select_method(self.payment_methods[0], first_btn)

        # Apply translations and sync initial button state (enables Finish for 0.00 carts)
        self.retranslate_ui()
        self.update_balance()
        self._update_responsive_layouts()
        if self.get_remaining_amount() > 0:
            self.txt_amount.setFocus()
            self.txt_amount.selectAll()

    def _is_quick_pay_enabled(self) -> bool:
        from cbpos.core.services.config_service import ConfigService

        return bool(ConfigService.get("quick_pay_enabled"))

    def _update_responsive_layouts(self) -> None:
        """Stack loyalty and buyer-details rows vertically on narrow widths or long translations."""
        if not hasattr(self, "_loyalty_row_layout"):
            return
        narrow = self.width() < 780
        loyalty_needed = (
            self.lbl_loyalty_info.fontMetrics().horizontalAdvance(self.lbl_loyalty_info.text())
            + (self.btn_redeem.sizeHint().width() if not self.btn_redeem.isHidden() else 0)
            + (self.btn_cancel_redeem.sizeHint().width() if not self.btn_cancel_redeem.isHidden() else 0)
            + 48
        )
        left_w = max(240, int((self.width() - 48) * 4 / 9) - 24)
        loyalty_dir = (
            QBoxLayout.Direction.TopToBottom if narrow or loyalty_needed > left_w else QBoxLayout.Direction.LeftToRight
        )
        self._loyalty_row_layout.setDirection(loyalty_dir)

        tax_needed = (
            self.chk_tax_invoice.sizeHint().width()
            + (self.btn_tax_invoice_details.sizeHint().width() if not self.btn_tax_invoice_details.isHidden() else 0)
            + 24
        )
        tax_dir = (
            QBoxLayout.Direction.TopToBottom if narrow or tax_needed > left_w else QBoxLayout.Direction.LeftToRight
        )
        self._tax_invoice_row_layout.setDirection(tax_dir)

    def resizeEvent(self, event) -> None:
        """Reflow loyalty and tax invoice rows when dialog width changes."""
        super().resizeEvent(event)
        self._update_responsive_layouts()

    def eventFilter(self, obj, event):
        """Support keyboard selection and Delete key removal on the applied payments list."""
        if obj is getattr(self, "list_payments", None):
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Delete:
                item = self.list_payments.currentItem()
                if item is not None:
                    self._remove_payment(item)
                    return True
            if event.type() == QEvent.Type.FocusIn:
                if self.list_payments.count() > 0 and self.list_payments.currentRow() < 0:
                    self.list_payments.setCurrentRow(0)
        return super().eventFilter(obj, event)

    def _on_enter_pressed(self) -> None:
        """Enter activates focused action button, adds payment, or finishes covered sale."""
        focus = self.focusWidget()
        if isinstance(focus, QPushButton) and focus.isEnabled():
            method_btns = {b for b, _ in self._method_buttons}
            if (
                focus in method_btns
                or focus
                in (
                    self.btn_finish,
                    self.btn_add,
                    self.btn_cancel,
                    self.btn_redeem,
                    self.btn_cancel_redeem,
                    self.btn_tax_invoice_details,
                )
                or focus.objectName() == "BtnRemovePayment"
            ):
                focus.click()
                return
        if self.txt_amount.text().strip():
            self.add_payment()
        elif self.btn_finish.isEnabled():
            self._finish_sale()

    def _sync_f12_labels(self, remaining: Decimal) -> None:
        """Keep Finish button text, tooltip, and F12 hint accurate for bill state and setting."""
        if self.btn_finish.isEnabled():
            self.btn_finish.setText(_t("payment.finish_sale"))
            self.btn_finish.setToolTip("")
            self.lbl_f12_hint.setText(_t("payment.f12_hint_finish"))
        elif remaining > 0:
            self.btn_finish.setText(_t("payment.finish_sale_no_shortcut"))
            amt = format_currency(remaining)
            if self._is_quick_pay_enabled():
                self.btn_finish.setToolTip(_t("payment.finish_tooltip_remaining_quick_cash", amount=amt))
                self.lbl_f12_hint.setText(_t("payment.f12_hint_quick_cash", amount=amt))
            else:
                self.btn_finish.setToolTip(_t("payment.finish_tooltip_remaining", amount=amt))
                self.lbl_f12_hint.setText(_t("payment.f12_hint_disabled"))
        else:
            self.btn_finish.setText(_t("payment.finish_sale_no_shortcut"))
            self.lbl_f12_hint.setText("")

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t()."""
        self.setWindowTitle(_t("payment.title"))
        self.lbl_remaining.setText(f"{_t('payment.remaining')} {format_currency(self.total_amount)}")
        self.lbl_methods.setText(_t("payment.method_label"))
        self.lbl_customer.setText(_t("payment.customer_label"))
        self.lbl_applied.setText(_t("payment.applied_label"))
        self.list_payments.setAccessibleName(_t("payment.applied_label"))
        self.txt_amount.setPlaceholderText(_t("payment.enter_amount_placeholder"))
        self.btn_add.setText(_t("payment.add_payment"))
        self.btn_cancel.setText(_t("payment.cancel"))
        self.chk_tax_invoice.setText(_t("tax_invoice.issue_tax_invoice_checkbox"))
        self.btn_tax_invoice_details.setText(_t("tax_invoice.edit_buyer_details"))
        self._sync_f12_labels(self.get_remaining_amount())
        self._update_responsive_layouts()

    def setup_shortcuts(self):
        """Wire the Enter key, F12 quick-cash shortcut, and each payment method's configured shortcut key."""
        # Dialog-scoped Enter shortcut: add payment if amount entered, else finish sale if covered
        QShortcut(QKeySequence(Qt.Key.Key_Return), self).activated.connect(self._on_enter_pressed)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self).activated.connect(self._on_enter_pressed)

        # F12 Quick Pay (Cash)
        self.shortcut_f12 = QShortcut(QKeySequence("F12"), self)
        self.shortcut_f12.activated.connect(self.quick_pay_cash)

        # Dynamic shortcuts from DB. Two QShortcuts on one key are ambiguous
        # and neither fires, so a stored key that collides with ours or an
        # earlier method's (old DBs, e.g. Cash seeded on F12) is skipped
        # rather than breaking F12/Enter (#640).
        used = set(RESERVED_SHORTCUTS)
        for btn, method in self._method_buttons:
            if not method.shortcut:
                continue
            key = normalize_shortcut(method.shortcut)
            if key in used:
                logger.warning(
                    "Skipping shortcut '%s' for payment method '%s': key already in use",
                    method.shortcut,
                    method.name,
                )
                continue
            seq = QKeySequence(method.shortcut)
            if seq.isEmpty():
                logger.warning("Invalid shortcut '%s' for payment method '%s'", method.shortcut, method.name)
                continue
            used.add(key)
            sc = QShortcut(seq, self)
            sc.activated.connect(lambda m=method, b=btn: self.select_method(m, b))

    def ensure_customers_loaded(self) -> None:
        """Lazy-load CREDIT customers on first credit payment selection."""
        if not self._customers_loaded:
            self.load_customers()

    @staticmethod
    def _format_customer_label(customer) -> str:
        """Format a unique, disambiguated customer label for the Credit selector."""
        parts = [f"#{customer.id} · {customer.name}"]
        if getattr(customer, "company_name", None):
            parts[0] += f" · {customer.company_name}"
        if getattr(customer, "phone", None):
            return f"{parts[0]} — {customer.phone}"
        return parts[0]

    def _has_credit_payments(self) -> bool:
        """Return True if any applied payment row is a Credit payment."""
        from cbpos.core.constants.status import PaymentMethodKind
        from cbpos.core.services.payment_service import classify_method_name

        methods_by_name = {m.name: m for m in self.payment_methods}
        return any(
            (getattr(methods_by_name.get(p["method"]), "kind", None) or classify_method_name(p["method"]))
            == PaymentMethodKind.CREDIT
            for p in self.payments
        )

    def _on_credit_customer_index_changed(self, index: int) -> None:
        """Track the model-backed customer ID selected from the combo box."""
        if index >= 0:
            self._credit_combo_customer_id = self.cmb_customer.itemData(index)
        else:
            self._credit_combo_customer_id = None

    def _on_credit_customer_activated(self, index: int) -> None:
        """Record the explicitly activated customer from dropdown or completer."""
        self._credit_combo_customer_id = self.cmb_customer.itemData(index) if index >= 0 else None

    def _on_credit_customer_text_edited(self, text: str) -> None:
        """Clear the stored credit customer ID as soon as free text diverges from the selected item."""
        cur_idx = self.cmb_customer.currentIndex()
        if cur_idx >= 0 and text == self.cmb_customer.itemText(cur_idx):
            self._credit_combo_customer_id = self.cmb_customer.itemData(cur_idx)
            return
        if self._credit_combo_customer_id is None:
            return
        idx = self.cmb_customer.findData(self._credit_combo_customer_id)
        if idx < 0 or text != self.cmb_customer.itemText(idx):
            self._credit_combo_customer_id = None
            line_edit = self.cmb_customer.lineEdit()
            cursor_pos = line_edit.cursorPosition() if line_edit is not None else 0
            self.cmb_customer.blockSignals(True)
            self.cmb_customer.setCurrentIndex(-1)
            if line_edit is not None:
                line_edit.setText(text)
                line_edit.setCursorPosition(min(cursor_pos, len(text)))
            self.cmb_customer.blockSignals(False)

    def load_customers(self):
        """Populate the customer combo used for CREDIT payments.

        Items store customer.id as userData and start unselected when no customer
        is attached to the cart (R07). Labels include the customer ID, company
        name, and phone number so duplicate names are always distinguishable.
        """
        self._customers_loaded = True
        self.cmb_customer.blockSignals(True)
        self.cmb_customer.clear()
        customers = CustomerService().get_all_customers()
        for c in customers:
            self.cmb_customer.addItem(self._format_customer_label(c), userData=c.id)

        if self.customer_id:
            idx = self.cmb_customer.findData(self.customer_id)
            if idx >= 0:
                self.cmb_customer.setCurrentIndex(idx)
                self._credit_combo_customer_id = self.customer_id
            else:
                self.cmb_customer.setCurrentIndex(-1)
                self._credit_combo_customer_id = None
        else:
            self.cmb_customer.setCurrentIndex(-1)
            self._credit_combo_customer_id = None

        # Make searchable — type to filter without auto-inserting arbitrary text
        self.cmb_customer.setEditable(True)
        self.cmb_customer.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        line_edit = self.cmb_customer.lineEdit()
        if line_edit is not None:
            if not self.customer_id:
                line_edit.clear()
            line_edit.setPlaceholderText(_t("payment.credit_pick_customer"))
        completer = QCompleter(self.cmb_customer.model(), self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.cmb_customer.setCompleter(completer)
        self.cmb_customer.blockSignals(False)

        if not self._credit_signals_connected:
            self.cmb_customer.currentIndexChanged.connect(self._on_credit_customer_index_changed)
            self.cmb_customer.activated.connect(self._on_credit_customer_activated)
            self.cmb_customer.editTextChanged.connect(self._on_credit_customer_text_edited)
            self._credit_signals_connected = True

    def _clear_amount_note(self):
        """Clear inline amount note on text change or method change."""
        if hasattr(self, "lbl_amount_note") and self.lbl_amount_note.isVisible():
            self.lbl_amount_note.setText("")
            self.lbl_amount_note.setVisible(False)

    def select_method(self, method, btn: QPushButton = None):
        """Set the active payment method, update tile styling, and auto-fill the remaining amount."""
        self._clear_amount_note()
        self.current_method = method
        self.lbl_selected_method.setText(method.name)

        # Update active tile styling via properties (no inline stylesheets)
        if self._active_btn:
            self._active_btn.setProperty("selected", False)
            refresh_style(self._active_btn)

        if btn:
            btn.setProperty("selected", True)
            refresh_style(btn)
            self._active_btn = btn

        # Show customer combo for CREDIT only
        from cbpos.core.constants.status import PaymentMethodKind, PaymentMethodType
        from cbpos.core.services.payment_service import classify_method_name

        kind = getattr(method, "kind", None) or classify_method_name(method.name)
        is_credit = kind == PaymentMethodKind.CREDIT or method.name.upper() == PaymentMethodType.CREDIT.upper()
        self.lbl_customer.setVisible(is_credit)
        self.cmb_customer.setVisible(is_credit)

        if is_credit:
            if self.customer_id:
                self.lbl_customer.setText(_t("payment.credit_to"))
                if not self._customers_loaded and self.cmb_customer.findData(self.customer_id) < 0:
                    cust = self.customer or CustomerService().get_customer(self.customer_id)
                    if cust is not None:
                        self.cmb_customer.addItem(self._format_customer_label(cust), userData=cust.id)
                idx = self.cmb_customer.findData(self.customer_id)
                if idx >= 0:
                    self.cmb_customer.setCurrentIndex(idx)
                self.cmb_customer.setEnabled(False)
            else:
                self.ensure_customers_loaded()
                self.lbl_customer.setText(_t("payment.customer_label"))
                self.cmb_customer.setEnabled(True)
                self.cmb_customer.setEditable(True)
                if self.cmb_customer.lineEdit():
                    self.cmb_customer.lineEdit().setPlaceholderText(_t("payment.credit_pick_customer"))

        # Auto-fill remaining amount for all methods
        remaining = self.get_remaining_amount()
        if remaining > 0:
            self.txt_amount.setText(f"{remaining:.2f}")
        else:
            self.txt_amount.clear()

        if is_credit and not self.customer_id:
            self.cmb_customer.setFocus()
        else:
            self.txt_amount.setFocus()
            self.txt_amount.selectAll()

    def quick_pay_cash(self):
        """F12 invokes enabled Finish; auto-cash runs only when quick_pay_enabled is ON (#1123 U02)."""
        if self._committing:
            return
        if self.btn_finish.isEnabled():
            self._finish_sale()
            return
        if not self._is_quick_pay_enabled():
            return
        remaining = self.get_remaining_amount()
        if remaining <= Decimal("0.00"):
            return

        cash_method = None
        cash_btn = None
        for btn, method in self._method_buttons:
            if method.is_cash:
                cash_method = method
                cash_btn = btn
                break

        if cash_method:
            self.select_method(cash_method, cash_btn)
            self.txt_amount.setText(f"{round_money(remaining):.2f}")
            self.add_payment()
            if self.get_remaining_amount() <= Decimal("0.00") and self.btn_finish.isEnabled():
                self._finish_sale()

    def _update_loyalty_display(self):
        """Update loyalty card display based on attached customer and points."""
        from cbpos.core.services.config_service import ConfigService
        from cbpos.core.services.loyalty_service import LoyaltyService

        if not ConfigService.get("enable_loyalty"):
            self.loyalty_frame.setVisible(False)
            return

        self.loyalty_frame.setVisible(True)
        if self.customer:
            pts = self.customer.loyalty_points or 0
            val = LoyaltyService.calculate_redeem_value(pts)
            self.lbl_loyalty_info.setText(
                f"{self.customer.name} • {_t('payment.loyalty_points_available', points=pts, value=format_currency(val))}"
            )
            self.btn_redeem.setEnabled(pts > 0)
        else:
            self.lbl_loyalty_info.setText(_t("payment.loyalty_no_customer"))
            self.btn_redeem.setEnabled(False)

    def apply_loyalty_redemption(self, points: int) -> bool:
        """Apply points redemption as a rupee discount."""
        from cbpos.core.services.loyalty_service import LoyaltyService

        can_redeem, reason = LoyaltyService.can_redeem_points(self.customer, points, self.total_amount)
        if not can_redeem:
            self._show_loyalty_error(reason, points)
            return False

        self._loyalty_points_redeemed = points
        self._loyalty_discount_value = LoyaltyService.calculate_redeem_value(points)

        self.lbl_redeemed.setText(
            _t("payment.loyalty_redeemed_label", points=points, value=format_currency(self._loyalty_discount_value))
        )
        self.lbl_redeemed.setVisible(True)
        self.btn_cancel_redeem.setVisible(True)
        self.btn_redeem.setVisible(False)

        self.update_balance()
        return True

    def cancel_loyalty_redemption(self):
        """Cancel previously applied loyalty points redemption."""
        self._loyalty_points_redeemed = 0
        self._loyalty_discount_value = Decimal("0.00")
        self.lbl_redeemed.setVisible(False)
        self.btn_cancel_redeem.setVisible(False)
        self.btn_redeem.setVisible(True)
        self.update_balance()

    def _on_redeem_clicked(self):
        """Prompt cashier for loyalty points to redeem."""
        from PyQt6.QtWidgets import QInputDialog

        from cbpos.core.services.config_service import ConfigService

        if not self.customer:
            QMessageBox.warning(self, _t("common.error"), _t("payment.loyalty_err_no_customer"))
            return

        pts = self.customer.loyalty_points or 0
        if pts <= 0:
            QMessageBox.warning(self, _t("common.error"), _t("payment.loyalty_err_insufficient", available=0))
            return

        val_cfg = ConfigService.get("loyalty_point_value")
        point_val = Decimal(str(val_cfg or "1.00"))
        if point_val <= Decimal("0"):
            QMessageBox.warning(self, _t("common.error"), _t("payment.loyalty_err_disabled"))
            return
        max_from_bill = int(self.total_amount // point_val)
        max_points = min(pts, max_from_bill)
        if max_points <= 0:
            QMessageBox.warning(
                self,
                _t("common.error"),
                _t(
                    "payment.loyalty_err_exceeds_bill",
                    value=format_currency(point_val),
                    total=format_currency(self.total_amount),
                ),
            )
            return

        from cbpos.core.services.loyalty_service import LoyaltyService

        min_redeem = LoyaltyService.min_redeem_points()
        if min_redeem > 0 and max_points < min_redeem:
            QMessageBox.warning(self, _t("common.error"), _t("payment.loyalty_err_min_redeem", min=min_redeem))
            return

        max_val_str = format_currency(Decimal(max_points) * point_val)
        points, ok = QInputDialog.getInt(
            self,
            _t("payment.loyalty_dialog_title"),
            _t("payment.loyalty_dialog_prompt", max=max_points, max_val=max_val_str),
            max_points,
            max(1, min_redeem),
            max_points,
            1,
        )
        if ok:
            self.apply_loyalty_redemption(points)

    def _show_loyalty_error(self, reason: str, points: int):
        from cbpos.core.services.loyalty_service import LoyaltyService

        min_redeem = LoyaltyService.min_redeem_points()
        available = (self.customer.loyalty_points or 0) if self.customer else 0
        val_str = format_currency(LoyaltyService.calculate_redeem_value(points))
        tot_str = format_currency(self.total_amount)

        msgs = {
            "loyalty_disabled": _t("payment.loyalty_err_disabled"),
            "no_customer": _t("payment.loyalty_err_no_customer"),
            "customer_not_found": _t("payment.loyalty_err_no_customer"),
            "invalid_points": _t("payment.loyalty_err_invalid"),
            "insufficient_points": _t("payment.loyalty_err_insufficient", available=available),
            "below_minimum": _t("payment.loyalty_err_min_redeem", min=min_redeem),
            "exceeds_bill": _t("payment.loyalty_err_exceeds_bill", value=val_str, total=tot_str),
        }
        msg = msgs.get(reason, str(reason))
        QMessageBox.warning(self, _t("common.error"), msg)

    def get_remaining_amount(self) -> Decimal:
        """Return the amount still owed after payments already applied and loyalty discount."""
        paid = sum(p["amount"] for p in self.payments)
        effective_total = self.total_amount - self._loyalty_discount_value
        return effective_total - paid

    def add_payment(self):
        """Validate the entered amount and append it as a payment for the current method, requiring a
        customer for CREDIT."""
        from cbpos.core.constants.status import PaymentMethodKind, PaymentMethodType
        from cbpos.core.services.payment_service import classify_method_name

        if not self.current_method:
            return

        text = self.txt_amount.text().strip()
        if not text:
            return

        amount = parse_strict_decimal(
            text,
            min_value=PRICE_MIN_VALUE,
            max_value=PRICE_MAX_VALUE,
            max_decimals=2,
        )
        if amount is None:
            QMessageBox.warning(self, _t("payment.invalid_amount_title"), _t("payment.invalid_amount_message"))
            return

        kind = getattr(self.current_method, "kind", None) or classify_method_name(self.current_method.name)
        if kind != PaymentMethodKind.CASH:
            remaining = self.get_remaining_amount()
            if remaining <= Decimal("0.00"):
                self.lbl_amount_note.setText(_t("payment.non_cash_capped", amount=format_currency(Decimal("0.00"))))
                self.lbl_amount_note.setVisible(True)
                refresh_style(self.lbl_amount_note)
                return
            elif amount > remaining:
                amount = remaining
                self.lbl_amount_note.setText(_t("payment.non_cash_capped", amount=format_currency(amount)))
                self.lbl_amount_note.setVisible(True)
                refresh_style(self.lbl_amount_note)

        if kind == PaymentMethodKind.CREDIT or self.current_method.name.upper() == PaymentMethodType.CREDIT.upper():
            cust_id = self.customer_id
            if not cust_id:
                cust_name = self.cmb_customer.currentText().strip()
                if not cust_name:
                    QMessageBox.warning(self, _t("common.error"), _t("payment.credit_no_customer"))
                    return
                candidate_id = self._credit_combo_customer_id
                idx = self.cmb_customer.findData(candidate_id) if candidate_id is not None else -1
                if (
                    candidate_id is None
                    or idx < 0
                    or self.cmb_customer.currentText() != self.cmb_customer.itemText(idx)
                ):
                    self._credit_combo_customer_id = None
                    QMessageBox.warning(
                        self,
                        _t("common.error"),
                        _t("payment.credit_customer_not_found", name=cust_name),
                    )
                    return
                cust_id = candidate_id

            customer_record = CustomerService().get_customer(cust_id)
            if customer_record is None or not getattr(customer_record, "is_active", True):
                label = (
                    f"{customer_record.name}{_t('common.inactive_suffix')}"
                    if customer_record is not None
                    else self.cmb_customer.currentText().strip() or str(cust_id)
                )
                QMessageBox.warning(
                    self,
                    _t("common.error"),
                    _t("payment.credit_customer_not_found", name=label),
                )
                if self._initial_customer is None and not self._has_credit_payments():
                    self.customer_id = None
                    self._credit_combo_customer_id = None
                    self.load_customers()
                    self.cmb_customer.setEnabled(True)
                return

            self.customer_id = cust_id
            self._credit_combo_customer_id = cust_id
            self.cmb_customer.setEnabled(False)

        self.payments.append({"method": self.current_method.name, "amount": amount})
        self._add_payment_list_item(
            len(self.payments) - 1,
            self.current_method.name,
            amount,
        )

        self.update_balance()
        self.txt_amount.clear()
        self.txt_amount.setFocus()

    def _add_payment_list_item(self, index: int, method_name: str, amount: Decimal):
        """Add a payment entry to the list with a remove button.

        The row separator used to be QListWidget::item's own QSS
        border-bottom (plus padding). That box model is invisible to
        Qt's layout code -- it's applied by the view AFTER
        setSizeHint() reserves a rect, not accounted for inside it -- so
        no fixed pixel buffer added to the sizeHint here could reliably
        match it across different fonts/platforms/DPI (confirmed: it
        clipped the fixed 44px remove button's bottom border in
        production despite a manually tuned buffer that looked correct
        in local testing). Drawing the separator as a real child widget
        inside item_widget instead means item_widget.sizeHint() is the
        complete, exact truth -- nothing external can silently eat into
        the space Qt reserves for it.
        """
        item_widget = QWidget()
        item_widget.setObjectName("PaymentListItemWidget")
        outer_layout = QVBoxLayout(item_widget)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        row_widget = QWidget()
        row_widget.setObjectName("PaymentListItemRow")
        item_layout = QHBoxLayout(row_widget)
        item_layout.setContentsMargins(8, 8, 14, 8)
        item_layout.setSpacing(8)

        lbl = QLabel(f"{method_name}: {format_currency(amount)}")
        lbl.setObjectName("PaymentListItemLabel")
        item_layout.addWidget(lbl, stretch=1)

        # Uses the app's centralized qtawesome icon system (cbpos/ui/resources/icons.py)
        # rather than loading a raw SVG file directly -- a raw QIcon(path) depends on
        # Qt's SVG icon engine plugin being present, which isn't guaranteed on every
        # install; qtawesome renders from a bundled font instead, matching every other
        # icon in the app and avoiding that dependency.
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        btn_remove = QPushButton()
        btn_remove.setObjectName("BtnRemovePayment")
        btn_remove.setIcon(Icons.get(Icons.CANCEL, color=tokens["DANGER"]))
        btn_remove.setIconSize(QSize(18, 18))
        btn_remove.setFixedSize(44, 44)
        btn_remove.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        btn_remove.setToolTip(_t("payment.remove_tooltip"))
        btn_remove.setAccessibleName(
            _t("payment.remove_payment_accessible", method=method_name, amount=format_currency(amount))
        )
        btn_remove.clicked.connect(lambda: self._remove_payment(item))
        item_layout.addWidget(btn_remove)

        outer_layout.addWidget(row_widget)

        separator = QFrame()
        separator.setObjectName("PaymentListItemSeparator")
        separator.setFixedHeight(1)
        outer_layout.addWidget(separator)

        item = QListWidgetItem()
        item.setSizeHint(item_widget.sizeHint())
        self.list_payments.addItem(item)
        self.list_payments.setItemWidget(item, item_widget)

    def _remove_payment(self, item: QListWidgetItem):
        """Remove a payment entry and recalculate balance."""
        row = self.list_payments.row(item)
        if row < 0 or row >= len(self.payments):
            return

        self.payments.pop(row)
        self.list_payments.takeItem(row)

        if self._initial_customer is None:
            if not self._has_credit_payments():
                self.customer_id = None
                self.cmb_customer.setEnabled(True)

        self.update_balance()
        if self.list_payments.count() > 0:
            new_row = min(row, self.list_payments.count() - 1)
            self.list_payments.setCurrentRow(new_row)
        else:
            self.txt_amount.setFocus()

    def update_balance(self):
        """Refresh the remaining/change label and enable Finish once the total is fully covered."""
        remaining = self.get_remaining_amount()

        if remaining > 0:
            if self._loyalty_points_redeemed > 0:
                self.lbl_remaining.setText(
                    f"{_t('payment.remaining')} {format_currency(remaining)} "
                    f"(-{format_currency(self._loyalty_discount_value)})"
                )
            else:
                self.lbl_remaining.setText(f"{_t('payment.remaining')} {format_currency(remaining)}")
            self.lbl_remaining.setProperty("state", "remaining")
            refresh_style(self.lbl_remaining)
            self.btn_finish.setEnabled(False)
            self.txt_amount.setText(f"{round_money(remaining):.2f}")
            self._sync_f12_labels(remaining)
        else:
            from cbpos.core.constants.status import PaymentMethodKind
            from cbpos.core.services.payment_service import classify_method_name

            methods_by_name = {m.name: m for m in self.payment_methods}
            effective_total = self.total_amount - self._loyalty_discount_value
            non_cash_paid = sum(
                p["amount"]
                for p in self.payments
                if (getattr(methods_by_name.get(p["method"]), "kind", None) or classify_method_name(p["method"]))
                != PaymentMethodKind.CASH
            )
            can_finish = non_cash_paid <= effective_total

            if can_finish:
                change = abs(remaining)
                self.lbl_remaining.setText(f"{_t('payment.change')} {format_currency(change)}")
                self.lbl_remaining.setProperty("state", "change")
                refresh_style(self.lbl_remaining)
                self.btn_finish.setEnabled(True)
                self._sync_f12_labels(remaining)
                self.btn_finish.setFocus()
            else:
                self.lbl_remaining.setText(
                    _t(
                        "payment.non_cash_overpay_warning",
                        paid=format_currency(non_cash_paid),
                        due=format_currency(effective_total),
                    )
                )
                self.lbl_remaining.setProperty("state", "remaining")
                refresh_style(self.lbl_remaining)
                self.btn_finish.setEnabled(False)
                self._sync_f12_labels(remaining)
                self.btn_finish.setToolTip(_t("payment.non_cash_capped", amount=format_currency(effective_total)))

    # ── Numpad Helpers ─────────────────────────────────────────

    def _on_numpad_digit(self, digit: str):
        self._clear_amount_note()
        self.txt_amount.setFocus()
        current = self.txt_amount.text()
        # If text is selected (auto-filled), replace it
        if self.txt_amount.hasSelectedText():
            self.txt_amount.clear()
            current = ""
        self.txt_amount.setText(current + digit)

    def _on_numpad_clear(self):
        self._clear_amount_note()
        self.txt_amount.clear()
        self.txt_amount.setFocus()

    def _on_numpad_dot(self):
        self._clear_amount_note()
        self.txt_amount.setFocus()
        current = self.txt_amount.text()
        if self.txt_amount.hasSelectedText():
            self.txt_amount.clear()
            current = ""
        if "." not in current:
            self.txt_amount.setText(current + ".")

    def _finish_sale(self) -> None:
        """Disable controls, invoke on_finish, and accept on sync True or wait on async None."""
        if self._committing:
            return
        self.set_committing(True)
        if self._on_finish is not None:
            try:
                result = self._on_finish(self)
            except Exception:
                self.set_committing(False)
                raise
            if result is True:
                self.complete_commit(True)
            elif result is False:
                self.complete_commit(False)
            # None means an async worker is running and will call complete_commit().
        else:
            self.complete_commit(True)

    @property
    def loyalty_points_redeemed(self) -> int:
        """Return whole number of loyalty points redeemed as discount."""
        return self._loyalty_points_redeemed

    @property
    def payment_data(self):
        """Return the list of applied payments and the selected customer id, if any."""
        return self.payments, self.customer_id

    # ── Tax Invoice Integration (#814) ──────────────────────────

    def _check_tax_invoice_eligibility(self) -> None:
        """Enable or disable the tax invoice checkbox based on shop configuration and terminal mode."""
        from cbpos.core.services.tax_invoice_service import TaxInvoiceService

        allowed, error_key = TaxInvoiceService.can_issue_invoices()
        self.chk_tax_invoice.setEnabled(allowed)
        if not allowed and error_key:
            self.chk_tax_invoice.setToolTip(_t(error_key))
        else:
            self.chk_tax_invoice.setToolTip("")

    def _on_tax_invoice_toggled(self, checked: bool) -> None:
        """Handle toggling the tax invoice request."""
        if not checked:
            self._tax_invoice_details = None
            self.btn_tax_invoice_details.setVisible(False)
            return

        initial_data: dict[str, str] = {}
        cust = self.customer
        if cust is None and self.customer_id is not None:
            cust = CustomerService().get_customer(self.customer_id)
            if cust is not None:
                self.customer = cust
        if cust:
            initial_data["name"] = getattr(cust, "company_name", None) or getattr(cust, "name", "")
            initial_data["address"] = getattr(cust, "address", "") or ""
            initial_data["phone"] = getattr(cust, "phone", "") or ""
            initial_data["tin"] = getattr(cust, "tax_id", "") or getattr(cust, "vat_number", "") or ""

        import re

        tin_val = str(initial_data.get("tin") or "")
        name_val = str(initial_data.get("name") or "")
        addr_val = str(initial_data.get("address") or "")

        from cbpos.ui.dialogs.buyer_details_dialog import BuyerDetailsDialog

        if re.match(r"^\d{9}$", tin_val) and name_val and addr_val:
            self._tax_invoice_details = {
                "name": name_val,
                "address": addr_val,
                "phone": initial_data.get("phone") or None,
                "tin": tin_val,
            }
            self.btn_tax_invoice_details.setVisible(True)
        else:
            dlg = BuyerDetailsDialog(parent=self, initial_data=initial_data)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._tax_invoice_details = dlg.get_buyer_details()
                self.btn_tax_invoice_details.setVisible(True)
            else:
                self.chk_tax_invoice.blockSignals(True)
                self.chk_tax_invoice.setChecked(False)
                self.chk_tax_invoice.blockSignals(False)
                self._tax_invoice_details = None
                self.btn_tax_invoice_details.setVisible(False)

    def _edit_buyer_details(self) -> None:
        """Allow user to edit statutory buyer particulars before completing the sale."""
        from cbpos.ui.dialogs.buyer_details_dialog import BuyerDetailsDialog

        dlg = BuyerDetailsDialog(parent=self, initial_data=self._tax_invoice_details)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._tax_invoice_details = dlg.get_buyer_details()

    @property
    def tax_invoice_details(self) -> dict | None:
        """Return statutory buyer particulars if a tax invoice is requested, else None."""
        return self._tax_invoice_details
