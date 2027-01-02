import logging
from decimal import Decimal

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.printer_service import PrinterService
from cbpos.core.services.shift_service import ShiftExpectedCashChangedError, ShiftService
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.denomination_widget import DenominationWidget
from cbpos.ui.widgets.wheel_guard import install_wheel_guard
from cbpos.ui.workers import BackupWorker

logger = logging.getLogger(__name__)


class ShiftClosingDialog(QDialog):
    """Wizard that guides the user through end-of-day cash reconciliation."""

    REASON_CATEGORIES = ["TILL_ERROR", "MISCOUNTED", "UNEXPLAINED_SHORTAGE", "OTHER"]

    def __init__(self, shift_id: int, parent=None):
        """Build the dialog and load the sales/cash summary for `shift_id`."""
        super().__init__(parent)
        self.shift_id = shift_id
        self.shift_service = ShiftService()
        self.counted_cash = Decimal("0.00")
        self.summary = None
        self._summary_available = False
        self._summary_error: str | None = None
        self._reviewed_expected_cash: Decimal | None = None
        self._final_summary: dict | None = None  # set once the shift is closed
        self._print_job_id: str | None = None
        PrintWorker.instance().job_result.connect(self._on_z_report_job_result)

        self.setWindowTitle(_t("shift_closing.title"))
        self.setMinimumSize(800, 600)
        self.resize(800, 600)
        self._init_ui()
        self._load_data()
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

    def _init_ui(self):
        layout = QVBoxLayout(self)

        # Header
        self.lbl_step = QLabel(_t("shift_closing.step1_count"))
        self.lbl_step.setObjectName("stepHeader")
        layout.addWidget(self.lbl_step)

        # Inline banner when expected shift summary is unavailable (X05)
        self._summary_error_bar = QWidget()
        error_layout = QHBoxLayout(self._summary_error_bar)
        error_layout.setContentsMargins(0, 0, 0, 0)
        self.lbl_summary_status = QLabel("")
        self.lbl_summary_status.setProperty("class", "danger")
        self.lbl_summary_status.setWordWrap(True)
        self.btn_retry_summary = QPushButton(_t("common.retry"))
        self.btn_retry_summary.setProperty("class", "secondary")
        self.btn_retry_summary.clicked.connect(self._load_data)
        error_layout.addWidget(self.lbl_summary_status, 1)
        error_layout.addWidget(self.btn_retry_summary)
        self._summary_error_bar.setVisible(False)
        layout.addWidget(self._summary_error_bar)

        # Stacked wizard pages
        self.stack = QStackedWidget()
        # ---- Page 1 - cash count -----------------------------------------
        self.page_count = QWidget()
        count_layout = QVBoxLayout(self.page_count)
        self.denomination_widget = DenominationWidget()
        self.denomination_widget.total_changed.connect(self._update_counted_cash)
        count_layout.addWidget(self.denomination_widget)
        self.stack.addWidget(self.page_count)

        # ---- Page 2 - review ---------------------------------------------
        self.page_review = QWidget()
        review_layout = QVBoxLayout(self.page_review)

        self.lbl_expected = QLabel(_t("shift_closing.expected", amount="0.00"))
        self.lbl_actual = QLabel(_t("shift_closing.actual", amount="0.00"))
        self.lbl_variance = QLabel(_t("shift_closing.variance", amount="0.00"))
        for lbl in (self.lbl_expected, self.lbl_actual, self.lbl_variance):
            lbl.setObjectName("reviewLabel")
            review_layout.addWidget(lbl)

        review_layout.addWidget(QLabel(_t("shift_closing.variance_reason_label")))

        self.combo_reason_category = QComboBox()
        for category in self.REASON_CATEGORIES:
            self.combo_reason_category.addItem(_t(f"shift_closing.reason_category.{category.lower()}"), category)
        review_layout.addWidget(self.combo_reason_category)

        self.txt_reason = QTextEdit()
        self.txt_reason.setPlaceholderText(_t("shift_closing.reason_placeholder"))
        review_layout.addWidget(self.txt_reason)

        self.stack.addWidget(self.page_review)

        layout.addWidget(self.stack)

        # Footer buttons
        btn_layout = QHBoxLayout()
        self.btn_cancel = QPushButton(_t("common.cancel"))
        self.btn_cancel.setObjectName("BtnCancel")
        self.btn_cancel.setProperty("class", "secondary")
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_back = QPushButton(_t("common.back"))
        self.btn_back.setProperty("class", "secondary")
        self.btn_back.setEnabled(False)
        self.btn_back.clicked.connect(self._prev_step)

        self.btn_next = QPushButton(_t("common.next"))
        self.btn_next.clicked.connect(self._next_step)

        btn_layout.addWidget(self.btn_cancel)
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_back)
        btn_layout.addWidget(self.btn_next)

        layout.addLayout(btn_layout)

    def _load_data(self):
        try:
            summary = self.shift_service.get_shift_summary(self.shift_id)
            if not summary or summary.get("expected_cash") is None:
                raise ValueError(_t("common.na"))
        except Exception as e:
            logger.exception("Failed to load shift summary: %s", e)
            self.summary = None
            self._summary_available = False
            self._summary_error = translate_error(str(e))
            self._reviewed_expected_cash = None
            self.lbl_summary_status.setText(self._summary_error or _t("common.na"))
            self._summary_error_bar.setVisible(True)
            self._refresh_review_labels()
            if self.stack.currentIndex() == 1:
                self.btn_next.setEnabled(False)
            return

        self.summary = summary
        self._summary_available = True
        self._summary_error = None
        self._summary_error_bar.setVisible(False)
        self.btn_next.setEnabled(True)
        if self.stack.currentIndex() == 1:
            self._reviewed_expected_cash = round_money(self.summary["expected_cash"])
            self._refresh_review_labels()

    def _refresh_review_labels(self) -> None:
        """Render expected, actual, and variance labels without coercing unavailable to zero."""
        actual_text = f"{self.counted_cash:,.2f}" if self.counted_cash is not None else _t("common.na")
        self.lbl_actual.setText(_t("shift_closing.actual", amount=actual_text))

        if not self._summary_available or self.summary is None or self.summary.get("expected_cash") is None:
            unavailable = _t("common.na")
            self.lbl_expected.setText(_t("shift_closing.expected", amount=unavailable))
            self.lbl_variance.setText(_t("shift_closing.variance", amount=unavailable))
            self.lbl_variance.setProperty("variance", "negative")
            refresh_style(self.lbl_variance)
            return

        expected = round_money(self.summary["expected_cash"])
        self.lbl_expected.setText(_t("shift_closing.expected", amount=f"{expected:,.2f}"))
        if self.counted_cash is None:
            self.lbl_variance.setText(_t("shift_closing.variance", amount=_t("common.na")))
            self.lbl_variance.setProperty("variance", "negative")
        else:
            variance = round_money(self.counted_cash - expected)
            self.lbl_variance.setText(_t("shift_closing.variance", amount=f"{variance:,.2f}"))
            self.lbl_variance.setProperty(
                "variance",
                "negative" if variance < 0 else "positive",
            )
        refresh_style(self.lbl_variance)

    def _update_counted_cash(self, total: Decimal):
        self.counted_cash = total

    def _next_step(self):
        current = self.stack.currentIndex()
        if current == 0:  # move to review page
            if not self._summary_available:
                self._load_data()
                if not self._summary_available:
                    return
            self.stack.setCurrentIndex(1)
            self.btn_back.setEnabled(True)
            self.btn_next.setText(_t("shift_closing.close_and_print"))
            self.btn_next.setEnabled(self._summary_available)
            self.lbl_step.setText(_t("shift_closing.step2_review"))
            self._reviewed_expected_cash = round_money(self.summary["expected_cash"])
            self._refresh_review_labels()

        elif current == 1:  # close shift
            self._close_shift()

    def _prev_step(self):
        self.stack.setCurrentIndex(0)
        self.btn_back.setEnabled(False)
        self.btn_next.setEnabled(True)
        self.btn_next.setText(_t("common.next"))
        self.lbl_step.setText(_t("shift_closing.step1_count"))

    def _close_shift(self):
        if not self._summary_available or self.summary is None or self.summary.get("expected_cash") is None:
            QMessageBox.warning(
                self,
                _t("common.warning"),
                self._summary_error or _t("common.na"),
            )
            return

        if self.counted_cash is None:
            QMessageBox.warning(
                self,
                _t("common.warning"),
                _t("common.na"),
            )
            return

        reviewed_expected = (
            self._reviewed_expected_cash
            if self._reviewed_expected_cash is not None
            else round_money(self.summary["expected_cash"])
        )
        variance = round_money(self.counted_cash - reviewed_expected)
        reason = self.txt_reason.toPlainText().strip()

        if variance != 0 and not reason:
            QMessageBox.warning(
                self,
                _t("common.warning"),
                _t("shift_closing.reason_required"),
            )
            return

        reason_category = self.combo_reason_category.currentData() if variance != 0 else None

        try:
            final_summary = self.shift_service.close_shift(
                self.shift_id,
                self.counted_cash,
                reason,
                reason_category,
                expected_cash=reviewed_expected,
            )
        except ShiftExpectedCashChangedError as e:
            # X02: return/stay on review with live expected cash and variance before closing.
            self.summary = e.summary
            self._summary_available = True
            self._reviewed_expected_cash = e.actual_expected_cash
            self.stack.setCurrentIndex(1)
            self.btn_back.setEnabled(True)
            self.btn_next.setEnabled(True)
            self.btn_next.setText(_t("shift_closing.close_and_print"))
            self.lbl_step.setText(_t("shift_closing.step2_review"))
            self._refresh_review_labels()
            QMessageBox.warning(
                self,
                _t("common.warning"),
                _t(
                    "shift_closing.expected_cash_changed",
                    old=f"{e.expected_cash:,.2f}",
                    new=f"{e.actual_expected_cash:,.2f}",
                ),
            )
            return
        except Exception as e:
            logger.exception("Failed to close shift: %s", e)
            QMessageBox.critical(
                self, _t("common.error"), _t("shift_closing.close_failed", error=translate_error(str(e)))
            )
            return

        # The shift is closed from here on: no going back, no cancelling.
        self._final_summary = final_summary
        self.btn_back.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self._print_z_report()

    # ── Z-Report printing (#682) ─────────────────────────────────

    def _print_z_report(self) -> None:
        """Queue the Z-Report and wait for the printer's real outcome."""
        self.btn_next.setEnabled(False)
        self.btn_next.setText(_t("shift_closing.printing_z_report"))
        try:
            self._print_job_id = PrinterService.print_shift_report(self._final_summary)
        except Exception as e:
            logger.error("Z-Report could not be built: %s", e)
            self._on_z_report_error(str(e))

    def _disconnect_print_signals(self, worker: PrintWorker) -> None:
        pass

    def _on_z_report_job_result(self, job_id: str, ok: bool, message: str) -> None:
        """Called once the queued print job actually finishes."""
        if self._print_job_id is None or job_id != self._print_job_id:
            return
        self._print_job_id = None
        if ok:
            self._on_z_report_printed()
        else:
            self._on_z_report_error(message)

    def _on_z_report_printed(self) -> None:
        QMessageBox.information(self, _t("common.success"), _t("shift_closing.closed_success"))
        self._finish()

    def _on_z_report_error(self, message: str) -> None:
        logger.error("Z-Report print failed: %s", message)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(_t("shift_closing.z_report_print_title"))
        box.setText(_t("shift_closing.z_report_print_failed", error=message))
        retry_btn = box.addButton(_t("shift_closing.z_report_retry"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(_t("shift_closing.z_report_skip"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == retry_btn:
            self._print_z_report()
        else:
            self._finish()

    def _finish(self) -> None:
        """Offer a backup, then close. accept() waits for an async backup."""
        if not self._offer_backup():
            self.accept()

    def reject(self) -> None:
        """Esc / Cancel can't dismiss the dialog once the shift is closed."""
        if self._final_summary is not None:
            return
        super().reject()

    def _offer_backup(self) -> bool:
        """Prompt user to create a backup after closing the shift.

        Returns:
            True if an async backup was started (caller should NOT call accept()),
            False if no backup is running (caller should call accept()).
        """
        reply = QMessageBox.question(
            self,
            _t("shift_closing.backup"),
            _t("shift_closing.backup_prompt"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False

        from PyQt6.QtWidgets import QFileDialog

        from cbpos.core.services.backup_service import BackupService
        from cbpos.ui.dialogs.backup_password_dialog import ensure_backup_password

        password = ensure_backup_password(self)
        if not password:
            return False

        default_dir = BackupService.get_default_backup_dir()
        chosen_dir = QFileDialog.getExistingDirectory(self, _t("shift_closing.choose_backup_location"), default_dir)
        if not chosen_dir:
            return False

        self.btn_cancel.setEnabled(False)
        self.btn_next.setEnabled(False)
        self.btn_next.setText(_t("shift_closing.creating_backup"))
        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))

        self._backup_worker = BackupWorker(chosen_dir, password)
        self._backup_worker.result.connect(self._on_backup_finished)
        self._backup_worker.error.connect(self._on_backup_error)
        self._backup_worker.start()
        return True

    def _on_backup_finished(self, backup_path: str) -> None:
        QApplication.restoreOverrideCursor()
        QMessageBox.information(
            self,
            _t("shift_closing.backup_complete"),
            _t("shift_closing.backup_saved", path=backup_path),
        )
        self.accept()

    def _on_backup_error(self, error_msg: str) -> None:
        QApplication.restoreOverrideCursor()
        QMessageBox.critical(self, _t("shift_closing.backup_failed"), _t("shift_closing.backup_error", error=error_msg))
        self.accept()
