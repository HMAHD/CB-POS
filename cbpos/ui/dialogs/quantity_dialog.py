from decimal import Decimal, InvalidOperation

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from cbpos.i18n import _t
from cbpos.ui.widgets.dialog_footer import make_dialog_footer


class QuantityDialog(QDialog):
    """Prompt for quantity when adding a product to the cart."""

    def __init__(self, product, parent=None, initial_qty: Decimal = None):
        """Build the quantity prompt for `product`, pre-filled with `initial_qty` (default 1)."""
        super().__init__(parent)
        self.setWindowTitle(_t("quantity.title"))
        self.setObjectName("QuantityDialog")
        self.setFixedWidth(340)
        self.setMinimumHeight(220)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(24, 20, 24, 20)

        # Product name
        from cbpos.core.services.product_service import ProductService

        self.lbl_product = QLabel(ProductService.display_name(product))
        self.lbl_product.setObjectName("QtyProductName")
        self.lbl_product.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_product.setWordWrap(True)
        layout.addWidget(self.lbl_product)

        # Quantity input with unit hint
        unit_abbr = ""
        if hasattr(product, "unit") and product.unit:
            unit_abbr = product.unit.abbreviation or ""

        initial_text = format(initial_qty.quantize(Decimal("0.001")), "f") if initial_qty is not None else "1"
        self.qty_input = QLineEdit(initial_text)
        self.qty_input.setObjectName("QtyInput")
        self.qty_input.setMinimumHeight(44)
        self.qty_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if unit_abbr:
            self.qty_input.setPlaceholderText(_t("quantity.placeholder_example", abbr=unit_abbr))
        from PyQt6.QtGui import QDoubleValidator

        validator = QDoubleValidator(0.001, 999999999.0, 3, self)
        self.qty_input.setValidator(validator)
        self.qty_input.selectAll()
        layout.addWidget(self.qty_input)

        if unit_abbr:
            lbl_unit = QLabel(_t("quantity.unit_hint", abbr=unit_abbr))
            lbl_unit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_unit.setObjectName("QtyUnitHint")
            layout.addWidget(lbl_unit)

        # OK / Cancel
        footer_layout, self.btn_ok, self.btn_cancel = make_dialog_footer(
            primary_key="common.ok",
            on_primary=self.accept,
            on_cancel=self.reject,
            primary_object_name="BtnOk",
        )
        layout.addLayout(footer_layout)

        # Own shortcuts bound to this dialog — takes priority over parent shortcuts
        QShortcut(QKeySequence(Qt.Key.Key_Return), self).activated.connect(self.accept)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self).activated.connect(self.accept)

        # Focus the input
        self.qty_input.setFocus()

        # Disable parent Enter shortcuts while this dialog is open
        self._disabled_shortcuts: list[QShortcut] = []
        if parent is not None:
            for attr_name in ("shortcut_enter", "shortcut_num_enter"):
                shortcut = getattr(parent, attr_name, None)
                if shortcut and shortcut.isEnabled():
                    shortcut.setEnabled(False)
                    self._disabled_shortcuts.append(shortcut)

    def done(self, result: int) -> None:
        """Re-enable parent shortcuts before closing."""
        for shortcut in self._disabled_shortcuts:
            shortcut.setEnabled(True)
        self._disabled_shortcuts.clear()
        super().done(result)

    def _parsed_quantity(self):
        """Return the entered quantity as Decimal, or None if not a positive number."""
        text = self.qty_input.text().strip()
        try:
            qty = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
        return qty if qty > 0 else None

    def accept(self):
        """Reject the input with a warning if the quantity isn't a positive number, else accept."""
        if self._parsed_quantity() is None:
            QMessageBox.warning(
                self,
                _t("quantity.invalid_title"),
                _t("quantity.invalid_message"),
            )
            return
        super().accept()

    def get_quantity(self) -> Decimal:
        """Return the entered quantity as Decimal.

        Only meaningful after accept() -- callers read this from an
        accepted (exec() returned True) dialog, so the value is already
        known to be a positive number.
        """
        return self._parsed_quantity() or Decimal("1")
