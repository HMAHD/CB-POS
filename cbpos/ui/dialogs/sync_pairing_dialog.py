"""Dialog for LAN Sync TLS certificate fingerprint verification and pairing (#800)."""

import json
import logging

from PyQt6 import sip
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.logging_service import LoggingService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.i18n import _t
from cbpos.infrastructure import sync_tls
from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.wheel_guard import install_wheel_guard
from cbpos.ui.workers import AdminPinVerifyWorker, start_background_job

logger = logging.getLogger(__name__)


def _mark_destroyed(flag: list[bool]) -> None:
    """Record QObject destruction without holding a strong reference to the dialog."""
    flag[0] = True


class FetchCertWorker(QThread):
    """Fetches the server's TLS certificate off the UI thread without sending any credentials."""

    finished_cert = pyqtSignal(bool, str, str)  # success, pem_or_error, fingerprint

    def __init__(self, host: str, port: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.host = host
        self.port = port

    def run(self):
        """Perform raw TLS certificate fetch."""
        try:
            pem = sync_tls.fetch_server_certificate(self.host, self.port, timeout=5.0)
            fp = sync_tls.cert_fingerprint(pem)
            self.finished_cert.emit(True, pem, fp)
        except Exception as e:
            logger.warning("Failed to fetch server certificate from %s:%s: %s", self.host, self.port, e)
            self.finished_cert.emit(False, str(e), "")


def _format_fp_display(fp: str) -> str:
    """Format canonical fingerprint into 4 lines of 8 pairs for readable display."""
    if not fp:
        return ""
    if "\n" in fp:
        return fp
    parts = fp.split(":")
    if len(parts) == 32:
        return "\n".join([":".join(parts[i : i + 8]) for i in range(0, 32, 8)])
    return fp


class SyncPairingDialog(QDialog):
    """Modal dialog to compare and pin Main PC TLS certificate fingerprint."""

    def __init__(self, host: str, port: int, re_pair: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("SyncPairingDialog")
        self.setWindowTitle(_t("sync_pairing.title"))
        self.resize(620, 440)
        self.setMinimumSize(560, 380)

        self.host = host
        self.port = port
        self.re_pair = re_pair
        self._presented_pem: str = ""
        self._presented_fp: str = ""
        self._pin_worker_running = False
        self._pin_verify_seq = 0
        self._pending_pin: tuple[int, int | None] | None = None
        self._closed = False
        self._destroyed_flag = [False]
        call_on_destroyed(self, _mark_destroyed, self._destroyed_flag)

        self._init_ui()
        install_wheel_guard(self)
        self._start_fetch()

    def done(self, result: int) -> None:
        """Mark dialog closed and invalidate any in-flight PIN verification."""
        self._closed = True
        self._pin_verify_seq += 1
        super().done(result)

    def reject(self) -> None:
        """Mark dialog closed and invalidate any in-flight PIN verification."""
        self._closed = True
        self._pin_verify_seq += 1
        super().reject()

    def closeEvent(self, event) -> None:
        """Mark dialog closed and invalidate any in-flight PIN verification."""
        self._closed = True
        self._pin_verify_seq += 1
        super().closeEvent(event)

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        # Title / Instruction
        self.lbl_title = QLabel(_t("sync_pairing.title"))
        self.lbl_title.setObjectName("DialogTitle")
        font_title = self.lbl_title.font()
        font_title.setPointSize(font_title.pointSize() + 3)
        font_title.setBold(True)
        self.lbl_title.setFont(font_title)
        layout.addWidget(self.lbl_title)

        if self.re_pair:
            self.lbl_alert = QLabel(_t("sync_pairing.changed"))
            self.lbl_alert.setObjectName("PairingAlert")
            self.lbl_alert.setWordWrap(True)
            layout.addWidget(self.lbl_alert)

        self.lbl_instruction = QLabel(_t("sync_pairing.instruction"))
        self.lbl_instruction.setObjectName("PairingInstruction")
        self.lbl_instruction.setWordWrap(True)
        self.lbl_instruction.setProperty("class", "muted")
        layout.addWidget(self.lbl_instruction)

        # Loading bar while fetching
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setFixedHeight(6)
        self.lbl_loading = QLabel(_t("sync_pairing.fetching"))
        self.lbl_loading.setProperty("class", "muted")
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.lbl_loading)

        # Fingerprint card container
        self.card_frame = QFrame()
        self.card_frame.setObjectName("FingerprintCard")
        card_layout = QVBoxLayout(self.card_frame)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(12)

        mono_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono_font.setPointSize(11)

        if self.re_pair:
            # Side by side comparison
            comp_layout = QHBoxLayout()
            comp_layout.setSpacing(16)

            left_box = QVBoxLayout()
            lbl_prev_title = QLabel(_t("sync_pairing.previous"))
            lbl_prev_title.setObjectName("SyncPairingPrevTitle")
            prev_raw = ConfigService.get("sync_pinned_cert_fp") or _t("common.unknown")
            self.lbl_prev_fp = QLabel(_format_fp_display(prev_raw))
            self.lbl_prev_fp.setFont(mono_font)
            self.lbl_prev_fp.setWordWrap(True)
            left_box.addWidget(lbl_prev_title)
            left_box.addWidget(self.lbl_prev_fp)
            comp_layout.addLayout(left_box)

            right_box = QVBoxLayout()
            lbl_pres_title = QLabel(_t("sync_pairing.presented"))
            lbl_pres_title.setObjectName("SyncPairingPresTitle")
            self.lbl_presented_fp = QLabel("")
            self.lbl_presented_fp.setFont(mono_font)
            self.lbl_presented_fp.setWordWrap(True)
            right_box.addWidget(lbl_pres_title)
            right_box.addWidget(self.lbl_presented_fp)
            comp_layout.addLayout(right_box)

            card_layout.addLayout(comp_layout)

            self.lbl_admin_note = QLabel(_t("sync_pairing.admin_needed"))
            self.lbl_admin_note.setProperty("class", "muted")
            card_layout.addWidget(self.lbl_admin_note)
        else:
            self.lbl_presented_fp = QLabel("")
            self.lbl_presented_fp.setFont(mono_font)
            self.lbl_presented_fp.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lbl_presented_fp.setWordWrap(True)
            self.lbl_presented_fp.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            card_layout.addWidget(self.lbl_presented_fp)

        self.card_frame.setVisible(False)
        layout.addWidget(self.card_frame)

        layout.addStretch()

        # Footer buttons: Cancel is default!
        footer_layout, self.btn_pair, self.btn_cancel = make_dialog_footer(
            primary_key="sync_pairing.match",
            on_primary=self._on_pair_clicked,
            cancel_key="common.cancel",
            on_cancel=self.reject,
            primary_object_name="BtnMatchPair",
        )

        # Ensure Cancel is the default button so pressing Enter doesn't pair accidentally
        self.btn_cancel.setDefault(True)
        self.btn_pair.setDefault(False)
        self.btn_pair.setEnabled(False)

        layout.addLayout(footer_layout)

    def _start_fetch(self) -> None:
        self.worker = FetchCertWorker(self.host, self.port, parent=self)
        self.worker.finished_cert.connect(self._on_cert_fetched)
        self.worker.start()

    def _on_cert_fetched(self, success: bool, pem_or_error: str, fingerprint: str) -> None:
        self.progress_bar.setVisible(False)
        self.lbl_loading.setVisible(False)

        if not success:
            err_msg = _t("sync_pairing.fetch_failed", error=pem_or_error)
            QMessageBox.critical(self, _t("common.error"), err_msg)
            self.reject()
            return

        self._presented_pem = pem_or_error
        self._presented_fp = fingerprint

        # Display multiline fingerprint for readability
        multiline_fp = sync_tls.cert_fingerprint(pem_or_error, multiline=True)
        self.lbl_presented_fp.setText(multiline_fp)
        self.card_frame.setVisible(True)
        self.btn_pair.setEnabled(True)

    def _on_pair_clicked(self) -> None:
        if not self._presented_pem or not self._presented_fp or self._pin_worker_running:
            return

        if not self.re_pair:
            self._commit_pairing(admin_user_id=None)
            return

        # Require Admin authentication off the Qt UI thread
        from cbpos.core.services.auth_service import AuthService

        pin_dialog = AdminPinDialog(parent=self)
        if not pin_dialog.exec():
            return
        pin = pin_dialog.pin()
        if not pin:
            return

        current_user = AuthService.get_current_user()
        expected_user_id = current_user.id if current_user is not None else None
        self._pin_worker_running = True
        self._pin_verify_seq += 1
        self._pending_pin = (self._pin_verify_seq, expected_user_id)
        self.btn_pair.setEnabled(False)

        worker = AdminPinVerifyWorker(pin, parent=None)
        worker.finished_result.connect(self._on_re_pair_pin_verified)
        start_background_job(worker)

    def _on_re_pair_pin_verified(self, user: object, err_msg: str) -> None:
        """Complete re-pairing after background admin PIN verification."""
        self._pin_worker_running = False
        pending = self._pending_pin
        self._pending_pin = None
        if self._closed or self._destroyed_flag[0] or sip.isdeleted(self) or pending is None:
            return

        req_seq, expected_user_id = pending
        self.btn_pair.setEnabled(bool(self._presented_pem and self._presented_fp))
        if req_seq != self._pin_verify_seq:
            return

        from cbpos.core.services.auth_service import AuthService

        current_user = AuthService.get_current_user()
        current_user_id = current_user.id if current_user is not None else None
        if current_user_id != expected_user_id:
            return

        if not user:
            QMessageBox.warning(
                self,
                _t("common.error"),
                err_msg or _t("permission.admin_override_failed"),
            )
            return

        self._commit_pairing(admin_user_id=user.id)

    def _commit_pairing(self, admin_user_id: int | None) -> None:
        """Persist pinned certificate, record audit log, and accept dialog."""
        # Save pinned certificate and canonical fingerprint
        ConfigService.set("sync_pinned_cert_pem", self._presented_pem)
        ConfigService.set("sync_pinned_cert_fp", self._presented_fp)

        # Audit log the pairing action
        try:
            details = json.dumps(
                {
                    "fingerprint": self._presented_fp,
                    "host": self.host,
                    "port": self.port,
                    "re_pair": self.re_pair,
                }
            )
            LoggingService.log_action(
                user_id=admin_user_id,
                action="SYNC_PAIRED",
                event_type="SECURITY",
                details=details,
            )
        except Exception as e:
            logger.error("Failed to write SYNC_PAIRED audit log: %s", e)

        QMessageBox.information(
            self,
            _t("sync_pairing.title"),
            _t("sync_pairing.pair_success"),
        )
        self.accept()
