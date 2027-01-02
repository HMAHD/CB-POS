"""
Advanced Product Search Dialog ([F3]).
Supports filters: Category, Supplier, Price Range, pagination, error/retry,
qty*term parsing, and strict stale-result invalidation (#1123).
"""

import logging
from decimal import Decimal
from typing import Any

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from cbpos.core.services.category_service import CategoryService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.supplier_service import SupplierService
from cbpos.core.utils.formatters import format_currency, format_quantity, get_currency_symbol
from cbpos.i18n import _t
from cbpos.ui.dialogs.input_parsing import parse_search_query_and_qty
from cbpos.ui.resources.icons import Icons
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)


class _FilteredSearchWorker(QThread):
    """Run paginated SQL-filtered product search off the Qt UI thread."""

    finished_result = pyqtSignal(int, object, str, bool)

    def __init__(
        self,
        generation: int,
        query: str = "",
        category_id: int | None = None,
        supplier_id: int | None = None,
        min_price: Any = None,
        max_price: Any = None,
        limit: int = 101,
        offset: int = 0,
        append: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.finished.connect(self.deleteLater)
        self.generation = generation
        self.query = query
        self.category_id = category_id
        self.supplier_id = supplier_id
        self.min_price = min_price
        self.max_price = max_price
        self.limit = limit
        self.offset = offset
        self.append = append

    def run(self) -> None:
        """Execute filtered product search with offset and limit+1 truncation probe."""
        try:
            results = ProductService().search_products_filtered(
                query=self.query,
                category_id=self.category_id,
                supplier_id=self.supplier_id,
                min_price=self.min_price,
                max_price=self.max_price,
                limit=self.limit,
                offset=self.offset,
            )
            self.finished_result.emit(self.generation, results, "", self.append)
        except Exception as exc:
            logger.exception("AdvancedSearchDialog search worker failed: %s", exc)
            self.finished_result.emit(self.generation, [], str(exc), self.append)


class AdvancedSearchDialog(QDialog):
    """
    Advanced Product Search Dialog (F3).
    Supports filters: Category, Supplier, Price Range.
    """

    DEFAULT_PAGE_SIZE = 100

    product_selected = pyqtSignal(object)  # Emits selected Product (backwards compatible)
    product_selected_with_qty = pyqtSignal(object, object)  # Emits (Product, Decimal qty)

    def __init__(self, parent=None):
        """Initialize the dialog and load filter options."""
        super().__init__(parent)
        self.setWindowTitle(_t("advanced_search.title"))
        self.setMinimumSize(840, 540)
        self.resize(920, 600)
        self.setObjectName("AdvancedSearchDialog")
        self.product_service = ProductService()
        self.page_size = self.DEFAULT_PAGE_SIZE
        self._search_gen: int = 0
        self._searching: bool = False
        self._results_valid: bool = False
        self._has_error: bool = False
        self._offset: int = 0
        self._has_more: bool = False
        self._products: list = []
        self.parsed_query_qty: Decimal = Decimal("1")
        self.selected_quantity: Decimal = Decimal("1")
        self._destroyed_flag = [False]
        from cbpos.core.utils.destroy_hooks import call_on_destroyed

        def _mark_destroyed(flag):
            flag[0] = True

        call_on_destroyed(self, _mark_destroyed, self._destroyed_flag)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self.perform_search)
        self.init_ui()
        self.load_filters()
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

    def init_ui(self):
        """Build the search filters, error banner, results table, and keyboard shortcuts."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # Title
        self.title_label = QLabel("")
        self.title_label.setObjectName("AdvSearchTitle")
        layout.addWidget(self.title_label)

        # Filters Row 1: Search + Category + Supplier
        filter_row1 = QHBoxLayout()
        filter_row1.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("SearchInput")
        self.search_input.setPlaceholderText("")
        self.search_input.textChanged.connect(self._schedule_search)
        filter_row1.addWidget(self.search_input, stretch=2)

        self.category_combo = QComboBox()
        self.category_combo.setObjectName("SearchCategoryCombo")
        self.category_combo.addItem(_t("advanced_search.all_categories"), None)
        self.category_combo.currentIndexChanged.connect(self.perform_search)
        filter_row1.addWidget(self.category_combo, stretch=1)

        self.supplier_combo = QComboBox()
        self.supplier_combo.setObjectName("SearchSupplierCombo")
        self.supplier_combo.addItem(_t("advanced_search.all_suppliers"), None)
        self.supplier_combo.currentIndexChanged.connect(self.perform_search)
        filter_row1.addWidget(self.supplier_combo, stretch=1)

        layout.addLayout(filter_row1)

        # Filters Row 2: Price Range
        filter_row2 = QHBoxLayout()
        filter_row2.setSpacing(10)

        self.lbl_price = QLabel("")
        self.lbl_price.setObjectName("SearchFilterLabel")
        filter_row2.addWidget(self.lbl_price)

        self.price_min = QDoubleSpinBox()
        self.price_min.setObjectName("SearchPriceMin")
        self.price_min.setRange(0, 999999999.99)
        self.price_min.setPrefix(f"{get_currency_symbol()} ")
        self.price_min.valueChanged.connect(self.perform_search)
        filter_row2.addWidget(self.price_min)

        self.lbl_to = QLabel("")
        self.lbl_to.setObjectName("SearchFilterLabel")
        filter_row2.addWidget(self.lbl_to)

        self.price_max = QDoubleSpinBox()
        self.price_max.setObjectName("SearchPriceMax")
        self.price_max.setRange(0, 999999999.99)
        self.price_max.blockSignals(True)
        self.price_max.setValue(999999999.99)
        self.price_max.blockSignals(False)
        self.price_max.setPrefix(f"{get_currency_symbol()} ")
        self.price_max.valueChanged.connect(self.perform_search)
        filter_row2.addWidget(self.price_max)

        filter_row2.addStretch()
        layout.addLayout(filter_row2)

        # Distinct Error State Banner (W09)
        self.error_banner = QFrame()
        self.error_banner.setObjectName("SearchErrorBanner")
        error_layout = QHBoxLayout(self.error_banner)
        error_layout.setContentsMargins(12, 10, 12, 10)
        error_layout.setSpacing(10)
        self.lbl_error = QLabel("")
        self.lbl_error.setWordWrap(True)
        error_layout.addWidget(self.lbl_error, stretch=1)
        self.btn_retry = QPushButton("")
        self.btn_retry.setObjectName("BtnSearchRetry")
        self.btn_retry.clicked.connect(self.perform_search)
        error_layout.addWidget(self.btn_retry)
        self.error_banner.setVisible(False)
        layout.addWidget(self.error_banner)

        # Results Table
        self.table = QTableWidget()
        self.table.setObjectName("SearchResultsTable")
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["", "", "", "", ""])
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.Stretch,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        attach_table_empty_state(self.table, Icons.SEARCH, "common.no_items")
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.doubleClicked.connect(self.on_select)
        self.table.itemSelectionChanged.connect(self._update_select_enabled)
        layout.addWidget(self.table)

        # Bottom Bar: Result count + Load More + Buttons
        btn_layout = QHBoxLayout()

        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("SearchResultCount")
        btn_layout.addWidget(self.lbl_count)

        self.btn_load_more = QPushButton("")
        self.btn_load_more.setObjectName("BtnSearchLoadMore")
        self.btn_load_more.setVisible(False)
        self.btn_load_more.clicked.connect(self._load_more)
        btn_layout.addWidget(self.btn_load_more)

        btn_layout.addStretch()

        self.btn_select = QPushButton("")
        self.btn_select.setObjectName("BtnSearchSelect")
        self.btn_select.setEnabled(False)
        self.btn_select.clicked.connect(self.on_select)
        btn_layout.addWidget(self.btn_select)

        self.btn_cancel = QPushButton("")
        self.btn_cancel.setObjectName("BtnCancel")
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel)

        layout.addLayout(btn_layout)

        # Shortcuts
        QShortcut(QKeySequence(Qt.Key.Key_Return), self).activated.connect(self._on_return_pressed)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self).activated.connect(self._on_return_pressed)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.reject)

        # Focus
        self.search_input.setFocus()

        # Apply translations
        self.retranslate_ui()

    def _sync_count_label(self) -> None:
        """Render the status/result count label preserving error, loading, and truncation states."""
        if self._has_error:
            self.lbl_count.setText(_t("advanced_search.error_count"))
        elif self._searching:
            self.lbl_count.setText(_t("advanced_search.searching"))
        elif self._has_more:
            self.lbl_count.setText(_t("advanced_search.result_count_more", count=len(self._products)))
        else:
            self.lbl_count.setText(_t("advanced_search.result_count", count=len(self._products)))

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t()."""
        self.setWindowTitle(_t("advanced_search.title"))
        self.title_label.setText(_t("advanced_search.title_alt"))
        self.search_input.setPlaceholderText(_t("advanced_search.search_placeholder"))
        self.lbl_price.setText(_t("advanced_search.price_label"))
        self.lbl_to.setText(_t("advanced_search.price_to"))
        self.lbl_error.setText(_t("advanced_search.error_message"))
        self.btn_retry.setText(_t("advanced_search.btn_retry"))
        self.btn_load_more.setText(_t("advanced_search.btn_load_more"))
        self.table.setHorizontalHeaderLabels(
            [
                _t("advanced_search.header_name"),
                _t("advanced_search.header_barcode"),
                _t("advanced_search.header_stock"),
                _t("advanced_search.header_price"),
                _t("advanced_search.header_category"),
            ]
        )
        align_numeric_headers(self.table, (2, 3))
        self._sync_count_label()
        self.btn_select.setText(_t("advanced_search.btn_select"))
        self.btn_cancel.setText(_t("advanced_search.btn_cancel"))

    def load_filters(self):
        """Load categories and suppliers for filters."""
        self.category_combo.blockSignals(True)
        for cat in CategoryService.get_all():
            self.category_combo.addItem(cat.name, cat.id)
        self.category_combo.blockSignals(False)

        self.supplier_combo.blockSignals(True)
        for sup in SupplierService.get_all_suppliers():
            self.supplier_combo.addItem(sup.company_name, sup.id)
        self.supplier_combo.blockSignals(False)

    def _get_text_color(self) -> QColor:
        """Get theme-aware text color."""
        from cbpos.core.services.theme_service import ThemeService
        from cbpos.ui.styles.tokens import THEME_TOKENS

        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        return QColor(tokens["TEXT"])

    def _invalidate_results(self) -> None:
        """Immediately clear stale results and disable selection on any filter change (W07)."""
        self._search_gen += 1
        self._searching = True
        self._results_valid = False
        self._has_error = False
        self._offset = 0
        self._has_more = False
        self._products = []
        self.error_banner.setVisible(False)
        self.table.setVisible(True)
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)
        self.table.setRowCount(0)
        self.btn_load_more.setVisible(False)
        self.btn_select.setEnabled(False)
        self._sync_count_label()

    def _can_select_current(self) -> bool:
        if not self._results_valid or self._has_error:
            return False
        row = self.table.currentRow()
        if row < 0:
            return False
        item = self.table.item(row, 0)
        return item is not None and item.data(Qt.ItemDataRole.UserRole) is not None

    def _update_select_enabled(self) -> None:
        self.btn_select.setEnabled(self._can_select_current())

    def _schedule_search(self) -> None:
        self._invalidate_results()
        self._search_timer.start()

    def done(self, result: int) -> None:
        """Stop debounce timer when dialog closes."""
        self._search_timer.stop()
        super().done(result)

    def _start_search(self, *, offset: int = 0, append: bool = False) -> None:
        from cbpos.ui import workers

        if not append:
            self._invalidate_results()
        else:
            self._searching = True
            self.btn_load_more.setEnabled(False)
            self._sync_count_label()

        parsed_qty, clean_query = parse_search_query_and_qty(self.search_input.text())
        self.parsed_query_qty = parsed_qty
        category_id = self.category_combo.currentData()
        supplier_id = self.supplier_combo.currentData()
        min_price = Decimal(str(self.price_min.value()))
        max_price = Decimal(str(self.price_max.value()))

        gen = self._search_gen
        worker = _FilteredSearchWorker(
            gen,
            query=clean_query,
            category_id=category_id,
            supplier_id=supplier_id,
            min_price=min_price,
            max_price=max_price,
            limit=self.page_size + 1,
            offset=offset,
            append=append,
        )
        worker.finished_result.connect(self._on_search_results)
        workers.start_background_job(worker)

    def perform_search(self):
        """Execute SQL-filtered search off the UI thread (#1100 P1 #20, #1123)."""
        self._search_timer.stop()
        self._start_search(offset=0, append=False)

    def _load_more(self) -> None:
        if not self._has_more or self._has_error:
            return
        self._start_search(offset=self._offset, append=True)

    def _append_rows(self, products: list, start_row: int) -> None:
        text_brush = QBrush(self._get_text_color())
        TableItem = QTableWidgetItem
        num_align = NUMERIC_ALIGNMENT
        user_role = Qt.ItemDataRole.UserRole
        set_item = self.table.setItem

        for idx, product in enumerate(products):
            row = start_row + idx
            name_item = TableItem(ProductService.display_name(product))
            name_item.setForeground(text_brush)
            set_item(row, 0, name_item)

            barcode_item = TableItem(product.barcode)
            barcode_item.setForeground(text_brush)
            set_item(row, 1, barcode_item)

            stock_text = format_quantity(product.stock_qty, getattr(product, "unit", None))
            stock_item = TableItem(stock_text)
            stock_item.setTextAlignment(num_align)
            stock_item.setForeground(text_brush)
            set_item(row, 2, stock_item)

            price_item = TableItem(format_currency(product.price))
            price_item.setTextAlignment(num_align)
            price_item.setForeground(text_brush)
            set_item(row, 3, price_item)

            cat_name = product.category.name if product.category else "-"
            cat_item = TableItem(cat_name)
            cat_item.setForeground(text_brush)
            set_item(row, 4, cat_item)

            name_item.setData(user_role, product)

    def _on_search_results(self, gen: int, filtered: list, error: str, append: bool = False) -> None:
        if self._destroyed_flag[0] or gen != self._search_gen:
            return

        if error:
            self._searching = False
            self._has_error = True
            self._results_valid = False
            self._has_more = False
            self._products = []
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
            self.table.setRowCount(0)
            self.table.setVisible(False)
            self.lbl_error.setText(_t("advanced_search.error_message"))
            self.lbl_error.setToolTip(error)
            self.error_banner.setVisible(True)
            self.btn_load_more.setVisible(False)
            self.btn_load_more.setEnabled(True)
            self.btn_select.setEnabled(False)
            self._sync_count_label()
            return

        self._searching = False
        self._has_error = False
        self._results_valid = True
        self.error_banner.setVisible(False)
        self.table.setVisible(True)

        rows = list(filtered or [])
        has_more = len(rows) > self.page_size
        page_rows = rows[: self.page_size]
        self._has_more = has_more

        if append:
            start_row = len(self._products)
            self._products.extend(page_rows)
            self._offset = len(self._products)
            with batch_table_update(self.table):
                self.table.setRowCount(len(self._products))
                self._append_rows(page_rows, start_row)
        else:
            self._products = page_rows
            self._offset = len(self._products)
            with batch_table_update(self.table):
                self.table.setRowCount(len(self._products))
                self._append_rows(self._products, 0)
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)

        self.btn_load_more.setVisible(has_more)
        self.btn_load_more.setEnabled(True)
        self._sync_count_label()
        self._update_select_enabled()

    def _on_return_pressed(self) -> None:
        """Activate focused action button instead of stealing Return for row selection."""
        focus = self.focusWidget()
        if isinstance(focus, QPushButton) and focus.isEnabled():
            if focus in (self.btn_retry, self.btn_load_more, self.btn_cancel):
                focus.click()
                return
        self.on_select()

    def on_select(self):
        """Emit selected product (and parsed quantity) only when fresh results are valid."""
        if not self._can_select_current():
            return
        row = self.table.currentRow()
        product = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.selected_quantity = self.parsed_query_qty
        self.product_selected_with_qty.emit(product, self.selected_quantity)
        self.product_selected.emit(product)
        self.accept()
