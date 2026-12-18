"""Dialogs for creating, editing, viewing, and cancelling Purchase Orders (#967)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QCompleter,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.formatters import format_currency, format_datetime, format_quantity, quantity_decimals
from cbpos.core.utils.money import round_money, round_quantity
from cbpos.i18n import _t
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.decimal_line_edit import DecimalLineEdit
from cbpos.ui.widgets.dialog_footer import make_close_footer, make_dialog_footer
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard


def _format_product_lookup_label(product: Any) -> str:
    barcode = getattr(product, "barcode", "") or ""
    name = getattr(product, "name_en", "") or ""
    return f"{name} [{barcode}]" if barcode else name


def _format_qty_plain(qty: Decimal) -> str:
    """Format a Decimal quantity in fixed notation without scientific exponents (e.g. never '2E+1')."""
    text = f"{round_quantity(qty):f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


class PurchaseOrderDialog(FormDialog):
    """Modal FormDialog for creating a PO or editing an existing Draft PO."""

    def __init__(
        self,
        *,
        suppliers: list[Any],
        products: list[Any],
        order: Any | None = None,
        prefill_supplier_id: int | None = None,
        prefill_items: list[dict[str, Any]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        self._suppliers = list(suppliers or [])
        self._products = list(products or [])
        self._product_by_lookup: dict[str, Any] = {}
        self._product_by_id: dict[int, Any] = {}
        for prod in self._products:
            self._product_by_id[prod.id] = prod
            label = _format_product_lookup_label(prod)
            self._product_by_lookup[label] = prod
            self._product_by_lookup[label.lower()] = prod
            barcode = getattr(prod, "barcode", None)
            if barcode:
                self._product_by_lookup[barcode] = prod
                self._product_by_lookup[barcode.lower()] = prod

        self._order = order
        self.mark_ordered_requested: bool = True
        self._updating_table: bool = False

        self.total_label = QLabel()
        self.total_label.setObjectName("PoDialogTotalLabel")

        self.btn_save_draft = QPushButton(_t("purchase.po_btn_save_draft"))
        self.btn_save_draft.setObjectName("BtnSavePoDraft")
        self.btn_save_draft.setProperty("class", "secondary")
        self.btn_save_draft.setAutoDefault(False)

        footer_left = QWidget()
        left_row = QHBoxLayout(footer_left)
        left_row.setContentsMargins(0, 0, 0, 0)
        left_row.setSpacing(12)
        left_row.addWidget(self.btn_save_draft)
        left_row.addWidget(self.total_label)

        title = (
            _t("purchase.po_edit_dialog_title", doc_number=order.document_number)
            if order is not None
            else _t("purchase.po_new_dialog_title")
        )
        super().__init__(
            title,
            primary_key="purchase.po_btn_save_ordered",
            cancel_key="common.cancel",
            primary_object_name="BtnSavePoOrdered",
            cancel_object_name="BtnCancel",
            min_width=760,
            left_widget=footer_left,
            parent=parent,
        )
        self.resize(820, 560)

        self.btn_primary.clicked.disconnect()
        self.btn_primary.clicked.connect(self._submit_as_ordered)
        self.btn_save_draft.clicked.connect(self._submit_as_draft)

        # 1. Supplier field
        self.supplier_combo = QComboBox()
        self.supplier_combo.setObjectName("PoSupplierCombo")
        self.supplier_combo.setEditable(True)
        self.supplier_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.supplier_combo.addItem(_t("purchase.po_select_supplier"), None)
        names: list[str] = []
        for s in self._suppliers:
            self.supplier_combo.addItem(s.company_name, s.id)
            names.append(s.company_name)
        sup_line_edit = self.supplier_combo.lineEdit()
        if sup_line_edit is not None:
            sup_line_edit.setPlaceholderText(_t("purchase.search_supplier_placeholder"))
        sup_completer = QCompleter(names, self)
        sup_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        sup_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.supplier_combo.setCompleter(sup_completer)
        self.add_field("supplier", _t("purchase.po_field_supplier"), self.supplier_combo, required=True)

        # 2. Notes field
        self.notes_input = QLineEdit()
        self.notes_input.setObjectName("PoNotesInput")
        self.notes_input.setPlaceholderText(_t("purchase.po_notes_placeholder"))
        self.add_field("notes", _t("purchase.po_field_notes"), self.notes_input)

        # 3. Line items section
        items_container = QWidget()
        items_layout = QVBoxLayout(items_container)
        items_layout.setContentsMargins(0, 0, 0, 0)
        items_layout.setSpacing(8)

        entry_row = QHBoxLayout()
        entry_row.setContentsMargins(0, 0, 0, 0)
        entry_row.setSpacing(8)

        self.product_search = QLineEdit()
        self.product_search.setObjectName("PoProductSearchInput")
        self.product_search.setPlaceholderText(_t("purchase.product_search_placeholder"))
        prod_completer = QCompleter(sorted(self._product_by_lookup.keys()), self)
        prod_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        prod_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.product_search.setCompleter(prod_completer)
        self.product_search.textChanged.connect(self._on_product_search_changed)

        self.qty_input = DecimalLineEdit(bottom=0.001, top=1000000.0, decimals=3)
        self.qty_input.setObjectName("PoLineQtyInput")
        self.qty_input.setMinimumWidth(85)
        self.qty_input.setMaximumWidth(105)
        self.qty_input.setPlaceholderText(_t("purchase.po_qty_placeholder"))
        self.qty_input.setValue(Decimal("1"))

        self.cost_input = DecimalLineEdit(bottom=0.0, top=10000000.0, decimals=2)
        self.cost_input.setObjectName("PoLineCostInput")
        self.cost_input.setMinimumWidth(115)
        self.cost_input.setMaximumWidth(140)
        self.cost_input.setPlaceholderText(_t("purchase.po_cost_placeholder"))

        self.btn_add_item = QPushButton(_t("purchase.po_btn_add_line"))
        self.btn_add_item.setObjectName("BtnAddPoLine")
        self.btn_add_item.setProperty("class", "secondary")
        self.btn_add_item.setAutoDefault(False)
        self.btn_add_item.clicked.connect(self.add_item_line)

        entry_row.addWidget(self.product_search, 1)
        entry_row.addWidget(self.qty_input)
        entry_row.addWidget(self.cost_input)
        entry_row.addWidget(self.btn_add_item)
        items_layout.addLayout(entry_row)

        self.items_table = QTableWidget(0, 5)
        self.items_table.setObjectName("PoDialogItemsTable")
        self.items_table.setMinimumHeight(210)
        self.items_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.items_table.setAlternatingRowColors(True)
        self.items_table.verticalHeader().setVisible(False)
        self.items_table.verticalHeader().setDefaultSectionSize(54)
        self.items_table.setHorizontalHeaderLabels(
            [
                _t("purchase.detail_product"),
                _t("purchase.po_col_qty_ordered"),
                _t("purchase.po_col_expected_cost"),
                _t("purchase.detail_line_total"),
                "",
            ]
        )
        configure_table_columns(
            self.items_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.Stretch,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.Fixed,
            },
        )
        self.items_table.setColumnWidth(4, 62)
        align_numeric_headers(self.items_table, (1, 2, 3))
        attach_table_empty_state(self.items_table, Icons.PURCHASE, "purchase.po_dialog_empty_items")
        self.items_table.itemChanged.connect(self._on_table_item_changed)
        items_layout.addWidget(self.items_table)

        self.add_field("items", _t("purchase.po_field_items"), items_container, required=True)

        # Populate initial values
        target_supplier_id = order.supplier_id if order is not None else prefill_supplier_id
        if target_supplier_id is not None:
            idx = self.supplier_combo.findData(target_supplier_id)
            if idx >= 0:
                self.supplier_combo.setCurrentIndex(idx)

        if order is not None:
            self.notes_input.setText(order.notes or "")
            for item in order.items or []:
                prod = getattr(item, "product", None) or self._product_by_id.get(item.product_id)
                self._append_row(
                    product_id=item.product_id,
                    product_name=getattr(prod, "name_en", f"#{item.product_id}"),
                    qty=Decimal(str(item.qty_ordered)),
                    expected_cost=Decimal(str(item.expected_cost if item.expected_cost is not None else "0.00")),
                )
        elif prefill_items:
            for line in prefill_items:
                pid = int(line["product_id"])
                prod = self._product_by_id.get(pid)
                qty = Decimal(str(line.get("qty_ordered") or line.get("order_qty") or "1"))
                cost = line.get("expected_cost")
                if cost is None:
                    cost = getattr(prod, "cost", None) if prod is not None else Decimal("0.00")
                self._append_row(
                    product_id=pid,
                    product_name=getattr(prod, "name_en", line.get("product_name", f"#{pid}")),
                    qty=qty if qty > 0 else Decimal("1"),
                    expected_cost=Decimal(str(cost or "0.00")),
                )

        self._update_total()
        self.set_validator(self._validate_form)
        install_wheel_guard(self)

    def _on_product_search_changed(self, text: str) -> None:
        prod = self._resolve_product(text)
        if prod is not None:
            default_cost = getattr(prod, "cost", None)
            if default_cost is not None:
                self.cost_input.setValue(round_money(default_cost))

    def _resolve_product(self, query: str) -> Any | None:
        cleaned = query.strip()
        if not cleaned:
            return None
        return self._product_by_lookup.get(cleaned) or self._product_by_lookup.get(cleaned.lower())

    def add_item_line(self) -> bool:
        """Validate the quick-entry inputs and add or merge a line in the items table."""
        prod = self._resolve_product(self.product_search.text())
        if prod is None:
            self.set_field_error("items", _t("purchase.product_not_found"))
            self.product_search.setFocus()
            return False

        qty = self.qty_input.decimal_value()
        if qty <= Decimal("0"):
            self.set_field_error("items", _t("purchase.error_invalid_line"))
            self.qty_input.setFocus()
            return False

        raw_cost_text = self.cost_input.text().strip()
        if raw_cost_text:
            cost = self.cost_input.decimal_value()
        else:
            cost = Decimal(str(getattr(prod, "cost", None) or "0.00"))
        if cost < Decimal("0"):
            self.set_field_error("items", _t("purchase.error_invalid_line"))
            self.cost_input.setFocus()
            return False

        self.clear_field_error("items")
        self._append_row(
            product_id=prod.id,
            product_name=prod.name_en,
            qty=round_quantity(qty),
            expected_cost=round_money(cost),
        )
        self.product_search.clear()
        self.qty_input.setValue(Decimal("1"))
        self.cost_input.clear()
        self._update_total()
        self.product_search.setFocus()
        return True

    def _append_row(
        self,
        *,
        product_id: int,
        product_name: str,
        qty: Decimal,
        expected_cost: Decimal,
    ) -> None:
        self._updating_table = True
        try:
            row = self.items_table.rowCount()
            self.items_table.insertRow(row)

            prod_item = QTableWidgetItem(product_name)
            prod_item.setData(Qt.ItemDataRole.UserRole, int(product_id))
            prod_item.setFlags(prod_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.items_table.setItem(row, 0, prod_item)

            qty_item = QTableWidgetItem(_format_qty_plain(qty))
            qty_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.items_table.setItem(row, 1, qty_item)

            cost_item = QTableWidgetItem(f"{round_money(expected_cost):.2f}")
            cost_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.items_table.setItem(row, 2, cost_item)

            line_total = round_money(Decimal(str(qty)) * Decimal(str(expected_cost)))
            total_item = QTableWidgetItem(f"{line_total:.2f}")
            total_item.setTextAlignment(NUMERIC_ALIGNMENT)
            total_item.setFlags(total_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.items_table.setItem(row, 3, total_item)

            cell_host = QWidget()
            cell_layout = QHBoxLayout(cell_host)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
            btn_remove = QPushButton()
            btn_remove.setObjectName("BtnRemovePayment")
            btn_remove.setIcon(Icons.get(Icons.DELETE, color=tokens["DANGER"]))
            btn_remove.setIconSize(QSize(15, 15))
            btn_remove.setFixedSize(30, 30)
            btn_remove.setToolTip(_t("common.remove"))
            btn_remove.setAccessibleName(_t("common.remove"))
            btn_remove.setAutoDefault(False)
            btn_remove.clicked.connect(lambda _checked=False, b=btn_remove: self._remove_row_for_button(b))
            cell_layout.addWidget(btn_remove)
            self.items_table.setCellWidget(row, 4, cell_host)
        finally:
            self._updating_table = False

    def _remove_row_for_button(self, button: QPushButton) -> None:
        for row in range(self.items_table.rowCount()):
            cell = self.items_table.cellWidget(row, 4)
            if cell is button or (cell is not None and cell.findChild(QPushButton) is button):
                self.items_table.removeRow(row)
                break
        self._update_total()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table or item is None or item.column() not in (1, 2):
            return
        self._updating_table = True
        try:
            row = item.row()
            qty_item = self.items_table.item(row, 1)
            cost_item = self.items_table.item(row, 2)
            total_item = self.items_table.item(row, 3)
            if qty_item and cost_item and total_item:
                try:
                    qty = Decimal(qty_item.text().strip() or "0")
                    cost = Decimal(cost_item.text().strip() or "0")
                    line_total = round_money(qty * cost)
                except (InvalidOperation, ValueError):
                    line_total = Decimal("0.00")
                total_item.setText(f"{line_total:.2f}")
        finally:
            self._updating_table = False
        self._update_total()

    def _collect_items(self) -> list[dict[str, Any]]:
        lines: list[dict[str, Any]] = []
        for row in range(self.items_table.rowCount()):
            prod_item = self.items_table.item(row, 0)
            qty_item = self.items_table.item(row, 1)
            cost_item = self.items_table.item(row, 2)
            if prod_item is None or qty_item is None or cost_item is None:
                continue
            pid = prod_item.data(Qt.ItemDataRole.UserRole)
            if pid is None:
                continue
            qty = round_quantity(Decimal(qty_item.text().strip()))
            cost = round_money(Decimal(cost_item.text().strip() or "0.00"))
            if qty <= Decimal("0") or cost < Decimal("0"):
                raise InvalidOperation("Non-positive qty or negative cost")
            lines.append(
                {
                    "product_id": int(pid),
                    "qty_ordered": qty,
                    "expected_cost": cost,
                }
            )
        return lines

    def _update_total(self) -> None:
        total = Decimal("0.00")
        for row in range(self.items_table.rowCount()):
            qty_item = self.items_table.item(row, 1)
            cost_item = self.items_table.item(row, 2)
            if qty_item and cost_item:
                try:
                    qty = Decimal(qty_item.text().strip() or "0")
                    cost = Decimal(cost_item.text().strip() or "0")
                    total = round_money(total + round_money(qty * cost))
                except (InvalidOperation, ValueError):
                    pass
        self.total_label.setText(f"{_t('purchase.po_total_label')}: {format_currency(total)}")

    def _selected_supplier_id(self) -> int | None:
        data = self.supplier_combo.currentData()
        if isinstance(data, int):
            return data
        text = self.supplier_combo.currentText().strip().lower()
        for s in self._suppliers:
            if (s.company_name or "").strip().lower() == text:
                return int(s.id)
        return None

    def _validate_form(self) -> bool:
        self.clear_errors()
        valid = True

        if self._selected_supplier_id() is None:
            self.set_field_error("supplier", _t("purchase.no_supplier_msg"))
            valid = False

        if self.items_table.rowCount() == 0:
            self.set_field_error("items", _t("purchase.po_error_no_items"))
            valid = False
        else:
            try:
                lines = self._collect_items()
                if not lines:
                    self.set_field_error("items", _t("purchase.po_error_no_items"))
                    valid = False
            except (InvalidOperation, ValueError):
                self.set_field_error("items", _t("purchase.error_invalid_line"))
                valid = False

        return valid

    def _submit_as_draft(self) -> None:
        self.mark_ordered_requested = False
        self.submit()

    def _submit_as_ordered(self) -> None:
        self.mark_ordered_requested = True
        self.submit()

    def get_payload(self) -> dict[str, Any]:
        """Return normalized Purchase Order payload ready for PurchaseOrderSaveWorker."""
        return {
            "supplier_id": self._selected_supplier_id(),
            "notes": self.notes_input.text().strip() or None,
            "items": self._collect_items(),
            "mark_ordered": bool(self.mark_ordered_requested),
        }

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Let Enter inside quick line-entry inputs add the item instead of submitting the dialog."""
        if event is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            focus = self.focusWidget()
            if focus in (self.product_search, self.qty_input, self.cost_input):
                event.accept()
                self.add_item_line()
                return
        super().keyPressEvent(event)


