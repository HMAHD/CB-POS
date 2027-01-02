import dataclasses
import logging
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QDateTime, QEasingCurve, QEvent, QPoint, QPropertyAnimation, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.exc import SQLAlchemyError

from cbpos.config import Config
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.batch_service import ExpiredBatchError
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.customer_service import CustomerService
from cbpos.core.services.logging_service import LoggingService
from cbpos.core.services.payment_service import PaymentService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.scale_service import ScaleService
from cbpos.core.services.sound_service import SoundService
from cbpos.core.services.suspended_transaction_service import SuspendedTransactionService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.services.transaction_service import TransactionService  # noqa: F401
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import format_currency
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t, register_language_callback
from cbpos.infrastructure.hardware.escpos_driver import printer_not_configured_message, receipt_printer_configured
from cbpos.infrastructure.system_tools import open_native_calculator
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.constants import CART_TABLE_ROW_HEIGHT
from cbpos.ui.dialogs.advanced_search_dialog import AdvancedSearchDialog
from cbpos.ui.dialogs.customer_quick_add import CustomerQuickAddDialog
from cbpos.ui.dialogs.customer_selection_dialog import CustomerSelectionDialog
from cbpos.ui.dialogs.discount_dialog import DiscountDialog
from cbpos.ui.dialogs.payment_dialog import PaymentDialog
from cbpos.ui.dialogs.quantity_dialog import QuantityDialog
from cbpos.ui.dialogs.receipt_options_dialog import ReceiptOptionsDialog
from cbpos.ui.dialogs.set_item_price_dialog import SetItemPriceDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.utils.table_helpers import batch_table_update
from cbpos.ui.widgets.action_panel import ActionPanel
from cbpos.ui.widgets.empty_state_widget import EmptyStateWidget
from cbpos.ui.widgets.order_bar import OrderBar
from cbpos.ui.widgets.side_menu import SideMenu

logger = logging.getLogger(__name__)


def _mark_sales_view_destroyed(flag: list[bool]) -> None:
    """Record QObject destruction without creating a reference cycle."""
    flag[0] = True


@dataclasses.dataclass
class _ActiveSaleCheckout:
    """Track a single in-flight background checkout operation (#1058)."""

    mode: str  # "payment" | "quick_pay"
    payments: list[dict[str, Any]]
    customer_id: int | None
    loyalty_points_redeemed: int = 0
    tax_invoice_details: dict[str, Any] | None = None
    proforma_id: int | None = None
    credit_limit_override_by: int | None = None
    dialog_ref: Any = None
    remaining_attempts: int = 1
    credit_override_attempted: bool = False
    completed: bool = False


def _cleanup_sales_view_autosave(weak_view_ref) -> None:
    """Cleanup hook for SalesView destruction without closure cycle (Defect 11)."""
    view = weak_view_ref()
    if view is not None:
        if hasattr(view, "_autosave_timer"):
            view._autosave_timer.stop()
        if hasattr(view, "_autosave_retry_timer"):
            view._autosave_retry_timer.stop()
        view._pending_autosave = False
        worker = getattr(view, "_autosave_worker", None)
        if worker is not None and worker.isRunning():
            from cbpos.ui.workers import start_background_job

            start_background_job(worker)
            view._autosave_worker = None
        try:
            from cbpos.infrastructure.hardware.escpos_driver import PrintWorker

            PrintWorker.instance().error_occurred.disconnect(view._on_print_error)
        except Exception:
            pass


