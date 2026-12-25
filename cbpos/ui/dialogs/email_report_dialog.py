"""Email Report dialog built on FormDialog with SMTP readiness, format pills, and in-dialog send (D64)."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.permissions import Permissions
from cbpos.core.reports.export_context import ReportExportContext, suggested_filename
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.email_service import EmailService, parse_recipients
from cbpos.core.services.export_service import ExportService
from cbpos.core.services.permission_service import PermissionService
from cbpos.i18n import _t
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.flow_layout import FlowLayout
from cbpos.ui.workers import ReportEmailWorker, start_background_job


class EmailReportDialog(FormDialog):
    """Modal dialog for emailing a report as PDF, Excel (.xlsx), or Both.

    Stays open during background SMTP send so errors never discard user edits
    and retries are one click away.
    """

    open_email_settings_requested = pyqtSignal()

    def __init__(
        self,
        context: ReportExportContext,
        export_service: ExportService,
        *,
        parent: QWidget | None = None,
    ) -> None:
        self._progress_label = QLabel("")
        self._progress_label.setObjectName("EmailProgressLabel")
        self._progress_label.setVisible(False)

        super().__init__(
            _t("email_report.title"),
            primary_key="email_report.btn_send",
            cancel_key="common.cancel",
            primary_object_name="BtnSendEmail",
            min_width=640,
            left_widget=self._progress_label,
            parent=parent,
        )
        self.setObjectName("EmailReportDialog")
        self._context = context
        self._export_service = export_service
        self._sent_recipient = ""
        self._sending = False
        self._smtp_ready = EmailService.is_configured()

        cfg = ConfigService.get_all()
        self._build_top_cards(cfg)
        self._build_fields(cfg)
        self._build_error_banner()

        if not self._smtp_ready:
            self.btn_primary.setEnabled(False)
            self._set_form_enabled(False)

        self._update_attachment_pills()

        shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        shortcut.activated.connect(self._on_ctrl_enter)
        shortcut_mac = QShortcut(QKeySequence("Ctrl+Enter"), self)
        shortcut_mac.activated.connect(self._on_ctrl_enter)

    @property
    def sent_recipient(self) -> str:
        """Confirmed recipient string after SMTP accepted the message."""
        return self._sent_recipient

    def _build_top_cards(self, cfg: dict) -> None:
        root_layout = self.layout()
        assert isinstance(root_layout, QVBoxLayout)

        # 1. SMTP readiness banner
        if self._smtp_ready:
            sender = str(cfg.get("smtp_user") or "").strip()
            status_row = QFrame()
            status_row.setObjectName("EmailSenderStatus")
            s_lay = QHBoxLayout(status_row)
            s_lay.setContentsMargins(2, 0, 2, 0)
            lbl_from = QLabel(_t("email_report.sending_from", sender=sender))
            lbl_from.setObjectName("EmailSenderLabel")
            lbl_ready = QLabel(_t("email_report.smtp_ready"))
            lbl_ready.setObjectName("EmailReadyBadge")
            s_lay.addWidget(lbl_from)
            s_lay.addStretch(1)
            s_lay.addWidget(lbl_ready)
            root_layout.insertWidget(0, status_row)
        else:
            banner = QFrame()
            banner.setObjectName("EmailConfigBanner")
            banner.setProperty("state", "unconfigured")
            b_lay = QHBoxLayout(banner)
            b_lay.setContentsMargins(12, 10, 12, 10)
            b_lay.setSpacing(12)

            txt_col = QVBoxLayout()
            txt_col.setSpacing(2)
            title = QLabel(_t("email_report.not_configured_title"))
            title.setObjectName("EmailConfigBannerTitle")
            can_settings = self._can_open_email_settings()
            hint = QLabel(
                _t("email_report.not_configured_admin_hint")
                if can_settings
                else _t("email_report.not_configured_staff_hint")
            )
            hint.setObjectName("EmailConfigBannerHint")
            hint.setWordWrap(True)
            txt_col.addWidget(title)
            txt_col.addWidget(hint)
            b_lay.addLayout(txt_col, 1)

            if can_settings:
                btn_open = QPushButton(_t("email_report.btn_open_settings"))
                btn_open.setObjectName("BtnOpenEmailSettings")
                btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_open.clicked.connect(self._on_open_settings)
                b_lay.addWidget(btn_open, 0, Qt.AlignmentFlag.AlignVCenter)

            root_layout.insertWidget(0, banner)

        # 2. Attachment preview card
        preview = QFrame()
        preview.setObjectName("EmailAttachmentCard")
        preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        p_lay = QVBoxLayout(preview)
        p_lay.setContentsMargins(12, 10, 12, 10)
        p_lay.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        rep_lbl = QLabel(self._context.title)
        rep_lbl.setObjectName("EmailAttachmentTitle")
        rep_lbl.setWordWrap(True)
        meta_parts = [_t("common.row_count", count=len(self._context.df))]
        if self._context.filter_summary:
            meta_parts.append(self._context.filter_summary)
        meta_lbl = QLabel(" · ".join(meta_parts))
        meta_lbl.setObjectName("EmailAttachmentMeta")
        meta_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top_row.addWidget(rep_lbl, 1)
        top_row.addWidget(meta_lbl, 0)
        p_lay.addLayout(top_row)

        self._pills_host = QWidget()
        self._pills_host.setObjectName("EmailPillsHost")
        sp = self._pills_host.sizePolicy()
        sp.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
        sp.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        sp.setHeightForWidth(True)
        self._pills_host.setSizePolicy(sp)
        self._pills_layout = FlowLayout(self._pills_host, spacing=6)
        self._pills_layout.setContentsMargins(0, 0, 0, 0)
        p_lay.addWidget(self._pills_host)

        root_layout.insertWidget(1, preview)

    def _build_fields(self, cfg: dict) -> None:
        default_to = str(cfg.get("admin_email") or "").strip()
        self.recipient_input = QLineEdit(default_to)
        self.recipient_input.setObjectName("EmailRecipientInput")
        self.recipient_input.setPlaceholderText("owner@shop.lk, accountant@shop.lk")
        self.recipient_input.setCursorPosition(0)
        self.add_field(
            "recipients",
            _t("email_report.field_to"),
            self.recipient_input,
            required=True,
            hint=_t("email_report.hint_multi_recipients"),
        )

        fmt_row = QWidget()
        fmt_lay = QHBoxLayout(fmt_row)
        fmt_lay.setContentsMargins(0, 0, 0, 0)
        fmt_lay.setSpacing(10)
        self.format_group = QButtonGroup(self)
        self.radio_pdf = QRadioButton(_t("email_report.fmt_pdf"))
        self.radio_excel = QRadioButton(_t("email_report.fmt_excel"))
        self.radio_both = QRadioButton(_t("email_report.fmt_both"))
        self.radio_pdf.setChecked(True)
        for idx, rb in enumerate((self.radio_pdf, self.radio_excel, self.radio_both)):
            rb.setObjectName(f"EmailFormatRadio_{idx}")
            self.format_group.addButton(rb, idx)
            fmt_lay.addWidget(rb)
            rb.toggled.connect(self._update_attachment_pills)
        fmt_lay.addStretch(1)
        self.add_field("format", _t("email_report.field_format"), fmt_row)

        period = f" ({self._context.filter_summary})" if self._context.filter_summary else ""
        default_subj = f"{self._context.shop.name} — {self._context.title}{period}"
        self.subject_input = QLineEdit(default_subj)
        self.subject_input.setObjectName("EmailSubjectInput")
        self.subject_input.setCursorPosition(0)
        self.add_field("subject", _t("email_report.field_subject"), self.subject_input, required=True)

        body_lines = [_t("report_viewer.email_body", report_name=self._context.title)]
        if self._context.filter_summary:
            body_lines.append(self._context.filter_summary)
        if self._context.summary_cards:
            kpi_line = " · ".join(f"{c.get('title')}: {c.get('value')}" for c in list(self._context.summary_cards)[:3])
            body_lines.append(kpi_line)
        self.message_input = QPlainTextEdit("\n".join(body_lines))
        self.message_input.setObjectName("EmailMessageInput")
        self.message_input.setFixedHeight(112)
        msg_sp = self.message_input.sizePolicy()
        msg_sp.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
        msg_sp.setVerticalPolicy(QSizePolicy.Policy.Fixed)
        self.message_input.setSizePolicy(msg_sp)
        self.add_field(
            "message",
            _t("email_report.field_message"),
            self.message_input,
            hint=_t("email_report.hint_ctrl_enter"),
        )
        # Reserve explicit vertical space for QPlainTextEdit (112) + gap (4) + hint + padding
        msg_container = self.message_input.parentWidget()
        if msg_container is not None:
            msg_container.setMinimumHeight(140)

    def _build_error_banner(self) -> None:
        self.error_banner = QFrame()
        self.error_banner.setObjectName("EmailErrorBanner")
        e_lay = QVBoxLayout(self.error_banner)
        e_lay.setContentsMargins(12, 8, 12, 8)
        e_lay.setSpacing(2)
        self._error_title = QLabel(_t("report_viewer.email_failed"))
        self._error_title.setObjectName("EmailErrorTitle")
        self._error_detail = QLabel("")
        self._error_detail.setObjectName("EmailErrorDetail")
        self._error_detail.setWordWrap(True)
        e_lay.addWidget(self._error_title)
        e_lay.addWidget(self._error_detail)
        self.error_banner.setVisible(False)

        root_layout = self.layout()
        assert isinstance(root_layout, QVBoxLayout)
        root_layout.insertWidget(root_layout.count() - 1, self.error_banner)

    def selected_format(self) -> str:
        """Return ``"pdf"``, ``"excel"``, or ``"both"``."""
        if self.radio_both.isChecked():
            return "both"
        if self.radio_excel.isChecked():
            return "excel"
        return "pdf"

    def _update_attachment_pills(self) -> None:
        while self._pills_layout.count() > 0:
            item = self._pills_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        fmt = self.selected_format()
        when = self._context.generated_at
        pills: list[tuple[str, str]] = []
        if fmt in ("pdf", "both"):
            pills.append(("pdf", f"PDF · {suggested_filename(self._context.title, 'pdf', when=when)}"))
        if fmt in ("excel", "both"):
            pills.append(("excel", f"XLSX · {suggested_filename(self._context.title, 'xlsx', when=when)}"))

        for kind, text in pills:
            lbl = QLabel(text)
            lbl.setObjectName("EmailAttachmentPill")
            lbl.setProperty("kind", kind)
            lbl.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            refresh_style(lbl)
            self._pills_layout.addWidget(lbl)

        self._pills_host.updateGeometry()
        if self.layout() is not None:
            self.layout().activate()
        self.adjustSize()

    def _set_form_enabled(self, enabled: bool) -> None:
        for w in (
            self.recipient_input,
            self.radio_pdf,
            self.radio_excel,
            self.radio_both,
            self.subject_input,
            self.message_input,
        ):
            w.setEnabled(enabled)

    def _can_open_email_settings(self) -> bool:
        user = AuthService.get_current_user()
        return bool(user and PermissionService.user_has_permission(user, Permissions.ADMIN_SETTINGS))

    def _on_ctrl_enter(self) -> None:
        if self.btn_primary.isEnabled() and not self._sending:
            self.submit()

    def _on_open_settings(self) -> None:
        self.open_email_settings_requested.emit()
        self.reject()

    def _friendly_error(self, stage: str, detail: str) -> str:
        low = (detail or "").lower()
        if stage == ReportEmailWorker.STAGE_NOT_CONFIGURED:
            return _t("report_viewer.email_not_configured")
        if stage == ReportEmailWorker.STAGE_EXPORT:
            return _t("report_viewer.email_prepare_failed", error=detail)
        if "535" in low or "auth" in low or "password" in low or "login" in low:
            return _t("email_report.err_auth_hint")
        if "18 mb" in low or "size limit" in low:
            return _t("email_report.err_size_hint")
        if "timeout" in low or "refused" in low or "gaierror" in low or "resolve" in low:
            return _t("email_report.err_network_hint", error=detail)
        return _t("report_viewer.email_send_failed", error=detail)

    def submit(self) -> None:
        """Validate inputs and send report in-dialog via a detached background worker."""
        if not self._smtp_ready or self._sending:
            return

        self.clear_errors()
        self.error_banner.setVisible(False)

        raw_to = self.recipient_input.text().strip()
        try:
            recipients = parse_recipients(raw_to)
        except ValueError as exc:
            self.set_field_error("recipients", str(exc))
            self.recipient_input.setFocus()
            return

        subject = self.subject_input.text().strip()
        if not subject or "\r" in subject or "\n" in subject:
            self.set_field_error("subject", _t("email_report.err_subject_required"))
            self.subject_input.setFocus()
            return

        body = self.message_input.toPlainText().strip()
        fmt = self.selected_format()

        self._sending = True
        self._set_form_enabled(False)
        self.btn_primary.setEnabled(False)
        self._progress_label.setText(_t("report_viewer.email_sending"))
        self._progress_label.setVisible(True)

        worker = ReportEmailWorker(
            self._export_service,
            self._context.df,
            self._context.title,
            ", ".join(recipients),
            subject,
            body,
            attachment_format=fmt,
            context=self._context,
            report_id=self._context.report_id,
        )
        worker.result.connect(self._on_send_success)
        worker.error.connect(self._on_send_error)
        start_background_job(worker)

    def _on_send_success(self, recipient: str) -> None:
        self._sending = False
        self._sent_recipient = recipient
        self.accept()

    def _on_send_error(self, stage: str, detail: str) -> None:
        self._sending = False
        self._progress_label.setVisible(False)
        self._set_form_enabled(True)
        self.btn_primary.setEnabled(True)
        self.btn_primary.setText(_t("email_report.btn_retry"))
        self._error_detail.setText(self._friendly_error(stage, detail))
        self.error_banner.setVisible(True)
        self.adjustSize()
