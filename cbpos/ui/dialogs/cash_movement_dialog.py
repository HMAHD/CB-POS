from decimal import Decimal

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from cbpos.core.services.shift_service import VALID_CASH_MOVEMENT_TYPES, parse_currency_amount
from cbpos.i18n import _t


class CashMovementDialog(QDialog):
    """Dialog for recording a manual cash drawer movement (cash in/out) with amount and reason."""

    def __init__(self, movement_type="IN", parent=None):
        """Initialize the dialog for the given movement type ("IN" or "OUT")."""
        super().__init__(parent)
        self.movement_type = movement_type
        self.setObjectName("CashMovementDialog")
        kind = "in" if movement_type == "IN" else "out"
        self.setWindowTitle(_t(f"cash_movement.title_{kind}"))
        self.setMinimumSize(400, 250)
        self.init_ui()

        self.amount = Decimal("0.00")
        self.reason = ""

    def init_ui(self):
        """Build the amount, reason, and save/cancel controls."""
        layout = QVBoxLayout(self)

        # Title
        kind = "in" if self.movement_type == "IN" else "out"
        title = QLabel(_t(f"cash_movement.record_title_{kind}"))
        title.setProperty("class", "credit" if self.movement_type == "IN" else "debit")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        layout.addSpacing(20)

        # Amount
        lbl_amount = QLabel(_t("cash_movement.amount"))
        self.txt_amount = QLineEdit()
        self.txt_amount.setPlaceholderText("0.00")
        self.txt_amount.textChanged.connect(self._update_parsed_preview)
        layout.addWidget(lbl_amount)
        layout.addWidget(self.txt_amount)

        # C15: show parsed amount live before confirmation
        self.lbl_parsed_amount = QLabel("")
        self.lbl_parsed_amount.setObjectName("CashMovementParsedPreview")
        self.lbl_parsed_amount.setProperty("class", "muted")
        layout.addWidget(self.lbl_parsed_amount)

        # Reason
        lbl_reason = QLabel(_t("cash_movement.reason"))
        self.txt_reason = QLineEdit()
        self.txt_reason.setPlaceholderText(_t("cash_movement.reason_placeholder"))
        layout.addWidget(lbl_reason)
        layout.addWidget(self.txt_reason)

        layout.addStretch()

        # Buttons
        btn_layout = QHBoxLayout()

        self.btn_save = QPushButton(_t("common.save"))
        self.btn_save.clicked.connect(self.validate_and_save)
        self.btn_save.setProperty("class", "accent")
        btn_layout.addWidget(self.btn_save)

        self.btn_cancel = QPushButton(_t("common.cancel"))
        self.btn_cancel.setObjectName("BtnCancel")
        self.btn_cancel.setProperty("class", "secondary")
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel)

        layout.addLayout(btn_layout)

    def _update_parsed_preview(self, text: str) -> None:
        raw = text.strip()
        if not raw:
            self.lbl_parsed_amount.setText("")
            return
        try:
            amount = parse_currency_amount(raw)
            if amount <= Decimal("0.00"):
                raise ValueError("Amount must be positive")
        except ValueError:
            self.lbl_parsed_amount.setText(_t("cash_movement.invalid_amount"))
            return
        self.lbl_parsed_amount.setText(f"{_t('common.preview')} {amount:,.2f}")

    def validate_and_save(self):
        """Validate the movement type, currency syntax, positive amount, and trimmed reason."""
        movement_type = str(self.movement_type or "").strip().upper()
        if movement_type not in VALID_CASH_MOVEMENT_TYPES:
            QMessageBox.warning(self, _t("cash_movement.input_error"), _t("cash_movement.invalid_amount"))
            return

        amount_text = self.txt_amount.text().strip()
        reason = self.txt_reason.text().strip()

        if not amount_text:
            QMessageBox.warning(self, _t("cash_movement.input_error"), _t("cash_movement.enter_amount"))
            return

        try:
            amount = parse_currency_amount(amount_text)
            if amount <= Decimal("0.00"):
                raise ValueError("Amount must be positive")
        except ValueError:
            QMessageBox.warning(self, _t("cash_movement.input_error"), _t("cash_movement.invalid_amount"))
            return

        if not reason:
            QMessageBox.warning(self, _t("cash_movement.input_error"), _t("cash_movement.enter_reason"))
            return

        self.movement_type = movement_type
        self.amount = amount
        self.reason = reason
        self.accept()
