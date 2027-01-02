"""Report viewer view: searchable Catalog Hub -> full-width auto-running report view."""

from __future__ import annotations

import weakref
from datetime import datetime
from typing import Any

import pandas as pd
from PyQt6.QtCore import QPoint, QRect, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPalette
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.reports.base_report import CATEGORY_FAVORITES, DATE, TEXT, category_label
from cbpos.core.reports.export_context import (
    ReportExportContext,
    build_report_export_context,
    compute_pinned_totals,
    suggested_filename,
)
from cbpos.core.reports.registry import ReportRegistry
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.export_service import ExportService
from cbpos.core.services.tax_service import TaxService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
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

__all__ = ["ReportViewer", "ReportWorker", "compute_pinned_totals"]


class ReportWorker(QThread):
    """Background thread for report generation to avoid freezing the UI."""

    result = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, report, filters, user=None, generation: int = 0, filter_summary: str = ""):
        """Initialize the worker with a report instance, filter values, and executing user."""
        super().__init__()
        self.finished.connect(self.deleteLater)
        self.report = report
        self.filters = filters
        self.user = user
        self.generation = generation
        self.filter_summary = filter_summary

    def run(self):
        """Generate the report's DataFrame via ReportService and emit result or error."""
        try:
            from cbpos.core.services.report_service import ReportService

            df = ReportService.run(self.report.id, self.filters, user=self.user)
            self.result.emit(df)
        except Exception as e:
            self.error.emit(str(e))


