from decimal import Decimal, InvalidOperation

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDoubleSpinBox,
    QGridLayout,
    QLabel,
    QSpinBox,
    QWidget,
)

from cbpos.core.services.config_service import ConfigService
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t, register_language_callback


class DenominationWidget(QWidget):
    """Widget for blind cash counting.

    The list of denominations is read from the configuration service.
    It can also be passed explicitly for testing.
    """

    total_changed = pyqtSignal(Decimal)

    DEFAULT_DENOMINATIONS = [5000, 1000, 500, 100, 50, 20, 10, 5, 2, 1]

    def __init__(self, denominations: list[int] = None, parent=None):
        """Build the spin-box grid for each denomination and compute the initial total.

        Args:
            denominations: Currency denominations to count; defaults to the
                configured ``currency_denominations`` (Sri Lankan notes/coins).
            parent: Optional parent widget.
        """
        super().__init__(parent)

        # 1. Load denominations (Sri Lankan notes and coins by default, X03)
        if denominations is None:
            cfg = ConfigService.get_all()
            denominations = cfg.get(
                "currency_denominations",
                list(self.DEFAULT_DENOMINATIONS),
            )
        self.denominations = sorted(denominations, reverse=True)
        self._has_remainder = 1 not in self.denominations

        self._current_total = Decimal("0.00")
        self.counts: dict[int, QSpinBox] = {}
        self._row_totals: dict[int, QLabel] = {}

        self._build_ui()
        self.calculate_total()

    def _build_ui(self):
        layout = QGridLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(10)

        for idx, denom in enumerate(self.denominations):
            row, col = divmod(idx, 2)  # two columns
            lbl = QLabel(f"{denom:,}")
            lbl.setObjectName("DenomLabel")
            # X04: every physical denomination uses whole-unit counts.
            spin = QSpinBox()
            spin.setObjectName("DenomSpin")
            spin.setRange(0, 9999)
            spin.setSingleStep(1)
            spin.setMinimumHeight(36)
            lbl_row_total = QLabel()
            lbl_row_total.setObjectName("DenomRowTotal")
            lbl_row_total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            lbl_row_total.setMinimumWidth(80)
            spin.valueChanged.connect(self.calculate_total)
            if spin.lineEdit() is not None:
                spin.lineEdit().textChanged.connect(self.calculate_total)

            self.counts[denom] = spin
            self._row_totals[denom] = lbl_row_total

            layout.addWidget(lbl, row, col * 3)
            layout.addWidget(spin, row, col * 3 + 1)
            layout.addWidget(lbl_row_total, row, col * 3 + 2)

        # X03: separate remainder field when the smallest coin (1) is not configured.
        remainder_row = (len(self.denominations) + 1) // 2
        self._lbl_remainder = QLabel(_t("denomination.remainder"))
        self._lbl_remainder.setObjectName("DenomLabel")
        self.remainder_spin = QDoubleSpinBox()
        self.remainder_spin.setObjectName("DenomRemainderSpin")
        self.remainder_spin.setDecimals(2)
        self.remainder_spin.setRange(0.00, 999999.99)
        self.remainder_spin.setSingleStep(1.00)
        self.remainder_spin.setMinimumHeight(36)
        self._lbl_remainder_total = QLabel("0.00")
        self._lbl_remainder_total.setObjectName("DenomRowTotal")
        self._lbl_remainder_total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._lbl_remainder_total.setMinimumWidth(80)
        self.remainder_spin.valueChanged.connect(self.calculate_total)
        if self.remainder_spin.lineEdit() is not None:
            self.remainder_spin.lineEdit().textChanged.connect(self.calculate_total)
        self._lbl_remainder.setVisible(self._has_remainder)
        self.remainder_spin.setVisible(self._has_remainder)
        self._lbl_remainder_total.setVisible(self._has_remainder)
        layout.addWidget(self._lbl_remainder, remainder_row, 0)
        layout.addWidget(self.remainder_spin, remainder_row, 1)
        layout.addWidget(self._lbl_remainder_total, remainder_row, 2)

        # Grand total label (spans both columns)
        self.lbl_grand_total = QLabel("0.00")
        self.lbl_grand_total.setObjectName("DenomGrandTotalValue")
        self.lbl_grand_total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        total_row = remainder_row + 1
        self._lbl_grand_total_label = QLabel(_t("denomination.grand_total"))
        self._lbl_grand_total_label.setObjectName("DenomGrandTotalLabel")
        layout.addWidget(self._lbl_grand_total_label, total_row, 0, 1, 2)
        layout.setRowMinimumHeight(total_row, 44)

        register_language_callback(self._retranslate_ui, owner=self)
        layout.addWidget(self.lbl_grand_total, total_row, 2, 1, 4)

    def _retranslate_ui(self) -> None:
        self._lbl_remainder.setText(_t("denomination.remainder"))
        self._lbl_grand_total_label.setText(_t("denomination.grand_total"))

    def _spin_int_count(self, spin: QSpinBox) -> int:
        le = spin.lineEdit()
        if le is not None:
            text = le.text().strip()
            if not text:
                return 0
            if text.isascii() and text.isdigit():
                return min(max(int(text), spin.minimum()), spin.maximum())
        return int(spin.value())

    def _remainder_decimal(self) -> Decimal:
        if not self._has_remainder:
            return Decimal("0.00")
        le = self.remainder_spin.lineEdit()
        if le is not None:
            text = le.text().strip().replace(",", "")
            if not text:
                return Decimal("0.00")
            if text.isascii():
                try:
                    val = Decimal(text)
                    if val.is_finite() and val >= Decimal("0"):
                        return round_money(val)
                except InvalidOperation:
                    pass
            return Decimal("0.00")
        return round_money(Decimal(f"{self.remainder_spin.value():.2f}"))

    def calculate_total(self):
        """Recompute the grand total from all spin-box counts, update the
        per-row and grand total labels, and emit ``total_changed`` when changed.
        """
        total = Decimal("0.00")

        for denom, spin in self.counts.items():
            count = Decimal(self._spin_int_count(spin))
            subtotal = round_money(count * Decimal(denom))
            total += subtotal

            # update per-row total label
            self._row_totals[denom].setText(f"{subtotal:,.2f}")

        remainder = self._remainder_decimal()
        total = round_money(total + remainder)
        self._lbl_remainder_total.setText(f"{remainder:,.2f}")

        changed = total != self._current_total
        self._current_total = total
        self.lbl_grand_total.setText(f"{total:,.2f}")
        if changed:
            self.total_changed.emit(total)

    def get_total(self) -> Decimal:
        """Return the last-computed total."""
        return self._current_total
