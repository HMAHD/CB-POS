import logging
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from PyQt6.QtCore import QModelIndex, QStringListModel, Qt
from PyQt6.QtGui import QColor, QIntValidator
from PyQt6.QtWidgets import (
    QComboBox,
    QCompleter,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from cbpos.core.services.product_service import ProductService
from cbpos.core.services.proforma_service import ProformaService
from cbpos.core.utils.formatters import format_currency
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.resources.icons import Icons
from cbpos.ui.utils.layout_helpers import protect_vertical_sizing
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)


class ProformaDialog(QDialog):
    """Dialog for creating a new Proforma / Quotation."""

    def __init__(self, parent=None) -> None:
        """Build the dialog and load products/customers for a fresh proforma."""
        super().__init__(parent)
        self.setWindowTitle(_t("proforma.title"))
        self.setMinimumSize(700, 550)
        self.items: list[dict] = []
        self.products_cache: dict = {}
        self._products_by_barcode: dict = {}
        self._products_by_key: dict = {}
        self._products_by_name: dict[str, list] = {}
        self._customer_ids_by_name: dict[str, list[int]] = {}
        self.selected_customer_id: int | None = None
        self._customer_text_dirty = False
        self._customer_signals_connected = False
        self._updating_table = False
        self.init_ui()
        self.refresh_table()
        self.load_products()
        self.load_customers()
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

    def init_ui(self) -> None:
        """Build the header form, product search, items grid, and footer controls."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # Header Section
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(10)

        # Searchable -- type to filter (#294), same recipe already proven
        # for payment_dialog.py's customer combo. setEditable(True) alone
        # (the prior state here) makes it look searchable without actually
        # filtering anything -- worse than a plain combo, since it invites
        # typing that then does nothing. The QCompleter itself is built in
        # load_customers() where the current customer list is available.
        self.customer_combo = QComboBox()
        self.customer_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.customer_combo.setEditable(True)
        self.customer_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.customer_combo.addItem(_t("proforma.no_customer"), None)
        form.addRow(_t("proforma.customer"), self.customer_combo)

        # QLineEdit + QIntValidator instead of QSpinBox for clean rendering
        # (QSpinBox +/- buttons break under QSS), matching the pattern
        # already proven in product_editor.py's Stock group.
        self.validity_spin = QLineEdit()
        self.validity_spin.setValidator(QIntValidator(1, 365))
        self.validity_spin.setText("30")
        form.addRow(_t("proforma.validity"), self.validity_spin)

        self.notes_edit = QTextEdit()
        self.notes_edit.setMaximumHeight(60)
        self.notes_edit.setPlaceholderText(_t("proforma.notes_placeholder"))
        form.addRow(_t("common.notes"), self.notes_edit)

        # Product Search as part of the form for unified label column alignment (#574)
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(8)

        self.product_search = QLineEdit()
        self.product_search.setPlaceholderText(_t("proforma.search_placeholder"))
        self.product_completer = QCompleter()
        self.product_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.product_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.product_search.setCompleter(self.product_completer)
        self.product_search.returnPressed.connect(self.add_product)
        search_row.addWidget(self.product_search, 1)

        add_btn = QPushButton(_t("common.add"))
        add_btn.setAutoDefault(False)  # Enter in the search already adds; don't fire twice (#546)
        add_btn.clicked.connect(self.add_product)
        search_row.addWidget(add_btn)

        form.addRow(_t("proforma.add_product"), search_row)

        layout.addLayout(form)

        # Items Grid
        self.items_table = QTableWidget()
        self.items_table.setColumnCount(6)
        self.items_table.setHorizontalHeaderLabels(
            [
                _t("proforma.col_product"),
                _t("proforma.col_qty"),
                _t("proforma.col_unit_price"),
                _t("proforma.col_disc_type"),
                _t("proforma.col_disc_value"),
                _t("common.total"),
            ]
        )
        configure_table_columns(
            self.items_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.Stretch,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        align_numeric_headers(self.items_table, (1, 2, 4, 5))
        attach_table_empty_state(self.items_table, Icons.DOCUMENTS, "proforma.items_empty_state")
        self.items_table.verticalHeader().setVisible(False)
        self.items_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.items_table.setAlternatingRowColors(True)
        self.items_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.items_table.customContextMenuRequested.connect(self.show_context_menu)
        self.items_table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.items_table)

        # Footer: Total + Create
        self.total_label = QLabel(f"<b>{_t('common.total')}: {format_currency(0)}</b>")
        self.total_label.setObjectName("ProformaTotalLabel")

        footer, self.create_btn, self.cancel_btn = make_dialog_footer(
            primary_key="proforma.btn_create",
            on_primary=self.create_proforma,
            on_cancel=self.reject,
            primary_object_name="BtnProformaCreate",
            left_widget=self.total_label,
        )
        self.create_btn.setAutoDefault(False)
        self.create_btn.setDefault(False)
        layout.addLayout(footer)
        protect_vertical_sizing(self)

    def load_products(self) -> None:
        """Load products into separate barcode, composite-key, and name indexes."""
        products = ProductService().get_all_products()
        self.products_cache.clear()
        self._products_by_barcode.clear()
        self._products_by_key.clear()
        self._products_by_name.clear()
        names = []
        seen_names_by_id: dict[str, set[int]] = {}

        def _index_name(name: str, product) -> None:
            clean = name.strip()
            if not clean:
                return
            seen = seen_names_by_id.setdefault(clean, set())
            if product.id not in seen:
                seen.add(product.id)
                self._products_by_name.setdefault(clean, []).append(product)

        for p in products:
            display_name = (p.display_name or p.name_en or "").strip()
            if p.barcode:
                self._products_by_barcode[p.barcode] = p
                self.products_cache[p.barcode] = p
            key = f"{display_name} [{p.barcode}]"
            names.append(key)
            self._products_by_key[key] = p
            self.products_cache[key] = p
            if display_name:
                _index_name(display_name, p)
                self.products_cache.setdefault(display_name, p)
            for alt_name in (p.name_en, p.name_si, p.name_ta):
                if alt_name and alt_name.strip():
                    clean_alt = alt_name.strip()
                    _index_name(clean_alt, p)
                    if clean_alt != display_name:
                        alt_key = f"{clean_alt} [{p.barcode}]"
                        names.append(alt_key)
                        self._products_by_key[alt_key] = p
                        self.products_cache[alt_key] = p

        # Exact barcodes always take priority in legacy cache as well
        for barcode, product in self._products_by_barcode.items():
            self.products_cache[barcode] = product

        model = QStringListModel(names)
        self.product_completer.setModel(model)

    def load_customers(self) -> None:
        """Load active customer choices without eager-loading contacts."""
        customers = ProformaService.get_active_customer_choices()
        self._customer_ids_by_name.clear()
        prev_block = self.customer_combo.blockSignals(True)
        try:
            self.customer_combo.clear()
            self.customer_combo.addItem(_t("proforma.no_customer"), None)
            for cid, name in customers:
                self.customer_combo.addItem(name, cid)
                self._customer_ids_by_name.setdefault(name, []).append(cid)
            self.customer_combo.setCurrentIndex(0)
        finally:
            self.customer_combo.blockSignals(prev_block)
        self.selected_customer_id = None
        self._customer_text_dirty = False

        line_edit = self.customer_combo.lineEdit()
        line_edit.setPlaceholderText(_t("proforma.search_customer_placeholder"))
        completer = QCompleter(self.customer_combo.model(), self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.activated[QModelIndex].connect(self._on_customer_completer_activated)
        self.customer_combo.setCompleter(completer)

        if not self._customer_signals_connected:
            self.customer_combo.currentIndexChanged.connect(self._on_customer_index_changed)
            self.customer_combo.activated.connect(self._on_customer_combo_activated)
            self.customer_combo.view().pressed.connect(self._on_customer_view_pressed)
            line_edit.textEdited.connect(self._on_customer_text_edited)
            line_edit.editingFinished.connect(self._on_customer_editing_finished)
            self._customer_signals_connected = True

    def _select_customer_row(self, row: int) -> None:
        """Commit an explicit customer selection by combo model row."""
        if row < 0 or row >= self.customer_combo.count():
            return
        self._customer_text_dirty = False
        self.selected_customer_id = self.customer_combo.itemData(row)
        prev_block = self.customer_combo.blockSignals(True)
        try:
            self.customer_combo.setCurrentIndex(row)
        finally:
            self.customer_combo.blockSignals(prev_block)

    def _on_customer_completer_activated(self, index: QModelIndex) -> None:
        """Commit an explicit pick from the QCompleter popup (safe for duplicate names)."""
        if not index.isValid():
            return
        model = index.model()
        source_row = model.mapToSource(index).row() if hasattr(model, "mapToSource") else index.row()
        self._select_customer_row(source_row)

    def _on_customer_combo_activated(self, index: int) -> None:
        """Commit an explicit dropdown popup pick without letting Qt's editingFinished bind duplicates."""
        if self._customer_text_dirty and not self.customer_combo.view().isVisible():
            return
        self._select_customer_row(index)

    def _on_customer_view_pressed(self, index: QModelIndex) -> None:
        """Commit an explicit click inside the combo dropdown view."""
        if index.isValid():
            self._select_customer_row(index.row())

    def _on_customer_index_changed(self, index: int) -> None:
        """Track the explicitly selected customer ID from combo index changes."""
        if self._customer_text_dirty:
            return
        if index < 0:
            self.selected_customer_id = None
            return
        self.selected_customer_id = self.customer_combo.itemData(index)

    def _on_customer_text_edited(self, _text: str) -> None:
        """Invalidate any prior customer ID as soon as the user edits text freely."""
        self._customer_text_dirty = True
        self.selected_customer_id = None

    def _on_customer_editing_finished(self) -> None:
        """Resolve only an unambiguous exact customer name when leaving the field."""
        line_edit = self.customer_combo.lineEdit()
        text = line_edit.text().strip()
        was_dirty = self._customer_text_dirty
        self._customer_text_dirty = False

        if not text or text == _t("proforma.no_customer"):
            self.selected_customer_id = None
            return

        current_idx = self.customer_combo.currentIndex()
        if (
            not was_dirty
            and self.selected_customer_id is not None
            and current_idx >= 0
            and self.customer_combo.itemData(current_idx) == self.selected_customer_id
            and self.customer_combo.itemText(current_idx) == text
        ):
            return

        exact_ids = self._customer_ids_by_name.get(text)
        if exact_ids is None:
            lowered = text.lower()
            exact_ids = [
                cid for name, ids in self._customer_ids_by_name.items() if name.lower() == lowered for cid in ids
            ]
        if len(exact_ids) == 1:
            target_id = exact_ids[0]
            self.selected_customer_id = target_id
            idx = self.customer_combo.findData(target_id)
            if idx >= 0 and idx != current_idx:
                prev_block = self.customer_combo.blockSignals(True)
                try:
                    self.customer_combo.setCurrentIndex(idx)
                finally:
                    self.customer_combo.blockSignals(prev_block)
        else:
            self.selected_customer_id = None
            prev_block = self.customer_combo.blockSignals(True)
            try:
                self.customer_combo.setCurrentIndex(-1)
                line_edit.setText(text)
            finally:
                self.customer_combo.blockSignals(prev_block)

    @staticmethod
    def _item_decimals(item: dict) -> int:
        """Return allowed quantity decimals for an item dict."""
        decimals = item.get("decimals", 3)
        return max(0, min(int(decimals), 3))

    @staticmethod
    def _format_qty(qty: Decimal, decimals: int) -> str:
        """Format a quantity with the item's unit precision."""
        return f"{Decimal(str(qty)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP):.{decimals}f}"

    def _resolve_product_input(self, text: str):
        """Resolve search text prioritizing exact barcode, then unique key, then name."""
        product = self._products_by_barcode.get(text)
        if product is not None:
            return product

        product = self._products_by_key.get(text)
        if product is not None:
            return product

        matches = self._products_by_name.get(text, [])
        if not matches:
            lowered = text.lower()
            seen_ids: set[int] = set()
            for name, candidates in self._products_by_name.items():
                if name.lower() == lowered:
                    for cand in candidates:
                        if cand.id not in seen_ids:
                            seen_ids.add(cand.id)
                            matches.append(cand)

        if len(matches) == 1:
            return matches[0]

        if len(matches) > 1:
            choices = [f"{p.display_name or p.name_en} [{p.barcode}] — {round_money(p.price):.2f}" for p in matches]
            chosen, ok = QInputDialog.getItem(
                self,
                _t("proforma.select_product_title"),
                _t("proforma.select_product_prompt"),
                choices,
                0,
                False,
            )
            if not ok or not chosen:
                return False  # Explicit cancel: do not show "not found"
            return matches[choices.index(chosen)]

        return None

    def add_product(self) -> None:
        """Add selected product to items grid with incremental row updates."""
        text = self.product_search.text().strip()
        if not text:
            return

        product = self._resolve_product_input(text)
        if product is False:
            return

        if not product:
            QMessageBox.warning(self, _t("proforma.not_found"), _t("proforma.product_not_found", name=text))
            return

        decimals = ProformaService.get_quantity_decimals(product)
        quantum = Decimal(1).scaleb(-decimals)
        unit_price = round_money(product.price)

        # Increment existing row without rebuilding table
        for row, item in enumerate(self.items):
            if item["product_id"] == product.id:
                new_qty = (item["quantity"] + Decimal("1")).quantize(quantum, rounding=ROUND_HALF_UP)
                self._apply_item_qty(row, new_qty)
                self.product_search.clear()
                return

        calc = ProformaService.calculate_line_total(
            quantity=Decimal("1").quantize(quantum, rounding=ROUND_HALF_UP),
            unit_price=unit_price,
            discount_type="NONE",
            discount_value=Decimal("0.00"),
        )
        new_item = {
            "product_id": product.id,
            "product_name": product.display_name,
            "quantity": Decimal("1").quantize(quantum, rounding=ROUND_HALF_UP),
            "decimals": decimals,
            "unit_price": unit_price,
            "discount_type": "NONE",
            "discount_value": Decimal("0.00"),
            "line_total": calc["line_total"],
        }
        was_empty = not self.items
        self.items.append(new_item)
        if was_empty:
            self._updating_table = True
            try:
                self.items_table.clearSpans()
                self.items_table.setRowCount(0)
                self.items_table.insertRow(0)
                self._populate_row(0, new_item)
            finally:
                self._updating_table = False
        else:
            new_row = len(self.items) - 1
            self._updating_table = True
            try:
                self.items_table.insertRow(new_row)
                self._populate_row(new_row, new_item)
            finally:
                self._updating_table = False
        self._update_total_label()
        self.product_search.clear()

    def _populate_row(self, row: int, item: dict) -> None:
        """Populate a single table row with locked derived cells and editable Qty."""
        num_align = NUMERIC_ALIGNMENT
        decimals = self._item_decimals(item)

        def _locked(text: str, align=None) -> QTableWidgetItem:
            cell = QTableWidgetItem(text)
            cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if align is not None:
                cell.setTextAlignment(align)
            return cell

        self.items_table.setItem(row, 0, _locked(item["product_name"]))

        qty_item = QTableWidgetItem(self._format_qty(item["quantity"], decimals))
        qty_item.setFlags(qty_item.flags() | Qt.ItemFlag.ItemIsEditable)
        qty_item.setTextAlignment(num_align)
        self.items_table.setItem(row, 1, qty_item)

        self.items_table.setItem(row, 2, _locked(f"{round_money(item['unit_price']):.2f}", num_align))
        self.items_table.setItem(row, 3, _locked(item.get("discount_type", "NONE")))
        self.items_table.setItem(row, 4, _locked(f"{round_money(item.get('discount_value', 0)):.2f}", num_align))
        self.items_table.setItem(row, 5, _locked(format_currency(round_money(item["line_total"])), num_align))

    def _update_total_label(self) -> None:
        """Recompute and display the grand total from line totals."""
        total = round_money(sum((round_money(it["line_total"]) for it in self.items), Decimal("0.00")))
        self.total_label.setText(f"<b>{_t('common.total')}: {format_currency(total)}</b>")

    def _apply_item_qty(self, row: int, qty: Decimal) -> None:
        """Single commit path for updating a line's quantity and total."""
        item = self.items[row]
        decimals = self._item_decimals(item)
        quantum = Decimal(1).scaleb(-decimals)
        quantized_qty = Decimal(str(qty)).quantize(quantum, rounding=ROUND_HALF_UP)
        calc = ProformaService.calculate_line_total(
            quantity=quantized_qty,
            unit_price=item["unit_price"],
            discount_type=item.get("discount_type", "NONE"),
            discount_value=item.get("discount_value", Decimal("0.00")),
        )
        item["quantity"] = quantized_qty
        item["line_total"] = calc["line_total"]

        self._updating_table = True
        try:
            qty_cell = self.items_table.item(row, 1)
            if qty_cell is not None:
                qty_cell.setText(self._format_qty(quantized_qty, decimals))
            total_cell = self.items_table.item(row, 5)
            if total_cell is not None:
                total_cell.setText(format_currency(calc["line_total"]))
        finally:
            self._updating_table = False
        self._update_total_label()

    def _on_item_changed(self, cell: QTableWidgetItem) -> None:
        """Validate and commit inline keyboard edits to the Qty column."""
        if self._updating_table or not self.items or cell.column() != 1:
            return
        row = cell.row()
        if row < 0 or row >= len(self.items):
            return
        item = self.items[row]
        decimals = self._item_decimals(item)
        raw = cell.text().strip()
        product_name = item.get("product_name", "")

        def _revert(message: str) -> None:
            QMessageBox.warning(self, _t("proforma.invalid_qty_title"), message)
            self._updating_table = True
            try:
                cell.setText(self._format_qty(item["quantity"], decimals))
            finally:
                self._updating_table = False

        try:
            qty = Decimal(raw)
        except (InvalidOperation, ValueError):
            _revert(_t("proforma.invalid_qty_positive"))
            return

        if not qty.is_finite() or qty <= 0:
            _revert(_t("proforma.invalid_qty_positive"))
            return

        if qty > Decimal("99999.000"):
            _revert(_t("proforma.invalid_qty_max"))
            return

        quantum = Decimal(1).scaleb(-decimals)
        if qty != qty.quantize(quantum, rounding=ROUND_HALF_UP):
            if decimals == 0:
                _revert(_t("proforma.invalid_qty_whole", name=product_name))
            else:
                _revert(_t("proforma.invalid_qty_precision", name=product_name, decimals=decimals))
            return

        self._apply_item_qty(row, qty)

    def refresh_table(self) -> None:
        """Refresh items table and total."""
        self._updating_table = True
        try:
            with batch_table_update(self.items_table):
                self.items_table.clearSpans()
                self.items_table.setRowCount(0)

                if not self.items:
                    self.items_table.insertRow(0)
                    empty_item = QTableWidgetItem(_t("proforma.items_empty_state"))
                    empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    empty_item.setForeground(QColor("gray"))
                    empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
                    self.items_table.setItem(0, 0, empty_item)
                    self.items_table.setSpan(0, 0, 1, self.items_table.columnCount())
                    self._update_total_label()
                    return

                for row, item in enumerate(self.items):
                    self.items_table.insertRow(row)
                    self._populate_row(row, item)

                self._update_total_label()
        finally:
            self._updating_table = False

    def _remove_item_row(self, row: int) -> None:
        """Remove a single line item incrementally."""
        if row < 0 or row >= len(self.items):
            return
        del self.items[row]
        if not self.items:
            self.refresh_table()
            return
        self._updating_table = True
        try:
            self.items_table.removeRow(row)
        finally:
            self._updating_table = False
        self._update_total_label()

    def show_context_menu(self, position) -> None:
        """Show context menu for editing/removing items."""
        if not self.items:
            return

        row = self.items_table.currentRow()
        if row < 0 or row >= len(self.items):
            return

        menu = build_menu(
            [
                MenuAction(
                    label=_t("proforma.change_qty"),
                    icon=Icons.QTY,
                    callback=lambda: self.edit_item_qty(row),
                ),
                MenuAction(
                    label=_t("common.remove"),
                    icon=Icons.DELETE,
                    danger=True,
                    callback=lambda: self._remove_item_row(row),
                ),
            ],
            parent=self,
        )
        menu.exec(self.items_table.viewport().mapToGlobal(position))

    def edit_item_qty(self, row: int) -> None:
        """Edit quantity of an item via input dialog respecting unit precision."""
        item = self.items[row]
        decimals = self._item_decimals(item)
        min_val = 1.0 if decimals == 0 else float(Decimal(1).scaleb(-decimals))
        current = float(item["quantity"])
        qty, ok = QInputDialog.getDouble(
            self, _t("proforma.change_qty"), _t("proforma.new_qty"), current, min_val, 99999.0, decimals
        )
        if ok:
            self._apply_item_qty(row, Decimal(str(qty)))

    def create_proforma(self) -> None:
        """Create the proforma via ProformaService."""
        if not self.items:
            QMessageBox.warning(self, _t("proforma.no_items"), _t("proforma.no_items_msg"))
            return

        raw_validity = self.validity_spin.text().strip()
        if not raw_validity.isdigit():
            QMessageBox.warning(self, _t("proforma.invalid_validity_title"), _t("proforma.invalid_validity_msg"))
            self.validity_spin.setFocus()
            return
        validity = int(raw_validity)
        if not (1 <= validity <= 365):
            QMessageBox.warning(self, _t("proforma.invalid_validity_title"), _t("proforma.invalid_validity_msg"))
            self.validity_spin.setFocus()
            return

        customer_id = self.selected_customer_id
        notes = self.notes_edit.toPlainText().strip() or None

        try:
            proforma = ProformaService.create_proforma(
                items=self.items,
                customer_id=customer_id,
                validity_days=validity,
                notes=notes,
            )
        except ValueError as exc:
            QMessageBox.warning(self, _t("common.error"), str(exc))
            return

        if proforma:
            QMessageBox.information(
                self,
                _t("common.success"),
                _t("proforma.create_success", doc_number=proforma.document_number),
            )
            self.accept()
        else:
            QMessageBox.critical(self, _t("common.error"), _t("proforma.create_failed"))
