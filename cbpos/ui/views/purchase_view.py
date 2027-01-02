"""Purchases view: supplier management, GRN intake, purchase history, and payables."""

import logging
import uuid
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QAbstractTableModel, QDate, QRegularExpression, QStringListModel, Qt, QTimer
from PyQt6.QtGui import QColor, QKeySequence, QRegularExpressionValidator, QShortcut, QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QCompleter,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyledItemDelegate,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import Permissions
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.feature_flags import feature_visible
from cbpos.core.services.inventory_service import InventoryService
from cbpos.core.services.product_service import ProductService
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.core.services.purchase_service import GrnLine, GrnRequest, invoice_key
from cbpos.core.services.supplier_service import SupplierService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import (
    format_currency,
    format_date,
    format_datetime,
    format_quantity,
    format_relative_time,
)
from cbpos.core.utils.money import round_money, round_quantity
from cbpos.core.utils.permission_helper import check_permission_with_override
from cbpos.core.utils.terminal_guard import catalog_is_read_only
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.components.activation import Activatable
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.components.detail_header import DetailHeader, MetricSpec
from cbpos.ui.components.filter_bar import FilterBar
from cbpos.ui.constants import BAR_GROUP_SPACING, BAR_ITEM_SPACING, BAR_MARGIN_V
from cbpos.ui.dialogs.grn_detail_dialog import GRNDetailDialog
from cbpos.ui.dialogs.purchase_order_dialog import (
    CancelPurchaseOrderDialog,
    PurchaseOrderDetailDialog,
    PurchaseOrderDialog,
)
from cbpos.ui.dialogs.supplier_dialog import SupplierDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.resources.status_colors import DANGER, INFO, NEUTRAL, SUCCESS, WARNING, status_color
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.widgets.date_range_picker import configure_calendar_popup
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.empty_state_widget import EmptyStateWidget
from cbpos.ui.widgets.flow_layout import FlowLayout
from cbpos.ui.widgets.form_card import FormCard
from cbpos.ui.widgets.page_header import PageHeader
from cbpos.ui.widgets.read_only_banner import ReadOnlyBanner
from cbpos.ui.widgets.status_pill_delegate import STATUS_MEANING_ROLE, StatusPillDelegate, set_status_pill
from cbpos.ui.widgets.table_helpers import (
    NUMERIC_ALIGNMENT,
    RelativeTimeTableWidgetItem,
    align_numeric_headers,
    attach_table_empty_state,
    batch_table_update,
    configure_table_columns,
)
from cbpos.ui.widgets.wheel_guard import install_wheel_guard
from cbpos.ui.workers import (
    PayableAdjustmentWorker,
    PayableDetailLoadWorker,
    PurchaseDuplicateInvoiceCheckWorker,
    PurchaseGrnCommitWorker,
    PurchaseGrnDiscrepancyWorker,
    PurchaseHistoryLoadWorker,
    PurchaseOpenOrdersLoadWorker,
    PurchaseOrderPdfWorker,
    PurchaseOrderSaveWorker,
    PurchaseOrdersLoadWorker,
    PurchaseOrderStatusWorker,
    PurchaseProductsLoadWorker,
    PurchaseSuppliersLoadWorker,
    start_background_job,
)

logger = logging.getLogger(__name__)

_DISCREPANCY_LINE_KEYS = {
    "over": "purchase.discrepancy_line",
    "under": "purchase.discrepancy_line",
    "not_on_order": "purchase.discrepancy_line_not_on_order",
    "not_received": "purchase.discrepancy_line_not_received",
}


def format_discrepancy_line(discrepancy: dict) -> str:
    """Render one PO-vs-GRN discrepancy as a translated line for the confirmation.

    Args:
        discrepancy: An entry from ``PurchaseOrderService.check_receipt_discrepancies``.

    Returns:
        The line for its ``kind``, quantities shown in the product's unit
        (``20`` for pieces, ``1.250`` for kg).
    """
    places = discrepancy.get("decimal_places")
    key = _DISCREPANCY_LINE_KEYS.get(discrepancy.get("kind", ""), "purchase.discrepancy_line")
    return _t(
        key,
        product=discrepancy["product_name"],
        outstanding=format_quantity(discrepancy["outstanding"], places),
        received=format_quantity(discrepancy["received"], places),
    )


def _product_has_conversion(product) -> bool:
    """Return True if product has a valid purchase unit ID and positive purchase factor."""
    if not product:
        return False
    p_unit_id = getattr(product, "purchase_unit_id", None)
    if not isinstance(p_unit_id, int):
        return False
    p_factor = getattr(product, "purchase_factor", None)
    if not isinstance(p_factor, (Decimal, int, float)):
        return False
    return p_factor > 0


def _get_product_purchase_factor(product) -> Decimal:
    """Return the authoritative positive Decimal purchase factor, defaulting to 1.000."""
    if not product:
        return Decimal("1.000")
    p_factor = getattr(product, "purchase_factor", None)
    if isinstance(p_factor, Decimal) and p_factor > Decimal("0"):
        return p_factor
    if isinstance(p_factor, (int, float)) and p_factor > 0:
        return Decimal(str(p_factor))
    return Decimal("1.000")


def _get_product_purchase_unit_name(product) -> str:
    """Return the display name of product's purchase unit, or base unit, or '-'."""
    if not product:
        return "-"
    p_unit = getattr(product, "purchase_unit", None)
    if p_unit and hasattr(p_unit, "name") and isinstance(p_unit.name, str):
        return p_unit.name
    unit = getattr(product, "unit", None)
    if unit and hasattr(unit, "name") and isinstance(unit.name, str):
        return unit.name
    return "-"


def _get_product_base_unit_name(product) -> str:
    """Return the display name of product's base unit, or ''."""
    if not product:
        return ""
    unit = getattr(product, "unit", None)
    if unit and hasattr(unit, "name") and isinstance(unit.name, str):
        return unit.name
    return ""


class SupplierTableModel(QAbstractTableModel):
    """Table model for the supplier list table."""

    def __init__(self, suppliers):
        """Store suppliers and snapshot display scalars to avoid detached ORM reads on repaint."""
        super().__init__()
        self.suppliers = suppliers or []
        self._rows = [
            (
                str(s.id),
                s.company_name,
                s.contact_person,
                s.phone,
                s.tax_number,
            )
            for s in self.suppliers
        ]

    def rowCount(self, parent=None):
        """Return the number of suppliers."""
        return len(self._rows)

    def columnCount(self, parent=None):
        """Return the fixed column count (5)."""
        return 5

    def data(self, index, role):
        """Return display text for the given supplier cell."""
        if role == Qt.ItemDataRole.DisplayRole:
            row = self._rows[index.row()]
            if 0 <= index.column() < len(row):
                return row[index.column()]
        elif role == Qt.ItemDataRole.TextAlignmentRole:
            if index.column() == 0:
                return NUMERIC_ALIGNMENT
        return None

    def headerData(self, section, orientation, role):
        """Return translated column header labels."""
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            headers = [
                _t("purchase.supplier_header_id"),
                _t("purchase.supplier_header_company"),
                _t("purchase.supplier_header_contact"),
                _t("purchase.supplier_header_phone"),
                _t("purchase.supplier_header_tax"),
            ]
            return headers[section]
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Horizontal:
            if section == 0:
                return NUMERIC_ALIGNMENT
        return None


