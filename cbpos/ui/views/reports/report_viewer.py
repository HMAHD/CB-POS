"""Report viewer view for browsing, running, and exporting reports."""

from decimal import Decimal
from typing import Any

import pandas as pd
from PyQt6.QtCore import QRect, QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QIcon, QPainter, QPalette
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.reports.base_report import CATEGORY_FAVORITES, INT, MONEY, QTY, category_label
from cbpos.core.reports.registry import ReportRegistry
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.export_service import ExportService
from cbpos.core.services.tax_service import TaxService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.money import round_money, round_quantity
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.views.reports.filter_widget import FilterWidget
from cbpos.ui.views.reports.pandas_model import PandasModel
from cbpos.ui.widgets.empty_state_widget import EmptyStateWidget
from cbpos.ui.widgets.flow_layout import FlowLayout
from cbpos.ui.widgets.loading_overlay import LoadingOverlay
from cbpos.ui.widgets.pagination_widget import PaginationWidget
from cbpos.ui.workers import ExportWorker, ReportEmailWorker, ReportPrintWorker, start_background_job

_NON_ADDITIVE_COLUMNS = frozenset(
    {
        "Cost",
        "Price",
        "Unit Price",
        "Unit Cost",
        "Retail Price",
        "Avg Price",
        "Avg Cost",
        "Balance",
        "Running Balance",
        "Reorder Point",
        "Preferred Qty",
        "Days Overdue",
        "Days Remaining",
        "Days Open",
        "Avg Turnaround Days",
    }
)


def compute_pinned_totals(
    df: pd.DataFrame | None,
    render_hints: dict[str, Any] | None,
    label: str,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """Build a 1-row summary DataFrame across all filtered rows for numeric totals.

    Returns ``None`` when the DataFrame is empty, the report already renders its own
    total row (``total_row_column``), or no summable numeric columns apply.
    """
    if df is None or df.empty:
        return None

    hints = render_hints or {}
    if hints.get("total_row_column"):
        return None

    col_defs = hints.get("columns") or {}
    currency_cols = set(hints.get("currency_columns") or [])
    summable_types = {MONEY, INT, QTY}

    def _col_type(col_name: Any) -> str | None:
        definition = col_defs.get(col_name)
        if definition:
            return definition.get("type")
        if col_name in currency_cols:
            return MONEY
        return None

    if "total_columns" in hints:
        summable = [c for c in hints["total_columns"] if c in df.columns and _col_type(c) in summable_types]
    else:
        summable = [c for c in df.columns if _col_type(c) in summable_types and c not in _NON_ADDITIVE_COLUMNS]

    if not summable:
        return None

    label_col = next((c for c in df.columns if c not in summable), None)
    total_row: dict[str, Any] = dict.fromkeys(df.columns, "")
    for col in summable:
        total = Decimal("0")
        for val in df[col]:
            if isinstance(val, bool) or val is None:
                continue
            try:
                if pd.isna(val):
                    continue
            except (TypeError, ValueError):
                pass
            total += val if isinstance(val, Decimal) else Decimal(str(val))
        col_type = _col_type(col)
        if col_type == MONEY:
            total_row[col] = round_money(total)
        elif col_type == QTY:
            total_row[col] = round_quantity(total)
        else:
            total_row[col] = int(total)

    if label_col is not None:
        total_row[label_col] = label

    totals_df = pd.DataFrame([total_row], columns=list(df.columns))
    totals_hints = dict(hints)
    totals_hints["color_column"] = None
    totals_hints["color_map"] = None
    if label_col is not None:
        totals_hints["total_row_column"] = label_col
        totals_hints["total_row_values"] = [label]
    return totals_df, totals_hints


class ReportWorker(QThread):
    """Background thread for report generation to avoid freezing the UI."""

    result = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, report, filters, user=None, generation: int = 0):
        """Initialize the worker with a report instance, filter values, and executing user."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.report = report
        self.filters = filters
        self.user = user
        self.generation = generation

    def run(self):
        """Generate the report's DataFrame via ReportService and emit result or error."""
        try:
            from cbpos.core.services.report_service import ReportService

            df = ReportService.run(self.report.id, self.filters, user=self.user)
            self.result.emit(df)
        except Exception as e:
            self.error.emit(str(e))


