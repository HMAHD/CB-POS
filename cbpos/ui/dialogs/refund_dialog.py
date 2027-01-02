"""
Refund Dialog — item-level returns and partial refunds (#812).

Master-detail view of original sale items with:
- Item-level return quantity spinboxes (supports weighed items with 3 decimals)
- Item-level reason presets
- "Return all remaining" button (Alt+A)
- Live preview strip for total refund, tax breakdown, and tender distribution
- Manager override to redirect tender to CASH or CUSTOMER_CREDIT
"""

import logging
from decimal import ROUND_HALF_UP, Decimal

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind
from cbpos.core.services.refund_breakdown import RefundBreakdown
from cbpos.core.services.refund_service import (
    RefundLineRequest,
    RefundPreview,
    RefundResult,
    RefundService,
)
from cbpos.core.services.sale_query_service import SaleQueryService
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import format_currency, format_datetime
from cbpos.core.utils.permission_helper import check_permission_with_override
from cbpos.i18n import _t
from cbpos.ui.refund_messages import refund_done_text
from cbpos.ui.resources.icons import Icons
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


class RefundTenderOverrideDialog(QDialog):
    """Dialog for managers to override tender allocation to CASH or CREDIT."""

    def __init__(self, parent=None, has_customer: bool = False):
        super().__init__(parent)
        self.setWindowTitle(_t("refund.override_title"))
        self.setMinimumWidth(400)
        self.has_customer = has_customer
        self.selected_tender = "CASH"
        self.override_reason = ""
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        lbl_tender = QLabel(_t("refund.override_tender_label"))
        lbl_tender.setProperty("class", "bold")
        layout.addWidget(lbl_tender)

        self.btn_group = QButtonGroup(self)
        self.rb_cash = QRadioButton(_t("refund.tender_cash"))
        self.rb_cash.setChecked(True)
        self.btn_group.addButton(self.rb_cash)
        layout.addWidget(self.rb_cash)

        self.rb_credit = QRadioButton(_t("refund.tender_credit"))
        self.rb_credit.setEnabled(self.has_customer)
        if not self.has_customer:
            self.rb_credit.setToolTip(_t("refund.credit_override_needs_customer"))
        self.btn_group.addButton(self.rb_credit)
        layout.addWidget(self.rb_credit)

        lbl_reason = QLabel(_t("refund.override_reason_label"))
        lbl_reason.setProperty("class", "bold")
        layout.addWidget(lbl_reason)

        self.txt_reason = QLineEdit()
        self.txt_reason.setPlaceholderText(_t("refund.override_reason_placeholder"))
        layout.addWidget(self.txt_reason)

        footer_layout, self.btn_apply, self.btn_cancel = make_dialog_footer(
            primary_key="refund.override_btn_apply",
            on_primary=self._on_apply,
            cancel_key="refund.btn_cancel",
            on_cancel=self.reject,
        )
        layout.addLayout(footer_layout)

    def _on_apply(self) -> None:
        reason = self.txt_reason.text().strip()
        if not reason:
            QMessageBox.warning(self, _t("common.validation_error"), _t("refund.override_reason_label"))
            self.txt_reason.setFocus()
            return
        self.selected_tender = "CREDIT" if self.rb_credit.isChecked() else "CASH"
        self.override_reason = reason
        self.accept()


