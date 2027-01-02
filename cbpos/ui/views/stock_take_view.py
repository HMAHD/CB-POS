"""Stock Take view for physical inventory counting and variance workflow."""

import logging
import weakref
from decimal import Decimal, InvalidOperation

from PyQt6.QtCore import (
    QAbstractTableModel,
    QDate,
    QEvent,
    QModelIndex,
    QRegularExpression,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QKeySequence, QRegularExpressionValidator, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus, Precision
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.stock_count_service import OverrideCancelled, StockCountService, VarianceTotals
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.formatters import (
    format_currency,
    format_document_status,
    format_number,
    format_quantity,
    format_signed,
)
from cbpos.core.utils.permission_helper import has_override_handler
from cbpos.i18n import _t, register_language_callback, t_or
from cbpos.infrastructure.hardware.scanner import BarcodeScanner
from cbpos.ui.components.activation import Activatable
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.constants import (
    BAR_GROUP_SPACING,
    BAR_MARGIN_V,
)
from cbpos.ui.dialogs.stock_count_report_dialog import StockCountReportDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import DANGER, INFO, NEUTRAL, SUCCESS, status_color
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.empty_state_widget import EmptyStateWidget
from cbpos.ui.widgets.page_header import PageHeader
from cbpos.ui.widgets.status_pill_delegate import StatusPillDelegate, set_status_pill
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    RelativeTimeTableWidgetItem,
    align_numeric_headers,
    batch_table_update,
    configure_table_columns,
)

logger = logging.getLogger(__name__)


# History status -> palette meaning for its pill (#560).
_HISTORY_STATUS_MEANINGS = {
    DocumentStatus.DRAFT: NEUTRAL,
    DocumentStatus.COUNTED: INFO,
    DocumentStatus.COMPLETED: SUCCESS,
    DocumentStatus.VOID: DANGER,
}


