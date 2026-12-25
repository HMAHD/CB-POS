"""UI tests for EmailReportDialog(FormDialog) (D64)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

import pandas as pd
import pytest
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from cbpos.core.constants.permissions import Permissions
from cbpos.core.reports.base_report import DATE, MONEY, report_columns
from cbpos.core.reports.export_context import ShopProfile, build_report_export_context
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.email_service import EmailService
from cbpos.core.services.permission_service import PermissionService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.dialogs import email_report_dialog as erd
from cbpos.ui.dialogs.email_report_dialog import EmailReportDialog

pytestmark = [pytest.mark.usefixtures("qapp", "db_session")]


class _FakeEmailWorker(QObject):
    instances: list[_FakeEmailWorker] = []
    result = pyqtSignal(str)
    error = pyqtSignal(str, str)
    STAGE_EXPORT = "export"
    STAGE_NOT_CONFIGURED = "not_configured"
    STAGE_SEND = "send"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__()
        self.args = args
        self.kwargs = kwargs
        self.started = False
        _FakeEmailWorker.instances.append(self)

    def start(self) -> None:
        self.started = True


def _make_context():
    rep = MagicMock()
    rep.id = "daily_sales_summary"
    rep.name = "Daily Sales Summary"
    rep.category = "sales"
    rep.get_render_hints.return_value = {"columns": report_columns({"Date": DATE, "Total Sales": MONEY})}
    rep.get_summary.return_value = [
        {
            "key": "total_sales",
            "title": "Total Sales",
            "value": "Rs. 4,930.00",
            "icon": "fa5s.coins",
            "color": "SUCCESS",
        }
    ]
    df = pd.DataFrame([{"Date": "2026-12-25", "Total Sales": Decimal("4930.00")}])
    shop = ShopProfile(name="Ceylon Mart", address="Colombo", phone="0112223334", tin="12345", vat_no="", logo_path="")
    return build_report_export_context(rep, df, filter_summary="Today", generated_by="admin", shop=shop)


@pytest.fixture(autouse=True)
def _restore_lang():
    orig = get_language()
    _FakeEmailWorker.instances = []
    yield
    set_language(orig)


def test_unconfigured_smtp_disables_send_and_gates_settings_button(monkeypatch):
    monkeypatch.setattr(EmailService, "is_configured", staticmethod(lambda: False))
    monkeypatch.setattr(ConfigService, "get_all", lambda: {"admin_email": "owner@shop.lk"})

    # 1. Admin sees "Open Email Settings" button
    monkeypatch.setattr(AuthService, "get_current_user", staticmethod(lambda: object()))
    monkeypatch.setattr(
        PermissionService,
        "user_has_permission",
        staticmethod(lambda _user, perm: perm == Permissions.ADMIN_SETTINGS),
    )
    dlg_admin = EmailReportDialog(_make_context(), MagicMock())
    try:
        assert not dlg_admin.btn_primary.isEnabled()
        btn_open = dlg_admin.findChild(QPushButton, "BtnOpenEmailSettings")
        assert btn_open is not None and not btn_open.isHidden()
        emitted = []
        dlg_admin.open_email_settings_requested.connect(lambda: emitted.append(True))
        btn_open.click()
        assert emitted == [True]
    finally:
        dlg_admin.deleteLater()

    # 2. Non-admin manager does NOT see settings button
    monkeypatch.setattr(PermissionService, "user_has_permission", staticmethod(lambda _user, _perm: False))
    dlg_mgr = EmailReportDialog(_make_context(), MagicMock())
    try:
        assert not dlg_mgr.btn_primary.isEnabled()
        assert dlg_mgr.findChild(QPushButton, "BtnOpenEmailSettings") is None
        assert dlg_mgr.findChild(QLabel, "EmailConfigBannerHint") is not None
    finally:
        dlg_mgr.deleteLater()


def test_configured_validates_recipients_updates_pills_and_handles_error_retry(monkeypatch):
    monkeypatch.setattr(EmailService, "is_configured", staticmethod(lambda: True))
    monkeypatch.setattr(
        ConfigService,
        "get_all",
        lambda: {"admin_email": "owner@shop.lk", "smtp_user": "pos@shop.lk"},
    )
    monkeypatch.setattr(erd, "ReportEmailWorker", _FakeEmailWorker)
    monkeypatch.setattr(erd, "start_background_job", lambda w: w.start())

    dlg = EmailReportDialog(_make_context(), MagicMock())
    try:
        assert dlg.btn_primary.isEnabled()
        assert dlg.recipient_input.text() == "owner@shop.lk"
        dlg.show()
        QApplication.processEvents()
        hint_lbl = dlg.message_input.parentWidget().findChild(QLabel, "FormFieldHint")
        assert hint_lbl is not None
        assert hint_lbl.geometry().top() > dlg.message_input.geometry().bottom()

        # Switching format updates attachment preview pills
        dlg.radio_both.setChecked(True)
        QApplication.processEvents()
        pill_texts = [lbl.text() for lbl in dlg.findChildren(QLabel, "EmailAttachmentPill")]
        assert any(".pdf" in t for t in pill_texts)
        assert any(".xlsx" in t for t in pill_texts)

        # Invalid recipient stops submit inline
        dlg.recipient_input.setText("owner@shop.lk, not-an-email")
        dlg.submit()
        assert _FakeEmailWorker.instances == []
        assert not dlg._fields["recipients"].error_label.isHidden()

        # Valid recipients start in-dialog non-blocking send
        dlg.recipient_input.setText("owner@shop.lk, acct@shop.lk")
        dlg.submit()
        assert len(_FakeEmailWorker.instances) == 1
        worker = _FakeEmailWorker.instances[0]
        assert worker.started
        assert worker.kwargs["attachment_format"] == "both"
        assert not dlg.btn_primary.isEnabled()

        # Failure keeps dialog open, preserves edits, enables Retry
        worker.error.emit("send", "535 Authentication failed")
        QApplication.processEvents()
        assert dlg.btn_primary.isEnabled()
        assert dlg.recipient_input.text() == "owner@shop.lk, acct@shop.lk"
        assert not dlg.error_banner.isHidden()
        assert dlg.btn_primary.text() == _t("email_report.btn_retry")

        # Retry succeeds and accepts dialog
        dlg.submit()
        worker2 = _FakeEmailWorker.instances[1]
        worker2.result.emit("owner@shop.lk, acct@shop.lk")
        assert dlg.result() == dlg.DialogCode.Accepted
    finally:
        dlg.deleteLater()


@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_email_report_dialog_trilingual_keys_resolved(monkeypatch, lang):
    set_language(lang)
    monkeypatch.setattr(EmailService, "is_configured", staticmethod(lambda: True))
    monkeypatch.setattr(ConfigService, "get_all", lambda: {"admin_email": "a@b.lk", "smtp_user": "s@b.lk"})
    dlg = EmailReportDialog(_make_context(), MagicMock())
    try:
        assert not dlg.windowTitle().startswith("email_report.")
        assert not dlg.btn_primary.text().startswith("email_report.")
    finally:
        dlg.deleteLater()