class CancelPurchaseOrderDialog(FormDialog):
    """Modal FormDialog requiring an audit reason to cancel a Purchase Order."""

    def __init__(self, doc_number: str, parent: QWidget | None = None) -> None:
        super().__init__(
            _t("purchase.po_cancel_dialog_title", doc_number=doc_number),
            primary_key="purchase.po_btn_cancel_confirm",
            cancel_key="common.cancel",
            primary_object_name="BtnCancelPoConfirm",
            cancel_object_name="BtnCancel",
            min_width=460,
            parent=parent,
        )
        self.btn_primary.setProperty("class", "danger")
        refresh_style(self.btn_primary)

        self.reason_input = QLineEdit()
        self.reason_input.setObjectName("PoCancelReasonInput")
        self.reason_input.setPlaceholderText(_t("purchase.po_cancel_reason_placeholder"))
        self.add_field("reason", _t("purchase.po_cancel_reason_field"), self.reason_input, required=True)
        self.set_validator(self._validate_reason)

    def _validate_reason(self) -> bool:
        self.clear_errors()
        if not self.reason_input.text().strip():
            self.set_field_error("reason", _t("purchase.po_cancel_reason_required"))
            return False
        return True

    def get_reason(self) -> str:
        """Return trimmed cancellation reason."""
        return self.reason_input.text().strip()


