"""Unified Stock Control destination combining Reorder, Stock Count, and Adjustments (#971 / UM-5)."""

from __future__ import annotations

import weakref
from decimal import Decimal
from typing import Any

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.permissions import STOCK_CONTROL_TAB_PERMISSIONS, Permissions
from cbpos.core.services.inventory_service import InventoryService, StockAdjustmentRow
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import format_datetime, format_quantity, format_signed
from cbpos.core.utils.permission_helper import check_permission_with_override
from cbpos.core.utils.terminal_guard import catalog_is_read_only
from cbpos.i18n import _t, get_language, register_language_callback
from cbpos.ui.components.activation import Activatable, activate
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.constants import BAR_ITEM_SPACING
from cbpos.ui.dialogs.stock_adjustment_dialog import StockAdjustmentDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import DANGER, SUCCESS, status_color
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.views.reorder_view import ReorderView
from cbpos.ui.views.stock_take_view import StockTakeView
from cbpos.ui.widgets.page_header import PageHeader
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.workers import (
    AdjustmentProductsLoadWorker,
    StockAdjustmentsLoadWorker,
    start_background_job,
)


def _mark_tab_destroyed(tab_ref: weakref.ref[StockAdjustmentsTab]) -> None:
    """Safely mark a dying StockAdjustmentsTab without connecting a lambda to destroyed."""
    tab = tab_ref()
    if tab is not None:
        tab._is_destroyed = True


class SelectProductForAdjustmentDialog(FormDialog):
    """Searchable picker dialog to choose a product before launching StockAdjustmentDialog (#794)."""

    PRODUCT_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, products: list[Any], parent: QWidget | None = None) -> None:
        super().__init__(
            _t("stock_control.pick_product_title"),
            primary_key="stock_control.btn_select_product",
            cancel_key="common.cancel",
            primary_object_name="BtnPickAdjustProduct",
            cancel_object_name="BtnCancelPickProduct",
            min_width=560,
            parent=parent,
        )
        self.setObjectName("SelectProductForAdjustmentDialog")
        self.resize(620, 460)
        self._products = list(products or [])
        self._products_by_id = {int(p.id): p for p in self._products}
        self._selected_product: Any | None = None

        self.search_input = QLineEdit()
        self.search_input.setObjectName("AdjustPickerSearchInput")
        self.search_input.setPlaceholderText(_t("stock_control.pick_product_search"))
        self.search_input.textChanged.connect(self._apply_filter)
        self.add_field("search", _t("common.search"), self.search_input)

        self.table = QTableWidget(0, 3)
        self.table.setObjectName("AdjustPickerTable")
        self.table.setMinimumHeight(260)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setHorizontalHeaderLabels(
            [
                _t("reorder.barcode"),
                _t("reorder.product"),
                _t("reorder.current_stock"),
            ]
        )
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        align_numeric_headers(self.table, [2])
        self.table.doubleClicked.connect(self._on_double_click)
        self.add_field("product", _t("reorder.product"), self.table, required=True)

        self._apply_filter("")
        self.set_validator(self._validate_selection)
        self.search_input.setFocus()

    def _apply_filter(self, text: str) -> None:
        needle = (text or "").strip().lower()
        lang = get_language()
        matched: list[Any] = []
        for prod in self._products:
            name = ProductService.display_name(prod, lang) or getattr(prod, "name_en", "") or ""
            barcode = getattr(prod, "barcode", "") or ""
            hay = f"{barcode} {getattr(prod, 'name_en', '') or ''} {name}".lower()
            if not needle or needle in hay:
                matched.append(prod)

        with batch_table_update(self.table):
            self.table.setRowCount(len(matched))
            for row, prod in enumerate(matched):
                barcode_item = QTableWidgetItem(getattr(prod, "barcode", "") or "")
                barcode_item.setData(self.PRODUCT_ROLE, int(prod.id))
                self.table.setItem(row, 0, barcode_item)

                display = ProductService.display_name(prod, lang) or getattr(prod, "name_en", "") or ""
                self.table.setItem(row, 1, QTableWidgetItem(display))

                places = 3 if getattr(prod, "is_weighted", False) else 0
                qty_text = format_quantity(Decimal(str(getattr(prod, "stock_qty", 0))), places)
                qty_item = QTableWidgetItem(qty_text)
                qty_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.table.setItem(row, 2, qty_item)

        if matched:
            self.table.selectRow(0)

    def _on_double_click(self, index) -> None:
        if index.isValid():
            self.submit()

    def _validate_selection(self) -> bool:
        self.clear_errors()
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self.set_field_error("product", _t("stock_control.pick_product_required"))
            return False
        pid_item = self.table.item(rows[0].row(), 0)
        pid = pid_item.data(self.PRODUCT_ROLE) if pid_item is not None else None
        product = self._products_by_id.get(pid)
        if product is None:
            self.set_field_error("product", _t("stock_control.pick_product_required"))
            return False
        self._selected_product = product
        return True

    def selected_product(self) -> Any | None:
        """Return the confirmed Product object, or None."""
        return self._selected_product