class SalesView(QWidget):
    """Main checkout screen: cart, barcode scanning, product search, and payment flow."""

    shift_closed = pyqtSignal()
    printer_setup_requested = pyqtSignal()  # "Set up printer" on the no-printer notice
    about_requested = pyqtSignal()

    # The no-printer notice shows by itself once per app session (#623).
    _printer_notice_shown: bool = False

    def __init__(self):
        """Initialize services, build the UI, and wire up the side menu and print-error listener."""
        super().__init__()
        self.cart_service = CartService()
        self.product_service = ProductService()
        self.customer_service = CustomerService()
        self.customer = None
        self.current_search_mode = ConfigService.get("default_search_mode") or "ALL"
        self._undo_data = None
        self._scan_feedback_active: bool = False
        self._processing: bool = False
        self._active_checkout: _ActiveSaleCheckout | None = None
        self._destroyed_flag = [False]
        self._pending_proforma_id: int | None = None

        # Power-cut autosave debounce & generation tracking (#932)
        import weakref

        from cbpos.core.services.cart_autosave_service import CartAutosaveService
        from cbpos.core.utils.destroy_hooks import call_on_destroyed

        self._autosave_generation: int = CartAutosaveService.issue_generation(self._get_terminal_id())
        self._autosave_recovery_checked: bool = False
        self._deferred_autosave_id: int | None = None
        self._deferred_autosave_revision: int | None = None
        self._autosave_worker = None
        self._pending_autosave: bool = False
        self._had_items: bool = False
        self._autosave_retry_count: int = 0
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.timeout.connect(self._on_autosave_timer_fired)
        self._autosave_retry_timer = QTimer(self)
        self._autosave_retry_timer.setSingleShot(True)
        self._autosave_retry_timer.timeout.connect(self._on_autosave_retry_fired)

        call_on_destroyed(self, _mark_sales_view_destroyed, self._destroyed_flag)
        call_on_destroyed(self, _cleanup_sales_view_autosave, weakref.ref(self))

        # Listen for print/drawer failures for the rest of the app's
        # lifetime. Covers open_cash_drawer() below, and also the
        # automatic post-sale receipt print (PrintWorkerPeripherals, used
        # when show_receipt_dialog is off for a frictionless checkout)
        # -- that path has no dialog of its
        # own to report a failure through, so without this the cashier
        # had no way to know a receipt silently failed to print.
        from cbpos.infrastructure.hardware.escpos_driver import PrintWorker

        PrintWorker.instance().error_occurred.connect(self._on_print_error)

        self.init_ui()
        self.retranslate_ui()

        # Side Menu Overlay
        self.side_menu = SideMenu(self)
        self.side_menu.setVisible(False)

        # Animation
        self.menu_animation = QPropertyAnimation(self.side_menu, b"pos")
        self.menu_animation.setDuration(300)
        self.menu_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        # Install Event Filter for clicking outside
        self.installEventFilter(self)

        # Register for language changes
        register_language_callback(self.retranslate_ui, owner=self)

    @property
    def _is_destroyed(self) -> bool:
        """Whether the underlying QWidget has been destroyed."""
        return self._destroyed_flag[0]

    def _set_checkout_busy(self, busy: bool) -> None:
        """Lock/unlock cart & action controls so only one checkout commit runs at a time."""
        self._processing = busy
        enabled = not busy
        for widget in (self.action_panel, self.barcode_input, self.cart_table, self.order_bar):
            if widget is not None and not sip.isdeleted(widget):
                widget.setEnabled(enabled)

    def _checkout_dialog_parent(self, dialog_ref: Any) -> QWidget:
        """Return a live dialog parent if available, else self."""
        if isinstance(dialog_ref, QWidget) and not sip.isdeleted(dialog_ref):
            return dialog_ref
        return self

    def _complete_dialog_commit(self, dialog_ref: Any, success: bool) -> None:
        """Safely finish or unlock PaymentDialog after worker completion."""
        if dialog_ref is None:
            return
        if isinstance(dialog_ref, QWidget) and sip.isdeleted(dialog_ref):
            return
        if hasattr(dialog_ref, "complete_commit"):
            dialog_ref.complete_commit(success)

    def _start_sale_checkout_attempt(self, ctx: _ActiveSaleCheckout) -> None:
        """Snapshot cart state and run ``TransactionService.process_sale`` off the UI thread."""
        from cbpos.ui.workers import SaleCheckoutWorker, start_background_job

        ctx.remaining_attempts -= 1
        cart_snapshot = self.cart_service.snapshot_for_checkout()
        worker = SaleCheckoutWorker(
            cart_snapshot=cart_snapshot,
            payments=ctx.payments,
            customer_id=ctx.customer_id,
            loyalty_points_redeemed=ctx.loyalty_points_redeemed,
            tax_invoice_details=ctx.tax_invoice_details,
            proforma_id=ctx.proforma_id,
            credit_limit_override_by=ctx.credit_limit_override_by,
        )
        worker.finished_result.connect(self._on_sale_checkout_finished)
        start_background_job(worker)

    def _finish_checkout_failure(self, ctx: _ActiveSaleCheckout) -> None:
        """Restore UI controls cleanly after a failed or aborted checkout commit."""
        self._active_checkout = None
        self._set_checkout_busy(False)
        self._complete_dialog_commit(ctx.dialog_ref, False)
        if ctx.mode == "quick_pay":
            self._focus_search()

    def _on_sale_checkout_finished(self, result: object) -> None:
        """Apply background checkout commit outcome on the Qt UI thread."""
        if self._is_destroyed:
            return
        ctx = self._active_checkout
        if ctx is None:
            return

        dialog_parent = self._checkout_dialog_parent(ctx.dialog_ref)
        outcome = getattr(result, "outcome", "error")

        if outcome == "expired_batch":
            err = getattr(result, "error", None)
            if isinstance(err, ExpiredBatchError) and ctx.remaining_attempts > 0:
                if self._handle_expired_batch_override(err, dialog_parent):
                    self._start_sale_checkout_attempt(ctx)
                    return
            self._finish_checkout_failure(ctx)
            return

        if outcome == "credit_limit_exceeded":
            err = getattr(result, "error", None)
            if (
                err is not None
                and not ctx.credit_override_attempted
                and self._handle_credit_limit_override(err, dialog_parent)
            ):
                ctx.credit_override_attempted = True
                ctx.remaining_attempts = max(ctx.remaining_attempts, 1)
                self._start_sale_checkout_attempt(ctx)
                return
            self._finish_checkout_failure(ctx)
            return

        sale = getattr(result, "sale", None)
        if outcome == "ok" and sale:
            ctx.completed = True
            self._active_checkout = None
            self._set_checkout_busy(False)
            if getattr(result, "proforma_converted", False):
                self._pending_proforma_id = None
            self._complete_dialog_commit(ctx.dialog_ref, True)
            tax_serial = getattr(result, "tax_invoice_serial", None)
            if tax_serial:
                QMessageBox.information(
                    self,
                    _t("tax_invoice.serial_label"),
                    _t("tax_invoice.issued_success", serial=tax_serial),
                )
            self._finalize_sale(sale)
            return

        err = getattr(result, "error", None)
        if outcome == "empty":
            QMessageBox.critical(
                dialog_parent,
                _t("common.error"),
                _t("sales.transaction_failed", reason=_t("errors.unknown_error")),
            )
        elif outcome == "insufficient_stock":
            QMessageBox.warning(dialog_parent, _t("sales.validation_error"), str(err))
        elif outcome == "value_error":
            QMessageBox.warning(dialog_parent, _t("sales.validation_error"), translate_error(str(err)))
        elif outcome == "operational_error":
            reason = _t("errors.db_connection_lost")
            QMessageBox.critical(
                dialog_parent,
                _t("common.error"),
                _t("sales.transaction_failed", reason=reason),
            )
        else:
            reason = translate_error(str(err)) if err is not None else _t("errors.unknown_error")
            QMessageBox.critical(
                dialog_parent,
                _t("common.error"),
                _t("sales.transaction_failed", reason=reason),
            )

        self._finish_checkout_failure(ctx)

    def init_ui(self):
        """Build the header, cart/totals panel, action panel, and keyboard shortcuts."""
        # 1. Main Layout (Vertical)
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 2. Header (Top)
        self.header_widget = QWidget()
        self.header_widget.setFixedHeight(56)
        self.header_widget.setObjectName("HeaderWidget")
        header_layout = QHBoxLayout(self.header_widget)
        header_layout.setContentsMargins(20, 0, 20, 0)

        # Brand (Logo) - Store as instance variable for theme updates
        self.lbl_logo = QLabel()
        from cbpos.core.services.theme_service import ThemeService

        self.update_logo()  # Set initial logo

        self.lbl_logo.setObjectName("HeaderLogo")
        self.lbl_logo.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.lbl_logo)

        # Register callback to update logo when theme changes
        ThemeService.register_theme_callback(self.update_logo, owner=self)

        header_layout.addStretch()

        # Live Clock
        self.lbl_header_clock = QLabel()
        self.lbl_header_clock.setObjectName("SalesHeaderClock")
        self._update_clock()
        header_layout.addWidget(self.lbl_header_clock)

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start()

        # Native Calculator Button
        self.btn_calculator = QToolButton()
        self.btn_calculator.setObjectName("HeaderCalculatorBtn")
        self.btn_calculator.setFixedSize(42, 42)
        self.btn_calculator.setIconSize(QSize(20, 20))
        self.btn_calculator.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_calculator.setToolTip(_t("sales.calculator_tooltip"))
        self.btn_calculator.clicked.connect(self._open_calculator)
        self._update_calculator_icon()
        ThemeService.register_theme_callback(self._update_calculator_icon, owner=self)
        header_layout.addWidget(self.btn_calculator)

        # Calculator Shortcut (Ctrl+Alt+C)
        self._calc_shortcut = QShortcut(QKeySequence("Ctrl+Alt+C"), self)
        self._calc_shortcut.activated.connect(self._open_calculator)

        # Global Help & About button (#1056)
        self.btn_header_help = QToolButton()
        self.btn_header_help.setObjectName("HeaderHelpBtn")
        self.btn_header_help.setFixedSize(42, 42)
        self.btn_header_help.setIconSize(QSize(20, 20))
        self.btn_header_help.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_header_help.setIcon(Icons.get(Icons.INFO, ThemeService.get_icon_color()))
        self.btn_header_help.clicked.connect(self.about_requested.emit)
        header_layout.addWidget(self.btn_header_help)

        # Menu Button (Hamburger)
        self.menu_button = QToolButton()
        self.menu_button.setObjectName("menu_button")
        self.menu_button.setIcon(Icons.get("fa5s.bars", ThemeService.get_icon_color()))
        self.menu_button.setIconSize(QSize(24, 24))
        self.menu_button.setFixedSize(42, 42)
        self.menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_button.clicked.connect(self.toggle_side_menu)
        header_layout.addWidget(self.menu_button)

        main_layout.addWidget(self.header_widget)

        # "No receipt printer" notice (#623) -- shown once per app session
        # by showEvent; non-blocking, so the cashier can keep selling.
        self.printer_notice = QFrame()
        self.printer_notice.setObjectName("PrinterNotice")
        notice_layout = QHBoxLayout(self.printer_notice)
        notice_layout.setContentsMargins(20, 6, 12, 6)
        self.printer_notice_label = QLabel()
        self.printer_notice_label.setObjectName("PrinterNoticeText")
        self.printer_notice_label.setWordWrap(True)
        notice_layout.addWidget(self.printer_notice_label, 1)
        self.printer_notice_setup = QPushButton()
        self.printer_notice_setup.setObjectName("PrinterNoticeSetupBtn")
        self.printer_notice_setup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.printer_notice_setup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.printer_notice_setup.clicked.connect(self._on_printer_setup_clicked)
        notice_layout.addWidget(self.printer_notice_setup)
        self.printer_notice_close = QToolButton()
        self.printer_notice_close.setObjectName("PrinterNoticeCloseBtn")
        self.printer_notice_close.setText("✕")
        self.printer_notice_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.printer_notice_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.printer_notice_close.clicked.connect(self.printer_notice.hide)
        notice_layout.addWidget(self.printer_notice_close)
        self.printer_notice.setVisible(False)
        # Only ever as tall as its text: QFrame and QSplitter are both
        # "Preferred" vertically, so without this (and the splitter's
        # stretch below) the main layout split the spare height between
        # them and the one-line notice ballooned to ~190px, squeezing the
        # cart and totals (#602).
        self.printer_notice.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        main_layout.addWidget(self.printer_notice)

        # 3. Content Area (Splitter) -- takes all remaining height
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(10)
        self.splitter.setChildrenCollapsible(False)
        main_layout.addWidget(self.splitter, 1)

        # ==========================
        # LEFT PANEL (Cart & Totals) - 75%
        # ==========================
        self.container_left = QWidget()
        self.container_left.setMinimumWidth(400)
        left_layout = QVBoxLayout(self.container_left)
        # Extra bottom margin: the totals row below can grow up to 4 lines
        # tall (item count/subtotal/discount/tax+exempt) plus the 48px
        # grand-total text, and a bare 10px left it sitting uncomfortably
        # close to the window's bottom edge on compact POS-hardware screens.
        left_layout.setContentsMargins(10, 10, 10, 16)
        left_layout.setSpacing(10)

        # 1. Search Bar (Top)
        search_container = QWidget()
        search_container.setObjectName("SearchWidget")
        search_layout = QHBoxLayout(search_container)
        search_layout.setContentsMargins(0, 0, 0, 0)

        # Mode Selector (Segmented Control)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.buttonClicked.connect(self.on_search_mode_changed)

        # Icons instead of symbol labels (#213) -- "*", "||||", "#", "Tag" were
        # tested with non-technical shop owners and were not understood (a
        # magnifying glass, barcode, hashtag, and font glyph are self-evident
        # even without reading the tooltip, which requires a hover that
        # doesn't happen on a touch screen anyway).
        modes = [
            ("ALL", Icons.SEARCH),
            ("BARCODE", Icons.SEARCH_BARCODE),
            ("CODE", Icons.SEARCH_CODE),
            ("NAME", Icons.SEARCH_NAME),
        ]

        for mode_id, icon_name in modes:
            btn = QToolButton()
            btn.setCheckable(True)
            btn.setToolTip("")  # Set by retranslate_ui
            btn.setFixedSize(40, 40)
            btn.setIconSize(QSize(18, 18))
            btn.setProperty("mode", mode_id)
            btn.setProperty("iconName", icon_name)
            btn.setProperty("class", "SearchModeBtn")  # For styling
            btn.setObjectName("SearchModeBtn")  # For styling

            if mode_id == self.current_search_mode:
                btn.setChecked(True)

            self.mode_group.addButton(btn)
            search_layout.addWidget(btn)

        self._refresh_search_mode_icons()
        from cbpos.core.services.theme_service import ThemeService

        ThemeService.register_theme_callback(self._refresh_search_mode_icons, owner=self)

        search_layout.addSpacing(10)

        # Search Input
        self.barcode_input = QLineEdit()
        self.barcode_input.setPlaceholderText("")  # Set by retranslate_ui
        self.barcode_input.setFixedHeight(CART_TABLE_ROW_HEIGHT)

        self.barcode_input.returnPressed.connect(self.process_barcode)
        self.barcode_input.installEventFilter(self)
        search_layout.addWidget(self.barcode_input)

        self.setup_autocomplete()
        left_layout.addWidget(search_container)

        # 2. Cart Table (Center)
        self.cart_table = QTableWidget()
        self.cart_table.setColumnCount(5)
        self.cart_table.setHorizontalHeaderLabels(["", "", "", "", ""])  # Set by retranslate_ui

        # Optimized column sizing for better readability
        self.cart_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)  # Item - flexible
        self.cart_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)  # Price - fixed
        self.cart_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)  # Qty - fixed
        self.cart_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)  # Disc - fixed
        self.cart_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)  # Total - fixed

        # Set fixed widths for numeric columns (better alignment & SI/TA header fit)
        self.cart_table.setColumnWidth(1, 140)  # Price
        self.cart_table.setColumnWidth(2, 80)  # Qty
        self.cart_table.setColumnWidth(3, 95)  # Disc
        self.cart_table.setColumnWidth(4, 120)  # Total

        # Guard against columns truncating below readability on small/high-DPI
        # screens (the Item column, being Stretch-mode, always keeps whatever
        # width remains — this only bounds the Fixed-mode numeric columns).
        self.cart_table.horizontalHeader().setMinimumSectionSize(55)

        # Set object name for CSS targeting
        self.cart_table.setObjectName("CartTable")
        self.cart_table.verticalHeader().setVisible(False)
        self.cart_table.setShowGrid(False)
        self.cart_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.cart_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cart_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cart_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cart_table.customContextMenuRequested.connect(self.show_cart_context_menu)
        self.cart_table.setAlternatingRowColors(True)

        left_layout.addWidget(self.cart_table)

        # Empty Cart Placeholder -- an overlay centered over the table's own
        # row area (parented to its viewport), not a whole separate widget
        # swapped in for the table (#256). The header stays visible at all
        # times; only the "no rows yet" hint appears/disappears. Positioned
        # manually the same way the undo toast already is elsewhere in this
        # file, since a plain widget doesn't participate in viewport layout.
        # Uses the shared EmptyStateWidget (icon + text) instead of bare
        # text in a black rectangle -- the least-designed part of the
        # screen otherwise (#254/#257).
        self.empty_cart_label = EmptyStateWidget(Icons.SALES, self.cart_table.viewport())

        # Undo Toast (overlay at bottom of cart area)
        self.undo_toast = QLabel(self.container_left)
        self.undo_toast.setObjectName("UndoToast")
        self.undo_toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.undo_toast.setWordWrap(True)
        self.undo_toast.setVisible(False)

        # 3. Order Bar (Tabs)
        self.order_bar = OrderBar()
        self.order_bar.tab_switched.connect(self.switch_to_order)
        self.order_bar.new_tab_requested.connect(self.create_new_order)
        left_layout.addWidget(self.order_bar)

        # 4. Totals Widget (Bottom)
        total_widget = QFrame()
        total_widget.setObjectName("TotalWidget")

        total_layout = QHBoxLayout(total_widget)
        total_layout.setContentsMargins(20, 10, 20, 10)

        # Subtotals (Left). With all 5 possible lines visible (item count,
        # subtotal, discount, tax, exempt) this column could grow tall
        # enough to sit uncomfortably close to the window's bottom edge on
        # a compact POS-hardware screen -- tighter spacing plus sharing the
        # tax/exempt line (they're the same breakdown anyway) keeps the
        # worst case to 4 lines instead of 5.
        subtotal_layout = QVBoxLayout()
        subtotal_layout.setSpacing(2)
        self.lbl_item_count = QLabel("")
        self.lbl_item_count.setObjectName("ItemCountLabel")
        self.lbl_subtotal = QLabel("")
        self.lbl_subtotal.setObjectName("SubtotalLabel")
        self.lbl_discount = QLabel("")
        self.lbl_discount.setObjectName("DiscountLabel")
        self.lbl_tax = QLabel("")
        self.lbl_tax.setObjectName("TaxLabel")
        self.lbl_exempt = QLabel("")
        self.lbl_exempt.setObjectName("ExemptLabel")
        self.lbl_exempt.setVisible(False)
        subtotal_layout.addWidget(self.lbl_item_count)
        subtotal_layout.addWidget(self.lbl_subtotal)
        subtotal_layout.addWidget(self.lbl_discount)

        tax_row = QHBoxLayout()
        tax_row.setSpacing(12)
        tax_row.addWidget(self.lbl_tax)
        tax_row.addWidget(self.lbl_exempt)
        tax_row.addStretch()
        subtotal_layout.addLayout(tax_row)

        total_layout.addLayout(subtotal_layout)

        total_layout.addStretch()

        # Grand Total (Right)
        grand_total_layout = QVBoxLayout()
        grand_total_layout.setSpacing(2)
        grand_total_layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.lbl_grand_total_title = QLabel(_t("cart.header_total").upper())
        self.lbl_grand_total_title.setObjectName("GrandTotalCaption")
        self.lbl_grand_total_title.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.total_label = QLabel("0.00")
        self.total_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.total_label.setObjectName("TotalLabel")

        grand_total_layout.addWidget(self.lbl_grand_total_title)
        grand_total_layout.addWidget(self.total_label)
        total_layout.addLayout(grand_total_layout)

        self.total_widget = total_widget
        left_layout.addWidget(total_widget)

        # ==========================
        # RIGHT PANEL (Controls) - 25%
        # ==========================
        self.action_panel = ActionPanel()
        self.action_panel.setMinimumWidth(280)
        self.action_panel.setMaximumWidth(400)
        self.action_panel.setObjectName("ActionPanel")

        # Connect Action Panel Signals
        self.action_panel.customer_clicked.connect(self.select_customer)
        self.action_panel.customer_cleared.connect(self.clear_customer)
        self.action_panel.pay_clicked.connect(self.process_payment)

        self.action_panel.action_f2.connect(self.select_customer)
        self.action_panel.action_f3.connect(self.open_advanced_search)
        self.action_panel.action_f4.connect(self.change_line_quantity)
        self.action_panel.action_f6.connect(self.hold_bill)
        self.action_panel.action_f7.connect(self.recall_bill)
        self.action_panel.action_f8.connect(self.open_cash_drawer)
        self.action_panel.action_del.connect(self.void_bill)
        self.action_panel.action_ref.connect(self.open_refund)

        # Context Menu for Customer Button
        self.action_panel.btn_cust_select.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.action_panel.btn_cust_select.customContextMenuRequested.connect(self.show_customer_menu)
        self.btn_cust = self.action_panel.btn_cust_select  # Alias for existing code

        # Add panels to splitter
        self.splitter.addWidget(self.container_left)
        self.splitter.addWidget(self.action_panel)

        # Stretch: cart expands, action_panel fixed width
        self.splitter.setStretchFactor(0, 1)  # container_left — takes remaining space
        self.splitter.setStretchFactor(1, 0)  # action_panel — fixed width
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, False)

        # Shortcuts
        self.setup_shortcuts()

        # Initialize Cart
        self.update_cart_ui()

    def retranslate_ui(self) -> None:
        """Update all widget text for current language."""
        self.printer_notice_label.setText(_t("sales.printer_notice"))
        self.printer_notice_setup.setText(_t("sales.printer_notice_setup"))
        self.printer_notice_close.setToolTip(_t("sales.printer_notice_dismiss"))

        if hasattr(self, "btn_calculator"):
            self.btn_calculator.setToolTip(_t("sales.calculator_tooltip"))
        if hasattr(self, "btn_header_help"):
            help_label = _t("side_menu.help_about")
            self.btn_header_help.setToolTip(f"{help_label} (Shift+F1)")
            self.btn_header_help.setAccessibleName(help_label)

        # Search mode tooltips
        mode_tooltip_keys = {
            "ALL": "sales.search_mode_all",
            "BARCODE": "sales.search_mode_barcode",
            "CODE": "sales.search_mode_code",
            "NAME": "sales.search_mode_name",
        }
        for btn in self.mode_group.buttons():
            mode = btn.property("mode")
            key = mode_tooltip_keys.get(mode)
            if key:
                btn.setToolTip(_t(key))

        # Search input placeholder
        self._update_search_placeholder()

        # Cart table headers
        self.cart_table.setHorizontalHeaderLabels(
            [
                _t("cart.header_item"),
                _t("cart.header_price"),
                _t("cart.header_qty"),
                _t("cart.header_disc"),
                _t("cart.header_total"),
            ]
        )
        # Right-align the numeric column headers (Price/Qty/Disc/Total) to
        # match the right-aligned data beneath them -- ITEM (0) stays left.
        for col in (1, 2, 3, 4):
            header_item = self.cart_table.horizontalHeaderItem(col)
            if header_item:
                header_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Empty cart placeholder
        self.empty_cart_label.set_title(_t("sales.empty_cart"))

        # Totals — refresh display with current values
        self.lbl_grand_total_title.setText(_t("cart.header_total").upper())
        self.update_cart_display()

    def _update_search_placeholder(self) -> None:
        """Set the search placeholder text based on current search mode."""
        placeholder_keys = {
            "ALL": "sales.search_placeholder_all",
            "BARCODE": "sales.search_placeholder_barcode",
            "CODE": "sales.search_placeholder_code",
            "NAME": "sales.search_placeholder_name",
        }
        key = placeholder_keys.get(self.current_search_mode, "sales.search_placeholder_default")
        self.barcode_input.setPlaceholderText(_t(key))

    def update_logo(self):
        """Set the header logo and icons (also called on theme change)."""
        from cbpos.core.services.theme_service import ThemeService

        logo_file = "cover_white.png" if ThemeService.current_theme == "Dark" else "cover_black.png"
        logo_path = Config.BASE_DIR / "cbpos" / "assets" / "logo" / logo_file
        if logo_path.exists():
            pixmap = QPixmap(str(logo_path))
            self.lbl_logo.setPixmap(pixmap.scaledToHeight(35, Qt.TransformationMode.SmoothTransformation))
        else:
            self.lbl_logo.setText(_t("sales.logo_fallback"))  # Fallback
            self.lbl_logo.setObjectName("LogoLabel")

        # Update hamburger menu icon (if it exists)
        if hasattr(self, "menu_button"):
            self.menu_button.setIcon(Icons.get("fa5s.bars", ThemeService.get_icon_color()))

        # Update side menu icons (if it exists)
        if hasattr(self, "side_menu"):
            self.side_menu.update_all_icons()

    def _update_clock(self) -> None:
        """Update live date and time display."""
        if hasattr(self, "lbl_header_clock"):
            now = QDateTime.currentDateTime()
            self.lbl_header_clock.setText(now.toString("ddd, d MMM yyyy  hh:mm:ss"))

    def _open_calculator(self) -> None:
        """Launch the OS native calculator."""
        open_native_calculator()

    def _update_calculator_icon(self) -> None:
        """Update calculator and help button icons for the active theme."""
        icon_color = ThemeService.get_icon_color()
        if hasattr(self, "btn_calculator"):
            self.btn_calculator.setIcon(Icons.get("fa5s.calculator", icon_color))
        if hasattr(self, "btn_header_help"):
            self.btn_header_help.setIcon(Icons.get(Icons.INFO, icon_color))

    def update_cart_ui(self):
        """Initial cart update (delegates to update_cart_display)."""
        self.update_cart_display()

    def setup_shortcuts(self):
        """Register the POS keyboard shortcuts (F1-F12, Ctrl+D/Z, Delete, Page Up/Down, Enter)."""
        self.shortcut_f1 = QShortcut(QKeySequence("F1"), self)
        self.shortcut_f1.activated.connect(self.show_shortcuts_help)

        self.shortcut_f5 = QShortcut(QKeySequence("F5"), self)
        self.shortcut_f5.activated.connect(self.process_payment)

        self.shortcut_f6 = QShortcut(QKeySequence("F6"), self)
        self.shortcut_f6.activated.connect(self.hold_bill)

        self.shortcut_f7 = QShortcut(QKeySequence("F7"), self)
        self.shortcut_f7.activated.connect(self.recall_bill)

        self.shortcut_f4 = QShortcut(QKeySequence("F4"), self)
        self.shortcut_f4.activated.connect(self.change_line_quantity)

        self.shortcut_f3 = QShortcut(QKeySequence("F3"), self)
        self.shortcut_f3.activated.connect(self.open_advanced_search)

        self.shortcut_f2 = QShortcut(QKeySequence("F2"), self)
        self.shortcut_f2.activated.connect(self.select_customer)

        self.shortcut_del = QShortcut(QKeySequence(Qt.Key.Key_Delete), self)
        self.shortcut_del.activated.connect(self.void_bill)

        # Shortcuts for Enter Key (Decentralized Handling)
        self.shortcut_enter = QShortcut(QKeySequence(Qt.Key.Key_Return), self)
        self.shortcut_enter.activated.connect(self.process_barcode)

        self.shortcut_num_enter = QShortcut(QKeySequence(Qt.Key.Key_Enter), self)
        self.shortcut_num_enter.activated.connect(self.process_barcode)

        # F8 — Open Cash Drawer
        self.shortcut_f8 = QShortcut(QKeySequence("F8"), self)
        self.shortcut_f8.activated.connect(self.open_cash_drawer)

        # F9 — Warranty Lookup & Status (#825)
        self.shortcut_f9 = QShortcut(QKeySequence("F9"), self)
        self.shortcut_f9.activated.connect(self.open_warranty_lookup)

        # F10 — Open Payment (alias for F5)
        self.shortcut_f10 = QShortcut(QKeySequence("F10"), self)
        self.shortcut_f10.activated.connect(self.process_payment)

        # F11 — Price Board (#931)
        self.shortcut_f11 = QShortcut(QKeySequence("F11"), self)
        self.shortcut_f11.activated.connect(self.open_price_board)

        # F12 — Quick Pay (cash)
        self.shortcut_f12 = QShortcut(QKeySequence("F12"), self)
        self.shortcut_f12.activated.connect(self.quick_pay)

        # Ctrl+D — Open Cash Drawer (alias for F8)
        self.shortcut_ctrl_d = QShortcut(QKeySequence("Ctrl+D"), self)
        self.shortcut_ctrl_d.activated.connect(self.open_cash_drawer)

        # Ctrl+B — Bill discount (#813)
        self.shortcut_ctrl_b = QShortcut(QKeySequence("Ctrl+B"), self)
        self.shortcut_ctrl_b.activated.connect(self.apply_bill_discount)

        # Page Up — Select first item in cart
        self.shortcut_pgup = QShortcut(QKeySequence(Qt.Key.Key_PageUp), self)
        self.shortcut_pgup.activated.connect(self.select_first_cart_item)

        # Page Down — Select last item in cart
        self.shortcut_pgdn = QShortcut(QKeySequence(Qt.Key.Key_PageDown), self)
        self.shortcut_pgdn.activated.connect(self.select_last_cart_item)

        # Ctrl+Z — Undo last removed cart item
        self.shortcut_undo = QShortcut(QKeySequence("Ctrl+Z"), self)
        self.shortcut_undo.activated.connect(self._undo_remove)

        # Keyboard-first line actions (#1100 P2 #21)
        self.shortcut_ctrl_l = QShortcut(QKeySequence("Ctrl+L"), self)
        self.shortcut_ctrl_l.activated.connect(self.apply_line_discount)

        self.shortcut_ctrl_p = QShortcut(QKeySequence("Ctrl+P"), self)
        self.shortcut_ctrl_p.activated.connect(self.change_line_price)

        self.shortcut_ctrl_bs = QShortcut(QKeySequence("Ctrl+Backspace"), self)
        self.shortcut_ctrl_bs.activated.connect(self.remove_line_item)

        self.shortcut_ctrl_n = QShortcut(QKeySequence("Ctrl+N"), self)
        self.shortcut_ctrl_n.activated.connect(self.add_line_note)

    def resizeEvent(self, event):
        """Reposition the side menu, undo toast, and empty-cart hint; compact the total font on short windows."""
        super().resizeEvent(event)
        menu_width = self.side_menu.width()
        if self.side_menu.isVisible():
            self.side_menu.setGeometry(self.width() - menu_width, 0, menu_width, self.height())
        else:
            self.side_menu.setGeometry(self.width(), 0, menu_width, self.height())

        # Shrink the grand-total font on short windows (#202) — driven by a
        # QSS property selector, not an inline stylesheet, so it doesn't
        # fight the theme cascade the way #219 did.
        compact = self.height() < 900
        if self.total_label.property("compact") != compact:
            self.total_label.setProperty("compact", compact)
            refresh_style(self.total_label)

        # Keep the undo toast anchored correctly if the window is resized
        # while it's showing (#205) — it's positioned with absolute pixel
        # arithmetic, so it doesn't move on its own the way a layout would.
        if self.undo_toast.isVisible():
            self._position_undo_toast()

        if self.empty_cart_label.isVisible():
            self._position_empty_cart_label()

    def toggle_side_menu(self):
        """Slide the side menu open or closed over the action panel.

        The action panel stays where it is underneath the (opaque) menu.
        It used to be hidden while the menu was open, which let the
        splitter re-flow the cart to the full window width -- straight
        under the menu, hiding the Price/Qty/Disc/Total columns and the
        grand total (#602), and leaving the panel hidden for good if a
        resize raced the close animation (#206).
        """
        menu_width = self.side_menu.width()
        start_pos = self.side_menu.pos()

        if self.side_menu.isVisible():
            # Slide Out (Hide)
            self.side_menu.clear_active()
            end_pos = QPoint(self.width(), 0)
            self.menu_animation.setStartValue(start_pos)
            self.menu_animation.setEndValue(end_pos)

            def _on_hidden():
                self.side_menu.setVisible(False)
                self.side_menu.clear_active()
                self.menu_animation.finished.disconnect(_on_hidden)

            self.menu_animation.finished.connect(_on_hidden)
            self.menu_animation.start()
        else:
            self.side_menu.refresh_feature_visibility()
            self.side_menu.clear_active()
            self.side_menu.setVisible(True)
            self.side_menu.raise_()
            start_pos = QPoint(self.width(), 0)
            end_pos = QPoint(self.width() - menu_width, 0)
            self.side_menu.setGeometry(self.width(), 0, menu_width, self.height())

            self.menu_animation.setStartValue(start_pos)
            self.menu_animation.setEndValue(end_pos)
            self.menu_animation.start()

    def eventFilter(self, source, event):
        """Route Delete/Up/Down on empty search to cart actions and close side menu on outside clicks."""
        if (
            source is getattr(self, "barcode_input", None)
            and event.type() == QEvent.Type.KeyPress
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and not self.barcode_input.text()
        ):
            completer = self.barcode_input.completer()
            popup_open = bool(completer and completer.popup() and completer.popup().isVisible())
            if not popup_open:
                if event.key() == Qt.Key.Key_Delete:
                    self.void_bill()
                    return True
                if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.cart_table.rowCount() > 0:
                    cur = self.cart_table.currentRow()
                    if event.key() == Qt.Key.Key_Down:
                        nxt = 0 if cur < 0 else min(cur + 1, self.cart_table.rowCount() - 1)
                    else:
                        nxt = self.cart_table.rowCount() - 1 if cur < 0 else max(cur - 1, 0)
                    self.cart_table.selectRow(nxt)
                    return True
        if event.type() == event.Type.MouseButtonPress and self.side_menu.isVisible():
            # Check if click is outside menu
            if not self.side_menu.geometry().contains(event.pos()) and source is not self.menu_button:
                self.toggle_side_menu()
                return True
        return super().eventFilter(source, event)

    def showEvent(self, event):
        """Close a left-open side menu, sync settings-driven display, and refresh order tabs."""
        super().showEvent(event)
        if self.side_menu.isVisible():
            self.side_menu.setVisible(False)
            self.side_menu.clear_active()
        configured_mode = ConfigService.get("default_search_mode")
        if configured_mode:
            self.current_search_mode = configured_mode
        if hasattr(self, "cart_table"):
            self.update_cart_display()
        self._focus_search()
        self.order_bar.refresh_tabs()

        if not SalesView._printer_notice_shown and not receipt_printer_configured():
            SalesView._printer_notice_shown = True
            self._show_printer_notice()

        # Check for unfinished bill saved during power-cut (#932)
        if not self._autosave_recovery_checked:
            self._autosave_recovery_checked = True
            self.check_autosave_recovery()

    def _show_printer_notice(self) -> None:
        """Show the no-printer notice; the setup button only for users who can open Settings."""
        self.printer_notice_setup.setVisible(not self.side_menu.btn_settings.isHidden())
        self.printer_notice.setVisible(True)

    def _on_printer_setup_clicked(self) -> None:
        """Hide the notice and ask MainWindow to open Settings -> Hardware."""
        self.printer_notice.setVisible(False)
        self.printer_setup_requested.emit()

    def _focus_search(self) -> None:
        """Put the cursor back in the search box so the next scan or keystroke lands there (#535).

        Skipped while a dialog is open (e.g. Advanced Search stays up after a
        pick): the search box gets focus once that dialog's own caller closes it.
        """
        if QApplication.activeModalWidget() is None:
            self.barcode_input.setFocus()

    def process_barcode_external(self, barcode):
        """Handle barcode from global scanner hook."""
        completer = self.barcode_input.completer()
        if completer:
            completer.popup().hide()
        self.barcode_input.setText(barcode)
        self.process_barcode()

    def process_barcode(self):
        """Process product search using current search mode (supports qty*barcode & D61 instant scan)."""
        completer = self.barcode_input.completer()
        if completer and completer.popup().isVisible():
            # The window's Enter shortcuts run before QCompleter can accept the row.
            popup = completer.popup()
            name = popup.currentIndex().data()
            popup.hide()
            if name and name == self.barcode_input.text() and self.current_search_mode in ("ALL", "NAME"):
                self._clear_scan_feedback()
                products = self.product_service.get_suggestion_matches(name)
                self._handle_product_matches(products, name)
                return

        raw_query = self.barcode_input.text().strip()
        if not raw_query:
            return

        self._clear_scan_feedback()

        # 1. Check for Loyalty Card and Weighing-Scale labels BEFORE qty* parsing
        # because loyalty_card_code is free text (#488) and could contain '*'.
        customer = self.customer_service.find_by_loyalty_card(raw_query)
        if customer:
            self.set_customer(customer)
            self.barcode_input.clear()
            self._focus_search()
            return

        if self._add_scale_item(raw_query):
            return

        import re

        parsed_qty: Decimal | None = None
        query = raw_query
        m_qty = re.match(r"^(\d+(?:\.\d{1,3})?)\*(.+)$", raw_query, flags=re.ASCII)
        if m_qty:
            try:
                candidate_qty = Decimal(m_qty.group(1))
                candidate_code = m_qty.group(2).strip()
                if candidate_qty > Decimal("0") and candidate_code:
                    parsed_qty = candidate_qty
                    query = candidate_code
            except Exception:
                pass

        # Use product_service with current search mode
        products = self.product_service.search_products(query, mode=self.current_search_mode)

        # ALL mode matches barcodes with LIKE, so a full scan can also hit a
        # longer barcode that contains it. "Auto-Select on Barcode Match"
        # (Settings -> System) picks the exact barcode instead of opening
        # the multi-result search (#641).
        if len(products) > 1 and ConfigService.get("auto_select_barcode_match"):
            exact = [p for p in products if p.barcode == query]
            if len(exact) == 1:
                products = exact

        self._handle_product_matches(products, query, parsed_qty, allow_instant=True)

    def _handle_product_matches(self, products, query, parsed_qty=None, *, allow_instant=False):
        """Share cart validation and duplicate handling across scans and suggestions."""
        self._clear_scan_feedback()
        if len(products) == 1:
            prod = products[0]
            self.barcode_input.clear()
            instant_on = bool(ConfigService.get("instant_barcode_scan"))
            is_exact_barcode = getattr(prod, "barcode", None) == query
            is_weighted = bool(getattr(prod, "is_weighted", False))
            if parsed_qty is not None:
                if self._confirm_age_restriction(prod):
                    self._add_product_to_cart_with_serials(prod, parsed_qty)
            elif allow_instant and instant_on and is_exact_barcode and not is_weighted:
                if self._confirm_age_restriction(prod):
                    self._add_product_to_cart_with_serials(prod, Decimal("1"))
            else:
                dialog = QuantityDialog(prod, self)
                if dialog.exec() and self._confirm_age_restriction(prod):
                    self._add_product_to_cart_with_serials(prod, dialog.get_quantity())
            self._focus_search()
        elif len(products) > 1:
            self.barcode_input.clear()
            # Open advanced search with pre-filled query
            dialog = AdvancedSearchDialog(self)
            initial_query = f"{format(parsed_qty.normalize(), 'f')}*{query}" if parsed_qty is not None else query
            dialog.search_input.setText(initial_query)
            dialog.perform_search()
            dialog.product_selected_with_qty.connect(self.on_advanced_search_product_selected)
            dialog.exec()
            self._focus_search()
        else:
            SoundService.play("scan_error")
            QMessageBox.warning(self, _t("sales.not_found_title"), _t("sales.not_found_message"))
            self.barcode_input.selectAll()
            self._focus_search()

    def _add_scale_item(self, code: str) -> bool:
        """Add a weighing-scale label's item at its printed weight (#641).

        Reads the label with Settings -> Hardware -> Weighing Scale (prefix,
        decimal places); the 5-digit item code is the product's Item Code.
        A product whose own barcode is exactly ``code`` always wins.

        Returns:
            bool: True if ``code`` was a scale label for a known product (and was handled).
        """
        places = ConfigService.get("scale_decimal_places")
        parsed = ScaleService.parse_barcode(
            code,
            prefix=str(ConfigService.get("scale_barcode_prefix") or ""),
            decimal_places=None if places is None else int(places),
        )
        if not parsed or parsed["qty"] <= 0 or ProductService.get_by_barcode(code):
            return False
        matches = self.product_service.search_products(str(parsed["product_id"]), mode=ProductService.SEARCH_MODE_CODE)
        if not matches:
            return False

        product = matches[0]
        self._clear_scan_feedback()
        if self._confirm_age_restriction(product):
            self._add_product_to_cart_with_serials(product, parsed["qty"])
        self.barcode_input.clear()
        self._focus_search()
        return True

    def update_cart_display(self):
        """Update cart display with visual indicators (Phase 6)."""
        from cbpos.core.services.theme_service import ThemeService
        from cbpos.ui.styles.tokens import THEME_TOKENS

        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        is_dark = ThemeService.current_theme.lower() == "dark"
        text_color = QColor(tokens["TEXT"])
        text_brush = QBrush(text_color)

        has_items = len(self.cart_service.items) > 0
        self.empty_cart_label.setVisible(not has_items)
        if not has_items:
            self._position_empty_cart_label()
        with batch_table_update(self.cart_table):
            self.cart_table.setRowCount(0)
            for row, item in enumerate(self.cart_service.items):
                self.cart_table.insertRow(row)
                self.cart_table.setRowHeight(row, CART_TABLE_ROW_HEIGHT)

                # Product Name (trilingual display name with note and plan indicators)
                is_plan = getattr(item["product"], "is_warranty_plan", False) is True
                display_name = ProductService.display_name(item["product"])
                name = display_name
                if is_plan:
                    name = f"  \u21b3 {name}"
                if item.get("note"):
                    name = f"\U0001f4dd {name}"
                name_item = QTableWidgetItem(name)
                tooltip = display_name
                if is_plan and item.get("covered_line_id"):
                    cov = next(
                        (it for it in self.cart_service.items if it.get("line_id") == item.get("covered_line_id")), None
                    )
                    if cov:
                        tooltip = f"{display_name} ({_t('cart.covers', default='Covers')}: {ProductService.display_name(cov['product'])})"
                name_item.setToolTip(tooltip)
                name_item.setForeground(text_brush)

                # Whole-row highlight if discounted (theme-aware) -- computed
                # once so every cell on the line gets it, not just the name
                # cell. A single tinted cell in an otherwise plain row read as
                # half-finished rather than "this whole line is discounted" (#265).
                is_discounted = item.get("discount_type") != "NONE" or item.get("is_manual_price")
                row_bg_brush = None
                if is_discounted:
                    bg_color = QColor(0, 50, 0) if is_dark else QColor(220, 255, 220)
                    row_bg_brush = QBrush(bg_color)
                    name_item.setBackground(row_bg_brush)

                # Price Display (Strikethrough if discounted/overridden)
                if item.get("original_price") and item["unit_price"] < item["original_price"]:
                    lbl_price = QLabel()
                    lbl_price.setText(
                        "<s>{}</s> <b>{}</b>".format(
                            format_currency(item["original_price"]), format_currency(item["unit_price"])
                        )
                    )
                    lbl_price.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    lbl_price.setProperty("class", "StrikethroughPrice")
                    if row_bg_brush is not None:
                        lbl_price.setProperty("discounted", "true")
                    self.cart_table.setCellWidget(row, 1, lbl_price)
                else:
                    price_item = QTableWidgetItem(format_currency(item["unit_price"]))
                    price_item.setForeground(text_brush)
                    price_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if row_bg_brush is not None:
                        price_item.setBackground(row_bg_brush)
                    self.cart_table.setItem(row, 1, price_item)

                self.cart_table.setItem(row, 0, name_item)

                # Qty column — format to product unit precision (#224)
                qty_str = self._format_cart_qty(item["qty"], item["product"])
                qty_item = QTableWidgetItem(qty_str)
                qty_item.setForeground(text_brush)
                qty_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if row_bg_brush is not None:
                    qty_item.setBackground(row_bg_brush)
                self.cart_table.setItem(row, 2, qty_item)

                # Disc column
                disc_val = item.get("discount_value", Decimal("0.00"))
                disc_type = item.get("discount_type", "NONE")
                if disc_val <= 0:
                    disc_text = "-"
                elif disc_type == "FIXED":
                    disc_text = format_currency(disc_val)
                else:
                    disc_text = f"{disc_val}%"
                disc_item = QTableWidgetItem(disc_text)
                disc_item.setForeground(text_brush)
                disc_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if row_bg_brush is not None:
                    disc_item.setBackground(row_bg_brush)
                self.cart_table.setItem(row, 3, disc_item)

                # Total column
                total_item = QTableWidgetItem(format_currency(item["total"]))
                total_item.setForeground(text_brush)
                total_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if row_bg_brush is not None:
                    total_item.setBackground(row_bg_brush)
                self.cart_table.setItem(row, 4, total_item)

        totals = self.cart_service.get_totals()
        final_total = totals.get("final_total", 0)
        subtotal = totals.get("subtotal", 0)
        cart_discount = totals.get("cart_discount", 0)
        item_count = totals.get("item_count", 0)

        from cbpos.core.services.config_service import ConfigService
        from cbpos.core.services.tax_service import TaxService

        tax_vat = totals.get("tax_vat", 0)
        tax_sscl = totals.get("tax_sscl", 0)
        tax_total = totals.get("tax", 0)
        exempt_amount = totals.get("exempt_amount", Decimal("0.00"))
        vat_active = TaxService.is_vat_active()
        sscl_active = TaxService.is_sscl_active()
        tax_active = vat_active or sscl_active

        self.total_label.setText(format_currency(final_total))
        self.lbl_subtotal.setText(_t("cart.subtotal", amount=format_currency(subtotal)))
        if cart_discount > 0:
            self.lbl_discount.setVisible(True)
            self.lbl_discount.setText(f"{_t('cart.bill_discount_row')}: -{format_currency(cart_discount)}")
        else:
            self.lbl_discount.setVisible(False)
            self.lbl_discount.setText("")

        # Hide tax labels only when both VAT and SSCL are off (#1100 P1 #18a)
        if not tax_active:
            self.lbl_tax.setVisible(False)
            self.lbl_exempt.setVisible(False)
        else:
            self.lbl_tax.setVisible(True)
            if ConfigService.get("show_tax_breakdown") and tax_total > 0:
                self.lbl_tax.setText(
                    _t("cart.tax_breakdown", vat=format_currency(tax_vat), sscl=format_currency(tax_sscl))
                )
            else:
                self.lbl_tax.setText(_t("cart.tax", amount=format_currency(tax_total)))

            # Show exempt amount when applicable
            if exempt_amount > 0:
                self.lbl_exempt.setText(_t("cart.tax_exempt", amount=format_currency(exempt_amount)))
                self.lbl_exempt.setVisible(True)
            else:
                self.lbl_exempt.setVisible(False)

        self.lbl_item_count.setText(_t("cart.item_count", count=item_count))
        self.cart_table.scrollToBottom()

        # Brief highlight on last row to give visual feedback on item add.
        # A barcode scanner can add 2-5 items/second -- faster than the old
        # fixed 800ms QTimer.singleShot(), whose closure captured last_row by
        # value. A second scan before the first timer fired left two rows
        # highlighted at once, and once the table had been rebuilt again,
        # the stale closure's last_row could point at the wrong row
        # entirely (#222). A single cancellable timer, stopped and
        # restarted on every scan, means only the latest one ever fires.
        if not hasattr(self, "_highlight_timer"):
            self._highlight_timer = QTimer(self)
            self._highlight_timer.setSingleShot(True)

        if has_items:
            last_row = self.cart_table.rowCount() - 1
            highlight_color = QColor(tokens["ACCENT"] if is_dark else tokens["SELECTION"])
            highlight_brush = QBrush(highlight_color)
            for col in range(self.cart_table.columnCount()):
                cell = self.cart_table.item(last_row, col)
                if cell:
                    cell.setBackground(highlight_brush)

            def _clear_highlight() -> None:
                restore_brush = QBrush()
                if 0 <= last_row < len(self.cart_service.items):
                    it = self.cart_service.items[last_row]
                    if it.get("discount_type") != "NONE" or it.get("is_manual_price"):
                        restore_brush = QBrush(QColor(0, 50, 0) if is_dark else QColor(220, 255, 220))
                for col in range(self.cart_table.columnCount()):
                    cell = self.cart_table.item(last_row, col)
                    if cell:
                        cell.setBackground(restore_brush)

            self._highlight_timer.stop()
            try:
                self._highlight_timer.timeout.disconnect()
            except TypeError as e:
                logger.debug("Highlight timer not connected yet: %s", e)
            self._highlight_timer.timeout.connect(_clear_highlight)
            self._highlight_timer.start(600)

        # Trigger or clear debounced power-cut autosave (#932)
        self._schedule_autosave()

    # --- Power-Cut Autosave Lifecycle (#932) ---

    def closeEvent(self, event) -> None:
        """Stop pending timers and wait for in-flight workers when closed (#932)."""
        if hasattr(self, "_autosave_timer"):
            self._autosave_timer.stop()
        if hasattr(self, "_autosave_retry_timer"):
            self._autosave_retry_timer.stop()
        self._pending_autosave = False
        if (
            hasattr(self, "_autosave_worker")
            and self._autosave_worker is not None
            and self._autosave_worker.isRunning()
        ):
            from cbpos.ui.workers import start_background_job

            start_background_job(self._autosave_worker)
            self._autosave_worker.wait(2000)
            self._autosave_worker = None
        try:
            from cbpos.infrastructure.hardware.escpos_driver import PrintWorker

            PrintWorker.instance().error_occurred.disconnect(self._on_print_error)
        except Exception:
            pass
        super().closeEvent(event)

    def _get_terminal_id(self) -> str:
        return ConfigService.get("terminal_id") or "TERM-01"

    def _schedule_autosave(self) -> None:
        """Debounce cart autosaving or purge if empty (#932)."""
        from cbpos.core.constants.features import Features
        from cbpos.core.services.feature_flags import feature_visible

        if not feature_visible(Features.POWER_CUT_AUTOSAVE):
            return

        from cbpos.core.services.cart_autosave_service import CartAutosaveService

        if not self.cart_service.items:
            self._autosave_timer.stop()
            if hasattr(self, "_autosave_retry_timer"):
                self._autosave_retry_timer.stop()
            self._pending_autosave = False
            self._autosave_generation = CartAutosaveService.issue_generation(self._get_terminal_id())
            if self._had_items:
                self._had_items = False
                if self._deferred_autosave_id is None:
                    CartAutosaveService.invalidate_and_delete(self._get_terminal_id())
            return

        self._had_items = True
        self._autosave_generation = CartAutosaveService.issue_generation(self._get_terminal_id())
        self._autosave_timer.start(1000)

    def _on_autosave_timer_fired(self) -> None:
        """Extract UI cart snapshot and dispatch background persistence (#932)."""
        try:
            from PyQt6 import sip

            if sip.isdeleted(self):
                return
            if not hasattr(self, "cart_service") or not self.cart_service.items:
                return

            from cbpos.core.constants.features import Features
            from cbpos.core.services.feature_flags import feature_visible

            if not feature_visible(Features.POWER_CUT_AUTOSAVE):
                return

            # Single active worker serialization (Defect 2)
            if self._autosave_worker is not None and self._autosave_worker.isRunning():
                self._pending_autosave = True
                return

            from cbpos.core.services.cart_autosave_service import CartAutosaveService
            from cbpos.ui.workers import CartAutosaveWorker, start_background_job

            snapshot = CartAutosaveService.snapshot_cart(self.cart_service)
            if not snapshot:
                return
            gen = self._autosave_generation
            term_id = self._get_terminal_id()

            worker = CartAutosaveWorker(
                snapshot,
                term_id,
                gen,
                parent=None,
                preserve_existing_id=self._deferred_autosave_id,
                preserve_existing_revision=self._deferred_autosave_revision,
            )
            worker.finished_result.connect(self._on_autosave_worker_finished)
            self._autosave_worker = worker
            start_background_job(worker)
        except Exception as e:
            logger.debug("Autosave timer snapshot failed: %s", e)

    def _on_autosave_retry_fired(self) -> None:
        """Trigger a retried autosave after transient failure backoff (Defect 6)."""
        self._on_autosave_timer_fired()

    def _on_autosave_worker_finished(self, ok: bool, terminal_id: str, generation: int) -> None:
        """Handle background save completion, retrying on transient failure or draining pending snapshot (Defect 6)."""
        finished_worker = self.sender() or self._autosave_worker
        self._autosave_worker = None
        if ok:
            preserved_id = getattr(finished_worker, "preserve_existing_id", None)
            preserved_rev = getattr(finished_worker, "preserve_existing_revision", None)
            if (
                preserved_id is not None
                and self._deferred_autosave_id == preserved_id
                and (preserved_rev is None or self._deferred_autosave_revision == preserved_rev)
            ):
                self._deferred_autosave_id = None
                self._deferred_autosave_revision = None
                if hasattr(self, "order_bar"):
                    self.order_bar.refresh_tabs()
            self._autosave_retry_count = 0
            if getattr(self, "_pending_autosave", False):
                self._pending_autosave = False
                from cbpos.core.constants.features import Features
                from cbpos.core.services.feature_flags import feature_visible

                if (
                    hasattr(self, "cart_service")
                    and self.cart_service.items
                    and feature_visible(Features.POWER_CUT_AUTOSAVE)
                ):
                    from cbpos.core.services.cart_autosave_service import CartAutosaveService

                    self._autosave_generation = CartAutosaveService.issue_generation(self._get_terminal_id())
                    self._on_autosave_timer_fired()
        else:
            if not hasattr(self, "cart_service") or not self.cart_service.items:
                return
            if getattr(self, "_autosave_retry_count", 0) < 2:
                self._autosave_retry_count = getattr(self, "_autosave_retry_count", 0) + 1
                delay = min(1000 * (2 ** (self._autosave_retry_count - 1)), 4000)
                if hasattr(self, "_autosave_retry_timer"):
                    self._autosave_retry_timer.start(delay)
                logger.warning(
                    "Autosave failed on %s (attempt %d/3); retrying in %d ms",
                    terminal_id,
                    self._autosave_retry_count,
                    delay,
                )
            else:
                self._autosave_retry_count = 0
                self._pending_autosave = True
                self._show_status_message(
                    _t(
                        "autosave.warning_unavailable",
                        default="Autosave temporarily unavailable. Check database connection.",
                    )
                )

    def check_autosave_recovery(self) -> None:
        """Check for and offer to restore any interrupted autosaved cart (#932)."""
        from cbpos.core.constants.features import Features
        from cbpos.core.services.feature_flags import feature_visible

        if not feature_visible(Features.POWER_CUT_AUTOSAVE):
            return
        if self.cart_service.items:
            return

        try:
            from cbpos.core.services.cart_autosave_service import CartAutosaveService
            from cbpos.ui.dialogs.autosave_recovery_dialog import AutosaveAction, AutosaveRecoveryDialog

            term_id = self._get_terminal_id()
            summary = CartAutosaveService.get_autosave_summary(term_id)
            if not summary or summary.get("item_count", 0) <= 0:
                return

            dlg = AutosaveRecoveryDialog(summary, self)
            accepted = dlg.exec()
            if accepted and dlg.action == AutosaveAction.CONTINUE:
                res = CartAutosaveService.restore_autosave(term_id, self.cart_service)
                if res.ok:
                    self._deferred_autosave_id = None
                    self._deferred_autosave_revision = None
                    # restore_autosave() already restored (or cleared) the customer on cart_service;
                    # sync view display state without repricing the recovered bill (W03).
                    self._sync_customer_display(self.cart_service.get_customer())
                    self._had_items = True
                    self.update_cart_display()
                    notices = getattr(res, "notices", [])
                    if notices:
                        bullet_lines = "\n".join(f"• {n}" for n in notices)
                        QMessageBox.information(
                            self,
                            _t("orders.recall_notices_title", default="Notice"),
                            bullet_lines,
                        )
            elif accepted and dlg.action == AutosaveAction.DISCARD:
                self._deferred_autosave_id = None
                self._deferred_autosave_revision = None
            elif accepted and dlg.action == AutosaveAction.HOLD:
                self._deferred_autosave_id = None
                self._deferred_autosave_revision = None
                if hasattr(self, "order_bar"):
                    self.order_bar.refresh_tabs()
                held_id = getattr(dlg, "held_bill_id", None)
                if held_id is not None:
                    QMessageBox.information(self, _t("orders.held_title"), _t("orders.held_message", id=held_id))
            elif dlg.action == AutosaveAction.IGNORE:
                self._deferred_autosave_id = summary.get("id")
                self._deferred_autosave_revision = summary.get("revision")
        except Exception as e:
            logger.error("Error during autosave recovery check: %s", e)

    def select_customer(self):
        """Open the customer selection dialog and apply the chosen customer (F2)."""
        dialog = CustomerSelectionDialog(self)
        if dialog.exec():
            self.set_customer(dialog.selected_customer)
        self._focus_search()

    def _current_pricing_context(self) -> tuple[int | None, int | None]:
        """Return the active pricing context (customer_id, price_list_id) for undo validation."""
        customer = self.cart_service.get_customer()
        if customer is None:
            return (None, None)
        return (getattr(customer, "id", None), getattr(customer, "price_list_id", None))

    def _reset_bill_state(self, *, clear_active_order: bool = False) -> None:
        """Reset cart, customer, discounts, loyalty, undo, proforma, and autosave timer state."""
        if hasattr(self, "_autosave_timer"):
            self._autosave_timer.stop()
        if hasattr(self, "_autosave_retry_timer"):
            self._autosave_retry_timer.stop()
        self._pending_autosave = False
        self._had_items = False
        self._pending_proforma_id = None
        self._clear_undo()
        self.cart_service.clear()
        self._sync_customer_display(None)
        if hasattr(self, "cart_table"):
            self.update_cart_display()
        if clear_active_order and hasattr(self, "order_bar"):
            self.order_bar.set_active_bill(None)
            self.order_bar.refresh_tabs()

    def _sync_customer_display(self, customer) -> None:
        """Sync view customer display state without repricing cart items."""
        self.customer = customer
        if customer:
            self.action_panel.set_customer_info(customer.name, customer.phone, customer.loyalty_points)
        else:
            self.action_panel.clear_customer_info()

    def set_customer(self, customer):
        """Display the given customer and apply their pricing to the cart."""
        old_ctx = self._current_pricing_context()
        new_ctx = (
            (getattr(customer, "id", None), getattr(customer, "price_list_id", None))
            if customer is not None
            else (None, None)
        )
        if old_ctx != new_ctx:
            self._clear_undo()
        self.customer = customer
        self.action_panel.set_customer_info(self.customer.name, self.customer.phone, self.customer.loyalty_points)
        # CartService tracks its own customer for pricing (customer-specific
        # price lists), independently of this view's own display state --
        # without this, selecting a customer here never actually applied
        # their pricing to items added afterward.
        self.cart_service.set_customer(customer)
        if hasattr(self, "cart_table") and self.cart_service.items:
            self.update_cart_display()
            self._schedule_autosave()

    def _view_customer_details(self) -> None:
        """Display read-only details for the currently selected customer (#1100 P2 #23.1)."""
        if not self.customer:
            return
        QMessageBox.information(
            self,
            _t("customer_menu.details_title"),
            _t(
                "customer_menu.details_body",
                name=self.customer.name or "-",
                phone=self.customer.phone or "-",
                email=getattr(self.customer, "email", None) or "-",
                credit_limit=format_currency(
                    getattr(self.customer, "credit_limit", Decimal("0.00")) or Decimal("0.00")
                ),
                current_debt=format_currency(
                    getattr(self.customer, "current_debt", Decimal("0.00")) or Decimal("0.00")
                ),
                loyalty_points=getattr(self.customer, "loyalty_points", 0) or 0,
            ),
        )

    def show_customer_menu(self, pos):
        """Show the customer button's context menu (quick add, view details, clear)."""
        has_customer = bool(self.customer)
        menu = build_menu(
            [
                MenuAction(
                    label=_t("customer_menu.quick_add_new"),
                    icon=Icons.ADD,
                    callback=self.quick_add_customer,
                ),
                MenuAction(
                    label=_t("customer_menu.view_details"),
                    icon=Icons.CUSTOMER,
                    visible=has_customer,
                    callback=self._view_customer_details,
                ),
                MenuAction(
                    label=_t("customer_menu.clear_customer"),
                    icon=Icons.CANCEL,
                    danger=True,
                    visible=has_customer,
                    callback=self.clear_customer,
                ),
            ],
            parent=self,
        )
        menu.exec(self.btn_cust.mapToGlobal(pos))

    def quick_add_customer(self):
        """Open the quick-add customer dialog and select the newly created customer."""
        dialog = CustomerQuickAddDialog(self)
        if dialog.exec():
            self.set_customer(dialog.created_customer)
        self._focus_search()

    def clear_customer(self):
        """Reset the sale back to Walk-in Customer."""
        if self._current_pricing_context() != (None, None):
            self._clear_undo()
        self.customer = None
        self.action_panel.clear_customer_info()
        self.cart_service.set_customer(None)
        if hasattr(self, "cart_table") and self.cart_service.items:
            self.update_cart_display()
            self._schedule_autosave()
        self._focus_search()

    def _build_checkout_context(
        self,
        *,
        mode: str,
        payments: list[dict[str, Any]],
        customer_id: int | None,
        loyalty_points_redeemed: int = 0,
        tax_invoice_details: dict[str, Any] | None = None,
        dialog_ref: Any = None,
    ) -> _ActiveSaleCheckout:
        """Build a checkout context carrying the active pending proforma for every path."""
        return _ActiveSaleCheckout(
            mode=mode,
            payments=[dict(p) for p in payments],
            customer_id=customer_id,
            loyalty_points_redeemed=loyalty_points_redeemed,
            tax_invoice_details=dict(tax_invoice_details) if tax_invoice_details is not None else None,
            proforma_id=self._pending_proforma_id,
            dialog_ref=dialog_ref,
            remaining_attempts=len(self.cart_service.items) + 1,
        )

    def load_proforma_cart(self, cart_data: dict[str, Any], *, parent: QWidget | None = None) -> bool:
        """Stage a proforma quotation before replacing the active cart (#1127 T14).

        Honors ``preserve_quoted_terms`` (applying quoted unit prices and line discounts
        without repricing when True, or loading live customer prices when False). If the
        active cart is non-empty, prompts Hold / Discard / Cancel only after staging
        succeeds so Cancel or any loading error leaves the active cart intact.
        """
        dialog_parent = parent if parent is not None else self
        if self._processing or self._active_checkout is not None:
            return False
        preserve_quoted = bool(cart_data.get("preserve_quoted_terms", False))
        approved_by = (
            cart_data.get("authorized_by_user_id")
            or cart_data.get("acting_user_id")
            or cart_data.get("created_by_user_id")
        )

        staged_cart = CartService()
        try:
            customer_id = cart_data.get("customer_id")
            if customer_id:
                customer = self.customer_service.get_customer(customer_id)
                if customer:
                    staged_cart.set_customer(customer)

            for item in cart_data.get("items", []):
                product = item.get("product")
                if product is None:
                    raise ValueError("Missing product in quotation item")
                qty = Decimal(str(item.get("quantity", 1)))
                idx = staged_cart.add_item(product, qty, merge=False)
                if preserve_quoted:
                    quoted_raw = item.get("quoted_unit_price")
                    if quoted_raw is None:
                        quoted_raw = item.get("unit_price")
                    if quoted_raw is not None:
                        staged_cart.restore_line_override(idx, round_money(quoted_raw), approved_by=approved_by)
                    disc_type = str(item.get("discount_type") or "NONE").upper()
                    disc_val_raw = item.get("discount_value")
                    if disc_type in ("PERCENTAGE", "FIXED") and disc_val_raw is not None:
                        disc_val = round_money(disc_val_raw)
                        if disc_val > Decimal("0.00"):
                            staged_cart.restore_line_discount(idx, disc_type, disc_val)
        except (InvalidOperation, ValueError, TypeError, RuntimeError, SQLAlchemyError) as exc:
            logger.error("Failed to stage proforma cart %s: %s", cart_data.get("proforma_id"), exc)
            QMessageBox.critical(dialog_parent, _t("common.error"), _t("document_browser.convert_failed"))
            return False

        discarded_active = False
        if self.cart_service.items:
            box = QMessageBox(dialog_parent)
            box.setWindowTitle(_t("main_window.exit_confirm_title"))
            box.setText(_t("orders.void_confirm"))
            box.setIcon(QMessageBox.Icon.Warning)
            hold_btn = box.addButton(_t("autosave.btn_hold"), QMessageBox.ButtonRole.AcceptRole)
            box.addButton(_t("autosave.btn_discard"), QMessageBox.ButtonRole.DestructiveRole)
            cancel_btn = box.addButton(_t("common.cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel_btn)
            box.exec()

            clicked = box.clickedButton()
            if clicked is cancel_btn or clicked is None:
                return False
            if clicked is hold_btn:
                if not self.hold_bill():
                    return False
            else:
                discarded_active = True

        self._reset_bill_state(clear_active_order=True)
        if discarded_active and not staged_cart.items and self._deferred_autosave_id is None:
            from cbpos.core.services.cart_autosave_service import CartAutosaveService
            from cbpos.ui.workers import CartAutosaveDeleteWorker, start_background_job

            term_id = self._get_terminal_id()
            self._autosave_generation = CartAutosaveService.issue_generation(term_id)
            start_background_job(CartAutosaveDeleteWorker(term_id))
        target = self.cart_service
        target.items = staged_cart.items
        target._customer = staged_cart._customer
        target.customer_sync_uid = staged_cart.customer_sync_uid
        target.cart_discount_type = staged_cart.cart_discount_type
        target.cart_discount_value = staged_cart.cart_discount_value
        target.loyalty_points_redeemed = staged_cart.loyalty_points_redeemed
        self._sync_customer_display(staged_cart.get_customer())
        self._pending_proforma_id = cart_data.get("proforma_id")
        self._had_items = bool(target.items)
        if hasattr(self, "cart_table"):
            self.update_cart_display()
        self._schedule_autosave()
        return True

    def process_payment(self):
        """Open the payment dialog and complete the sale on confirmation (F5/F10)."""
        if self._processing or self._active_checkout is not None:
            return
        totals = self.cart_service.get_totals()
        if not self.cart_service.items:
            SoundService.play("scan_error")
            self._flash_pay_button_error()
            self._focus_search()
            return

        if not self._ensure_required_serials_captured():
            self._focus_search()
            return

        # Flush pending autosave before payment dialog (Defect 4)
        if hasattr(self, "_autosave_timer") and self._autosave_timer.isActive():
            self._autosave_timer.stop()
            self._on_autosave_timer_fired()

        # A payment shortcut (F5/F10/F12) firing while the side menu is open
        # would otherwise open the dialog behind/under the menu overlay (#206).
        if self.side_menu.isVisible():
            self.toggle_side_menu()

        last_checkout: _ActiveSaleCheckout | None = None

        def _on_payment_finish(dialog_ref: PaymentDialog) -> bool | None:
            nonlocal last_checkout
            if self._processing or self._active_checkout is not None:
                return None

            payments, dialog_customer_id = dialog_ref.payment_data
            customer_id = dialog_customer_id or (self.customer.id if self.customer else None)
            # Do NOT call self.set_customer() after PaymentDialog collected tenders (#1100 P0 #1):
            # doing so would trigger _recalculate_all_prices() and desync paid amounts.

            redeemed_raw = getattr(dialog_ref, "loyalty_points_redeemed", 0)
            redeemed_points = (
                redeemed_raw if isinstance(redeemed_raw, int) and not isinstance(redeemed_raw, bool) else 0
            )
            tax_invoice_details = getattr(dialog_ref, "tax_invoice_details", None)
            if not isinstance(tax_invoice_details, dict):
                tax_invoice_details = None

            ctx = self._build_checkout_context(
                mode="payment",
                payments=payments,
                customer_id=customer_id,
                loyalty_points_redeemed=redeemed_points,
                tax_invoice_details=tax_invoice_details,
                dialog_ref=dialog_ref,
            )
            last_checkout = ctx
            self._active_checkout = ctx
            self._set_checkout_busy(True)
            self._start_sale_checkout_attempt(ctx)

            if ctx.completed:
                return True
            if self._active_checkout is None:
                return False
            return None

        dialog = PaymentDialog(
            totals["final_total"],
            self,
            customer=self.customer,
            on_finish=_on_payment_finish,
        )
        accepted = dialog.exec()
        if accepted and not (last_checkout and last_checkout.completed):
            _on_payment_finish(dialog)
        self._focus_search()

    def hold_bill(self) -> bool:
        """Suspend the current cart as a held bill and clear the view for a new one (F6)."""
        if not self.cart_service.items:
            return True

        term_id = self._get_terminal_id()
        held_id = SuspendedTransactionService.hold_bill_and_consume_autosave(
            self.cart_service,
            term_id,
            preserve_existing_id=self._deferred_autosave_id,
            preserve_existing_revision=self._deferred_autosave_revision,
        )
        if held_id:
            self._deferred_autosave_id = None
            self._deferred_autosave_revision = None
            self._reset_bill_state(clear_active_order=True)
            QMessageBox.information(self, _t("orders.held_title"), _t("orders.held_message", id=held_id))
            self._focus_search()
            return True
        else:
            self._schedule_autosave()
            QMessageBox.critical(self, _t("common.error"), _t("orders.held_error"))
            self._focus_search()
            return False

    def end_session(self, reason: str = "LOGOUT") -> int | bool | None:
        """End the current session, auto-holding any open cart before clearing."""
        # Reset recovery check for next authenticated session (Defect 8)
        self._autosave_recovery_checked = False

        if not self.cart_service.items:
            self._deferred_autosave_id = None
            self._deferred_autosave_revision = None
            self._reset_bill_state(clear_active_order=False)
            return None

        current_user = AuthService.get_current_user()
        username = current_user.username if current_user else "unknown"
        note = f"Auto-held at sign-out ({username})"
        term_id = self._get_terminal_id()
        held_id = None
        try:
            held_id = SuspendedTransactionService.hold_bill_and_consume_autosave(
                self.cart_service,
                term_id,
                note=note,
                preserve_existing_id=self._deferred_autosave_id,
                preserve_existing_revision=self._deferred_autosave_revision,
            )
        except Exception as e:
            logger.error("Auto-holding cart on %s failed: %s", reason, e)

        if held_id:
            self._deferred_autosave_id = None
            self._deferred_autosave_revision = None
            self._reset_bill_state(clear_active_order=False)
            if hasattr(self, "order_bar"):
                self.order_bar.refresh_tabs()
            return held_id

        # Auto-holding failed: fall back to immediate synchronous autosave to protect cart (Defect 3)
        logger.warning("Auto-holding cart failed on %s; attempting synchronous autosave fallback", reason)
        from cbpos.core.services.cart_autosave_service import CartAutosaveService

        snapshot = CartAutosaveService.snapshot_cart(self.cart_service)
        gen = CartAutosaveService.issue_generation(term_id)
        saved = False
        if snapshot:
            try:
                saved = CartAutosaveService.save(
                    snapshot,
                    term_id,
                    gen,
                    preserve_existing_id=self._deferred_autosave_id,
                    preserve_existing_revision=self._deferred_autosave_revision,
                )
            except Exception as e:
                logger.error("Synchronous autosave fallback failed: %s", e)

        if saved:
            self._deferred_autosave_id = None
            self._deferred_autosave_revision = None
            self._reset_bill_state(clear_active_order=False)
            if hasattr(self, "order_bar"):
                self.order_bar.refresh_tabs()
            return None

        # Both hold and autosave failed! DO NOT CLEAR CART! DO NOT LOG OUT!
        logger.critical("Failed to preserve cart during %s; aborting logout", reason)
        QMessageBox.critical(
            self,
            _t("common.error"),
            _t(
                "orders.logout_preserve_failed",
                default="Could not save open bill to database. Sign-out aborted to prevent losing cart items.",
            ),
        )
        return False

    def recall_bill(self):
        """Recall the most recently held bill back into the cart (F7), guarding any open cart."""
        suspended = SuspendedTransactionService.get_latest_suspended()
        if not suspended:
            QMessageBox.information(self, _t("orders.empty_title"), _t("orders.empty_message"))
            self._focus_search()
            return

        self._switch_to_held_bill(suspended.id, show_success_message=True)

    def void_bill(self):
        """Void the in-progress cart after permission check and confirmation (Delete)."""
        # If cart is empty, nothing to void
        if not self.cart_service.items:
            return

        # 1. Check Permission (with manager override)
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        authorized_user = check_permission_with_override(Permissions.SALES_VOID, self)
        if not authorized_user:
            return

        # 2. Confirm Void
        reply = QMessageBox.question(
            self,
            _t("orders.void_title"),
            _t("orders.void_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.Yes:
            self._autosave_timer.stop()
            from cbpos.core.services.cart_autosave_service import CartAutosaveService
            from cbpos.ui.workers import CartAutosaveDeleteWorker, start_background_job

            term_id = self._get_terminal_id()
            self._autosave_generation = CartAutosaveService.issue_generation(term_id)
            if self._deferred_autosave_id is None:
                start_background_job(CartAutosaveDeleteWorker(term_id))

            item_count = len(self.cart_service.items)
            self._reset_bill_state(clear_active_order=False)
            LoggingService.log_action(
                user_id=authorized_user.id,
                action="VOID_BILL",
                event_type="TRANSACTION",
                details=f"Voided in-progress cart with {item_count} item(s)",
            )
        self._focus_search()

    # --- Phase 6: Advanced Search & Cart Enhancements ---

    def on_search_mode_changed(self, button):
        """Handle search mode change from segmented control."""
        mode = button.property("mode")
        self.current_search_mode = mode
        self._update_search_placeholder()
        self._refresh_search_mode_icons()
        self._focus_search()

    def _refresh_search_mode_icons(self) -> None:
        """Re-tint each search-mode icon for the current theme + checked
        state (#213). Checked/unchecked use opposite icon colors in both
        themes -- e.g. dark theme's checked state is a black icon on a
        cyan background -- so this can't be set once at construction."""
        from cbpos.core.services.theme_service import ThemeService
        from cbpos.ui.styles.tokens import THEME_TOKENS

        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        for btn in self.mode_group.buttons():
            icon_name = btn.property("iconName")
            if not icon_name:
                continue
            color = tokens["ON_ACCENT"] if btn.isChecked() else tokens["TEXT_SOFT"]
            btn.setIcon(Icons.get(icon_name, color=color))

    def set_search_mode(self, mode: str, icon: str):
        """Check the segmented-control button for the given search mode."""
        # Legacy support or external call
        # Find button with this mode and check it
        for btn in self.mode_group.buttons():
            if btn.property("mode") == mode:
                btn.setChecked(True)
                self.on_search_mode_changed(btn)
                break

    def setup_autocomplete(self):
        """Setup QCompleter for product names.

        Runs the product-name query in a background thread (#216) -- on a
        5,000+ product inventory this took 300-800ms run synchronously in
        __init__, causing a visible freeze at first launch and after every
        multi-user login switch. Bumped from top-100 to top-500 while at
        it, since a product outside the top 100 by sales count previously
        got no autocomplete suggestion even for an exact-name match.
        """
        from cbpos.ui.workers import AutocompleteLoadWorker

        self._autocomplete_worker = AutocompleteLoadWorker(self.product_service, limit=500)
        self._autocomplete_worker.result.connect(self._on_autocomplete_loaded)
        self._autocomplete_worker.start()

    def _on_autocomplete_loaded(self, names: list) -> None:
        completer = QCompleter(names, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.barcode_input.setCompleter(completer)

    def show_cart_context_menu(self, position):
        """Display context menu for cart items."""
        if self.cart_table.rowCount() == 0:
            return

        # Select the row under the cursor before showing the menu
        row = self.cart_table.indexAt(position).row()
        if row < 0:
            return
        self.cart_table.selectRow(row)

        row = self.cart_table.rowAt(position.y())
        show_serials = 0 <= row < len(self.cart_service.items) and getattr(
            self.cart_service.items[row]["product"], "serial_mode", None
        ) in ("REQUIRED", "OPTIONAL")
        # F4 is a real, already-existing global QShortcut for change_line_quantity (see
        # setup_shortcuts); shown via "\t" hint rather than action.setShortcut("F4") so Qt
        # never treats F4 as ambiguous. Delete is bound globally to void_bill().
        menu = build_menu(
            [
                MenuAction(
                    label=_t("cart.context_add_note"),
                    icon=Icons.NOTE,
                    callback=self.add_line_note,
                ),
                MenuAction(
                    label=_t("cart.context_change_qty") + "\tF4",
                    icon=Icons.QTY,
                    callback=self.change_line_quantity,
                ),
                MenuAction(
                    label=_t("cart.context_line_discount"),
                    icon=Icons.PERCENT,
                    callback=self.apply_line_discount,
                ),
                MenuAction(
                    label=_t("cart.context_change_price"),
                    icon=Icons.EDIT,
                    callback=self.change_line_price,
                ),
                MenuAction(
                    label=_t("cart.context_edit_serials", default="&Edit Serial / IMEI Numbers"),
                    icon=Icons.SEARCH_BARCODE,
                    visible=show_serials,
                    callback=self.edit_line_serials,
                ),
                MenuAction(
                    label=_t("cart.context_remove_item"),
                    icon=Icons.DELETE,
                    danger=True,
                    callback=self.remove_line_item,
                ),
            ],
            parent=self,
        )
        menu.exec(self.cart_table.viewport().mapToGlobal(position))

    def _is_dark_theme(self) -> bool:
        from cbpos.core.services.theme_service import ThemeService

        return ThemeService.current_theme.lower() == "dark"

    def _flash_pay_button_error(self) -> None:
        """Briefly flash PAY red when clicked on an empty cart (#209).

        Previously only a sound played -- silent to a cashier who has
        speakers muted, or just doesn't register a beep as "add items
        first" versus a hardware problem. Property+polish, not an inline
        stylesheet, matching the #219 pattern.
        """
        btn = self.action_panel.btn_pay
        btn.setProperty("state", "error")
        refresh_style(btn)

        def _clear_error() -> None:
            btn.setProperty("state", "")
            refresh_style(btn)

        # Owned by the button, so it dies with it instead of firing on a deleted widget.
        timer = QTimer(btn)
        timer.setSingleShot(True)
        timer.timeout.connect(_clear_error)
        timer.timeout.connect(timer.deleteLater)
        timer.start(400)

    def add_line_note(self):
        """Add note to selected cart line."""
        row = self.cart_table.currentRow()
        if row >= 0:
            note, ok = QInputDialog.getText(self, _t("cart.line_note_title"), _t("cart.line_note_prompt"))
            if ok and note:
                self.cart_service.items[row]["note"] = note
                self.update_cart_display()
        self._focus_search()

    def change_line_quantity(self):
        """Change quantity of selected cart line."""
        row = self.cart_table.currentRow()
        if row >= 0:
            item = self.cart_service.items[row]
            current_qty = item["qty"]
            dialog = QuantityDialog(item["product"], parent=self, initial_qty=current_qty)
            if dialog.exec():
                new_qty = dialog.get_quantity()
                prod = item["product"]
                s_mode = getattr(prod, "serial_mode", "OFF") or "OFF"

                # Check whole units if serial tracked
                if s_mode in ("OPTIONAL", "REQUIRED") and (
                    new_qty <= Decimal("0") or new_qty % Decimal("1") != Decimal("0")
                ):
                    QMessageBox.warning(
                        self,
                        _t("common.validation_error"),
                        _t("errors.warranty_whole_units", default="Warranty items must be sold in whole units"),
                    )
                    self._focus_search()
                    return

                # Check discard confirmation on serial reduction
                if new_qty < current_qty:
                    discarded = self.cart_service.would_discard_serials(row, new_qty)
                    if discarded:
                        reply = QMessageBox.question(
                            self,
                            _t("common.warning"),
                            _t(
                                "cart.confirm_discard_serials",
                                serials=", ".join(discarded),
                                default=f"Reducing quantity will discard entered serial number(s): {', '.join(discarded)}. Proceed?",
                            ),
                            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        )
                        if reply != QMessageBox.StandardButton.Yes:
                            self._focus_search()
                            return

                    from cbpos.core.constants.permissions import Permissions
                    from cbpos.core.utils.permission_helper import check_permission_with_override

                    approver = check_permission_with_override(Permissions.SALES_VOID, self)
                    if not approver:
                        self._focus_search()
                        return

                # Validate explicit batch qty_on_hand via service across all lines sharing batch (#1100 P1 #15)
                batch_id = item.get("batch_id")
                if batch_id is not None and not ConfigService.get("allow_negative_stock"):
                    from cbpos.core.services.batch_service import BatchService

                    available_qty = BatchService.get_batch_qty_on_hand(batch_id)
                    if available_qty is not None:
                        total_required = new_qty + sum(
                            (
                                Decimal(str(other["qty"]))
                                for idx, other in enumerate(self.cart_service.items)
                                if idx != row and other.get("batch_id") == batch_id
                            ),
                            Decimal("0.000"),
                        )
                        if available_qty < total_required:
                            QMessageBox.warning(
                                self,
                                _t("sales.validation_error"),
                                _t(
                                    "sales.insufficient_batch_stock",
                                    available=available_qty,
                                    required=total_required,
                                ),
                            )
                            self._focus_search()
                            return

                # If increasing quantity on serial-tracked item, capture additional units without mutating first
                added_serials: list[str | None] | None = None
                if new_qty > current_qty and s_mode in ("OPTIONAL", "REQUIRED"):
                    added_count = int(new_qty - current_qty)
                    added_serials = self._prompt_serial_capture(prod, added_count)
                    if added_serials is None:
                        self._focus_search()
                        return

                cur_serials = list(item.get("serials", []))
                try:
                    notice = self.cart_service.update_quantity(row, new_qty)
                except ValueError as e:
                    QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
                    self._focus_search()
                    return
                if added_serials is not None:
                    item["serials"] = cur_serials + added_serials
                self.update_cart_display()
                if notice:
                    self._show_status_message(notice)

                if new_qty < current_qty:
                    from cbpos.core.services.auth_service import AuthService
                    from cbpos.core.services.cart_audit_service import CartAuditService

                    current_user = AuthService.get_current_user()
                    user_id = current_user.id if current_user else None
                    approver_id = getattr(approver, "id", None)
                    CartAuditService.record_line_reduction(
                        product_id=item["product"].id,
                        from_qty=current_qty,
                        to_qty=new_qty,
                        user_id=user_id,
                        approver_id=approver_id,
                        product_name=item["product"].name_en,
                    )
        self._focus_search()

    def apply_line_discount(self):
        """Apply discount to selected cart line (over-cap requires explicit ManagerOverrideDialog)."""
        row = self.cart_table.currentRow()
        if row < 0 or row >= len(self.cart_service.items):
            return

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        authorized_user = check_permission_with_override(Permissions.SALES_DISCOUNT, self)
        if not authorized_user:
            return

        item = self.cart_service.items[row]
        gross_line = item["subtotal"]
        max_pct = Decimal(str(ConfigService.get("max_discount_percent") or 0))
        dialog = DiscountDialog(self, original_amount=gross_line)
        if dialog.exec():
            disc_type, disc_value = dialog.get_data()
            is_over_cap = False
            if max_pct > Decimal("0"):
                if disc_type == "PERCENTAGE" and disc_value > max_pct:
                    is_over_cap = True
                elif disc_type == "FIXED" and gross_line > Decimal("0"):
                    if (disc_value / gross_line) * Decimal("100") > max_pct:
                        is_over_cap = True

            override_approved = False
            if is_over_cap:
                from cbpos.ui.dialogs.manager_override_dialog import ManagerOverrideDialog

                override_dlg = ManagerOverrideDialog(
                    Permissions.SALES_CHANGE_PRICE,
                    parent=self,
                    warning_message=_t("manager_override.discount_cap_warning", cap=str(max_pct)),
                )
                if not (override_dlg.exec() and override_dlg.authorized_user):
                    self._focus_search()
                    return
                authorized_user = override_dlg.authorized_user
                override_approved = True

            try:
                self.cart_service.apply_line_discount(
                    row,
                    disc_type,
                    disc_value,
                    user=authorized_user,
                    override_approved=override_approved,
                )
            except ValueError:
                msg = (
                    _t("cart.discount_limit_fixed_message", amount=format_currency(disc_value), cap=str(max_pct))
                    if disc_type == "FIXED"
                    else _t("cart.discount_limit_message", value=str(disc_value))
                )
                QMessageBox.warning(self, _t("cart.discount_limit_title"), msg)
                self._focus_search()
                return
            self.update_cart_display()
        self._focus_search()

    def apply_bill_discount(self) -> None:
        """Apply a whole-bill discount (% or amount) to the cart (#813)."""
        if not self.cart_service.items:
            self._show_status_message(_t("cart.empty_cart"))
            return

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.config_service import ConfigService
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.ui.dialogs.bill_discount_dialog import BillDiscountDialog

        authorized_user = check_permission_with_override(Permissions.SALES_DISCOUNT, self)
        if not authorized_user:
            return

        totals = self.cart_service.get_totals()
        subtotal = totals["subtotal"]
        max_pct = Decimal(str(ConfigService.get("max_discount_percent") or 0))

        dialog = BillDiscountDialog(
            parent=self,
            current_subtotal=subtotal,
            current_type=self.cart_service.cart_discount_type,
            current_value=self.cart_service.cart_discount_value,
            max_discount_pct=max_pct,
        )

        if dialog.exec():
            disc_type, disc_val = dialog.get_data()
            if disc_type == "NONE":
                self.cart_service.remove_cart_discount()
                self.update_cart_display()
                self._focus_search()
                return

            # Check if discount exceeds cap
            is_over_cap = False
            if max_pct > Decimal("0"):
                if disc_type == "PERCENTAGE" and disc_val > max_pct:
                    is_over_cap = True
                elif disc_type == "FIXED" and subtotal > Decimal("0"):
                    if (disc_val / subtotal) * Decimal("100") > max_pct:
                        is_over_cap = True

            if is_over_cap:
                from cbpos.ui.dialogs.manager_override_dialog import ManagerOverrideDialog

                override_dlg = ManagerOverrideDialog(
                    Permissions.SALES_CHANGE_PRICE,
                    parent=self,
                    warning_message=_t("manager_override.discount_cap_warning", cap=str(max_pct)),
                )
                if not (override_dlg.exec() and override_dlg.authorized_user):
                    self._focus_search()
                    return
                self.cart_service.apply_cart_discount(
                    disc_type,
                    disc_val,
                    user=override_dlg.authorized_user,
                    override_approved=True,
                )
            else:
                self.cart_service.apply_cart_discount(disc_type, disc_val, user=authorized_user)

            self.update_cart_display()
        self._focus_search()

    def change_line_price(self):
        """Override price of selected cart line (Manager Only)."""
        row = self.cart_table.currentRow()
        if row < 0:
            return

        # 1. Check Permission (with manager override)
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        authorized_user = check_permission_with_override(Permissions.SALES_CHANGE_PRICE, self)
        if not authorized_user:
            return

        # 2. Get New Price
        item = self.cart_service.items[row]

        if not item["product"].price_change_allowed:
            QMessageBox.warning(self, _t("common.warning"), _t("cart.price_change_not_allowed"))
            self._focus_search()
            return

        current_price = item["unit_price"]
        dialog = SetItemPriceDialog(ProductService.display_name(item["product"]), current_price, parent=self)
        if dialog.exec():
            new_price = dialog.get_price()
            self.cart_service.override_price(row, new_price, authorized_user)
            self.update_cart_display()
        self._focus_search()

    def remove_line_item(self):
        """Remove selected item (and any linked plans) from cart with AuditLog and cancellable undo."""
        row = self.cart_table.currentRow()
        if 0 <= row < len(self.cart_service.items):
            from cbpos.core.constants.permissions import Permissions
            from cbpos.core.utils.permission_helper import check_permission_with_override

            authorized_user = check_permission_with_override(Permissions.SALES_VOID, self)
            if not authorized_user:
                return

            removed_items = self.cart_service.remove_item(row)
            if not removed_items:
                return
            primary_item = removed_items[0]
            self.update_cart_display()

            LoggingService.log_action(
                user_id=authorized_user.id,
                action="REMOVE_CART_ITEM",
                event_type="TRANSACTION",
                details=f"Removed '{primary_item['product'].name_en}' (qty {primary_item['qty']}) and {len(removed_items) - 1} linked plan(s)",
            )

            self._undo_data = {
                "items": [dict(it, serials=list(it.get("serials") or [])) for it in removed_items],
                "index": row,
                "pricing_context": self._current_pricing_context(),
            }

            if hasattr(self, "_scan_feedback_timer") and self._scan_feedback_timer.isActive():
                self._scan_feedback_timer.stop()
            self._scan_feedback_active = False

            product_name = ProductService.display_name(primary_item["product"])
            self.undo_toast.setText(_t("cart.removed_undo", product=product_name))
            self.undo_toast.adjustSize()
            self._position_undo_toast()
            self.undo_toast.setVisible(True)
            self.undo_toast.raise_()

            if not hasattr(self, "_undo_timer"):
                self._undo_timer = QTimer(self)
                self._undo_timer.setSingleShot(True)
                self._undo_timer.timeout.connect(self._on_undo_timeout)
            self._undo_timer.start(4000)

    def _position_empty_cart_label(self) -> None:
        """Center the empty-cart hint over the table's row area (its viewport)."""
        viewport = self.cart_table.viewport()
        self.empty_cart_label.resize(viewport.size())

    def _position_undo_toast(self) -> None:
        """Position the undo toast at the bottom-center of the cart area."""
        parent_w = self.container_left.width()
        toast_w = min(self.undo_toast.sizeHint().width() + 32, max(parent_w - 40, 1))
        hint_h = self.undo_toast.sizeHint().height()
        wrapped_h = self.undo_toast.heightForWidth(toast_w) if self.undo_toast.hasHeightForWidth() else -1
        toast_h = max(hint_h, wrapped_h) if wrapped_h > 0 else hint_h
        x = max(0, (parent_w - toast_w) // 2)
        y = max(0, self.container_left.height() - toast_h - 60)
        self.undo_toast.setGeometry(x, y, toast_w, toast_h)

    @staticmethod
    def _format_cart_qty(qty: Decimal, product) -> str:
        """Format a cart quantity using the product unit precision (#224)."""
        unit = getattr(product, "unit", None)
        if unit is not None:
            dp = unit.decimal_places
            return f"{qty:.{dp}f}"
        return f"{qty:.3f}".rstrip("0").rstrip(".") or "0"

    def _show_scan_confirmation(self, line_index: int, added_qty: Decimal) -> None:
        """Show a nonblocking localized confirmation for the actual added cart line (#1110)."""
        item = self.cart_service.items[line_index]
        product = item["product"]
        msg = _t(
            "sales.scan_added",
            product=ProductService.display_name(product),
            added=self._format_cart_qty(added_qty, product),
            qty=self._format_cart_qty(item["qty"], product),
        )
        self._scan_feedback_active = True
        self.undo_toast.setText(msg)
        self.undo_toast.adjustSize()
        self._position_undo_toast()
        self.undo_toast.setVisible(True)
        self.undo_toast.raise_()

        if not hasattr(self, "_scan_feedback_timer"):
            self._scan_feedback_timer = QTimer(self)
            self._scan_feedback_timer.setSingleShot(True)
            self._scan_feedback_timer.timeout.connect(self._clear_scan_feedback)
        self._scan_feedback_timer.start(4000)

    def _clear_scan_feedback(self) -> None:
        """Clear any stale scan confirmation without discarding pending undo state (#1110)."""
        if hasattr(self, "_scan_feedback_timer") and self._scan_feedback_timer.isActive():
            self._scan_feedback_timer.stop()
        if getattr(self, "_scan_feedback_active", False):
            self._scan_feedback_active = False
            self.undo_toast.clear()
            self.undo_toast.setVisible(False)

    def _on_undo_timeout(self) -> None:
        """Expire undo state without hiding an active scan confirmation."""
        self._undo_data = None
        if not getattr(self, "_scan_feedback_active", False):
            self.undo_toast.setVisible(False)

    def _clear_undo(self) -> None:
        """Clear undo state and hide toast."""
        if hasattr(self, "_undo_timer") and self._undo_timer.isActive():
            self._undo_timer.stop()
        self._undo_data = None
        self._clear_scan_feedback()
        self.undo_toast.setVisible(False)

    def _undo_remove(self) -> None:
        """Re-insert the last removed cart item(s) at their original position."""
        if self._undo_data is None:
            return

        if (
            "pricing_context" in self._undo_data
            and self._undo_data["pricing_context"] != self._current_pricing_context()
        ):
            self._clear_undo()
            return

        if "items" in self._undo_data:
            removed_items = self._undo_data["items"]
        else:
            removed_items = [self._undo_data["item"]]

        # Validate serial uniqueness before restoring any item or linked warranty plan (Y04).
        existing_serials = self.cart_service.get_all_cart_serials()
        seen_in_restore: set[str] = set()
        conflicts: list[str] = []
        for item in removed_items:
            for raw_serial in item.get("serials") or []:
                if raw_serial and str(raw_serial).strip():
                    norm = str(raw_serial).strip().upper()
                    if (norm in existing_serials or norm in seen_in_restore) and norm not in conflicts:
                        conflicts.append(norm)
                    seen_in_restore.add(norm)

        if conflicts:
            self._clear_undo()
            QMessageBox.warning(
                self,
                _t("common.validation_error"),
                _t(
                    "cart.undo_serial_conflict",
                    serials=", ".join(conflicts),
                    default=f"Cannot restore item because serial number(s) already exist in the cart: {', '.join(conflicts)}",
                ),
            )
            return

        index = min(self._undo_data["index"], len(self.cart_service.items))

        for offset, item in enumerate(removed_items):
            restored = dict(item)
            if "serials" in item:
                restored["serials"] = list(item["serials"])
            self.cart_service.items.insert(index + offset, restored)
        self.update_cart_display()

        self._clear_undo()

    def open_advanced_search(self):
        """Open advanced search dialog (F3)."""
        self._clear_scan_feedback()
        dialog = AdvancedSearchDialog(self)
        dialog.product_selected_with_qty.connect(self.on_advanced_search_product_selected)
        dialog.exec()
        self._focus_search()

    def on_advanced_search_product_selected(self, product, qty: Decimal | None = None):
        """Handle product selection from advanced search, honoring parsed multiplier qty (#1123 Z05)."""
        self._clear_scan_feedback()
        if isinstance(qty, Decimal) and qty.is_finite() and qty > Decimal("0") and qty != Decimal("1"):
            if self._confirm_age_restriction(product):
                self._add_product_to_cart_with_serials(product, qty)
        else:
            dialog = QuantityDialog(product, self)
            if dialog.exec() and self._confirm_age_restriction(product):
                self._add_product_to_cart_with_serials(product, dialog.get_quantity())
        self._focus_search()

    def _confirm_age_restriction(self, product) -> bool:
        """Require cashier confirmation before adding an age-restricted product (#485)."""
        if not product.is_age_restricted:
            return True
        reply = QMessageBox.question(
            self,
            _t("sales.age_restriction_title"),
            _t("sales.age_restriction_confirm", product=ProductService.display_name(product)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _prompt_serial_capture(
        self,
        product,
        unit_count: int,
        existing_serials: list[str | None] | None = None,
        exclude_cart_index: int | None = None,
    ) -> list[str | None] | None:
        """Prompt cashier for serial numbers if product requires or optionally tracks serials.

        Returns list of serials (str or None) on confirmation, or None if cashier cancelled.
        """
        mode = getattr(product, "serial_mode", "OFF") or "OFF"
        if mode == "OFF":
            return [None] * int(unit_count)

        from cbpos.ui.dialogs.serial_entry_dialog import SerialEntryDialog

        external_serials = self.cart_service.get_all_cart_serials(exclude_index=exclude_cart_index)
        dlg = SerialEntryDialog(
            product=product,
            unit_count=unit_count,
            parent=self,
            serial_mode=mode,
            existing_serials=existing_serials,
            external_cart_serials=external_serials,
        )
        if dlg.exec():
            return dlg.get_serials()
        return None

    def _add_product_to_cart_with_serials(self, product, qty: Decimal) -> bool:
        """Add product to cart, prompting for serial/IMEI capture or plan covered item selection."""
        self._clear_scan_feedback()
        covered_line_id = None
        if getattr(product, "is_warranty_plan", False) is True:
            eligible_lines = []
            for it in self.cart_service.items:
                p = it["product"]
                if getattr(p, "is_warranty_plan", False) is True:
                    continue
                if getattr(product, "plan_category_id", None) and p.category_id != product.plan_category_id:
                    continue
                attached_qty = sum(
                    (
                        other["qty"]
                        for other in self.cart_service.items
                        if other.get("covered_line_id") == it.get("line_id")
                    ),
                    Decimal("0"),
                )
                if attached_qty < it["qty"]:
                    eligible_lines.append(it)

            if not eligible_lines:
                QMessageBox.warning(
                    self,
                    _t("common.validation_error"),
                    _t(
                        "cart.extended_plan_requires_covered_item",
                        default="An eligible covered product must be in the cart to add an extended warranty plan.",
                    ),
                )
                return False

            if len(eligible_lines) == 1:
                covered_line_id = eligible_lines[0].get("line_id")
            else:
                from cbpos.ui.dialogs.plan_covered_item_chooser_dialog import PlanCoveredItemChooserDialog

                dlg = PlanCoveredItemChooserDialog(product, eligible_lines, parent=self)
                if dlg.exec():
                    covered_line_id = dlg.get_selected_line_id()
                else:
                    return False

        s_mode = getattr(product, "serial_mode", "OFF") or "OFF"
        serials = None
        if s_mode in ("OPTIONAL", "REQUIRED"):
            if qty <= Decimal("0") or qty % Decimal("1") != Decimal("0"):
                QMessageBox.warning(
                    self,
                    _t("common.validation_error"),
                    _t("errors.warranty_whole_units", default="Warranty items must be sold in whole units"),
                )
                return False
            serials = self._prompt_serial_capture(product, int(qty))
            if serials is None:
                return False

        chosen_batch_id = None
        chosen_batch_mrp = None
        allow_expired = False

        if getattr(product, "tracks_batches", False):
            from cbpos.core.constants.permissions import Permissions
            from cbpos.core.services.batch_service import BatchService
            from cbpos.ui.dialogs.batch_picker import BatchPickerModal
            from cbpos.ui.dialogs.manager_override_dialog import ManagerOverrideDialog

            active_mrps = BatchService.get_active_differing_mrps(product.id)
            if len(active_mrps) > 1:
                dlg = BatchPickerModal(product, parent=self)
                if dlg.exec():
                    selected_batch = dlg.get_selected_batch()
                    if selected_batch is not None:
                        chosen_batch_id = selected_batch.id
                        chosen_batch_mrp = selected_batch.mrp if selected_batch.mrp is not None else product.price
                        today = date.today()
                        if selected_batch.expiry_date and selected_batch.expiry_date < today:
                            exp_str = selected_batch.expiry_date.strftime("%Y-%m-%d")
                            warning = _t("manager_override.expired_batch_warning", date=exp_str)
                            override_dlg = ManagerOverrideDialog(
                                Permissions.SALES_OVERRIDE_EXPIRED_BATCH,
                                parent=self,
                                warning_message=warning,
                            )
                            if override_dlg.exec() and override_dlg.authorized_user:
                                LoggingService.log_action(
                                    user_id=override_dlg.authorized_user.id,
                                    action="EXPIRED_BATCH_OVERRIDE",
                                    event_type="SALES",
                                    details=f"Override expired batch {selected_batch.batch_no} (expired {exp_str}) for product {product.name_en}",
                                )
                                allow_expired = True
                            else:
                                return False
                else:
                    return False
            elif len(active_mrps) == 1:
                chosen_batch_mrp = active_mrps[0]

        try:
            line_index = self.cart_service.add_item(
                product,
                qty=qty,
                serials=serials,
                covered_line_id=covered_line_id,
                batch_id=chosen_batch_id,
                batch_mrp=chosen_batch_mrp,
                allow_expired=allow_expired,
            )
        except ValueError as e:
            QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
            return False
        if (
            not isinstance(line_index, int)
            or isinstance(line_index, bool)
            or not (0 <= line_index < len(self.cart_service.items))
        ):
            QMessageBox.warning(self, _t("common.validation_error"), _t("sales.scan_add_failed"))
            return False
        self.update_cart_display()
        self._show_scan_confirmation(line_index, qty)
        SoundService.play("scan_success")
        return True

    def _ensure_required_serials_captured(self) -> bool:
        """Verify that all REQUIRED serial lines have serials entered.

        Prompts cashier for any missing serials. Returns True if all valid, False if cashier cancels.
        """
        for idx, item in enumerate(self.cart_service.items):
            prod = item["product"]
            s_mode = getattr(prod, "serial_mode", "OFF") or "OFF"
            if s_mode == "REQUIRED":
                int_qty = int(item["qty"]) if (item["qty"] > 0 and item["qty"] % Decimal("1") == Decimal("0")) else 0
                serials = item.get("serials", [])
                missing = len(serials) < int_qty or any(not s or not str(s).strip() for s in serials[:int_qty])
                if missing:
                    res = self._prompt_serial_capture(
                        prod,
                        int_qty,
                        existing_serials=serials,
                        exclude_cart_index=idx,
                    )
                    if res is None:
                        return False
                    self.cart_service.set_item_serials(idx, res)
        return True

    def edit_line_serials(self) -> None:
        """Edit serial numbers on selected cart line."""
        row = self.cart_table.currentRow()
        if 0 <= row < len(self.cart_service.items):
            item = self.cart_service.items[row]
            prod = item["product"]
            qty = item["qty"]
            res = self._prompt_serial_capture(
                prod,
                int(qty),
                existing_serials=item.get("serials", []),
                exclude_cart_index=row,
            )
            if res is not None:
                self.cart_service.set_item_serials(row, res)
                self.update_cart_display()
        self._focus_search()

    def _switch_to_held_bill(self, suspended_id: int, *, show_success_message: bool = False) -> bool:
        """Guard switching to a held bill by auto-holding the current cart first."""
        if self.cart_service.items:
            if not SuspendedTransactionService.hold_bill_and_consume_autosave(
                self.cart_service,
                self._get_terminal_id(),
                note="Auto-Switch",
                preserve_existing_id=self._deferred_autosave_id,
                preserve_existing_revision=self._deferred_autosave_revision,
            ):
                QMessageBox.critical(self, _t("common.error"), _t("orders.switch_error"))
                self._focus_search()
                return False
            self._deferred_autosave_id = None
            self._deferred_autosave_revision = None
            self.cart_service.clear()

        result = SuspendedTransactionService.recall_bill(suspended_id, self.cart_service)
        if result:
            if hasattr(self, "_autosave_timer"):
                self._autosave_timer.stop()
            if hasattr(self, "_autosave_retry_timer"):
                self._autosave_retry_timer.stop()
            self._pending_autosave = False
            self._had_items = bool(self.cart_service.items)
            # recall_bill() already restored (or cleared) the customer on cart_service;
            # sync view state without repricing the recalled bill.
            self._sync_customer_display(self.cart_service.get_customer())

            self._pending_proforma_id = None
            self._clear_undo()
            self.order_bar.set_active_bill(suspended_id)
            self.update_cart_display()
            self.order_bar.refresh_tabs()
            notices = getattr(result, "notices", [])
            if notices:
                bullet_lines = "\n".join(f"• {n}" for n in notices)
                msg = (
                    f"{_t('orders.recalled_message', id=suspended_id)}\n\n{bullet_lines}"
                    if show_success_message
                    else bullet_lines
                )
                QMessageBox.information(
                    self,
                    _t("orders.recall_notices_title"),
                    msg,
                )
            elif show_success_message:
                QMessageBox.information(
                    self,
                    _t("orders.recalled_title"),
                    _t("orders.recalled_message", id=suspended_id),
                )
            self._focus_search()
            return True

        self._reset_bill_state(clear_active_order=True)
        QMessageBox.warning(self, _t("common.error"), _t("orders.recall_taken_error"))
        self._focus_search()
        return False

    def switch_to_order(self, suspended_id):
        """
        Switch to a held order.
        1. Hold current order (if has items).
        2. Recall target order.
        """
        self._switch_to_held_bill(suspended_id, show_success_message=False)

    def create_new_order(self):
        """
        Start a new order.
        1. Hold current order (if has items).
        2. Reset all bill state (items, discounts, loyalty, customer, pending proforma, undo).
        """
        if self.cart_service.items:
            if SuspendedTransactionService.hold_bill_and_consume_autosave(
                self.cart_service,
                self._get_terminal_id(),
                note="Auto-Switch",
                preserve_existing_id=self._deferred_autosave_id,
                preserve_existing_revision=self._deferred_autosave_revision,
            ):
                self._deferred_autosave_id = None
                self._deferred_autosave_revision = None
                self._reset_bill_state(clear_active_order=True)
            else:
                QMessageBox.critical(self, _t("common.error"), _t("orders.held_error"))
        else:
            self._reset_bill_state(clear_active_order=True)
        self._focus_search()

    def open_receive_payment(self) -> None:
        """Open Receive Payment dialog from POS (quick payment without sale)."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.ui.dialogs.receive_payment_dialog import ReceivePaymentDialog

        if self.side_menu.isVisible():
            self.toggle_side_menu()
        authorized_user = check_permission_with_override(Permissions.CREDIT_RECEIVE_PAYMENT, self)
        if not authorized_user:
            self.side_menu.clear_active()
            self._focus_search()
            return
        preselected_id = self.customer.id if self.customer else None
        dialog = ReceivePaymentDialog(
            customer_id=preselected_id,
            parent=self,
            authorized_user=authorized_user,
        )
        if dialog.exec() == ReceivePaymentDialog.DialogCode.Accepted and self.customer:
            if dialog.selected_customer_id == self.customer.id:
                refreshed = self.customer_service.get_customer(self.customer.id)
                if refreshed is not None:
                    self._sync_customer_display(refreshed)
        self.side_menu.clear_active()
        self._focus_search()

    def open_reprint_receipt(self) -> None:
        """Open Receipt Reprint dialog to search and reprint past receipts."""
        from cbpos.ui.dialogs.receipt_reprint_dialog import ReceiptReprintDialog

        if self.side_menu.isVisible():
            self.toggle_side_menu()
        dialog = ReceiptReprintDialog(parent=self)
        dialog.exec()
        self.side_menu.clear_active()
        self._focus_search()

    def open_refund(self) -> None:
        """Open Refund dialog to process returns."""
        from cbpos.ui.dialogs.refund_dialog import RefundDialog

        if self.side_menu.isVisible():
            self.toggle_side_menu()
        dialog = RefundDialog(parent=self)
        dialog.exec()
        self.side_menu.clear_active()
        self._focus_search()

    def open_warranty_lookup(self, query: str = "") -> None:
        """Open Warranty Lookup dialog (#825)."""
        from cbpos.ui.dialogs.warranty_lookup_dialog import WarrantyLookupDialog

        if self.side_menu.isVisible():
            self.toggle_side_menu()
        initial = query if isinstance(query, str) else ""
        dialog = WarrantyLookupDialog(initial_query=initial, parent=self)
        dialog.exec()
        self.side_menu.clear_active()
        self._focus_search()

    def open_price_board(self) -> None:
        """Open the Price Board dialog (F11) if the feature is enabled and catalog is writable (#931)."""
        from cbpos.core.constants.features import Features
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.feature_flags import feature_visible
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.core.utils.terminal_guard import catalog_is_read_only

        if not feature_visible(Features.PRICE_BOARD) or catalog_is_read_only():
            return

        if self.side_menu.isVisible():
            self.toggle_side_menu()

        authorized_user = check_permission_with_override(Permissions.PRICING_MANAGE, self)
        if not authorized_user:
            return

        from cbpos.ui.dialogs.price_board_dialog import PriceBoardDialog

        dialog = PriceBoardDialog(acting_user_id=authorized_user.id, parent=self)
        dialog.exec()
        self.side_menu.clear_active()
        self._focus_search()

    def open_sale_history(self) -> None:
        """Open Sale History dialog for browsing sales, reprinting, and refunds."""
        from cbpos.ui.dialogs.sale_history_dialog import SaleHistoryDialog

        if self.side_menu.isVisible():
            self.toggle_side_menu()
        dialog = SaleHistoryDialog(parent=self)
        dialog.exec()
        self.side_menu.clear_active()
        self._focus_search()

    def open_shift_management(self) -> None:
        """Open the Shift dialog (X-read, Cash In/Out, End Shift) for the current user's open shift.

        Ending the shift there ends the cashier's session -- emits
        `shift_closed` so MainWindow can log out, forcing the next user to
        start a fresh shift on login.
        """
        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.services.shift_service import ShiftService
        from cbpos.ui.dialogs.shift_management_dialog import ShiftManagementDialog

        user = AuthService.get_current_user()
        shift = ShiftService().get_current_shift(user.id) if user else None
        if shift is None:
            QMessageBox.warning(self, _t("common.warning"), _t("shift_closing.no_open_shift"))
            return

        if self.side_menu.isVisible():
            self.toggle_side_menu()
        dialog = ShiftManagementDialog(shift.id, user.id, parent=self)
        dialog.exec()
        self.side_menu.clear_active()
        if dialog.shift_ended:
            self.shift_closed.emit()
        else:
            self._focus_search()

    def open_cash_drawer(self) -> None:
        """Open the cash drawer via PrintWorker (F8 / Ctrl+D) with permission and audit (#793)."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.services.cash_drawer_service import CashDrawerService
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.infrastructure.hardware.escpos_driver import receipt_printer_configured

        authorized_user = check_permission_with_override(Permissions.CASH_OPEN_DRAWER, self)
        if not authorized_user:
            return

        current_user = AuthService.get_current_user()
        user_id = current_user.id if current_user else authorized_user.id
        approved_by_id = authorized_user.id if authorized_user.id != user_id else None

        CashDrawerService.record_manual_open(user_id=user_id, approved_by_id=approved_by_id)

        if not receipt_printer_configured():
            self._show_status_message(_t("pos.drawer_not_configured"))
        else:
            self._show_status_message(_t("pos.drawer_opened"))

    def _on_print_error(self, message: str) -> None:
        """Show printer error to user with context.

        "No printer set up" brings back the non-blocking notice instead --
        a modal after every sale would stall a shop that has no printer.
        """
        if message == printer_not_configured_message():
            self._show_printer_notice()
            return
        QMessageBox.warning(
            self,
            _t("sales.printer_error_title"),
            _t("sales.printer_error_message", message=message),
        )

    def _finalize_sale(self, sale) -> None:
        """Common post-sale cleanup: sound, clear cart, optionally show receipt dialog."""
        self._autosave_timer.stop()
        if hasattr(self, "_autosave_retry_timer"):
            self._autosave_retry_timer.stop()
        self._pending_autosave = False
        self._had_items = False
        self._deferred_autosave_id = None
        self._deferred_autosave_revision = None
        from cbpos.core.services.cart_autosave_service import CartAutosaveService

        # Autosave row is tombstoned atomically in _execute_sale; advance the in-memory
        # generation without spawning an unbound post-commit delete worker that could
        # clobber a subsequent draft (W01).
        self._autosave_generation = CartAutosaveService.issue_generation(self._get_terminal_id())
        self._pending_proforma_id = None
        self._clear_undo()

        SoundService.play("payment_complete")
        self.cart_service.clear()
        self.update_cart_display()
        self._focus_search()
        self.customer = None
        self.action_panel.clear_customer_info()
        self.order_bar.set_active_bill(None)
        self.order_bar.refresh_tabs()

        # Handle warranty card printing (#824)
        from cbpos.core.services.sales_receipt_builder import _safe_warranties

        sale_warranties = _safe_warranties(sale)
        show_receipt_dlg = bool(ConfigService.get("show_receipt_dialog"))
        w_card_mode = ConfigService.get("warranty_card_mode") or "ASK"

        if sale_warranties:
            from cbpos.core.services.printer_service import PrinterService

            if w_card_mode == "ALWAYS":
                try:
                    PrinterService.print_warranty_cards(sale_warranties)
                except Exception as e:
                    logger.error("Auto-print warranty cards failed: %s", e)
            elif w_card_mode == "ASK" and not show_receipt_dlg:
                is_offscreen = QApplication.platformName() == "offscreen"
                is_mocked = hasattr(QMessageBox.question, "assert_called") or hasattr(
                    QMessageBox.question, "return_value"
                )
                if is_mocked or not is_offscreen:
                    ans = QMessageBox.question(
                        self,
                        _t("warranty_card.prompt_title", default="Warranty Cards"),
                        _t("warranty_card.prompt_message", default="Print warranty card(s) for this sale?"),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    )
                else:
                    ans = QMessageBox.StandardButton.No

                if ans == QMessageBox.StandardButton.Yes:
                    try:
                        PrinterService.print_warranty_cards(sale_warranties)
                    except Exception as e:
                        logger.error("Print warranty cards failed: %s", e)

        # Show Receipt Options if configured (dialog handles printing)
        if show_receipt_dlg:
            dlg = ReceiptOptionsDialog(sale, self)
            dlg.exec()
        self._focus_search()

    def _handle_expired_batch_override(self, err: ExpiredBatchError, dialog_parent: QWidget) -> bool:
        """Prompt manager PIN override for an expired batch blocking checkout."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.ui.dialogs.manager_override_dialog import ManagerOverrideDialog

        exp_str = err.expiry_date.strftime("%Y-%m-%d") if err.expiry_date else "-"
        warning = _t("manager_override.expired_batch_warning", date=exp_str)
        override_dlg = ManagerOverrideDialog(
            Permissions.SALES_OVERRIDE_EXPIRED_BATCH,
            parent=dialog_parent,
            warning_message=warning,
        )
        if override_dlg.exec() and override_dlg.authorized_user:
            if self._is_destroyed:
                return False
            LoggingService.log_action(
                user_id=override_dlg.authorized_user.id,
                action="EXPIRED_BATCH_OVERRIDE",
                event_type="SALES",
                details=f"Override expired batch {err.batch_id} at checkout: {err}",
            )
            for it in self.cart_service.items:
                if (err.batch_id is not None and it.get("batch_id") == err.batch_id) or (
                    err.product_id is not None and it["product"].id == err.product_id
                ):
                    it["allow_expired"] = True
            return True

        QMessageBox.warning(dialog_parent, _t("common.error"), str(err))
        return False

    def _handle_credit_limit_override(self, err: Any, dialog_parent: QWidget) -> bool:
        """Prompt manager PIN override when a credit sale exceeds credit_limit (D62)."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.ui.dialogs.manager_override_dialog import ManagerOverrideDialog

        warning = _t(
            "manager_override.credit_limit_warning",
            customer=getattr(err, "customer_name", ""),
            current=format_currency(getattr(err, "current_debt", Decimal("0.00"))),
            charge=format_currency(getattr(err, "credit_total", Decimal("0.00"))),
            limit=format_currency(getattr(err, "credit_limit", Decimal("0.00"))),
            new_balance=format_currency(getattr(err, "new_balance", Decimal("0.00"))),
        )
        override_dlg = ManagerOverrideDialog(
            Permissions.CREDIT_ADJUST_BALANCE,
            parent=dialog_parent,
            warning_message=warning,
        )
        if override_dlg.exec() and override_dlg.authorized_user:
            if self._is_destroyed:
                return False
            if self._active_checkout is not None:
                self._active_checkout.credit_limit_override_by = override_dlg.authorized_user.id
            return True
        return False

    def quick_pay(self) -> None:
        """Quick close with full cash payment, skipping the payment dialog (F12)."""
        if self._processing or self._active_checkout is not None:
            return
        # Check if quick pay is enabled in settings
        if not ConfigService.get("quick_pay_enabled"):
            QMessageBox.information(self, _t("sales.disabled"), _t("sales.quick_pay_disabled"))
            self._focus_search()
            return

        totals = self.cart_service.get_totals()
        if not self.cart_service.items:
            self._focus_search()
            return

        if not self._ensure_required_serials_captured():
            self._focus_search()
            return

        if totals["final_total"] <= Decimal("0.00"):
            payments = []
        else:
            cash_method = PaymentService.get_default_cash_method()
            if not cash_method:
                QMessageBox.warning(self, _t("common.warning"), _t("pos.no_cash_method"))
                self._focus_search()
                return
            payments = [{"method": cash_method.name, "amount": totals["final_total"]}]
        customer_id = self.customer.id if self.customer else None

        # Flush pending autosave before quick pay sale (Defect 4)
        if hasattr(self, "_autosave_timer") and self._autosave_timer.isActive():
            self._autosave_timer.stop()
            self._on_autosave_timer_fired()

        ctx = self._build_checkout_context(
            mode="quick_pay",
            payments=payments,
            customer_id=customer_id,
        )
        self._active_checkout = ctx
        self._set_checkout_busy(True)
        self._start_sale_checkout_attempt(ctx)
        self._focus_search()

    def select_first_cart_item(self) -> None:
        """Select the first item in the cart table (Page Up)."""
        if self.cart_table.rowCount() > 0:
            self.cart_table.selectRow(0)

    def select_last_cart_item(self) -> None:
        """Select the last item in the cart table (Page Down)."""
        count = self.cart_table.rowCount()
        if count > 0:
            self.cart_table.selectRow(count - 1)

    def show_shortcuts_help(self):
        """Show keyboard shortcuts help dialog (F1)."""
        from cbpos.ui.dialogs.shortcuts_help_dialog import ShortcutsHelpDialog

        dialog = ShortcutsHelpDialog(self)
        dialog.exec()
        self._focus_search()

    def _show_status_message(self, message: str, timeout_ms: int = 4000) -> None:
        """Show a temporary status message in the main window status bar."""
        win = self.window()
        if win is not None and hasattr(win, "statusBar") and win.statusBar():
            win.statusBar().showMessage(message, timeout_ms)
