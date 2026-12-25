"""Reorder view listing low-stock products grouped by supplier (#971 / UM-5)."""

from __future__ import annotations

import itertools
import weakref
from decimal import Decimal
from typing import Any

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import (
    QHeaderView,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.services.inventory_service import InventoryService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.money import round_quantity
from cbpos.core.utils.permission_helper import check_permission_with_override
from cbpos.core.utils.terminal_guard import catalog_is_read_only
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.components.activation import Activatable
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.constants import BAR_ITEM_SPACING
from cbpos.ui.dialogs.purchase_order_dialog import PurchaseOrderDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import DANGER, status_color
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.widgets.decimal_line_edit import DecimalLineEdit
from cbpos.ui.widgets.flow_layout import FlowLayout
from cbpos.ui.widgets.page_header import PageHeader
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard
from cbpos.ui.workers import (
    PurchaseOrderSaveWorker,
    ReorderBatchPoWorker,
    ReorderLoadWorker,
    ReorderPoFormDataWorker,
    start_background_job,
)


def _mark_view_destroyed(view_ref: weakref.ref[ReorderView]) -> None:
    """Safely mark a dying ReorderView without connecting a lambda to destroyed."""
    view = view_ref()
    if view is not None:
        view._is_destroyed = True


class AdjustReorderLevelDialog(FormDialog):
    """Compact FormDialog to edit reorder point and preferred quantity for one product."""

    def __init__(
        self,
        *,
        product_name: str,
        reorder_point: Decimal,
        preferred_qty: Decimal,
        is_weighted: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            _t("reorder.adjust_levels_title", name=product_name),
            primary_key="common.save",
            cancel_key="common.cancel",
            primary_object_name="BtnSaveReorderLevels",
            cancel_object_name="BtnCancel",
            min_width=420,
            parent=parent,
        )
        self.setObjectName("AdjustReorderLevelDialog")
        decimals = 3 if is_weighted else 0

        self.reorder_point_input = DecimalLineEdit(bottom=0.0, top=999999.0, decimals=decimals)
        self.reorder_point_input.setObjectName("AdjustReorderPointInput")
        self.reorder_point_input.setValue(reorder_point)
        self.add_field("reorder_point", _t("reorder.reorder_point"), self.reorder_point_input, required=True)

        self.preferred_qty_input = DecimalLineEdit(bottom=0.0, top=999999.0, decimals=decimals)
        self.preferred_qty_input.setObjectName("AdjustPreferredQtyInput")
        self.preferred_qty_input.setValue(preferred_qty)
        self.add_field("preferred_qty", _t("reorder.preferred_qty"), self.preferred_qty_input, required=True)

        self.set_validator(self._validate_form)
        install_wheel_guard(self)

    def _validate_form(self) -> bool:
        self.clear_errors()
        valid = True
        if not self.reorder_point_input.text().strip():
            self.set_field_error("reorder_point", _t("reorder.invalid_level"))
            valid = False
        if not self.preferred_qty_input.text().strip():
            self.set_field_error("preferred_qty", _t("reorder.invalid_level"))
            valid = False
        if valid:
            rp = self.reorder_point_input.decimal_value()
            pq = self.preferred_qty_input.decimal_value()
            if rp < Decimal("0"):
                self.set_field_error("reorder_point", _t("reorder.invalid_level"))
                valid = False
            if pq < Decimal("0"):
                self.set_field_error("preferred_qty", _t("reorder.invalid_level"))
                valid = False
        return valid

    def get_values(self) -> tuple[Decimal, Decimal]:
        """Return rounded (reorder_point, preferred_qty) decimals."""
        return (
            round_quantity(self.reorder_point_input.decimal_value()),
            round_quantity(self.preferred_qty_input.decimal_value()),
        )


class ReorderView(QWidget, Activatable):
    """Low-stock reorder view grouped by supplier with row actions and multi-PO split."""

    # Emitted after Purchase Orders are persisted so ManagementView can prefill GRN (#486).
    navigate_to_purchase = pyqtSignal(list, int)
    # Emitted when the user chooses "Open product" so ManagementView can jump to Inventory (#971).
    open_product_requested = pyqtSignal(int)

    PRODUCT_ID_ROLE = Qt.ItemDataRole.UserRole
    SUPPLIER_ID_ROLE = Qt.ItemDataRole.UserRole + 1
    GROUP_SUPPLIER_ROLE = Qt.ItemDataRole.UserRole + 2
    IS_GROUP_HEADER_ROLE = Qt.ItemDataRole.UserRole + 3
    IS_WEIGHTED_ROLE = Qt.ItemDataRole.UserRole + 4

    def __init__(self) -> None:
        """Build the UI and trigger the initial low-stock load."""
        super().__init__()
        self.user = None
        self._is_destroyed = False
        self._load_gen = 0
        self._form_gen = 0
        self._po_busy = False
        self._rows: list[Any] = []
        self._rows_by_product_id: dict[int, Any] = {}
        self._pending_po_request: dict[str, Any] | None = None

        self.init_ui()
        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            view = self_ref()
            if view is not None and not view._is_destroyed:
                view._update_theme_icons()
                view._paint_group_headers()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)
        call_on_destroyed(self, _mark_view_destroyed, self_ref)

        self.load_reorder_items()

    def _update_theme_icons(self) -> None:
        """Refresh toolbar icons with theme-aware foreground colors."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        if hasattr(self, "btn_refresh"):
            self.btn_refresh.setIcon(Icons.get(Icons.HISTORY, color=tokens["TEXT"]))

    def init_ui(self) -> None:
        """Build info subtitle, supplier-grouped reorder table, and responsive action bar."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self._page_header = PageHeader(Icons.REORDER)
        self.lbl_info = self._page_header._subtitle_label
        layout.addWidget(self._page_header)

        self.table = QTableWidget()
        self.table.setObjectName("ReorderTable")
        self.table.setColumnCount(6)
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.Stretch,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
            },
            minimum_section_size=55,
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.itemSelectionChanged.connect(self._update_action_states)
        self.table.clicked.connect(self._on_table_clicked)
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        self.empty_state_widget = attach_table_empty_state(self.table, Icons.REORDER, "common.no_items")
        layout.addWidget(self.table, 1)

        # Action bar using FlowLayout so EN/SI/TA fit comfortably at 1366x768 and narrow viewports
        self._action_bar = FlowLayout(spacing=BAR_ITEM_SPACING)

        self.btn_refresh = QPushButton()
        self.btn_refresh.setObjectName("BtnReorderRefresh")
        self.btn_refresh.setProperty("class", "secondary")
        self.btn_refresh.setIconSize(QSize(14, 14))
        self.btn_refresh.clicked.connect(self.load_reorder_items)
        self._action_bar.addWidget(self.btn_refresh)
        self._update_theme_icons()

        self.btn_adjust_reorder = QPushButton()
        self.btn_adjust_reorder.setObjectName("BtnReorderAdjustLevel")
        self.btn_adjust_reorder.setProperty("class", "secondary")
        self.btn_adjust_reorder.clicked.connect(self.adjust_selected_reorder_level)
        self._action_bar.addWidget(self.btn_adjust_reorder)

        self.btn_open_product = QPushButton()
        self.btn_open_product.setObjectName("BtnReorderOpenProduct")
        self.btn_open_product.setProperty("class", "secondary")
        self.btn_open_product.clicked.connect(self.open_selected_product)
        self._action_bar.addWidget(self.btn_open_product)

        self.btn_create_supplier_po = QPushButton()
        self.btn_create_supplier_po.setObjectName("BtnReorderSupplierPo")
        self.btn_create_supplier_po.setProperty("class", "secondary")
        self.btn_create_supplier_po.clicked.connect(self.create_po_for_selected_supplier)
        self._action_bar.addWidget(self.btn_create_supplier_po)

        self.btn_create_po = QPushButton()
        self.btn_create_po.setObjectName("BtnReorderCreatePo")
        self.btn_create_po.setProperty("class", "primary")
        self.btn_create_po.clicked.connect(self.create_purchase_order)
        self._action_bar.addWidget(self.btn_create_po)

        layout.addLayout(self._action_bar)
        self._update_action_states()

    def _refresh_flow_layouts(self) -> None:
        if hasattr(self, "_action_bar") and self._action_bar is not None:
            self._action_bar.invalidate()
            self._action_bar.activate()

    def retranslate_ui(self) -> None:
        """Update all translatable strings."""
        self._page_header.set_title(_t("stock_control.tab_reorder"))
        self._page_header.set_subtitle(_t("reorder.info_text"))
        self.btn_refresh.setText(_t("common.refresh"))
        self.btn_adjust_reorder.setText(_t("reorder.action_adjust_level"))
        self.btn_open_product.setText(_t("reorder.action_open_product"))
        self.btn_create_supplier_po.setText(_t("reorder.action_create_supplier_po"))
        self.btn_create_po.setText(_t("reorder.create_purchase_orders"))
        self.table.setHorizontalHeaderLabels(
            [
                _t("reorder.product"),
                _t("reorder.barcode"),
                _t("reorder.current_stock"),
                _t("reorder.reorder_point"),
                _t("reorder.preferred_qty"),
                _t("reorder.supplier"),
            ]
        )
        align_numeric_headers(self.table, [2, 3, 4])
        if self._rows:
            self._populate_table(self._rows)
        self._refresh_flow_layouts()

    def set_user(self, user) -> None:
        """Store the logged-in user for permission checks and Purchase Order attribution."""
        self.user = user
        self._update_action_states()

    def load_reorder_items(self) -> None:
        """Fetch low-stock items off the Qt UI thread with generation guard."""
        self._load_gen += 1
        gen = self._load_gen
        worker = ReorderLoadWorker(gen)
        worker.finished_result.connect(self._on_reorder_loaded)
        start_background_job(worker)

    def _on_reorder_loaded(self, generation: int, rows: object, error_message: str) -> None:
        if self._is_destroyed or generation != self._load_gen:
            return
        if error_message or rows is None:
            QMessageBox.warning(self, _t("common.error"), error_message or _t("errors.unknown_error"))
            return
        self._rows = list(rows)
        self._populate_table(self._rows)
        self._update_action_states()

    def _populate_table(self, rows: list[Any]) -> None:
        """Render reorder rows grouped alphabetically by supplier (unassigned last)."""
        sorted_rows = sorted(
            rows,
            key=lambda r: (r.supplier_id is None, (r.supplier_name or "").lower(), r.name_en.lower()),
        )
        self._rows = sorted_rows
        self._rows_by_product_id = {int(r.product_id): r for r in sorted_rows}

        grouped = [
            (sup_key[0], sup_key[1], list(group))
            for sup_key, group in itertools.groupby(sorted_rows, key=lambda r: (r.supplier_id, r.supplier_name))
        ]
        total_table_rows = len(sorted_rows) + len(grouped)

        with batch_table_update(self.table):
            self.table.clearSpans()
            self.table.setRowCount(total_table_rows)

            table = self.table
            set_item = table.setItem
            TableItem = QTableWidgetItem
            num_align = NUMERIC_ALIGNMENT
            pid_role = self.PRODUCT_ID_ROLE
            sup_role = self.SUPPLIER_ID_ROLE
            group_sup_role = self.GROUP_SUPPLIER_ROLE
            header_role = self.IS_GROUP_HEADER_ROLE
            weighted_role = self.IS_WEIGHTED_ROLE
            color_danger = status_color(DANGER)
            no_supplier_str = _t("reorder.no_supplier")
            tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
            header_bg = QBrush(QColor(tokens["SURFACE_2"]))

            bold_font = QFont()
            bold_font.setBold(True)

            cur_row = 0
            for supplier_id, supplier_name, group_items in grouped:
                group_label = supplier_name if supplier_id is not None and supplier_name else no_supplier_str
                header_text = _t("reorder.supplier_group_header", supplier=group_label, count=len(group_items))
                hdr_item = TableItem(header_text)
                hdr_item.setFont(bold_font)
                hdr_item.setBackground(header_bg)
                hdr_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                hdr_item.setData(pid_role, None)
                hdr_item.setData(group_sup_role, supplier_id)
                hdr_item.setData(header_role, True)
                set_item(cur_row, 0, hdr_item)
                table.setSpan(cur_row, 0, 1, 6)
                cur_row += 1

                for row_data in group_items:
                    name_item = TableItem(row_data.name_en)
                    if row_data.stock_qty <= 0:
                        name_item.setFont(bold_font)
                        name_item.setForeground(color_danger)
                    name_item.setData(pid_role, int(row_data.product_id))
                    name_item.setData(header_role, False)
                    name_item.setData(weighted_role, bool(getattr(row_data, "is_weighted", False)))
                    set_item(cur_row, 0, name_item)

                    set_item(cur_row, 1, TableItem(row_data.barcode))

                    stock_item = TableItem(f"{row_data.stock_qty:.3f}")
                    stock_item.setTextAlignment(num_align)
                    if row_data.stock_qty <= 0:
                        stock_item.setForeground(color_danger)
                    set_item(cur_row, 2, stock_item)

                    reorder_item = TableItem(f"{row_data.reorder_point:.3f}")
                    reorder_item.setTextAlignment(num_align)
                    set_item(cur_row, 3, reorder_item)

                    preferred_item = TableItem(f"{row_data.preferred_qty:.3f}")
                    preferred_item.setTextAlignment(num_align)
                    set_item(cur_row, 4, preferred_item)

                    has_supplier = row_data.supplier_id is not None
                    sup_text = row_data.supplier_name if has_supplier else no_supplier_str
                    supplier_item = TableItem(sup_text)
                    supplier_item.setData(sup_role, row_data.supplier_id)
                    set_item(cur_row, 5, supplier_item)
                    cur_row += 1

    def _paint_group_headers(self) -> None:
        """Refresh supplier group header surface tints when the theme changes."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        header_bg = QBrush(QColor(tokens["SURFACE_2"]))
        for row in range(self.table.rowCount()):
            if self._is_group_header(row):
                item = self.table.item(row, 0)
                if item is not None:
                    item.setBackground(header_bg)

    def _is_group_header(self, row: int) -> bool:
        item = self.table.item(row, 0)
        return bool(item is not None and item.data(self.IS_GROUP_HEADER_ROLE))

    def _selected_product_rows(self) -> list[int]:
        """Return sorted table row indexes for selected non-header product rows."""
        selected = {item.row() for item in self.table.selectedItems()}
        return sorted(r for r in selected if not self._is_group_header(r) and self._row_product_id(r) is not None)

    def _row_product_id(self, row: int) -> int | None:
        item = self.table.item(row, 0)
        if item is None:
            return None
        pid = item.data(self.PRODUCT_ID_ROLE)
        return int(pid) if isinstance(pid, int) else None

    def _row_po_payload(self, row: int) -> tuple[int | None, str, dict[str, Any]] | None:
        pid = self._row_product_id(row)
        if pid is None:
            return None
        name_item = self.table.item(row, 0)
        barcode_item = self.table.item(row, 1)
        stock_item = self.table.item(row, 2)
        pref_item = self.table.item(row, 4)
        sup_item = self.table.item(row, 5)
        if not (name_item and barcode_item and stock_item and pref_item and sup_item):
            return None
        current_stock = Decimal(stock_item.text())
        preferred_qty = Decimal(pref_item.text())
        order_qty = max(preferred_qty - current_stock, Decimal("0"))
        row_obj = self._rows_by_product_id.get(pid)
        expected_cost = getattr(row_obj, "cost", Decimal("0.00")) if row_obj is not None else Decimal("0.00")
        supplier_id = sup_item.data(self.SUPPLIER_ID_ROLE)
        supplier_name = sup_item.text()
        po_item = {
            "product_id": pid,
            "product_name": name_item.text(),
            "barcode": barcode_item.text(),
            "current_stock": current_stock,
            "order_qty": order_qty if order_qty > 0 else Decimal("1.000"),
            "qty_ordered": order_qty if order_qty > 0 else Decimal("1.000"),
            "expected_cost": expected_cost,
        }
        return supplier_id, supplier_name, po_item

    def _rows_for_supplier_group(self, supplier_id: int | None) -> list[int]:
        """Return all product row indexes under the given supplier group."""
        rows: list[int] = []
        for row in range(self.table.rowCount()):
            if self._is_group_header(row):
                continue
            sup_item = self.table.item(row, 5)
            if sup_item is not None and sup_item.data(self.SUPPLIER_ID_ROLE) == supplier_id:
                rows.append(row)
        return rows

    def _select_rows(self, row_indexes: list[int]) -> None:
        self.table.clearSelection()
        col_count = self.table.columnCount()
        for r in row_indexes:
            for c in range(col_count):
                cell = self.table.item(r, c)
                if cell is not None:
                    cell.setSelected(True)

    def _on_table_clicked(self, index) -> None:
        if not index.isValid():
            return
        row = index.row()
        if self._is_group_header(row):
            item = self.table.item(row, 0)
            sup_id = item.data(self.GROUP_SUPPLIER_ROLE) if item is not None else None
            self._select_rows(self._rows_for_supplier_group(sup_id))

    def _on_table_double_clicked(self, index) -> None:
        if not index.isValid():
            return
        row = index.row()
        if self._is_group_header(row):
            return
        pid = self._row_product_id(row)
        if pid is not None:
            self._open_product_by_id(pid)

    def _update_action_states(self) -> None:
        read_only = catalog_is_read_only() or self._po_busy
        product_rows = self._selected_product_rows()
        single_selected = len(product_rows) == 1

        supplier_ids: set[int] = set()
        has_unassigned = False
        for row in product_rows:
            sup_item = self.table.item(row, 5)
            sup_id = sup_item.data(self.SUPPLIER_ID_ROLE) if sup_item is not None else None
            if sup_id is None:
                has_unassigned = True
            else:
                supplier_ids.add(int(sup_id))

        can_open_single_po = not read_only and len(supplier_ids) == 1 and not has_unassigned and bool(product_rows)
        self.btn_refresh.setEnabled(not self._po_busy)
        self.btn_adjust_reorder.setEnabled(single_selected and not read_only)
        self.btn_open_product.setEnabled(single_selected)
        self.btn_create_supplier_po.setEnabled(can_open_single_po)
        self.btn_create_po.setEnabled(bool(product_rows) and not read_only)

    def _show_context_menu(self, position) -> None:
        row = self.table.indexAt(position).row()
        if row < 0:
            return

        read_only = catalog_is_read_only() or self._po_busy

        if self._is_group_header(row):
            hdr_item = self.table.item(row, 0)
            sup_id = hdr_item.data(self.GROUP_SUPPLIER_ROLE) if hdr_item is not None else None
            if sup_id is None:
                return
            group_rows = self._rows_for_supplier_group(sup_id)
            if not group_rows:
                return
            self._select_rows(group_rows)
            menu = build_menu(
                [
                    MenuAction(
                        label=_t("reorder.action_create_supplier_po"),
                        icon=Icons.PURCHASE,
                        enabled=not read_only,
                        callback=lambda: self.open_supplier_po_dialog(
                            int(sup_id), self._collect_items_for_rows(group_rows)
                        ),
                    )
                ],
                parent=self,
            )
            menu.exec(self.table.viewport().mapToGlobal(position))
            return

        pid = self._row_product_id(row)
        if pid is None:
            return
        if row not in self._selected_product_rows():
            self.table.selectRow(row)

        sup_item = self.table.item(row, 5)
        sup_id = sup_item.data(self.SUPPLIER_ID_ROLE) if sup_item is not None else None
        target_rows = self._selected_product_rows()
        if row not in target_rows:
            target_rows = [row]

        same_sup_items = [
            payload[2]
            for r in target_rows
            if (payload := self._row_po_payload(r)) is not None and payload[0] == sup_id and sup_id is not None
        ]
        if not same_sup_items and sup_id is not None:
            one = self._row_po_payload(row)
            if one is not None:
                same_sup_items = [one[2]]

        menu = build_menu(
            [
                MenuAction(
                    label=_t("reorder.action_create_supplier_po"),
                    icon=Icons.PURCHASE,
                    enabled=(sup_id is not None and not read_only),
                    callback=lambda: self.open_supplier_po_dialog(int(sup_id), same_sup_items),
                ),
                MenuAction(
                    label=_t("reorder.action_adjust_level"),
                    icon=Icons.EDIT,
                    enabled=not read_only,
                    callback=lambda: self._open_adjust_level_for_row(row),
                ),
                MenuAction(
                    label=_t("reorder.action_open_product"),
                    icon=Icons.INVENTORY,
                    callback=lambda: self._open_product_by_id(pid),
                ),
            ],
            parent=self,
        )
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _collect_items_for_rows(self, rows: list[int]) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for row in rows:
            payload = self._row_po_payload(row)
            if payload is not None:
                collected.append(payload[2])
        return collected

    def create_po_for_selected_supplier(self) -> None:
        """Open the #967 PurchaseOrderDialog prefilled for the selected single supplier."""
        product_rows = self._selected_product_rows()
        if not product_rows:
            return
        by_supplier: dict[int, list[dict[str, Any]]] = {}
        for row in product_rows:
            payload = self._row_po_payload(row)
            if payload is None:
                continue
            sup_id, _sup_name, po_item = payload
            if sup_id is not None:
                by_supplier.setdefault(int(sup_id), []).append(po_item)
        if len(by_supplier) != 1:
            return
        supplier_id, items = next(iter(by_supplier.items()))
        self.open_supplier_po_dialog(supplier_id, items)

    def open_supplier_po_dialog(self, supplier_id: int, prefill_items: list[dict[str, Any]]) -> None:
        """Load suppliers/products off thread and open UM-1 PurchaseOrderDialog prefilled."""
        if self._po_busy or catalog_is_read_only():
            return
        approver = check_permission_with_override(Permissions.PURCHASE_CREATE_PO, self)
        if not approver:
            return

        self._form_gen += 1
        gen = self._form_gen
        actor_id = self.user.id if getattr(self, "user", None) is not None else approver.id
        self._pending_po_request = {
            "supplier_id": supplier_id,
            "items": prefill_items,
            "user_id": actor_id,
            "approved_by": approver.id,
        }
        self._po_busy = True
        self._update_action_states()
        worker = ReorderPoFormDataWorker(gen)
        worker.finished_result.connect(self._on_po_form_data_loaded)
        start_background_job(worker)

    def _on_po_form_data_loaded(self, generation: int, data: object, error_message: str) -> None:
        if self._is_destroyed or generation != self._form_gen:
            return
        self._po_busy = False
        self._update_action_states()

        request = self._pending_po_request
        self._pending_po_request = None
        if request is None:
            return

        if error_message or not isinstance(data, dict):
            QMessageBox.warning(self, _t("common.error"), error_message or _t("errors.unknown_error"))
            return

        dialog = PurchaseOrderDialog(
            suppliers=data.get("suppliers") or [],
            products=data.get("products") or [],
            prefill_supplier_id=request["supplier_id"],
            prefill_items=request["items"],
            parent=self,
        )
        if not dialog.exec():
            return

        payload = dialog.get_payload()
        self._po_busy = True
        self._update_action_states()
        worker = PurchaseOrderSaveWorker(
            order_id=None,
            supplier_id=payload["supplier_id"],
            items=payload["items"],
            notes=payload["notes"],
            mark_ordered=payload["mark_ordered"],
            user_id=request["user_id"],
            approved_by=request["approved_by"],
        )
        worker.finished_result.connect(
            lambda ok, order, err, sent=payload["items"]: self._on_single_po_saved(ok, order, err, sent)
        )
        start_background_job(worker)

    def _on_single_po_saved(self, ok: bool, order: object, error_message: str, items: list[dict[str, Any]]) -> None:
        if self._is_destroyed:
            return
        self._po_busy = False
        self._update_action_states()
        if not ok or order is None:
            QMessageBox.critical(self, _t("common.error"), error_message or _t("errors.unknown_error"))
            return
        self.load_reorder_items()
        QMessageBox.information(
            self,
            _t("reorder.purchase_order"),
            _t("reorder.purchase_order_created", count=len(items), doc_number=order.document_number),
        )

    def adjust_selected_reorder_level(self) -> None:
        """Open AdjustReorderLevelDialog for the single selected product row."""
        rows = self._selected_product_rows()
        if len(rows) != 1:
            return
        self._open_adjust_level_for_row(rows[0])

    def _open_adjust_level_for_row(self, row: int) -> None:
        if catalog_is_read_only():
            return
        pid = self._row_product_id(row)
        if pid is None:
            return
        approver = check_permission_with_override(Permissions.INVENTORY_EDIT, self)
        if not approver:
            return

        name_item = self.table.item(row, 0)
        rp_item = self.table.item(row, 3)
        pq_item = self.table.item(row, 4)
        if not (name_item and rp_item and pq_item):
            return

        dialog = AdjustReorderLevelDialog(
            product_name=name_item.text(),
            reorder_point=Decimal(rp_item.text()),
            preferred_qty=Decimal(pq_item.text()),
            is_weighted=bool(name_item.data(self.IS_WEIGHTED_ROLE)),
            parent=self,
        )
        if not dialog.exec():
            return

        new_rp, new_pq = dialog.get_values()
        actor_id = approver.id
        try:
            InventoryService().update_reorder_levels(
                pid,
                reorder_point=new_rp,
                preferred_qty=new_pq,
                user_id=actor_id,
            )
            self.load_reorder_items()
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), str(e))

    def open_selected_product(self) -> None:
        """Navigate to the single selected product in Inventory."""
        rows = self._selected_product_rows()
        if len(rows) != 1:
            return
        pid = self._row_product_id(rows[0])
        if pid is not None:
            self._open_product_by_id(pid)

    def _open_product_by_id(self, product_id: int) -> None:
        if self.receivers(self.open_product_requested) > 0:
            self.open_product_requested.emit(int(product_id))
            return

        if catalog_is_read_only():
            return
        if not check_permission_with_override(Permissions.INVENTORY_EDIT, self):
            return
        product = InventoryService().get_product(product_id)
        if product is None:
            return
        from cbpos.ui.dialogs.product_editor import ProductEditor

        dialog = ProductEditor(product=product, parent=self)
        if dialog.exec():
            self.load_reorder_items()

    def create_purchase_order(self) -> None:
        """Create one Purchase Order per supplier from selected items (#486, #864, #971).

        Never raises the legacy single-supplier error: mixed-supplier selections
        present a supplier-by-supplier confirmation listing each PO that will be
        created, then persist one PO per supplier off the UI thread.
        """
        if self._po_busy or catalog_is_read_only():
            return

        selected_rows = self._selected_product_rows()
        if not selected_rows:
            QMessageBox.warning(
                self,
                _t("reorder.no_selection"),
                _t("reorder.no_selection_msg"),
            )
            return

        by_supplier: dict[int, list[dict[str, Any]]] = {}
        supplier_names: dict[int, str] = {}
        no_supplier_items: list[dict[str, Any]] = []

        for row in selected_rows:
            payload = self._row_po_payload(row)
            if payload is None:
                continue
            sup_id, sup_name, po_item = payload
            if sup_id is None:
                no_supplier_items.append(po_item)
            else:
                sid = int(sup_id)
                by_supplier.setdefault(sid, []).append(po_item)
                supplier_names[sid] = sup_name

        if not by_supplier:
            hint = _t("reorder.no_supplier_hint")
            if no_supplier_items:
                names = "\n• " + "\n• ".join(i["product_name"] for i in no_supplier_items)
                msg = f"{hint}\n{names}"
            else:
                msg = hint
            QMessageBox.warning(self, _t("reorder.purchase_order"), msg)
            return

        approver = check_permission_with_override(Permissions.PURCHASE_CREATE_PO, self)
        if not approver:
            return

        if len(by_supplier) > 1:
            preview_lines = []
            for sid, items in by_supplier.items():
                summary = ", ".join(item["product_name"] for item in items[:3])
                if len(items) > 3:
                    summary += f" (+{len(items) - 3})"
                preview_lines.append(
                    _t(
                        "reorder.split_supplier_line",
                        supplier=supplier_names[sid],
                        count=len(items),
                        products=summary,
                    )
                )
            confirm_msg = _t("reorder.split_confirm", count=len(by_supplier)) + "\n\n" + "\n".join(preview_lines)
            if no_supplier_items:
                names = "\n• " + "\n• ".join(i["product_name"] for i in no_supplier_items)
                confirm_msg = f"{confirm_msg}\n\n{_t('reorder.no_supplier_hint')}\n{names}"
            reply = QMessageBox.question(
                self,
                _t("reorder.purchase_order"),
                confirm_msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        elif no_supplier_items:
            names = "\n• " + "\n• ".join(i["product_name"] for i in no_supplier_items)
            QMessageBox.information(
                self,
                _t("reorder.purchase_order"),
                f"{_t('reorder.no_supplier_hint')}\n{names}",
            )

        actor_id = self.user.id if getattr(self, "user", None) is not None else approver.id
        supplier_groups = [
            {
                "supplier_id": sid,
                "supplier_name": supplier_names[sid],
                "items": items,
            }
            for sid, items in by_supplier.items()
        ]

        self._po_busy = True
        self._update_action_states()
        worker = ReorderBatchPoWorker(
            supplier_groups=supplier_groups,
            user_id=actor_id,
            approved_by=approver.id,
        )
        worker.finished_result.connect(self._on_batch_pos_created)
        start_background_job(worker)

    def _on_batch_pos_created(self, created: list[dict[str, Any]], failed: list[dict[str, Any]]) -> None:
        if self._is_destroyed:
            return
        self._po_busy = False
        self._update_action_states()

        if created:
            first_entry = created[0]
            self.navigate_to_purchase.emit(first_entry["items"], first_entry["order"].id)
            self.load_reorder_items()

        if failed and not created:
            details = "\n• ".join(f"{f['supplier_name']}: {f['error']}" for f in failed)
            QMessageBox.critical(
                self,
                _t("common.error"),
                _t("reorder.batch_po_all_failed", details=details),
            )
            return

        if failed and created:
            doc_numbers = ", ".join(entry["order"].document_number for entry in created)
            fail_details = "\n• ".join(f"{f['supplier_name']}: {f['error']}" for f in failed)
            QMessageBox.warning(
                self,
                _t("reorder.purchase_order"),
                _t(
                    "reorder.batch_po_partial",
                    created_count=len(created),
                    doc_numbers=doc_numbers,
                    failed_count=len(failed),
                    details=fail_details,
                ),
            )
            return

        if len(created) == 1:
            entry = created[0]
            QMessageBox.information(
                self,
                _t("reorder.purchase_order"),
                _t(
                    "reorder.purchase_order_created",
                    count=len(entry["items"]),
                    doc_number=entry["order"].document_number,
                ),
            )
        elif created:
            doc_numbers = ", ".join(entry["order"].document_number for entry in created)
            QMessageBox.information(
                self,
                _t("reorder.purchase_order"),
                _t("reorder.purchase_orders_created", count=len(created), doc_numbers=doc_numbers),
            )

    def on_activated(self) -> None:
        """Reload when this view is shown again, so the user never sees stale data."""
        self.load_reorder_items()
        self._update_action_states()
