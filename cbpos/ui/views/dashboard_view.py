"""
Dashboard view — real-time business insights with animated charts.

Layout:
  Row 1: Monthly Sales bar chart + Yearly Summary panel
  Row 2: Periodic Reports header with date range selector
  Row 3: Top Products table + Hourly Sales chart + Quick Stats
  Row 4: Top Categories donut + Top Customers horizontal bars
"""

import logging
import weakref
from datetime import date

from PyQt6.QtCore import QEvent, QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.tax_service import TaxService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.formatters import format_currency, format_date, get_currency_symbol
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.widgets.charts import (
    HOURLY_COLORS,
    MONTH_COLORS,
    DonutChart,
    HorizontalBarChart,
    VerticalBarChart,
)
from cbpos.ui.widgets.date_range_picker import DateRangePicker
from cbpos.ui.widgets.table_helpers import align_numeric_headers, batch_table_update, configure_table_columns
from cbpos.ui.workers import start_background_job

logger = logging.getLogger(__name__)


class _DashboardWheelForwarder(QObject):
    """Forward mouse wheel events to parent QScrollArea so wheeling over charts or tables scrolls the dashboard (#609)."""

    def __init__(self, scroll_area: QScrollArea) -> None:
        super().__init__(scroll_area)
        self._scroll = scroll_area

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel:
            vbar = self._scroll.verticalScrollBar()
            if vbar is not None and vbar.maximum() > 0:
                delta = event.angleDelta().y()
                if delta != 0:
                    step = (delta / 120.0) * vbar.singleStep() * 3
                    vbar.setValue(int(vbar.value() - step))
                    return True
        return False


class _YearlyWorker(QThread):
    """Fetches yearly dashboard data (monthly chart + summary) off the UI thread."""

    loaded = pyqtSignal(list, dict)  # monthly, summary
    error_occurred = pyqtSignal(str)

    def __init__(self, year: int, generation: int = 0) -> None:
        """Store the year to fetch data for."""
        super().__init__()
        self._year = year
        self.generation = generation
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        """Fetch the monthly chart and yearly summary, then emit `loaded`."""
        from cbpos.core.services.dashboard_service import DashboardService

        try:
            monthly = DashboardService.get_monthly_sales(self._year)
            summary = DashboardService.get_yearly_summary(self._year, monthly=monthly)
            self.loaded.emit(monthly, summary)
        except Exception as e:
            logger.exception("Failed to load yearly dashboard data")
            self.error_occurred.emit(str(e))


class _PeriodicWorker(QThread):
    """Fetches period-scoped data (products, hourly, stats, categories, customers, tax)."""

    loaded = pyqtSignal(list, list, dict, list, list, dict)
    error_occurred = pyqtSignal(str)

    def __init__(self, start_date: date, end_date: date, generation: int = 0, *, include_tax: bool = True) -> None:
        """Store the date range to fetch data for."""
        super().__init__()
        self._start = start_date
        self._end = end_date
        self.generation = generation
        self._include_tax = include_tax
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        """Fetch products, hourly sales, stats, categories, customers, and optional tax data, then emit `loaded`."""
        from cbpos.core.services.dashboard_service import DashboardService

        try:
            products = DashboardService.get_period_top_products(self._start, self._end)
            hourly = DashboardService.get_hourly_sales(self._start, self._end)
            stats = DashboardService.get_period_stats(self._start, self._end)
            categories = DashboardService.get_top_categories(self._start, self._end)
            customers = DashboardService.get_top_customers(self._start, self._end)
            tax_summary = DashboardService.get_today_tax_summary() if self._include_tax else {}
            self.loaded.emit(products, hourly, stats, categories, customers, tax_summary)
        except Exception as e:
            logger.exception("Failed to load periodic dashboard data")
            self.error_occurred.emit(str(e))


class _WarrantyTileWorker(QThread):
    """Fetches warranty claims summary counts off the UI thread (#830)."""

    loaded = pyqtSignal(dict)
    error_occurred = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        from cbpos.core.services.warranty_claim_service import WarrantyClaimService

        try:
            summary = WarrantyClaimService.get_claims_summary()
            self.loaded.emit(summary)
        except Exception as e:
            logger.exception("Failed to load warranty claims summary for dashboard")
            self.error_occurred.emit(str(e))


class _ExpiringBatchesWorker(QThread):
    """Fetches expiring batches summary counts off the UI thread (#926)."""

    loaded = pyqtSignal(dict)
    error_occurred = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        from cbpos.core.services.batch_service import BatchService

        try:
            summary = BatchService.get_expiring_batches_summary()
            self.loaded.emit(summary)
        except Exception as e:
            logger.exception("Failed to load expiring batches summary for dashboard")
            self.error_occurred.emit(str(e))


def _mark_dashboard_destroyed(view_ref: weakref.ref["DashboardView"]) -> None:
    """Safely mark a dying DashboardView without connecting a lambda to destroyed."""
    view = view_ref()
    if view is not None:
        view._is_destroyed = True