class StockAdjustmentsTab(QWidget, Activatable):
    """Stock Control -> Adjustments tab wrapping #794 StockAdjustmentDialog and adjustment history."""

    adjustment_recorded = pyqtSignal()

    def __init__(
        self,
        inventory_service: InventoryService | None = None,
        *,
        load_on_init: bool = True,
    ) -> None:
        super().__init__()
        self.user = None
        self.inventory_service = inventory_service or InventoryService()
        self._is_destroyed = False
        self._load_gen = 0
        self._products_gen = 0
        self._picker_busy = False
        self._rows: list[StockAdjustmentRow] = []

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self.load_adjustments)

        self.init_ui()
        self._update_theme_icons()
        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            tab = self_ref()
            if tab is not None and not tab._is_destroyed:
                tab._update_theme_icons()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)
        call_on_destroyed(self, _mark_tab_destroyed, self_ref)
        if load_on_init:
            self.load_adjustments()

    def _update_theme_icons(self) -> None:
        """Refresh button icons with current theme tokens."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        if hasattr(self, "btn_refresh"):
            self.btn_refresh.setIcon(Icons.get(Icons.HISTORY, color=tokens["TEXT"]))
        if hasattr(self, "btn_new_adjustment"):
            Icons.apply_button_icon(self.btn_new_adjustment, Icons.ADD, tokens["ON_PRIMARY"], size=14, gap=6)

    def init_ui(self) -> None:
        """Build filter toolbar, adjustment history table, and Adjust Stock action."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self._page_header = PageHeader(Icons.INVENTORY)
        layout.addWidget(self._page_header)

        self._toolbar = QHBoxLayout()
        self._toolbar.setSpacing(BAR_ITEM_SPACING)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("AdjustmentsSearchInput")
        self.search_input.setMinimumWidth(240)
        self.search_input.textChanged.connect(self._on_search_changed)
        self.search_input.returnPressed.connect(self.load_adjustments)
        self._toolbar.addWidget(self.search_input, 1)

        self.reason_combo = QComboBox()
        self.reason_combo.setObjectName("AdjustmentsReasonCombo")
        self.reason_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.reason_combo.addItem("", None)
        self.reason_combo.addItem("", "DAMAGED")
        self.reason_combo.addItem("", "EXPIRED")
        self.reason_combo.addItem("", "THEFT")
        self.reason_combo.addItem("", "FOUND")
        self.reason_combo.addItem("", "CORRECTION")
        self.reason_combo.addItem("", "OTHER")
        self.reason_combo.currentIndexChanged.connect(self.load_adjustments)
        self._toolbar.addWidget(self.reason_combo)

        self.btn_refresh = QPushButton()
        self.btn_refresh.setObjectName("BtnAdjustmentsRefresh")
        self.btn_refresh.setProperty("class", "secondary")
        self.btn_refresh.setIconSize(QSize(14, 14))
        self.btn_refresh.clicked.connect(self.load_adjustments)
        self._toolbar.addWidget(self.btn_refresh)

        self.btn_new_adjustment = QPushButton()
        self.btn_new_adjustment.setObjectName("BtnNewStockAdjustment")
        self.btn_new_adjustment.setProperty("class", "primary")
        self.btn_new_adjustment.clicked.connect(self.open_new_adjustment)
        self._page_header.add_action(self.btn_new_adjustment)

        layout.addLayout(self._toolbar)

        self.table = QTableWidget(0, 8)
        self.table.setObjectName("StockAdjustmentsTable")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
                6: QHeaderView.ResizeMode.Stretch,
                7: QHeaderView.ResizeMode.ResizeToContents,
            },
            minimum_section_size=55,
        )
        self.empty_state_widget = attach_table_empty_state(
            self.table,
            Icons.INVENTORY,
            "stock_control.adjustments_empty_title",
            "stock_control.adjustments_empty_subtitle",
        )
        layout.addWidget(self.table, 1)

        self._update_action_states()

    def _refresh_flow_layouts(self) -> None:
        if hasattr(self, "reason_combo"):
            self.reason_combo.adjustSize()
            self.reason_combo.updateGeometry()
        if hasattr(self, "_toolbar") and self._toolbar is not None:
            self._toolbar.invalidate()
            self._toolbar.activate()

    def retranslate_ui(self) -> None:
        """Update localized labels and headers."""
        self._page_header.set_title(_t("stock_control.tab_adjustments"))
        self._page_header.set_subtitle(_t("stock_control.adjustments_subtitle"))
        self.search_input.setPlaceholderText(_t("stock_control.adjustments_search_placeholder"))
        self.reason_combo.blockSignals(True)
        try:
            self.reason_combo.setItemText(0, _t("common.all"))
            self.reason_combo.setItemText(1, _t("stock_adjust.reason_damaged"))
            self.reason_combo.setItemText(2, _t("stock_adjust.reason_expired"))
            self.reason_combo.setItemText(3, _t("stock_adjust.reason_theft"))
            self.reason_combo.setItemText(4, _t("stock_adjust.reason_found"))
            self.reason_combo.setItemText(5, _t("stock_adjust.reason_correction"))
            self.reason_combo.setItemText(6, _t("stock_control.reason_other"))
        finally:
            self.reason_combo.blockSignals(False)

        self.btn_refresh.setText(_t("common.refresh"))
        self.btn_new_adjustment.setText(_t("stock_control.btn_adjust_stock"))

        self.table.setHorizontalHeaderLabels(
            [
                _t("common.date"),
                _t("reorder.product"),
                _t("reorder.barcode"),
                _t("stock_adjust.batch"),
                _t("stock_control.col_change"),
                _t("stock_control.col_new_qty"),
                _t("stock_adjust.reason"),
                _t("stock_take.hist_col_user"),
            ]
        )
        align_numeric_headers(self.table, [4, 5])
        if self._rows:
            self._populate_table(self._rows)
        self._refresh_flow_layouts()

    def set_user(self, user) -> None:
        """Store the logged-in user and refresh button state."""
        self.user = user
        self._update_action_states()

    def _update_action_states(self) -> None:
        read_only = catalog_is_read_only() or self._picker_busy
        self.btn_new_adjustment.setEnabled(not read_only)

    def _on_search_changed(self, _text: str) -> None:
        self._search_timer.start()

    def load_adjustments(self) -> None:
        """Fetch recent manual adjustments off the Qt UI thread."""
        self._load_gen += 1
        gen = self._load_gen
        worker = StockAdjustmentsLoadWorker(
            gen,
            search=self.search_input.text(),
            reason=self.reason_combo.currentData(),
        )
        worker.finished_result.connect(self._on_adjustments_loaded)
        start_background_job(worker)

    def _on_adjustments_loaded(self, generation: int, rows: object, error_message: str) -> None:
        if self._is_destroyed or generation != self._load_gen:
            return
        if error_message or rows is None:
            msg = translate_error(error_message) if error_message else _t("common.unknown_error")
            QMessageBox.warning(self, _t("common.error"), msg)
            return
        self._rows = list(rows)
        self._populate_table(self._rows)

    @staticmethod
    def _localized_reason(raw_reason: str) -> str:
        text = (raw_reason or "").strip()
        if not text:
            return ""
        code, sep, detail = text.partition(":")
        key_map = {
            "DAMAGED": "stock_adjust.reason_damaged",
            "EXPIRED": "stock_adjust.reason_expired",
            "THEFT": "stock_adjust.reason_theft",
            "FOUND": "stock_adjust.reason_found",
            "CORRECTION": "stock_adjust.reason_correction",
            "OTHER": "stock_control.reason_other",
        }
        key = key_map.get(code.strip().upper())
        if not key:
            return text
        label = _t(key)
        note = detail.strip() if sep else ""
        return f"{label}: {note}" if note else label

    def _populate_table(self, rows: list[StockAdjustmentRow]) -> None:
        with batch_table_update(self.table):
            self.table.setRowCount(len(rows))
            color_gain = status_color(SUCCESS)
            color_loss = status_color(DANGER)

            for r, row_data in enumerate(rows):
                self.table.setItem(r, 0, QTableWidgetItem(format_datetime(row_data.timestamp)))
                self.table.setItem(r, 1, QTableWidgetItem(row_data.product_name))
                self.table.setItem(r, 2, QTableWidgetItem(row_data.barcode))
                self.table.setItem(r, 3, QTableWidgetItem(row_data.batch_label or "-"))

                places = 3 if row_data.is_weighted else 0
                change_text = format_signed(
                    row_data.qty_change,
                    lambda value, p=places: format_quantity(value, p),
                )
                change_item = QTableWidgetItem(change_text)
                change_item.setTextAlignment(NUMERIC_ALIGNMENT)
                if row_data.qty_change > 0:
                    change_item.setForeground(color_gain)
                elif row_data.qty_change < 0:
                    change_item.setForeground(color_loss)
                self.table.setItem(r, 4, change_item)

                new_qty_item = QTableWidgetItem(format_quantity(row_data.new_qty, places))
                new_qty_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.table.setItem(r, 5, new_qty_item)

                self.table.setItem(r, 6, QTableWidgetItem(self._localized_reason(row_data.reason)))
                self.table.setItem(r, 7, QTableWidgetItem(row_data.username))

    def open_new_adjustment(self) -> None:
        """Authorize, load products off-thread, pick product, and open #794 StockAdjustmentDialog."""
        if self._picker_busy or catalog_is_read_only():
            return
        if not check_permission_with_override(Permissions.INVENTORY_STOCK_ADJUST, self):
            return

        self._products_gen += 1
        gen = self._products_gen
        self._picker_busy = True
        self._update_action_states()
        worker = AdjustmentProductsLoadWorker(gen)
        worker.finished_result.connect(self._on_products_loaded)
        start_background_job(worker)

    def _on_products_loaded(self, generation: int, products: object, error_message: str) -> None:
        if self._is_destroyed or generation != self._products_gen:
            return
        self._picker_busy = False
        self._update_action_states()

        if error_message or products is None:
            msg = translate_error(error_message) if error_message else _t("common.unknown_error")
            QMessageBox.warning(self, _t("common.error"), msg)
            return

        product_list = list(products)
        if not product_list:
            QMessageBox.information(self, _t("common.notice"), _t("stock_control.no_products_to_adjust"))
            return

        picker = SelectProductForAdjustmentDialog(product_list, parent=self)
        if not picker.exec():
            return

        product = picker.selected_product()
        if product is None:
            return

        dialog = StockAdjustmentDialog(product, inventory_service=self.inventory_service, parent=self)
        if dialog.exec():
            self.load_adjustments()
            self.adjustment_recorded.emit()

    def on_activated(self) -> None:
        """Reload adjustments when the tab becomes visible."""
        self._update_action_states()
        self.load_adjustments()


