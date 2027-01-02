import logging
import weakref
from decimal import Decimal

from PyQt6.QtCore import QDate, Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.customer_credit_service import CustomerCreditService
from cbpos.core.services.customer_service import CustomerService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.formatters import format_currency, format_date, format_datetime, format_number, money_header
from cbpos.i18n import _t, register_language_callback, t_or
from cbpos.ui.components.activation import Activatable
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.components.detail_header import DetailHeader, MetricSpec
from cbpos.ui.constants import BAR_ITEM_SPACING, BAR_MARGIN_H, BAR_MARGIN_V
from cbpos.ui.dialogs.customer_editor import CustomerEditor
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import DANGER, INFO, NEUTRAL, SUCCESS, WARNING, status_color
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.flow_layout import FlowLayout
from cbpos.ui.widgets.page_header import PageHeader
from cbpos.ui.widgets.status_pill_delegate import StatusPillDelegate, set_status_pill
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)

logger = logging.getLogger(__name__)


class CreditBookView(QWidget, Activatable):
    """
    Drill-down Credit Book view.
    Page 0: Full-width customer list with search and debt indicators.
    Page 1: Selected customer's header, actions, ledger, and summary.
    """

    def __init__(self, load_on_init: bool = True) -> None:
        """Build the two-page stack and optionally load the customer list."""
        super().__init__()
        self.setObjectName("CreditBookView")
        self.customer_service = CustomerService()
        self.selected_customer = None
        self._showing_all_dates: bool = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._run_debounced_filter)
        self.init_ui()
        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)
        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            view = self_ref()
            if view is not None:
                view._refresh_theme_icons()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)
        if load_on_init:
            self.load_customers()

    def init_ui(self) -> None:
        """Build the customer list page and the customer detail/ledger page."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.stack = QStackedWidget()
        self.stack.setObjectName("CreditBookStack")
        layout.addWidget(self.stack)

        # ===== PAGE 0: Customer List =====
        self._build_customer_list_page()

        # ===== PAGE 1: Customer Detail / Ledger =====
        self._build_customer_detail_page()

    def _refresh_theme_icons(self) -> None:
        """Refresh Credit Book detail action icons with HiDPI padding on theme changes (#1082)."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        Icons.apply_button_icon(self.btn_receive_payment, Icons.PAY, tokens["ON_PRIMARY"], size=14, gap=8)
        Icons.apply_button_icon(self.btn_print_statement, Icons.PRINT, tokens["ACCENT"], size=14, gap=8)
        Icons.apply_button_icon(self.btn_adjust, Icons.SETTINGS, tokens["ACCENT"], size=14, gap=8)
        Icons.apply_button_icon(self.btn_adjust_points, Icons.POINTS, tokens["WARNING"], size=14, gap=8)
        Icons.apply_button_icon(self.btn_edit_customer, Icons.EDIT, tokens["ACCENT"], size=14, gap=8)
        if hasattr(self, "lbl_phone_icon"):
            self.lbl_phone_icon.setPixmap(Icons.get("fa5s.phone-alt", tokens["TEXT_SECONDARY"]).pixmap(12, 12))
            self.lbl_address_icon.setPixmap(Icons.get("fa5s.map-marker-alt", tokens["TEXT_SECONDARY"]).pixmap(12, 12))
            self.lbl_company_icon.setPixmap(Icons.get("fa5s.building", tokens["TEXT_SECONDARY"]).pixmap(12, 12))
        if hasattr(self, "btn_customer_info"):
            self.btn_customer_info.setIcon(Icons.get(Icons.INFO, tokens["TEXT_SECONDARY"]))

    # ------------------------------------------------------------------
    # Page 0: Customer List
    # ------------------------------------------------------------------

    def _build_customer_list_page(self) -> None:
        page = QWidget()
        page.setObjectName("CreditListPage")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(16, 16, 16, 16)
        page_layout.setSpacing(12)

        self._page_header = PageHeader(Icons.CUSTOMERS)
        page_layout.addWidget(self._page_header)

        # Search & Action toolbar
        toolbar_row = QHBoxLayout()
        toolbar_row.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("CreditSearchInput")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_text_changed)
        toolbar_row.addWidget(self.search_input, 1)

        self.btn_add_customer = QPushButton()
        self.btn_add_customer.setObjectName("CreditAddBtn")
        self.btn_add_customer.setProperty("class", "primary")
        self.btn_add_customer.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_customer.clicked.connect(self.open_add_customer)
        toolbar_row.addWidget(self.btn_add_customer)

        page_layout.addLayout(toolbar_row)

        # Customer table (full width)
        self.customer_table = QTableWidget()
        self.customer_table.setObjectName("CreditCustomerTable")
        self.customer_table.setColumnCount(6)
        configure_table_columns(
            self.customer_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,  # ID (hidden)
                1: QHeaderView.ResizeMode.Stretch,  # Name - needs the room
                2: QHeaderView.ResizeMode.ResizeToContents,  # Phone
                3: QHeaderView.ResizeMode.ResizeToContents,  # Outstanding Debt
                4: QHeaderView.ResizeMode.ResizeToContents,  # Credit Limit
                5: QHeaderView.ResizeMode.ResizeToContents,  # Loyalty Points
            },
        )
        self.customer_table.setColumnHidden(0, True)
        self.customer_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.customer_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.customer_table.setAlternatingRowColors(True)
        self.customer_table.verticalHeader().setVisible(False)
        self.customer_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.customer_table.doubleClicked.connect(self._on_customer_double_click)
        self.empty_customer_state = attach_table_empty_state(self.customer_table, Icons.CUSTOMERS, "common.no_items")
        # Rows open on double-click / Enter / right-click (#593): say so with the cursor.
        self.customer_table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.customer_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customer_table.customContextMenuRequested.connect(self._show_customer_context_menu)
        page_layout.addWidget(self.customer_table, 1)

        open_row = QHBoxLayout()
        self.lbl_open_hint = QLabel()
        self.lbl_open_hint.setObjectName("CreditOpenHint")
        self.lbl_open_hint.setWordWrap(True)
        open_row.addWidget(self.lbl_open_hint, 1)
        self.btn_open_customer_ledger = QPushButton()
        self.btn_open_customer_ledger.setObjectName("BtnOpenCustomerLedger")
        self.btn_open_customer_ledger.clicked.connect(self._open_selected_customer)
        open_row.addWidget(self.btn_open_customer_ledger)
        page_layout.addLayout(open_row)

        # Enter opens the row only while the table has focus: Enter in the
        # search box must not open whichever row happens to be current. A
        # scan's Enter still goes to the scanner first (#548).
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self.customer_table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self._open_selected_customer)

        # Summary footer
        footer = QFrame()
        footer.setObjectName("CreditListFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(BAR_MARGIN_H, BAR_MARGIN_V, BAR_MARGIN_H, BAR_MARGIN_V)
        self.lbl_total_customers = QLabel()
        self.lbl_total_customers.setObjectName("CreditFooterLabel")
        self.lbl_total_outstanding = QLabel()
        self.lbl_total_outstanding.setObjectName("CreditFooterDebt")
        footer_layout.addWidget(self.lbl_total_customers)
        footer_layout.addStretch()
        footer_layout.addWidget(self.lbl_total_outstanding)
        page_layout.addWidget(footer)

        self.stack.addWidget(page)

    # ------------------------------------------------------------------
    # Page 1: Customer Detail / Ledger
    # ------------------------------------------------------------------

    def _build_customer_detail_page(self) -> None:
        page = QWidget()
        page.setObjectName("CreditDetailPage")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(16, 14, 16, 14)
        page_layout.setSpacing(10)

        # 1. Shared DetailHeader (Back + Badge + Primary Action + Identity + Meta + 5 KPIs)
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        self.detail_header = DetailHeader()
        self.detail_header.back_clicked.connect(self._go_back)
        self.btn_back = self.detail_header._back_btn
        self.lbl_view_badge = self.detail_header._badge_label
        self.lbl_cust_name = self.detail_header._title_label

        # Primary action only inside DetailHeader.nav_row (D58 / #1086)
        self.btn_receive_payment = QPushButton()
        self.btn_receive_payment.setObjectName("CreditPayBtn")
        self.btn_receive_payment.setProperty("class", "primary")
        self.btn_receive_payment.clicked.connect(self.receive_payment)
        self.detail_header.add_action(self.btn_receive_payment)

        # Inline customer info icon (hover tooltip + click popover; keeps header compact)
        self.btn_customer_info = QToolButton()
        self.btn_customer_info.setObjectName("CreditInfoBtn")
        self.btn_customer_info.setFixedSize(26, 26)
        self.btn_customer_info.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_customer_info.setAutoRaise(True)
        self.btn_customer_info.clicked.connect(self._toggle_customer_info_popover)
        self.detail_header.add_title_accessory(self.btn_customer_info)

        # Popover card holding customer contact metadata (preserves MetaContainer contract)
        self._info_popover = QFrame(self, Qt.WindowType.Popup)
        self._info_popover.setObjectName("CustomerInfoPopover")
        pop_layout = QVBoxLayout(self._info_popover)
        pop_layout.setContentsMargins(14, 12, 14, 12)
        pop_layout.setSpacing(8)

        # Phone
        self.item_phone = QWidget()
        self.item_phone.setObjectName("MetaContainer")
        phone_layout = QHBoxLayout(self.item_phone)
        phone_layout.setContentsMargins(0, 0, 0, 0)
        phone_layout.setSpacing(8)
        self.lbl_phone_icon = QLabel()
        self.lbl_phone_icon.setPixmap(Icons.get("fa5s.phone-alt", tokens["TEXT_SECONDARY"]).pixmap(12, 12))
        self.lbl_cust_phone = QLabel("")
        self.lbl_cust_phone.setObjectName("CreditCustPhone")
        phone_layout.addWidget(self.lbl_phone_icon)
        phone_layout.addWidget(self.lbl_cust_phone)
        pop_layout.addWidget(self.item_phone)

        # Address
        self.item_address = QWidget()
        self.item_address.setObjectName("MetaContainer")
        addr_layout = QHBoxLayout(self.item_address)
        addr_layout.setContentsMargins(0, 0, 0, 0)
        addr_layout.setSpacing(8)
        self.lbl_address_icon = QLabel()
        self.lbl_address_icon.setPixmap(Icons.get("fa5s.map-marker-alt", tokens["TEXT_SECONDARY"]).pixmap(12, 12))
        self.lbl_cust_address = QLabel("")
        self.lbl_cust_address.setObjectName("CreditCustAddress")
        self.lbl_cust_address.setWordWrap(True)
        addr_layout.addWidget(self.lbl_address_icon)
        addr_layout.addWidget(self.lbl_cust_address, 1)
        pop_layout.addWidget(self.item_address)

        # Company / Tier
        self.item_company = QWidget()
        self.item_company.setObjectName("MetaContainer")
        comp_layout = QHBoxLayout(self.item_company)
        comp_layout.setContentsMargins(0, 0, 0, 0)
        comp_layout.setSpacing(8)
        self.lbl_company_icon = QLabel()
        self.lbl_company_icon.setPixmap(Icons.get("fa5s.building", tokens["TEXT_SECONDARY"]).pixmap(12, 12))
        self.lbl_cust_tier = QLabel("")
        self.lbl_cust_tier.setObjectName("CreditCustTier")
        self.lbl_cust_tier.setWordWrap(True)
        comp_layout.addWidget(self.lbl_company_icon)
        comp_layout.addWidget(self.lbl_cust_tier, 1)
        pop_layout.addWidget(self.item_company)

        # 5 KPI metric cards inside DetailHeader (full-width equal grid)
        self.detail_header.set_metrics(
            [
                MetricSpec("debt", "", "", "neutral"),
                MetricSpec("available", "", "", "neutral"),
                MetricSpec("limit", "", "", "neutral"),
                MetricSpec("points", "", "", "neutral"),
                MetricSpec("last_payment", "", "", "neutral"),
            ]
        )
        self.lbl_kpi_debt_title, self.lbl_debt = self.detail_header._metric_widgets["debt"]
        self.lbl_kpi_avail_title, self.lbl_available = self.detail_header._metric_widgets["available"]
        self.lbl_kpi_limit_title, self.lbl_limit = self.detail_header._metric_widgets["limit"]
        self.lbl_kpi_points_title, self.lbl_points = self.detail_header._metric_widgets["points"]
        self.lbl_kpi_last_title, self.lbl_last_payment = self.detail_header._metric_widgets["last_payment"]
        self.chip_points = self.lbl_points.parentWidget()

        page_layout.addWidget(self.detail_header)

        # F1 Shortcut for Receive Payment
        self.f1_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F1), self)
        self.f1_shortcut.activated.connect(self._on_f1_shortcut)

        # 2. Unified responsive Ledger Toolbar (Date Filters + Secondary Actions in one shelf)
        filter_bar = QFrame()
        filter_bar.setObjectName("CreditFilterBar")
        toolbar_flow = FlowLayout(spacing=BAR_ITEM_SPACING)
        toolbar_flow.setContentsMargins(12, 8, 12, 8)
        filter_bar.setLayout(toolbar_flow)
        self._detail_action_layout = toolbar_flow

        date_group = QWidget()
        date_group.setObjectName("CreditToolbarGroup")
        date_layout = QHBoxLayout(date_group)
        date_layout.setContentsMargins(0, 0, 0, 0)
        date_layout.setSpacing(8)

        self.lbl_from = QLabel()
        self.lbl_from.setObjectName("CreditFilterLabel")
        date_layout.addWidget(self.lbl_from)

        self.date_from = QDateEdit()
        self.date_from.setObjectName("CreditDateEdit")
        self.date_from.setCalendarPopup(True)
        self.date_from.setDate(QDate.currentDate().addMonths(-1))
        self.date_from.dateChanged.connect(self._on_date_picker_changed)
        date_layout.addWidget(self.date_from)

        self.lbl_to = QLabel()
        self.lbl_to.setObjectName("CreditFilterLabel")
        date_layout.addWidget(self.lbl_to)

        self.date_to = QDateEdit()
        self.date_to.setObjectName("CreditDateEdit")
        self.date_to.setCalendarPopup(True)
        self.date_to.setDate(QDate.currentDate())
        self.date_to.dateChanged.connect(self._on_date_picker_changed)
        date_layout.addWidget(self.date_to)

        date_layout.addSpacing(4)

        self.btn_preset_30d = QPushButton()
        self.btn_preset_30d.setObjectName("CreditPresetBtn30d")
        self.btn_preset_30d.setProperty("presetActive", True)
        self.btn_preset_30d.clicked.connect(lambda: self.set_date_preset("30d"))
        date_layout.addWidget(self.btn_preset_30d)

        self.btn_preset_month = QPushButton()
        self.btn_preset_month.setObjectName("CreditPresetBtnMonth")
        self.btn_preset_month.setProperty("presetActive", False)
        self.btn_preset_month.clicked.connect(lambda: self.set_date_preset("month"))
        date_layout.addWidget(self.btn_preset_month)

        self.btn_all_dates = QPushButton()
        self.btn_all_dates.setObjectName("CreditAllDatesBtn")
        self.btn_all_dates.setProperty("presetActive", False)
        self.btn_all_dates.clicked.connect(self.show_all_dates)
        date_layout.addWidget(self.btn_all_dates)

        toolbar_flow.addWidget(date_group)

        action_group = QWidget()
        action_group.setObjectName("CreditToolbarGroup")
        action_layout = QHBoxLayout(action_group)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(6)

        self.btn_print_statement = QPushButton()
        self.btn_print_statement.setObjectName("CreditPrintBtn")
        self.btn_print_statement.clicked.connect(self.print_statement)
        action_layout.addWidget(self.btn_print_statement)

        self.btn_adjust = QPushButton()
        self.btn_adjust.setObjectName("CreditAdjustBtn")
        self.btn_adjust.clicked.connect(self.adjust_balance)
        action_layout.addWidget(self.btn_adjust)

        self.btn_adjust_points = QPushButton()
        self.btn_adjust_points.setObjectName("CreditAdjustPointsBtn")
        self.btn_adjust_points.clicked.connect(self.adjust_loyalty_points)
        action_layout.addWidget(self.btn_adjust_points)

        self.btn_edit_customer = QPushButton()
        self.btn_edit_customer.setObjectName("CreditEditBtn")
        self.btn_edit_customer.clicked.connect(self.edit_customer)
        action_layout.addWidget(self.btn_edit_customer)

        toolbar_flow.addWidget(action_group)
        self._refresh_theme_icons()

        page_layout.addWidget(filter_bar)

        # 5. Range-mismatch hint (#284)
        self.credit_range_hint = QFrame()
        self.credit_range_hint.setObjectName("CreditRangeHint")
        hint_layout = QHBoxLayout(self.credit_range_hint)
        hint_layout.setContentsMargins(12, 8, 12, 8)
        hint_layout.setSpacing(10)

        self.lbl_hint_icon = QLabel()
        self.lbl_hint_icon.setObjectName("CreditRangeHintIcon")
        self.lbl_hint_icon.setPixmap(Icons.get(Icons.WARNING, tokens["WARNING"]).pixmap(16, 16))
        hint_layout.addWidget(self.lbl_hint_icon)

        self.lbl_credit_range_hint = QLabel()
        self.lbl_credit_range_hint.setObjectName("CreditRangeHintLabel")
        self.lbl_credit_range_hint.setWordWrap(True)
        hint_layout.addWidget(self.lbl_credit_range_hint, 1)

        self.btn_credit_range_hint_show_all = QPushButton()
        self.btn_credit_range_hint_show_all.setObjectName("CreditRangeHintBtn")
        self.btn_credit_range_hint_show_all.clicked.connect(self.show_all_dates)
        hint_layout.addWidget(self.btn_credit_range_hint_show_all)

        self.credit_range_hint.setVisible(False)
        page_layout.addWidget(self.credit_range_hint)

        # 6. Ledger Table (full width)
        self.ledger_table = QTableWidget()
        self.ledger_table.setObjectName("CreditLedgerTable")
        self.ledger_table.setColumnCount(6)
        configure_table_columns(
            self.ledger_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.Stretch,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
            },
            minimum_section_size=105,
        )
        self.ledger_table.setItemDelegateForColumn(1, StatusPillDelegate(self.ledger_table))
        self.empty_ledger_state = attach_table_empty_state(self.ledger_table, Icons.CREDIT_BOOK, "common.no_items")
        self.ledger_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.ledger_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.ledger_table.setAlternatingRowColors(True)
        self.ledger_table.verticalHeader().setVisible(False)
        self.ledger_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        page_layout.addWidget(self.ledger_table, 1)

        # 7. Footer Summary (hidden when ledger is empty so no dead blank box shows)
        footer = QFrame()
        footer.setObjectName("CreditLedgerFooter")
        self.ledger_footer = footer
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(12, 8, 12, 8)
        footer_layout.setSpacing(16)
        self.lbl_total_sales = QLabel()
        self.lbl_total_sales.setObjectName("CreditLedgerDebit")
        self.lbl_total_payments = QLabel()
        self.lbl_total_payments.setObjectName("CreditLedgerCredit")
        self.lbl_closing = QLabel()
        self.lbl_closing.setObjectName("CreditLedgerClosing")
        footer_layout.addWidget(self.lbl_total_sales)
        footer_layout.addWidget(self.lbl_total_payments)
        footer_layout.addStretch()
        footer_layout.addWidget(self.lbl_closing)
        footer.setVisible(False)
        page_layout.addWidget(footer)

        self.stack.addWidget(page)

    # ------------------------------------------------------------------
    # Retranslation
    # ------------------------------------------------------------------

    def retranslate_ui(self) -> None:
        """Update all translatable strings."""
        self._page_header.set_title(_t("credit_book.title"))
        self._page_header.set_subtitle(_t("credit_book.subtitle"))
        self.btn_add_customer.setText(_t("credit_book.btn_add_customer"))
        self.btn_open_customer_ledger.setText(_t("credit_book.btn_open_customer_ledger"))
        self.lbl_open_hint.setText(_t("credit_book.row_open_hint"))
        self.btn_open_customer_ledger.setToolTip(_t("credit_book.row_open_hint"))
        self.search_input.setPlaceholderText(_t("credit_book.search_placeholder"))
        self.customer_table.setHorizontalHeaderLabels(
            [
                _t("credit_book.customer_header_id"),
                _t("credit_book.customer_header_name"),
                _t("credit_book.customer_header_phone"),
                money_header(_t("credit_book.customer_header_debt")),
                money_header(_t("credit_book.customer_header_limit")),
                _t("credit_book.customer_header_points"),
            ]
        )
        align_numeric_headers(self.customer_table, (3, 4, 5))  # Debt, Limit, Points

        self.detail_header.set_back_text(_t("credit_book.btn_back").replace("<", "").strip())
        self.detail_header.set_badge(t_or("credit_book.view_badge", "CUSTOMER CREDIT LEDGER"))
        self.btn_receive_payment.setText(_t("credit_book.btn_receive_payment") + " (F1)")
        self.btn_print_statement.setText(_t("credit_book.btn_print_statement"))
        self.btn_adjust.setText(_t("credit_book.btn_adjust_balance"))
        self.btn_adjust_points.setText(_t("credit_book.btn_adjust_points"))
        self.btn_edit_customer.setText(_t("credit_book.btn_edit_customer"))
        self.lbl_from.setText(_t("credit_book.from"))
        self.lbl_to.setText(_t("credit_book.to"))
        self.btn_preset_30d.setText(t_or("credit_book.preset_30d", "Last 30 Days"))
        self.btn_preset_month.setText(t_or("credit_book.preset_month", "This Month"))
        self.btn_all_dates.setText(_t("credit_book.all"))
        self.btn_credit_range_hint_show_all.setText(_t("credit_book.all"))

        self.lbl_kpi_debt_title.setText(t_or("credit_book.kpi_debt", "OUTSTANDING DEBT"))
        self.lbl_kpi_avail_title.setText(t_or("credit_book.kpi_available", "AVAILABLE CREDIT"))
        self.lbl_kpi_limit_title.setText(t_or("credit_book.kpi_limit", "CREDIT LIMIT"))
        self.lbl_kpi_points_title.setText(t_or("credit_book.kpi_points", "LOYALTY POINTS"))
        self.lbl_kpi_last_title.setText(t_or("credit_book.kpi_last_payment", "LAST PAYMENT"))

        self.ledger_table.setHorizontalHeaderLabels(
            [
                _t("credit_book.ledger_header_date"),
                _t("credit_book.ledger_header_type"),
                _t("credit_book.ledger_header_doc"),
                money_header(_t("credit_book.ledger_header_debit")),
                money_header(_t("credit_book.ledger_header_credit")),
                money_header(_t("credit_book.ledger_header_balance")),
            ]
        )
        align_numeric_headers(self.ledger_table, (3, 4, 5))  # Debit, Credit, Balance
        doc_hdr = self.ledger_table.horizontalHeaderItem(2)
        if doc_hdr is not None:
            doc_hdr.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if hasattr(self, "_detail_action_layout"):
            self._detail_action_layout.invalidate()

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------

    def _on_customer_double_click(self, index) -> None:
        """Drill into the selected customer's ledger."""
        self._open_customer_row(index.row())

    def _open_selected_customer(self) -> None:
        """Drill into the currently selected customer's ledger (button/Enter key)."""
        self._open_customer_row(self.customer_table.currentRow())

    def _open_customer_row(self, row: int) -> None:
        """Drill into the ledger for the given table row."""
        customer = self._load_customer_row(row)
        if customer:
            self.update_header(customer)
            self.set_date_preset("30d")
            self.stack.setCurrentIndex(1)
            self.ledger_table.setFocus()

    def _toggle_customer_info_popover(self) -> None:
        """Toggle the contact-details popover below the inline info icon."""
        if self._info_popover.isVisible():
            self._info_popover.hide()
            return
        self._info_popover.adjustSize()
        pos = self.btn_customer_info.mapToGlobal(self.btn_customer_info.rect().bottomLeft())
        self._info_popover.move(pos.x(), pos.y() + 4)
        self._info_popover.show()

    def _on_f1_shortcut(self) -> None:
        """Handle F1 key shortcut to receive payment on detail page."""
        if self.stack.currentIndex() == 1 and self.btn_receive_payment.isEnabled():
            self.receive_payment()

    def _load_customer_row(self, row: int):
        """Make the customer on ``row`` the selected customer and return it (None for no/empty row)."""
        if row < 0:
            return None
        customer_id_item = self.customer_table.item(row, 0)
        if not customer_id_item or not customer_id_item.text().isdigit():
            return None
        customer = self.customer_service.get_customer(int(customer_id_item.text()))
        if customer:
            self.selected_customer = customer
        return customer

    def _show_customer_context_menu(self, pos) -> None:
        """Right-click menu for the customer under the cursor (#593).

        The row under the cursor is selected and loaded *before* any action
        runs, so Receive Payment / Edit act on the customer that was clicked,
        never on one opened earlier.
        """
        index = self.customer_table.indexAt(pos)
        if not index.isValid():
            return
        self.customer_table.setCurrentCell(index.row(), 1)
        customer = self._load_customer_row(index.row())
        if not customer:
            return

        menu = build_menu(
            [
                MenuAction(
                    label=_t("credit_book.btn_open_customer_ledger"),
                    icon=Icons.CREDIT_BOOK,
                    callback=self._open_selected_customer,
                ),
                MenuAction(
                    label=_t("credit_book.btn_receive_payment"),
                    icon=Icons.PAY,
                    enabled=(customer.current_debt or 0) > 0,
                    callback=self.receive_payment,
                ),
                MenuAction(
                    label=_t("credit_book.btn_edit_customer"),
                    icon=Icons.EDIT,
                    callback=self.edit_customer,
                ),
                MenuAction(
                    label=_t("credit_book.btn_adjust_points"),
                    icon=Icons.POINTS,
                    visible=bool(ConfigService.get("enable_loyalty")),
                    callback=lambda: self.adjust_loyalty_points(customer),
                ),
            ],
            parent=self,
        )
        menu.exec(self.customer_table.viewport().mapToGlobal(pos))

    def _go_back(self) -> None:
        """Return to the customer list and forget the opened customer (#593)."""
        self.selected_customer = None
        self.stack.setCurrentIndex(0)
        self._refresh_customer_list()

    def _refresh_customer_list(self) -> None:
        """Reload the list, keeping the search filter and the current row's customer selected."""
        current = self.customer_table.item(self.customer_table.currentRow(), 0)
        current_id = current.text() if current else None
        self.filter_customers(self.search_input.text())
        if current_id is None:
            return
        for row in range(self.customer_table.rowCount()):
            item = self.customer_table.item(row, 0)
            if item and item.text() == current_id:
                self.customer_table.setCurrentCell(row, 1)
                break

    # ========== Customer List Methods ==========

    def load_customers(self) -> None:
        """Load active customers plus inactive accounts with outstanding debt for collection."""
        customers = self.customer_service.get_all_customers(include_inactive_with_debt=True)
        self.populate_customer_table(customers)

    def _on_search_text_changed(self, text: str) -> None:
        """Reload immediately when cleared; debounce non-empty typing queries."""
        if not text:
            self._search_timer.stop()
            self.filter_customers("")
            return
        self._search_timer.start()

    def _run_debounced_filter(self) -> None:
        """Execute customer search after typing pauses."""
        self.filter_customers(self.search_input.text())

    def filter_customers(self, text: str) -> None:
        """Filter customers by search text, keeping inactive debtors visible."""
        if not text:
            self.load_customers()
            return
        customers = self.customer_service.search_customers(text, include_inactive_with_debt=True)
        self.populate_customer_table(customers)

    def populate_customer_table(self, customers: list) -> None:
        """Populate the customer table with color-coded debt status."""
        with batch_table_update(self.customer_table):
            self.customer_table.setRowCount(0)

            if not customers:
                self.customer_table.insertRow(0)
                empty_item = QTableWidgetItem(_t("credit_book.no_customers_found"))
                empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                empty_item.setForeground(status_color(NEUTRAL))
                empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.customer_table.setItem(0, 0, empty_item)
                self.customer_table.setSpan(0, 0, 1, self.customer_table.columnCount())
                self.lbl_total_customers.setText(_t("credit_book.customer_count", count=0))
                self.lbl_total_outstanding.setText(
                    _t("credit_book.total_outstanding", amount=format_currency(Decimal("0.00")))
                )
                return

            total_outstanding = Decimal("0.00")
            TableItem = QTableWidgetItem
            fmt_num = format_number
            align_right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            set_item = self.customer_table.setItem
            insert_row = self.customer_table.insertRow
            dang_color = status_color(DANGER)
            warn_color = status_color(WARNING)
            succ_color = status_color(SUCCESS)
            hint_text = _t("credit_book.row_open_hint")
            ratio_90 = Decimal("0.9")
            ratio_50 = Decimal("0.5")

            for customer in customers:
                row = self.customer_table.rowCount()
                insert_row(row)

                set_item(row, 0, TableItem(str(customer.id)))
                display_name = customer.name
                if not getattr(customer, "is_active", True):
                    display_name = f"{display_name}{_t('common.inactive_suffix')}"
                name_item = TableItem(display_name)
                name_item.setToolTip(hint_text)
                set_item(row, 1, name_item)
                set_item(row, 2, TableItem(customer.phone or ""))

                # Debt with color coding
                curr_d = customer.current_debt or Decimal("0.00")
                if curr_d < 0:
                    debt_item = TableItem(_t("credit.store_credit", amount=format_currency(abs(curr_d))))
                    debt_item.setForeground(succ_color)
                else:
                    debt_item = TableItem(fmt_num(customer.current_debt, 2))
                    if customer.credit_limit > 0:
                        ratio = customer.current_debt / customer.credit_limit
                        if ratio >= ratio_90:
                            debt_item.setForeground(dang_color)
                        elif ratio >= ratio_50:
                            debt_item.setForeground(warn_color)
                        elif customer.current_debt == 0:
                            debt_item.setForeground(succ_color)
                    elif customer.current_debt > 0:
                        debt_item.setForeground(dang_color)
                debt_item.setTextAlignment(align_right)

                limit_item = TableItem(fmt_num(customer.credit_limit, 2))
                limit_item.setTextAlignment(align_right)

                points_item = TableItem(fmt_num(customer.loyalty_points or 0, 0))
                points_item.setTextAlignment(align_right)

                set_item(row, 3, debt_item)
                set_item(row, 4, limit_item)
                set_item(row, 5, points_item)

                total_outstanding += customer.current_debt

        # Update footer
        count = len(customers)
        self.lbl_total_customers.setText(_t("credit_book.customer_count", count=count))
        self.lbl_total_outstanding.setText(
            _t("credit_book.total_outstanding", amount=format_currency(total_outstanding))
        )

    def update_header(self, customer) -> None:
        """Update the DetailHeader identity, metadata, and semantic KPI metrics."""
        title = customer.name
        if not getattr(customer, "is_active", True):
            title = f"{title}{_t('common.inactive_suffix')}"
        self.detail_header.set_title(title)
        cid = getattr(customer, "id", None)
        self.detail_header.set_subtitle(f"#CUST-{cid:04d}" if isinstance(cid, int) else f"#{cid or ''}")

        phone = getattr(customer, "phone", None)
        if phone:
            self.lbl_cust_phone.setText(str(phone))
            self.lbl_phone_icon.setVisible(True)
            self.item_phone.setVisible(True)
        else:
            self.lbl_cust_phone.setText(_t("credit_book.no_phone"))
            self.lbl_phone_icon.setVisible(False)
            self.item_phone.setVisible(True)

        address = getattr(customer, "address", None)
        if address:
            self.lbl_cust_address.setText(str(address))
            self.item_address.setVisible(True)
        else:
            self.lbl_cust_address.setText("")
            self.item_address.setVisible(False)

        company = getattr(customer, "company_name", None)
        if company:
            self.lbl_cust_tier.setText(str(company))
            self.item_company.setVisible(True)
        else:
            self.lbl_cust_tier.setText("")
            self.item_company.setVisible(False)

        # Hover tooltip with customer contact details (keeps DetailHeader compact)
        tooltip_lines = [self.lbl_cust_phone.text()]
        if address:
            tooltip_lines.append(str(address))
        if company:
            tooltip_lines.append(str(company))
        self.btn_customer_info.setToolTip("\n".join(line for line in tooltip_lines if line))

        summary = CustomerCreditService.get_customer_summary(customer.id) if cid else None
        if summary:
            curr_debt = summary["current_debt"]
            available = summary["available"]
            limit = summary["credit_limit"]
            last_payment_text = (
                format_date(summary["last_payment_date"])
                if summary.get("last_payment_date")
                else _t("credit_book.none")
            )
        else:
            curr_debt = getattr(customer, "current_debt", Decimal("0.00")) or Decimal("0.00")
            limit = getattr(customer, "credit_limit", Decimal("0.00")) or Decimal("0.00")
            available = max(Decimal("0.00"), limit - curr_debt)
            last_payment_text = _t("credit_book.none")

        if curr_debt < 0:
            debt_text = _t("credit.store_credit", amount=format_currency(abs(curr_debt)))
            debt_meaning = "success"
        elif curr_debt > 0:
            debt_text = format_currency(curr_debt)
            debt_meaning = "danger"
        else:
            debt_text = format_currency(curr_debt)
            debt_meaning = "neutral"

        avail_meaning = "success" if available > 0 else "neutral"
        self.detail_header.update_metric("debt", debt_text, meaning=debt_meaning)
        self.detail_header.update_metric("available", format_currency(available), meaning=avail_meaning)
        self.detail_header.update_metric("limit", format_currency(limit), meaning="neutral")
        self.detail_header.update_metric("last_payment", last_payment_text, meaning="neutral")

        if ConfigService.get("enable_loyalty"):
            self.chip_points.setVisible(True)
            self.detail_header.update_metric(
                "points",
                str(getattr(customer, "loyalty_points", 0) or 0),
                meaning="neutral",
            )
            self.btn_adjust_points.setVisible(True)
        else:
            self.chip_points.setVisible(False)
            self.btn_adjust_points.setVisible(False)
        if hasattr(self, "_detail_action_layout"):
            self._detail_action_layout.invalidate()

    # ========== Ledger Methods ==========

    def set_date_preset(self, preset: str) -> None:
        """Set date filter preset ('30d', 'month', or 'all')."""
        if not self.selected_customer:
            return

        if preset == "all":
            self.show_all_dates()
            return

        self._showing_all_dates = False
        self._update_preset_buttons(preset)

        today = QDate.currentDate()
        self.date_from.blockSignals(True)
        self.date_to.blockSignals(True)
        if preset == "30d":
            self.date_from.setDate(today.addDays(-29))
            self.date_to.setDate(today)
        elif preset == "month":
            self.date_from.setDate(QDate(today.year(), today.month(), 1))
            self.date_to.setDate(today)
        self.date_from.blockSignals(False)
        self.date_to.blockSignals(False)

        self.reload_ledger()

    def _on_date_picker_changed(self) -> None:
        """Called when user manually edits either date picker."""
        self._showing_all_dates = False
        self._update_preset_buttons(None)
        self.reload_ledger()

    def _update_preset_buttons(self, active_preset: str | None) -> None:
        """Update visual active state on preset buttons."""
        buttons = [
            ("30d", self.btn_preset_30d),
            ("month", self.btn_preset_month),
            ("all", self.btn_all_dates),
        ]
        for name, btn in buttons:
            is_active = name == active_preset
            btn.setProperty("presetActive", is_active)
            refresh_style(btn)

    def reload_ledger(self) -> None:
        """Reload ledger entries based on selected customer and date filters."""
        if not self.selected_customer:
            return

        if self._showing_all_dates:
            self.show_all_dates()
            return

        date_from, date_to = range_for(
            self.date_from.date().toPyDate(),
            self.date_to.date().toPyDate(),
        )

        entries = CustomerCreditService.get_ledger(
            self.selected_customer.id,
            date_from=date_from,
            date_to=date_to,
        )
        self.populate_ledger(entries)

    def show_all_dates(self) -> None:
        """Show all ledger entries (no date filter)."""
        if not self.selected_customer:
            return

        self._showing_all_dates = True
        self._update_preset_buttons("all")

        entries = CustomerCreditService.get_ledger(self.selected_customer.id)

        # If entries exist, sync the date pickers without re-triggering reload
        if entries:
            timestamps = [e.timestamp for e in entries if e.timestamp]
            if timestamps:
                earliest = min(timestamps)
                latest = max(timestamps)
                self.date_from.blockSignals(True)
                self.date_to.blockSignals(True)
                self.date_from.setDate(QDate(earliest.year, earliest.month, earliest.day))
                self.date_to.setDate(QDate(latest.year, latest.month, latest.day))
                self.date_from.blockSignals(False)
                self.date_to.blockSignals(False)

        self.populate_ledger(entries)

    def populate_ledger(self, entries: list) -> None:
        """Populate the ledger table with entries."""
        self.ledger_table.setRowCount(0)

        total_debit = Decimal("0.00")
        total_credit = Decimal("0.00")
        closing_balance = Decimal("0.00")

        if not entries:
            self.ledger_table.setRowCount(1)
            has_any = (
                not self._showing_all_dates
                and bool(self.selected_customer)
                and len(CustomerCreditService.get_ledger(self.selected_customer.id)) > 0
            )
            msg = _t("credit_book.ledger_empty_range") if has_any else _t("credit_book.ledger_no_history")
            empty_item = QTableWidgetItem(msg)
            empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_item.setForeground(status_color(NEUTRAL))
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.ledger_table.setItem(0, 0, empty_item)
            self.ledger_table.setSpan(0, 0, 1, self.ledger_table.columnCount())
            self.ledger_table.setRowHeight(0, 60)

            # Update footer (hide dead empty card when there are no ledger rows)
            self.lbl_total_sales.setText(_t("credit_book.sales_label") + " " + format_currency(total_debit))
            self.lbl_total_payments.setText(_t("credit_book.payments_label") + " " + format_currency(total_credit))
            self.lbl_closing.setText(_t("credit_book.closing_label") + " " + format_currency(closing_balance))
            self.ledger_footer.setVisible(False)
            self._update_credit_range_hint(closing_balance)
            return

        # Populate table
        with batch_table_update(self.ledger_table):
            TableItem = QTableWidgetItem
            fmt_num = format_number
            fmt_dt = format_datetime
            num_align = NUMERIC_ALIGNMENT
            set_pill = set_status_pill
            dang_color = status_color(DANGER)
            succ_color = status_color(SUCCESS)
            set_item = self.ledger_table.setItem
            insert_row = self.ledger_table.insertRow

            for entry in entries:
                row = self.ledger_table.rowCount()
                insert_row(row)

                # Date
                date_str = fmt_dt(entry.timestamp) if entry.timestamp else ""
                set_item(row, 0, TableItem(date_str))

                # Type
                type_item = TableItem(entry.entry_type)
                type_upper = (entry.entry_type or "").upper()
                if type_upper == "PAYMENT":
                    meaning = SUCCESS
                elif type_upper == "SALE":
                    meaning = WARNING
                elif type_upper == "ADJUSTMENT":
                    meaning = INFO
                elif type_upper == "OPENING":
                    meaning = NEUTRAL
                else:
                    meaning = NEUTRAL
                set_pill(type_item, entry.entry_type, meaning)
                set_item(row, 1, type_item)

                # Doc #
                set_item(row, 2, TableItem(entry.reference_doc or entry.note or ""))

                # Debit / Credit
                if entry.amount > 0:
                    debit_item = TableItem(fmt_num(entry.amount, 2))
                    debit_item.setForeground(dang_color)
                    debit_item.setTextAlignment(num_align)
                    set_item(row, 3, debit_item)
                    set_item(row, 4, TableItem(""))
                    total_debit += entry.amount
                else:
                    set_item(row, 3, TableItem(""))
                    credit_item = TableItem(fmt_num(abs(entry.amount), 2))
                    credit_item.setForeground(succ_color)
                    credit_item.setTextAlignment(num_align)
                    set_item(row, 4, credit_item)
                    total_credit += abs(entry.amount)

                # Balance
                balance_item = TableItem(fmt_num(entry.balance_after, 2))
                balance_item.setTextAlignment(num_align)
                set_item(row, 5, balance_item)

                closing_balance = entry.balance_after

        # Update footer
        self.lbl_total_sales.setText(_t("credit_book.sales_label") + " " + format_currency(total_debit))
        self.lbl_total_payments.setText(_t("credit_book.payments_label") + " " + format_currency(total_credit))
        self.lbl_closing.setText(_t("credit_book.closing_label") + " " + format_currency(closing_balance))
        self.ledger_footer.setVisible(True)

        self._update_credit_range_hint(closing_balance)

    def _update_credit_range_hint(self, visible_closing_balance: Decimal) -> None:
        """Warn when the filtered ledger doesn't account for the customer's
        full outstanding debt (#284)."""
        if not self.selected_customer:
            self.credit_range_hint.setVisible(False)
            return

        # When viewing all dates, date-range mismatch hint is not applicable
        if self._showing_all_dates:
            self.credit_range_hint.setVisible(False)
            return

        summary = CustomerCreditService.get_customer_summary(self.selected_customer.id)
        actual_balance = summary["current_debt"] if summary else Decimal("0.00")

        if actual_balance != visible_closing_balance:
            self.lbl_credit_range_hint.setText(
                _t("credit_book.credit_range_hint", balance=format_currency(actual_balance))
            )
            self.credit_range_hint.setVisible(True)
        else:
            self.credit_range_hint.setVisible(False)

    # ========== Action Methods ==========

    def receive_payment(self) -> None:
        """Open the Receive Payment dialog for the selected customer."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        authorized_user = check_permission_with_override(Permissions.CREDIT_RECEIVE_PAYMENT, self)
        if not authorized_user:
            return

        if not self.selected_customer:
            QMessageBox.warning(
                self,
                _t("credit_book.no_customer_title"),
                _t("credit_book.no_customer_msg"),
            )
            return

        if self.selected_customer.current_debt <= 0:
            QMessageBox.information(
                self,
                _t("credit_book.no_debt_title"),
                _t("credit_book.no_debt_msg"),
            )
            return

        from cbpos.ui.dialogs.receive_payment_dialog import ReceivePaymentDialog

        dialog = ReceivePaymentDialog(self.selected_customer.id, self, authorized_user=authorized_user)
        if dialog.exec():
            self.selected_customer = self.customer_service.get_customer(self.selected_customer.id)
            self.update_header(self.selected_customer)
            self.reload_ledger()
            if self.stack.currentIndex() == 0:
                self._refresh_customer_list()

    def print_statement(self) -> None:
        """Open customer statement dialog for viewing and printing."""
        if not self.selected_customer:
            QMessageBox.warning(
                self,
                _t("credit_book.no_customer_title"),
                _t("credit_book.no_customer_msg"),
            )
            return

        from cbpos.ui.dialogs.customer_statement_dialog import (
            CustomerStatementDialog,
        )

        dialog = CustomerStatementDialog(self.selected_customer, self)
        dialog.exec()

    def adjust_balance(self) -> None:
        """Adjust the customer's balance (correction)."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.ui.dialogs.adjust_balance_dialog import AdjustBalanceDialog

        if not check_permission_with_override(Permissions.CREDIT_ADJUST_BALANCE, self):
            return

        if not self.selected_customer:
            QMessageBox.warning(
                self,
                _t("credit_book.no_customer_title"),
                _t("credit_book.no_customer_msg"),
            )
            return

        dlg = AdjustBalanceDialog(self.selected_customer, self)
        if dlg.exec():
            QMessageBox.information(
                self,
                _t("credit_book.done_title"),
                _t("credit_book.balance_adjusted_msg"),
            )
            self.selected_customer = self.customer_service.get_customer(self.selected_customer.id)
            self.update_header(self.selected_customer)
            self.reload_ledger()

    def adjust_loyalty_points(self, customer=None) -> None:
        """Adjust the customer's loyalty points with permission check and required reason."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.ui.dialogs.adjust_points_dialog import AdjustPointsDialog

        if not check_permission_with_override(Permissions.LOYALTY_ADJUST_POINTS, self):
            return

        target = customer or self.selected_customer
        if not target:
            QMessageBox.warning(
                self,
                _t("credit_book.no_customer_title"),
                _t("credit_book.no_customer_msg"),
            )
            return

        dlg = AdjustPointsDialog(target, self)
        if dlg.exec():
            if self.selected_customer and self.selected_customer.id == target.id:
                self.selected_customer = self.customer_service.get_customer(target.id)
                self.update_header(self.selected_customer)
            self._refresh_customer_list()

    def edit_customer(self) -> None:
        """Open the customer editor for the selected customer."""
        if not self.selected_customer:
            QMessageBox.warning(
                self,
                _t("credit_book.no_customer_title"),
                _t("credit_book.no_customer_msg"),
            )
            return

        dialog = CustomerEditor(self.selected_customer, parent=self)
        if dialog.exec():
            self.selected_customer = self.customer_service.get_customer(self.selected_customer.id)
            self.update_header(self.selected_customer)
            if self.stack.currentIndex() == 0:
                self._refresh_customer_list()

    def open_add_customer(self) -> None:
        """Open dialog to add a new customer."""
        dialog = CustomerEditor(parent=self)
        if dialog.exec():
            self.load_customers()

    def on_activated(self) -> None:
        """Reload when this view is shown again, honoring any active search filter."""
        self._search_timer.stop()
        self.filter_customers(self.search_input.text())