class StockCountItemModel(QAbstractTableModel):
    """Table model for stock count items with editable Counted column."""

    edit_refused = pyqtSignal(str)
    COL_COUNTED = 3
    # Expected, Counted, Variance, Value -- cells and headers right-align.
    FIRST_NUMERIC_COL = 2
    # Six integer digits: far above any real shelf count, far below a
    # barcode, so a scan typed into the cell can't pass as a quantity (#547).
    MAX_COUNTED = Decimal("999999.999")

    def __init__(self, items=None, editable: bool = True):
        """Initialize the model with the given stock count items."""
        super().__init__()
        self.items = items or []
        self._editable = editable
        self.override_parent = None
        self._row_index: dict[tuple[int, int | None], int] = {}
        self._id_index: dict[int, int] = {}
        self._rebuild_index()
        self._headers = [
            _t("stock_take.col_barcode"),
            _t("stock_take.col_product"),
            _t("stock_take.col_expected"),
            _t("stock_take.col_counted"),
            _t("stock_take.col_variance"),
            _t("stock_take.col_value"),
        ]

    def _rebuild_index(self) -> None:
        """Index items by ``(product_id, batch_id)`` and ``id`` for O(1) scan lookups (OPT-26)."""
        self._row_index = {(item.product_id, getattr(item, "batch_id", None)): r for r, item in enumerate(self.items)}
        self._id_index = {item.id: r for r, item in enumerate(self.items) if getattr(item, "id", None) is not None}

    def find_row(self, product_id: int, batch_id: int | None = None) -> int | None:
        """Return the row index for ``(product_id, batch_id)`` in O(1), or None."""
        return self._row_index.get((product_id, batch_id))

    def find_row_by_id(self, item_id: int) -> int | None:
        """Return the row index for a ``StockCountItem.id`` in O(1), or None."""
        return self._id_index.get(item_id)

    def update_row(self, row: int, updated_item) -> None:
        """Update a single row in place and emit ``dataChanged`` only for that row (OPT-26)."""
        if not (0 <= row < len(self.items)):
            return
        item = self.items[row]
        item.expected_qty = updated_item.expected_qty
        item.counted_qty = updated_item.counted_qty
        item.variance_qty = updated_item.variance_qty
        item.variance_value = updated_item.variance_value
        self.dataChanged.emit(
            self.index(row, 0),
            self.index(row, self.columnCount() - 1),
        )

    def append_item(self, item) -> int:
        """Append a single stock count item without resetting the whole model."""
        row = len(self.items)
        self.beginInsertRows(QModelIndex(), row, row)
        self.items.append(item)
        self._row_index[(item.product_id, getattr(item, "batch_id", None))] = row
        if getattr(item, "id", None) is not None:
            self._id_index[item.id] = row
        self.endInsertRows()
        return row

    def update_headers(self, headers: list[str]) -> None:
        """Update column headers and refresh the header view."""
        self._headers = headers
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(headers) - 1)

    def rowCount(self, parent=None):
        """Return the number of stock count item rows."""
        return len(self.items)

    def columnCount(self, parent=None):
        """Return the number of columns."""
        return len(self._headers)

    def data(self, index, role):
        """Return display text, color, alignment, or edit value for a cell."""
        if not index.isValid():
            return None
        item = self.items[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return item.product.barcode if item.product else ""
            if col == 1:
                name = item.product.display_name if item.product else _t("stock_take.unknown_product")
                if getattr(item, "batch_id", None) and getattr(item, "batch", None):
                    b = item.batch
                    b_str = b.batch_no or "-"
                    exp_str = f"Exp: {b.expiry_date.strftime('%Y-%m-%d')}" if b.expiry_date else ""
                    tag = f" [{b_str} {exp_str}]".strip()
                    name = f"{name} ({tag})"
                return name
            if col == 2:
                return _format_count(item.expected_qty, item.product)
            if col == 3:
                return _format_count(item.counted_qty, item.product)
            if col == 4:
                return _format_variance(item.variance_qty, item.product)
            if col == 5:
                return format_signed(item.variance_value, format_currency) if item.variance_value is not None else ""

        elif role == Qt.ItemDataRole.ForegroundRole:
            if col == 2 and item.counted_qty is not None:
                return status_color(NEUTRAL)
            if col in (4, 5) and item.variance_qty is not None:
                return status_color(_variance_meaning(item.variance_qty))

        elif role == Qt.ItemDataRole.TextAlignmentRole:
            if col >= self.FIRST_NUMERIC_COL:
                return NUMERIC_ALIGNMENT

        elif role == Qt.ItemDataRole.DecorationRole:
            if col == 2 and item.counted_qty is not None and item.product:
                if item.product.stock_qty != item.expected_qty:
                    return Icons.get(Icons.INFO, color=status_color(INFO).name())

        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == 2 and item.counted_qty is not None and item.product:
                diff = abs(item.product.stock_qty - item.expected_qty)
                if diff != 0:
                    n_str = format_quantity(diff, _count_decimals(item.product))
                    return _t("stock_take.changed_since_count", n=n_str)
                return _t("stock_take.system_when_counted", expected=_format_count(item.expected_qty, item.product))

        elif role == Qt.ItemDataRole.EditRole:
            if col == self.COL_COUNTED:
                return str(item.counted_qty) if item.counted_qty is not None else ""

        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        """Persist an edited Counted value and recompute the row's variance."""
        if role != Qt.ItemDataRole.EditRole or index.column() != self.COL_COUNTED:
            return False

        item = self.items[index.row()]
        try:
            counted = Decimal(str(value)).quantize(Precision.QUANTITY)
            if counted < 0 or counted > self.MAX_COUNTED:
                return False
        except (InvalidOperation, ValueError):
            return False

        try:
            with StockCountService.authorize_draft(
                self.override_parent() if self.override_parent else None
            ) as authorization:
                if not authorization:
                    self.edit_refused.emit(_t("errors.permission_denied"))
                    return False
                updated = StockCountService.update_count(item.id, counted, authorization=authorization)
            item.expected_qty = updated.expected_qty
            item.counted_qty = updated.counted_qty
            item.variance_qty = updated.variance_qty
            item.variance_value = updated.variance_value
            self.dataChanged.emit(
                self.index(index.row(), 0),
                self.index(index.row(), self.columnCount() - 1),
            )
            return True
        except PermissionError:
            self.edit_refused.emit(_t("errors.permission_denied"))
            return False
        except Exception as e:
            logger.error("Error updating count: %s", e)
            return False

    def flags(self, index):
        """Mark the Counted column as editable only while the count is editable (DRAFT)."""
        flags = super().flags(index)
        if self._editable and index.column() == self.COL_COUNTED:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def headerData(self, section, orientation, role):
        """Return the translated header label, right-aligned over numeric columns."""
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self._headers[section]
        if role == Qt.ItemDataRole.TextAlignmentRole and section >= self.FIRST_NUMERIC_COL:
            return NUMERIC_ALIGNMENT
        return None

    def get_item(self, row: int):
        """Return the stock count item at the given row, or None."""
        if 0 <= row < len(self.items):
            return self.items[row]
        return None


def _count_decimals(product) -> int:
    """Decimal places a product is counted in: its unit's, else 3 if weighed, else 0."""
    if product is None:
        return 0
    if product.unit is not None:
        return min(product.unit.decimal_places or 0, 3)
    return 3 if product.is_weighted else 0


def _is_measured(product) -> bool:
    """True for items counted by weight or measure (kg, L, m), where one scan isn't one unit."""
    return product is not None and (bool(product.is_weighted) or _count_decimals(product) > 0)


def _format_count(qty, product) -> str:
    """A count in its product's unit: ``12`` for pieces, ``1.250`` for kg; "" if not counted yet."""
    if qty is None:
        return ""
    return format_quantity(qty, _count_decimals(product))


def _format_variance(qty, product) -> str:
    """A variance with an explicit sign (+3 / \u22123), so it doesn't rely on colour alone (#559)."""
    if qty is None:
        return ""
    return format_signed(qty, lambda value: _format_count(value, product))


def _variance_meaning(value) -> str:
    """Shortage is danger, surplus success, none neutral."""
    if value < 0:
        return DANGER
    return SUCCESS if value > 0 else NEUTRAL


def _format_net(value: Decimal) -> str:
    """Net variance as signed money: +Rs. 500.00 / \u2212Rs. 500.00 / Rs. 0.00."""
    return format_signed(value, format_currency)


def _net_variance_text(totals: VarianceTotals) -> str:
    """'Net variance: <signed amount>' -- the one wording every screen uses (#644)."""
    return _t("stock_take.net_variance_amount", amount=_format_net(totals.net))


def _discrepancy_text(totals: VarianceTotals) -> str:
    """'Total discrepancy: <amount>' -- the one wording every screen uses (#644)."""
    return _t("stock_take.total_discrepancy_amount", amount=format_currency(totals.discrepancy))


def _totals_block(totals: VarianceTotals) -> str:
    """Both figures on their own lines, for the finalize and approve messages."""
    return f"{_net_variance_text(totals)}\n{_discrepancy_text(totals)}"


class CountedDelegate(QStyledItemDelegate):
    """Editor for the Counted column built for fast keyboard counting (#615).

    Numbers only, with the product unit's decimals and at most six integer
    digits. Enter commits and asks the view to open the next row's Counted
    cell (``next_row_requested``); Enter on an empty cell just moves on.
    """

    next_row_requested = pyqtSignal()

    def createEditor(self, parent, option, index):
        """Return a QLineEdit limited to a valid count for this row's product."""
        editor = QLineEdit(parent)
        item = index.model().get_item(index.row())
        decimals = _count_decimals(item.product if item else None)
        pattern = rf"\d{{0,6}}(\.\d{{0,{decimals}}})?" if decimals else r"\d{0,6}"
        editor.setValidator(QRegularExpressionValidator(QRegularExpression(pattern), editor))
        # A scan landing here is routed to the view, not typed in as a count (#547)
        editor.setProperty(BarcodeScanner.SCAN_PASSTHROUGH_PROPERTY, True)
        return editor

    def setModelData(self, editor, model, index):
        """Keep the prior cell value and selection when the write was refused."""
        editor.setProperty("count_saved", model.setData(index, editor.text()))

    def eventFilter(self, editor, event):
        """Commit on Enter and move down instead of only closing the editor."""
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if editor.text() and not editor.hasAcceptableInput():
                return True  # e.g. "." alone -- keep editing
            if editor.text():
                self.commitData.emit(editor)
            advance = not editor.text() or editor.property("count_saved")
            self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
            if advance:
                self.next_row_requested.emit()
            return True
        return super().eventFilter(editor, event)


class StockTakeView(QWidget, Activatable):
    """Stock take view with New Count and History tabs."""

    # How long the "<product> counted: N" note stays after a scan
    SCAN_FEEDBACK_MS = 2500

    # History table columns
    HIST_COL_ITEMS = 3
    HIST_COL_NET = 4
    HIST_COL_DISCREPANCY = 5
    HIST_COL_STATUS = 6

    def __init__(self) -> None:
        """Initialize the view, build its UI, and register for language updates."""
        super().__init__()
        self.current_stock_count = None
        self._net_meaning = NEUTRAL
        self.init_ui()

        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

        # Repaint the signed net variance for a new theme. Held through a
        # weakref: ThemeService's callback list is class-level and would
        # otherwise keep the view alive.
        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            view = self_ref()
            if view is not None:
                view._paint_net_variance()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        # Not destroyed.connect(<nested function>): that can segfault (see destroy_hooks).
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)

    def init_ui(self) -> None:
        """Build the page header and the New Count / History tabs."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header_wrap = QWidget()
        header_wrap_layout = QVBoxLayout(header_wrap)
        header_wrap_layout.setContentsMargins(12, 8, 12, 0)
        header_wrap_layout.setSpacing(0)
        self._page_header = PageHeader(Icons.STOCK_TAKE)
        header_wrap_layout.addWidget(self._page_header)
        layout.addWidget(header_wrap)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # Tab 1: New Count
        self.new_count_tab = QWidget()
        self.setup_new_count_tab()
        self.tabs.addTab(self.new_count_tab, _t("stock_take.tab_new_count"))

        # Tab 2: History
        self.history_tab = QWidget()
        self.setup_history_tab()
        self.tabs.addTab(self.history_tab, _t("stock_take.tab_history"))

    def setup_new_count_tab(self) -> None:
        """Build the New Count tab: header controls, items table, stats bar, and action buttons."""
        layout = QVBoxLayout(self.new_count_tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Header row
        header_layout = QHBoxLayout()

        self.note_label = QLabel(_t("stock_take.note_field"))
        header_layout.addWidget(self.note_label)
        self.note_input = QLineEdit()
        self.note_input.setPlaceholderText(_t("stock_take.note_placeholder"))
        header_layout.addWidget(self.note_input)

        self.category_label = QLabel(_t("stock_take.category_field"))
        header_layout.addWidget(self.category_label)
        self.category_combo = QComboBox()
        self.category_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.category_combo.addItem(_t("stock_take.all_categories"), None)
        self._load_categories()
        header_layout.addWidget(self.category_combo)

        self.btn_load = QPushButton(_t("stock_take.btn_load_products"))
        self.btn_load.setProperty("class", "secondary")
        self.btn_load.clicked.connect(self.load_products)
        header_layout.addWidget(self.btn_load)

        layout.addLayout(header_layout)

        # Product search
        search_layout = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(_t("stock_take.search_placeholder"))
        self.search_input.returnPressed.connect(self.add_single_product)
        search_layout.addWidget(self.search_input)
        # Brief "Soap counted: 2" after a scan, so the counter sees it landed
        # without looking for the row (#548). Hidden again by a timer.
        self.lbl_scan_feedback = QLabel()
        self.lbl_scan_feedback.setObjectName("StockTakeScanFeedback")
        self.lbl_scan_feedback.setVisible(False)
        search_layout.addWidget(self.lbl_scan_feedback)
        self._scan_feedback_timer = QTimer(self)
        self._scan_feedback_timer.setSingleShot(True)
        self._scan_feedback_timer.setInterval(self.SCAN_FEEDBACK_MS)
        self._scan_feedback_timer.timeout.connect(self.lbl_scan_feedback.hide)
        layout.addLayout(search_layout)

        # Items table
        self.item_table = QTableView()
        self._set_item_model(StockCountItemModel())
        self.item_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        # Keyboard counting (#615): a click on the selected Counted cell or
        # any typed digit edits; Enter saves and opens the next row.
        self.item_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.counted_delegate = CountedDelegate(self.item_table)
        self.counted_delegate.next_row_requested.connect(self._edit_next_counted)
        self.item_table.setItemDelegateForColumn(StockCountItemModel.COL_COUNTED, self.counted_delegate)
        self.item_table.setAlternatingRowColors(True)
        # minimum_section_size floors COUNTED (col 3) so ResizeToContents --
        # computed while every cell is still empty at load time -- can't
        # collapse the column its own live-typed editor then has to render in.
        configure_table_columns(
            self.item_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,  # Barcode
                1: QHeaderView.ResizeMode.Stretch,  # Product - needs the room
                2: QHeaderView.ResizeMode.ResizeToContents,  # Expected
                3: QHeaderView.ResizeMode.ResizeToContents,  # Counted
                4: QHeaderView.ResizeMode.ResizeToContents,  # Variance
                5: QHeaderView.ResizeMode.ResizeToContents,  # Value
            },
            minimum_section_size=70,
        )
        layout.addWidget(self.item_table, 1)

        self.empty_items_label = EmptyStateWidget(Icons.STOCK_TAKE, self.item_table.viewport())
        self.empty_items_label.setVisible(True)

        # Stats bar
        stats_layout = QHBoxLayout()
        stats_layout.setContentsMargins(0, BAR_MARGIN_V, 0, BAR_MARGIN_V)
        stats_layout.setSpacing(BAR_GROUP_SPACING)
        self.lbl_items = QLabel(_t("stock_take.items_count", count=0))
        self.lbl_counted = QLabel(_t("stock_take.counted_progress", counted=0, total=0))
        # Net variance (signed) and total discrepancy (absolute), labelled
        # apart so +500 and -500 can't read as both 0 and 1,000 (#644).
        self.lbl_net_variance = QLabel()
        self.lbl_discrepancy = QLabel()
        self.lbl_status = QLabel(_t("stock_take.status_display", status="---"))
        stats_layout.addWidget(self.lbl_items)
        stats_layout.addWidget(self.lbl_counted)
        stats_layout.addWidget(self.lbl_net_variance)
        stats_layout.addWidget(self.lbl_discrepancy)
        stats_layout.addStretch()
        stats_layout.addWidget(self.lbl_status)
        layout.addLayout(stats_layout)

        # Buttons
        btn_layout = QHBoxLayout()

        self.btn_save_draft = QPushButton(_t("stock_take.btn_save_draft"))
        self.btn_save_draft.setProperty("class", "accent")
        self.btn_save_draft.clicked.connect(self.save_draft)
        btn_layout.addWidget(self.btn_save_draft)

        self.btn_finalize = QPushButton(_t("stock_take.btn_finalize"))
        self.btn_finalize.setProperty("class", "primary")
        self.btn_finalize.clicked.connect(self.finalize_count)
        btn_layout.addWidget(self.btn_finalize)

        self.btn_approve = QPushButton(_t("stock_take.btn_approve_apply"))
        self.btn_approve.setProperty("class", "primary")
        self.btn_approve.clicked.connect(self.approve_and_apply)
        btn_layout.addWidget(self.btn_approve)

        self.btn_void = QPushButton(_t("stock_take.btn_void"))
        self.btn_void.setProperty("class", "danger")
        self.btn_void.clicked.connect(self.void_count)
        btn_layout.addWidget(self.btn_void)

        btn_layout.addStretch()

        self.btn_new = QPushButton(_t("stock_take.btn_new_count"))
        self.btn_new.setProperty("class", "secondary")
        self.btn_new.clicked.connect(self.reset_form)
        btn_layout.addWidget(self.btn_new)

        layout.addLayout(btn_layout)

    def setup_history_tab(self) -> None:
        """Build the History tab: status/date filters and the count history table."""
        layout = QVBoxLayout(self.history_tab)
        layout.setContentsMargins(10, 10, 10, 10)

        # Filters
        filter_layout = QHBoxLayout()

        self.hist_status_label = QLabel(_t("common.status") + ":")
        filter_layout.addWidget(self.hist_status_label)
        self.hist_status_combo = QComboBox()
        self.hist_status_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.hist_status_combo.addItem(_t("common.all"), None)
        self.hist_status_combo.addItem(_t("stock_take.status_draft"), DocumentStatus.DRAFT)
        self.hist_status_combo.addItem(_t("stock_take.status_counted"), DocumentStatus.COUNTED)
        self.hist_status_combo.addItem(_t("stock_take.status_completed"), DocumentStatus.COMPLETED)
        self.hist_status_combo.addItem(_t("stock_take.status_void"), DocumentStatus.VOID)
        filter_layout.addWidget(self.hist_status_combo)

        self.hist_from_label = QLabel(_t("common.from"))
        filter_layout.addWidget(self.hist_from_label)
        self.hist_date_from = QDateEdit()
        self.hist_date_from.setCalendarPopup(True)
        self.hist_date_from.setDate(QDate.currentDate().addMonths(-3))
        filter_layout.addWidget(self.hist_date_from)

        self.hist_to_label = QLabel(_t("common.to"))
        filter_layout.addWidget(self.hist_to_label)
        self.hist_date_to = QDateEdit()
        self.hist_date_to.setCalendarPopup(True)
        self.hist_date_to.setDate(QDate.currentDate())
        filter_layout.addWidget(self.hist_date_to)

        self.hist_refresh_btn = QPushButton(_t("common.refresh"))
        self.hist_refresh_btn.setProperty("class", "secondary")
        self.hist_refresh_btn.clicked.connect(self.refresh_history)
        filter_layout.addWidget(self.hist_refresh_btn)
        filter_layout.addStretch()
        layout.addLayout(filter_layout)

        # History table
        self.history_table = QTableWidget()
        self.history_table.setColumnCount(len(self._history_headers()))
        self._set_history_headers()
        configure_table_columns(
            self.history_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,  # STK #
                1: QHeaderView.ResizeMode.ResizeToContents,  # Date
                2: QHeaderView.ResizeMode.Stretch,  # User - needs the room
                3: QHeaderView.ResizeMode.ResizeToContents,  # Items
                4: QHeaderView.ResizeMode.ResizeToContents,  # Net variance
                5: QHeaderView.ResizeMode.ResizeToContents,  # Total discrepancy
                6: QHeaderView.ResizeMode.ResizeToContents,  # Status
            },
            minimum_section_size=70,
        )
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setAlternatingRowColors(True)
        self.history_table.doubleClicked.connect(self.on_history_double_click)
        self.history_table.setItemDelegateForColumn(self.HIST_COL_STATUS, StatusPillDelegate(self.history_table))
        self.history_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.history_table.customContextMenuRequested.connect(self.show_history_context_menu)
        self.history_table.itemSelectionChanged.connect(self._update_history_actions)
        # Enter opens the selected count. A shortcut, so it works whatever the
        # table does with Enter itself; widget context keeps Enter in the
        # filters (date edits, status combo) out of it (#594).
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self.history_table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.open_selected_history)
        layout.addWidget(self.history_table, 1)

        # Row actions, visible instead of hidden in a double-click and a
        # right-click menu (#594). Enabled by selection and the row's status.
        actions_row = QHBoxLayout()
        actions_row.addStretch()
        self.btn_hist_open = QPushButton(_t("stock_take.hist_btn_open"))
        self.btn_hist_open.setProperty("class", "secondary")
        self.btn_hist_open.setAutoDefault(False)
        self.btn_hist_open.clicked.connect(self.open_selected_history)
        actions_row.addWidget(self.btn_hist_open)
        self.btn_hist_review = QPushButton(_t("stock_take.hist_btn_review"))
        self.btn_hist_review.setProperty("class", "primary")
        self.btn_hist_review.setAutoDefault(False)
        self.btn_hist_review.clicked.connect(self.review_selected_history)
        actions_row.addWidget(self.btn_hist_review)
        self.btn_hist_resume = QPushButton(_t("stock_take.hist_btn_resume"))
        self.btn_hist_resume.setProperty("class", "primary")
        self.btn_hist_resume.setAutoDefault(False)
        self.btn_hist_resume.clicked.connect(self.resume_selected_history)
        actions_row.addWidget(self.btn_hist_resume)
        self.btn_hist_discard = QPushButton(_t("stock_take.hist_btn_discard"))
        self.btn_hist_discard.setProperty("class", "danger")
        self.btn_hist_discard.setAutoDefault(False)
        self.btn_hist_discard.clicked.connect(self.discard_selected_history)
        actions_row.addWidget(self.btn_hist_discard)
        layout.addLayout(actions_row)

        # Store IDs for double-click lookup
        self._history_ids = []
        self._update_history_actions()

        # Load the list when the tab is shown, not only on Refresh (#594).
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def retranslate_ui(self) -> None:
        """Update all widget text from the translation system."""
        self._page_header.set_title(_t("stock_control.tab_stock_count"))
        self._page_header.set_subtitle(_t("stock_control.stock_take_subtitle"))
        # Tabs
        self.tabs.setTabText(0, _t("stock_take.tab_new_count"))
        self.tabs.setTabText(1, _t("stock_take.tab_history"))

        if hasattr(self, "empty_items_label"):
            self.empty_items_label.set_title(_t("stock_take.empty_items_title"))
            self.empty_items_label.set_subtitle(_t("stock_take.empty_items_subtitle"))

        # New count tab - header
        self.note_label.setText(_t("stock_take.note_field"))
        self.note_input.setPlaceholderText(_t("stock_take.note_placeholder"))
        self.category_label.setText(_t("stock_take.category_field"))
        self.category_combo.setItemText(0, _t("stock_take.all_categories"))
        self.category_combo.adjustSize()
        self.category_combo.updateGeometry()
        self.btn_load.setText(_t("stock_take.btn_load_products"))
        self.search_input.setPlaceholderText(_t("stock_take.search_placeholder"))

        # Buttons
        self.btn_save_draft.setText(_t("stock_take.btn_save_draft"))
        self.btn_finalize.setText(_t("stock_take.btn_finalize"))
        self.btn_approve.setText(_t("stock_take.btn_approve_apply"))
        self.btn_void.setText(_t("stock_take.btn_void"))
        self.btn_new.setText(_t("stock_take.btn_new_count"))

        # Update stats
        self._update_stats()

        # Update item model headers
        self.item_model.update_headers(
            [
                _t("stock_take.col_barcode"),
                _t("stock_take.col_product"),
                _t("stock_take.col_expected"),
                _t("stock_take.col_counted"),
                _t("stock_take.col_variance"),
                _t("stock_take.col_value"),
            ]
        )

        # History tab
        self.hist_status_label.setText(_t("common.status") + ":")
        self.hist_status_combo.setItemText(0, _t("common.all"))
        self.hist_status_combo.setItemText(1, _t("stock_take.status_draft"))
        self.hist_status_combo.setItemText(2, _t("stock_take.status_counted"))
        self.hist_status_combo.setItemText(3, _t("stock_take.status_completed"))
        self.hist_status_combo.setItemText(4, _t("stock_take.status_void"))
        self.hist_status_combo.adjustSize()
        self.hist_status_combo.updateGeometry()
        self.hist_from_label.setText(_t("common.from"))
        self.hist_to_label.setText(_t("common.to"))
        self.hist_refresh_btn.setText(_t("common.refresh"))
        self.btn_hist_open.setText(_t("stock_take.hist_btn_open"))
        self.btn_hist_review.setText(_t("stock_take.hist_btn_review"))
        self.btn_hist_resume.setText(_t("stock_take.hist_btn_resume"))
        self.btn_hist_discard.setText(_t("stock_take.hist_btn_discard"))

        self._set_history_headers()

    @staticmethod
    def _history_headers() -> list[str]:
        """Translated History column headers."""
        return [
            _t("stock_take.hist_col_stk"),
            _t("common.date"),
            _t("stock_take.hist_col_user"),
            _t("stock_take.hist_col_items"),
            _t("stock_take.net_variance"),
            _t("stock_take.total_discrepancy"),
            _t("common.status"),
        ]

    def _set_history_headers(self) -> None:
        """Label the History columns, right-align the numeric ones, explain the two variances."""
        self.history_table.setHorizontalHeaderLabels(self._history_headers())
        align_numeric_headers(self.history_table, (self.HIST_COL_ITEMS, self.HIST_COL_NET, self.HIST_COL_DISCREPANCY))
        self.history_table.horizontalHeaderItem(self.HIST_COL_NET).setToolTip(_t("stock_take.net_variance_hint"))
        self.history_table.horizontalHeaderItem(self.HIST_COL_DISCREPANCY).setToolTip(
            _t("stock_take.total_discrepancy_hint")
        )

    # ========== New Count Methods ==========

    def _load_categories(self) -> None:
        """Load categories into the filter combo."""
        from cbpos.core.services.category_service import CategoryService

        categories = CategoryService.get_all()
        for cat in categories:
            self.category_combo.addItem(cat.name, cat.id)

    @staticmethod
    def _translate_service_error(error: Exception | str) -> str:
        """Translate raw ValueError messages from StockCountService to localized strings."""
        if isinstance(error, PermissionError):
            return _t("errors.permission_denied")
        msg = str(error)
        mapping = {
            "stock_count_tracking_changed": _t("stock_take.tracking_changed"),
            "Product already in this stock count.": _t("stock_take.product_already_in_count"),
            "Stock count not found or not in DRAFT status.": _t("stock_take.not_in_draft_status"),
            "Product not found.": _t("stock_take.product_not_found"),
            "Service items are not stock-counted.": _t("stock_take.service_not_counted"),
            "Cannot approve count with no items.": _t("stock_take.cannot_approve_empty"),
            "Count must be in COUNTED status to approve.": _t("stock_take.must_be_counted_to_approve"),
            "Count is not in DRAFT status.": _t("stock_take.not_in_draft_status"),
        }
        for eng, trans in mapping.items():
            if eng in msg:
                return trans
        return msg

    def _ensure_draft(self, authorization):
        if not self.current_stock_count:
            self.current_stock_count = StockCountService.create_stock_count(
                user_id=authorization.operator_id,
                note=self.note_input.text().strip() or None,
                authorization=authorization,
            )

    def load_products(self) -> None:
        """Create stock count and load products."""
        try:
            with StockCountService.authorize_draft(self) as authorization:
                if not authorization:
                    return
                self._ensure_draft(authorization)
                count = StockCountService.add_all_products(
                    self.current_stock_count.id,
                    category_id=self.category_combo.currentData(),
                    authorization=authorization,
                )
            QMessageBox.information(self, _t("stock_take.loaded_title"), _t("stock_take.products_loaded", count=count))
            self._reload_items()
        except (ValueError, PermissionError) as e:
            QMessageBox.warning(self, _t("common.error"), self._translate_service_error(e))

    def add_single_product(self) -> None:
        """Add or count a product typed/scanned into the search field."""
        query = self.search_input.text().strip()
        if query and self._count_product(query):
            self.search_input.clear()

    def process_barcode_external(self, barcode: str) -> None:
        """Count a scanned product (routed here by MainWindow via ManagementView, #547).

        A scan that landed in an open Counted editor arrives here too (the
        editor is scan-passthrough); its digits are discarded, never saved
        as a quantity.
        """
        current = self.item_table.currentIndex()
        editor = self.item_table.indexWidget(current) if current.isValid() else None
        if editor is not None:
            self.counted_delegate.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        self.tabs.setCurrentIndex(0)
        self._count_product(barcode)

    def _choose_batch_for_count(self, product, batches) -> int | None:
        """Prompt operator to choose an active lot when scanning a multi-batch product (G03)."""
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("batch_picker.title", default="Select Batch / Lot"))
        dialog.setMinimumSize(460, 280)
        layout = QVBoxLayout(dialog)
        prompt = QLabel(
            t_or(
                "stock_take.select_batch_prompt",
                "Select the batch/lot scanned for '{name}':",
                name=product.display_name,
            )
        )
        prompt.setWordWrap(True)
        layout.addWidget(prompt)

        table = QTableWidget(len(batches), 3, dialog)
        table.setHorizontalHeaderLabels(
            [
                _t("batch_picker.col_batch_no", default="Batch No"),
                _t("batch_picker.col_expiry", default="Expiry"),
                _t("batch_picker.col_qty", default="Available Qty"),
            ]
        )
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        for r, b in enumerate(batches):
            no_item = QTableWidgetItem(b.batch_no or "-")
            no_item.setData(Qt.ItemDataRole.UserRole, b.id)
            table.setItem(r, 0, no_item)
            exp_text = b.expiry_date.strftime("%Y-%m-%d") if b.expiry_date else "-"
            table.setItem(r, 1, QTableWidgetItem(exp_text))
            qty_item = QTableWidgetItem(format_quantity(b.qty_on_hand or Decimal("0"), _count_decimals(product)))
            qty_item.setTextAlignment(NUMERIC_ALIGNMENT)
            table.setItem(r, 2, qty_item)
        table.selectRow(0)
        table.itemDoubleClicked.connect(lambda _item: dialog.accept())
        layout.addWidget(table)

        footer, _btn_ok, _btn_cancel = make_dialog_footer(
            primary_key="common.ok",
            on_primary=dialog.accept,
            cancel_key="common.cancel",
            on_cancel=dialog.reject,
        )
        layout.addLayout(footer)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        sel = table.currentRow()
        if sel < 0:
            return None
        return table.item(sel, 0).data(Qt.ItemDataRole.UserRole)

    def _count_product(self, query: str) -> bool:
        """Count one unit of the product matching ``query`` and jump to its row.

        Prompts for a specific lot when scanning a batch-tracked product with
        multiple active batches (G03). Updates only the affected row using the
        ``(product_id, batch_id)`` index without reloading the entire table (OPT-26).

        Returns:
            True if the product was found and added/counted.
        """
        # Exact barcode first: a LIKE search can match a longer barcode first.
        product = ProductService.get_by_barcode(query)
        if product is None:
            products = ProductService.search(query)
            product = products[0] if products else None
        if product is None:
            QMessageBox.warning(self, _t("stock_take.not_found_title"), _t("stock_take.product_not_found"))
            return False

        selected_batch = None
        selected_batch_id: int | None = None
        if getattr(product, "tracks_batches", False):
            from cbpos.core.services.batch_service import BatchService

            batches = BatchService.get_batches_for_product(product.id, include_zero_stock=True)
            if len(batches) > 1:
                selected_batch_id = self._choose_batch_for_count(product, batches)
                if selected_batch_id is None:
                    return False
                selected_batch = next((b for b in batches if b.id == selected_batch_id), None)
            elif len(batches) == 1:
                selected_batch = batches[0]
                selected_batch_id = selected_batch.id

        measured = _is_measured(product)
        row = self.item_model.find_row(product.id, selected_batch_id)
        item_id = self.item_model.items[row].id if row is not None else None
        added_item = None
        updated_item = None
        needs_reload = False
        try:
            with StockCountService.authorize_draft(self) as authorization:
                if not authorization:
                    return False
                self._ensure_draft(authorization)
                if item_id is None:
                    added_item = StockCountService.add_single_item(
                        self.current_stock_count.id,
                        product.id,
                        batch_id=selected_batch_id,
                        authorization=authorization,
                    )
                    item_id = added_item.id
                    if getattr(product, "tracks_batches", False) and selected_batch_id is None:
                        needs_reload = True
                if not measured:
                    updated_item = StockCountService.increment_count(item_id, Decimal("1"), authorization=authorization)
        except (ValueError, PermissionError) as e:
            QMessageBox.warning(self, _t("common.error"), self._translate_service_error(e))
            return False

        if needs_reload:
            self._reload_items()
            row = self.item_model.find_row_by_id(item_id)
        else:
            if added_item is not None and row is None:
                added_item.product = product
                added_item.batch = selected_batch
                row = self.item_model.append_item(added_item)
            if updated_item is not None and row is not None:
                self.item_model.update_row(row, updated_item)

        if row is not None:
            index = self.item_model.index(row, StockCountItemModel.COL_COUNTED)
            self.item_table.setCurrentIndex(index)
            self.item_table.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
            item = self.item_model.items[row]
            if measured:
                self.item_table.edit(index)
                self._show_scan_feedback(_t("stock_take.scan_enter_quantity", product=item.product.display_name))
            else:
                counted = _format_count(item.counted_qty, item.product)
                self._show_scan_feedback(
                    _t("stock_take.scan_counted", product=item.product.display_name, counted=counted)
                )
        return True

    def _show_scan_feedback(self, text: str) -> None:
        """Show a short note beside the search box, hidden after SCAN_FEEDBACK_MS."""
        self.lbl_scan_feedback.setText(text)
        self.lbl_scan_feedback.show()
        self._scan_feedback_timer.start()

    def _reload_items(self) -> None:
        """Reload items from the database for the current stock count."""
        if not self.current_stock_count:
            return
        sc = StockCountService.get_stock_count(self.current_stock_count.id)
        if sc:
            self.current_stock_count = sc
            self._set_item_model(StockCountItemModel(list(sc.items), editable=(sc.status == DocumentStatus.DRAFT)))
            self._update_stats()

    def _set_item_model(self, model: StockCountItemModel) -> None:
        """Show ``model`` in the items table, keeping the current cell on Counted."""
        model.override_parent = weakref.ref(self)
        self.item_model = model
        self.item_table.setModel(model)
        # setModel() makes a new selection model, so reconnect every time.
        self.item_table.selectionModel().currentChanged.connect(self._snap_to_counted)
        # A saved count must update progress and enable Finalize right away,
        # not only after the next reload.
        model.dataChanged.connect(self._update_stats)
        model.edit_refused.connect(self._show_scan_feedback)
        model.rowsInserted.connect(self._update_empty_state)
        model.rowsRemoved.connect(self._update_empty_state)
        model.modelReset.connect(self._update_empty_state)
        self._update_empty_state()

    def _update_empty_state(self, *_) -> None:
        """Show empty state overlay when the items table has no rows."""
        if hasattr(self, "empty_items_label"):
            self.empty_items_label.setVisible(self.item_model.rowCount() == 0)

    def _snap_to_counted(self, current: QModelIndex, _previous: QModelIndex) -> None:
        """Keep the current cell on Counted so typing a number edits it (#615)."""
        if current.isValid() and current.column() != StockCountItemModel.COL_COUNTED:
            self.item_table.setCurrentIndex(current.siblingAtColumn(StockCountItemModel.COL_COUNTED))

    def _edit_next_counted(self) -> None:
        """Open the Counted editor on the row below the current one, if any."""
        row = self.item_table.currentIndex().row() + 1
        if 0 < row < self.item_model.rowCount():
            index = self.item_model.index(row, StockCountItemModel.COL_COUNTED)
            self.item_table.setCurrentIndex(index)
            self.item_table.scrollTo(index)
            self.item_table.edit(index)

    @staticmethod
    def _can_request(permission: str, *buttons: QPushButton) -> bool:
        user = AuthService.get_current_user()
        granted = bool(user and PermissionService.user_has_permission(user, permission))
        override = bool(user and not granted and has_override_handler())
        for button in buttons:
            button.setToolTip(_t("manager_override.title") if override else "")
        return granted or override

    def _update_stats(self) -> None:
        """Update the stats bar labels."""
        if not self.current_stock_count:
            self.lbl_items.setText(_t("stock_take.items_count", count=0))
            self.lbl_counted.setText(_t("stock_take.counted_progress", counted=0, total=0))
            self._show_variance_totals(StockCountService.variance_totals([]))
            self.lbl_status.setText(_t("stock_take.status_display", status="---"))
            # No count yet: only starting one makes sense. Without this the
            # buttons kept the last count's state, so Load Products stayed
            # disabled after a Void/Approve even past "New Count" (#615).
            self.btn_load.setEnabled(self._can_request(Permissions.STOCK_TAKE_CREATE, self.btn_load))
            for btn in (self.btn_save_draft, self.btn_finalize, self.btn_approve, self.btn_void):
                btn.setEnabled(False)
            return

        items = self.item_model.items
        total = len(items)
        counted = sum(1 for i in items if i.counted_qty is not None)

        self.lbl_items.setText(_t("stock_take.items_count", count=total))
        self.lbl_counted.setText(_t("stock_take.counted_progress", counted=counted, total=total))
        self._show_variance_totals(StockCountService.variance_totals(items))
        self.lbl_status.setText(
            _t("stock_take.status_display", status=format_document_status(self.current_stock_count.status))
        )

        # Button state
        is_draft = self.current_stock_count.status == DocumentStatus.DRAFT
        is_counted = self.current_stock_count.status == DocumentStatus.COUNTED
        can_edit = self._can_request(Permissions.STOCK_TAKE_CREATE, self.btn_load, self.btn_finalize)
        self.btn_load.setEnabled(is_draft and can_edit)
        self.btn_save_draft.setEnabled(is_draft)
        self.btn_finalize.setEnabled(can_edit and is_draft and counted == total and total > 0)
        can_approve = self._can_request(Permissions.STOCK_TAKE_APPROVE, self.btn_approve, self.btn_void)
        self.btn_approve.setEnabled(is_counted and can_approve)
        self.btn_void.setEnabled((is_draft or is_counted) and can_approve)

    def _show_variance_totals(self, totals: VarianceTotals) -> None:
        """Show net variance (coloured by sign) and total discrepancy on the stats bar."""
        self.lbl_net_variance.setText(_net_variance_text(totals))
        self.lbl_net_variance.setToolTip(_t("stock_take.net_variance_hint"))
        self.lbl_discrepancy.setText(_discrepancy_text(totals))
        self.lbl_discrepancy.setToolTip(_t("stock_take.total_discrepancy_hint"))
        self._net_meaning = _variance_meaning(totals.net)
        self._paint_net_variance()

    def _paint_net_variance(self) -> None:
        """Colour the net variance for its sign in the current theme (#559 palette)."""
        self.lbl_net_variance.setProperty("status", self._net_meaning)
        refresh_style(self.lbl_net_variance)

    def save_draft(self) -> None:
        """Save current state (items are already persisted via update_count)."""
        QMessageBox.information(self, _t("common.saved"), _t("stock_take.draft_saved"))

    def finalize_count(self) -> None:
        """Finalize the count -- validate and set to COUNTED status."""
        if not self.current_stock_count:
            return

        try:
            with StockCountService.authorize_draft(self) as authorization:
                if not authorization:
                    return
                self.current_stock_count = StockCountService.finalize_count(
                    self.current_stock_count.id, authorization=authorization
                )
            self._reload_items()
            QMessageBox.information(
                self,
                _t("stock_take.finalized_title"),
                _t(
                    "stock_take.finalized_message",
                    number=self.current_stock_count.document_number,
                    totals=_totals_block(StockCountService.variance_totals(self.item_model.items)),
                ),
            )
        except (ValueError, PermissionError) as e:
            QMessageBox.warning(self, _t("common.error"), self._translate_service_error(e))

    def approve_and_apply(self) -> None:
        """Approve the count and apply stock adjustments."""
        if not self.current_stock_count:
            return

        if not hasattr(self, "user") or not self.user:
            QMessageBox.warning(self, _t("common.error"), _t("stock_take.user_not_logged_in"))
            return

        # Confirmation
        totals = StockCountService.variance_totals(self.item_model.items)
        reply = QMessageBox.question(
            self,
            _t("stock_take.confirm_approval_title"),
            _t("stock_take.confirm_approval_message", totals=_totals_block(totals)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self.current_stock_count = StockCountService.approve_and_apply(
                self.current_stock_count.id, self.user.id, override_parent=self
            )
            QMessageBox.information(
                self,
                _t("stock_take.applied_title"),
                _t("stock_take.applied_message", number=self.current_stock_count.document_number),
            )
            # The count is finished (it stays in History); clear the form so
            # the next count can start straight away (#615).
            self.reset_form()
        except OverrideCancelled:
            return
        except (ValueError, PermissionError) as e:
            QMessageBox.warning(self, _t("common.error"), self._translate_service_error(e))

    def void_count(self) -> None:
        """Void the current stock count."""
        if not self.current_stock_count:
            return

        reply = QMessageBox.question(
            self,
            _t("stock_take.confirm_void_title"),
            _t("stock_take.confirm_void_message"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self.current_stock_count = StockCountService.void_stock_count(
                self.current_stock_count.id, override_parent=self
            )
            QMessageBox.information(self, _t("stock_take.voided_title"), _t("stock_take.voided_message"))
            self.reset_form()  # Same as after Approve: ready for a new count (#615)
        except OverrideCancelled:
            return
        except (ValueError, PermissionError) as e:
            QMessageBox.warning(self, _t("common.error"), self._translate_service_error(e))

    def reset_form(self) -> None:
        """Reset the form for a new stock count."""
        self.current_stock_count = None
        self._scan_feedback_timer.stop()
        self.lbl_scan_feedback.hide()
        self._set_item_model(StockCountItemModel())
        self.note_input.clear()
        self.search_input.clear()
        self.category_combo.setCurrentIndex(0)
        self._update_stats()

    # ========== History Methods ==========

    def _is_history_shown(self) -> bool:
        """True when the History tab is the current tab."""
        return self.tabs.currentWidget() is self.history_tab

    def _on_tab_changed(self, _index: int) -> None:
        """Reload the history list whenever its tab comes into view (#594)."""
        if self._is_history_shown():
            self.refresh_history()

    def showEvent(self, event) -> None:
        """Reload the history list when the view reopens on the History tab."""
        super().showEvent(event)
        if self._is_history_shown():
            self.refresh_history()

    def refresh_history(self) -> None:
        """Refresh the stock count history table."""
        status = self.hist_status_combo.currentData()

        qd_from = self.hist_date_from.date().toPyDate()
        qd_to = self.hist_date_to.date().toPyDate()
        date_from, date_to = range_for(qd_from, qd_to)

        counts = StockCountService.get_all_stock_counts(status=status, date_from=date_from, date_to=date_to)

        with batch_table_update(self.history_table):
            self.history_table.setRowCount(0)
            self.history_table.clearSpans()
            self._history_ids = []
            self._update_history_actions()

            if not counts:
                self.history_table.setRowCount(1)
                empty_item = QTableWidgetItem(_t("stock_take.no_history_found"))
                empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                empty_item.setForeground(status_color(NEUTRAL))
                empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.history_table.setItem(0, 0, empty_item)
                self.history_table.setSpan(0, 0, 1, self.history_table.columnCount())
                return

            # Hoist LEGB locals
            table = self.history_table
            insert_row = table.insertRow
            set_item = table.setItem
            TableItem = QTableWidgetItem
            RelTimeItem = RelativeTimeTableWidgetItem
            num_align = NUMERIC_ALIGNMENT
            col_items = self.HIST_COL_ITEMS
            col_net = self.HIST_COL_NET
            col_disc = self.HIST_COL_DISCREPANCY
            col_status = self.HIST_COL_STATUS
            user_role = Qt.ItemDataRole.UserRole
            fmt_num = format_number
            fmt_curr = format_currency
            fmt_status = format_document_status
            fmt_net = _format_net
            var_meaning = _variance_meaning
            hist_meanings = _HISTORY_STATUS_MEANINGS
            calc_totals = StockCountService.variance_totals
            pill_setter = set_status_pill
            get_color = status_color
            history_ids = self._history_ids

            for sc in counts:
                row = table.rowCount()
                insert_row(row)
                history_ids.append(sc.id)

                set_item(row, 0, TableItem(sc.document_number))
                set_item(row, 1, RelTimeItem(sc.date))
                set_item(row, 2, TableItem(sc.user.username if sc.user else ""))

                items_item = TableItem(fmt_num(len(sc.items or []), 0))
                items_item.setTextAlignment(num_align)
                set_item(row, col_items, items_item)

                totals = calc_totals(sc.items or [])
                net_item = TableItem(fmt_net(totals.net))
                net_item.setTextAlignment(num_align)
                net_item.setForeground(get_color(var_meaning(totals.net)))
                set_item(row, col_net, net_item)

                discrepancy_item = TableItem(fmt_curr(totals.discrepancy))
                discrepancy_item.setTextAlignment(num_align)
                set_item(row, col_disc, discrepancy_item)

                meaning = hist_meanings.get(sc.status)
                item = TableItem()
                item.setData(user_role, sc.status)
                status_text = fmt_status(sc.status)
                set_item(row, col_status, pill_setter(item, status_text, meaning))

    def _selected_history_row(self) -> int | None:
        """Row of the selected history count, or None (no selection / placeholder row)."""
        rows = self.history_table.selectionModel().selectedRows()
        if not rows:
            return None
        row = rows[0].row()
        return row if 0 <= row < len(self._history_ids) else None

    def _history_row_status(self, row: int) -> str | None:
        """Status code of a history row, read from its status cell."""
        status_item = self.history_table.item(row, self.HIST_COL_STATUS)
        if not status_item:
            return None
        return status_item.data(Qt.ItemDataRole.UserRole) or status_item.text()

    def _update_history_actions(self) -> None:
        """Enable Open for any count; Review for COUNTED (managers); Resume/Discard only for a DRAFT."""
        row = self._selected_history_row()
        status = self._history_row_status(row) if row is not None else None
        is_draft = status == DocumentStatus.DRAFT
        is_counted = status == DocumentStatus.COUNTED
        self.btn_hist_open.setEnabled(row is not None)
        self.btn_hist_review.setEnabled(
            is_counted and self._can_request(Permissions.STOCK_TAKE_APPROVE, self.btn_hist_review)
        )
        self.btn_hist_resume.setEnabled(is_draft)
        self.btn_hist_discard.setEnabled(
            is_draft and self._can_request(Permissions.STOCK_TAKE_APPROVE, self.btn_hist_discard)
        )

    def open_history_report(self, stock_count_id: int) -> None:
        """Show the read-only report for a stock count."""
        dialog = StockCountReportDialog(stock_count_id, self)
        dialog.exec()

    def open_selected_history(self) -> None:
        """Open the report for the selected history row (Open button / Enter)."""
        row = self._selected_history_row()
        if row is not None:
            self.open_history_report(self._history_ids[row])

    def review_selected_history(self) -> None:
        """Reopen the selected COUNTED stock count for manager review/approve/void (G02)."""
        row = self._selected_history_row()
        if row is not None and self._history_row_status(row) == DocumentStatus.COUNTED:
            self.review_counted_count(self._history_ids[row])

    def review_counted_count(self, stock_count_id: int) -> None:
        """Reload a finalized COUNTED count as read-only for manager approval or void (G02)."""
        if not self._can_request(Permissions.STOCK_TAKE_APPROVE):
            QMessageBox.warning(self, _t("common.error"), _t("errors.permission_denied"))
            return
        sc = StockCountService.get_stock_count(stock_count_id)
        if not sc or sc.status != DocumentStatus.COUNTED:
            QMessageBox.warning(
                self,
                _t("common.error"),
                t_or(
                    "stock_take.review_failed",
                    "This finalized count could not be loaded — it may have already been approved or voided.",
                ),
            )
            return

        self.current_stock_count = sc
        self._set_item_model(StockCountItemModel(list(sc.items), editable=False))
        self._update_stats()
        self.tabs.setCurrentIndex(0)

    def resume_selected_history(self) -> None:
        """Resume the selected DRAFT count in New Count."""
        row = self._selected_history_row()
        if row is not None and self._history_row_status(row) == DocumentStatus.DRAFT:
            self.resume_draft_count(self._history_ids[row])

    def discard_selected_history(self) -> None:
        """Discard (void) the selected DRAFT count, after confirmation."""
        row = self._selected_history_row()
        if row is not None and self._history_row_status(row) == DocumentStatus.DRAFT:
            self.discard_draft_count(self._history_ids[row])

    def on_history_double_click(self, index: QModelIndex) -> None:
        """Open stock count report dialog on double-click."""
        row = index.row()
        if 0 <= row < len(self._history_ids):
            self.open_history_report(self._history_ids[row])

    def show_history_context_menu(self, position) -> None:
        """Offer Open on any history row, plus Resume/Discard on a DRAFT (#312, #594).

        Without Resume/Discard, a DRAFT count that outlives the session it
        was started in (app restart, navigating away) has no way back into
        an editable state and no way to be discarded either -- it just
        accumulates as permanent, unfinishable clutter. The same actions
        sit in the row under the table.
        """
        row = self.history_table.indexAt(position).row()
        if row < 0 or row >= len(self._history_ids):
            return
        self.history_table.selectRow(row)
        stock_count_id = self._history_ids[row]

        status = self._history_row_status(row)
        is_draft = status == DocumentStatus.DRAFT
        is_counted = status == DocumentStatus.COUNTED
        menu = build_menu(
            [
                MenuAction(
                    label=_t("stock_take.hist_btn_open"),
                    icon=Icons.DOCUMENTS,
                    callback=lambda: self.open_history_report(stock_count_id),
                ),
                MenuAction(
                    label=_t("stock_take.hist_btn_review"),
                    icon=Icons.SUCCESS,
                    visible=is_counted,
                    enabled=self._can_request(Permissions.STOCK_TAKE_APPROVE),
                    callback=lambda: self.review_counted_count(stock_count_id),
                ),
                MenuAction(
                    label=_t("stock_take.context_resume"),
                    icon=Icons.EDIT,
                    visible=is_draft,
                    callback=lambda: self.resume_draft_count(stock_count_id),
                ),
                MenuAction(
                    label=_t("stock_take.context_discard_draft"),
                    icon=Icons.DELETE,
                    danger=True,
                    visible=is_draft,
                    enabled=self._can_request(Permissions.STOCK_TAKE_APPROVE),
                    callback=lambda: self.discard_draft_count(stock_count_id),
                ),
            ],
            parent=self,
        )
        menu.exec(self.history_table.viewport().mapToGlobal(position))

    def resume_draft_count(self, stock_count_id: int) -> None:
        """Reload a DRAFT count from History as the active count in New Count."""
        sc = StockCountService.get_stock_count(stock_count_id)
        if not sc or sc.status != DocumentStatus.DRAFT:
            QMessageBox.warning(self, _t("common.error"), _t("stock_take.resume_failed"))
            return

        self.current_stock_count = sc
        self._set_item_model(StockCountItemModel(list(sc.items)))
        self._update_stats()
        self.tabs.setCurrentIndex(0)

    def discard_draft_count(self, stock_count_id: int) -> None:
        """Void an abandoned DRAFT count directly from History."""
        reply = QMessageBox.question(
            self,
            _t("stock_take.confirm_discard_title"),
            _t("stock_take.confirm_discard_message"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            StockCountService.void_stock_count(stock_count_id, override_parent=self)
            if self.current_stock_count and self.current_stock_count.id == stock_count_id:
                self.reset_form()
            self.refresh_history()
        except OverrideCancelled:
            return
        except (ValueError, PermissionError) as e:
            QMessageBox.warning(self, _t("common.error"), self._translate_service_error(e))

    def set_user(self, user) -> None:
        """Store the logged-in user for permission checks and count creation."""
        self.user = user
        self._update_stats()
        self._update_history_actions()

    def on_activated(self) -> None:
        """Reload when this view is shown again, so the user never sees stale data."""
        self.refresh_history()