class _ReportCardButton(QPushButton):
    """Catalog Hub card button with wrapped title, category label, and clickable star toggle."""

    star_toggled = pyqtSignal()

    _LEFT_PAD = 14
    _RIGHT_PAD = 40  # clearance for top-right star hit target
    _TOP_PAD = 12
    _BOTTOM_PAD = 12
    _LINE_GAP = 6
    _STAR_SIZE = 26

    def __init__(
        self,
        report_name: str,
        category_text: str,
        is_starred: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(report_name, parent)
        self._category_text = category_text
        self._is_starred = is_starred
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.refresh_star_icon()

    def refresh_star_icon(self) -> None:
        """Keep button icon populated when starred (preserves theme contrast & test contract)."""
        if self._is_starred:
            tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
            self.setIcon(Icons.get(Icons.STAR_FILLED, tokens["WARNING"]))
            self.setIconSize(QSize(14, 14))
        else:
            self.setIcon(QIcon())

    def _title_font(self) -> QFont:
        f = QFont(self.font())
        f.setBold(True)
        return f

    def _category_font(self) -> QFont:
        f = QFont(self.font())
        if f.pointSize() > 2:
            f.setPointSize(max(f.pointSize() - 1, 9))
        elif f.pixelSize() > 2:
            f.setPixelSize(max(f.pixelSize() - 2, 11))
        return f

    def _star_rect(self) -> QRect:
        return QRect(self.width() - self._STAR_SIZE - 8, 8, self._STAR_SIZE, self._STAR_SIZE)

    def hasHeightForWidth(self) -> bool:
        """Card height adapts when the grid column width changes."""
        return True

    def heightForWidth(self, width: int) -> int:
        """Return total height needed for wrapped title, gap, and category line."""
        from PyQt6.QtGui import QFontMetrics

        text_w = max(width - self._LEFT_PAD - self._RIGHT_PAD, 80)
        title_fm = QFontMetrics(self._title_font())
        cat_fm = QFontMetrics(self._category_font())
        title_rect = title_fm.boundingRect(
            QRect(0, 0, text_w, 10_000),
            Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft,
            self.text().replace("&&", "&"),
        )
        content_h = title_rect.height() + self._LINE_GAP + cat_fm.height()
        return max(74, content_h + self._TOP_PAD + self._BOTTOM_PAD)

    def sizeHint(self) -> QSize:
        width = self.width() if self.width() > 60 else 280
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        width = self.width() if self.width() > 60 else 240
        return QSize(200, self.heightForWidth(width))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.updateGeometry()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._star_rect().contains(event.position().toPoint()):
            self.star_toggled.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        """Paint QSS card chrome, wrapped title, subtle category subtitle, and star icon."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        text_color = opt.palette.color(QPalette.ColorRole.ButtonText)
        opt.text = ""
        opt.icon = QIcon()
        self.style().drawControl(QStyle.ControlElement.CE_PushButtonBevel, opt, painter, self)

        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        content_w = max(self.width() - self._LEFT_PAD - self._RIGHT_PAD, 40)

        title_font = self._title_font()
        title_text = self.text().replace("&&", "&")
        painter.setFont(title_font)
        painter.setPen(text_color)
        title_rect = painter.fontMetrics().boundingRect(
            QRect(self._LEFT_PAD, self._TOP_PAD, content_w, 10_000),
            Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft,
            title_text,
        )
        painter.drawText(
            QRect(self._LEFT_PAD, self._TOP_PAD, content_w, title_rect.height()),
            Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            title_text,
        )

        cat_y = self._TOP_PAD + title_rect.height() + self._LINE_GAP
        cat_font = self._category_font()
        painter.setFont(cat_font)
        painter.setPen(QColor(tokens["ACCENT"] if self.isChecked() else tokens["TEXT_SECONDARY"]))
        cat_h = painter.fontMetrics().height()
        painter.drawText(
            QRect(self._LEFT_PAD, cat_y, content_w, cat_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._category_text,
        )

        star_rect = self._star_rect()
        icon_rect = QRect(star_rect.x() + 5, star_rect.y() + 5, 16, 16)
        if self._is_starred:
            star_icon = Icons.get(Icons.STAR_FILLED, tokens["WARNING"])
        else:
            star_icon = Icons.get(Icons.STAR_OUTLINE, tokens["TEXT_DISABLED"])
        star_icon.paint(painter, icon_rect, Qt.AlignmentFlag.AlignCenter)


_NON_STRETCH_COLUMNS = frozenset({"Type", "Status", "Scope", "Terminal", "Phone", "Barcode"})


class _ReportTableView(QTableView):
    """QTableView that preserves natural content floors (#261) and fills narrow tables to 100% width."""

    widths_recomputed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._min_column_widths: dict[int, int] = {}
        self._fill_column_widths: dict[int, int] = {}
        self._render_hints: dict[str, Any] = {}
        self._recomputing_fill = False

    def set_min_column_widths(self, widths: dict[int, int]) -> None:
        """Set per-column floor widths so aligned footer labels/sums never truncate."""
        self._min_column_widths = dict(widths)

    def set_render_hints(self, hints: dict[str, Any] | None) -> None:
        """Store active report render hints for semantic column-fill weighting."""
        self._render_hints = dict(hints or {})

    def sizeHintForColumn(self, column: int) -> int:
        """Include aligned totals-row floor and proportional fill width under ResizeToContents."""
        return max(
            super().sizeHintForColumn(column),
            self._min_column_widths.get(column, 0),
            self._fill_column_widths.get(column, 0),
        )

    def recompute_fill_widths(self) -> None:
        """Distribute viewport slack proportionally when natural column widths fit inside viewport."""
        if self._recomputing_fill:
            return
        model = self.model()
        if model is None:
            return
        col_count = model.columnCount()
        avail = self.viewport().width()
        if col_count == 0 or avail <= 0:
            return

        self._recomputing_fill = True
        try:
            header = self.horizontalHeader()
            min_sec = header.minimumSectionSize()
            col_defs = self._render_hints.get("columns") or {}
            color_col = self._render_hints.get("color_column")

            self._fill_column_widths = {}
            natural: dict[int, int] = {}
            weights: dict[int, float] = {}
            has_weighted_text = False

            for c in range(col_count):
                col_name = (
                    str(model._data.columns[c]) if hasattr(model, "_data") and c < len(model._data.columns) else ""
                )
                hdr_w = header.sectionSizeHint(c)
                cell_w = super().sizeHintForColumn(c)
                tot_w = self._min_column_widths.get(c, 0)
                natural[c] = max(min_sec, hdr_w, cell_w, tot_w)

                col_type = (col_defs.get(col_name) or {}).get("type")
                if col_name == color_col or col_name in _NON_STRETCH_COLUMNS:
                    weights[c] = 0.0
                elif col_type == TEXT:
                    weights[c] = 3.0
                    has_weighted_text = True
                elif col_type == DATE:
                    weights[c] = 0.8
                else:
                    weights[c] = 1.0

            if not has_weighted_text:
                for c in range(col_count):
                    col_name = (
                        str(model._data.columns[c]) if hasattr(model, "_data") and c < len(model._data.columns) else ""
                    )
                    if (col_defs.get(col_name) or {}).get("type") == DATE:
                        weights[c] = 1.5

            total_nat = sum(natural.values())
            if total_nat >= avail:
                self._fill_column_widths = {}
            else:
                if sum(weights.values()) <= 0.0:
                    weights = dict.fromkeys(range(col_count), 1.0)
                total_w = sum(weights.values())
                slack = avail - total_nat
                fill: dict[int, int] = {}
                assigned = 0
                best_col = max(range(col_count), key=lambda c: weights[c])
                for c in range(col_count):
                    if weights[c] <= 0.0:
                        fill[c] = natural[c]
                        assigned += fill[c]
                    else:
                        add = int(slack * (weights[c] / total_w))
                        fill[c] = natural[c] + add
                        assigned += fill[c]
                remainder = avail - assigned
                if remainder != 0:
                    fill[best_col] = max(natural[best_col], fill[best_col] + remainder)
                self._fill_column_widths = fill

            self.resizeColumnsToContents()
            self.widths_recomputed.emit()
        finally:
            self._recomputing_fill = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.recompute_fill_widths()


class ReportViewer(QWidget):
    """Catalog Hub -> Full-Width Report viewer with instant auto-run and live filter reload."""

    open_email_settings_requested = pyqtSignal()

    def __init__(self):
        """Initialize the view, register language/theme callbacks, and build the UI."""
        super().__init__()
        self.setObjectName("ReportViewer")
        self.registry = ReportRegistry()
        self.export_service = ExportService()
        self.current_report = None
        self._full_df = pd.DataFrame()
        self._result_filters: dict[str, Any] = {}
        self._result_filter_summary: str = ""
        self._result_stale: bool = False
        self._report_generation = 0
        self._hub_category = "all"
        self._sidebar_vat_active: bool | None = None
        self._sidebar_feature_snapshot: tuple[tuple[str, bool], ...] | None = None
        self._empty_state_mode = "idle"  # "idle" | "no_data" | "error"
        self._last_error_msg = ""
        self._live_status_state = "ready"
        self._last_updated_time = ""
        self.hub_empty_search_label: QLabel | None = None

        self._filter_reload_timer = QTimer(self)
        self._filter_reload_timer.setSingleShot(True)
        self._filter_reload_timer.setInterval(180)
        self._filter_reload_timer.timeout.connect(self.run_report)

        self.init_ui()

        register_language_callback(self.retranslate_ui, owner=self)

        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            viewer = self_ref()
            if viewer is not None:
                viewer._refresh_theme_icons()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)

    def init_ui(self):
        """Build the stacked Catalog Hub and full-width report detail layout."""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self.main_stack = QStackedWidget()
        self.main_stack.setObjectName("ReportMainStack")

        # ── PAGE 0: Catalog Hub ──
        self.hub_page = QWidget()
        self.hub_page.setObjectName("ReportHubPage")
        self.hub_page.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        hub_layout = QVBoxLayout(self.hub_page)
        hub_layout.setContentsMargins(0, 0, 0, 0)
        hub_layout.setSpacing(0)

        hub_header = QWidget()
        hub_header.setObjectName("ReportHubHeader")
        hub_header_layout = QHBoxLayout(hub_header)
        hub_header_layout.setContentsMargins(24, 16, 24, 12)
        hub_header_layout.setSpacing(16)

        hub_title_col = QVBoxLayout()
        hub_title_col.setContentsMargins(0, 0, 0, 0)
        hub_title_col.setSpacing(2)

        self.hub_title = QLabel()
        self.hub_title.setObjectName("ReportHubTitle")
        self.hub_subtitle = QLabel()
        self.hub_subtitle.setObjectName("ReportHubSubtitle")
        self.hub_subtitle.setWordWrap(True)
        hub_title_col.addWidget(self.hub_title)
        hub_title_col.addWidget(self.hub_subtitle)
        hub_header_layout.addLayout(hub_title_col, 1)

        self.hub_search = QLineEdit()
        self.hub_search.setObjectName("ReportHubSearch")
        self.hub_search.setClearButtonEnabled(True)
        self.hub_search.setMinimumWidth(240)
        self.hub_search.setMaximumWidth(320)
        self.hub_search.setFixedHeight(34)
        self.hub_search.textChanged.connect(self._on_hub_search_changed)
        hub_header_layout.addWidget(self.hub_search, 0, Qt.AlignmentFlag.AlignVCenter)
        hub_layout.addWidget(hub_header)

        self.hub_cat_bar = QWidget()
        self.hub_cat_bar.setObjectName("ReportHubCategoryBar")
        self._hub_cat_layout = FlowLayout(self.hub_cat_bar, spacing=8)
        self._hub_cat_layout.setContentsMargins(24, 8, 24, 10)
        cat_sp = self.hub_cat_bar.sizePolicy()
        cat_sp.setHeightForWidth(True)
        self.hub_cat_bar.setSizePolicy(cat_sp)
        hub_layout.addWidget(self.hub_cat_bar)

        self._hub_scroll = QScrollArea()
        self._hub_scroll.setObjectName("ReportHubScroll")
        self._hub_scroll.setWidgetResizable(True)
        self._hub_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._hub_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._hub_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        hub_layout.addWidget(self._hub_scroll, 1)

        self.main_stack.addWidget(self.hub_page)

        # ── PAGE 1: Full-Width Report Detail ──
        self.detail_page = QWidget()
        self.detail_page.setObjectName("ReportContentPanel")
        self.detail_page.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        content_layout = QVBoxLayout(self.detail_page)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        # Single-row report header (wraps cleanly on narrow / large-font Tamil screens)
        self.report_header = QWidget()
        self.report_header.setObjectName("ReportHeader")
        header_flow = FlowLayout(self.report_header, spacing=10, space_between=True)
        header_flow.setContentsMargins(16, 10, 16, 10)
        rh_sp = self.report_header.sizePolicy()
        rh_sp.setHeightForWidth(True)
        self.report_header.setSizePolicy(rh_sp)

        header_left = QWidget()
        header_left.setObjectName("ReportHeaderLeft")
        header_left_layout = QHBoxLayout(header_left)
        header_left_layout.setContentsMargins(0, 0, 0, 0)
        header_left_layout.setSpacing(10)

        self.btn_back = QPushButton()
        self.btn_back.setObjectName("ReportBackBtn")
        self.btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back.setIconSize(QSize(13, 13))
        self.btn_back.clicked.connect(self._close_report)
        header_left_layout.addWidget(self.btn_back)

        self.report_title = QLabel()
        self.report_title.setObjectName("ReportTitle")
        header_left_layout.addWidget(self.report_title)

        self.report_description = QLabel()
        self.report_description.setObjectName("ReportDescription")
        header_left_layout.addWidget(self.report_description)

        self.btn_favorite = QPushButton()
        self.btn_favorite.setObjectName("ReportFavoriteBtn")
        self.btn_favorite.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_favorite.setFixedSize(28, 28)
        self.btn_favorite.setIconSize(QSize(18, 18))
        self.btn_favorite.clicked.connect(self._on_favorite_clicked)
        header_left_layout.addWidget(self.btn_favorite)

        header_flow.addWidget(header_left)

        self.report_switcher = QComboBox()
        self.report_switcher.setObjectName("ReportQuickSwitcher")
        self.report_switcher.setMinimumWidth(180)
        self.report_switcher.setMaximumWidth(420)
        self.report_switcher.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.report_switcher.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.report_switcher.currentIndexChanged.connect(self._on_switcher_changed)
        header_flow.addWidget(self.report_switcher)

        self.report_header.setVisible(False)
        content_layout.addWidget(self.report_header)

        # Filter Bar (transparent containers, auto-run status badge, no Run Report button)
        self.filter_bar = QWidget()
        self.filter_bar.setObjectName("ReportFilterBar")
        filter_layout = FlowLayout(self.filter_bar, spacing=12)
        filter_layout.setContentsMargins(16, 10, 16, 10)
        fb_sp = self.filter_bar.sizePolicy()
        fb_sp.setHeightForWidth(True)
        self.filter_bar.setSizePolicy(fb_sp)

        self.filter_widget = FilterWidget()
        self.filter_widget.filters_changed.connect(self._schedule_auto_run)
        filter_layout.addWidget(self.filter_widget)

        self._status_group = QWidget()
        self._status_group.setObjectName("ReportFilterGroup")
        status_layout = QVBoxLayout(self._status_group)
        status_layout.setContentsMargins(0, 16, 0, 0)
        status_layout.setSpacing(0)
        self.lbl_live_status = QLabel()
        self.lbl_live_status.setObjectName("ReportLiveStatus")
        self.lbl_live_status.setProperty("state", "ready")
        self.lbl_live_status.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        status_layout.addWidget(self.lbl_live_status, 0, Qt.AlignmentFlag.AlignVCenter)
        filter_layout.addWidget(self._status_group)

        self.filter_bar.setVisible(False)
        content_layout.addWidget(self.filter_bar)

        # Summary Row (#543) — stretches cards evenly across full width while still wrapping when narrow
        self.summary_container = QWidget()
        self.summary_container.setObjectName("ReportSummaryContainer")
        self.summary_layout = FlowLayout(self.summary_container, spacing=12, stretch_items=True)
        self.summary_layout.setContentsMargins(16, 8, 16, 10)
        summary_sp = self.summary_container.sizePolicy()
        summary_sp.setHeightForWidth(True)
        self.summary_container.setSizePolicy(summary_sp)
        self.summary_container.setVisible(False)
        self._summary_cards: list[QWidget] = []
        content_layout.addWidget(self.summary_container)

        # Content Stack (empty state / data table)
        self.content_stack = QStackedWidget()
        self.content_stack.setObjectName("ReportContentStack")

        self.empty_state_widget = EmptyStateWidget(Icons.REPORTS)
        self.content_stack.addWidget(self.empty_state_widget)

        table_container = QWidget()
        table_layout = QVBoxLayout(table_container)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.setSpacing(0)

        self.table_view = _ReportTableView()
        self.table_view.setObjectName("ReportDataView")
        self.table_model = PandasModel()
        self.table_model.setParent(self.table_view)
        self.table_view.setModel(self.table_model)
        self.table_view.horizontalHeader().setStretchLastSection(False)
        self.table_view.horizontalHeader().setMinimumSectionSize(80)
        self.table_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table_view.setAlternatingRowColors(True)
        self.table_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table_view.verticalHeader().setVisible(False)
        self.table_view.horizontalHeader().sectionResized.connect(self._on_table_column_resized)
        self.table_view.widths_recomputed.connect(self._sync_totals_columns)
        table_layout.addWidget(self.table_view, 1)

        self.totals_view = QTableView()
        self.totals_view.setObjectName("ReportTotalsView")
        self.totals_model = PandasModel()
        self.totals_model.setParent(self.totals_view)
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
        action_layout.setContentsMargins(16, 10, 16, 10)

        self.row_count_label = QLabel()
        self.row_count_label.setObjectName("ReportRowCount")
        action_layout.addWidget(self.row_count_label)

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

        self.main_stack.addWidget(self.detail_page)
        self.main_stack.setCurrentWidget(self.hub_page)
        main_layout.addWidget(self.main_stack, 1)

        # Avoid initial focus ring on hub_search while keeping Tab navigation intact
        self.hub_page.setFocus()

        # Blocking overlay reserved for Print / Export / Email background jobs
        self._overlay = LoadingOverlay(self)

        self.retranslate_ui()

    def _refresh_theme_icons(self) -> None:
        """Refresh themed icons on back button, header star, KPI cards, and hub cards."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        Icons.apply_button_icon(self.btn_back, Icons.BACK, tokens["TEXT_SECONDARY"])
        if self.current_report is not None:
            self._update_favorite_button()
        for card in self._summary_cards:
            if hasattr(card, "refresh_theme"):
                card.refresh_theme()
        for btn in self.findChildren(_ReportCardButton, "ReportNavItem"):
            btn.refresh_star_icon()
            btn.update()

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t()."""
        self.hub_title.setText(_t("report_viewer.hub_title"))
        self.hub_subtitle.setText(_t("report_viewer.hub_subtitle"))
        self.hub_search.setPlaceholderText(_t("report_viewer.search_placeholder"))
        self.btn_back.setText(_t("report_viewer.btn_all_reports"))
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        Icons.apply_button_icon(self.btn_back, Icons.BACK, tokens["TEXT_SECONDARY"])
        self.report_switcher.setToolTip(_t("report_viewer.switch_report_tooltip"))
        self.btn_print.setText(_t("common.print"))
        self.btn_export_excel.setText(_t("report_viewer.btn_excel"))
        self.btn_export_pdf.setText(_t("report_viewer.btn_pdf"))
        self.btn_email.setText(_t("common.email"))

        if self._empty_state_mode == "no_data":
            self.empty_state_widget.set_title(_t("report_viewer.no_data_title"))
            self.empty_state_widget.set_subtitle(_t("report_viewer.no_data"))
        elif self._empty_state_mode == "error":
            self.empty_state_widget.set_title(_t("common.error"))
            self.empty_state_widget.set_subtitle(_t("report_viewer.generation_failed", error=self._last_error_msg))
        else:
            self.empty_state_widget.set_title(_t("report_viewer.empty_title"))
            self.empty_state_widget.set_subtitle(_t("report_viewer.empty_subtitle"))

        if self._live_status_state == "loading":
            self._set_live_status(_t("report_viewer.status_updating"), "loading")
        elif self._live_status_state == "empty":
            self._set_live_status(_t("report_viewer.status_no_data"), "empty")
        elif self._live_status_state == "error":
            self._set_live_status(_t("report_viewer.status_error"), "error")
        elif self._last_updated_time:
            self._set_live_status(_t("report_viewer.status_updated", time=self._last_updated_time), "ready")
        else:
            self._set_live_status("", "ready")

        if self.current_report is not None:
            self.report_title.setText(self.current_report.name.replace("&&", "&"))
            self.report_description.setText(category_label(self.current_report.category))
            self._update_favorite_button()
            self._rebuild_current_filters_preserving_values()
            if not self.summary_container.isHidden():
                self._update_summary_cards()
            if not self.totals_view.isHidden():
                self._update_totals_row()
            if not self._full_df.empty:
                self.row_count_label.setText(_t("common.row_count", count=len(self._full_df)))

        self._rebuild_sidebar()

    def _feature_snapshot(self) -> tuple[tuple[str, bool], ...]:
        from cbpos.core.services.report_service import ReportService

        features = sorted({r.required_feature for r in self.registry._all_reports.values() if r.required_feature})
        return tuple((feat, ReportService.is_feature_enabled(feat)) for feat in features)

    def showEvent(self, event) -> None:
        """Refresh catalog when VAT registration or gated feature flags changed while away."""
        super().showEvent(event)
        if (
            TaxService.is_vat_active() != self._sidebar_vat_active
            or self._feature_snapshot() != self._sidebar_feature_snapshot
        ):
            self._rebuild_sidebar()
        if self.main_stack.currentWidget() is self.hub_page:
            self.hub_page.setFocus(Qt.FocusReason.OtherFocusReason)
        if self.layout() is not None:
            self.layout().activate()

    # ------------------------------------------------------------------
    # Catalog Hub & Quick Switcher
    # ------------------------------------------------------------------

    def _get_favorite_ids(self) -> list[str]:
        """Return the list of favorited report IDs from ConfigService (#542)."""
        val = ConfigService.get("favorite_reports")
        if isinstance(val, list):
            return [str(x) for x in val]
        return []

    def _visible_reports_by_category(self) -> tuple[bool, dict[str, list[Any]], list[Any]]:
        """Return (vat_active, reports_by_category, favorite_reports) respecting VAT, features, and permissions."""
        vat_active = self._sidebar_vat_active = TaxService.is_vat_active()
        self._sidebar_feature_snapshot = self._feature_snapshot()

        from cbpos.core.services.auth_service import AuthService
        from cbpos.core.services.report_service import ReportService

        current_user = AuthService.get_current_user()
        if current_user is not None and getattr(current_user, "role_id", None) is not None:
            allowed_reports = set(ReportService.available_reports(current_user))
        else:
            allowed_reports = set(ReportService.available_reports(None))

        reports_by_cat: dict[str, list[Any]] = {}
        for category in self.registry.get_all_categories():
            visible = [
                r
                for r in self.registry.get_reports_by_category(category)
                if (not getattr(r, "requires_vat", False) or vat_active) and r in allowed_reports
            ]
            if visible:
                reports_by_cat[category] = visible

        fav_reports = []
        for r_id in self._get_favorite_ids():
            r = self.registry.get_report_by_id(r_id)
            if r and (not getattr(r, "requires_vat", False) or vat_active) and r in allowed_reports:
                fav_reports.append(r)

        return vat_active, reports_by_cat, fav_reports

    def _create_nav_button(self, report, is_starred: bool = False) -> QPushButton:
        """Create a Catalog Hub report card button without cyclic lambda captures."""
        btn = _ReportCardButton(
            report_name=report.name,
            category_text=category_label(report.category),
            is_starred=is_starred,
        )
        btn.setObjectName("ReportNavItem")
        btn.setToolTip(report.name.replace("&&", "&"))
        btn.setProperty("report_id", report.id)
        btn.star_toggled.connect(self._on_card_star_toggled)
        btn.clicked.connect(self._on_card_clicked)
        btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        btn.customContextMenuRequested.connect(self._on_card_context_menu)
        return btn

    def _on_card_star_toggled(self) -> None:
        sender = self.sender()
        if sender is not None:
            report_id = sender.property("report_id")
            if report_id:
                self._toggle_favorite_by_id(str(report_id))

    def _on_card_clicked(self, _checked: bool = False) -> None:
        sender = self.sender()
        if sender is not None:
            report_id = sender.property("report_id")
            if report_id:
                self._on_nav_clicked(str(report_id))

    def _on_card_context_menu(self, pos: QPoint) -> None:
        sender = self.sender()
        if isinstance(sender, QPushButton):
            report_id = sender.property("report_id")
            if report_id:
                self._show_nav_context_menu(str(report_id), pos, sender)

    def _on_cat_pill_clicked(self, _checked: bool = False) -> None:
        sender = self.sender()
        if sender is not None:
            cat_id = sender.property("category_id")
            if cat_id:
                self._on_hub_category_clicked(str(cat_id))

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

    def _show_nav_context_menu(self, report_id: str, pos: QPoint, button: QPushButton) -> None:
        """Show context menu on a report card to toggle its favorite status (#542)."""
        is_fav = report_id in self._get_favorite_ids()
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

    def _on_hub_search_changed(self, _text: str) -> None:
        self._rebuild_sidebar()

    def _on_hub_category_clicked(self, category_id: str) -> None:
        self._hub_category = category_id
        self._rebuild_sidebar()

    def _rebuild_cat_pills(self, reports_by_cat: dict[str, list[Any]]) -> None:
        """Rebuild category filter pills on the Hub page."""
        while self._hub_cat_layout.count():
            item = self._hub_cat_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if self._hub_category != "all" and self._hub_category not in reports_by_cat:
            self._hub_category = "all"

        total_count = sum(len(v) for v in reports_by_cat.values())
        pill_specs = [("all", f"{_t('report_viewer.category_all')} ({total_count})")]
        for cat_id, items in reports_by_cat.items():
            pill_specs.append((cat_id, f"{category_label(cat_id)} ({len(items)})"))

        for cat_id, text in pill_specs:
            pill = QPushButton(text)
            pill.setObjectName("ReportHubCatPill")
            pill.setProperty("category_id", cat_id)
            pill.setCheckable(True)
            pill.setAutoExclusive(True)
            pill.setChecked(self._hub_category == cat_id)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.clicked.connect(self._on_cat_pill_clicked)
            self._hub_cat_layout.addWidget(pill)

    def _rebuild_quick_switcher(self, reports_by_cat: dict[str, list[Any]], fav_ids: set[str]) -> bool:
        """Populate header quick-switcher combo. Returns False if current_report is no longer visible."""
        self.report_switcher.blockSignals(True)
        try:
            self.report_switcher.clear()
            visible_ids: set[str] = set()
            for items in reports_by_cat.values():
                for r in items:
                    visible_ids.add(r.id)
                    prefix = "★ " if r.id in fav_ids else ""
                    clean_name = r.name.replace("&&", "&")
                    self.report_switcher.addItem(f"{prefix}{clean_name}", r.id)

            if self.current_report is not None:
                if self.current_report.id in visible_ids:
                    idx = self.report_switcher.findData(self.current_report.id)
                    if idx >= 0:
                        self.report_switcher.setCurrentIndex(idx)
                    return True
                return False
            return True
        finally:
            self.report_switcher.blockSignals(False)
            self.report_switcher.updateGeometry()

    def _on_switcher_changed(self, index: int) -> None:
        if index < 0:
            return
        report_id = self.report_switcher.itemData(index)
        if not report_id:
            return
        if self.current_report is not None and self.current_report.id == report_id:
            return
        self._on_nav_clicked(str(report_id))

    def _add_card_section(self, label_text: str, reports: list[Any], fav_ids: set[str], force_starred: bool) -> None:
        """Append a category header row and 3-column grid of report cards to the Hub."""
        section_header = QHBoxLayout()
        section_header.setContentsMargins(0, 4, 0, 2)
        section_header.setSpacing(8)

        cat_label = QLabel(label_text)
        cat_label.setObjectName("ReportCategoryLabel")
        section_header.addWidget(cat_label)

        count_badge = QLabel(str(len(reports)))
        count_badge.setObjectName("ReportCategoryCount")
        count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        count_badge.setFixedWidth(24)
        section_header.addWidget(count_badge)
        section_header.addStretch(1)

        self._nav_layout.addLayout(section_header)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        for col in range(3):
            grid.setColumnStretch(col, 1)

        for idx, report in enumerate(reports):
            btn = self._create_nav_button(report, is_starred=(force_starred or report.id in fav_ids))
            grid.addWidget(btn, idx // 3, idx % 3)

        self._nav_layout.addLayout(grid)

    def _rebuild_sidebar(self) -> None:
        """Rebuild the Catalog Hub cards, category pills, and header Quick-Switcher."""
        _vat_active, reports_by_cat, fav_reports = self._visible_reports_by_category()
        fav_ids = {r.id for r in fav_reports}
        self._rebuild_cat_pills(reports_by_cat)

        nav_container = QWidget()
        nav_container.setObjectName("ReportNavContainer")
        self._nav_layout = QVBoxLayout(nav_container)
        self._nav_layout.setContentsMargins(24, 14, 24, 24)
        self._nav_layout.setSpacing(14)

        query = self.hub_search.text().strip().lower()

        def _matches(report) -> bool:
            if not query:
                return True
            haystack = f"{report.name} {category_label(report.category)} {report.id}".lower()
            return query in haystack

        rendered_cards = 0

        # Favorites pinned at top when viewing "All"
        if self._hub_category == "all":
            matched_favs = [r for r in fav_reports if _matches(r)]
            if matched_favs:
                self._add_card_section(category_label(CATEGORY_FAVORITES), matched_favs, fav_ids, force_starred=True)
                rendered_cards += len(matched_favs)

        for category, items in reports_by_cat.items():
            if self._hub_category not in ("all", category):
                continue
            matched = [r for r in items if _matches(r)]
            if not matched:
                continue
            self._add_card_section(category_label(category), matched, fav_ids, force_starred=False)
            rendered_cards += len(matched)

        if rendered_cards == 0:
            self.hub_empty_search_label = QLabel(_t("report_viewer.no_matching_reports"))
            self.hub_empty_search_label.setObjectName("ReportHubEmptySearch")
            self.hub_empty_search_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._nav_layout.addWidget(self.hub_empty_search_label)
        else:
            self.hub_empty_search_label = None

        self._nav_layout.addStretch(1)
        self._hub_scroll.setWidget(nav_container)

        still_visible = self._rebuild_quick_switcher(reports_by_cat, fav_ids)
        if self.current_report is not None:
            if still_visible:
                for btn in nav_container.findChildren(QPushButton, "ReportNavItem"):
                    if btn.property("report_id") == self.current_report.id:
                        btn.setChecked(True)
            else:
                self._close_report()

    _rebuild_hub = _rebuild_sidebar

    def _close_report(self) -> None:
        """Return to the Catalog Hub with no report open."""
        self._filter_reload_timer.stop()
        self._report_generation += 1
        self.current_report = None
        self.report_header.setVisible(False)
        self.filter_bar.setVisible(False)
        self._overlay.hide_loading()
        self._full_df = pd.DataFrame()
        self._result_filters = {}
        self._result_filter_summary = ""
        self._result_stale = False
        self.table_model.set_data(pd.DataFrame())
        self._clear_totals_row()
        self._clear_summary_cards()
        self._empty_state_mode = "idle"
        self.empty_state_widget.set_title(_t("report_viewer.empty_title"))
        self.empty_state_widget.set_subtitle(_t("report_viewer.empty_subtitle"))
        self.content_stack.setCurrentIndex(0)
        self.action_bar.setVisible(False)
        self._set_export_buttons_enabled(False)
        self.pagination.setVisible(False)
        self._set_live_status("", "ready")
        self._last_updated_time = ""
        for btn in self.findChildren(QPushButton, "ReportNavItem"):
            btn.setChecked(False)
        self.main_stack.setCurrentWidget(self.hub_page)

    def _rebuild_current_filters_preserving_values(self) -> None:
        """Rebuild filter controls in the active language while preserving selections without reloading."""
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

        self.filter_widget.set_building(True)
        try:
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
        finally:
            self.filter_widget.set_building(False)

    def _on_nav_clicked(self, report_id: str) -> None:
        """Open a report full-width and immediately auto-run it."""
        self._filter_reload_timer.stop()
        report = self.registry.get_report_by_id(report_id)
        if not report:
            return
        self.current_report = report

        # Update header & quick switcher
        self.report_title.setText(report.name.replace("&&", "&"))
        self.report_description.setText(category_label(report.category))
        self._update_favorite_button()
        self.report_switcher.blockSignals(True)
        try:
            idx = self.report_switcher.findData(report.id)
            if idx >= 0:
                self.report_switcher.setCurrentIndex(idx)
        finally:
            self.report_switcher.blockSignals(False)
        self.report_header.setVisible(True)

        # Keep Hub cards checked state in sync
        for btn in self.findChildren(QPushButton, "ReportNavItem"):
            btn.setChecked(btn.property("report_id") == report.id)

        # Build filters without firing spurious change signal
        self.filter_widget.build_filters(report.get_filter_definitions())
        self.filter_bar.setVisible(True)

        # Switch to full-width detail view & reset content
        self._overlay.hide_loading()
        self._full_df = pd.DataFrame()
        self._result_filters = {}
        self._result_filter_summary = ""
        self._result_stale = False
        self.table_model.set_data(pd.DataFrame())
        self._clear_totals_row()
        self._clear_summary_cards()
        self.action_bar.setVisible(False)
        self._set_export_buttons_enabled(False)
        self.pagination.setVisible(False)
        self._empty_state_mode = "idle"
        self.empty_state_widget.set_title(_t("report_viewer.empty_title"))
        self.empty_state_widget.set_subtitle(_t("report_viewer.empty_subtitle"))
        self.content_stack.setCurrentIndex(0)
        self.main_stack.setCurrentWidget(self.detail_page)
        self.detail_page.setFocus(Qt.FocusReason.OtherFocusReason)

        self.run_report()

    # ------------------------------------------------------------------
    # Live status & Summary cards (#543)
    # ------------------------------------------------------------------

    def _set_live_status(self, text: str, state: str = "ready") -> None:
        self._live_status_state = state
        self.lbl_live_status.setText(text)
        self.lbl_live_status.setProperty("state", state)
        has_text = bool(text)
        self.lbl_live_status.setVisible(has_text)
        self._status_group.setVisible(has_text)
        style = self.lbl_live_status.style()
        if style is not None:
            style.unpolish(self.lbl_live_status)
            style.polish(self.lbl_live_status)
        self.lbl_live_status.adjustSize()
        self._status_group.adjustSize()
        self._status_group.updateGeometry()
        if self.filter_bar.layout() is not None:
            self.filter_bar.layout().invalidate()
            self.filter_bar.layout().activate()

    def _mark_result_stale(self) -> None:
        """Mark the currently displayed report result stale and disable output actions."""
        self._result_stale = True
        self._set_export_buttons_enabled(False)
        self._set_live_status(_t("report_viewer.status_updating"), "loading")

    def _schedule_auto_run(self) -> None:
        if self.current_report is not None:
            # Invalidate any in-flight worker started for the previous filter state.
            self._report_generation += 1
            self._mark_result_stale()
            self._filter_reload_timer.start()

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
    # Report execution (non-blocking auto-run)
    # ------------------------------------------------------------------

    def run_report(self):
        """Run the currently selected report in a background thread using active filter values."""
        self._filter_reload_timer.stop()
        if not self.current_report:
            return

        self._report_generation += 1
        generation = self._report_generation
        filters = self.filter_widget.get_filter_values()
        filter_summary = self.filter_widget.get_filter_summary()

        self._mark_result_stale()

        from cbpos.core.services.auth_service import AuthService

        current_user = AuthService.get_current_user()
        self._report_worker = ReportWorker(
            self.current_report,
            filters,
            user=current_user,
            generation=generation,
            filter_summary=filter_summary,
        )
        self._report_worker.result.connect(self._on_report_finished)
        self._report_worker.error.connect(self._on_report_error)
        start_background_job(self._report_worker)

    def _on_report_finished(self, df: pd.DataFrame):
        sender = self.sender()
        if isinstance(sender, ReportWorker) and sender.generation != self._report_generation:
            return

        if isinstance(sender, ReportWorker):
            self._result_filters = dict(sender.filters) if sender.filters else {}
            self._result_filter_summary = sender.filter_summary
        else:
            self._result_filters = self.filter_widget.get_filter_values()
            self._result_filter_summary = self.filter_widget.get_filter_summary()

        self._full_df = df
        self._result_stale = False
        has_data = not df.empty

        if has_data:
            self._empty_state_mode = "idle"
            self.content_stack.setCurrentIndex(1)
            self.pagination.set_total(len(df))
            self._show_current_page()
            self._update_totals_row()
            self.row_count_label.setText(_t("common.row_count", count=len(df)))
            self.action_bar.setVisible(True)
            self._set_export_buttons_enabled(True)
            self._update_summary_cards()
            self._last_updated_time = datetime.now().strftime("%H:%M:%S")
            self._set_live_status(_t("report_viewer.status_updated", time=self._last_updated_time), "ready")
        else:
            self.table_model.set_data(df)
            self._clear_totals_row()
            self._clear_summary_cards()
            self.action_bar.setVisible(False)
            self._set_export_buttons_enabled(False)
            self.pagination.setVisible(False)
            self._empty_state_mode = "no_data"
            self.empty_state_widget.set_title(_t("report_viewer.no_data_title"))
            self.empty_state_widget.set_subtitle(_t("report_viewer.no_data"))
            self.content_stack.setCurrentIndex(0)
            self._set_live_status(_t("report_viewer.status_no_data"), "empty")

    def _clear_totals_row(self) -> None:
        """Clear and hide the pinned totals row."""
        self.table_view.set_min_column_widths({})
        self.totals_model.set_data(pd.DataFrame())
        self.totals_view.setVisible(False)

    def _update_totals_row(self) -> None:
        """Populate and align the pinned totals row from ``self._full_df`` (hidden for single-row reports)."""
        render_hints = self.current_report.get_render_hints() if self.current_report else {}
        self.table_view.set_render_hints(render_hints)
        if self._full_df is None or len(self._full_df) <= 1:
            self._clear_totals_row()
            self.table_view.recompute_fill_widths()
            return

        result = compute_pinned_totals(self._full_df, render_hints, _t("report_viewer.totals_label"))
        if result is None:
            self._clear_totals_row()
            self.table_view.recompute_fill_widths()
            return

        totals_df, totals_hints = result
        self.totals_model.set_data(totals_df, render_hints=totals_hints)
        self.totals_view.setVisible(True)
        self.totals_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        min_widths = {
            col: self.totals_view.sizeHintForColumn(col) + 4 for col in range(self.totals_model.columnCount())
        }
        self.totals_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table_view.set_min_column_widths(min_widths)
        self.table_view.recompute_fill_widths()
        self._sync_totals_columns()
        row_h = max(self.totals_view.rowHeight(0), 34)
        self.totals_view.setFixedHeight(row_h + 2)

    def _on_table_column_resized(self, logical_index: int, _old_size: int, new_size: int) -> None:
        if not self.totals_view.isHidden() and logical_index < self.totals_model.columnCount():
            self.totals_view.setColumnWidth(logical_index, new_size)

    def _sync_totals_columns(self) -> None:
        if self.totals_view.isHidden():
            return
        vbar = self.table_view.verticalScrollBar()
        right_margin = vbar.width() if vbar.isVisible() else 0
        self.totals_view.setViewportMargins(0, 0, right_margin, 0)
        for col in range(self.totals_model.columnCount()):
            self.totals_view.setColumnWidth(col, self.table_view.columnWidth(col))

    def _show_current_page(self) -> None:
        """Display the current page slice of the full DataFrame."""
        start = self.pagination.start_index
        end = self.pagination.end_index
        page_df = self._full_df.iloc[start:end].reset_index(drop=True)
        render_hints = self.current_report.get_render_hints() if self.current_report else {}
        self.table_view.set_render_hints(render_hints)
        self.table_model.set_data(page_df, render_hints=render_hints)
        self.table_view.recompute_fill_widths()
        if self.totals_view.isVisible():
            self._sync_totals_columns()

    def _on_page_changed(self, _page: int) -> None:
        self._show_current_page()

    def _on_report_error(self, error_msg: str):
        sender = self.sender()
        if isinstance(sender, ReportWorker) and sender.generation != self._report_generation:
            return

        self._full_df = pd.DataFrame()
        self._result_filters = {}
        self._result_filter_summary = ""
        self._result_stale = False
        self.table_model.set_data(pd.DataFrame())
        self._clear_totals_row()
        self._clear_summary_cards()
        self.action_bar.setVisible(False)
        self._set_export_buttons_enabled(False)
        self.pagination.setVisible(False)
        self._empty_state_mode = "error"
        self._last_error_msg = error_msg
        self.empty_state_widget.set_title(_t("common.error"))
        self.empty_state_widget.set_subtitle(_t("report_viewer.generation_failed", error=error_msg))
        self.content_stack.setCurrentIndex(0)
        self._set_live_status(_t("report_viewer.status_error"), "error")

    # ------------------------------------------------------------------
    # Export / Print / Email
    # ------------------------------------------------------------------

    def _build_export_context(self) -> ReportExportContext:
        from cbpos.core.services.auth_service import AuthService

        user = AuthService.get_current_user()
        username = getattr(user, "username", "") if user else ""
        filter_summary = self._result_filter_summary
        return build_report_export_context(
            self.current_report,
            self._full_df,
            filter_summary=filter_summary,
            generated_by=username,
        )

    def _can_output_result(self) -> bool:
        return not self._result_stale and not self._full_df.empty and self.current_report is not None

    def export_excel(self) -> None:
        """Prompt for a save path and export the full report DataFrame to Excel."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        if not self._can_output_result():
            return

        default_name = suggested_filename(self.current_report.name, "xlsx")
        filename, _ = QFileDialog.getSaveFileName(
            self, _t("report_viewer.save_excel_title"), default_name, _t("report_viewer.excel_filter")
        )
        if filename and self._can_output_result():
            self._start_export(self._full_df, filename, "excel")

    def export_pdf(self) -> None:
        """Prompt for a save path and export the full report DataFrame to PDF."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        if not self._can_output_result():
            return

        default_name = suggested_filename(self.current_report.name, "pdf")
        filename, _ = QFileDialog.getSaveFileName(
            self, _t("report_viewer.save_pdf_title"), default_name, _t("report_viewer.pdf_filter")
        )
        if filename and self._can_output_result():
            self._start_export(self._full_df, filename, "pdf")

    def _start_export(self, df: pd.DataFrame, filepath: str, fmt: str) -> None:
        """Run export in background thread."""
        self._set_export_buttons_enabled(False)
        self._overlay.show_loading(_t("report_viewer.exporting"))

        ctx = self._build_export_context() if self.current_report is not None else None
        self._export_worker = ExportWorker(
            self.export_service,
            df,
            filepath,
            self.current_report.name,
            fmt,
            context_meta=ctx,
        )
        self._export_worker.result.connect(self._on_export_finished)
        self._export_worker.error.connect(self._on_export_error)
        start_background_job(self._export_worker)

    def _on_export_finished(self, message: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(self._can_output_result())
        QMessageBox.information(self, _t("common.success"), message)

    def _on_export_error(self, error_msg: str) -> None:
        from cbpos.core.utils.paths import format_export_error

        self._overlay.hide_loading()
        self._set_export_buttons_enabled(self._can_output_result())
        msg = format_export_error(error_msg)
        QMessageBox.critical(self, _t("common.error"), _t("report_viewer.export_failed", error=msg))

    def _set_export_buttons_enabled(self, enabled: bool) -> None:
        self.btn_export_excel.setEnabled(enabled)
        self.btn_export_pdf.setEnabled(enabled)
        self.btn_print.setEnabled(enabled)
        self.btn_email.setEnabled(enabled)

    def print_report(self) -> None:
        """Ask for a printer, then lay out and print the full report off the UI thread (#643, D64)."""
        from PyQt6.QtGui import QPageLayout, QPageSize
        from PyQt6.QtPrintSupport import QPrintDialog, QPrinter

        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        if not self._can_output_result():
            return
        df = self._full_df

        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        orient = QPageLayout.Orientation.Landscape if len(df.columns) > 5 else QPageLayout.Orientation.Portrait
        printer.setPageOrientation(orient)

        dialog = QPrintDialog(printer, self)
        if dialog.exec() != QPrintDialog.DialogCode.Accepted:
            return
        if not self._can_output_result():
            return
        df = self._full_df

        self._set_export_buttons_enabled(False)
        self._overlay.show_loading(_t("report_viewer.printing"))

        ctx = self._build_export_context()
        self._print_report_name = self.current_report.name
        self._print_worker = ReportPrintWorker(
            printer,
            df,
            _t("report_viewer.print_title", name=self.current_report.name),
            _t("report_viewer.generated_on"),
            context=ctx,
        )
        self._print_worker.result.connect(self._on_print_finished)
        self._print_worker.error.connect(self._on_print_error)
        start_background_job(self._print_worker)

    def _on_print_finished(self) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(self._can_output_result())
        QMessageBox.information(self, _t("common.print"), _t("report_viewer.print_sent", name=self._print_report_name))

    def _on_print_error(self, error_msg: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(self._can_output_result())
        QMessageBox.critical(self, _t("common.error"), _t("report_viewer.print_failed", error=error_msg))

    def email_report(self) -> None:
        """Open EmailReportDialog(FormDialog) to send PDF, Excel, or Both in-dialog (D64)."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.utils.permission_helper import check_permission_with_override
        from cbpos.ui.dialogs.email_report_dialog import EmailReportDialog

        if not check_permission_with_override(Permissions.REPORTS_EXPORT, self):
            return

        if not self._can_output_result():
            return

        ctx = self._build_export_context()
        dialog = EmailReportDialog(ctx, self.export_service, parent=self)
        dialog.open_email_settings_requested.connect(self.open_email_settings_requested.emit)
        if dialog.exec() == EmailReportDialog.DialogCode.Accepted and dialog.sent_recipient:
            QMessageBox.information(
                self,
                _t("common.email"),
                _t("report_viewer.email_sent", email=dialog.sent_recipient),
            )

    def _on_email_sent(self, recipient: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(self._can_output_result())
        QMessageBox.information(self, _t("common.email"), _t("report_viewer.email_sent", email=recipient))

    def _on_email_error(self, stage: str, detail: str) -> None:
        self._overlay.hide_loading()
        self._set_export_buttons_enabled(self._can_output_result())
        if stage == ReportEmailWorker.STAGE_NOT_CONFIGURED:
            message = _t("report_viewer.email_not_configured")
        elif stage == ReportEmailWorker.STAGE_EXPORT:
            message = _t("report_viewer.email_prepare_failed", error=detail)
        else:
            message = _t("report_viewer.email_send_failed", error=detail)
        QMessageBox.warning(self, _t("report_viewer.email_failed"), message)
