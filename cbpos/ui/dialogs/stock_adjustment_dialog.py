from decimal import Decimal
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QRadioButton,
    QVBoxLayout,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Product
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.inventory_service import InventoryService
from cbpos.core.utils.permission_helper import check_permission_with_override
from cbpos.i18n import _t, t_or
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.wheel_guard import install_wheel_guard


class StockAdjustmentDialog(QDialog):
    """Dialog to record a manual stock quantity change (damage, theft, expiry, correction, etc.)."""

    def __init__(
        self,
        product: Product,
        inventory_service: InventoryService | None = None,
        parent=None,
        batch_id: int | None = None,
        default_reason: str | None = None,
    ):
        """Build the dialog for adjusting stock of `product`."""
        super().__init__(parent)
        self.setObjectName("StockAdjustmentDialog")
        self.product = product
        self.inventory_service = inventory_service or InventoryService()
        self.initial_batch_id = batch_id
        self.default_reason = default_reason
        self.cmb_batch: QComboBox | None = None
        self._batch_qty_map: dict[int, Decimal] = {}
        self.committed_balance: Decimal | None = None

        self.setWindowTitle(_t("stock_adjust.title", name=product.name_en))
        self.setMinimumWidth(440)
        self.init_ui()
        install_wheel_guard(self)

    def _format_qty(self, qty: Decimal) -> str:
        """Format stock quantity with 3 decimal places if weighted, else integer."""
        if self.product.is_weighted:
            return f"{qty:.3f}"
        return f"{qty:.0f}"

    def init_ui(self):
        """Build form fields, preview label, and footer buttons."""
        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.setContentsMargins(20, 20, 20, 20)

        # In stock header
        self.lbl_in_stock = QLabel(_t("stock_adjust.in_stock", qty=self._format_qty(self.product.stock_qty)))
        self.lbl_in_stock.setObjectName("StockAdjustInStock")
        self.lbl_in_stock.setProperty("class", "metric-value")
        layout.addWidget(self.lbl_in_stock)

        form_layout = QFormLayout()
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form_layout.setSpacing(12)

        # Mode row: (•) Remove  ( ) Add   Quantity: [ 2 ]
        mode_qty_layout = QHBoxLayout()
        mode_qty_layout.setSpacing(12)

        self.mode_group = QButtonGroup(self)
        self.radio_remove = QRadioButton(_t("stock_adjust.remove"))
        self.radio_remove.setObjectName("RadioRemove")
        self.radio_remove.setChecked(True)
        self.radio_add = QRadioButton(_t("stock_adjust.add"))
        self.radio_add.setObjectName("RadioAdd")

        self.mode_group.addButton(self.radio_remove)
        self.mode_group.addButton(self.radio_add)
        mode_qty_layout.addWidget(self.radio_remove)
        mode_qty_layout.addWidget(self.radio_add)
        mode_qty_layout.addSpacing(16)

        lbl_qty = QLabel(_t("stock_adjust.quantity") + ":")
        mode_qty_layout.addWidget(lbl_qty)

        self.qty_spin = QDoubleSpinBox()
        self.qty_spin.setObjectName("QtySpin")
        if self.product.is_weighted:
            self.qty_spin.setDecimals(3)
            self.qty_spin.setSingleStep(0.100)
            self.qty_spin.setRange(0.001, 999999.0)
            self.qty_spin.setValue(1.0)
        else:
            self.qty_spin.setDecimals(0)
            self.qty_spin.setSingleStep(1.0)
            self.qty_spin.setRange(1.0, 999999.0)
            self.qty_spin.setValue(1.0)
        self.qty_spin.setFixedWidth(110)
        mode_qty_layout.addWidget(self.qty_spin)
        mode_qty_layout.addStretch()

        form_layout.addRow("", mode_qty_layout)

        # Batch combo if product tracks batches (#926)
        if getattr(self.product, "tracks_batches", False):
            self.cmb_batch = QComboBox()
            self.cmb_batch.setObjectName("CmbBatch")
            self._reload_batches(initial=True)
            self.cmb_batch.currentIndexChanged.connect(self._update_preview)
            form_layout.addRow(_t("stock_adjust.batch", default="Batch / Lot") + ":", self.cmb_batch)

        # Reason combo
        self.cmb_reason = QComboBox()
        self.cmb_reason.setObjectName("CmbReason")
        self.cmb_reason.addItem(_t("stock_adjust.reason_damaged"), "DAMAGED")
        self.cmb_reason.addItem(_t("stock_adjust.reason_expired"), "EXPIRED")
        self.cmb_reason.addItem(_t("stock_adjust.reason_theft"), "THEFT")
        self.cmb_reason.addItem(_t("stock_adjust.reason_found"), "FOUND")
        self.cmb_reason.addItem(_t("stock_adjust.reason_correction"), "CORRECTION")
        self.cmb_reason.addItem(_t("stock_adjust.reason_other"), "OTHER")
        if self.default_reason:
            r_idx = self.cmb_reason.findData(self.default_reason)
            if r_idx >= 0:
                self.cmb_reason.setCurrentIndex(r_idx)
        form_layout.addRow(_t("stock_adjust.reason") + ":", self.cmb_reason)

        # Note field
        self.txt_note = QLineEdit()
        self.txt_note.setObjectName("TxtNote")
        self.txt_note.setPlaceholderText(_t("stock_adjust.note"))
        form_layout.addRow(_t("stock_adjust.note") + ":", self.txt_note)

        # Live preview
        self.lbl_will_be = QLabel()
        self.lbl_will_be.setObjectName("LblWillBe")
        form_layout.addRow("", self.lbl_will_be)

        # Warning label
        self.lbl_warning = QLabel()
        self.lbl_warning.setObjectName("LblWarning")
        self.lbl_warning.setWordWrap(True)
        self.lbl_warning.hide()
        form_layout.addRow(self.lbl_warning)

        layout.addLayout(form_layout)

        # Connect signals for live updates
        self.radio_remove.toggled.connect(self._on_mode_changed)
        self.qty_spin.valueChanged.connect(self._update_preview)
        self.cmb_reason.currentIndexChanged.connect(self._on_reason_changed)

        self._update_preview()

        # Dialog footer
        footer_layout, self.btn_save, self.btn_cancel = make_dialog_footer(
            primary_key="stock_adjust.save",
            on_primary=self.save_adjustment,
            cancel_key="common.cancel",
            on_cancel=self.reject,
            primary_object_name="BtnSave",
            cancel_object_name="BtnCancel",
        )
        layout.addLayout(footer_layout)

        # Initial focus
        self.qty_spin.setFocus()
        self.qty_spin.selectAll()

    def _reload_batches(self, *, initial: bool = False) -> None:
        """Populate batch selector: include depleted active lots for additions only (D22)."""
        if self.cmb_batch is None:
            return
        from cbpos.core.services.batch_service import BatchService

        target_batch_id = self.initial_batch_id if initial else self.cmb_batch.currentData()
        include_zero = self.radio_add.isChecked()
        batches = BatchService.get_batches_for_product(self.product.id, include_zero_stock=include_zero)
        self._batch_qty_map = {b.id: Decimal(str(b.qty_on_hand or 0)) for b in batches}

        self.cmb_batch.blockSignals(True)
        try:
            self.cmb_batch.clear()
            self.cmb_batch.addItem(_t("stock_adjust.select_batch", default="-- Select Batch --"), None)
            selected_idx = 0
            for idx, b in enumerate(batches, start=1):
                b_str = b.batch_no or "-"
                exp_str = f"Exp: {b.expiry_date.strftime('%Y-%m-%d')}" if b.expiry_date else "No Exp"
                qty_str = f"Qty: {b.qty_on_hand}"
                self.cmb_batch.addItem(f"{b_str} ({exp_str}, {qty_str})", b.id)
                if target_batch_id and b.id == target_batch_id:
                    selected_idx = idx
            if len(batches) == 1 and not target_batch_id:
                selected_idx = 1
            self.cmb_batch.setCurrentIndex(selected_idx)
        finally:
            self.cmb_batch.blockSignals(False)

    def _on_mode_changed(self) -> None:
        """Refresh eligible batches and projected balance when switching Add/Remove."""
        self._reload_batches()
        self._update_preview()

    def _refresh_product_if_stale(self) -> bool:
        """Reload product snapshot when DB version changed; return True if refreshed (D29)."""
        fresh = self.inventory_service.get_product(self.product.id)
        if fresh is None:
            return False
        fresh_version = getattr(fresh, "version_id", None)
        fresh_stock = getattr(fresh, "stock_qty", None)
        if not isinstance(fresh_version, int) or isinstance(fresh_version, bool):
            return False
        if not isinstance(fresh_stock, (Decimal, int)) or isinstance(fresh_stock, bool):
            return False

        current_version = getattr(self.product, "version_id", None)
        if current_version is None or fresh_version == current_version:
            return False

        self.product = fresh
        self.lbl_in_stock.setText(_t("stock_adjust.in_stock", qty=self._format_qty(Decimal(str(fresh_stock)))))
        self._reload_batches()
        self._update_preview()
        return True

    def _on_reason_changed(self):
        """Update placeholder or validation indicator when reason changes."""
        reason_code = self.cmb_reason.currentData()
        if reason_code == "OTHER":
            self.txt_note.setPlaceholderText(_t("stock_adjust.note_required"))
        else:
            self.txt_note.setPlaceholderText(_t("stock_adjust.note"))

    def _update_preview(self):
        """Update the live preview of the resulting stock quantity."""
        qty = Decimal(str(self.qty_spin.value()))
        delta = -qty if self.radio_remove.isChecked() else qty
        new_qty = self.product.stock_qty + delta
        self.lbl_will_be.setText(_t("stock_adjust.will_be", qty=self._format_qty(new_qty)))

        allow_negative = bool(ConfigService.get("allow_negative_stock"))
        batch_negative = False
        if self.cmb_batch is not None and delta < 0 and not allow_negative:
            bid = self.cmb_batch.currentData()
            if bid is not None and bid in self._batch_qty_map:
                batch_negative = (self._batch_qty_map[bid] + delta) < 0

        if (new_qty < 0 or batch_negative) and not allow_negative:
            self.lbl_warning.setText(_t("stock_adjust.negative_blocked"))
            self.lbl_warning.show()
        else:
            self.lbl_warning.setText("")
            self.lbl_warning.hide()

    def save_adjustment(self):
        """Validate input, verify permission with override, and perform the adjustment."""
        reason_code = self.cmb_reason.currentData()
        note = self.txt_note.text().strip()

        if reason_code == "OTHER" and not note:
            QMessageBox.warning(self, _t("common.validation_error"), _t("stock_adjust.note_required"))
            self.txt_note.setFocus()
            return

        qty = Decimal(str(self.qty_spin.value()))
        if qty <= 0:
            QMessageBox.warning(self, _t("common.validation_error"), _t("stock_adjustment.invalid_amount"))
            self.qty_spin.setFocus()
            return

        # D29: Refresh projected balance if stock version changed since dialog opened
        if self._refresh_product_if_stale():
            QMessageBox.warning(
                self,
                _t("common.warning", default="Warning"),
                t_or(
                    "stock_adjust.stock_changed_refresh",
                    "Stock changed since this dialog opened. The projected balance has been refreshed — please review and save again.",
                ),
            )
            return

        qty_change = -qty if self.radio_remove.isChecked() else qty
        new_qty = self.product.stock_qty + qty_change

        allow_negative = bool(ConfigService.get("allow_negative_stock"))
        if new_qty < 0 and not allow_negative:
            QMessageBox.warning(self, _t("common.validation_error"), _t("stock_adjust.negative_blocked"))
            return

        if getattr(self.product, "tracks_batches", False):
            selected_batch_id = self.cmb_batch.currentData() if self.cmb_batch else None
            if selected_batch_id is None:
                QMessageBox.warning(
                    self,
                    _t("common.validation_error"),
                    _t("stock_adjust.batch_required", default="Please select a batch for batch-tracked products."),
                )
                return
            if qty_change < 0 and not allow_negative:
                avail = self._batch_qty_map.get(selected_batch_id)
                if avail is not None and (avail + qty_change) < 0:
                    QMessageBox.warning(self, _t("common.validation_error"), _t("stock_adjust.negative_blocked"))
                    return

        # Check permission with manager override
        user = check_permission_with_override(Permissions.INVENTORY_STOCK_ADJUST, self)
        if not user:
            return

        try:
            selected_batch_id = self.cmb_batch.currentData() if self.cmb_batch else None
            kwargs: dict[str, Any] = {
                "product_id": self.product.id,
                "qty_change": qty_change,
                "reason": reason_code,
                "user_id": user.id,
                "note": note,
            }
            if selected_batch_id is not None:
                kwargs["batch_id"] = selected_batch_id
            movement = self.inventory_service.adjust_stock(**kwargs)
            committed = getattr(movement, "balance_after", None)
            if isinstance(committed, Decimal):
                self.committed_balance = committed
                self.product.stock_qty = committed
                self.lbl_in_stock.setText(_t("stock_adjust.in_stock", qty=self._format_qty(committed)))
                self.lbl_will_be.setText(_t("stock_adjust.will_be", qty=self._format_qty(committed)))
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, _t("common.error"), str(e))