class StockControlView(QWidget, Activatable):
    """Combined Stock Control sidebar destination with Reorder, Stock Count, and Adjustments tabs."""

    navigate_to_purchase = pyqtSignal(list, int)
    open_product_requested = pyqtSignal(int)

    TAB_KEYS = ("reorder", "stock_count", "adjustments")

    def __init__(self) -> None:
        super().__init__()
        self.user = None
        self.init_ui()
        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

    def init_ui(self) -> None:
        """Build the 3 inner tabs sharing Stock Control."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("StockControlTabs")
        layout.addWidget(self.tabs)

        self.reorder_view = ReorderView()
        self.reorder_view.navigate_to_purchase.connect(self.navigate_to_purchase.emit)
        self.reorder_view.open_product_requested.connect(self.open_product_requested.emit)
        self.tabs.addTab(self.reorder_view, "")

        self.stock_take_view = StockTakeView()
        self.tabs.addTab(self.stock_take_view, "")

        self.adjustments_view = StockAdjustmentsTab(load_on_init=False)
        self.tabs.addTab(self.adjustments_view, "")

        self.tabs.currentChanged.connect(self._on_tab_changed)

    def retranslate_ui(self) -> None:
        """Update tab titles in the active language."""
        self.tabs.setTabText(0, _t("stock_control.tab_reorder"))
        self.tabs.setTabText(1, _t("stock_control.tab_stock_count"))
        self.tabs.setTabText(2, _t("stock_control.tab_adjustments"))

    def set_user(self, user) -> None:
        """Propagate user to child views and enforce per-tab role visibility (#858)."""
        self.user = user
        self.reorder_view.set_user(user)
        self.stock_take_view.set_user(user)
        self.adjustments_view.set_user(user)

        if user is None:
            for idx in range(len(self.TAB_KEYS)):
                self.tabs.setTabVisible(idx, True)
            return

        for idx, tab_key in enumerate(self.TAB_KEYS):
            allowed_codes = STOCK_CONTROL_TAB_PERMISSIONS[tab_key]
            self.tabs.setTabVisible(idx, PermissionService.user_has_any_permission(user, allowed_codes))

        current = self.tabs.currentIndex()
        if not self.tabs.isTabVisible(current):
            for idx in range(len(self.TAB_KEYS)):
                if self.tabs.isTabVisible(idx):
                    self.tabs.setCurrentIndex(idx)
                    break

    def switch_subtab(self, index: int) -> None:
        """Switch to a visible inner tab by index (0=Reorder, 1=Stock Count, 2=Adjustments)."""
        if 0 <= index < self.tabs.count() and self.tabs.isTabVisible(index):
            self.tabs.setCurrentIndex(index)

    def _on_tab_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is not None and self.tabs.isTabVisible(index):
            activate(widget)

    def process_barcode_external(self, barcode: str) -> None:
        """Route external barcode scans to the active inner tab when supported."""
        current = self.tabs.currentWidget()
        if current is not None and hasattr(current, "process_barcode_external"):
            current.process_barcode_external(barcode)

    def on_activated(self) -> None:
        """Activate the currently selected inner tab so its data is fresh."""
        current = self.tabs.currentWidget()
        if current is not None:
            activate(current)