class _WrappingNavButton(QPushButton):
    """Multi-line sidebar navigation button that wraps long report titles cleanly."""

    _LEFT_PAD = 17  # 3px border-left + 14px padding-left
    _RIGHT_PAD = 12
    _VERT_PAD = 20
    _ICON_GAP = 6

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self) -> bool:
        """Height adapts when the sidebar width changes."""
        return True

    def _text_width_for(self, width: int) -> int:
        icon_extra = (self.iconSize().width() + self._ICON_GAP) if not self.icon().isNull() else 0
        return max(width - self._LEFT_PAD - self._RIGHT_PAD - icon_extra, 40)

    def heightForWidth(self, width: int) -> int:
        """Return the height needed to paint the wrapped label inside ``width``."""
        text_rect = self.fontMetrics().boundingRect(
            QRect(0, 0, self._text_width_for(width), 10_000),
            Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft,
            self.text().replace("&&", "&"),
        )
        min_h = max(38, (self.iconSize().height() + 16) if not self.icon().isNull() else 38)
        return max(min_h, text_rect.height() + self._VERT_PAD)

    def sizeHint(self) -> QSize:
        """Preferred size at the current width."""
        width = self.width() if self.width() > 40 else 256
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        """Allow shrinking horizontally down to sidebar minimum without clipping vertically."""
        width = self.width() if self.width() > 40 else 236
        return QSize(120, self.heightForWidth(width))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.updateGeometry()

    def paintEvent(self, event) -> None:
        """Paint standard QSS chrome, optional star icon, and wrapped report label."""
        painter = QPainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        text_color = opt.palette.color(QPalette.ColorRole.ButtonText)
        icon = self.icon()
        icon_size = self.iconSize()
        text = self.text().replace("&&", "&")

        opt.text = ""
        opt.icon = QIcon()
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, opt, painter, self)

        content = self.rect().adjusted(self._LEFT_PAD, 8, -self._RIGHT_PAD, -8)
        if not icon.isNull():
            icon_y = content.y() + max((content.height() - icon_size.height()) // 2, 0)
            icon_rect = QRect(content.x(), icon_y, icon_size.width(), icon_size.height())
            icon.paint(painter, icon_rect, Qt.AlignmentFlag.AlignCenter)
            content.setLeft(content.left() + icon_size.width() + self._ICON_GAP)

        painter.setPen(text_color)
        painter.setFont(self.font())
        painter.drawText(
            content,
            Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )


class _ReportTableView(QTableView):
    """QTableView that honors extra minimum widths needed by the aligned totals footer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._min_column_widths: dict[int, int] = {}

    def set_min_column_widths(self, widths: dict[int, int]) -> None:
        """Set per-column floor widths so aligned footer labels/sums never truncate."""
        self._min_column_widths = dict(widths)

    def sizeHintForColumn(self, column: int) -> int:
        """Include aligned totals-row width when ResizeToContents computes column width."""
        return max(super().sizeHintForColumn(column), self._min_column_widths.get(column, 0))


class ReportViewer(QWidget):
    """Report viewer view listing available reports, running them, and displaying results."""

    def __init__(self):
        """Initialize the view, register language callbacks, and build the UI."""
        super().__init__()
        self.setObjectName("ReportViewer")
        self.registry = ReportRegistry()
        self.export_service = ExportService()
        self.current_report = None
        self._full_df = pd.DataFrame()
        self._report_generation = 0
        self.init_ui()

        # Register for language changes
        register_language_callback(self.retranslate_ui, owner=self)

    def init_ui(self):
        """Build the sidebar, filter bar, data table, and action bar layout."""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.splitter = splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("ReportSplitter")

        # ── LEFT: Sidebar Panel ──
        sidebar = QWidget()
        sidebar.setObjectName("ReportSidebarPanel")
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(0)

        self.sidebar_title = QLabel("")
        self.sidebar_title.setObjectName("ReportSidebarTitle")
        sidebar_layout.addWidget(self.sidebar_title)

        # Scrollable report navigation -- its contents are built (and
        # rebuilt on language/VAT change) by _rebuild_sidebar().
        self._nav_scroll = scroll = QScrollArea()
        scroll.setObjectName("ReportSidebarScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        sidebar_layout.addWidget(scroll, 1)

        splitter.addWidget(sidebar)

        # ── RIGHT: Content Panel ──
        content = QWidget()
        content.setObjectName("ReportContentPanel")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        # Report Header (hidden until report selected)
        self.report_header = QWidget()
        self.report_header.setObjectName("ReportHeader")
        header_layout = QVBoxLayout(self.report_header)
        header_layout.setContentsMargins(24, 16, 24, 16)
        header_layout.setSpacing(2)

        self.report_title = QLabel()
        self.report_title.setObjectName("ReportTitle")

        self.btn_favorite = QPushButton()
        self.btn_favorite.setObjectName("ReportFavoriteBtn")
        self.btn_favorite.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_favorite.setFixedSize(28, 28)
        self.btn_favorite.setIconSize(QSize(18, 18))
        self.btn_favorite.clicked.connect(self._on_favorite_clicked)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        title_row.addWidget(self.report_title)
        title_row.addWidget(self.btn_favorite)
        title_row.addStretch()
        header_layout.addLayout(title_row)

        self.report_description = QLabel()
        self.report_description.setObjectName("ReportDescription")
        header_layout.addWidget(self.report_description)

        self.report_header.setVisible(False)
        content_layout.addWidget(self.report_header)

        # Filter Bar (hidden until report selected)
        self.filter_bar = QWidget()
        self.filter_bar.setObjectName("ReportFilterBar")
        # Run Report follows the filters directly, wrapping below them
        # rather than widening the screen on a narrow window (#611).
        filter_layout = FlowLayout(self.filter_bar)
        filter_layout.setContentsMargins(12, 10, 12, 10)

        self.filter_widget = FilterWidget()
        filter_layout.addWidget(self.filter_widget)

        self.btn_run = QPushButton("")
        self.btn_run.setObjectName("RunReportBtn")
        self.btn_run.clicked.connect(self.run_report)
        self.btn_run.setEnabled(False)
        self.btn_run.setCursor(Qt.CursorShape.PointingHandCursor)
        filter_layout.addWidget(self.btn_run)

        self.filter_bar.setVisible(False)
        content_layout.addWidget(self.filter_bar)

        # Summary Row (hidden until data loaded with summary cards, #543)
        self.summary_container = QWidget()
        self.summary_container.setObjectName("ReportSummaryContainer")
        self.summary_layout = FlowLayout(self.summary_container, spacing=12)
        self.summary_layout.setContentsMargins(12, 6, 12, 10)
        summary_sp = self.summary_container.sizePolicy()
        summary_sp.setHeightForWidth(True)
        self.summary_container.setSizePolicy(summary_sp)
        self.summary_container.setVisible(False)
        self._summary_cards: list[QWidget] = []
        content_layout.addWidget(self.summary_container)

        # Content Stack (empty state / data table)
        self.content_stack = QStackedWidget()
        self.content_stack.setObjectName("ReportContentStack")

        # Page 0: Empty State -- the shared EmptyStateWidget (#254) instead
        # of this screen's own custom-painted icon + label pair.
        self.empty_state_widget = EmptyStateWidget(Icons.REPORTS)
        self.content_stack.addWidget(self.empty_state_widget)

        # Page 1: Data Table + pinned totals row
        table_container = QWidget()
        table_layout = QVBoxLayout(table_container)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(0)

        self.table_view = _ReportTableView()
        self.table_view.setObjectName("ReportDataView")
        self.table_model = PandasModel()
        self.table_view.setModel(self.table_model)
        # Report columns vary per report type (different reports have
        # different columns entirely), so there's no fixed per-column map to
        # apply -- but the previous combination of Interactive (fixed once,
        # from often-empty initial content) + stretchLastSection (forcing
        # whichever column is last to bloat regardless of its content) meant
        # every report's "detail" column looked bare while a short column
        # like TYPE or STATUS absorbed all the extra width. ResizeToContents
        # sizes every column to its real, current content instead.
        self.table_view.horizontalHeader().setStretchLastSection(False)
        self.table_view.horizontalHeader().setMinimumSectionSize(80)
        self.table_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.horizontalHeader().sectionResized.connect(self._on_table_column_resized)
        table_layout.addWidget(self.table_view, 1)

        self.totals_view = QTableView()
        self.totals_view.setObjectName("ReportTotalsView")
        self.totals_model = PandasModel()
        self.totals_view.setModel(self.totals_model)
        self.totals_view.horizontalHeader().setVisible(False)
        self.totals_view.verticalHeader().setVisible(False)
        self.totals_view.verticalHeader().setDefaultSectionSize(34)
        self.totals_view.horizontalHeader().setStretchLastSection(False)
        self.totals_view.horizontalHeader().setMinimumSectionSize(80)
        self.totals_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.totals_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.totals_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.totals_view.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.totals_view.setSelectionMode(QTableView.SelectionMode.NoSelection)
        self.totals_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.totals_view.setFixedHeight(36)
        self.totals_view.setVisible(False)
        self.table_view.horizontalScrollBar().valueChanged.connect(self.totals_view.horizontalScrollBar().setValue)
        table_layout.addWidget(self.totals_view)

        self.content_stack.addWidget(table_container)

        self.content_stack.setCurrentIndex(0)
        content_layout.addWidget(self.content_stack, 1)

        # Pagination
        self.pagination = PaginationWidget()
        self.pagination.page_changed.connect(self._on_page_changed)
        self.pagination.setVisible(False)
        content_layout.addWidget(self.pagination)

        # Action Bar (hidden until data exists)
        self.action_bar = QWidget()
        self.action_bar.setObjectName("ReportActionBar")
        action_layout = QHBoxLayout(self.action_bar)
        action_layout.setContentsMargins(12, 10, 12, 10)

        self.row_count_label = QLabel()
        self.row_count_label.setObjectName("ReportRowCount")
        action_layout.addWidget(self.row_count_label)

        # Export buttons wrap onto a second row instead of being squeezed
        # below their labels on narrow windows / large text (#611); the
        # container takes the spare width and keeps them right-aligned.
        export_buttons = QWidget()
        export_buttons.setObjectName("ReportExportButtons")
        export_layout = FlowLayout(export_buttons, align_right=True)
        export_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.addWidget(export_buttons, 1)

        self.btn_print = QPushButton("")
        self.btn_print.setObjectName("ReportPrintBtn")
        self.btn_print.clicked.connect(self.print_report)
        self.btn_print.setCursor(Qt.CursorShape.PointingHandCursor)
        export_layout.addWidget(self.btn_print)

        self.btn_export_excel = QPushButton("")
        self.btn_export_excel.setObjectName("ReportExportExcelBtn")
        self.btn_export_excel.clicked.connect(self.export_excel)
        self.btn_export_excel.setCursor(Qt.CursorShape.PointingHandCursor)
        export_layout.addWidget(self.btn_export_excel)

        self.btn_export_pdf = QPushButton("")
        self.btn_export_pdf.setObjectName("ReportExportPdfBtn")
        self.btn_export_pdf.clicked.connect(self.export_pdf)
        self.btn_export_pdf.setCursor(Qt.CursorShape.PointingHandCursor)
        export_layout.addWidget(self.btn_export_pdf)

        self.btn_email = QPushButton("")
        self.btn_email.setObjectName("ReportEmailBtn")
        self.btn_email.clicked.connect(self.email_report)
        self.btn_email.setCursor(Qt.CursorShape.PointingHandCursor)
        export_layout.addWidget(self.btn_email)

        self.action_bar.setVisible(False)
        content_layout.addWidget(self.action_bar)

        splitter.addWidget(content)
        splitter.setSizes([280, 720])
        splitter.setHandleWidth(1)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        sidebar.setMinimumWidth(260)
        # Without explicit stretch factors, a plain QSplitter keeps its
        # panels' proportional ratio as the window resizes -- on a large
        # monitor that stretched a panel whose content is short labels
        # into far more width than it needs, starving the report content
        # pane (the one that actually needs the room) of extra space (#286).
        sidebar.setMaximumWidth(340)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        main_layout.addWidget(splitter, 1)

        # Loading overlay
        self._overlay = LoadingOverlay(self)

        # Apply translations
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t()."""
        self.sidebar_title.setText(_t("report_viewer.sidebar_title"))
        self.btn_run.setText(_t("report_viewer.btn_run"))
        self.empty_state_widget.set_title(_t("report_viewer.empty_title"))
        self.empty_state_widget.set_subtitle(_t("report_viewer.empty_subtitle"))
        self.btn_print.setText(_t("common.print"))
        self.btn_export_excel.setText(_t("report_viewer.btn_excel"))
        self.btn_export_pdf.setText(_t("report_viewer.btn_pdf"))
        self.btn_email.setText(_t("common.email"))
        if self.current_report is not None:
            self.report_title.setText(self.current_report.name.replace("&&", "&"))
            self.report_description.setText(category_label(self.current_report.category))
            self._update_favorite_button()
            self._rebuild_current_filters_preserving_values()
            if not self.summary_container.isHidden():
                self._update_summary_cards()
            if not self.totals_view.isHidden():
                self._update_totals_row()
        # Category and report names are drawn in the current language (#541)
        self._rebuild_sidebar()

    def showEvent(self, event) -> None:
        """Ensure splitter sizes and layouts are properly computed on display."""
        super().showEvent(event)
        # The VAT setting is changed on the Settings screen, so coming back
        # here is the moment VAT-only reports must appear or disappear (#541).
        if TaxService.is_vat_active() != self._sidebar_vat_active:
            self._rebuild_sidebar()
        sizes = self.splitter.sizes()
        if sizes and sizes[0] < 260:
            remaining = sum(sizes) - 280
            self.splitter.setSizes([280, max(remaining, 100)])
        if self.layout() is not None:
            self.layout().activate()

    # ------------------------------------------------------------------
    # Sidebar construction
    # ------------------------------------------------------------------

    def _get_favorite_ids(self) -> list[str]:
        """Return the list of favorited report IDs from ConfigService (#542)."""
        val = ConfigService.get("favorite_reports")
        if isinstance(val, list):
            return [str(x) for x in val]
        return []

    def _create_nav_button(self, report, is_starred: bool = False) -> QPushButton:
        """Create a report item button for the sidebar navigation."""
        btn = _WrappingNavButton(report.name)
        btn.setObjectName("ReportNavItem")
        btn.setToolTip(report.name.replace("&&", "&"))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setProperty("report_id", report.id)
        btn.setCheckable(True)
        btn.setAutoExclusive(True)
        if is_starred:
            tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
            btn.setIcon(Icons.get(Icons.STAR_FILLED, tokens["WARNING"]))
            btn.setIconSize(QSize(14, 14))
        btn.clicked.connect(lambda checked, r=report.id: self._on_nav_clicked(r))
        btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        btn.customContextMenuRequested.connect(
            lambda pos, r_id=report.id, b=btn: self._show_nav_context_menu(r_id, pos, b)
        )
        return btn

    def _update_favorite_button(self) -> None:
        """Update header favorite button icon and tooltip for current report (#542)."""
        if self.current_report is None:
            return
        is_fav = self.current_report.id in self._get_favorite_ids()
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        if is_fav:
            self.btn_favorite.setIcon(Icons.get(Icons.STAR_FILLED, tokens["WARNING"]))
            self.btn_favorite.setToolTip(_t("reports.favorite_remove"))
        else:
            self.btn_favorite.setIcon(Icons.get(Icons.STAR_OUTLINE, tokens["TEXT_SECONDARY"]))
            self.btn_favorite.setToolTip(_t("reports.favorite_add"))

    def _on_favorite_clicked(self) -> None:
        """Toggle favorite status of the currently open report."""
        if self.current_report is not None:
            self._toggle_favorite_by_id(self.current_report.id)

    def _toggle_favorite_by_id(self, report_id: str) -> None:
        """Add or remove report_id from favorites, persist to ConfigService, and refresh UI (#542)."""
        fav_ids = self._get_favorite_ids()
        if report_id in fav_ids:
            fav_ids.remove(report_id)
        else:
            fav_ids.append(report_id)
        ConfigService.set("favorite_reports", fav_ids)
        if self.current_report and self.current_report.id == report_id:
            self._update_favorite_button()
        self._rebuild_sidebar()

    def _show_nav_context_menu(self, report_id: str, pos, button: QPushButton) -> None:
        """Show context menu on a sidebar report button to toggle its favorite status (#542)."""
        fav_ids = self._get_favorite_ids()
        is_fav = report_id in fav_ids
        action_text = _t("reports.favorite_remove") if is_fav else _t("reports.favorite_add")
        action_icon = Icons.STAR_OUTLINE if is_fav else Icons.STAR_FILLED
        menu = build_menu(
            [
                MenuAction(
                    label=action_text,
                    icon=action_icon,
                    color_token="WARNING",
                    callback=lambda: self._toggle_favorite_by_id(report_id),
                ),
            ],
            parent=self,
        )
        menu.exec(button.mapToGlobal(pos))

    def _rebuild_sidebar(self) -> None:
        """Replace the report list with a fresh one in the current language.

        Setting a new scroll-area widget deletes the old list, so no stale
        buttons linger. The selected report stays selected.
        """
        nav_container = QWidget()
        nav_container.setObjectName("ReportNavContainer")
        self._nav_layout = QVBoxLayout(nav_container)
        self._nav_layout.setContentsMargins(12, 8, 12, 12)
        self._nav_layout.setSpacing(4)

        self._populate_sidebar()
        self._nav_layout.addStretch()
        self._nav_scroll.setWidget(nav_container)

        if self.current_report is not None:
            selected = [
                btn
                for btn in nav_container.findChildren(QPushButton, "ReportNavItem")
                if btn.property("report_id") == self.current_report.id
            ]
            if selected:
                selected[0].setChecked(True)
            else:
                # e.g. a VAT report left open when VAT was turned off
                self._close_report()

    def _close_report(self) -> None:
        """Go back to the 'pick a report' state, with no report open."""
        self._report_generation += 1
        self.current_report = None
        self.report_header.setVisible(False)
        self.filter_bar.setVisible(False)
        self.btn_run.setEnabled(False)
        self._overlay.hide_loading()
        self._full_df = pd.DataFrame()
        self.table_model.set_data(pd.DataFrame())
        self._clear_totals_row()
        self.content_stack.setCurrentIndex(0)
        self.action_bar.setVisible(False)
        self.pagination.setVisible(False)

    def _populate_sidebar(self) -> None:
        """Build category sections with report buttons, with Favorites at the top (#542)."""
        vat_active = self._sidebar_vat_active = TaxService.is_vat_active()
        rendered_any = False

        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.services.report_service import ReportService

        current_user = AuthService.get_current_user()
        if current_user is not None and getattr(current_user, "role_id", None) is not None:
            allowed_reports = set(ReportService.available_reports(current_user))
        else:
            allowed_reports = None

        fav_ids = set(self._get_favorite_ids())
        fav_reports = []
        for r_id in self._get_favorite_ids():
            r = self.registry.get_report_by_id(r_id)
            if r and (not getattr(r, "requires_vat", False) or vat_active):
                if allowed_reports is not None and r not in allowed_reports:
                    continue
                fav_reports.append(r)

        # ── 1. Favorites Group (top of sidebar, #542) ──
        if fav_reports:
            cat_row = QHBoxLayout()
            cat_row.setContentsMargins(6, 8, 6, 4)

            cat_label = QLabel(category_label(CATEGORY_FAVORITES))
            cat_label.setObjectName("ReportCategoryLabel")
            cat_row.addWidget(cat_label)

            cat_row.addStretch()

            count_badge = QLabel(str(len(fav_reports)))
            count_badge.setObjectName("ReportCategoryCount")
            count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            count_badge.setFixedWidth(24)
            cat_row.addWidget(count_badge)

            self._nav_layout.addLayout(cat_row)

            for report in fav_reports:
                btn = self._create_nav_button(report, is_starred=True)
                self._nav_layout.addWidget(btn)

            rendered_any = True

        # ── 2. Standard Business Categories ──
        categories = self.registry.get_all_categories()
        for category in categories:
            all_reports = self.registry.get_reports_by_category(category)
            # Filter out VAT-only reports when VAT is not active and reports not permitted
            reports = [
                r
                for r in all_reports
                if (not getattr(r, "requires_vat", False) or vat_active)
                and (allowed_reports is None or r in allowed_reports)
            ]
            if not reports:
                continue

            # Category header row: label + count badge
            if rendered_any:
                self._nav_layout.addSpacing(8)
            rendered_any = True

            cat_row = QHBoxLayout()
            cat_row.setContentsMargins(6, 8, 6, 4)

            cat_label = QLabel(category_label(category))
            cat_label.setObjectName("ReportCategoryLabel")
            cat_row.addWidget(cat_label)

            cat_row.addStretch()

            count_badge = QLabel(str(len(reports)))
            count_badge.setObjectName("ReportCategoryCount")
            count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            count_badge.setFixedWidth(24)
            cat_row.addWidget(count_badge)

            self._nav_layout.addLayout(cat_row)

            # Report item buttons
            for report in reports:
                btn = self._create_nav_button(report, is_starred=(report.id in fav_ids))
                self._nav_layout.addWidget(btn)

    def _rebuild_current_filters_preserving_values(self) -> None:
        """Rebuild filter controls in the active language while preserving selections."""
        if self.current_report is None:
            return
        from PyQt6.QtCore import QDate

        previous = self.filter_widget.get_filter_values()
        period_state = {}
        period_inp = self.filter_widget.inputs.get("period")
        if period_inp and "month_combo" in period_inp:
            period_state = {
                "month": period_inp["month_combo"].currentData(),
                "quarter": period_inp["quarter_combo"].currentData(),
                "year": period_inp["year_combo"].currentData(),
            }
        self.filter_widget.build_filters(self.current_report.get_filter_definitions())
        for name, val in previous.items():
            inp = self.filter_widget.inputs.get(name)
            if not inp:
                continue
            if inp.get("type") == "combo":
                combo = inp["widget"]
                idx = combo.findData(val)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                if name == "period" and period_state:
                    for key, combo_key in (
                        ("month", "month_combo"),
                        ("quarter", "quarter_combo"),
                        ("year", "year_combo"),
                    ):
                        if combo_key in inp and period_state.get(key) is not None:
                            c = inp[combo_key]
                            i = c.findData(period_state[key])
                            if i >= 0:
                                c.setCurrentIndex(i)
            elif inp.get("type") == "date_range" and isinstance(val, dict):
                start_d = val.get("start")
                end_d = val.get("end")
                picker = inp.get("picker")
                if picker is not None and start_d is not None and end_d is not None:
                    picker.set_range(start_d, end_d)
                elif start_d is not None and end_d is not None:
                    inp["start"].setDate(QDate(start_d.year, start_d.month, start_d.day))
                    inp["end"].setDate(QDate(end_d.year, end_d.month, end_d.day))

    def _on_nav_clicked(self, report_id: str) -> None:
        """Handle sidebar report button click."""
        self._report_generation += 1
        self.current_report = self.registry.get_report_by_id(report_id)
        if not self.current_report:
            return

        # Show header
        self.report_title.setText(self.current_report.name.replace("&&", "&"))
        self.report_description.setText(category_label(self.current_report.category))
        self._update_favorite_button()
        self.report_header.setVisible(True)

        # Show filter bar
        self.filter_widget.build_filters(self.current_report.get_filter_definitions())
        self.btn_run.setEnabled(True)
        self.filter_bar.setVisible(True)

        # Reset content to empty state
        self._overlay.hide_loading()
        self._full_df = pd.DataFrame()
        self.table_model.set_data(pd.DataFrame())
        self._clear_totals_row()
        self.content_stack.setCurrentIndex(0)
        self.action_bar.setVisible(False)
        self.pagination.setVisible(False)
        self._clear_summary_cards()

    # ------------------------------------------------------------------
    # Summary cards (#543)
    # ------------------------------------------------------------------

    def _clear_summary_cards(self) -> None:
        """Clear all cards from the summary row and hide the container (#543)."""
        for card in self._summary_cards:
            self.summary_layout.removeWidget(card)
            card.deleteLater()
        self._summary_cards.clear()
        self.summary_container.setVisible(False)

    def _update_summary_cards(self) -> None:
        """Render KPI summary cards computed from self._full_df (#543)."""
        self._clear_summary_cards()

        if self.current_report is None or self._full_df is None or self._full_df.empty:
            return

        cards_data = self.current_report.get_summary(self._full_df)
        if not cards_data:
            return

        from cbpos.ui.widgets.info_card import InfoCard

        for card_info in cards_data:
            card = InfoCard(
                title=card_info.get("title", ""),
                value=card_info.get("value", ""),
                icon_name=card_info.get("icon", Icons.REPORTS),
                color=card_info.get("color"),
            )
            self.summary_layout.addWidget(card)
            self._summary_cards.append(card)

        self.summary_container.setVisible(True)

    # ------------------------------------------------------------------
    # Report execution
    # ------------------------------------------------------------------

    def run_report(self):
        """Run the currently selected report in a background thread using the active filter values."""
        if not self.current_report:
            return

        self._report_generation += 1
        generation = self._report_generation
        filters = self.filter_widget.get_filter_values()

        self._overlay.show_loading(_t("report_viewer.generating"))
        self.btn_run.setEnabled(False)

        from cbpos.core.services.auth_service import AuthService

        current_user = AuthService.get_current_user()
        self._report_worker = ReportWorker(
            self.current_report,
            filters,
            user=current_user,
            generation=generation,
        )
        self._report_worker.result.connect(self._on_report_finished)
        self._report_worker.error.connect(self._on_report_error)
        start_background_job(self._report_worker)

    def _on_report_finished(self, df: pd.DataFrame):
        sender = self.sender()
        if isinstance(sender, ReportWorker) and sender.generation != self._report_generation:
            return

        self._overlay.hide_loading()
        self.btn_run.setEnabled(True)
        self._full_df = df
        has_data = not df.empty

        if has_data:
            self.pagination.set_total(len(df))
            self._show_current_page()
            self._update_totals_row()
            self.content_stack.setCurrentIndex(1)
            row_count = len(df)
            self.row_count_label.setText(_t("common.row_count", count=row_count))
            self.action_bar.setVisible(True)
            self._update_summary_cards()
        else:
            self.table_model.set_data(df)
            self._clear_totals_row()
            self.content_stack.setCurrentIndex(0)
            self.action_bar.setVisible(False)
            self.pagination.setVisible(False)
            self._clear_summary_cards()
            QMessageBox.information(
                self,
                _t("report_viewer.report_title"),
                _t("report_viewer.no_data"),
            )

    def _clear_totals_row(self) -> None:
        """Clear and hide the pinned totals row."""
        self.table_view.set_min_column_widths({})
        self.totals_model.set_data(pd.DataFrame())
        self.totals_view.setVisible(False)

    def _update_totals_row(self) -> None:
        """Populate and align the pinned totals row from ``self._full_df``."""
        render_hints = self.current_report.get_render_hints() if self.current_report else {}
        result = compute_pinned_totals(self._full_df, render_hints, _t("report_viewer.totals_label"))
        if result is None:
            self._clear_totals_row()
            return

        totals_df, totals_hints = result
        self.totals_model.set_data(totals_df, render_hints=totals_hints)
        self.totals_view.setVisible(True)
        # Ensure main table columns never shrink narrower than the bold totals label/sum.
        self.totals_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        min_widths = {
            col: self.totals_view.sizeHintForColumn(col) + 4 for col in range(self.totals_model.columnCount())
        }
        self.totals_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table_view.set_min_column_widths(min_widths)
        self.table_view.resizeColumnsToContents()
        self._sync_totals_columns()
        row_h = max(self.totals_view.rowHeight(0), 34)
        self.totals_view.setFixedHeight(row_h + 2)

    def _on_table_column_resized(self, logical_index: int, _old_size: int, new_size: int) -> None:
        if self.totals_view.isVisible() and logical_index < self.totals_model.columnCount():
            self.totals_view.setColumnWidth(logical_index, new_size)

    def _sync_totals_columns(self) -> None:
        for col in range(self.totals_model.columnCount()):
            self.totals_view.setColumnWidth(col, self.table_view.columnWidth(col))

    def _show_current_page(self) -> None:
        """Display the current page slice of the full DataFrame."""
        start = self.pagination.start_index
        end = self.pagination.end_index
        page_df = self._full_df.iloc[start:end].reset_index(drop=True)
        render_hints = self.current_report.get_render_hints() if self.current_report else {}
        self.table_model.set_data(page_df, render_hints=render_hints)
        if self.totals_view.isVisible():
            self._sync_totals_columns()

    def _on_page_changed(self, _page: int) -> None:
        self._show_current_page()

    def _on_report_error(self, error_msg: str):
        sender = self.sender()
        if isinstance(sender, ReportWorker) and sender.generation != self._report_generation:
            return

        self._overlay.hide_loading()
        self.btn_run.setEnabled(True)
        QMessageBox.critical(self, _t("common.error"), _t("report_viewer.generation_failed", error=error_msg))

    # ------------------------------------------------------------------
    # Export / Print / Email
    # ------------------------------------------------------------------

    def export_excel(self) -> None:
        """Prompt for a save path and export the full report DataFrame to Excel."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        if self._full_df.empty:
            return

        filename, _ = QFileDialog.getSaveFileName(
            self, _t("report_viewer.save_excel_title"), "", _t("report_viewer.excel_filter")
        )
        if filename:
            self._start_export(self._full_df, filename, "excel")

    def export_pdf(self) -> None:
        """Prompt for a save path and export the full report DataFrame to PDF."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        if self._full_df.empty:
            return

        filename, _ = QFileDialog.getSaveFileName(
            self, _t("report_viewer.save_pdf_title"), "", _t("report_viewer.pdf_filter")
        )
        if filename:
            self._start_export(self._full_df, filename, "pdf")

    def _start_export(self, df: pd.DataFrame, filepath: str, fmt: str) -> None:
        """Run export in background thread."""
        self._set_export_buttons_enabled(False)
        self._overlay.show_loading(_t("report_viewer.exporting"))

        self._export_worker = ExportWorker(
            self.export_service,
            df,
            filepath,
            self.current_report.name,
            fmt,
        )
        self._export_worker.result.connect(self._on_export_finished)
        self._export_worker.error.connect(self._on_export_error)
        start_background_job(self._export_worker)

    def _on_export_finished(self, message: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(True)
        QMessageBox.information(self, _t("common.success"), message)

    def _on_export_error(self, error_msg: str) -> None:
        from cbpos.core.utils.paths import format_export_error

        self._overlay.hide_loading()
        self._set_export_buttons_enabled(True)
        msg = format_export_error(error_msg)
        QMessageBox.critical(self, _t("common.error"), _t("report_viewer.export_failed", error=msg))

    def _set_export_buttons_enabled(self, enabled: bool) -> None:
        self.btn_export_excel.setEnabled(enabled)
        self.btn_export_pdf.setEnabled(enabled)
        self.btn_print.setEnabled(enabled)
        self.btn_email.setEnabled(enabled)

    def print_report(self) -> None:
        """Ask for a printer, then lay out and print the full report off the UI thread (#643)."""
        from PyQt6.QtPrintSupport import QPrintDialog, QPrinter

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        df = self._full_df
        if df.empty or self.current_report is None:
            return

        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dialog = QPrintDialog(printer, self)
        if dialog.exec() != QPrintDialog.DialogCode.Accepted:
            return

        self._set_export_buttons_enabled(False)
        self._overlay.show_loading(_t("report_viewer.printing"))

        self._print_report_name = self.current_report.name
        self._print_worker = ReportPrintWorker(
            printer,
            df,
            _t("report_viewer.print_title", name=self.current_report.name),
            _t("report_viewer.generated_on"),
        )
        self._print_worker.result.connect(self._on_print_finished)
        self._print_worker.error.connect(self._on_print_error)
        start_background_job(self._print_worker)

    def _on_print_finished(self) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(True)
        QMessageBox.information(self, _t("common.print"), _t("report_viewer.print_sent", name=self._print_report_name))

    def _on_print_error(self, error_msg: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(True)
        QMessageBox.critical(self, _t("common.error"), _t("report_viewer.print_failed", error=error_msg))

    def email_report(self) -> None:
        """Ask for a recipient, then export the report to PDF and email it off the UI thread (#643)."""
        from PyQt6.QtWidgets import QInputDialog

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.config_service import ConfigService
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        df = self._full_df
        if df.empty or self.current_report is None:
            return

        default_email = ConfigService.get_all().get("admin_email", "")
        email, ok = QInputDialog.getText(
            self,
            _t("report_viewer.email_title"),
            _t("report_viewer.email_prompt"),
            text=default_email,
        )
        email = email.strip()
        if not ok or not email:
            return

        report_name = self.current_report.name
        self._set_export_buttons_enabled(False)
        self._overlay.show_loading(_t("report_viewer.email_sending"))

        self._email_worker = ReportEmailWorker(
            self.export_service,
            df,
            report_name,
            email,
            f"{_t('report_viewer.email_subject_prefix')}: {report_name}",
            _t("report_viewer.email_body", report_name=report_name),
        )
        self._email_worker.result.connect(self._on_email_sent)
        self._email_worker.error.connect(self._on_email_error)
        start_background_job(self._email_worker)

    def _on_email_sent(self, recipient: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(True)
        QMessageBox.information(self, _t("common.email"), _t("report_viewer.email_sent", email=recipient))

    def _on_email_error(self, stage: str, detail: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(True)
        if stage == ReportEmailWorker.STAGE_NOT_CONFIGURED:
            message = _t("report_viewer.email_not_configured")
        elif stage == ReportEmailWorker.STAGE_EXPORT:
            message = _t("report_viewer.email_prepare_failed", error=detail)
        else:
            message = _t("report_viewer.email_send_failed", error=detail)
        QMessageBox.warning(self, _t("report_viewer.email_failed"), message)