class DashboardView(QWidget):
    """Business insights screen: yearly and period-scoped sales charts and stats."""

    def __init__(self):
        """Build the panels and set up the loading overlay for the monthly chart."""
        super().__init__()
        self._is_destroyed = False
        self._current_year = date.today().year
        self._yearly_loading: bool = False
        self._periodic_loading: bool = False
        self._warranty_loading: bool = False
        self._expiring_loading: bool = False
        self._yearly_generation: int = 0
        self._periodic_generation: int = 0
        self._inflight_periodic_range: tuple[date, date] | None = None
        self._yearly_worker: _YearlyWorker | None = None
        self._periodic_worker: _PeriodicWorker | None = None
        self._warranty_worker: _WarrantyTileWorker | None = None
        self._expiring_worker: _ExpiringBatchesWorker | None = None

        self._periodic_debounce_timer = QTimer(self)
        self._periodic_debounce_timer.setSingleShot(True)
        self._periodic_debounce_timer.setInterval(150)
        self._periodic_debounce_timer.timeout.connect(self._on_periodic_debounce_timeout)

        self.init_ui()

        from cbpos.ui.widgets.loading_overlay import LoadingOverlay

        self._monthly_overlay = LoadingOverlay(self.monthly_panel)

        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)
        call_on_destroyed(self, _mark_dashboard_destroyed, weakref.ref(self))

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def init_ui(self) -> None:
        """Build the header and the four scrollable rows of charts and panels."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Scroll area for the dashboard content
        self.scroll_area = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("DashboardScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.container = container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        # === ROW 1: Monthly Chart + Yearly Summary ===
        row1 = QHBoxLayout()
        row1.setSpacing(16)
        self._build_monthly_panel(row1)
        self._build_yearly_summary(row1)
        layout.addLayout(row1, 3)

        # === ROW 2: Periodic Reports Header ===
        self._build_period_header(layout)

        # === ROW 3: Top Products + Hourly Sales + Quick Stats + Tax Today ===
        row3 = QHBoxLayout()
        row3.setSpacing(16)
        self._build_top_products_panel(row3)
        self._build_hourly_panel(row3)
        self._build_quick_stats_panel(row3)
        self._build_tax_today_panel(row3)
        layout.addLayout(row3, 3)

        # === ROW 4: Categories Donut + Top Customers + Warranty Claims + Expiring Batches ===
        row4 = QHBoxLayout()
        row4.setSpacing(16)
        self._build_categories_panel(row4)
        self._build_customers_panel(row4)
        self._build_warranty_claims_panel(row4)
        self._build_expiring_batches_panel(row4)
        layout.addLayout(row4, 3)

        scroll.setWidget(container)
        outer.addWidget(scroll)

        # Forward mouse wheel events so wheeling anywhere over charts or panels scrolls the dashboard (#609)
        self._wheel_filter = _DashboardWheelForwarder(self.scroll_area)
        for child in container.findChildren(QObject):
            child.installEventFilter(self._wheel_filter)
        container.installEventFilter(self._wheel_filter)

    # --- Row 1: Monthly Chart ---
    def _build_monthly_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        self.monthly_panel = panel
        panel.setObjectName("MonthlyChartPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(16, 12, 16, 12)
        vbox.setSpacing(8)

        # Header: title + year nav
        header = QHBoxLayout()
        self.lbl_monthly_title = QLabel()
        self.lbl_monthly_title.setObjectName("PanelTitle")
        header.addWidget(self.lbl_monthly_title)
        header.addStretch()

        self.btn_prev_year = QToolButton()
        self.btn_prev_year.setText("\u25c0")
        self.btn_prev_year.setObjectName("YearNavButton")
        self.btn_prev_year.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prev_year.clicked.connect(lambda: self._change_year(-1))
        header.addWidget(self.btn_prev_year)

        self.btn_next_year = QToolButton()
        self.btn_next_year.setText("\u25b6")
        self.btn_next_year.setObjectName("YearNavButton")
        self.btn_next_year.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next_year.clicked.connect(lambda: self._change_year(1))
        header.addWidget(self.btn_next_year)

        vbox.addLayout(header)

        self.monthly_chart = VerticalBarChart()
        vbox.addWidget(self.monthly_chart, 1)

        panel.setMinimumWidth(220)  # keep charts legible when the row wraps (#203)
        parent_layout.addWidget(panel, 4)

    # --- Row 1: Yearly Summary ---
    def _build_yearly_summary(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("YearlySummaryPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(20, 20, 20, 20)
        vbox.setSpacing(6)

        self.lbl_total_sales_title = QLabel()
        self.lbl_total_sales_title.setObjectName("SummaryLabel")
        vbox.addWidget(self.lbl_total_sales_title)

        self.lbl_yearly_total = QLabel(f"{get_currency_symbol()} 0")
        self.lbl_yearly_total.setObjectName("SummaryBigValue")
        # 32px bold with zero safety net (no wrap/elide/max-width) clipped on
        # at least one real device for a value that rendered fine in every
        # offscreen test here (#269) -- word-wrap can't clip, it can only
        # ever fall back to a second line, which this panel has room for.
        self.lbl_yearly_total.setWordWrap(True)
        vbox.addWidget(self.lbl_yearly_total)

        vbox.addSpacing(16)

        self.lbl_top_month_title = QLabel()
        self.lbl_top_month_title.setObjectName("SummaryLabel")
        vbox.addWidget(self.lbl_top_month_title)

        self.lbl_top_month = QLabel("-")
        self.lbl_top_month.setObjectName("SummaryHighlight")
        vbox.addWidget(self.lbl_top_month)

        self.lbl_top_month_total = QLabel(f"{get_currency_symbol()} 0")
        self.lbl_top_month_total.setObjectName("SummarySubValue")
        vbox.addWidget(self.lbl_top_month_total)

        vbox.addStretch()
        # Wider than the shared 220px floor (#203) -- gives the 32px bold
        # yearly total headroom for a typical 6-7 digit value before ever
        # needing the word-wrap fallback above to kick in (#269).
        panel.setMinimumWidth(260)
        parent_layout.addWidget(panel, 1)

    # --- Row 2: Period Header ---
    @staticmethod
    def _parse_saved_date(raw: object, fallback: date) -> date:
        if isinstance(raw, str) and raw.strip():
            try:
                return date.fromisoformat(raw.strip())
            except ValueError:
                pass
        return fallback

    def _build_period_header(self, parent_layout: QVBoxLayout) -> None:
        header = QFrame()
        header.setObjectName("PeriodHeader")
        header.setMinimumHeight(50)
        hbox = QHBoxLayout(header)
        hbox.setContentsMargins(16, 8, 16, 8)
        hbox.setSpacing(12)

        self.lbl_period = QLabel()
        self.lbl_period.setObjectName("PanelTitle")
        hbox.addWidget(self.lbl_period)

        hbox.addStretch()

        # Restore the last-used range (clamped to <= today, start <= end),
        # falling back to Jan 1 -> today on first launch (#271, #973).
        today = date.today()
        default_from = date(today.year, 1, 1)
        init_from = self._parse_saved_date(ConfigService.get("dashboard_periodic_date_from"), default_from)
        init_to = self._parse_saved_date(ConfigService.get("dashboard_periodic_date_to"), today)
        if init_from > today:
            init_from = today
        if init_to > today:
            init_to = today
        if init_from > init_to:
            init_from = init_to

        self.date_range_picker = DateRangePicker(
            parent=header,
            default_start=init_from,
            default_end=init_to,
            max_date=today,
        )
        self.date_range_picker.setObjectName("DashboardDateRangePicker")
        self.date_range_picker.range_changed.connect(self._on_date_range_changed)
        hbox.addWidget(self.date_range_picker)

        # Preserve attribute aliases for external callers and existing bounds/error tests
        self.date_from = self.date_range_picker.start_date_edit
        self.date_to = self.date_range_picker.end_date_edit

        self.btn_refresh = QToolButton()
        self.btn_refresh.setText("\u21bb")
        self.btn_refresh.setObjectName("PeriodRefreshBtn")
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(lambda: self.refresh_periodic(force=True))
        hbox.addWidget(self.btn_refresh)

        parent_layout.addWidget(header)

    # --- Row 3: Top Products Table ---
    def _build_top_products_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("TopProductsPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(16, 12, 16, 12)
        vbox.setSpacing(8)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(2)
        self.lbl_top_products = QLabel()
        self.lbl_top_products.setObjectName("PanelTitle")
        self.lbl_top_products.setWordWrap(True)
        header.addWidget(self.lbl_top_products)

        self.lbl_top_products_sub = QLabel()
        self.lbl_top_products_sub.setObjectName("PanelSubtitle")
        self.lbl_top_products_sub.setWordWrap(True)
        header.addWidget(self.lbl_top_products_sub)
        vbox.addLayout(header)

        self.products_table = QTableWidget()
        self.products_table.setObjectName("DashboardTable")
        self.products_table.setColumnCount(2)
        self.products_table.setHorizontalHeaderLabels(["", ""])
        configure_table_columns(
            self.products_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.Stretch,
                1: QHeaderView.ResizeMode.ResizeToContents,
            },
            minimum_section_size=110,
        )
        self.products_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.products_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.products_table.verticalHeader().setVisible(False)
        self.products_table.setShowGrid(False)
        self.products_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.products_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        vbox.addWidget(self.products_table, 1)

        panel.setMinimumWidth(200)  # keep panels legible and fitting 1024/1366 screens (#203, #609)
        parent_layout.addWidget(panel, 2)

    # --- Row 3: Hourly Sales Chart ---
    def _build_hourly_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("HourlySalesPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(16, 12, 16, 12)
        vbox.setSpacing(8)

        self.lbl_hourly_sales = QLabel()
        self.lbl_hourly_sales.setObjectName("PanelTitle")
        vbox.addWidget(self.lbl_hourly_sales)

        self.hourly_chart = VerticalBarChart()
        vbox.addWidget(self.hourly_chart, 1)

        panel.setMinimumWidth(200)  # keep charts legible when the row wraps (#203, #609)
        parent_layout.addWidget(panel, 2)

    # --- Row 3: Quick Stats ---
    def _build_quick_stats_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("QuickStatsPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(12, 12, 12, 12)
        vbox.setSpacing(8)

        def _make_stat_card(title_lbl: QLabel, value_lbl: QLabel) -> QFrame:
            card = QFrame()
            card.setObjectName("StatCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 8, 12, 8)
            card_layout.setSpacing(2)
            card_layout.addWidget(title_lbl)
            card_layout.addWidget(value_lbl)
            return card

        # Avg Order
        self.lbl_avg_order_title = QLabel()
        self.lbl_avg_order_title.setObjectName("StatLabel")
        self.lbl_avg_order = QLabel(f"{get_currency_symbol()} 0")
        self.lbl_avg_order.setObjectName("StatBigValue")
        vbox.addWidget(_make_stat_card(self.lbl_avg_order_title, self.lbl_avg_order))

        # Items Sold
        self.lbl_items_sold_title = QLabel()
        self.lbl_items_sold_title.setObjectName("StatLabel")
        self.lbl_items_sold = QLabel("0")
        self.lbl_items_sold.setObjectName("StatValue")
        vbox.addWidget(_make_stat_card(self.lbl_items_sold_title, self.lbl_items_sold))

        # Unique Customers
        self.lbl_unique_customers_title = QLabel()
        self.lbl_unique_customers_title.setObjectName("StatLabel")
        self.lbl_unique_customers = QLabel("0")
        self.lbl_unique_customers.setObjectName("StatValue")
        vbox.addWidget(_make_stat_card(self.lbl_unique_customers_title, self.lbl_unique_customers))

        # Transactions
        self.lbl_txn_title = QLabel()
        self.lbl_txn_title.setObjectName("StatLabel")
        self.lbl_txn_count = QLabel("0")
        self.lbl_txn_count.setObjectName("StatValue")
        vbox.addWidget(_make_stat_card(self.lbl_txn_title, self.lbl_txn_count))

        vbox.addStretch()
        panel.setMinimumWidth(200)  # keep charts legible when the row wraps (#203, #609)
        parent_layout.addWidget(panel, 1)

    # --- Row 3: Tax Today ---
    def _build_tax_today_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("TaxTodayPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(12, 12, 12, 12)
        vbox.setSpacing(8)

        def _make_stat_card(title_lbl: QLabel, value_lbl: QLabel) -> QFrame:
            card = QFrame()
            card.setObjectName("StatCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 8, 12, 8)
            card_layout.setSpacing(2)
            card_layout.addWidget(title_lbl)
            card_layout.addWidget(value_lbl)
            return card

        # VAT
        self.lbl_vat_title = QLabel()
        self.lbl_vat_title.setObjectName("StatLabel")
        self.lbl_tax_vat = QLabel(f"{get_currency_symbol()} 0")
        self.lbl_tax_vat.setObjectName("StatBigValue")
        vbox.addWidget(_make_stat_card(self.lbl_vat_title, self.lbl_tax_vat))

        # SSCL
        self.lbl_sscl_title = QLabel()
        self.lbl_sscl_title.setObjectName("StatLabel")
        self.lbl_tax_sscl = QLabel(f"{get_currency_symbol()} 0")
        self.lbl_tax_sscl.setObjectName("StatValue")
        vbox.addWidget(_make_stat_card(self.lbl_sscl_title, self.lbl_tax_sscl))

        # Net Revenue
        self.lbl_net_revenue_title = QLabel()
        self.lbl_net_revenue_title.setObjectName("StatLabel")
        self.lbl_net_revenue = QLabel(f"{get_currency_symbol()} 0")
        self.lbl_net_revenue.setObjectName("StatValue")
        vbox.addWidget(_make_stat_card(self.lbl_net_revenue_title, self.lbl_net_revenue))

        vbox.addStretch()
        self.tax_today_panel = panel
        panel.setMinimumWidth(200)  # keep charts legible when the row wraps (#203, #609)
        parent_layout.addWidget(panel, 1)

    # --- Row 4: Categories Donut ---
    def _build_categories_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("TopCategoriesPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(16, 12, 16, 12)
        vbox.setSpacing(8)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(2)
        self.lbl_top_groups = QLabel()
        self.lbl_top_groups.setObjectName("PanelTitle")
        self.lbl_top_groups.setWordWrap(True)
        header.addWidget(self.lbl_top_groups)
        self.lbl_top_groups_sub = QLabel()
        self.lbl_top_groups_sub.setObjectName("PanelSubtitle")
        self.lbl_top_groups_sub.setWordWrap(True)
        header.addWidget(self.lbl_top_groups_sub)
        vbox.addLayout(header)

        self.category_chart = DonutChart()
        vbox.addWidget(self.category_chart, 1)

        panel.setMinimumWidth(220)  # keep charts legible when the row wraps (#203)
        parent_layout.addWidget(panel, 1)

    # --- Row 4: Top Customers ---
    def _build_customers_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("TopCustomersPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(16, 12, 16, 12)
        vbox.setSpacing(8)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(2)
        self.lbl_top_customers = QLabel()
        self.lbl_top_customers.setObjectName("PanelTitle")
        self.lbl_top_customers.setWordWrap(True)
        header.addWidget(self.lbl_top_customers)
        self.lbl_top_customers_sub = QLabel()
        self.lbl_top_customers_sub.setObjectName("PanelSubtitle")
        self.lbl_top_customers_sub.setWordWrap(True)
        header.addWidget(self.lbl_top_customers_sub)
        vbox.addLayout(header)

        self.customer_chart = HorizontalBarChart()
        vbox.addWidget(self.customer_chart, 1)

        panel.setMinimumWidth(220)  # keep charts legible when the row wraps (#203)
        parent_layout.addWidget(panel, 1)

    # --- Row 4: Warranty Claims ---
    def _build_warranty_claims_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("WarrantyClaimsPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(16, 12, 16, 12)
        vbox.setSpacing(8)

        header = QHBoxLayout()
        self.lbl_warranty_claims_title = QLabel()
        self.lbl_warranty_claims_title.setObjectName("PanelTitle")
        header.addWidget(self.lbl_warranty_claims_title)
        header.addStretch()
        vbox.addLayout(header)

        def _make_clickable_stat_card(title_lbl: QLabel, value_lbl: QLabel, filter_status: str) -> QFrame:
            card = QFrame()
            card.setObjectName("ClickableStatCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 8, 12, 8)
            card_layout.setSpacing(2)
            card_layout.addWidget(title_lbl)
            card_layout.addWidget(value_lbl)

            card.mousePressEvent = lambda e: self._on_open_claims_board(filter_status)
            return card

        # Open Claims
        self.lbl_open_claims_title = QLabel()
        self.lbl_open_claims_title.setObjectName("StatLabel")
        self.lbl_open_claims_val = QLabel("0")
        self.lbl_open_claims_val.setObjectName("StatBigValue")
        vbox.addWidget(_make_clickable_stat_card(self.lbl_open_claims_title, self.lbl_open_claims_val, "OPEN"))

        # Ready for Pickup
        self.lbl_ready_pickup_title = QLabel()
        self.lbl_ready_pickup_title.setObjectName("StatLabel")
        self.lbl_ready_pickup_val = QLabel("0")
        self.lbl_ready_pickup_val.setObjectName("StatValue")
        vbox.addWidget(_make_clickable_stat_card(self.lbl_ready_pickup_title, self.lbl_ready_pickup_val, "RESOLVED"))

        # Overdue at Supplier (> 14 days)
        self.lbl_overdue_supplier_title = QLabel()
        self.lbl_overdue_supplier_title.setObjectName("StatLabel")
        self.lbl_overdue_supplier_val = QLabel("0")
        self.lbl_overdue_supplier_val.setObjectName("StatValue")
        vbox.addWidget(
            _make_clickable_stat_card(
                self.lbl_overdue_supplier_title, self.lbl_overdue_supplier_val, "OVERDUE_SUPPLIER"
            )
        )

        vbox.addStretch()
        self.warranty_claims_panel = panel
        panel.setMinimumWidth(220)
        parent_layout.addWidget(panel, 1)

    def _build_expiring_batches_panel(self, parent_layout: QHBoxLayout) -> None:
        panel = QFrame()
        panel.setObjectName("ExpiringBatchesPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(16, 12, 16, 12)
        vbox.setSpacing(8)

        header = QHBoxLayout()
        self.lbl_expiring_batches_title = QLabel()
        self.lbl_expiring_batches_title.setObjectName("PanelTitle")
        header.addWidget(self.lbl_expiring_batches_title)
        header.addStretch()
        vbox.addLayout(header)

        def _make_clickable_batch_card(title_lbl: QLabel, value_lbl: QLabel, filter_mode: str) -> QFrame:
            card = QFrame()
            card.setObjectName("ClickableStatCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 8, 12, 8)
            card_layout.setSpacing(2)
            card_layout.addWidget(title_lbl)
            card_layout.addWidget(value_lbl)

            card.mousePressEvent = lambda e: self._on_open_expiring_batches(filter_mode)
            return card

        # Expiring Soon (< 30 days)
        self.lbl_expiring_soon_title = QLabel()
        self.lbl_expiring_soon_title.setObjectName("StatLabel")
        self.lbl_expiring_soon_val = QLabel("0")
        self.lbl_expiring_soon_val.setObjectName("StatBigValue")
        vbox.addWidget(_make_clickable_batch_card(self.lbl_expiring_soon_title, self.lbl_expiring_soon_val, "30"))

        # Expired
        self.lbl_expired_title = QLabel()
        self.lbl_expired_title.setObjectName("StatLabel")
        self.lbl_expired_val = QLabel("0")
        self.lbl_expired_val.setObjectName("StatValue")
        vbox.addWidget(_make_clickable_batch_card(self.lbl_expired_title, self.lbl_expired_val, "expired"))

        vbox.addStretch()
        self.expiring_batches_panel = panel
        panel.setMinimumWidth(220)
        from cbpos.core.constants.features import Features
        from cbpos.core.services.feature_flags import feature_visible

        panel.setVisible(feature_visible(Features.BATCHES) or feature_visible(Features.EXPIRY_DATES))
        parent_layout.addWidget(panel, 1)

    def _on_open_expiring_batches(self, initial_tab: str = "30") -> None:
        """Open Expiring Batches dialog with specified filter (#926)."""
        from cbpos.ui.dialogs.expiring_batches_dialog import ExpiringBatchesDialog

        dlg = ExpiringBatchesDialog(parent=self, initial_tab=initial_tab)
        if dlg.exec():
            self._refresh_expiring_batches_tile()

    def _refresh_expiring_batches_tile(self) -> None:
        """Start worker to load expiring batches counts off UI thread (#926)."""
        if self._expiring_loading:
            return
        self._expiring_loading = True
        worker = _ExpiringBatchesWorker()
        self._expiring_worker = worker
        worker.loaded.connect(self._on_expiring_batches_tile_ready)
        worker.error_occurred.connect(self._on_expiring_batches_tile_error)
        start_background_job(worker)

    def _on_expiring_batches_tile_ready(self, summary: dict[str, int]) -> None:
        """Update expiring batches tile counts safely on UI thread."""
        self._expiring_loading = False
        self.lbl_expiring_soon_val.setText(str(summary.get("expiring_30", 0)))
        self.lbl_expired_val.setText(str(summary.get("expired", 0)))

    def _on_expiring_batches_tile_error(self, message: str) -> None:
        """Handle worker failure by clearing in-flight flag."""
        self._expiring_loading = False

    def _on_open_claims_board(self, filter_status: str) -> None:
        """Open Warranty Claims board with specified filter (#830)."""
        from cbpos.ui.views.warranty_claims_board_view import WarrantyClaimsBoardDialog

        dlg = WarrantyClaimsBoardDialog(parent=self, initial_status=filter_status)
        dlg.exec()

    def _refresh_warranty_tile(self) -> None:
        """Start worker to load warranty tile counts off UI thread (#830)."""
        if self._warranty_loading:
            return
        self._warranty_loading = True
        worker = _WarrantyTileWorker(self)
        self._warranty_worker = worker
        worker.loaded.connect(self._on_warranty_tile_ready)
        worker.error_occurred.connect(self._on_warranty_tile_error)
        start_background_job(worker)

    def _on_warranty_tile_ready(self, summary: dict[str, int]) -> None:
        """Update warranty tile counts safely on UI thread."""
        self._warranty_loading = False
        self.lbl_open_claims_val.setText(str(summary.get("open_claims", 0)))
        self.lbl_ready_pickup_val.setText(str(summary.get("ready_for_pickup", 0)))
        self.lbl_overdue_supplier_val.setText(str(summary.get("overdue_supplier", 0)))

    def _on_warranty_tile_error(self, message: str) -> None:
        """Handle worker failure by clearing in-flight flag."""
        self._warranty_loading = False

    # ------------------------------------------------------------------
    # Translation
    # ------------------------------------------------------------------

    def retranslate_ui(self) -> None:
        """Update all widget text from the translation system."""
        self.lbl_monthly_title.setText(_t("dashboard.monthly_sales", year=self._current_year))
        self.lbl_total_sales_title.setText(_t("dashboard.total_sales"))
        self.lbl_top_month_title.setText(_t("dashboard.top_performing_month"))
        sd, ed = self.date_range_picker.get_range()
        self.lbl_period.setText(
            _t(
                "dashboard.periodic_reports_range",
                start=format_date(sd),
                end=format_date(ed),
            )
        )
        self.lbl_top_products.setText(_t("dashboard.top_products"))
        self.lbl_top_products_sub.setText(_t("dashboard.by_revenue"))
        self.products_table.setHorizontalHeaderLabels([_t("dashboard.header_product"), _t("dashboard.header_total")])
        align_numeric_headers(self.products_table, [1])
        self.lbl_hourly_sales.setText(_t("dashboard.hourly_sales"))
        self.lbl_avg_order_title.setText(_t("dashboard.avg_order_value"))
        self.lbl_items_sold_title.setText(_t("dashboard.items_sold"))
        self.lbl_unique_customers_title.setText(_t("dashboard.unique_customers"))
        self.lbl_txn_title.setText(_t("dashboard.transactions"))
        self.lbl_vat_title.setText(_t("dashboard.vat_collected"))
        self.lbl_sscl_title.setText(_t("dashboard.sscl_liability"))
        self.lbl_net_revenue_title.setText(_t("dashboard.net_revenue"))
        self.lbl_top_groups.setText(_t("dashboard.top_selling_groups"))
        self.lbl_top_groups_sub.setText(_t("dashboard.categories_in_period"))
        self.lbl_top_customers.setText(_t("dashboard.top_customers"))
        self.lbl_top_customers_sub.setText(_t("dashboard.by_spend"))
        if hasattr(self, "lbl_warranty_claims_title"):
            self.lbl_warranty_claims_title.setText(_t("dashboard.warranty_claims_title", default="Warranty Claims"))
            self.lbl_open_claims_title.setText(_t("dashboard.open_claims", default="Open Claims"))
            self.lbl_ready_pickup_title.setText(_t("dashboard.ready_for_pickup", default="Ready for Pickup"))
            self.lbl_overdue_supplier_title.setText(_t("dashboard.overdue_supplier", default="At Supplier (> 14 days)"))
        if hasattr(self, "lbl_expiring_batches_title"):
            self.lbl_expiring_batches_title.setText(_t("dashboard.expiring_batches_title", default="Expiring Soon"))
            self.lbl_expiring_soon_title.setText(_t("dashboard.card_expiring_soon", default="Expiring Soon"))
            self.lbl_expired_title.setText(_t("dashboard.card_expired", default="Expired"))

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:
        """Auto-refresh when dashboard becomes visible."""
        super().showEvent(event)
        self.refresh_all()

    def refresh_all(self) -> None:
        """Refresh yearly, periodic, warranty, and expiring batches data."""
        from cbpos.core.constants.features import Features
        from cbpos.core.services.feature_flags import feature_visible

        self.tax_today_panel.setVisible(TaxService.is_vat_active())
        self._refresh_yearly()
        self._refresh_warranty_tile()

        is_batches = feature_visible(Features.BATCHES) or feature_visible(Features.EXPIRY_DATES)
        if hasattr(self, "expiring_batches_panel"):
            self.expiring_batches_panel.setVisible(is_batches)
        if is_batches:
            self._refresh_expiring_batches_tile()

        self.refresh_periodic()

    def _refresh_yearly(self) -> None:
        """Refresh yearly data (Row 1: monthly chart + summary)."""
        if self._yearly_loading:
            return
        self._yearly_loading = True
        self._yearly_generation += 1

        self.lbl_monthly_title.setText(_t("dashboard.monthly_sales", year=self._current_year))
        self.btn_prev_year.setEnabled(False)
        self.btn_next_year.setEnabled(False)
        self.lbl_yearly_total.setText(_t("dashboard.loading"))
        self._monthly_overlay.show_loading(_t("dashboard.loading"))

        worker = _YearlyWorker(self._current_year, generation=self._yearly_generation)
        self._yearly_worker = worker
        worker.loaded.connect(self._on_yearly_ready)
        worker.error_occurred.connect(self._on_yearly_error)
        start_background_job(worker)

    def _on_date_range_changed(self, start_d: date, end_d: date) -> None:
        """Persist the selected range immediately and debounce an automatic background reload (#973)."""
        ConfigService.set("dashboard_periodic_date_from", start_d.strftime("%Y-%m-%d"))
        ConfigService.set("dashboard_periodic_date_to", end_d.strftime("%Y-%m-%d"))
        self.lbl_period.setText(
            _t(
                "dashboard.periodic_reports_range",
                start=format_date(start_d),
                end=format_date(end_d),
            )
        )
        self._periodic_debounce_timer.start()

    def _on_periodic_debounce_timeout(self) -> None:
        if self._is_destroyed:
            return
        self.refresh_periodic(force=True)

    def refresh_periodic(self, *, force: bool = False) -> None:
        """Refresh period-scoped data (Rows 3-4) based on the active date range."""
        if self._periodic_debounce_timer.isActive():
            self._periodic_debounce_timer.stop()

        sd, ed = self.date_range_picker.get_range()
        if self._periodic_loading and not force and self._inflight_periodic_range == (sd, ed):
            return

        self._periodic_loading = True
        self._periodic_generation += 1
        self._inflight_periodic_range = (sd, ed)

        ConfigService.set("dashboard_periodic_date_from", sd.strftime("%Y-%m-%d"))
        ConfigService.set("dashboard_periodic_date_to", ed.strftime("%Y-%m-%d"))

        self.lbl_period.setText(
            _t(
                "dashboard.periodic_reports_range",
                start=format_date(sd),
                end=format_date(ed),
            )
        )
        self.btn_refresh.setEnabled(False)
        self.btn_refresh.setText("\u231b")  # hourglass while loading
        self.lbl_avg_order.setText(_t("dashboard.loading"))

        include_tax = (not self.tax_today_panel.isHidden()) and TaxService.is_vat_active()
        worker = _PeriodicWorker(sd, ed, generation=self._periodic_generation, include_tax=include_tax)
        self._periodic_worker = worker
        worker.loaded.connect(self._on_periodic_ready)
        worker.error_occurred.connect(self._on_periodic_error)
        start_background_job(worker)

    def _change_year(self, delta: int) -> None:
        if self._yearly_loading:
            return
        self._current_year += delta
        self._refresh_yearly()

    def _on_yearly_ready(self, monthly: list, summary: dict) -> None:
        """Handle yearly data from worker thread."""
        sender = self.sender()
        gen = getattr(sender, "generation", None)
        if gen is not None and gen != self._yearly_generation:
            return
        self._yearly_loading = False

        self.btn_prev_year.setEnabled(True)
        self.btn_next_year.setEnabled(True)
        self._monthly_overlay.hide_loading()
        chart_data = [
            {
                "label": m["label"],
                "value": m["total"],
                "color": MONTH_COLORS[m["month"] - 1],
            }
            for m in monthly
        ]
        self.monthly_chart.set_data(chart_data)

        self.lbl_yearly_total.setText(format_currency(summary["total"]))
        self.lbl_top_month.setText(summary["top_month_name"].upper())
        self.lbl_top_month_total.setText(format_currency(summary["top_month_total"]))

    def _on_yearly_error(self, message: str) -> None:
        """Re-enable controls left disabled mid-load when the worker fails (#270)."""
        sender = self.sender()
        gen = getattr(sender, "generation", None)
        if gen is not None and gen != self._yearly_generation:
            return
        self._yearly_loading = False

        self.btn_prev_year.setEnabled(True)
        self.btn_next_year.setEnabled(True)
        self._monthly_overlay.hide_loading()
        self.lbl_yearly_total.setText(_t("dashboard.load_error"))

    def _on_periodic_ready(
        self, products: list, hourly: list, stats: dict, categories: list, customers: list, tax_summary: dict
    ) -> None:
        """Handle periodic data from worker thread."""
        if self._is_destroyed:
            return
        sender = self.sender()
        gen = getattr(sender, "generation", None)
        if gen is not None and gen != self._periodic_generation:
            return
        self._periodic_loading = False
        self._inflight_periodic_range = None

        self.btn_refresh.setEnabled(True)
        self.btn_refresh.setText("\u21bb")
        self.date_from.setEnabled(True)
        self.date_to.setEnabled(True)
        # Top Products table
        with batch_table_update(self.products_table):
            self.products_table.setRowCount(len(products))
            set_item = self.products_table.setItem
            TableItem = QTableWidgetItem
            fmt_curr = format_currency
            align_right_vc = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

            for row, p in enumerate(products):
                set_item(row, 0, TableItem(p["name"]))
                item = TableItem(fmt_curr(p["total"]))
                item.setTextAlignment(align_right_vc)
                set_item(row, 1, item)

        # Hourly Sales chart — preserve net negative hours alongside positive ones
        hourly_with_data = [h for h in hourly if h["total"] != 0]
        if not hourly_with_data:
            hourly_with_data = hourly
        hourly_chart_data = [
            {
                "label": h["label"],
                "value": h["total"],
                "color": HOURLY_COLORS[i % len(HOURLY_COLORS)],
            }
            for i, h in enumerate(hourly_with_data)
        ]
        self.hourly_chart.set_data(hourly_chart_data)

        # Quick Stats — items_sold is now Decimal, format with commas
        self.lbl_avg_order.setText(format_currency(stats["avg_order"]))
        items = stats["items_sold"]
        items_text = format(items, ",.3f") if items % 1 else format(int(items), ",")
        self.lbl_items_sold.setText(items_text)
        self.lbl_unique_customers.setText(str(stats["unique_customers"]))
        self.lbl_txn_count.setText(f"{stats['txn_count']:,}")

        # Categories donut
        self.category_chart.set_data(
            [{"label": c["name"] or _t("reports.uncategorized"), "value": c["total"]} for c in categories]
        )

        # Top Customers
        self.customer_chart.set_data([{"label": c["name"], "value": c["total"]} for c in customers])

        # Tax Today (skipped when hidden)
        if tax_summary:
            self.lbl_tax_vat.setText(format_currency(tax_summary["vat"]))
            self.lbl_tax_sscl.setText(format_currency(tax_summary["sscl"]))
            self.lbl_net_revenue.setText(format_currency(tax_summary["net_revenue"]))

    def _on_periodic_error(self, message: str) -> None:
        """Re-enable controls left disabled mid-load when the worker fails (#270)."""
        if self._is_destroyed:
            return
        sender = self.sender()
        gen = getattr(sender, "generation", None)
        if gen is not None and gen != self._periodic_generation:
            return
        self._periodic_loading = False
        self._inflight_periodic_range = None

        self.btn_refresh.setEnabled(True)
        self.btn_refresh.setText("↻")
        self.date_from.setEnabled(True)
        self.date_to.setEnabled(True)
        self.lbl_avg_order.setText(_t("dashboard.load_error"))