class PurchaseOrderDetailDialog(QDialog):
    """Read-only detail dialog for inspecting a Purchase Order and triggering Print/Receive."""

    def __init__(
        self,
        order: Any,
        *,
        on_print_pdf: Callable[[Any], None] | None = None,
        on_receive: Callable[[Any], None] | None = None,
        can_receive: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.order = order
        self._on_print_pdf = on_print_pdf
        self._on_receive = on_receive
        self.setObjectName("PurchaseOrderDetailDialog")
        self.setWindowTitle(_t("purchase.po_detail_title", doc_number=order.document_number))
        self.setMinimumSize(720, 480)
        self.resize(820, 540)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        meta_card = QFrame()
        meta_card.setObjectName("PoDetailMetaCard")
        meta_layout = QHBoxLayout(meta_card)
        meta_layout.setContentsMargins(12, 10, 12, 10)
        meta_layout.setSpacing(18)

        supplier_name = order.supplier.company_name if order.supplier else "N/A"
        date_str = format_datetime(order.date) if order.date else "N/A"
        status_text = _t(
            f"purchase.po_status_{(order.status or 'ORDERED').lower()}",
            default=order.status or "ORDERED",
        )
        meta_layout.addWidget(QLabel(f"{_t('purchase.form_supplier')} {supplier_name}"))
        meta_layout.addWidget(QLabel(f"{_t('purchase.form_date')} {date_str}"))
        meta_layout.addWidget(QLabel(f"{_t('purchase.detail_status')}: {status_text}"))
        meta_layout.addStretch()
        layout.addWidget(meta_card)

        if getattr(order, "notes", None):
            notes_lbl = QLabel(f"{_t('purchase.po_notes_label')} {order.notes}")
            notes_lbl.setWordWrap(True)
            layout.addWidget(notes_lbl)

        if getattr(order, "cancel_reason", None):
            cancel_lbl = QLabel(f"{_t('purchase.po_cancel_reason_label')} {order.cancel_reason}")
            cancel_lbl.setProperty("status", "danger")
            cancel_lbl.setWordWrap(True)
            layout.addWidget(cancel_lbl)

        self.table = QTableWidget(0, 7)
        self.table.setObjectName("PoDetailItemsTable")
        self.table.setHorizontalHeaderLabels(
            [
                _t("purchase.detail_product"),
                _t("purchase.detail_barcode"),
                _t("purchase.po_col_qty_ordered"),
                _t("purchase.po_col_qty_received"),
                _t("purchase.po_col_qty_outstanding"),
                _t("purchase.po_col_expected_cost"),
                _t("purchase.detail_line_total"),
            ]
        )
        configure_table_columns(
            self.table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.Stretch,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
                6: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        align_numeric_headers(self.table, (2, 3, 4, 5, 6))
        attach_table_empty_state(self.table, Icons.PURCHASE, "common.no_items")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)

        grand_total = Decimal("0.00")
        for item in order.items or []:
            row = self.table.rowCount()
            self.table.insertRow(row)
            product = getattr(item, "product", None)
            name = getattr(product, "name_en", f"#{item.product_id}")
            barcode = getattr(product, "barcode", "") or ""
            unit = getattr(product, "unit", None) if product else None
            places = quantity_decimals(unit) if unit is not None else 0
            ordered = Decimal(str(item.qty_ordered or 0))
            received = Decimal(str(item.qty_received or 0))
            outstanding = max(ordered - received, Decimal("0"))
            exp_cost = Decimal(str(item.expected_cost if item.expected_cost is not None else "0.00"))
            line_total = round_money(ordered * exp_cost)
            grand_total = round_money(grand_total + line_total)

            self.table.setItem(row, 0, QTableWidgetItem(name))
            self.table.setItem(row, 1, QTableWidgetItem(barcode))
            for col, text in (
                (2, format_quantity(ordered, places)),
                (3, format_quantity(received, places)),
                (4, format_quantity(outstanding, places)),
                (5, format_currency(exp_cost)),
                (6, format_currency(line_total)),
            ):
                cell = QTableWidgetItem(text)
                cell.setTextAlignment(NUMERIC_ALIGNMENT)
                self.table.setItem(row, col, cell)

        layout.addWidget(self.table, 1)

        left_box = QWidget()
        left_row = QHBoxLayout(left_box)
        left_row.setContentsMargins(0, 0, 0, 0)
        left_row.setSpacing(10)

        self.btn_print_pdf = QPushButton(_t("purchase.po_btn_print_pdf"))
        self.btn_print_pdf.setObjectName("BtnPoDetailPrintPdf")
        self.btn_print_pdf.setProperty("class", "secondary")
        self.btn_print_pdf.setAutoDefault(False)
        if on_print_pdf is not None:
            self.btn_print_pdf.clicked.connect(lambda: on_print_pdf(self.order))
        else:
            self.btn_print_pdf.setEnabled(False)
        left_row.addWidget(self.btn_print_pdf)

        total_lbl = QLabel(f"{_t('purchase.po_total_label')}: {format_currency(grand_total)}")
        total_lbl.setObjectName("PoDetailTotalLabel")
        left_row.addWidget(total_lbl)

        is_receivable = (order.status or "") in ("ORDERED", "PARTIALLY_RECEIVED")
        if is_receivable and can_receive and on_receive is not None:
            footer, self.btn_receive, self.btn_close = make_dialog_footer(
                primary_key="purchase.po_btn_receive",
                on_primary=self._handle_receive,
                cancel_key="common.close",
                on_cancel=self.accept,
                primary_object_name="BtnPoDetailReceive",
                cancel_object_name="BtnClose",
                left_widget=left_box,
            )
        else:
            footer, self.btn_close = make_close_footer(
                close_key="common.close",
                on_close=self.accept,
                close_object_name="BtnClose",
                left_widget=left_box,
            )
        layout.addLayout(footer)

    def _handle_receive(self) -> None:
        self.accept()
        if self._on_receive is not None:
            self._on_receive(self.order)