class PurchaseHistoryModel(QAbstractTableModel):
    """Table model for GRN history list."""

    def __init__(self, purchases=None):
        """Store the purchases to display, defaulting to an empty list."""
        super().__init__()
        self.purchases = purchases or []

    def rowCount(self, parent=None):
        """Return the number of purchases."""
        return len(self.purchases)

    def columnCount(self, parent=None):
        """Return the fixed column count (7)."""
        return 7

    def data(self, index, role):
        """Return display text and column alignment for the given purchase cell."""
        if not index.isValid():
            return None
        purchase = self.purchases[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return purchase.document_number
            if col == 1:
                return format_relative_time(purchase.date) if purchase.date else ""
            if col == 2:
                return purchase.supplier.company_name if purchase.supplier else ""
            if col == 3:
                return purchase.reference_external or ""
            if col == 4:
                return str(len(purchase.items)) if purchase.items else "0"
            if col == 5:
                return format_currency(purchase.total_cost)
            if col == 6:
                return purchase.status
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == 1 and purchase.date:
                return format_datetime(purchase.date)
        elif role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (4, 5):
                return NUMERIC_ALIGNMENT
        elif role == STATUS_MEANING_ROLE and col == 6:
            st = (purchase.status or "").upper()
            if st in ("COMPLETED", "APPROVED"):
                return SUCCESS
            if st in ("VOID", "CANCELLED", "REJECTED"):
                return DANGER
            if st in ("DRAFT", "PENDING"):
                return WARNING
            return NEUTRAL

        return None

    def headerData(self, section, orientation, role):
        """Return translated column header labels."""
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            headers = [
                _t("purchase.history_header_grn"),
                _t("purchase.history_header_date"),
                _t("purchase.history_header_supplier"),
                _t("purchase.history_header_ref"),
                _t("purchase.history_header_items"),
                _t("purchase.history_header_total"),
                _t("purchase.history_header_status"),
            ]
            return headers[section]
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Horizontal:
            if section in (4, 5):
                return NUMERIC_ALIGNMENT
        return None

    def get_purchase(self, row: int):
        """Get purchase object at given row."""
        if 0 <= row < len(self.purchases):
            return self.purchases[row]
        return None


_PO_STATUS_MEANINGS = {
    "DRAFT": NEUTRAL,
    "ORDERED": INFO,
    "PARTIALLY_RECEIVED": WARNING,
    "RECEIVED": SUCCESS,
    "CANCELLED": DANGER,
}


class PurchaseOrdersTableModel(QAbstractTableModel):
    """Table model for the Purchase Orders list (#967)."""

    def __init__(self, orders: list | None = None):
        super().__init__()
        self.orders = list(orders or [])
        self._rows: list[tuple[str, str, str, str, str, str, str, str, str]] = []
        for order in self.orders:
            status_code = (getattr(order, "status", None) or "ORDERED").upper()
            status_label = _t(f"purchase.po_status_{status_code.lower()}", default=status_code)
            date_val = getattr(order, "date", None)
            date_rel = format_relative_time(date_val) if date_val else ""
            date_exact = format_datetime(date_val) if date_val else ""
            supplier_name = order.supplier.company_name if getattr(order, "supplier", None) else ""
            items = getattr(order, "items", None) or []
            total = getattr(order, "total_amount", Decimal("0.00"))
            self._rows.append(
                (
                    getattr(order, "document_number", "") or "",
                    supplier_name,
                    date_rel,
                    status_label,
                    str(len(items)),
                    format_currency(total),
                    date_exact,
                    _PO_STATUS_MEANINGS.get(status_code, NEUTRAL),
                    status_code,
                )
            )

    def rowCount(self, parent=None):
        """Return the number of purchase orders."""
        return len(self._rows)

    def columnCount(self, parent=None):
        """Return the fixed column count (6)."""
        return 6

    def data(self, index, role):
        """Return display, tooltip, alignment, or status pill data for a PO cell."""
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 3:
                return _t(f"purchase.po_status_{row[8].lower()}", default=row[8])
            if 0 <= col <= 5:
                return row[col]
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == 2 and row[6]:
                return row[6]
        elif role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (4, 5):
                return NUMERIC_ALIGNMENT
        elif role == STATUS_MEANING_ROLE and col == 3:
            return row[7]
        return None

    def headerData(self, section, orientation, role):
        """Return translated column header labels."""
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            headers = [
                _t("purchase.po_header_number"),
                _t("purchase.po_header_supplier"),
                _t("purchase.po_header_date"),
                _t("purchase.po_header_status"),
                _t("purchase.po_header_items"),
                _t("purchase.po_header_total"),
            ]
            return headers[section]
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Horizontal:
            if section in (4, 5):
                return NUMERIC_ALIGNMENT
        return None

    def get_order(self, row: int):
        """Return the PurchaseOrder object at the given row, or None."""
        if 0 <= row < len(self.orders):
            return self.orders[row]
        return None


class GrnNumericDelegate(QStyledItemDelegate):
    """Validator delegate for Qty (col 2) and Unit Cost (col 3) in GRN grid (#902)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._qty_regex = QRegularExpression(r"^\d{1,6}(\.\d{1,3})?$")
        self._cost_regex = QRegularExpression(r"^\d{1,8}(\.\d{1,2})?$")

    def createEditor(self, parent: QWidget, option, index) -> QLineEdit:
        """Create numeric validator editor for quantity or unit cost cell."""
        editor = QLineEdit(parent)
        col = index.column()
        if col == 2:
            editor.setValidator(QRegularExpressionValidator(self._qty_regex, editor))
            editor.setToolTip(_t("grn.qty_positive"))
        else:
            editor.setValidator(QRegularExpressionValidator(self._cost_regex, editor))
            editor.setToolTip(_t("grn.cost_not_negative"))
        return editor

    def setModelData(self, editor: QLineEdit, model, index) -> None:
        """Commit validated numeric value back to table model."""
        text = editor.text().strip()
        col = index.column()
        try:
            val = Decimal(text)
            if col == 2 and val <= Decimal("0"):
                return  # Refuse non-positive qty
            if col != 2 and val < Decimal("0"):
                return  # Refuse negative cost
        except (InvalidOperation, ValueError):
            return
        super().setModelData(editor, model, index)


_MISSING = object()


def _mark_purchase_view_destroyed(flag: list[bool]) -> None:
    """Record widget destruction without holding a strong reference to PurchaseView."""
    flag[0] = True


class DuplicateReceiptConflictDialog(QDialog):
    """Review matching completed GRNs before deciding to record another delivery (#1108)."""

    ACTION_BACK_TO_DRAFT = 0
    ACTION_RECORD_ANOTHER = 1

    def __init__(self, payload: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.payload = payload
        self.matches: list[dict[str, Any]] = list(payload.get("matches") or [])
        self.reviewed_purchase_ids: list[int] = [int(pid) for pid in (payload.get("match_ids") or [])]
        if not self.reviewed_purchase_ids and self.matches:
            self.reviewed_purchase_ids = [int(m["id"]) for m in self.matches if m.get("id") is not None]
        self.chosen_action: int = self.ACTION_BACK_TO_DRAFT

        self.setWindowTitle(_t("purchase.dup_dialog_title"))
        self.setMinimumSize(680, 420)
        self.resize(760, 460)
        self._build_ui()

    @property
    def split_reason(self) -> str:
        """Return the trimmed reason entered for recording another delivery."""
        return self.reason_input.text().strip()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        intro = QLabel(
            _t(
                "purchase.dup_dialog_intro",
                ref=self.payload.get("reference") or "",
                count=len(self.matches),
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.matches_table = QTableWidget(0, 4)
        self.matches_table.setObjectName("DuplicateMatchesTable")
        self.matches_table.setHorizontalHeaderLabels(
            [
                _t("purchase.dup_col_grn"),
                _t("purchase.dup_col_date"),
                _t("purchase.dup_col_items"),
                _t("purchase.dup_col_total"),
            ]
        )
        configure_table_columns(
            self.matches_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.Stretch,
                3: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        align_numeric_headers(self.matches_table, (3,))
        self.matches_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.matches_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.matches_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.matches_table.verticalHeader().setVisible(False)
        self.matches_table.setAlternatingRowColors(True)

        for match in self.matches:
            row = self.matches_table.rowCount()
            self.matches_table.insertRow(row)
            grn_item = QTableWidgetItem(str(match.get("document_number") or ""))
            grn_item.setData(Qt.ItemDataRole.UserRole, match.get("id"))
            self.matches_table.setItem(row, 0, grn_item)

            raw_date = match.get("date")
            date_text = ""
            if raw_date:
                try:
                    dt = datetime.fromisoformat(str(raw_date))
                    date_text = format_datetime(dt)
                except ValueError:
                    date_text = str(raw_date)
            self.matches_table.setItem(row, 1, QTableWidgetItem(date_text))

            parts = []
            for item in match.get("items") or []:
                unit_str = f" {item['unit']}" if item.get("unit") else ""
                parts.append(f"{item.get('product_name', '')} x {item.get('qty', '')}{unit_str}".strip())
            self.matches_table.setItem(row, 2, QTableWidgetItem("; ".join(parts)))

            total_val = Decimal(str(match.get("total_cost") or "0.00"))
            total_item = QTableWidgetItem(format_currency(total_val))
            total_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.matches_table.setItem(row, 3, total_item)

        if self.matches_table.rowCount() > 0:
            self.matches_table.selectRow(0)
        layout.addWidget(self.matches_table, 1)

        # Separate explicit split-delivery section (never combined with Open existing / Back to draft)
        split_frame = QFrame()
        split_frame.setObjectName("DuplicateSplitSection")
        split_layout = QVBoxLayout(split_frame)
        split_layout.setContentsMargins(10, 8, 10, 8)
        split_layout.setSpacing(6)

        reason_label = QLabel(_t("purchase.dup_split_reason_label"))
        reason_label.setWordWrap(True)
        split_layout.addWidget(reason_label)

        split_row = QHBoxLayout()
        split_row.setSpacing(8)
        self.reason_input = QLineEdit()
        self.reason_input.setObjectName("DuplicateSplitReasonInput")
        self.reason_input.setPlaceholderText(_t("purchase.dup_split_reason_placeholder"))
        self.reason_input.textChanged.connect(self._update_split_enabled)
        split_row.addWidget(self.reason_input, 1)

        self.btn_record_another = QPushButton(_t("purchase.dup_record_another"))
        self.btn_record_another.setObjectName("BtnRecordAnotherDelivery")
        self.btn_record_another.setProperty("class", "secondary")
        self.btn_record_another.setAutoDefault(False)
        self.btn_record_another.setEnabled(False)
        self.btn_record_another.clicked.connect(self._on_record_another)
        split_row.addWidget(self.btn_record_another)
        split_layout.addLayout(split_row)
        layout.addWidget(split_frame)

        # Footer: Open existing (default primary) and Back to draft (cancel)
        footer_layout, self.btn_open_existing, self.btn_back_to_draft = make_dialog_footer(
            primary_key="purchase.dup_open_existing",
            on_primary=self._on_open_existing,
            cancel_key="purchase.dup_back_to_draft",
            on_cancel=self._on_back_to_draft,
            primary_object_name="BtnOpenExistingGrn",
            cancel_object_name="BtnBackToGrnDraft",
        )
        self.btn_open_existing.setEnabled(bool(self.matches))
        layout.addLayout(footer_layout)

    def _update_split_enabled(self, _text: str = "") -> None:
        self.btn_record_another.setEnabled(bool(self.split_reason))

    def _selected_purchase_id(self) -> int | None:
        row = self.matches_table.currentRow()
        if row < 0 and self.matches_table.rowCount() > 0:
            row = 0
        if row < 0:
            return None
        item = self.matches_table.item(row, 0)
        if item is None:
            return None
        val = item.data(Qt.ItemDataRole.UserRole)
        return int(val) if val is not None else None

    def _on_open_existing(self) -> None:
        purchase_id = self._selected_purchase_id()
        if purchase_id is None:
            return
        dialog = GRNDetailDialog(purchase_id, self)
        dialog.exec()

    def _on_back_to_draft(self) -> None:
        self.chosen_action = self.ACTION_BACK_TO_DRAFT
        self.done(self.ACTION_BACK_TO_DRAFT)

    def _on_record_another(self) -> None:
        if not self.split_reason:
            return
        self.chosen_action = self.ACTION_RECORD_ANOTHER
        self.done(self.ACTION_RECORD_ANOTHER)


class PurchaseView(QWidget, Activatable):
    """Purchases view with Suppliers, Purchase Orders, Goods Received, and Payables tabs."""

    TAB_SUPPLIERS = 0
    TAB_PURCHASE_ORDERS = 1
    TAB_GOODS_RECEIVED = 2
    TAB_PAYABLES = 3

    def __init__(self):
        """Build the UI, wire the language callback, and load initial supplier and product data."""
        super().__init__()
        self.suppliers: list = []
        self._filtered_suppliers: list = []
        self._all_products: list = []
        self._payable_suppliers_cache: list = []
        self._payable_suppliers_loaded: bool = False
        self._payable_summary: dict | None = None
        self._payable_entries: list = []
        self.selected_payable_supplier = None
        self._suppliers_gen: int = 0
        self._po_orders_gen: int = 0
        self._po_detail_gen: int = 0
        self._po_busy: bool = False
        self._pending_po_detail_action: str | None = None
        self._payable_suppliers_gen: int = 0
        self._products_gen: int = 0
        self._open_orders_gen: int = 0
        self._history_gen: int = 0
        self._payable_detail_gen: int = 0
        self._payable_detail_switch_gen: int | None = None
        self._last_requested_payable_supplier_id: int | None = None
        self._grn_gen: int = 0
        self._grn_busy: bool = False
        self._pending_grn_commit: dict[str, Any] | None = None
        self._grn_submission_id: str | None = None
        self._grn_review_context: dict[str, Any] | None = None
        self._dup_check_gen: int = 0
        self._dup_matches: list[dict[str, Any]] = []
        self._dup_matches_key: tuple[int, str] | None = None
        self._dup_check_timer = QTimer(self)
        self._dup_check_timer.setSingleShot(True)
        self._dup_check_timer.setInterval(200)
        self._dup_check_timer.timeout.connect(self._start_duplicate_invoice_lookup)
        self._payable_adjust_busy: bool = False
        self._destroyed_flag = [False]

        self.init_ui()
        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)
        ThemeService.register_theme_callback(self._update_supplier_search_icon, owner=self)
        call_on_destroyed(self, _mark_purchase_view_destroyed, self._destroyed_flag)
        self.refresh_suppliers()
        self.load_products_for_completer()

    @property
    def _is_destroyed(self) -> bool:
        """Whether the underlying QWidget has been destroyed."""
        return self._destroyed_flag[0]

    def init_ui(self):
        """Build the four D17 purchase tabs: Suppliers, Purchase Orders, Goods Received, Payables."""
        layout = QVBoxLayout(self)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # Tab 0: Suppliers
        self.supplier_tab = QWidget()
        self.setup_supplier_tab()
        self.tabs.addTab(self.supplier_tab, "")

        # Tab 1: Purchase Orders
        self.purchase_orders_tab = QWidget()
        self.setup_purchase_orders_tab()
        self.tabs.addTab(self.purchase_orders_tab, "")

        # Tab 2: Goods Received (List page 0 -> New GRN form page 1)
        self.goods_received_tab = QWidget()
        gr_layout = QVBoxLayout(self.goods_received_tab)
        gr_layout.setContentsMargins(0, 0, 0, 0)
        self.goods_received_stack = QStackedWidget()
        self.goods_received_stack.setObjectName("GoodsReceivedStack")
        gr_layout.addWidget(self.goods_received_stack)

        self.history_tab = QWidget()
        self.setup_history_tab()
        self.goods_received_stack.addWidget(self.history_tab)

        self.grn_tab = QWidget()
        self.setup_grn_tab()
        self.goods_received_stack.addWidget(self.grn_tab)

        self.tabs.addTab(self.goods_received_tab, "")

        # Tab 3: Payables
        self.payables_tab = QWidget()
        self.setup_payables_tab()
        self.tabs.addTab(self.payables_tab, "")
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def setup_supplier_tab(self):
        """Build the Suppliers tab: search input, toolbar, and supplier table."""
        self.suppliers = getattr(self, "suppliers", [])
        self._filtered_suppliers: list = []

        layout = QVBoxLayout(self.supplier_tab)

        self.suppliers_header = PageHeader(Icons.CUSTOMERS)
        layout.addWidget(self.suppliers_header)

        self.supplier_read_only_banner = ReadOnlyBanner()
        layout.addWidget(self.supplier_read_only_banner)

        # Toolbar (FlowLayout prevents long Tamil supplier action labels from clamping narrow viewports)
        toolbar = FlowLayout(spacing=BAR_ITEM_SPACING)
        self._supplier_toolbar = toolbar
        self.supplier_search_input = QLineEdit()
        self.supplier_search_input.setClearButtonEnabled(True)
        self.supplier_search_input.setMinimumWidth(240)
        icon_color = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])["TEXT_SECONDARY"]
        self._supplier_search_action = self.supplier_search_input.addAction(
            Icons.get(Icons.SEARCH, icon_color),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.supplier_search_input.textChanged.connect(self._apply_supplier_filter)
        toolbar.addWidget(self.supplier_search_input)

        self.btn_add_supplier = QPushButton()
        self.btn_add_supplier.setProperty("class", "primary")
        self.btn_add_supplier.clicked.connect(self.add_supplier)
        self.btn_edit_supplier = QPushButton()
        self.btn_edit_supplier.clicked.connect(self.edit_supplier)
        self.btn_deactivate_supplier = QPushButton()
        self.btn_deactivate_supplier.setProperty("class", "danger")
        self.btn_deactivate_supplier.clicked.connect(self.deactivate_supplier)
        self.btn_refresh_suppliers = QPushButton()
        self.btn_refresh_suppliers.clicked.connect(self.refresh_suppliers)
        toolbar.addWidget(self.btn_edit_supplier)
        toolbar.addWidget(self.btn_deactivate_supplier)
        toolbar.addWidget(self.btn_refresh_suppliers)
        self.suppliers_header.add_action(self.btn_add_supplier)
        layout.addLayout(toolbar)

        # Table
        self.supplier_table = QTableView()
        self.supplier_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.supplier_table.verticalHeader().setVisible(False)
        configure_table_columns(
            self.supplier_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.supplier_table.doubleClicked.connect(self.edit_supplier)
        self.supplier_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.supplier_table.customContextMenuRequested.connect(self._show_supplier_context_menu)
        layout.addWidget(self.supplier_table)

        self.empty_supplier_label = EmptyStateWidget(Icons.CUSTOMERS, self.supplier_table.viewport())
        self.empty_supplier_label.setVisible(False)
        self._update_supplier_action_state()

    def _update_supplier_search_icon(self) -> None:
        """Refresh theme-tinted icons in PurchaseView (#963, #968)."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        if hasattr(self, "_supplier_search_action"):
            self._supplier_search_action.setIcon(Icons.get(Icons.SEARCH, tokens["TEXT_SECONDARY"]))
        if hasattr(self, "_payable_search_action"):
            self._payable_search_action.setIcon(Icons.get(Icons.SEARCH, tokens["TEXT_SECONDARY"]))
        if hasattr(self, "btn_remove_line"):
            self.btn_remove_line.setIcon(Icons.get(Icons.DELETE, tokens["DANGER"]))

    def _update_supplier_action_state(self) -> None:
        """Enable supplier row actions only when writable and a supplier row is selected (#963)."""
        is_ro = catalog_is_read_only() or (
            hasattr(self, "supplier_read_only_banner") and not self.supplier_read_only_banner.isHidden()
        )
        has_sel = self._selected_supplier() is not None if hasattr(self, "supplier_table") else False
        self.btn_edit_supplier.setEnabled(not is_ro and has_sel)
        self.btn_deactivate_supplier.setEnabled(not is_ro and has_sel)

    def _update_supplier_read_only_state(self) -> None:
        """Update supplier action buttons and tooltip based on terminal catalog read-only state."""
        if not hasattr(self, "supplier_read_only_banner"):
            return
        is_ro = self.supplier_read_only_banner.refresh_visibility()
        self.btn_add_supplier.setEnabled(not is_ro)
        tip = _t("catalog.read_only_tooltip") if is_ro else ""
        self.btn_add_supplier.setToolTip(tip)
        self.btn_edit_supplier.setToolTip(tip)
        self.btn_deactivate_supplier.setToolTip(tip)
        self._update_supplier_action_state()

    def setup_purchase_orders_tab(self) -> None:
        """Build the Purchase Orders tab: header, filter bar, actions, and table (#967)."""
        layout = QVBoxLayout(self.purchase_orders_tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.po_header = PageHeader()
        self.po_header.set_icon(Icons.PURCHASE)
        layout.addWidget(self.po_header)

        self.po_read_only_banner = ReadOnlyBanner()
        layout.addWidget(self.po_read_only_banner)

        self.po_filter_bar = FilterBar(
            self,
            search_placeholder_key="purchase.po_search_placeholder",
            debounce_ms=250,
            show_clear=True,
        )
        self.po_status_combo = self.po_filter_bar.add_choice(
            "status",
            "purchase.history_status_label",
            [
                ("purchase.all_statuses", None),
                ("purchase.po_status_draft", PurchaseOrderService.STATUS_DRAFT),
                ("purchase.po_status_ordered", PurchaseOrderService.STATUS_ORDERED),
                ("purchase.po_status_partially_received", PurchaseOrderService.STATUS_PARTIALLY_RECEIVED),
                ("purchase.po_status_received", PurchaseOrderService.STATUS_RECEIVED),
                ("purchase.po_status_cancelled", PurchaseOrderService.STATUS_CANCELLED),
            ],
        )
        self.po_supplier_combo = self.po_filter_bar.add_choice(
            "supplier",
            "purchase.form_supplier",
            [("purchase.all_suppliers", None)],
        )
        self.po_status_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.po_status_combo.setMinimumContentsLength(8)
        self.po_status_combo.setMinimumWidth(0)
        self.po_supplier_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.po_supplier_combo.setMinimumContentsLength(10)
        self.po_supplier_combo.setMinimumWidth(0)
        if self.po_filter_bar.search_input is not None:
            self.po_filter_bar.search_input.setMinimumWidth(80)
        self.btn_new_po = QPushButton()
        self.btn_new_po.setObjectName("BtnNewPo")
        self.btn_new_po.setProperty("class", "primary")
        self.btn_new_po.clicked.connect(self.new_purchase_order)
        self.po_filter_bar.add_action(self.btn_new_po)
        self.po_filter_bar.filters_changed.connect(self._on_po_filters_changed)
        # Allow tab widget to shrink below full desktop toolbar width (e.g. 700px narrow GRN reflow)
        self.po_filter_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.po_filter_bar)

        action_bar = FlowLayout(spacing=BAR_ITEM_SPACING)
        action_bar.setContentsMargins(0, 0, 0, 0)
        self._po_action_bar = action_bar

        self.btn_po_view = QPushButton()
        self.btn_po_view.setObjectName("BtnPoView")
        self.btn_po_view.setProperty("class", "secondary")
        self.btn_po_view.clicked.connect(self.view_selected_purchase_order)

        self.btn_po_edit = QPushButton()
        self.btn_po_edit.setObjectName("BtnPoEdit")
        self.btn_po_edit.setProperty("class", "secondary")
        self.btn_po_edit.clicked.connect(self.edit_selected_purchase_order)

        self.btn_po_mark_ordered = QPushButton()
        self.btn_po_mark_ordered.setObjectName("BtnPoMarkOrdered")
        self.btn_po_mark_ordered.setProperty("class", "secondary")
        self.btn_po_mark_ordered.clicked.connect(self.mark_selected_po_ordered)

        self.btn_po_receive = QPushButton()
        self.btn_po_receive.setObjectName("BtnPoReceive")
        self.btn_po_receive.setProperty("class", "secondary")
        self.btn_po_receive.clicked.connect(self.receive_selected_po)

        self.btn_po_print_pdf = QPushButton()
        self.btn_po_print_pdf.setObjectName("BtnPoPrintPdf")
        self.btn_po_print_pdf.setProperty("class", "secondary")
        self.btn_po_print_pdf.clicked.connect(self.print_selected_po_pdf)

        self.btn_po_cancel = QPushButton()
        self.btn_po_cancel.setObjectName("BtnPoCancel")
        self.btn_po_cancel.setProperty("class", "danger")
        self.btn_po_cancel.clicked.connect(self.cancel_selected_po)

        self.btn_refresh_po = QPushButton()
        self.btn_refresh_po.setObjectName("BtnPoRefresh")
        self.btn_refresh_po.setProperty("class", "secondary")
        self.btn_refresh_po.clicked.connect(self.refresh_purchase_orders)

        for btn in (
            self.btn_po_view,
            self.btn_po_edit,
            self.btn_po_mark_ordered,
            self.btn_po_receive,
            self.btn_po_print_pdf,
            self.btn_po_cancel,
            self.btn_refresh_po,
        ):
            action_bar.addWidget(btn)
        layout.addLayout(action_bar)

        self.po_model = PurchaseOrdersTableModel()
        self.po_table = QTableView()
        self.po_table.setObjectName("PurchaseOrdersTable")
        self.po_table.setModel(self.po_model)
        self.po_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.po_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.po_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.po_table.setAlternatingRowColors(True)
        self.po_table.verticalHeader().setVisible(False)
        configure_table_columns(
            self.po_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.po_table.setItemDelegateForColumn(3, StatusPillDelegate(self.po_table))
        self.po_table.doubleClicked.connect(self._on_po_double_click)
        self.po_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.po_table.customContextMenuRequested.connect(self._show_po_context_menu)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.po_table).activated.connect(self.view_selected_purchase_order)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self.po_table).activated.connect(self.view_selected_purchase_order)
        layout.addWidget(self.po_table, 1)

        self.empty_po_label = EmptyStateWidget(Icons.PURCHASE, self.po_table.viewport())
        self.empty_po_label.setVisible(False)
        self._update_po_action_state()

    def setup_grn_tab(self):
        """Build the focused New GRN form: top bar, responsive header card, item grid, and footer (#968)."""
        layout = QVBoxLayout(self.grn_tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self._grn_header_columns = 2
        self._grn_po_locked = False
        self._linked_po_doc_number: str | None = None

        # Top navigation & context title
        back_row = QHBoxLayout()
        back_row.setContentsMargins(0, 0, 0, 0)
        back_row.setSpacing(BAR_ITEM_SPACING)

        self.btn_grn_back = QPushButton()
        self.btn_grn_back.setObjectName("BtnBackToGoodsReceived")
        self.btn_grn_back.setProperty("class", "secondary")
        self.btn_grn_back.clicked.connect(self.show_goods_received_list)

        self.lbl_grn_form_title = QLabel()
        self.lbl_grn_form_title.setObjectName("GrnFormTitle")
        self.lbl_grn_form_title.setProperty("class", "dialog-title")

        back_row.addWidget(self.btn_grn_back)
        back_row.addSpacing(8)
        back_row.addWidget(self.lbl_grn_form_title, 1)
        layout.addLayout(back_row)

        # Header section inside FormCard with responsive 2-col / 1-col QGridLayout
        self.grn_header_card = FormCard(parent=self.grn_tab)
        # Allow parent viewport to shrink past 2-col minWidth so resizeEvent can switch to 1-col (<820px)
        self.grn_header_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.grn_form_layout = QGridLayout()
        self.grn_form_layout.setContentsMargins(0, 0, 0, 0)
        self.grn_form_layout.setHorizontalSpacing(14)
        self.grn_form_layout.setVerticalSpacing(8)
        self.grn_header_card.addLayout(self.grn_form_layout)

        self.supplier_combo = QComboBox()
        self.supplier_combo.setObjectName("GrnSupplierCombo")
        self.supplier_combo.setEditable(True)
        self.supplier_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.supplier_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.supplier_combo.setMinimumContentsLength(10)
        self.supplier_combo.setMinimumWidth(0)
        self.supplier_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.invoice_input = QLineEdit()
        self.invoice_input.setObjectName("GrnInvoiceInput")
        self.invoice_input.setMinimumWidth(0)
        self.invoice_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.date_input = QDateEdit(QDate.currentDate())
        self.date_input.setObjectName("GrnDateInput")
        configure_calendar_popup(self.date_input)
        self.date_input.setMaximumDate(QDate.currentDate())
        self.date_input.setMinimumWidth(0)
        self.date_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._grn_po_field_widget = QWidget()
        self._grn_po_field_widget.setObjectName("GrnPoFieldContainer")
        self._grn_po_field_widget.setMinimumWidth(0)
        self._grn_po_field_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._grn_po_stack = QStackedWidget(self._grn_po_field_widget)
        po_outer = QVBoxLayout(self._grn_po_field_widget)
        po_outer.setContentsMargins(0, 0, 0, 0)
        po_outer.addWidget(self._grn_po_stack)

        # Page 0: open PO picker + Load button
        po_pick_page = QWidget()
        po_pick_row = QHBoxLayout(po_pick_page)
        po_pick_row.setContentsMargins(0, 0, 0, 0)
        po_pick_row.setSpacing(6)
        self.open_po_combo = QComboBox()
        self.open_po_combo.setObjectName("GrnOpenPoCombo")
        self.open_po_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.open_po_combo.setMinimumContentsLength(10)
        self.open_po_combo.setMinimumWidth(0)
        self.open_po_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_load_po = QPushButton()
        self.btn_load_po.setObjectName("BtnLoadPo")
        self.btn_load_po.setProperty("class", "secondary")
        self.btn_load_po.clicked.connect(self.load_selected_purchase_order)
        po_pick_row.addWidget(self.open_po_combo, 1)
        po_pick_row.addWidget(self.btn_load_po)
        self._grn_po_stack.addWidget(po_pick_page)

        # Page 1: read-only linked PO display + Change button
        po_locked_page = QWidget()
        po_locked_row = QHBoxLayout(po_locked_page)
        po_locked_row.setContentsMargins(0, 0, 0, 0)
        po_locked_row.setSpacing(6)
        self.lbl_linked_po_value = QLineEdit()
        self.lbl_linked_po_value.setObjectName("GrnLinkedPoReadOnly")
        self.lbl_linked_po_value.setReadOnly(True)
        self.lbl_linked_po_value.setMinimumWidth(0)
        self.btn_unlink_po = QPushButton()
        self.btn_unlink_po.setObjectName("BtnUnlinkPo")
        self.btn_unlink_po.setProperty("class", "secondary")
        self.btn_unlink_po.clicked.connect(self._unlink_purchase_order)
        po_locked_row.addWidget(self.lbl_linked_po_value, 1)
        po_locked_row.addWidget(self.btn_unlink_po)
        self._grn_po_stack.addWidget(po_locked_page)

        self.lbl_grn_supplier = QLabel()
        self.lbl_grn_ref = QLabel()
        self.lbl_grn_date = QLabel()
        self.lbl_open_po = QLabel()
        for lbl in (self.lbl_grn_supplier, self.lbl_grn_ref, self.lbl_grn_date, self.lbl_open_po):
            lbl.setContentsMargins(0, 0, 4, 0)

        self._relayout_grn_header(1000, force=True)
        layout.addWidget(self.grn_header_card)

        self.grn_duplicate_banner = QFrame()
        self.grn_duplicate_banner.setObjectName("GrnDuplicateBanner")
        dup_banner_layout = QHBoxLayout(self.grn_duplicate_banner)
        dup_banner_layout.setContentsMargins(10, 6, 10, 6)
        dup_banner_layout.setSpacing(8)
        self.lbl_grn_dup_warning = QLabel()
        self.lbl_grn_dup_warning.setObjectName("GrnDuplicateWarningLabel")
        self.lbl_grn_dup_warning.setWordWrap(True)
        dup_banner_layout.addWidget(self.lbl_grn_dup_warning, 1)
        self.btn_grn_dup_open = QPushButton()
        self.btn_grn_dup_open.setObjectName("BtnOpenDuplicateGrn")
        self.btn_grn_dup_open.setProperty("class", "secondary")
        self.btn_grn_dup_open.clicked.connect(self._open_first_duplicate_match)
        dup_banner_layout.addWidget(self.btn_grn_dup_open)
        self.grn_duplicate_banner.setVisible(False)
        layout.addWidget(self.grn_duplicate_banner)

        self.supplier_combo.currentIndexChanged.connect(self._schedule_duplicate_invoice_lookup)
        self.invoice_input.textChanged.connect(self._schedule_duplicate_invoice_lookup)

        # Product Search + Remove row
        search_layout = QHBoxLayout()
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(BAR_ITEM_SPACING)
        self.product_search = QLineEdit()
        self.product_search.returnPressed.connect(self.add_product_to_grid)

        self.products_cache = {}
        self.completer = QCompleter()
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.product_search.setCompleter(self.completer)

        self.lbl_add_product = QLabel()
        search_layout.addWidget(self.lbl_add_product)
        search_layout.addWidget(self.product_search, 1)

        self.btn_remove_line = QPushButton()
        self.btn_remove_line.setObjectName("BtnRemoveGrnLine")
        self.btn_remove_line.setProperty("class", "secondary")
        self._update_supplier_search_icon()
        self.btn_remove_line.clicked.connect(self.remove_selected_grn_row)
        search_layout.addWidget(self.btn_remove_line)
        layout.addLayout(search_layout)

        # Items Grid
        self._is_unit_conv = feature_visible(Features.UNIT_CONVERSION)
        self._is_batches = feature_visible(Features.BATCHES) or feature_visible(Features.EXPIRY_DATES)
        if self._is_unit_conv and self._is_batches:
            cols = 10
        elif self._is_unit_conv and not self._is_batches:
            cols = 7
        elif not self._is_unit_conv and self._is_batches:
            cols = 8
        else:
            cols = 5
        self.grn_model = QStandardItemModel(0, cols)

        self.grn_table = QTableView()
        self.grn_table.setObjectName("GrnItemsTable")
        self.grn_table.verticalHeader().setVisible(False)
        self.grn_table.setAlternatingRowColors(True)
        self.grn_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.grn_table.horizontalHeader().setMinimumSectionSize(44)
        self.grn_table.setModel(self.grn_model)
        self._rebuild_grn_table(self._is_unit_conv, self._is_batches)

        self.shortcut_delete_line = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.grn_table)
        self.shortcut_delete_line.activated.connect(self.remove_selected_grn_row)

        self.grn_model.itemChanged.connect(self._on_grn_item_changed)
        layout.addWidget(self.grn_table, 1)

        self.empty_grn_label = EmptyStateWidget(Icons.INVENTORY, self.grn_table.viewport())
        self.empty_grn_label.setVisible(True)

        def _update_grn_empty(*_):
            self.empty_grn_label.setVisible(self.grn_model.rowCount() == 0)

        self.grn_model.rowsInserted.connect(_update_grn_empty)
        self.grn_model.rowsRemoved.connect(_update_grn_empty)
        self.grn_model.modelReset.connect(_update_grn_empty)

        # Focused totals + [Receive Goods] [Cancel] footer
        footer_layout = FlowLayout(spacing=BAR_GROUP_SPACING, align_right=True)
        footer_layout.setContentsMargins(0, BAR_MARGIN_V, 0, BAR_MARGIN_V)
        self._grn_footer_layout = footer_layout

        totals_group = QWidget()
        self._grn_totals_group = totals_group
        totals_row = QHBoxLayout(totals_group)
        totals_row.setContentsMargins(0, 0, 0, 0)
        totals_row.setSpacing(BAR_ITEM_SPACING)

        self.grn_subtotal_label = QLabel()
        self.grn_subtotal_label.setObjectName("GrnSubtotalLabel")

        self.lbl_grn_input_vat = QLabel()
        self.input_vat_field = QLineEdit()
        self.input_vat_field.setPlaceholderText("0.00")
        self.input_vat_field.setFixedWidth(100)
        self.input_vat_field.setToolTip(_t("purchase.input_vat_tooltip"))
        self.input_vat_field.textChanged.connect(lambda _t: self.update_total())

        self.total_label = QLabel()
        self.total_label.setObjectName("GrnTotalLabel")

        totals_row.addWidget(self.grn_subtotal_label)
        totals_row.addSpacing(BAR_ITEM_SPACING)
        totals_row.addWidget(self.lbl_grn_input_vat)
        totals_row.addWidget(self.input_vat_field)
        totals_row.addSpacing(BAR_ITEM_SPACING)
        totals_row.addWidget(self.total_label)

        actions_group = QWidget()
        self._grn_actions_group = actions_group
        actions_row = QHBoxLayout(actions_group)
        actions_row.setContentsMargins(0, 0, 0, 0)
        actions_row.setSpacing(BAR_ITEM_SPACING)

        self.btn_commit = QPushButton()
        self.btn_commit.setObjectName("BtnCommitGrn")
        self.btn_commit.setProperty("class", "primary")
        self.btn_commit.clicked.connect(self.commit_grn)

        self.btn_grn_cancel = QPushButton()
        self.btn_grn_cancel.setObjectName("BtnCancelGrn")
        self.btn_grn_cancel.setProperty("class", "secondary")
        self.btn_grn_cancel.clicked.connect(self.cancel_grn)

        actions_row.addWidget(self.btn_commit)
        actions_row.addWidget(self.btn_grn_cancel)

        footer_layout.addWidget(totals_group)
        footer_layout.addWidget(actions_group)
        layout.addLayout(footer_layout)

        self._shortcut_grn_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.grn_tab)
        self._shortcut_grn_escape.activated.connect(self.cancel_grn)

        # Data
        self.grn_items = []  # List of dicts
        self.current_purchase_order_id = None
        install_wheel_guard(self.grn_tab)

    def _relayout_grn_header(self, width: int, *, force: bool = False) -> None:
        """Switch GRN header card between 2-column (>=820px) and 1-column (<820px) grids."""
        if not hasattr(self, "grn_form_layout"):
            return
        cols = 2 if width >= 820 else 1
        if not force and cols == getattr(self, "_grn_header_columns", 2):
            return
        self._grn_header_columns = cols

        while self.grn_form_layout.count():
            self.grn_form_layout.takeAt(0)

        pairs = (
            (self.lbl_grn_supplier, self.supplier_combo),
            (self.lbl_grn_ref, self.invoice_input),
            (self.lbl_grn_date, self.date_input),
            (self.lbl_open_po, self._grn_po_field_widget),
        )
        if cols == 2:
            self.lbl_grn_ref.setContentsMargins(10, 0, 6, 0)
            self.lbl_open_po.setContentsMargins(10, 0, 6, 0)
            self.grn_form_layout.addWidget(pairs[0][0], 0, 0)
            self.grn_form_layout.addWidget(pairs[0][1], 0, 1)
            self.grn_form_layout.addWidget(pairs[1][0], 0, 2)
            self.grn_form_layout.addWidget(pairs[1][1], 0, 3)
            self.grn_form_layout.addWidget(pairs[2][0], 1, 0)
            self.grn_form_layout.addWidget(pairs[2][1], 1, 1)
            self.grn_form_layout.addWidget(pairs[3][0], 1, 2)
            self.grn_form_layout.addWidget(pairs[3][1], 1, 3)
            self.grn_form_layout.setColumnStretch(0, 0)
            self.grn_form_layout.setColumnStretch(1, 2)
            self.grn_form_layout.setColumnStretch(2, 0)
            self.grn_form_layout.setColumnStretch(3, 2)
        else:
            self.lbl_grn_ref.setContentsMargins(0, 0, 6, 0)
            self.lbl_open_po.setContentsMargins(0, 0, 6, 0)
            for row_idx, (lbl, field) in enumerate(pairs):
                self.grn_form_layout.addWidget(lbl, row_idx, 0)
                self.grn_form_layout.addWidget(field, row_idx, 1)
            self.grn_form_layout.setColumnStretch(0, 0)
            self.grn_form_layout.setColumnStretch(1, 2)
            self.grn_form_layout.setColumnStretch(2, 0)
            self.grn_form_layout.setColumnStretch(3, 0)

    def resizeEvent(self, event) -> None:
        """Reflow GRN header fields cleanly across wide and narrow viewports."""
        super().resizeEvent(event)
        if hasattr(self, "grn_tab"):
            self._relayout_grn_header(self.width())

    def _set_linked_po(self, order_id: int | None, doc_number: str | None = None, *, lock: bool = False) -> None:
        """Update linked Purchase Order state and read-only lock in New GRN (#968)."""
        self.current_purchase_order_id = order_id
        self._grn_po_locked = bool(lock and order_id)
        self._linked_po_doc_number = doc_number if self._grn_po_locked else None

        if hasattr(self, "_grn_po_stack"):
            self._grn_po_stack.setCurrentIndex(1 if self._grn_po_locked else 0)
        if hasattr(self, "lbl_linked_po_value"):
            self.lbl_linked_po_value.setText(self._linked_po_doc_number or "")
        if hasattr(self, "open_po_combo"):
            self.open_po_combo.setEnabled(not self._grn_po_locked and not self._grn_busy)
        if hasattr(self, "btn_load_po"):
            self.btn_load_po.setEnabled(not self._grn_po_locked and not self._grn_busy)
        if hasattr(self, "supplier_combo"):
            self.supplier_combo.setEnabled(not self._grn_po_locked and not self._grn_busy)
            self.supplier_combo.setToolTip(_t("purchase.grn_po_supplier_locked") if self._grn_po_locked else "")
        if hasattr(self, "lbl_grn_form_title"):
            if self._linked_po_doc_number:
                self.lbl_grn_form_title.setText(
                    _t("purchase.grn_form_title_from_po", doc_number=self._linked_po_doc_number)
                )
            else:
                self.lbl_grn_form_title.setText(_t("purchase.grn_form_title"))

    def _unlink_purchase_order(self) -> None:
        """Unlock the linked PO and restore manual open-PO selection."""
        if self._grn_busy:
            return
        self._set_linked_po(None, None, lock=False)
        if hasattr(self, "open_po_combo") and self.open_po_combo.count() > 0:
            self.open_po_combo.setCurrentIndex(0)

    def setup_history_tab(self) -> None:
        """Setup the GRN History tab with filters and table."""
        layout = QVBoxLayout(self.history_tab)

        self.grn_history_header = PageHeader(Icons.PURCHASE)
        layout.addWidget(self.grn_history_header)

        # Filters bar (FlowLayout prevents wide minWidth from blocking <820px GRN reflow)
        filter_layout = FlowLayout(spacing=BAR_ITEM_SPACING)
        filter_layout.setContentsMargins(0, BAR_MARGIN_V, 0, BAR_MARGIN_V)
        self._history_filter_layout = filter_layout

        self.lbl_hist_supplier = QLabel()
        filter_layout.addWidget(self.lbl_hist_supplier)
        self.history_supplier_combo = QComboBox()
        self.history_supplier_combo.setEditable(True)
        self.history_supplier_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.history_supplier_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.history_supplier_combo.setMinimumWidth(160)
        filter_layout.addWidget(self.history_supplier_combo)

        self.lbl_hist_status = QLabel()
        filter_layout.addWidget(self.lbl_hist_status)
        self.history_status_combo = QComboBox()
        self.history_status_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.history_status_combo.setMinimumWidth(130)
        filter_layout.addWidget(self.history_status_combo)

        self.lbl_hist_from = QLabel()
        filter_layout.addWidget(self.lbl_hist_from)
        self.history_date_from = QDateEdit()
        self.history_date_from.setCalendarPopup(True)
        self.history_date_from.setDate(QDate.currentDate().addMonths(-3))
        filter_layout.addWidget(self.history_date_from)

        self.lbl_hist_to = QLabel()
        filter_layout.addWidget(self.lbl_hist_to)
        self.history_date_to = QDateEdit()
        self.history_date_to.setCalendarPopup(True)
        self.history_date_to.setDate(QDate.currentDate())
        filter_layout.addWidget(self.history_date_to)

        self.btn_refresh_history = QPushButton()
        self.btn_refresh_history.setProperty("class", "secondary")
        self.btn_refresh_history.clicked.connect(self.refresh_history)
        filter_layout.addWidget(self.btn_refresh_history)

        self.btn_new_grn = QPushButton()
        self.btn_new_grn.setObjectName("BtnNewGrn")
        self.btn_new_grn.setProperty("class", "primary")
        self.btn_new_grn.clicked.connect(self.show_new_grn_form)
        self.grn_history_header.add_action(self.btn_new_grn)

        layout.addLayout(filter_layout)

        # Table
        self.history_model = PurchaseHistoryModel()
        self.history_table = QTableView()
        self.history_table.setModel(self.history_model)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setAlternatingRowColors(True)
        self.history_table.verticalHeader().setVisible(False)
        configure_table_columns(
            self.history_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.Stretch,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
                6: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.history_table.setItemDelegateForColumn(6, StatusPillDelegate(self.history_table))
        self.history_table.doubleClicked.connect(self.on_history_double_click)
        layout.addWidget(self.history_table, 1)

        # QTableView + model has no built-in empty-row mechanism the way
        # a plain QTableWidget does, so this mirrors sales_view.py's
        # empty_cart_label: an overlay positioned over the viewport,
        # shown/hidden by refresh_history() based on whether there are
        # any rows.
        self.empty_history_label = EmptyStateWidget(Icons.PURCHASE, self.history_table.viewport())
        self.empty_history_label.setVisible(False)

    def retranslate_ui(self) -> None:
        """Update all translatable strings."""
        # Tabs (D17: Suppliers | Purchase Orders | Goods Received | Payables)
        self.tabs.setTabText(self.TAB_SUPPLIERS, _t("purchase.tab_suppliers"))
        self.tabs.setTabText(self.TAB_PURCHASE_ORDERS, _t("purchase.tab_purchase_orders"))
        self.tabs.setTabText(self.TAB_GOODS_RECEIVED, _t("purchase.tab_goods_received"))
        self.tabs.setTabText(self.TAB_PAYABLES, _t("purchase.tab_payables"))
        self.empty_history_label.set_title(_t("purchase.grn_history_empty_state"))
        self.empty_history_label.set_subtitle(_t("purchase.empty_history_subtitle"))
        self.empty_supplier_label.set_title(_t("purchase.empty_suppliers_title"))
        self.empty_supplier_label.set_subtitle(_t("purchase.empty_suppliers_subtitle"))
        self.empty_grn_label.set_title(_t("purchase.empty_grn_items_title"))
        self.empty_grn_label.set_subtitle(_t("purchase.empty_grn_items_subtitle"))

        # Purchase Orders tab
        if hasattr(self, "po_header"):
            self.po_read_only_banner.retranslate_ui()
            self.po_header.set_title(_t("purchase.po_title"))
            self.po_header.set_subtitle(_t("purchase.po_subtitle"))
            self.btn_new_po.setText(_t("purchase.po_btn_new"))
            self.btn_po_view.setText(_t("purchase.po_btn_view"))
            self.btn_po_edit.setText(_t("purchase.po_btn_edit"))
            self.btn_po_mark_ordered.setText(_t("purchase.po_btn_mark_ordered"))
            self.btn_po_receive.setText(_t("purchase.po_btn_receive"))
            self.btn_po_print_pdf.setText(_t("purchase.po_btn_print_pdf"))
            self.btn_po_cancel.setText(_t("purchase.po_btn_cancel"))
            self.btn_refresh_po.setText(_t("purchase.btn_refresh"))
            self.empty_po_label.set_title(_t("purchase.po_empty_title"))
            self.empty_po_label.set_subtitle(_t("purchase.po_empty_subtitle"))
            self.po_model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, self.po_model.columnCount() - 1)
            self.po_model.layoutChanged.emit()
            self._update_po_read_only_state()

        # Supplier tab
        if hasattr(self, "suppliers_header"):
            self.suppliers_header.set_title(_t("purchase.tab_suppliers"))
            self.suppliers_header.set_subtitle(_t("purchase.suppliers_subtitle"))
        if hasattr(self, "supplier_search_input"):
            self.supplier_search_input.setPlaceholderText(_t("purchase.search_suppliers_list_placeholder"))
        if hasattr(self, "supplier_read_only_banner"):
            self.supplier_read_only_banner.retranslate_ui()
        self._update_supplier_read_only_state()
        self.btn_add_supplier.setText(_t("purchase.btn_add_supplier"))
        self.btn_edit_supplier.setText(_t("purchase.btn_edit_supplier"))
        self.btn_deactivate_supplier.setText(_t("purchase.btn_deactivate_supplier"))
        self.btn_refresh_suppliers.setText(_t("purchase.btn_refresh"))

        # GRN tab
        self.btn_grn_back.setText(_t("purchase.btn_grn_back"))
        if hasattr(self, "lbl_grn_form_title"):
            if getattr(self, "_linked_po_doc_number", None):
                self.lbl_grn_form_title.setText(
                    _t("purchase.grn_form_title_from_po", doc_number=self._linked_po_doc_number)
                )
            else:
                self.lbl_grn_form_title.setText(_t("purchase.grn_form_title"))
        if hasattr(self, "btn_unlink_po"):
            self.btn_unlink_po.setText(_t("purchase.btn_unlink_po"))
        if hasattr(self, "lbl_linked_po_value"):
            self.lbl_linked_po_value.setPlaceholderText(_t("purchase.select_open_order"))
        if hasattr(self, "btn_grn_dup_open"):
            self.btn_grn_dup_open.setText(_t("purchase.dup_open_existing"))
            if self.grn_duplicate_banner.isVisible() and self._dup_matches:
                self.lbl_grn_dup_warning.setText(
                    _t(
                        "purchase.dup_banner_msg",
                        ref=self.invoice_input.text().strip(),
                        count=len(self._dup_matches),
                    )
                )
        self.lbl_grn_supplier.setText(_t("purchase.form_supplier"))
        self.invoice_input.setPlaceholderText(_t("purchase.invoice_placeholder"))
        self.lbl_grn_ref.setText(_t("purchase.form_ref"))
        self.lbl_grn_date.setText(_t("purchase.form_date"))
        self.lbl_open_po.setText(_t("purchase.open_po_label"))
        self.btn_load_po.setText(_t("purchase.btn_load_po"))
        self.refresh_open_orders()
        self.lbl_add_product.setText(_t("purchase.form_add_product"))
        self.lbl_grn_input_vat.setText(_t("purchase.grn_input_vat_label"))
        self.input_vat_field.setToolTip(_t("purchase.input_vat_tooltip"))
        self.product_search.setPlaceholderText(_t("purchase.product_search_placeholder"))
        self.btn_remove_line.setText(_t("purchase.remove_line"))
        self.btn_remove_line.setToolTip(_t("purchase.remove_line"))
        self._apply_grn_headers_and_layout()
        self.btn_commit.setText(_t("purchase.btn_commit_stock"))
        if hasattr(self, "btn_grn_cancel"):
            self.btn_grn_cancel.setText(_t("common.cancel"))
        self.update_total()

        # History tab
        if hasattr(self, "grn_history_header"):
            self.grn_history_header.set_title(_t("purchase.tab_goods_received"))
            self.grn_history_header.set_subtitle(_t("purchase.grn_history_subtitle"))
        self.lbl_hist_supplier.setText(_t("purchase.form_supplier"))
        self.lbl_hist_status.setText(_t("purchase.history_status_label"))
        self.lbl_hist_from.setText(_t("purchase.from"))
        self.lbl_hist_to.setText(_t("purchase.to"))
        self.btn_refresh_history.setText(_t("purchase.btn_refresh"))
        self.btn_new_grn.setText(_t("purchase.btn_new_grn"))

        # Repopulate status combo with translations
        current_status = self.history_status_combo.currentData()
        self.history_status_combo.clear()
        self.history_status_combo.addItem(_t("purchase.all_statuses"), None)
        self.history_status_combo.addItem(_t("purchase.status_completed"), "COMPLETED")
        self.history_status_combo.addItem(_t("purchase.status_draft"), "DRAFT")
        self.history_status_combo.addItem(_t("purchase.status_void"), "VOID")
        if current_status:
            for i in range(self.history_status_combo.count()):
                if self.history_status_combo.itemData(i) == current_status:
                    self.history_status_combo.setCurrentIndex(i)
                    break

        # Payables tab
        self.payables_header.set_title(_t("purchase.payables_title"))
        self.payables_header.set_subtitle(_t("purchase.payables_subtitle"))
        self.payable_search.setPlaceholderText(_t("purchase.payable_search_placeholder"))
        self.lbl_payable_list_loading.setText(_t("purchase.payables_loading"))
        self.btn_payable_list_retry.setText(_t("purchase.payables_retry"))
        self.payable_detail_header.set_back_text(_t("purchase.payables_back"))
        self.lbl_payable_detail_loading.setText(_t("purchase.payable_detail_loading"))
        self.btn_payable_detail_retry.setText(_t("purchase.payables_retry"))
        self.btn_open_payable_supplier.setText(_t("purchase.btn_open_payable_supplier"))
        self.btn_make_payment.setText(_t("purchase.btn_make_payment"))
        self.btn_adjust_payable.setText(_t("purchase.btn_adjust_balance"))
        self.lbl_pay_from.setText(_t("purchase.from"))
        self.lbl_pay_to.setText(_t("purchase.to"))
        self.btn_pay_all.setText(_t("purchase.all"))
        self.btn_payable_range_hint_show_all.setText(_t("purchase.all"))
        if self._payable_suppliers_loaded:
            self._apply_payable_supplier_filter()
        if self.selected_payable_supplier is not None:
            self._update_payable_header(
                self.selected_payable_supplier,
                summary=self._payable_summary if self._payable_summary is not None else _MISSING,
            )
            self._populate_payable_ledger(self._payable_entries, summary=self._payable_summary)
        else:
            self.payable_detail_header.update_metric("payable", "---", label=_t("purchase.payable_metric_label"))
            self.payable_detail_header.update_metric("overdue", "---", label=_t("purchase.overdue_metric_label"))
            self.payable_detail_header.update_metric(
                "last_payment", "---", label=_t("purchase.last_payment_metric_label")
            )

        # Payable table headers
        self.payable_supplier_table.setHorizontalHeaderLabels(
            [
                _t("purchase.supplier_header_id"),
                _t("purchase.payable_header_supplier"),
                _t("purchase.supplier_header_phone"),
                _t("purchase.payable_header_payable"),
                _t("purchase.payable_header_terms"),
            ]
        )
        align_numeric_headers(self.payable_supplier_table, [3])
        self.payable_ledger_table.setHorizontalHeaderLabels(
            [
                _t("purchase.ledger_header_date"),
                _t("purchase.ledger_header_type"),
                _t("purchase.ledger_header_doc"),
                _t("purchase.ledger_header_debit"),
                _t("purchase.ledger_header_credit"),
                _t("purchase.ledger_header_balance"),
            ]
        )
        align_numeric_headers(self.payable_ledger_table, [3, 4, 5])
        self._refresh_flow_layouts()

    def _refresh_flow_layouts(self) -> None:
        """Recompute FlowLayout toolbars and grouped GRN footer sizes after text or language updates."""
        for group_name in ("_grn_totals_group", "_grn_actions_group"):
            group = getattr(self, group_name, None)
            if group is not None:
                if group.layout() is not None:
                    group.layout().invalidate()
                    group.layout().activate()
                group.updateGeometry()
                group.adjustSize()
        for layout_name in (
            "_supplier_toolbar",
            "_po_action_bar",
            "_grn_footer_layout",
            "_history_filter_layout",
            "_payable_filter_layout",
        ):
            flow = getattr(self, layout_name, None)
            if flow is not None:
                flow.invalidate()
                flow.activate()

    def refresh_history(self) -> None:
        """Refresh the GRN history table asynchronously with current filters."""
        supplier_id = self.history_supplier_combo.currentData()
        status = self.history_status_combo.currentData()

        qd_from = self.history_date_from.date().toPyDate()
        qd_to = self.history_date_to.date().toPyDate()
        date_from, date_to = range_for(qd_from, qd_to)

        self._history_gen += 1
        gen = self._history_gen
        worker = PurchaseHistoryLoadWorker(
            gen,
            status=status,
            supplier_id=supplier_id,
            date_from=date_from,
            date_to=date_to,
        )
        worker.finished_result.connect(self._on_history_loaded)
        start_background_job(worker)

    def _on_history_loaded(self, generation: int, purchases: object, error_message: str) -> None:
        """Apply latest GRN history query result, ignoring stale responses."""
        if self._is_destroyed or generation != self._history_gen:
            return
        if error_message or purchases is None:
            logger.warning("Failed to refresh purchase history: %s", error_message)
            return

        purchases_list = list(purchases)
        self.history_model = PurchaseHistoryModel(purchases_list)
        self.history_table.setModel(self.history_model)
        self.empty_history_label.setVisible(not purchases_list)
        if not purchases_list:
            self._position_empty_history_label()

    def _position_empty_history_label(self) -> None:
        """Center the empty-history hint over the table's row area (its viewport)."""
        viewport = self.history_table.viewport()
        self.empty_history_label.resize(viewport.size())

    def on_history_double_click(self, index) -> None:
        """Open GRN detail dialog on double-click."""
        purchase = self.history_model.get_purchase(index.row())
        if purchase:
            dialog = GRNDetailDialog(purchase.id, self)
            dialog.exec()

    def _show_supplier_context_menu(self, position) -> None:
        """Show right-click actions for the supplier row under the cursor (#963, #1050)."""
        index = self.supplier_table.indexAt(position)
        if not index.isValid():
            return
        self.supplier_table.selectRow(index.row())
        if self._selected_supplier() is None:
            return
        is_ro = catalog_is_read_only() or (
            hasattr(self, "supplier_read_only_banner") and not self.supplier_read_only_banner.isHidden()
        )
        menu = build_menu(
            [
                MenuAction(
                    label=_t("purchase.btn_edit_supplier"),
                    icon=Icons.EDIT,
                    enabled=not is_ro,
                    callback=self.edit_supplier,
                ),
                MenuAction(
                    label=_t("purchase.btn_deactivate_supplier"),
                    icon=Icons.DELETE,
                    danger=True,
                    enabled=not is_ro,
                    callback=self.deactivate_supplier,
                ),
            ],
            parent=self,
        )
        menu.exec(self.supplier_table.viewport().mapToGlobal(position))

    def _apply_supplier_filter(self) -> None:
        """Filter loaded suppliers in-memory without querying the database (#963)."""
        query = self.supplier_search_input.text().strip().lower() if hasattr(self, "supplier_search_input") else ""
        if not query:
            self._filtered_suppliers = list(self.suppliers)
        else:
            self._filtered_suppliers = [
                s
                for s in self.suppliers
                if query in (s.company_name or "").lower()
                or query in (s.contact_person or "").lower()
                or query in (s.phone or "").lower()
                or query in (s.tax_number or "").lower()
            ]
        self.supplier_table.setModel(SupplierTableModel(self._filtered_suppliers))
        self.supplier_table.setColumnHidden(0, True)  # internal id; reset by every setModel
        sel_model = self.supplier_table.selectionModel()
        if sel_model is not None:
            sel_model.selectionChanged.connect(self._update_supplier_action_state)
        if hasattr(self, "empty_supplier_label"):
            is_empty = not self._filtered_suppliers
            self.empty_supplier_label.setVisible(is_empty)
            if is_empty:
                self.empty_supplier_label.resize(self.supplier_table.viewport().size())
        self._update_supplier_action_state()

    def refresh_suppliers(self):
        """Reload suppliers asynchronously and refresh tables, combos, and cached payables."""
        self._suppliers_gen += 1
        gen = self._suppliers_gen
        worker = PurchaseSuppliersLoadWorker(gen)
        worker.finished_result.connect(self._on_suppliers_loaded)
        start_background_job(worker)

    def _on_suppliers_loaded(self, generation: int, suppliers: object, error_message: str) -> None:
        """Apply loaded suppliers to all Purchasing tabs, ignoring stale results."""
        if self._is_destroyed or generation != self._suppliers_gen:
            return
        if error_message or suppliers is None:
            logger.warning("Failed to load suppliers: %s", error_message)
            return

        self.suppliers = list(suppliers)
        self._apply_supplier_filter()
        names = [s.company_name for s in self.suppliers]

        # Update GRN Combo
        self.supplier_combo.clear()
        for s in self.suppliers:
            self.supplier_combo.addItem(s.company_name, s.id)
        self.supplier_combo.lineEdit().setPlaceholderText(_t("purchase.search_supplier_placeholder"))
        supplier_completer = QCompleter(names, self)
        supplier_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        supplier_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.supplier_combo.setCompleter(supplier_completer)

        # Update History Combo
        if hasattr(self, "history_supplier_combo"):
            current_data = self.history_supplier_combo.currentData()
            self.history_supplier_combo.clear()
            self.history_supplier_combo.addItem(_t("purchase.all_suppliers"), None)
            for s in self.suppliers:
                self.history_supplier_combo.addItem(s.company_name, s.id)
            self.history_supplier_combo.lineEdit().setPlaceholderText(_t("purchase.search_supplier_placeholder"))
            history_completer = QCompleter([_t("purchase.all_suppliers"), *names], self)
            history_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            history_completer.setFilterMode(Qt.MatchFlag.MatchContains)
            self.history_supplier_combo.setCompleter(history_completer)
            # Restore selection
            if current_data:
                for i in range(self.history_supplier_combo.count()):
                    if self.history_supplier_combo.itemData(i) == current_data:
                        self.history_supplier_combo.setCurrentIndex(i)
                        break

        # Sync Purchase Orders supplier filter combo without firing spurious reloads
        if hasattr(self, "po_supplier_combo") and hasattr(self, "po_filter_bar"):
            sup_choice = next((c for c in self.po_filter_bar._choices if c.key == "supplier"), None)
            if sup_choice is not None:
                sup_choice.items = [("purchase.all_suppliers", None), *((s.company_name, s.id) for s in self.suppliers)]
            current_po_sup = self.po_supplier_combo.currentData()
            self.po_supplier_combo.blockSignals(True)
            try:
                self.po_supplier_combo.clear()
                self.po_supplier_combo.addItem(_t("purchase.all_suppliers"), None)
                for s in self.suppliers:
                    self.po_supplier_combo.addItem(s.company_name, s.id)
                if current_po_sup is not None:
                    idx = self.po_supplier_combo.findData(current_po_sup)
                    if idx >= 0:
                        self.po_supplier_combo.setCurrentIndex(idx)
            finally:
                self.po_supplier_combo.blockSignals(False)

        # Reuse loaded suppliers for Payables Tab (avoids redundant DB query)
        if hasattr(self, "payable_supplier_table"):
            self._payable_suppliers_cache = list(self.suppliers)
            self._payable_suppliers_loaded = True
            self._apply_payable_supplier_filter()

    def add_supplier(self):
        """Open the Add Supplier dialog and persist the new supplier on accept."""
        if catalog_is_read_only():
            return
        approver = check_permission_with_override(Permissions.SUPPLIERS_MANAGE, self)
        if not approver:
            return
        dialog = SupplierDialog(self)
        if dialog.exec():
            data = dialog.get_data()
            try:
                SupplierService.create_supplier(**data, acting_user_id=approver.id)
            except ValueError as e:
                logger.warning("Failed to create supplier: %s", e)
                QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
                return
            self.refresh_suppliers()

    def _selected_supplier(self):
        """Return the Supplier for the currently selected supplier_table row, or None."""
        sel_model = self.supplier_table.selectionModel()
        if sel_model is not None:
            selected_rows = sel_model.selectedRows()
            if selected_rows:
                row = selected_rows[0].row()
                if 0 <= row < len(self._filtered_suppliers):
                    return self._filtered_suppliers[row]
            current = self.supplier_table.currentIndex()
            if current.isValid() and sel_model.isSelected(current):
                row = current.row()
                if 0 <= row < len(self._filtered_suppliers):
                    return self._filtered_suppliers[row]
            return None
        row = self.supplier_table.currentIndex().row()
        if row < 0 or row >= len(self._filtered_suppliers):
            return None
        return self._filtered_suppliers[row]

    def edit_supplier(self):
        """Open the Edit Supplier dialog for the selected row and persist changes on accept (#523)."""
        if catalog_is_read_only():
            return
        approver = check_permission_with_override(Permissions.SUPPLIERS_MANAGE, self)
        if not approver:
            return
        supplier = self._selected_supplier()
        if not supplier:
            return

        dialog = SupplierDialog(self, supplier=supplier)
        if dialog.exec():
            data = dialog.get_data()
            try:
                SupplierService.update_supplier(supplier.id, **data, acting_user_id=approver.id)
            except ValueError as e:
                logger.warning("Failed to update supplier %s: %s", supplier.id, e)
                QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
                return
            self.refresh_suppliers()

    def deactivate_supplier(self):
        """Deactivate the selected supplier after confirmation (#523).

        A soft delete via the same is_active flag Product/Customer/User
        already use -- SupplierService.update_supplier already supports it,
        this was purely an unwired UI gap.
        """
        if catalog_is_read_only():
            return
        approver = check_permission_with_override(Permissions.SUPPLIERS_MANAGE, self)
        if not approver:
            return
        supplier = self._selected_supplier()
        if not supplier:
            return

        reply = QMessageBox.question(
            self,
            _t("purchase.confirm_deactivate_title"),
            _t("purchase.confirm_deactivate_message", company=supplier.company_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            SupplierService.update_supplier(supplier.id, is_active=False, acting_user_id=approver.id)
            self.refresh_suppliers()

    def load_products_for_completer(self):
        """Load active products off the UI thread for the GRN Add Product completer."""
        self._products_gen += 1
        gen = self._products_gen
        worker = PurchaseProductsLoadWorker(gen)
        worker.finished_result.connect(self._on_products_loaded)
        start_background_job(worker)

    def _on_products_loaded(self, generation: int, products: object, error_message: str) -> None:
        """Apply loaded product list to completer cache, ignoring stale responses."""
        if self._is_destroyed or generation != self._products_gen:
            return
        if error_message or products is None:
            logger.warning("Failed to load products for GRN completer: %s", error_message)
            return

        names = []
        self._all_products = list(products)
        self.products_cache = {}
        for p in products:
            key = f"{p.name_en} [{p.barcode}]"
            names.append(key)
            self.products_cache[key] = p
            self.products_cache[p.barcode] = p

        self.completer.setModel(QStringListModel(names))

    def add_product_to_grid(self):
        """Look up the searched product and add it as a new GRN line item."""
        query = self.product_search.text().strip()
        if not query:
            return

        product = self.products_cache.get(query)
        if not product:
            QMessageBox.warning(self, _t("purchase.not_found_title"), _t("purchase.product_not_found"))
            return

        # Fetch fresh product to avoid stale cached attributes
        fresh_product = InventoryService().get_product(product.id)
        if fresh_product:
            product = fresh_product
            self.products_cache[query] = product

        # Add to grid
        qty = Decimal("1.000")
        base_cost = product.cost if getattr(product, "cost", None) is not None else Decimal("0.00")
        if getattr(self, "_is_unit_conv", False) and _product_has_conversion(product):
            factor = _get_product_purchase_factor(product)
            cost = round_money(base_cost * factor)
        else:
            cost = base_cost  # Default to current cost

        self._add_grn_row(product, qty, cost)
        self.product_search.clear()
        self.update_total()

    def _add_grn_row(self, product, qty: Decimal, cost: Decimal, mode: str = "AUTO") -> None:
        """Append one line item to the GRN grid and the underlying grn_items list (#937, #926)."""
        is_conv = getattr(self, "_is_unit_conv", False)
        is_batch = getattr(self, "_is_batches", False)
        has_prod_conv = is_conv and _product_has_conversion(product)

        resolved_mode = mode
        if resolved_mode == "AUTO":
            resolved_mode = "PURCHASE" if has_prod_conv else "BASE"

        default_mrp = getattr(product, "price", Decimal("0.00")) or Decimal("0.00")
        self.grn_items.append(
            {
                "product": product,
                "qty": qty,
                "cost": cost,
                "mode": resolved_mode,
                "expected_base_unit_id": getattr(product, "unit_id", None) if product else None,
                "purchase_unit_id": getattr(product, "purchase_unit_id", None) if product else None,
                "purchase_factor": _get_product_purchase_factor(product) if product else Decimal("1.000"),
                "expected_unit_conversion_on": is_conv,
                "batch_no": None,
                "expiry_date": None,
                "mrp": default_mrp,
            }
        )

        row = self.grn_model.rowCount()
        self.grn_model.insertRow(row)

        id_item = QStandardItem(str(getattr(product, "id", "")))
        id_item.setFlags(id_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.grn_model.setItem(row, 0, id_item)

        name_str = str(getattr(product, "name_en", "") or "")
        name_item = QStandardItem(name_str)
        name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.grn_model.setItem(row, 1, name_item)

        batch_no_item = QStandardItem("")
        expiry_item = QStandardItem("")
        mrp_item = QStandardItem(str(default_mrp))
        mrp_item.setTextAlignment(NUMERIC_ALIGNMENT)

        if is_conv:
            if resolved_mode == "PURCHASE":
                factor = _get_product_purchase_factor(product)
                p_unit_name = _get_product_purchase_unit_name(product)
                b_unit_name = _get_product_base_unit_name(product)
                base_qty = round_quantity(qty * factor)
            else:
                factor = Decimal("1.000")
                p_unit_name = _get_product_base_unit_name(product) or "-"
                b_unit_name = _get_product_base_unit_name(product)
                base_qty = round_quantity(qty)

            # col 2: purchase/entered qty (editable)
            qty_item = QStandardItem(str(qty))
            qty_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.grn_model.setItem(row, 2, qty_item)

            # col 3: unit name (read-only)
            p_unit_item = QStandardItem(p_unit_name)
            p_unit_item.setFlags(p_unit_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.grn_model.setItem(row, 3, p_unit_item)

            # col 4: base qty (read-only)
            base_str = f"{base_qty:g} {b_unit_name}".strip()
            base_item = QStandardItem(base_str)
            base_item.setFlags(base_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            base_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.grn_model.setItem(row, 4, base_item)

            # col 5: unit cost (editable)
            cost_item = QStandardItem(str(cost))
            cost_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.grn_model.setItem(row, 5, cost_item)

            # total (read-only)
            tot = round_money(qty * cost)
            tot_item = QStandardItem(format(tot, ".2f"))
            tot_item.setFlags(tot_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            tot_item.setTextAlignment(NUMERIC_ALIGNMENT)

            if is_batch:
                self.grn_model.setItem(row, 6, batch_no_item)
                self.grn_model.setItem(row, 7, expiry_item)
                self.grn_model.setItem(row, 8, mrp_item)
                self.grn_model.setItem(row, 9, tot_item)
            else:
                self.grn_model.setItem(row, 6, tot_item)
        else:
            qty_item = QStandardItem(str(qty))
            qty_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.grn_model.setItem(row, 2, qty_item)

            cost_item = QStandardItem(str(cost))
            cost_item.setTextAlignment(NUMERIC_ALIGNMENT)
            self.grn_model.setItem(row, 3, cost_item)

            tot = round_money(qty * cost)
            tot_item = QStandardItem(format(tot, ".2f"))
            tot_item.setFlags(tot_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            tot_item.setTextAlignment(NUMERIC_ALIGNMENT)

            if is_batch:
                self.grn_model.setItem(row, 4, batch_no_item)
                self.grn_model.setItem(row, 5, expiry_item)
                self.grn_model.setItem(row, 6, mrp_item)
                self.grn_model.setItem(row, 7, tot_item)
            else:
                self.grn_model.setItem(row, 4, tot_item)

    def _on_grn_item_changed(self, item: QStandardItem) -> None:
        """Recalculate line total and capture batch attributes when cells are edited (#902, #937, #926)."""
        col = item.column()
        row = item.row()
        is_conv = getattr(self, "_is_unit_conv", False)
        is_batch = getattr(self, "_is_batches", False)

        qty_col = 2
        cost_col = 5 if is_conv else 3
        if is_conv and is_batch:
            batch_col, expiry_col, mrp_col, tot_col = 6, 7, 8, 9
        elif is_conv and not is_batch:
            batch_col, expiry_col, mrp_col, tot_col = -1, -1, -1, 6
        elif not is_conv and is_batch:
            batch_col, expiry_col, mrp_col, tot_col = 4, 5, 6, 7
        else:
            batch_col, expiry_col, mrp_col, tot_col = -1, -1, -1, 4

        if row < len(self.grn_items):
            if col == batch_col:
                self.grn_items[row]["batch_no"] = item.text().strip() or None
            elif col == expiry_col:
                self.grn_items[row]["expiry_date"] = item.text().strip() or None
            elif col == mrp_col:
                val = item.text().strip()
                try:
                    self.grn_items[row]["mrp"] = Decimal(val) if val else None
                except (InvalidOperation, ValueError):
                    pass

        if col in (qty_col, cost_col):
            try:
                qty_item = self.grn_model.item(row, qty_col)
                cost_item = self.grn_model.item(row, cost_col)
                if qty_item and cost_item:
                    qty = Decimal(qty_item.text().strip() or "0")
                    cost = Decimal(cost_item.text().strip() or "0")
                    tot_item = self.grn_model.item(row, tot_col)
                    product = self.grn_items[row]["product"] if row < len(self.grn_items) else None
                    item_mode = self.grn_items[row].get("mode", "AUTO") if row < len(self.grn_items) else "AUTO"

                    self.grn_model.blockSignals(True)
                    try:
                        if tot_item:
                            tot_item.setText(format(round_money(qty * cost), ".2f"))
                        if is_conv and product:
                            if item_mode == "PURCHASE":
                                factor = _get_product_purchase_factor(product)
                            else:
                                factor = Decimal("1.000")
                            b_unit_name = _get_product_base_unit_name(product)
                            base_qty = round_quantity(qty * factor)
                            base_item = self.grn_model.item(row, 4)
                            if base_item:
                                base_item.setText(f"{base_qty:g} {b_unit_name}".strip())
                    finally:
                        self.grn_model.blockSignals(False)
            except (InvalidOperation, ValueError):
                pass
            self.update_total()

    def remove_selected_grn_row(self) -> None:
        """Remove the selected row(s) from the GRN table (#902)."""
        selection_model = self.grn_table.selectionModel()
        selected_rows = selection_model.selectedRows() if selection_model else []
        if not selected_rows:
            curr = self.grn_table.currentIndex()
            if curr.isValid() and curr.row() >= 0:
                row = curr.row()
                self.grn_model.removeRow(row)
                if row < len(self.grn_items):
                    self.grn_items.pop(row)
                self.update_total()
            return

        for idx in sorted(selected_rows, key=lambda i: i.row(), reverse=True):
            r = idx.row()
            self.grn_model.removeRow(r)
            if r < len(self.grn_items):
                self.grn_items.pop(r)
        self.update_total()

    def update_total(self):
        """Recalculate and display running subtotal and total cost from the model (#902, #937, #968)."""
        subtotal = Decimal("0.00")
        is_conv = getattr(self, "_is_unit_conv", False)
        cost_col = 5 if is_conv else 3
        for i in range(self.grn_model.rowCount()):
            try:
                qty_item = self.grn_model.item(i, 2)
                cost_item = self.grn_model.item(i, cost_col)
                if qty_item and cost_item:
                    qty = Decimal(qty_item.text().strip() or "0")
                    cost = Decimal(cost_item.text().strip() or "0")
                    subtotal += round_money(qty * cost)
            except (InvalidOperation, ValueError, AttributeError):
                pass
        vat_val = Decimal("0.00")
        if hasattr(self, "input_vat_field"):
            vat_text = self.input_vat_field.text().strip()
            if vat_text:
                try:
                    parsed_vat = Decimal(vat_text)
                    if parsed_vat >= Decimal("0.00"):
                        vat_val = round_money(parsed_vat)
                except InvalidOperation:
                    pass
        grand_total = round_money(subtotal + vat_val)
        if hasattr(self, "grn_subtotal_label"):
            self.grn_subtotal_label.setText(f"{_t('purchase.grn_subtotal_label')}: {subtotal:.2f}")
        if hasattr(self, "total_label"):
            self.total_label.setText(f"{_t('purchase.total_cost_label')}: {grand_total:.2f}")
        self._refresh_flow_layouts()

    def show_goods_received_list(self) -> None:
        """Show Page 0 (GRN History list) inside the Goods Received tab (#967)."""
        self.tabs.setCurrentWidget(self.goods_received_tab)
        self.goods_received_stack.setCurrentWidget(self.history_tab)
        self.refresh_history()

    def _schedule_duplicate_invoice_lookup(self, *_args: Any) -> None:
        """Debounce background lookup for existing completed GRNs matching (supplier, invoice)."""
        if self._is_destroyed:
            return
        self._dup_check_gen += 1
        self._dup_matches = []
        self._dup_matches_key = None
        if hasattr(self, "grn_duplicate_banner") and not sip.isdeleted(self.grn_duplicate_banner):
            self.grn_duplicate_banner.setVisible(False)
        supplier_id = self.supplier_combo.currentData() if hasattr(self, "supplier_combo") else None
        key = invoice_key(self.invoice_input.text()) if hasattr(self, "invoice_input") else ""
        if not supplier_id or not key:
            self._dup_check_timer.stop()
            return
        self._dup_check_timer.start()

    def _start_duplicate_invoice_lookup(self) -> None:
        """Launch off-UI-thread duplicate invoice check for the current supplier and reference."""
        if self._is_destroyed or not hasattr(self, "supplier_combo") or not hasattr(self, "invoice_input"):
            return
        supplier_id = self.supplier_combo.currentData()
        ref = self.invoice_input.text()
        if not supplier_id or not invoice_key(ref):
            return
        gen = self._dup_check_gen
        worker = PurchaseDuplicateInvoiceCheckWorker(gen, int(supplier_id), ref)
        worker.finished_result.connect(self._on_duplicate_check_finished)
        start_background_job(worker)

    def _on_duplicate_check_finished(
        self,
        generation: int,
        supplier_id: int,
        key: str,
        matches: object,
        error_message: str,
    ) -> None:
        """Show inline duplicate warning only if the response still matches current input."""
        if self._is_destroyed or generation != self._dup_check_gen:
            return
        current_supplier_id = self.supplier_combo.currentData()
        current_key = invoice_key(self.invoice_input.text())
        if current_supplier_id != supplier_id or current_key != key:
            return
        if error_message:
            logger.warning("Duplicate invoice lookup failed: %s", error_message)
            return
        match_list = list(matches) if isinstance(matches, (list, tuple)) else []
        self._dup_matches = match_list
        self._dup_matches_key = (supplier_id, key) if match_list else None
        if match_list:
            self.lbl_grn_dup_warning.setText(
                _t("purchase.dup_banner_msg", ref=self.invoice_input.text().strip(), count=len(match_list))
            )
            self.grn_duplicate_banner.setVisible(True)
        else:
            self.grn_duplicate_banner.setVisible(False)

    def _open_first_duplicate_match(self) -> None:
        """Open the first matched GRN in the read-only detail dialog."""
        if not self._dup_matches:
            return
        match_id = self._dup_matches[0].get("id")
        if match_id is None:
            return
        dialog = GRNDetailDialog(int(match_id), self)
        dialog.exec()

    def _reset_grn_form(self) -> None:
        """Clear GRN inputs, rows, submission ID, and linked-PO lock."""
        if hasattr(self, "_dup_check_timer"):
            self._dup_check_timer.stop()
        self._dup_check_gen += 1
        self._dup_matches = []
        self._dup_matches_key = None
        if hasattr(self, "grn_duplicate_banner") and not sip.isdeleted(self.grn_duplicate_banner):
            self.grn_duplicate_banner.setVisible(False)
        self._grn_submission_id = None
        self._grn_review_context = None
        if hasattr(self, "grn_model"):
            self.grn_model.removeRows(0, self.grn_model.rowCount())
        self.grn_items = []
        if hasattr(self, "invoice_input"):
            self.invoice_input.clear()
        if hasattr(self, "date_input"):
            self.date_input.setDate(QDate.currentDate())
        if hasattr(self, "input_vat_field"):
            self.input_vat_field.clear()
        self._set_linked_po(None, None, lock=False)
        self.update_total()

    def show_new_grn_form(self) -> None:
        """Show Page 1 (New GRN intake form) inside the Goods Received tab (#967)."""
        self.tabs.setCurrentWidget(self.goods_received_tab)
        self.goods_received_stack.setCurrentWidget(self.grn_tab)
        self._relayout_grn_header(self.width())
        if not self._grn_po_locked:
            self._set_linked_po(self.current_purchase_order_id, self._linked_po_doc_number, lock=False)

    def cancel_grn(self) -> None:
        """Cancel GRN entry (confirming discard if rows were added) and return to Goods Received (#968)."""
        if self._grn_busy:
            return
        if self.grn_model.rowCount() > 0 or self.invoice_input.text().strip():
            reply = QMessageBox.question(
                self,
                _t("purchase.grn_discard_title"),
                _t("purchase.grn_discard_confirm"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._reset_grn_form()
        self.show_goods_received_list()

    def _selected_purchase_order(self):
        """Return the PurchaseOrder for the selected po_table row, or None."""
        if not hasattr(self, "po_table"):
            return None
        sel_model = self.po_table.selectionModel()
        if sel_model is not None:
            selected_rows = sel_model.selectedRows()
            if selected_rows:
                return self.po_model.get_order(selected_rows[0].row())
            current = self.po_table.currentIndex()
            if current.isValid() and sel_model.isSelected(current):
                return self.po_model.get_order(current.row())
            return None
        current = self.po_table.currentIndex()
        return self.po_model.get_order(current.row()) if current.isValid() else None

    def _update_po_read_only_state(self) -> None:
        if not hasattr(self, "po_read_only_banner"):
            return
        is_ro = self.po_read_only_banner.refresh_visibility()
        tip = _t("catalog.read_only_tooltip") if is_ro else ""
        for btn in (
            self.btn_new_po,
            self.btn_po_edit,
            self.btn_po_mark_ordered,
            self.btn_po_receive,
            self.btn_po_cancel,
        ):
            btn.setToolTip(tip)
        self._update_po_action_state()

    def _set_po_busy(self, busy: bool) -> None:
        self._po_busy = busy
        self._update_po_action_state()

    def _update_po_action_state(self) -> None:
        if not hasattr(self, "po_table"):
            return
        is_ro = catalog_is_read_only() or (
            hasattr(self, "po_read_only_banner") and not self.po_read_only_banner.isHidden()
        )
        busy = self._po_busy
        order = self._selected_purchase_order()
        status = (getattr(order, "status", "") or "").upper() if order is not None else ""

        self.btn_new_po.setEnabled(not is_ro and not busy)
        self.btn_refresh_po.setEnabled(not busy)
        self.btn_po_view.setEnabled(order is not None and not busy)
        self.btn_po_print_pdf.setEnabled(order is not None and not busy)
        self.btn_po_edit.setEnabled(status == "DRAFT" and not is_ro and not busy)
        self.btn_po_mark_ordered.setEnabled(status == "DRAFT" and not is_ro and not busy)
        self.btn_po_receive.setEnabled(status in ("ORDERED", "PARTIALLY_RECEIVED") and not is_ro and not busy)
        self.btn_po_cancel.setEnabled(status in ("DRAFT", "ORDERED", "PARTIALLY_RECEIVED") and not is_ro and not busy)

    def _on_po_filters_changed(self, _state: dict) -> None:
        self.refresh_purchase_orders()

    def refresh_purchase_orders(self) -> None:
        """Load filtered Purchase Orders off the Qt UI thread (#967)."""
        if not hasattr(self, "po_filter_bar"):
            return
        state = self.po_filter_bar.get_state()
        self._po_orders_gen += 1
        gen = self._po_orders_gen
        worker = PurchaseOrdersLoadWorker(
            gen,
            status=state.get("status"),
            supplier_id=state.get("supplier"),
            search=state.get("search"),
        )
        worker.finished_result.connect(self._on_purchase_orders_loaded)
        start_background_job(worker)

    def _on_purchase_orders_loaded(self, generation: int, orders: object, error_message: str) -> None:
        """Apply loaded Purchase Orders to po_table, ignoring stale generations."""
        if self._is_destroyed or generation != self._po_orders_gen:
            return
        if error_message or orders is None:
            logger.warning("Failed to load purchase orders: %s", error_message)
            return

        orders_list = list(orders)
        self.po_model = PurchaseOrdersTableModel(orders_list)
        self.po_table.setModel(self.po_model)
        sel_model = self.po_table.selectionModel()
        if sel_model is not None:
            sel_model.selectionChanged.connect(self._update_po_action_state)
        self.empty_po_label.setVisible(not orders_list)
        if not orders_list:
            self.empty_po_label.resize(self.po_table.viewport().size())
        self._update_po_action_state()

    def _show_po_context_menu(self, position) -> None:
        index = self.po_table.indexAt(position)
        if not index.isValid():
            return
        self.po_table.selectRow(index.row())
        order = self._selected_purchase_order()
        if order is None:
            return
        is_ro = catalog_is_read_only() or (
            hasattr(self, "po_read_only_banner") and not self.po_read_only_banner.isHidden()
        )
        status = (order.status or "").upper()
        menu = build_menu(
            [
                MenuAction(
                    label=_t("purchase.po_btn_view"),
                    icon=Icons.DOCUMENTS,
                    callback=self.view_selected_purchase_order,
                ),
                MenuAction(
                    label=_t("purchase.po_btn_edit"),
                    icon=Icons.EDIT,
                    enabled=status == "DRAFT" and not is_ro,
                    callback=self.edit_selected_purchase_order,
                ),
                MenuAction(
                    label=_t("purchase.po_btn_mark_ordered"),
                    icon=Icons.SUCCESS,
                    enabled=status == "DRAFT" and not is_ro,
                    callback=self.mark_selected_po_ordered,
                ),
                MenuAction(
                    label=_t("purchase.po_btn_receive"),
                    icon=Icons.PURCHASE,
                    enabled=status in ("ORDERED", "PARTIALLY_RECEIVED") and not is_ro,
                    callback=self.receive_selected_po,
                ),
                MenuAction(
                    label=_t("purchase.po_btn_print_pdf"),
                    icon=Icons.PRINT,
                    callback=self.print_selected_po_pdf,
                ),
                MenuAction(
                    label=_t("purchase.po_btn_cancel"),
                    icon=Icons.CANCEL,
                    danger=True,
                    enabled=status in ("DRAFT", "ORDERED", "PARTIALLY_RECEIVED") and not is_ro,
                    callback=self.cancel_selected_po,
                ),
            ],
            parent=self,
        )
        menu.exec(self.po_table.viewport().mapToGlobal(position))

    def _on_po_double_click(self, index) -> None:
        if index.isValid():
            self.po_table.selectRow(index.row())
            self.view_selected_purchase_order()

    def _current_acting_user_id(self, fallback_user_id: int | None = None) -> int | None:
        user = AuthService.get_current_user() or getattr(self, "user", None)
        if user is not None:
            return user.id
        return fallback_user_id

    def new_purchase_order(self) -> None:
        """Open the FormDialog-based New PO dialog and persist off UI thread (#967)."""
        if self._po_busy or catalog_is_read_only():
            return
        approver = check_permission_with_override(Permissions.PURCHASE_CREATE_PO, self)
        if not approver:
            return

        dialog = PurchaseOrderDialog(
            suppliers=self.suppliers,
            products=self._all_products,
            parent=self,
        )
        if not dialog.exec():
            return
        payload = dialog.get_payload()
        actor_id = self._current_acting_user_id(approver.id)
        self._set_po_busy(True)
        worker = PurchaseOrderSaveWorker(
            order_id=None,
            supplier_id=payload["supplier_id"],
            items=payload["items"],
            notes=payload["notes"],
            mark_ordered=payload["mark_ordered"],
            user_id=actor_id,
            approved_by=approver.id,
        )
        worker.finished_result.connect(self._on_po_mutation_finished)
        start_background_job(worker)

    def edit_selected_purchase_order(self) -> None:
        """Open Edit PO dialog for the selected DRAFT Purchase Order."""
        order = self._selected_purchase_order()
        if order is None or (order.status or "").upper() != "DRAFT" or self._po_busy or catalog_is_read_only():
            return
        approver = check_permission_with_override(Permissions.PURCHASE_CREATE_PO, self)
        if not approver:
            return

        dialog = PurchaseOrderDialog(
            suppliers=self.suppliers,
            products=self._all_products,
            order=order,
            parent=self,
        )
        if not dialog.exec():
            return
        payload = dialog.get_payload()
        actor_id = self._current_acting_user_id(approver.id)
        self._set_po_busy(True)
        worker = PurchaseOrderSaveWorker(
            order_id=order.id,
            supplier_id=payload["supplier_id"],
            items=payload["items"],
            notes=payload["notes"],
            mark_ordered=payload["mark_ordered"],
            user_id=actor_id,
            approved_by=approver.id,
        )
        worker.finished_result.connect(self._on_po_mutation_finished)
        start_background_job(worker)

    def mark_selected_po_ordered(self) -> None:
        """Transition selected DRAFT PO to ORDERED off the UI thread."""
        order = self._selected_purchase_order()
        if order is None or (order.status or "").upper() != "DRAFT" or self._po_busy or catalog_is_read_only():
            return
        approver = check_permission_with_override(Permissions.PURCHASE_CREATE_PO, self)
        if not approver:
            return

        actor_id = self._current_acting_user_id(approver.id)
        self._set_po_busy(True)
        worker = PurchaseOrderStatusWorker(
            order_id=order.id,
            action="mark_ordered",
            user_id=actor_id,
            approved_by=approver.id,
        )
        worker.finished_result.connect(self._on_po_mutation_finished)
        start_background_job(worker)

    def cancel_selected_po(self) -> None:
        """Cancel the selected PO with a required audit reason off the UI thread."""
        order = self._selected_purchase_order()
        if (
            order is None
            or (order.status or "").upper() not in ("DRAFT", "ORDERED", "PARTIALLY_RECEIVED")
            or self._po_busy
            or catalog_is_read_only()
        ):
            return
        approver = check_permission_with_override(Permissions.PURCHASE_CREATE_PO, self)
        if not approver:
            return

        dialog = CancelPurchaseOrderDialog(order.document_number, parent=self)
        if not dialog.exec():
            return
        actor_id = self._current_acting_user_id(approver.id)
        self._set_po_busy(True)
        worker = PurchaseOrderStatusWorker(
            order_id=order.id,
            action="cancel",
            reason=dialog.get_reason(),
            user_id=actor_id,
            approved_by=approver.id,
        )
        worker.finished_result.connect(self._on_po_mutation_finished)
        start_background_job(worker)

    def _on_po_mutation_finished(self, ok: bool, order: object, error_message: str) -> None:
        if self._is_destroyed:
            return
        self._set_po_busy(False)
        if ok and order is not None:
            self.refresh_purchase_orders()
            self.refresh_open_orders()
            return
        QMessageBox.critical(
            self,
            _t("common.error"),
            translate_error(error_message or _t("errors.unknown_error")),
        )

    def view_selected_purchase_order(self) -> None:
        """Open read-only PurchaseOrderDetailDialog for the selected PO."""
        order = self._selected_purchase_order()
        if order is None:
            return
        can_receive = not catalog_is_read_only()
        dialog = PurchaseOrderDetailDialog(
            order,
            on_print_pdf=self._export_po_pdf,
            on_receive=self.receive_purchase_order,
            can_receive=can_receive,
            parent=self,
        )
        dialog.exec()

    def receive_selected_po(self) -> None:
        """Open New GRN prefilled with outstanding quantities from the selected PO."""
        order = self._selected_purchase_order()
        if order is None or (order.status or "").upper() not in ("ORDERED", "PARTIALLY_RECEIVED"):
            return
        self.receive_purchase_order(order)

    def receive_purchase_order(self, order) -> None:
        """Switch to Goods Received -> New GRN prefilled from ``order``."""
        if order is None:
            return
        self._populate_grn_from_order(order)

    def print_selected_po_pdf(self) -> None:
        """Prompt for a PDF path and export the selected Purchase Order off the UI thread."""
        order = self._selected_purchase_order()
        if order is None:
            return
        self._export_po_pdf(order)

    def _export_po_pdf(self, order) -> None:
        default_name = f"{order.document_number or 'PO'}.pdf"
        path, _ = QFileDialog.getSaveFileName(
            self,
            _t("purchase.po_save_pdf_title"),
            default_name,
            "PDF Files (*.pdf)",
        )
        if not path:
            return
        self._set_po_busy(True)
        worker = PurchaseOrderPdfWorker(order.id, path)
        worker.finished_result.connect(self._on_po_pdf_finished)
        start_background_job(worker)

    def _on_po_pdf_finished(self, ok: bool, path: str, error_message: str) -> None:
        if self._is_destroyed:
            return
        self._set_po_busy(False)
        if ok:
            QMessageBox.information(self, _t("common.success"), _t("purchase.po_pdf_saved_msg", path=path))
            return
        QMessageBox.critical(
            self,
            _t("common.error"),
            translate_error(error_message or _t("errors.unknown_error")),
        )

    def prefill_grn_items(self, items: list[dict], purchase_order_id: int | None = None) -> None:
        """Switch to Goods Received -> New GRN form and pre-fill it from Reorder's selected items."""
        self.show_new_grn_form()
        self.grn_items = []
        self.grn_model.setRowCount(0)
        self._set_linked_po(purchase_order_id, None, lock=False)

        for item in items:
            product = ProductService.get_by_barcode(item["barcode"])
            if not product:
                continue
            qty = item["order_qty"] if item["order_qty"] > 0 else Decimal("1.000")
            if getattr(self, "_is_unit_conv", False) and _product_has_conversion(product):
                factor = _get_product_purchase_factor(product)
                candidate_p_qty = round_quantity(qty / factor)
                if candidate_p_qty > Decimal("0") and round_quantity(candidate_p_qty * factor) == qty:
                    p_cost = round_money((product.cost or Decimal("0.00")) * factor)
                    self._add_grn_row(product, candidate_p_qty, p_cost, mode="PURCHASE")
                else:
                    self._add_grn_row(product, qty, product.cost, mode="BASE")
            else:
                self._add_grn_row(product, qty, product.cost, mode="BASE")

        self.update_total()

    def refresh_open_orders(self) -> None:
        """Repopulate the Open Purchase Orders combo asynchronously (#486)."""
        self._open_orders_gen += 1
        gen = self._open_orders_gen
        worker = PurchaseOpenOrdersLoadWorker(gen)
        worker.finished_result.connect(self._on_open_orders_loaded)
        start_background_job(worker)

    def _on_open_orders_loaded(self, generation: int, orders: object, error_message: str) -> None:
        """Apply loaded open Purchase Orders to the GRN combo, ignoring stale results."""
        if self._is_destroyed or generation != self._open_orders_gen:
            return
        if error_message or orders is None:
            logger.warning("Failed to load open purchase orders: %s", error_message)
            return

        self.open_po_combo.clear()
        self.open_po_combo.addItem(_t("purchase.select_open_order"), None)
        for order in orders:
            supplier_name = order.supplier.company_name if order.supplier else ""
            self.open_po_combo.addItem(f"{order.document_number} — {supplier_name}", order.id)

    def _populate_grn_from_order(self, order) -> None:
        """Switch to Goods Received -> New GRN and populate outstanding PO lines."""
        self.show_new_grn_form()
        self.grn_items = []
        self.grn_model.setRowCount(0)
        self._set_linked_po(order.id, getattr(order, "document_number", None), lock=True)

        supplier_index = self.supplier_combo.findData(order.supplier_id)
        if supplier_index >= 0:
            self.supplier_combo.setCurrentIndex(supplier_index)

        for item in order.items:
            outstanding = item.qty_ordered - item.qty_received
            if outstanding <= 0:
                continue
            expected = getattr(item, "expected_cost", None)
            if expected is not None and Decimal(str(expected)) > Decimal("0"):
                base_cost = Decimal(str(expected))
            else:
                base_cost = item.product.cost if item.product.cost is not None else Decimal("0.00")
            if getattr(self, "_is_unit_conv", False) and _product_has_conversion(item.product):
                factor = _get_product_purchase_factor(item.product)
                candidate_p_qty = round_quantity(outstanding / factor)
                if candidate_p_qty > Decimal("0") and round_quantity(candidate_p_qty * factor) == outstanding:
                    p_cost = round_money(base_cost * factor)
                    self._add_grn_row(item.product, candidate_p_qty, p_cost, mode="PURCHASE")
                else:
                    self._add_grn_row(item.product, outstanding, base_cost, mode="BASE")
            else:
                self._add_grn_row(item.product, outstanding, base_cost, mode="BASE")

        self.update_total()

    def load_selected_purchase_order(self) -> None:
        """Load the Open Purchase Orders combo's current selection into the GRN grid (#486)."""
        order_id = self.open_po_combo.currentData()
        if not order_id:
            return

        order = PurchaseOrderService.get_order(order_id)
        if not order:
            return
        self._populate_grn_from_order(order)

    def set_user(self, user):
        """Store the logged-in user for use when committing a GRN."""
        self.user = user

    def _set_grn_busy(self, busy: bool) -> None:
        """Lock/unlock GRN intake controls so only one GRN commit runs at a time."""
        self._grn_busy = busy
        enabled = not busy
        for widget in (
            self.btn_commit,
            getattr(self, "btn_grn_cancel", None),
            getattr(self, "btn_grn_back", None),
            self.grn_table,
            self.product_search,
            self.btn_remove_line,
            self.invoice_input,
            self.date_input,
            self.input_vat_field,
        ):
            if widget is not None and not sip.isdeleted(widget):
                widget.setEnabled(enabled)
        if hasattr(self, "supplier_combo") and not sip.isdeleted(self.supplier_combo):
            self.supplier_combo.setEnabled(enabled and not getattr(self, "_grn_po_locked", False))
        if hasattr(self, "open_po_combo") and not sip.isdeleted(self.open_po_combo):
            self.open_po_combo.setEnabled(enabled and not getattr(self, "_grn_po_locked", False))
        if hasattr(self, "btn_load_po") and not sip.isdeleted(self.btn_load_po):
            self.btn_load_po.setEnabled(enabled and not getattr(self, "_grn_po_locked", False))
        if hasattr(self, "btn_unlink_po") and not sip.isdeleted(self.btn_unlink_po):
            self.btn_unlink_po.setEnabled(enabled)

    def commit_grn(self):
        """Validate the GRN form, check discrepancies, and commit received stock off the UI thread."""
        if self._grn_busy:
            return

        supplier_id = self.supplier_combo.currentData()
        ref_no = self.invoice_input.text().strip()

        if not supplier_id or not ref_no:
            self._grn_review_context = None
            QMessageBox.warning(
                self,
                _t("common.error"),
                _t("purchase.error_supplier_ref"),
            )
            return

        if not self.grn_items:
            self._grn_review_context = None
            QMessageBox.warning(self, _t("common.error"), _t("purchase.error_no_items"))
            return

        if not hasattr(self, "user") or not self.user:
            self._grn_review_context = None
            QMessageBox.warning(self, _t("common.error"), _t("purchase.error_no_user"))
            return

        # Validate VAT input before initiating any transaction
        vat_text = self.input_vat_field.text().strip()
        try:
            input_vat = Decimal(vat_text) if vat_text else Decimal("0.00")
            if input_vat < Decimal("0.00"):
                raise InvalidOperation()
        except InvalidOperation:
            self._grn_review_context = None
            QMessageBox.warning(self, _t("common.error"), _t("purchase.error_invalid_vat"))
            return

        # Validate date
        date_received = datetime.combine(self.date_input.date().toPyDate(), datetime.now().time())
        if date_received.date() > datetime.now().date():
            self._grn_review_context = None
            QMessageBox.warning(self, _t("common.error"), _t("grn.future_date"))
            return

        try:
            # 1. Prepare Items & immutable lines before entering background worker
            items_data = []
            grn_lines = []
            is_conv = getattr(self, "_is_unit_conv", False)
            is_batch = getattr(self, "_is_batches", False)
            if is_conv and is_batch:
                batch_col, expiry_col, mrp_col = 6, 7, 8
            elif is_conv and not is_batch:
                batch_col, expiry_col, mrp_col = -1, -1, -1
            elif not is_conv and is_batch:
                batch_col, expiry_col, mrp_col = 4, 5, 6
            else:
                batch_col, expiry_col, mrp_col = -1, -1, -1

            for i in range(self.grn_model.rowCount()):
                prod_id = int(self.grn_model.item(i, 0).text())
                qty_col = 2
                cost_col = 5 if is_conv else 3
                qty_str = self.grn_model.item(i, qty_col).text().strip()
                cost_str = self.grn_model.item(i, cost_col).text().strip()
                try:
                    qty = Decimal(qty_str)
                    cost = Decimal(cost_str)
                    if qty <= Decimal("0") or cost < Decimal("0"):
                        raise InvalidOperation()
                except InvalidOperation:
                    self._grn_review_context = None
                    QMessageBox.warning(self, _t("common.error"), _t("purchase.error_invalid_line"))
                    return

                item_entry = self.grn_items[i] if i < len(self.grn_items) else {}
                product = item_entry.get("product")
                item_mode = item_entry.get("mode", "AUTO")

                snap_base_unit_id = item_entry.get(
                    "expected_base_unit_id", getattr(product, "unit_id", None) if product else None
                )
                snap_p_unit_id = item_entry.get(
                    "purchase_unit_id", getattr(product, "purchase_unit_id", None) if product else None
                )
                snap_factor = item_entry.get(
                    "purchase_factor", _get_product_purchase_factor(product) if product else Decimal("1.000")
                )
                snap_conv_on = item_entry.get("expected_unit_conversion_on", is_conv)

                if is_conv and item_mode == "PURCHASE":
                    base_qty = round_quantity(qty * snap_factor)
                    line_mode = "PURCHASE"
                else:
                    base_qty = qty
                    line_mode = "BASE"

                if is_batch:
                    batch_item = self.grn_model.item(i, batch_col)
                    line_batch_no = batch_item.text().strip() if batch_item else ""
                    line_batch_no = line_batch_no or None

                    expiry_item = self.grn_model.item(i, expiry_col)
                    line_expiry_str = expiry_item.text().strip() if expiry_item else ""
                    line_expiry_str = line_expiry_str or None

                    mrp_item = self.grn_model.item(i, mrp_col)
                    mrp_str = mrp_item.text().strip() if mrp_item else ""
                    if mrp_str:
                        try:
                            line_mrp = Decimal(mrp_str)
                            if line_mrp < Decimal("0.00"):
                                raise InvalidOperation()
                        except InvalidOperation:
                            self._grn_review_context = None
                            QMessageBox.warning(self, _t("common.error"), _t("purchase.error_invalid_line"))
                            return
                    else:
                        line_mrp = None
                else:
                    line_batch_no = item_entry.get("batch_no")
                    line_expiry_str = item_entry.get("expiry_date")
                    line_mrp = item_entry.get("mrp")

                parsed_expiry = None
                if line_expiry_str:
                    try:
                        from cbpos.core.services.batch_service import BatchService

                        parsed_expiry = BatchService.parse_mmyy_to_month_end(line_expiry_str)
                    except ValueError:
                        self._grn_review_context = None
                        QMessageBox.warning(
                            self,
                            _t("common.validation_error"),
                            _t("errors.invalid_expiry_format"),
                        )
                        return

                if getattr(product, "tracks_batches", False):
                    if not line_batch_no and parsed_expiry is None:
                        self._grn_review_context = None
                        p_name = getattr(product, "name_en", str(prod_id))
                        QMessageBox.warning(
                            self,
                            _t("common.validation_error"),
                            _t("errors.batch_or_expiry_required", name=p_name),
                        )
                        return

                items_data.append(
                    {
                        "product_id": prod_id,
                        "qty": base_qty,
                        "cost": cost,
                        "mode": line_mode,
                        "expected_base_unit_id": snap_base_unit_id,
                        "purchase_unit_id": snap_p_unit_id,
                        "purchase_factor": snap_factor,
                        "expected_unit_conversion_on": snap_conv_on,
                        "batch_no": line_batch_no,
                        "expiry_date": parsed_expiry,
                        "mrp": line_mrp,
                    }
                )
                grn_lines.append(
                    GrnLine(
                        product_id=prod_id,
                        qty=qty,
                        unit_cost=cost,
                        mode=line_mode,
                        expected_base_unit_id=snap_base_unit_id,
                        purchase_unit_id=snap_p_unit_id,
                        purchase_factor=snap_factor,
                        expected_unit_conversion_on=snap_conv_on,
                        batch_no=line_batch_no,
                        expiry_date=parsed_expiry,
                        mrp=line_mrp,
                    )
                )

            if self._grn_submission_id is None:
                self._grn_submission_id = uuid.uuid4().hex
            if hasattr(self, "_dup_check_timer"):
                self._dup_check_timer.stop()

            self._grn_gen += 1
            gen = self._grn_gen
            review_ctx = self._grn_review_context or {}
            self._grn_review_context = None
            self._pending_grn_commit = {
                "gen": gen,
                "supplier_id": supplier_id,
                "date_received": date_received,
                "ref_no": ref_no,
                "input_vat": input_vat,
                "grn_lines": tuple(grn_lines),
                "user_id": self.user.id,
                "purchase_order_id": self.current_purchase_order_id,
                "is_conv": is_conv,
                "submission_id": self._grn_submission_id,
                "reviewed_purchase_ids": review_ctx.get("reviewed_purchase_ids"),
                "split_reason": review_ctx.get("split_reason"),
                "approved_by_user_id": review_ctx.get("approved_by_user_id"),
                "preauthorized_approver_id": (
                    review_ctx.get("approved_by_user_id") if review_ctx.get("preauthorized") else None
                ),
            }
            self._set_grn_busy(True)

            # 2. Check PO discrepancies off UI thread before prompting / committing (#486, #719)
            if self.current_purchase_order_id:
                worker = PurchaseGrnDiscrepancyWorker(
                    gen,
                    self.current_purchase_order_id,
                    items_data,
                )
                worker.finished_result.connect(self._on_grn_discrepancy_checked)
                start_background_job(worker)
                return

            self._continue_grn_commit()
        except Exception as e:
            self._pending_grn_commit = None
            self._grn_review_context = None
            self._set_grn_busy(False)
            logger.exception("Failed to prepare GRN commit: %s", e)
            QMessageBox.critical(self, _t("common.error"), translate_error(str(e)))

    def _on_grn_discrepancy_checked(
        self,
        generation: int,
        discrepancies: object,
        error_message: str,
    ) -> None:
        """Handle PO discrepancy check result and ask cashier confirmation if needed."""
        if self._is_destroyed:
            return
        ctx = self._pending_grn_commit
        if ctx is None or generation != ctx.get("gen"):
            return

        if error_message:
            self._pending_grn_commit = None
            self._grn_review_context = None
            self._set_grn_busy(False)
            QMessageBox.critical(self, _t("common.error"), translate_error(error_message))
            return

        if discrepancies:
            details = "\n".join(format_discrepancy_line(d) for d in discrepancies)
            reply = QMessageBox.question(
                self,
                _t("purchase.discrepancy_title"),
                _t("purchase.discrepancy_confirm", details=details),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self._pending_grn_commit = None
                self._grn_review_context = None
                self._set_grn_busy(False)
                return

        self._continue_grn_commit()

    def _continue_grn_commit(self) -> None:
        """Check GRN permission and run ``PurchaseService.receive_goods`` off UI thread."""
        ctx = self._pending_grn_commit
        if ctx is None:
            self._grn_review_context = None
            self._set_grn_busy(False)
            return

        # 3. Receive Goods permission check (skip re-prompt if just verified for split approval)
        preauthorized_id = ctx.get("preauthorized_approver_id")
        if preauthorized_id is not None:
            approver_id = preauthorized_id
        else:
            approver = check_permission_with_override(Permissions.PURCHASE_CREATE_GRN, self)
            if not approver:
                self._pending_grn_commit = None
                self._grn_review_context = None
                self._set_grn_busy(False)
                return
            approver_id = approver.id

        req = GrnRequest(
            supplier_id=ctx["supplier_id"],
            date_received=ctx["date_received"],
            supplier_invoice_no=ctx["ref_no"],
            input_vat=ctx["input_vat"],
            lines=ctx["grn_lines"],
            user_id=ctx["user_id"],
            purchase_order_id=ctx["purchase_order_id"],
            approved_by=approver_id,
            expected_unit_conversion_on=ctx["is_conv"],
            submission_id=ctx.get("submission_id"),
            reviewed_purchase_ids=ctx.get("reviewed_purchase_ids"),
            split_reason=ctx.get("split_reason"),
            approved_by_user_id=ctx.get("approved_by_user_id"),
        )
        worker = PurchaseGrnCommitWorker(req)
        worker.finished_result.connect(self._on_grn_commit_finished)
        worker.conflict_detected.connect(self._on_grn_duplicate_conflict)
        worker.retryable_error.connect(self._on_grn_retryable_error)
        start_background_job(worker)

    def _on_grn_duplicate_conflict(self, payload: object) -> None:
        """Present duplicate receipt conflict dialog while keeping draft and submission ID."""
        if self._is_destroyed:
            return
        self._pending_grn_commit = None
        self._grn_review_context = None
        self._set_grn_busy(False)
        if not isinstance(payload, dict):
            return
        if self._grn_submission_id is None:
            self._grn_submission_id = uuid.uuid4().hex

        dialog = DuplicateReceiptConflictDialog(payload, self)
        result = dialog.exec()
        if result != DuplicateReceiptConflictDialog.ACTION_RECORD_ANOTHER:
            return
        reason = dialog.split_reason
        if not reason:
            return
        approver = check_permission_with_override(Permissions.PURCHASE_CREATE_GRN, self)
        if not approver:
            self._grn_review_context = None
            return
        self._grn_review_context = {
            "reviewed_purchase_ids": list(dialog.reviewed_purchase_ids),
            "split_reason": reason,
            "approved_by_user_id": approver.id,
            "preauthorized": True,
        }
        self.commit_grn()

    def _on_grn_retryable_error(self, submission_id: str, error_message: str) -> None:
        """Keep operator draft and original submission ID when SQLite writer is locked."""
        if self._is_destroyed:
            return
        self._pending_grn_commit = None
        self._grn_review_context = None
        self._set_grn_busy(False)
        if submission_id and not self._grn_submission_id:
            self._grn_submission_id = submission_id
        logger.warning("Retryable GRN commit error (submission_id=%s): %s", self._grn_submission_id, error_message)
        QMessageBox.warning(
            self,
            _t("common.error"),
            _t("purchase.grn_retry_locked_msg"),
        )

    def _on_grn_commit_finished(self, ok: bool, purchase: object, error_message: str) -> None:
        """Reset GRN form on commit success or preserve form items and submission ID on error."""
        if self._is_destroyed:
            return
        self._pending_grn_commit = None
        self._grn_review_context = None
        self._set_grn_busy(False)

        if ok and purchase is not None:
            self._grn_submission_id = None
            self._grn_review_context = None
            QMessageBox.information(
                self,
                _t("common.success"),
                _t("purchase.grn_committed_msg", doc_number=purchase.document_number),
            )
            self._reset_grn_form()
            self.refresh_open_orders()
            self.refresh_purchase_orders()
            self.refresh_history()
            return

        QMessageBox.critical(
            self,
            _t("common.error"),
            translate_error(error_message or _t("errors.unknown_error")),
        )

    # ========== Payables Tab ==========

    def setup_payables_tab(self) -> None:
        """Setup the Payables tab with drill-down navigation (no splitter)."""
        layout = QVBoxLayout(self.payables_tab)
        layout.setContentsMargins(0, 0, 0, 0)

        self.payable_stack = QStackedWidget()
        self.payable_stack.setObjectName("PayableStack")
        layout.addWidget(self.payable_stack)

        # State
        self.selected_payable_supplier = None

        # ===== PAGE 0: Supplier List =====
        self._build_payable_list_page()

        # ===== PAGE 1: Supplier Ledger Detail =====
        self._build_payable_detail_page()

    def _build_payable_list_page(self) -> None:
        """Build the supplier list page for payables."""
        page = QWidget()
        page.setObjectName("PayableListPage")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(16, 16, 16, 16)
        page_layout.setSpacing(12)

        # Header (shared PageHeader)
        self.payables_header = PageHeader()
        self.payables_header.set_icon(Icons.PAY)
        page_layout.addWidget(self.payables_header)

        # Search
        self.payable_search = QLineEdit()
        self.payable_search.setObjectName("PayableSearchInput")
        self.payable_search.setClearButtonEnabled(True)
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        self._payable_search_action = self.payable_search.addAction(
            Icons.get(Icons.SEARCH, tokens["TEXT_SECONDARY"]),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.payable_search.textChanged.connect(self.filter_payable_suppliers)
        page_layout.addWidget(self.payable_search)

        # Loading + inline error banner for Payables list (#970)
        self.lbl_payable_list_loading = QLabel()
        self.lbl_payable_list_loading.setObjectName("PayableStatusLabel")
        self.lbl_payable_list_loading.setVisible(False)
        page_layout.addWidget(self.lbl_payable_list_loading)

        self.payable_list_error_banner = QFrame()
        self.payable_list_error_banner.setObjectName("PayableErrorBanner")
        list_err_layout = QHBoxLayout(self.payable_list_error_banner)
        list_err_layout.setContentsMargins(10, 6, 10, 6)
        self.lbl_payable_list_error = QLabel()
        self.lbl_payable_list_error.setObjectName("PayableErrorLabel")
        self.lbl_payable_list_error.setWordWrap(True)
        list_err_layout.addWidget(self.lbl_payable_list_error, 1)
        self.btn_payable_list_retry = QPushButton()
        self.btn_payable_list_retry.setProperty("class", "secondary")
        self.btn_payable_list_retry.clicked.connect(self.load_payable_suppliers)
        list_err_layout.addWidget(self.btn_payable_list_retry)
        self.payable_list_error_banner.setVisible(False)
        page_layout.addWidget(self.payable_list_error_banner)

        # Supplier Table (full width)
        self.payable_supplier_table = QTableWidget()
        self.payable_supplier_table.setObjectName("PayableSupplierTable")
        self.payable_supplier_table.setColumnCount(5)
        configure_table_columns(
            self.payable_supplier_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.payable_supplier_table.setColumnHidden(0, True)
        self.payable_supplier_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.payable_supplier_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.payable_supplier_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.payable_supplier_table.setAlternatingRowColors(True)
        self.payable_supplier_table.verticalHeader().setVisible(False)
        self.payable_supplier_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.payable_supplier_table.doubleClicked.connect(self._on_payable_supplier_double_click)
        self.payable_supplier_table.itemSelectionChanged.connect(self._update_payable_open_state)
        self.payable_supplier_table.currentCellChanged.connect(self._update_payable_open_state)
        page_layout.addWidget(self.payable_supplier_table, 1)

        open_row = QHBoxLayout()
        open_row.addStretch()
        self.btn_open_payable_supplier = QPushButton()
        self.btn_open_payable_supplier.setObjectName("BtnOpenPayableSupplier")
        self.btn_open_payable_supplier.setProperty("class", "secondary")
        self.btn_open_payable_supplier.setEnabled(False)
        self.btn_open_payable_supplier.clicked.connect(self._open_selected_payable_supplier)
        open_row.addWidget(self.btn_open_payable_supplier)
        page_layout.addLayout(open_row)

        QShortcut(QKeySequence(Qt.Key.Key_Return), self.payable_supplier_table).activated.connect(
            self._open_selected_payable_supplier
        )
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self.payable_supplier_table).activated.connect(
            self._open_selected_payable_supplier
        )

        self.payable_stack.addWidget(page)

    def _build_payable_detail_page(self) -> None:
        """Build the supplier ledger detail page for payables on shared DetailHeader."""
        page = QWidget()
        page.setObjectName("PayableDetailPage")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(16, 16, 16, 16)
        page_layout.setSpacing(12)

        # Shared DetailHeader (Back + Supplier identity + semantic metrics + actions)
        self.payable_detail_header = DetailHeader()
        self.payable_detail_header.back_clicked.connect(self._payable_go_back)
        self.btn_payable_back = self.payable_detail_header._back_btn

        self.btn_make_payment = QPushButton()
        self.btn_make_payment.setObjectName("PayablePayBtn")
        self.btn_make_payment.setProperty("class", "primary")
        self.btn_make_payment.clicked.connect(self.make_payment)
        self.payable_detail_header.add_action(self.btn_make_payment)

        self.btn_adjust_payable = QPushButton()
        self.btn_adjust_payable.setObjectName("PayableAdjustBtn")
        self.btn_adjust_payable.setProperty("class", "secondary")
        self.btn_adjust_payable.clicked.connect(self.adjust_payable)
        self.payable_detail_header.add_action(self.btn_adjust_payable)

        self.payable_detail_header.set_metrics(
            [
                MetricSpec("payable", _t("purchase.payable_metric_label"), "---", "neutral"),
                MetricSpec("overdue", _t("purchase.overdue_metric_label"), "---", "neutral"),
                MetricSpec("last_payment", _t("purchase.last_payment_metric_label"), "---", "neutral"),
            ]
        )
        self.lbl_pay_balance = self.payable_detail_header._metric_widgets["payable"][1]
        page_layout.addWidget(self.payable_detail_header)

        # Loading + inline error banner for Payables detail (#970)
        self.lbl_payable_detail_loading = QLabel()
        self.lbl_payable_detail_loading.setObjectName("PayableStatusLabel")
        self.lbl_payable_detail_loading.setVisible(False)
        page_layout.addWidget(self.lbl_payable_detail_loading)

        self.payable_detail_error_banner = QFrame()
        self.payable_detail_error_banner.setObjectName("PayableErrorBanner")
        detail_err_layout = QHBoxLayout(self.payable_detail_error_banner)
        detail_err_layout.setContentsMargins(10, 6, 10, 6)
        self.lbl_payable_detail_error = QLabel()
        self.lbl_payable_detail_error.setObjectName("PayableErrorLabel")
        self.lbl_payable_detail_error.setWordWrap(True)
        detail_err_layout.addWidget(self.lbl_payable_detail_error, 1)
        self.btn_payable_detail_retry = QPushButton()
        self.btn_payable_detail_retry.setProperty("class", "secondary")
        self.btn_payable_detail_retry.clicked.connect(self._retry_payable_detail)
        detail_err_layout.addWidget(self.btn_payable_detail_retry)
        self.payable_detail_error_banner.setVisible(False)
        page_layout.addWidget(self.payable_detail_error_banner)

        # Date Filters
        filter_bar = QFrame()
        filter_bar.setObjectName("PayableFilterBar")
        filter_layout = FlowLayout(spacing=BAR_ITEM_SPACING)
        filter_layout.setContentsMargins(0, BAR_MARGIN_V, 0, BAR_MARGIN_V)
        self._payable_filter_layout = filter_layout
        filter_bar.setLayout(filter_layout)

        self.lbl_pay_from = QLabel()
        self.lbl_pay_from.setObjectName("PayableFilterLabel")
        filter_layout.addWidget(self.lbl_pay_from)
        self.pay_date_from = QDateEdit()
        self.pay_date_from.setObjectName("PayableDateEdit")
        configure_calendar_popup(self.pay_date_from)
        self.pay_date_from.setDate(QDate.currentDate().addMonths(-1))
        self.pay_date_from.dateChanged.connect(self.reload_payable_ledger)
        filter_layout.addWidget(self.pay_date_from)

        self.lbl_pay_to = QLabel()
        self.lbl_pay_to.setObjectName("PayableFilterLabel")
        filter_layout.addWidget(self.lbl_pay_to)
        self.pay_date_to = QDateEdit()
        self.pay_date_to.setObjectName("PayableDateEdit")
        configure_calendar_popup(self.pay_date_to)
        self.pay_date_to.setDate(QDate.currentDate())
        self.pay_date_to.dateChanged.connect(self.reload_payable_ledger)
        filter_layout.addWidget(self.pay_date_to)

        self.btn_pay_all = QPushButton()
        self.btn_pay_all.setObjectName("PayableAllDatesBtn")
        self.btn_pay_all.setProperty("class", "secondary")
        self.btn_pay_all.clicked.connect(self.show_all_payable_dates)
        filter_layout.addWidget(self.btn_pay_all)
        page_layout.addWidget(filter_bar)

        # Range-mismatch hint (#282)
        self.payable_range_hint = QFrame()
        self.payable_range_hint.setObjectName("PayableRangeHint")
        hint_layout = QHBoxLayout(self.payable_range_hint)
        hint_layout.setContentsMargins(10, 6, 10, 6)
        self.lbl_payable_range_hint = QLabel()
        self.lbl_payable_range_hint.setObjectName("PayableRangeHintLabel")
        self.lbl_payable_range_hint.setWordWrap(True)
        hint_layout.addWidget(self.lbl_payable_range_hint, 1)
        self.btn_payable_range_hint_show_all = QPushButton()
        self.btn_payable_range_hint_show_all.setObjectName("PayableRangeHintBtn")
        self.btn_payable_range_hint_show_all.clicked.connect(self.show_all_payable_dates)
        hint_layout.addWidget(self.btn_payable_range_hint_show_all)
        self.payable_range_hint.setVisible(False)
        page_layout.addWidget(self.payable_range_hint)

        # Ledger Table (full width, C3 preserved: col 2 stretches, numeric cols right-aligned)
        self.payable_ledger_table = QTableWidget()
        self.payable_ledger_table.setObjectName("PayableLedgerTable")
        self.payable_ledger_table.setColumnCount(6)
        configure_table_columns(
            self.payable_ledger_table.horizontalHeader(),
            {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.ResizeToContents,
                2: QHeaderView.ResizeMode.Stretch,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
            },
        )
        self.payable_ledger_table.setItemDelegateForColumn(1, StatusPillDelegate(self.payable_ledger_table))
        self.empty_payable_ledger_label = attach_table_empty_state(
            self.payable_ledger_table, Icons.PAY, "common.no_items"
        )
        self.payable_ledger_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.payable_ledger_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.payable_ledger_table.setAlternatingRowColors(True)
        self.payable_ledger_table.verticalHeader().setVisible(False)
        self.payable_ledger_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        page_layout.addWidget(self.payable_ledger_table, 1)

        # Neutral Footer Summary (C4 / D20: plain totals never force red/green)
        footer = QFrame()
        footer.setObjectName("PayableLedgerFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(8, 8, 8, 8)
        footer_layout.setSpacing(16)
        self.lbl_total_purchases = QLabel()
        self.lbl_total_purchases.setObjectName("PayableLedgerTotal")
        self.lbl_total_payments = QLabel()
        self.lbl_total_payments.setObjectName("PayableLedgerTotal")
        self.lbl_closing = QLabel()
        self.lbl_closing.setObjectName("PayableLedgerClosing")
        footer_layout.addWidget(self.lbl_total_purchases)
        footer_layout.addWidget(self.lbl_total_payments)
        footer_layout.addStretch()
        footer_layout.addWidget(self.lbl_closing)
        page_layout.addWidget(footer)

        self.payable_stack.addWidget(page)

    def _selected_payable_supplier_id(self) -> int | None:
        row = self.payable_supplier_table.currentRow()
        if row < 0:
            return None
        id_item = self.payable_supplier_table.item(row, 0)
        if id_item is None:
            return None
        text = id_item.text().strip()
        return int(text) if text.isdigit() else None

    def _update_payable_open_state(self, *_args: Any) -> None:
        if hasattr(self, "btn_open_payable_supplier"):
            self.btn_open_payable_supplier.setEnabled(self._selected_payable_supplier_id() is not None)

    def load_payable_suppliers(self) -> None:
        """Load suppliers asynchronously into the payables cache and table."""
        self.payable_list_error_banner.setVisible(False)
        self.lbl_payable_list_loading.setVisible(True)
        self._payable_suppliers_gen += 1
        gen = self._payable_suppliers_gen
        worker = PurchaseSuppliersLoadWorker(gen)
        worker.finished_result.connect(self._on_payable_suppliers_loaded)
        start_background_job(worker)

    def _on_payable_suppliers_loaded(self, generation: int, suppliers: object, error_message: str) -> None:
        """Update cached payable suppliers and populate table, ignoring stale results."""
        if self._is_destroyed or generation != self._payable_suppliers_gen:
            return
        self.lbl_payable_list_loading.setVisible(False)
        if error_message or suppliers is None:
            logger.warning("Failed to load payable suppliers: %s", error_message)
            self.lbl_payable_list_error.setText(
                _t("purchase.payables_load_error", error=translate_error(error_message or "unknown"))
            )
            self.payable_list_error_banner.setVisible(True)
            return

        self.payable_list_error_banner.setVisible(False)
        self._payable_suppliers_cache = list(suppliers)
        self._payable_suppliers_loaded = True
        self._apply_payable_supplier_filter()

    def _apply_payable_supplier_filter(self, text: str | None = None) -> None:
        """Filter already-loaded payable suppliers in memory without DB queries."""
        search_text = self.payable_search.text() if text is None else text
        suppliers = list(self._payable_suppliers_cache)
        if search_text:
            text_lower = search_text.lower()
            suppliers = [
                s
                for s in suppliers
                if text_lower in (s.company_name or "").lower() or text_lower in (s.phone or "").lower()
            ]
        self._populate_payable_table(suppliers)

    def filter_payable_suppliers(self, text: str) -> None:
        """Filter payable suppliers by search text without per-keystroke DB queries."""
        if not self._payable_suppliers_loaded:
            self.load_payable_suppliers()
            return
        self._apply_payable_supplier_filter(text)

    def _populate_payable_table(self, suppliers: list) -> None:
        """Populate the payable supplier table with color-coded status."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        with batch_table_update(self.payable_supplier_table):
            self.payable_supplier_table.setRowCount(0)

            if not suppliers:
                self.payable_supplier_table.insertRow(0)
                empty_item = QTableWidgetItem(_t("purchase.payables_empty_state"))
                empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                empty_item.setForeground(QColor(tokens["TEXT_SECONDARY"]))
                empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.payable_supplier_table.setItem(0, 0, empty_item)
                self.payable_supplier_table.setSpan(0, 0, 1, self.payable_supplier_table.columnCount())
                self._update_payable_open_state()
                return

            table = self.payable_supplier_table
            insert_row = table.insertRow
            set_item = table.setItem
            TableItem = QTableWidgetItem
            align_right_vc = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            align_center = Qt.AlignmentFlag.AlignCenter
            status_success = status_color(SUCCESS)
            status_warning = status_color(WARNING)
            status_danger = status_color(DANGER)

            for supplier in suppliers:
                row = table.rowCount()
                insert_row(row)

                set_item(row, 0, TableItem(str(supplier.id)))
                set_item(row, 1, TableItem(supplier.company_name))
                set_item(row, 2, TableItem(supplier.phone or ""))

                payable = getattr(supplier, "current_payable", Decimal("0.00")) or Decimal("0.00")
                terms = getattr(supplier, "payment_terms", 0) or 0
                if payable < 0:
                    payable_item = TableItem(_t("supplier.credit_balance", amount=format_currency(abs(payable))))
                    payable_item.setForeground(status_success)
                else:
                    payable_item = TableItem(f"{payable:.2f}")
                    if payable == 0:
                        payable_item.setForeground(status_success)
                    elif terms > 0:
                        payable_item.setForeground(status_warning)
                    else:
                        payable_item.setForeground(status_danger)
                payable_item.setTextAlignment(align_right_vc)

                set_item(row, 3, payable_item)

                terms_item = TableItem(f"{terms}d" if terms > 0 else "N/A")
                terms_item.setTextAlignment(align_center)
                set_item(row, 4, terms_item)

        self._update_payable_open_state()

    def _on_payable_supplier_double_click(self, index) -> None:
        """Drill into the selected supplier's payable ledger."""
        self._open_payable_supplier_row(index.row())

    def _open_selected_payable_supplier(self) -> None:
        """Drill into the currently selected supplier's payable ledger (button/Enter key)."""
        supplier_id = self._selected_payable_supplier_id()
        if supplier_id is None:
            return
        self._load_payable_detail(supplier_id, use_date_range=True, switch_to_detail=True)

    def _open_payable_supplier_row(self, row: int) -> None:
        """Drill into the payable ledger for the given table row."""
        if row < 0:
            return
        id_item = self.payable_supplier_table.item(row, 0)
        if not id_item or not id_item.text().strip().isdigit():
            return

        supplier_id = int(id_item.text().strip())
        self._load_payable_detail(supplier_id, use_date_range=True, switch_to_detail=True)

    def _retry_payable_detail(self) -> None:
        target_id = (
            self.selected_payable_supplier.id
            if self.selected_payable_supplier is not None
            else self._last_requested_payable_supplier_id
        )
        if target_id is None:
            return
        self._load_payable_detail(target_id, use_date_range=True, switch_to_detail=True)

    def _load_payable_detail(
        self,
        supplier_id: int,
        *,
        use_date_range: bool,
        switch_to_detail: bool = False,
    ) -> None:
        """Load payable supplier summary and ledger asynchronously."""
        self._last_requested_payable_supplier_id = supplier_id
        self.payable_detail_error_banner.setVisible(False)
        self.lbl_payable_detail_loading.setVisible(True)
        if switch_to_detail and (
            self.selected_payable_supplier is None or self.selected_payable_supplier.id != supplier_id
        ):
            self.payable_range_hint.setVisible(False)
        self._payable_detail_gen += 1
        gen = self._payable_detail_gen
        if switch_to_detail:
            self._payable_detail_switch_gen = gen
        date_from = None
        date_to = None
        if use_date_range:
            date_from, date_to = range_for(
                self.pay_date_from.date().toPyDate(),
                self.pay_date_to.date().toPyDate(),
            )
        worker = PayableDetailLoadWorker(
            gen,
            supplier_id,
            date_from=date_from,
            date_to=date_to,
        )
        worker.finished_result.connect(self._on_payable_detail_loaded)
        start_background_job(worker)

    def _on_payable_detail_loaded(
        self,
        generation: int,
        payload: object,
        error_message: str,
    ) -> None:
        """Apply loaded payable supplier summary and ledger entries, ignoring stale responses."""
        if self._is_destroyed or generation != self._payable_detail_gen:
            return
        self.lbl_payable_detail_loading.setVisible(False)
        if error_message:
            logger.warning("Failed to load payable detail: %s", error_message)
            self.lbl_payable_detail_error.setText(
                _t("purchase.payable_detail_load_error", error=translate_error(error_message))
            )
            self.payable_detail_error_banner.setVisible(True)
            if self._payable_detail_switch_gen == generation:
                self._payable_detail_switch_gen = None
                self.selected_payable_supplier = None
                self._payable_summary = None
                self._payable_entries = []
                self.payable_detail_header.set_title("---")
                self.payable_detail_header.set_subtitle("")
                for metric_key, label_key in (
                    ("payable", "purchase.payable_metric_label"),
                    ("overdue", "purchase.overdue_metric_label"),
                    ("last_payment", "purchase.last_payment_metric_label"),
                ):
                    self.payable_detail_header.update_metric(metric_key, "---", meaning="neutral", label=_t(label_key))
                self.payable_ledger_table.setRowCount(0)
                self.payable_stack.setCurrentIndex(1)
            return
        if not isinstance(payload, dict) or payload.get("supplier") is None:
            return

        self.payable_detail_error_banner.setVisible(False)
        supplier = payload["supplier"]
        summary = payload.get("summary")
        entries = payload.get("entries") or []
        self.selected_payable_supplier = supplier
        self._payable_summary = summary
        self._payable_entries = list(entries)
        self._update_payable_header(supplier, summary=summary)
        self._populate_payable_ledger(entries, summary=summary)
        if self._payable_detail_switch_gen == generation:
            self._payable_detail_switch_gen = None
            self.payable_stack.setCurrentIndex(1)

    def _payable_go_back(self) -> None:
        """Return to the supplier list and clear detail error/hint banners."""
        self.payable_detail_error_banner.setVisible(False)
        self.lbl_payable_detail_loading.setVisible(False)
        self.payable_range_hint.setVisible(False)
        self.payable_stack.setCurrentIndex(0)
        self.load_payable_suppliers()

    def _update_payable_header(self, supplier, *, summary: Any = _MISSING) -> None:
        """Update shared DetailHeader identity and semantic metrics (#970)."""
        self.payable_detail_header.set_title(supplier.company_name)

        if summary is _MISSING:
            from cbpos.core.services.supplier_payable_service import SupplierPayableService

            summary = SupplierPayableService.get_supplier_summary(supplier.id)

        terms = (summary.get("payment_terms") if summary else None) or getattr(supplier, "payment_terms", 0) or 0
        phone = getattr(supplier, "phone", None) or _t("purchase.no_phone")
        subtitle_parts = [phone]
        if terms > 0:
            subtitle_parts.append(_t("supplier_payment.terms", days=str(terms)))
        self.payable_detail_header.set_subtitle(" · ".join(subtitle_parts))

        if summary:
            bal = Decimal(str(summary.get("current_payable") or "0.00"))
            if bal > Decimal("0.00"):
                bal_text = format_currency(bal)
                bal_meaning = "danger"
            elif bal < Decimal("0.00"):
                bal_text = _t("supplier.credit_balance", amount=format_currency(abs(bal)))
                bal_meaning = "success"
            else:
                bal_text = format_currency(Decimal("0.00"))
                bal_meaning = "neutral"

            overdue_days = int(summary.get("overdue_days") or 0)
            if overdue_days > 0 and bal > Decimal("0.00"):
                overdue_text = _t("purchase.overdue_days_value", days=overdue_days)
                overdue_meaning = "danger"
            else:
                overdue_text = _t("purchase.overdue_none")
                overdue_meaning = "neutral"

            last_dt = summary.get("last_payment_date")
            if last_dt:
                last_text = format_relative_time(last_dt)
                last_tooltip = format_date(last_dt)
            else:
                last_text = _t("purchase.none")
                last_tooltip = ""
        else:
            bal_text, bal_meaning = "---", "neutral"
            overdue_text, overdue_meaning = "---", "neutral"
            last_text, last_tooltip = "---", ""

        self.payable_detail_header.update_metric(
            "payable",
            bal_text,
            meaning=bal_meaning,
            label=_t("purchase.payable_metric_label"),
        )
        self.payable_detail_header.update_metric(
            "overdue",
            overdue_text,
            meaning=overdue_meaning,
            label=_t("purchase.overdue_metric_label"),
        )
        self.payable_detail_header.update_metric(
            "last_payment",
            last_text,
            meaning="neutral",
            label=_t("purchase.last_payment_metric_label"),
        )
        last_widget = self.payable_detail_header._metric_widgets["last_payment"][1]
        last_widget.setToolTip(last_tooltip)
        self.lbl_pay_balance = self.payable_detail_header._metric_widgets["payable"][1]

    def reload_payable_ledger(self) -> None:
        """Reload ledger entries asynchronously for the selected supplier."""
        if not self.selected_payable_supplier:
            return
        self._load_payable_detail(self.selected_payable_supplier.id, use_date_range=True)

    def show_all_payable_dates(self) -> None:
        """Show all ledger entries asynchronously (no date filter)."""
        if not self.selected_payable_supplier:
            return
        self._load_payable_detail(self.selected_payable_supplier.id, use_date_range=False)

    def _populate_payable_ledger(self, entries: list, *, summary: dict | None = None) -> None:
        """Populate the payable ledger table."""
        with batch_table_update(self.payable_ledger_table):
            self.payable_ledger_table.setRowCount(0)

            total_debit = Decimal("0.00")
            total_credit = Decimal("0.00")
            closing_balance = Decimal("0.00")

            table = self.payable_ledger_table
            insert_row = table.insertRow
            set_item = table.setItem
            TableItem = QTableWidgetItem
            RelTimeItem = RelativeTimeTableWidgetItem
            num_align = NUMERIC_ALIGNMENT
            status_danger = status_color(DANGER)
            status_success = status_color(SUCCESS)
            pill_setter = set_status_pill

            for entry in entries:
                row = table.rowCount()
                insert_row(row)

                set_item(row, 0, RelTimeItem(entry.timestamp))

                type_item = TableItem(entry.entry_type)
                type_upper = (entry.entry_type or "").upper()
                if "PAY" in type_upper or "SETTLE" in type_upper:
                    meaning = SUCCESS
                elif "PURCHASE" in type_upper or "GRN" in type_upper:
                    meaning = INFO
                elif "ADJUST" in type_upper:
                    meaning = WARNING
                else:
                    meaning = NEUTRAL
                pill_setter(type_item, entry.entry_type, meaning)
                set_item(row, 1, type_item)
                set_item(row, 2, TableItem(entry.reference_doc or entry.note or ""))

                if entry.amount > 0:
                    # Debit (purchase increases payable)
                    debit_item = TableItem(f"{entry.amount:.2f}")
                    debit_item.setForeground(status_danger)
                    debit_item.setTextAlignment(num_align)
                    set_item(row, 3, debit_item)
                    set_item(row, 4, TableItem(""))
                    total_debit += entry.amount
                else:
                    # Credit (payment reduces payable)
                    set_item(row, 3, TableItem(""))
                    credit_item = TableItem(f"{abs(entry.amount):.2f}")
                    credit_item.setForeground(status_success)
                    credit_item.setTextAlignment(num_align)
                    set_item(row, 4, credit_item)
                    total_credit += abs(entry.amount)

                balance_item = TableItem(f"{entry.balance_after:.2f}")
                balance_item.setTextAlignment(num_align)
                set_item(row, 5, balance_item)

                closing_balance = entry.balance_after

        self.lbl_total_purchases.setText(_t("purchase.purchases_label") + " " + format_currency(total_debit))
        self.lbl_total_payments.setText(_t("purchase.payments_label") + " " + format_currency(total_credit))
        self.lbl_closing.setText(_t("purchase.closing_label") + " " + format_currency(closing_balance))

        self._update_payable_range_hint(closing_balance, summary=summary)

    def _update_payable_range_hint(
        self,
        visible_closing_balance: Decimal,
        *,
        summary: dict | None = None,
    ) -> None:
        """Warn when the filtered ledger doesn't account for the supplier's
        full outstanding balance (#282)."""
        if not self.selected_payable_supplier:
            self.payable_range_hint.setVisible(False)
            return

        effective_summary = summary if summary is not None else self._payable_summary
        actual_balance = (
            effective_summary["current_payable"]
            if effective_summary
            else (getattr(self.selected_payable_supplier, "current_payable", None) or Decimal("0.00"))
        )

        if actual_balance != visible_closing_balance:
            self.lbl_payable_range_hint.setText(
                _t("purchase.payable_range_hint", balance=format_currency(actual_balance))
            )
            self.payable_range_hint.setVisible(True)
        else:
            self.payable_range_hint.setVisible(False)

    def make_payment(self) -> None:
        """Open supplier payment dialog."""
        authorized_user = check_permission_with_override(Permissions.PURCHASE_MAKE_PAYMENT, self)
        if not authorized_user:
            return

        if not self.selected_payable_supplier:
            QMessageBox.warning(
                self,
                _t("purchase.no_supplier_title"),
                _t("purchase.no_supplier_msg"),
            )
            return

        from cbpos.ui.dialogs.supplier_payment_dialog import SupplierPaymentDialog

        dialog = SupplierPaymentDialog(
            self.selected_payable_supplier.id,
            self,
            approved_by=authorized_user.id,
        )
        if dialog.exec():
            self._load_payable_detail(self.selected_payable_supplier.id, use_date_range=True)
            self.load_payable_suppliers()

    def _set_payable_action_busy(self, busy: bool) -> None:
        """Disable payable mutation buttons while a balance adjustment is running."""
        self._payable_adjust_busy = busy
        enabled = not busy
        for widget in (self.btn_adjust_payable, self.btn_make_payment, self.btn_payable_back):
            if widget is not None and not sip.isdeleted(widget):
                widget.setEnabled(enabled)

    def adjust_payable(self) -> None:
        """Adjust supplier payable balance off the Qt UI thread."""
        if self._payable_adjust_busy:
            return
        if not check_permission_with_override(Permissions.PURCHASE_ADJUST_PAYABLE, self):
            return

        if not self.selected_payable_supplier:
            QMessageBox.warning(
                self,
                _t("purchase.no_supplier_title"),
                _t("purchase.no_supplier_msg"),
            )
            return

        amount_str, ok = QInputDialog.getText(
            self,
            _t("purchase.adjust_title"),
            _t("purchase.adjust_prompt"),
        )
        if not ok or not amount_str:
            return

        try:
            amount = Decimal(str(amount_str).strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        except (ValueError, InvalidOperation):
            QMessageBox.warning(
                self,
                _t("purchase.invalid_title"),
                _t("purchase.invalid_amount_msg"),
            )
            return

        note, ok = QInputDialog.getText(
            self,
            _t("purchase.adjust_note_title"),
            _t("purchase.adjust_note_prompt"),
        )
        if not ok or not note:
            QMessageBox.warning(
                self,
                _t("purchase.required_title"),
                _t("purchase.reason_required_msg"),
            )
            return

        current_user = AuthService.get_current_user()
        if not current_user:
            QMessageBox.warning(self, _t("common.error"), _t("purchase.error_no_user"))
            return

        self._set_payable_action_busy(True)
        worker = PayableAdjustmentWorker(
            supplier_id=self.selected_payable_supplier.id,
            amount=amount,
            note=note,
            user_id=current_user.id,
        )
        worker.finished_result.connect(self._on_payable_adjustment_finished)
        start_background_job(worker)

    def _on_payable_adjustment_finished(self, outcome: str, error_message: str) -> None:
        """Handle completion of background payable balance adjustment."""
        if self._is_destroyed:
            return
        self._set_payable_action_busy(False)

        if outcome == "ok":
            QMessageBox.information(
                self,
                _t("purchase.done_title"),
                _t("purchase.balance_adjusted_msg"),
            )
            if self.selected_payable_supplier:
                self._load_payable_detail(self.selected_payable_supplier.id, use_date_range=True)
            self.load_payable_suppliers()
        elif outcome == "value_error":
            QMessageBox.warning(self, _t("common.error"), translate_error(error_message))
        else:
            QMessageBox.critical(
                self,
                _t("common.error"),
                translate_error(error_message or _t("errors.unknown_error")),
            )

    def _apply_grn_headers_and_layout(self) -> None:
        """Apply GRN table headers, tooltips, column sizing, hidden ID col, and numeric alignment."""
        is_conv = getattr(self, "_is_unit_conv", False)
        is_batch = getattr(self, "_is_batches", False)
        if is_conv and is_batch:
            resize_modes = {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
                6: QHeaderView.ResizeMode.ResizeToContents,
                7: QHeaderView.ResizeMode.ResizeToContents,
                8: QHeaderView.ResizeMode.ResizeToContents,
                9: QHeaderView.ResizeMode.ResizeToContents,
            }
            headers = [
                _t("purchase.grn_header_id"),
                _t("purchase.grn_header_product"),
                _t("purchase.grn_header_purchase_qty"),
                _t("purchase.grn_header_purchase_unit"),
                _t("purchase.grn_header_base_qty"),
                _t("purchase.grn_header_purchase_cost"),
                _t("purchase.grn_header_batch_no", default="Batch #"),
                _t("purchase.grn_header_expiry", default="Expiry"),
                _t("purchase.grn_header_mrp", default="MRP"),
                _t("purchase.grn_header_total"),
            ]
            tooltips = {
                2: _t("purchase.grn_tooltip_purchase_qty"),
                4: _t("purchase.grn_tooltip_base_qty"),
                5: _t("purchase.grn_tooltip_purchase_cost"),
                7: _t("purchase.grn_tooltip_expiry"),
            }
            numeric_cols = [2, 4, 5, 8, 9]
        elif is_conv:
            resize_modes = {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
                6: QHeaderView.ResizeMode.ResizeToContents,
            }
            headers = [
                _t("purchase.grn_header_id"),
                _t("purchase.grn_header_product"),
                _t("purchase.grn_header_purchase_qty"),
                _t("purchase.grn_header_purchase_unit"),
                _t("purchase.grn_header_base_qty"),
                _t("purchase.grn_header_purchase_cost"),
                _t("purchase.grn_header_total"),
            ]
            tooltips = {
                2: _t("purchase.grn_tooltip_purchase_qty"),
                4: _t("purchase.grn_tooltip_base_qty"),
                5: _t("purchase.grn_tooltip_purchase_cost"),
            }
            numeric_cols = [2, 4, 5, 6]
        elif is_batch:
            resize_modes = {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
                5: QHeaderView.ResizeMode.ResizeToContents,
                6: QHeaderView.ResizeMode.ResizeToContents,
                7: QHeaderView.ResizeMode.ResizeToContents,
            }
            headers = [
                _t("purchase.grn_header_id"),
                _t("purchase.grn_header_product"),
                _t("purchase.grn_header_qty"),
                _t("purchase.grn_header_cost"),
                _t("purchase.grn_header_batch_no", default="Batch #"),
                _t("purchase.grn_header_expiry", default="Expiry"),
                _t("purchase.grn_header_mrp", default="MRP"),
                _t("purchase.grn_header_total"),
            ]
            tooltips = {7: _t("purchase.grn_tooltip_expiry"), 5: _t("purchase.grn_tooltip_expiry")}
            numeric_cols = [2, 3, 6, 7]
        else:
            resize_modes = {
                0: QHeaderView.ResizeMode.ResizeToContents,
                1: QHeaderView.ResizeMode.Stretch,
                2: QHeaderView.ResizeMode.ResizeToContents,
                3: QHeaderView.ResizeMode.ResizeToContents,
                4: QHeaderView.ResizeMode.ResizeToContents,
            }
            headers = [
                _t("purchase.grn_header_id"),
                _t("purchase.grn_header_product"),
                _t("purchase.grn_header_qty"),
                _t("purchase.grn_header_cost"),
                _t("purchase.grn_header_total"),
            ]
            tooltips = {}
            numeric_cols = [2, 3, 4]

        configure_table_columns(self.grn_table.horizontalHeader(), resize_modes)
        self.grn_model.setHorizontalHeaderLabels(headers)
        for col, tip in tooltips.items():
            if col < len(headers):
                self.grn_model.setHeaderData(col, Qt.Orientation.Horizontal, tip, Qt.ItemDataRole.ToolTipRole)
        self.grn_table.setColumnHidden(0, True)
        align_numeric_headers(self.grn_table, numeric_cols)

    def _rebuild_grn_table(self, is_unit_conv: bool, is_batches: bool | None = None) -> None:
        """Rebuild GRN table structure, columns, delegates, and headers on feature toggle (#937, #926)."""
        self._is_unit_conv = is_unit_conv
        if is_batches is None:
            is_batches = feature_visible(Features.BATCHES) or feature_visible(Features.EXPIRY_DATES)
        self._is_batches = is_batches

        if is_unit_conv and is_batches:
            cols = 10
        elif is_unit_conv and not is_batches:
            cols = 7
        elif not is_unit_conv and is_batches:
            cols = 8
        else:
            cols = 5

        self.grn_model.blockSignals(True)
        try:
            self.grn_model.clear()
            self.grn_model.setColumnCount(cols)
            self.grn_items = []
        finally:
            self.grn_model.blockSignals(False)

        for c in range(10):
            self.grn_table.setItemDelegateForColumn(c, None)

        self.grn_numeric_delegate = GrnNumericDelegate(self.grn_table)

        if is_unit_conv:
            if is_batches:
                self.grn_table.setItemDelegateForColumn(2, self.grn_numeric_delegate)
                self.grn_table.setItemDelegateForColumn(5, self.grn_numeric_delegate)
                self.grn_table.setItemDelegateForColumn(8, self.grn_numeric_delegate)
            else:
                self.grn_table.setItemDelegateForColumn(2, self.grn_numeric_delegate)
                self.grn_table.setItemDelegateForColumn(5, self.grn_numeric_delegate)
        else:
            if is_batches:
                self.grn_table.setItemDelegateForColumn(2, self.grn_numeric_delegate)
                self.grn_table.setItemDelegateForColumn(3, self.grn_numeric_delegate)
                self.grn_table.setItemDelegateForColumn(6, self.grn_numeric_delegate)
            else:
                self.grn_table.setItemDelegateForColumn(2, self.grn_numeric_delegate)
                self.grn_table.setItemDelegateForColumn(3, self.grn_numeric_delegate)

        self._apply_grn_headers_and_layout()
        self.update_total()
        if hasattr(self, "empty_grn_label"):
            self.empty_grn_label.setVisible(True)

    def _check_unit_conversion_mode(self) -> None:
        """Check if UNIT_CONVERSION or BATCH_TRACKING feature state changed and refresh GRN grid accordingly (#937, #926)."""
        live_conv = feature_visible(Features.UNIT_CONVERSION)
        live_batches = feature_visible(Features.BATCHES) or feature_visible(Features.EXPIRY_DATES)
        if live_conv == getattr(self, "_is_unit_conv", False) and live_batches == getattr(self, "_is_batches", False):
            return

        if self.grn_model.rowCount() == 0:
            self._rebuild_grn_table(live_conv, live_batches)
        else:
            reply = QMessageBox.question(
                self,
                _t("purchase.conversion_mode_changed_title"),
                _t("purchase.conversion_mode_changed_prompt"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._rebuild_grn_table(live_conv, live_batches)

    def _on_tab_changed(self, _index: int) -> None:
        self.on_activated()

    def on_activated(self) -> None:
        """Reload the visible tab when Purchasing is shown or the user switches tabs."""
        self._update_supplier_read_only_state()
        self._update_po_read_only_state()
        self._check_unit_conversion_mode()
        index = self.tabs.currentIndex()
        if index == self.TAB_SUPPLIERS:
            self.refresh_suppliers()
        elif index == self.TAB_PURCHASE_ORDERS:
            self.refresh_purchase_orders()
        elif index == self.TAB_GOODS_RECEIVED:
            self.refresh_history()
            self.refresh_open_orders()
            self.load_products_for_completer()
        elif index == self.TAB_PAYABLES:
            self.load_payable_suppliers()