class RefundDialog(QDialog):
    """Dialog for partial and full item-level refunds (#812)."""

    def __init__(self, parent=None, sale=None):
        super().__init__(parent)
        self.setWindowTitle(_t("refund.title"))
        self.setMinimumSize(1080, 620)
        self.resize(1200, 660)
        self.setObjectName("RefundDialog")

        self.found_sale = None
        self._refundable_lines: list = []
        self._plans_by_covered_item: dict[int, list[int]] = {}
        self._spinboxes: list[QSpinBox | QDoubleSpinBox] = []
        self._combos: list[QComboBox] = []
        self._val_labels: list[QLabel] = []
        self._current_preview: RefundPreview | None = None
        self._current_preview_key: tuple | None = None
        self._refunding: bool = False
        self._closed: bool = False
        self._pending_doc_number: str = ""
        self._pending_customer_name: str = ""
        self._pending_breakdown: RefundBreakdown | None = None
        self._pending_tenders: list = []
        self._destroyed_flag = [False]

        from cbpos.core.utils.destroy_hooks import call_on_destroyed

        def _mark_destroyed(flag):
            flag[0] = True

        call_on_destroyed(self, _mark_destroyed, self._destroyed_flag)

        self._tender_override: str | None = None
        self._override_reason: str | None = None
        self._override_approver_id: int | None = None

        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)
        self._init_ui()
        if sale:
            self.load_sale(sale)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # 1. Search Bar
        search_layout = QHBoxLayout()
        self.lbl_receipt = QLabel(_t("refund.receipt_label"))
        self.lbl_receipt.setProperty("class", "bold")
        search_layout.addWidget(self.lbl_receipt)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(_t("refund.receipt_placeholder"))
        self.search_input.textChanged.connect(self._on_receipt_changed)
        self.search_input.returnPressed.connect(self.lookup_sale)
        search_layout.addWidget(self.search_input, 1)

        self.btn_lookup = QPushButton(_t("refund.btn_lookup"))
        self.btn_lookup.setObjectName("RefundLookupBtn")
        self.btn_lookup.setProperty("class", "primary")
        self.btn_lookup.setAutoDefault(False)
        self.btn_lookup.clicked.connect(self.lookup_sale)
        search_layout.addWidget(self.btn_lookup)
        layout.addLayout(search_layout)

        # 2. Sale Info Header Strip
        self.lbl_sale_info = QLabel(_t("refund.no_sale_loaded"))
        self.lbl_sale_info.setProperty("class", "info-banner")
        layout.addWidget(self.lbl_sale_info)

        # Status banner (for fully refunded / voided warning)
        self.lbl_status_banner = QLabel("")
        self.lbl_status_banner.setProperty("class", "warning-banner")
        self.lbl_status_banner.setVisible(False)
        layout.addWidget(self.lbl_status_banner)

        # 3. Items Table
        self.items_table = QTableWidget()
        self.items_table.setObjectName("RefundItemsTable")
        self.items_table.setColumnCount(6)
        self.items_table.setHorizontalHeaderLabels(
            [
                _t("refund.header_product"),
                _t("refund.col_sold"),
                _t("refund.col_refunded"),
                _t("refund.col_return_qty"),
                _t("refund.col_value"),
                _t("refund.col_reason"),
            ]
        )
        self.items_table.horizontalHeader().setMinimumSectionSize(72)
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
            stretch_last_section=False,
        )
        self.items_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        align_numeric_headers(self.items_table, (1, 2, 3, 4))
        attach_table_empty_state(self.items_table, Icons.SALES, "common.no_items")
        self.items_table.verticalHeader().setVisible(False)
        self.items_table.verticalHeader().setDefaultSectionSize(48)
        self.items_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.items_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.items_table.setAlternatingRowColors(True)
        layout.addWidget(self.items_table, 1)

        # 4. Table Controls Strip (Return all remaining)
        table_controls = QHBoxLayout()
        self.btn_return_all = QPushButton(_t("refund.return_all"))
        self.btn_return_all.setShortcut("Alt+A")
        self.btn_return_all.setProperty("class", "secondary")
        self.btn_return_all.setAutoDefault(False)
        self.btn_return_all.setEnabled(False)
        self.btn_return_all.clicked.connect(self._on_return_all)
        table_controls.addWidget(self.btn_return_all)
        table_controls.addStretch()
        layout.addLayout(table_controls)

        # 5. Live Preview Summary Group
        layout.addSpacing(4)
        self.preview_group = QGroupBox(_t("refund.total"))
        preview_layout = QVBoxLayout(self.preview_group)
        preview_layout.setContentsMargins(12, 16, 12, 12)
        preview_layout.setSpacing(6)

        self.lbl_refund_total = QLabel(f"{_t('refund.total')}: {format_currency(Decimal('0.00'))}")
        self.lbl_refund_total.setProperty("class", "bold")
        preview_layout.addWidget(self.lbl_refund_total)

        give_back_box = QHBoxLayout()
        self.lbl_give_back = QLabel(f"{_t('refund.give_back')}: —")
        give_back_box.addWidget(self.lbl_give_back, 1)

        self.btn_change_tender = QPushButton(_t("refund.change_tender"))
        self.btn_change_tender.setProperty("class", "secondary")
        self.btn_change_tender.setAutoDefault(False)
        self.btn_change_tender.setEnabled(False)
        self.btn_change_tender.clicked.connect(self._on_change_tender)
        give_back_box.addWidget(self.btn_change_tender)
        preview_layout.addLayout(give_back_box)

        self.lbl_plan_suggestion = QLabel()
        self.lbl_plan_suggestion.setProperty("class", "info-note")
        self.lbl_plan_suggestion.setWordWrap(True)
        self.lbl_plan_suggestion.hide()
        preview_layout.addWidget(self.lbl_plan_suggestion)

        layout.addWidget(self.preview_group)

        # 6. Overall Reason Input
        reason_layout = QHBoxLayout()
        self.lbl_reason = QLabel(_t("refund.reason_label"))
        self.lbl_reason.setProperty("class", "bold")
        reason_layout.addWidget(self.lbl_reason)

        self.txt_reason = QLineEdit()
        self.txt_reason.setPlaceholderText(_t("refund.reason_placeholder"))
        self.txt_reason.setEnabled(False)
        # Backwards compatibility helpers
        self.txt_reason.toPlainText = self.txt_reason.text
        self.txt_reason.setPlainText = self.txt_reason.setText
        reason_layout.addWidget(self.txt_reason, 1)
        layout.addLayout(reason_layout)

        # 7. Standardized Action Buttons Footer
        btn_layout, self.btn_refund, self.btn_cancel = make_dialog_footer(
            primary_key="refund.btn_process",
            on_primary=self.process_refund,
            cancel_key="refund.btn_cancel",
            on_cancel=self.reject,
        )
        self.btn_refund.setText(_t("refund.primary", amount=format_currency(Decimal("0.00"))))
        self.btn_refund.setProperty("class", "danger")
        self.btn_refund.setEnabled(False)
        layout.addLayout(btn_layout)

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t()."""
        self.setWindowTitle(_t("refund.title"))
        self.lbl_receipt.setText(_t("refund.receipt_label"))
        self.search_input.setPlaceholderText(_t("refund.receipt_placeholder"))
        self.btn_lookup.setText(_t("refund.btn_lookup"))
        self.btn_return_all.setText(_t("refund.return_all"))
        self.preview_group.setTitle(_t("refund.total"))
        self.btn_change_tender.setText(_t("refund.change_tender"))
        self.lbl_reason.setText(_t("refund.reason_label"))
        self.txt_reason.setPlaceholderText(_t("refund.reason_placeholder"))
        self.btn_cancel.setText(_t("refund.btn_cancel"))

        self.items_table.setHorizontalHeaderLabels(
            [
                _t("refund.header_product"),
                _t("refund.col_sold"),
                _t("refund.col_refunded"),
                _t("refund.col_return_qty"),
                _t("refund.col_value"),
                _t("refund.col_reason"),
            ]
        )
        align_numeric_headers(self.items_table, (1, 2, 3, 4))
        self._recalculate()

    def _on_receipt_changed(self) -> None:
        if self.found_sale is not None:
            self._clear_loaded_sale()

    def lookup_sale(self) -> None:
        """Look up original sale by document number."""
        search = self.search_input.text().strip()
        if not search:
            return

        try:
            self._lookup_receipt(search)
        except Exception:
            self._clear_loaded_sale()
            logger.exception("Failed to load receipt for refund")
            QMessageBox.warning(self, _t("common.error"), _t("receipt_reprint.search_failed"))

    def _lookup_receipt(self, search: str) -> None:
        from datetime import datetime, timedelta

        to_dt = datetime.now()
        from_dt = to_dt - timedelta(days=365)

        receipts = SaleQueryService.find_receipts(search, from_dt, to_dt)
        if len(receipts) > 1:
            number, accepted = QInputDialog.getItem(
                self, _t("refund.title"), _t("refund.receipt_label"), list(receipts), 0, False
            )
            if not accepted:
                self._clear_loaded_sale()
                return
        else:
            number = next(iter(receipts), None)
        sale = SaleQueryService.get_sale_details(receipts[number]) if number else None
        if not sale:
            self._clear_loaded_sale()
            QMessageBox.warning(self, _t("refund.not_found_title"), _t("refund.not_found_message"))
            return

        self.load_sale(sale)

    def _clear_loaded_sale(self) -> None:
        """Reset table, banners, preview, and controls when lookup fails."""
        self.found_sale = None
        self._refundable_lines = []
        self._plans_by_covered_item.clear()
        self._spinboxes.clear()
        self._combos.clear()
        self._val_labels.clear()
        self._current_preview = None
        self._current_preview_key = None
        self._tender_override = None
        self._override_reason = None
        self._override_approver_id = None
        self.items_table.setRowCount(0)
        self.lbl_sale_info.setText(_t("refund.no_sale_loaded"))
        self.lbl_status_banner.setVisible(False)
        self.lbl_plan_suggestion.hide()
        self.lbl_refund_total.setText(f"{_t('refund.total')}: {format_currency(Decimal('0.00'))}")
        self.lbl_give_back.setText(f"{_t('refund.give_back')}: —")
        self.btn_return_all.setEnabled(False)
        self.btn_change_tender.setEnabled(False)
        self.txt_reason.setEnabled(False)
        self.txt_reason.clear()
        self.btn_refund.setText(_t("refund.primary", amount=format_currency(Decimal("0.00"))))
        self.btn_refund.setEnabled(False)

    def load_sale(self, sale) -> None:
        """Load a sale instance into the dialog and initialize rows."""
        if not sale:
            return
        if self.found_sale is None or self.found_sale.id != sale.id:
            self.txt_reason.clear()
        self.found_sale = sale
        self._tender_override = None
        self._override_reason = None
        self._override_approver_id = None

        if getattr(sale, "document_number", None):
            with QSignalBlocker(self.search_input):
                self.search_input.setText(str(sale.document_number))

        # Check document validity & status
        is_void = getattr(sale, "status", "") == DocumentStatus.VOID
        is_refund_doc = getattr(sale, "payment_method", "") == "REFUND" or getattr(sale, "refund_of_sale_id", None)
        refund_state = RefundService.refund_state(sale.id)

        customer_name = sale.customer.name if getattr(sale, "customer", None) else _t("refund.walk_in")
        date_str = format_datetime(sale.date) if getattr(sale, "date", None) else "N/A"
        self.lbl_sale_info.setText(
            f"{_t('refund.receipt_label')} {sale.document_number} · "
            f"{date_str} · "
            f"{customer_name} · "
            f"{_t('common.total')}: {format_currency(sale.total_amount)}"
        )

        # Status banners
        if is_void:
            self.lbl_status_banner.setText(_t("refund.status_voided"))
            self.lbl_status_banner.setVisible(True)
        elif is_refund_doc:
            self.lbl_status_banner.setText(_t("refund.status_refund_doc"))
            self.lbl_status_banner.setVisible(True)
        elif refund_state == "FULL":
            self.lbl_status_banner.setText(_t("refund.fully_refunded"))
            self.lbl_status_banner.setVisible(True)
        else:
            self.lbl_status_banner.setVisible(False)

        # Fetch refundable lines and index extended plans by covered item (OPT-12)
        self._refundable_lines = RefundService.refundable_lines(sale.id)
        self._plans_by_covered_item = {}
        for idx, ln in enumerate(self._refundable_lines):
            covered_id = getattr(ln, "covered_item_id", None)
            if covered_id is not None and ln.remaining_qty > Decimal("0"):
                self._plans_by_covered_item.setdefault(covered_id, []).append(idx)
        self._populate_table()

        can_refund = not is_void and not is_refund_doc and refund_state != "FULL"
        self.btn_return_all.setEnabled(can_refund)
        self.btn_change_tender.setEnabled(can_refund)
        self.txt_reason.setEnabled(can_refund)
        self._recalculate()

    def _populate_table(self) -> None:
        """Populate the table with refundable items and quantity spinboxes."""
        self.items_table.setRowCount(0)
        self._spinboxes.clear()
        self._combos.clear()
        self._val_labels.clear()

        reasons = [
            _t("refund.reason_damaged"),
            _t("refund.reason_wrong_item"),
            _t("refund.reason_customer_mind"),
            _t("refund.reason_expired"),
            _t("refund.reason_other"),
        ]

        with batch_table_update(self.items_table):
            for line in self._refundable_lines:
                row = self.items_table.rowCount()
                self.items_table.insertRow(row)
                row_height = 48

                # Col 0: Item
                self.items_table.setItem(row, 0, QTableWidgetItem(line.product_name))

                # Col 1: Sold
                is_fractional = (
                    line.is_weighed
                    or (line.sold_qty % Decimal("1") != Decimal("0"))
                    or (line.remaining_qty % Decimal("1") != Decimal("0"))
                )
                sold_str = f"{line.sold_qty:.3f}" if is_fractional else str(int(line.sold_qty))
                sold_item = QTableWidgetItem(sold_str)
                sold_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.items_table.setItem(row, 1, sold_item)

                # Col 2: Refunded
                ref_str = f"{line.refunded_qty:.3f}" if is_fractional else str(int(line.refunded_qty))
                ref_item = QTableWidgetItem(ref_str)
                ref_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.items_table.setItem(row, 2, ref_item)

                # Col 3: Return qty (Spinbox wrapped for clean margins, or '—')
                if line.remaining_qty > Decimal("0.000"):
                    if is_fractional:
                        sb = QDoubleSpinBox()
                        sb.setDecimals(3)
                        sb.setSingleStep(0.100)
                        sb.setRange(0.000, float(line.remaining_qty))
                    else:
                        sb = QSpinBox()
                        sb.setRange(0, int(line.remaining_qty))
                    sb.setMinimumWidth(104)
                    sb.setAlignment(Qt.AlignmentFlag.AlignRight)
                    sb.valueChanged.connect(self._recalculate)
                    self._spinboxes.append(sb)
                    sb_wrap = QWidget()
                    sb_wrap.setObjectName("RefundCellWrap")
                    sb_lay = QHBoxLayout(sb_wrap)
                    sb_lay.setContentsMargins(6, 4, 6, 4)
                    sb_lay.addWidget(sb)
                    row_height = max(row_height, sb_wrap.sizeHint().height() + 4)
                    self.items_table.setCellWidget(row, 3, sb_wrap)
                else:
                    self._spinboxes.append(None)
                    dash_item = QTableWidgetItem("—")
                    dash_item.setTextAlignment(NUMERIC_ALIGNMENT)
                    self.items_table.setItem(row, 3, dash_item)

                # Col 4: Value (native right-aligned QTableWidgetItem — preserves zebra/selection cleanly)
                self._val_labels.append(None)
                if line.remaining_qty > Decimal("0.000"):
                    val_item = QTableWidgetItem(format_currency(Decimal("0.00")))
                else:
                    val_item = QTableWidgetItem("—")
                val_item.setTextAlignment(NUMERIC_ALIGNMENT)
                self.items_table.setItem(row, 4, val_item)

                # Col 5: Reason (Combo wrapped for clean margins, or '(refunded)')
                if line.remaining_qty > Decimal("0.000"):
                    cb = QComboBox()
                    cb.setMinimumWidth(160)
                    cb.setMaximumWidth(260)
                    cb.addItems(reasons)
                    self._combos.append(cb)
                    cb_wrap = QWidget()
                    cb_wrap.setObjectName("RefundCellWrap")
                    cb_lay = QHBoxLayout(cb_wrap)
                    cb_lay.setContentsMargins(6, 4, 6, 4)
                    cb_lay.addWidget(cb)
                    row_height = max(row_height, cb_wrap.sizeHint().height() + 4)
                    self.items_table.setCellWidget(row, 5, cb_wrap)
                else:
                    self._combos.append(None)
                    ref_tag = QTableWidgetItem(_t("refund.line_refunded"))
                    ref_tag.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    ref_tag.setForeground(Qt.GlobalColor.gray)
                    self.items_table.setItem(row, 5, ref_tag)

                self.items_table.setRowHeight(row, row_height)

    def _on_return_all(self) -> None:
        """Fill all remaining quantities into spinboxes (Alt+A) with a single preview call."""
        for i, sb in enumerate(self._spinboxes):
            if sb is not None:
                rem = self._refundable_lines[i].remaining_qty
                sb.blockSignals(True)
                try:
                    if isinstance(sb, QDoubleSpinBox):
                        sb.setValue(float(rem))
                    else:
                        sb.setValue(int(rem))
                finally:
                    sb.blockSignals(False)
        self._recalculate()

    def _collect_requests(self) -> list[RefundLineRequest]:
        """Collect non-zero return requests from the table."""
        requests = []
        for i, sb in enumerate(self._spinboxes):
            if sb is not None and sb.value() > 0:
                line = self._refundable_lines[i]
                if isinstance(sb, QDoubleSpinBox):
                    qty = Decimal(str(sb.value())).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                else:
                    qty = Decimal(sb.value())
                combo = self._combos[i]
                reason = combo.currentText() if combo else None
                requests.append(RefundLineRequest(sale_item_id=line.sale_item_id, qty=qty, reason=reason))
        return requests

    def _format_tender_lines(self, tenders: list, customer_name: str, *, done: bool = False) -> list[str]:
        """Format every tender and required action using existing i18n keys (D09)."""
        lines: list[str] = []
        if not tenders:
            return lines
        customer = customer_name or _t("refund.walk_in")
        only_credit = all(t.kind == PaymentMethodKind.CREDIT for t in tenders)
        if only_credit:
            lines.append(_t("refund_split.nothing_to_hand_back"))
        for t in tenders:
            amt = format_currency(t.amount)
            if t.kind == PaymentMethodKind.CASH:
                label = _t("refund_split.cash_back", amount=amt)
                if t.payment_method and t.payment_method.casefold() != "cash":
                    label = f"{t.payment_method}: {label}"
                lines.append(label)
            elif t.kind == PaymentMethodKind.CREDIT:
                key = "refund_split.credit_reversed" if done else "refund_split.credit_will_reverse"
                lines.append(_t(key, amount=amt, customer=customer))
            elif t.kind == PaymentMethodKind.CARD:
                lines.append(f"{t.payment_method}: {_t('refund.tender_card_note', amount=amt)}")
            elif t.kind == PaymentMethodKind.QR:
                lines.append(f"{t.payment_method}: {_t('refund.tender_qr_note', amount=amt)}")
            else:
                lines.append(f"{t.payment_method}: {amt}")
        return lines

    def _build_confirm_text(self, doc_number: str, preview: RefundPreview, reason: str, customer_name: str) -> str:
        parts = [
            _t(
                "refund_split.confirm_question",
                doc_number=doc_number,
                amount=format_currency(preview.total_refund_amount),
            )
        ]
        tender_lines = self._format_tender_lines(preview.tenders, customer_name, done=False)
        if tender_lines:
            parts.append("\n".join(tender_lines))
        if reason:
            parts.append(_t("refund_split.reason", reason=reason))
        return "\n\n".join(p for p in parts if p)

    def _build_done_text(self, doc_number: str, tenders: list, customer_name: str) -> str:
        tender_lines = self._format_tender_lines(tenders, customer_name, done=True)
        return "\n\n".join([_t("refund_split.done", doc_number=doc_number), "\n".join(tender_lines)]).strip()

    def _apply_preview_to_ui(self, preview: RefundPreview) -> None:
        """Render a computed RefundPreview onto the table and summary labels."""
        req_index = 0
        for i, sb in enumerate(self._spinboxes):
            item = self.items_table.item(i, 4)
            if sb is not None and item is not None:
                if sb.value() > 0:
                    line_val = preview.lines[req_index].refund_value
                    item.setText(format_currency(line_val))
                    req_index += 1
                else:
                    item.setText(format_currency(Decimal("0.00")))

        vat_note = (
            _t("refund.vat_incl_note", amount=format_currency(preview.refund_vat)) if preview.refund_vat > 0 else ""
        )
        self.lbl_refund_total.setText(f"{_t('refund.total')}  {format_currency(preview.total_refund_amount)}{vat_note}")

        give_back_parts = []
        for t in preview.tenders:
            amt = format_currency(t.amount)
            if t.kind == PaymentMethodKind.CASH:
                label = f"{_t('refund.tender_cash')} {amt}"
                if t.payment_method and t.payment_method.casefold() != "cash":
                    label = f"{t.payment_method} {amt}"
                give_back_parts.append(label)
            elif t.kind == PaymentMethodKind.CREDIT:
                give_back_parts.append(f"{_t('refund.tender_credit')} -{amt}")
            elif t.kind == PaymentMethodKind.CARD:
                give_back_parts.append(f"{t.payment_method}: {_t('refund.tender_card_note', amount=amt)}")
            elif t.kind == PaymentMethodKind.QR:
                give_back_parts.append(f"{t.payment_method}: {_t('refund.tender_qr_note', amount=amt)}")
            elif t.note:
                give_back_parts.append(t.note)
            else:
                give_back_parts.append(f"{t.payment_method} {amt}")

        give_back_text = " · ".join(give_back_parts) if give_back_parts else "—"
        if self._tender_override:
            give_back_text += f" {_t('refund.overridden_badge', tender=self._tender_override)}"
        self.lbl_give_back.setText(f"{_t('refund.give_back')}:  {give_back_text}")

        self.btn_refund.setText(_t("refund.primary", amount=format_currency(preview.total_refund_amount)))
        self.btn_refund.setEnabled(bool(preview.lines))

    def _recalculate(self) -> None:
        """Recalculate preview values from current spinbox quantities."""
        if not self.found_sale:
            return

        # Check for unselected linked extended plans using pre-built index (OPT-12)
        suggested_plans = []
        for i, sb in enumerate(self._spinboxes):
            if sb is not None and sb.value() > 0:
                line = self._refundable_lines[i]
                for j in self._plans_by_covered_item.get(line.sale_item_id, ()):
                    other_sb = self._spinboxes[j]
                    if other_sb is not None and other_sb.value() == 0:
                        other = self._refundable_lines[j]
                        suggested_plans.append(
                            f"{other.product_name} ({_t('cart.covers', default='covers')} {line.product_name})"
                        )

        if hasattr(self, "lbl_plan_suggestion"):
            if suggested_plans:
                self.lbl_plan_suggestion.setText(
                    _t(
                        "refund.suggest_plan_refund",
                        plans=", ".join(suggested_plans),
                        default=f"Note: Linked extended warranty plan available: {', '.join(suggested_plans)}. Adjust its return quantity if you wish to include it.",
                    )
                )
                self.lbl_plan_suggestion.show()
            else:
                self.lbl_plan_suggestion.hide()

        requests = self._collect_requests()
        if not requests:
            self._current_preview = None
            self._current_preview_key = None
            for i, sb in enumerate(self._spinboxes):
                item = self.items_table.item(i, 4)
                if item is not None and sb is not None:
                    item.setText(format_currency(Decimal("0.00")))
            self.lbl_refund_total.setText(f"{_t('refund.total')}: {format_currency(Decimal('0.00'))}")
            self.lbl_give_back.setText(f"{_t('refund.give_back')}: —")
            self.btn_refund.setText(_t("refund.primary", amount=format_currency(Decimal("0.00"))))
            self.btn_refund.setEnabled(False)
            return

        try:
            preview = RefundService.preview(
                self.found_sale.id,
                requests,
                tender_override=self._tender_override,
                override_reason=self._override_reason,
            )
            self._current_preview = preview
            self._current_preview_key = (
                tuple((r.sale_item_id, r.qty) for r in requests),
                self._tender_override,
                self._override_reason,
            )
            self._apply_preview_to_ui(preview)

        except Exception as e:
            logger.error("Preview failed: %s", e)
            self.btn_refund.setEnabled(False)

    def _on_change_tender(self) -> None:
        """Handle manager override of tender allocation."""
        if not self.found_sale:
            return

        authorized_user = check_permission_with_override(Permissions.SALES_REFUND_OVERRIDE_TENDER, self)
        if not authorized_user:
            return

        dlg = RefundTenderOverrideDialog(self, has_customer=bool(self.found_sale.customer_id))
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._tender_override = dlg.selected_tender
            self._override_reason = dlg.override_reason
            self._override_approver_id = authorized_user.id
            self._recalculate()

    def reject(self) -> None:
        """Prevent closing while a refund worker is actively committing."""
        if self._refunding:
            return
        self._closed = True
        super().reject()

    def closeEvent(self, event) -> None:
        """Prevent closing while a refund worker is actively committing."""
        if self._refunding:
            event.ignore()
            return
        self._closed = True
        super().closeEvent(event)

    def _set_refund_controls_enabled(self, enabled: bool) -> None:
        self.search_input.setEnabled(enabled)
        self.btn_lookup.setEnabled(enabled)
        self.items_table.setEnabled(enabled)
        self.btn_return_all.setEnabled(enabled)
        self.btn_change_tender.setEnabled(enabled)
        self.txt_reason.setEnabled(enabled)
        self.btn_cancel.setEnabled(enabled)

    def _on_refund_done(self, ok: bool, result: object, err_kind: str, err_msg: str) -> None:
        """Handle background RefundExecuteWorker completion safely on UI thread."""
        self._refunding = False
        if self._closed or self._destroyed_flag[0]:
            return
        if ok:
            # Build success text from committed result when available (D09, D10)
            if isinstance(result, RefundResult):
                done_msg = self._build_done_text(self._pending_doc_number, result.tenders, self._pending_customer_name)
            elif self._pending_tenders:
                done_msg = self._build_done_text(
                    self._pending_doc_number, self._pending_tenders, self._pending_customer_name
                )
            else:
                done_msg = refund_done_text(self._pending_doc_number, self._pending_breakdown)
            QMessageBox.information(self, _t("refund.success_title"), done_msg)
            self._closed = True
            self.accept()
        elif err_kind == "value_error":
            QMessageBox.warning(self, _t("common.validation_error"), translate_error(err_msg))
            self._set_refund_controls_enabled(True)
            self._recalculate()
        else:
            logger.error("Refund failed: %s", err_msg)
            QMessageBox.critical(self, _t("common.error"), _t("refund.error_message", error=translate_error(err_msg)))
            self._set_refund_controls_enabled(True)
            self._recalculate()

    def process_refund(self) -> None:
        """Process the refund after permission check and confirmation."""
        if not self.found_sale or self._refunding:
            return

        # Permission check
        authorized_user = check_permission_with_override(Permissions.SALES_REFUND, self)
        if not authorized_user:
            return

        requests = self._collect_requests()
        if not requests:
            # Fallback for callers setting found_sale without spinbox interaction
            fallback_reason = self.txt_reason.text().strip() or _t("refund.reason_other")
            refundable = RefundService.refundable_lines(self.found_sale.id)
            requests = [
                RefundLineRequest(sale_item_id=line.sale_item_id, qty=line.remaining_qty, reason=fallback_reason)
                for line in refundable
                if line.remaining_qty > Decimal("0.000")
            ]
        if not requests:
            QMessageBox.warning(self, _t("common.warning"), _t("refund.fully_refunded"))
            return

        # D08: Derive reason summary strictly from selected lines when free text is empty
        reason = self.txt_reason.text().strip()
        if not reason:
            selected_reasons = list(dict.fromkeys(r.reason.strip() for r in requests if r.reason and r.reason.strip()))
            reason = ", ".join(selected_reasons) if selected_reasons else _t("refund.reason_other")

        # Bulk-fetch active serials for all selected rows in a single query (OPT-48)
        from cbpos.ui.dialogs.serial_refund_selection_dialog import SerialRefundSelectionDialog

        serials_by_item = RefundService.get_active_serials_by_sale_item([r.sale_item_id for r in requests])
        for req in requests:
            active_serials = serials_by_item.get(req.sale_item_id, [])
            if active_serials:
                int_qty = int(req.qty)
                if int_qty >= len(active_serials):
                    req.selected_serials = list(active_serials[:int_qty])
                else:
                    # Partial refund of serialized units -> prompt cashier to choose
                    prod_name = ""
                    for itm in getattr(self.found_sale, "items", []):
                        if itm.id == req.sale_item_id and itm.product:
                            from cbpos.core.services.product_service import ProductService

                            prod_name = ProductService.display_name(itm.product)
                            break

                    dlg = SerialRefundSelectionDialog(
                        product_name=prod_name or _t("common.item"),
                        active_serials=active_serials,
                        required_count=int_qty,
                        parent=self,
                    )
                    if dlg.exec() != QDialog.DialogCode.Accepted:
                        return
                    req.selected_serials = dlg.get_selected_serials()

        # Always compute fresh preview and re-confirm if state changes (D09, D10)
        doc_number = self.found_sale.document_number
        customer_name = self.found_sale.customer.name if self.found_sale.customer else ""
        preview_key = (
            tuple((r.sale_item_id, r.qty) for r in requests),
            self._tender_override,
            self._override_reason,
        )

        def _preview_sig(p: RefundPreview) -> tuple:
            return (p.total_refund_amount, tuple((t.payment_method, str(t.kind), t.amount) for t in p.tenders))

        while True:
            try:
                preview = RefundService.preview(
                    self.found_sale.id,
                    requests,
                    tender_override=self._tender_override,
                    override_reason=self._override_reason,
                )
            except ValueError as e:
                QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
                self._recalculate()
                return

            self._current_preview = preview
            self._current_preview_key = preview_key
            self._apply_preview_to_ui(preview)

            reply = QMessageBox.question(
                self,
                _t("refund.confirm_title"),
                self._build_confirm_text(doc_number, preview, reason, customer_name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

            # Recheck right before dispatch; re-confirm if an intervening return changed totals/tenders (D10)
            try:
                recheck = RefundService.preview(
                    self.found_sale.id,
                    requests,
                    tender_override=self._tender_override,
                    override_reason=self._override_reason,
                )
            except ValueError as e:
                QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
                self._recalculate()
                return

            if _preview_sig(recheck) == _preview_sig(preview):
                preview = recheck
                break

        credit_rev = sum(
            (t.amount for t in preview.tenders if t.kind == PaymentMethodKind.CREDIT),
            Decimal("0.00"),
        )
        cash_back = sum(
            (t.amount for t in preview.tenders if t.kind == PaymentMethodKind.CASH),
            Decimal("0.00"),
        )
        breakdown = RefundBreakdown(
            total=preview.total_refund_amount,
            cash_back=cash_back,
            credit_reversed=credit_rev,
            customer_name=customer_name,
        )

        self._refunding = True
        self._pending_doc_number = doc_number
        self._pending_customer_name = customer_name
        self._pending_breakdown = breakdown
        self._pending_tenders = list(preview.tenders)
        self._set_refund_controls_enabled(False)
        self.btn_refund.setEnabled(False)
        self.btn_refund.setText(_t("refund.processing"))

        from cbpos.ui.workers import RefundExecuteWorker, start_background_job

        worker = RefundExecuteWorker(
            sale_id=self.found_sale.id,
            lines=requests,
            reason=reason,
            user_id=authorized_user.id,
            tender_override=self._tender_override,
            override_reason=self._override_reason,
            override_approver_id=self._override_approver_id,
            expected_total=preview.total_refund_amount,
            expected_tenders=[(t.payment_method, str(t.kind), t.amount) for t in preview.tenders],
        )
        worker.finished_result.connect(self._on_refund_done)
        start_background_job(worker)
