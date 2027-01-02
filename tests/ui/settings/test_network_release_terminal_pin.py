"""Regression tests for R21: NetworkPage._release_terminal_id PIN verification."""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

from PyQt6.QtWidgets import QMessageBox

from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.sync_terminal_service import SyncTerminalService
from cbpos.infrastructure import sync_tls
from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog
from cbpos.ui.views.settings_pages.network import NetworkPage


def test_issue_1115_r21_release_terminal_handles_none_non_admin_and_admin_pin(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(sync_tls, "CERT_FILE", os.path.join(tmp_path, "cert.pem"))
    monkeypatch.setattr(sync_tls, "KEY_FILE", os.path.join(tmp_path, "key.pem"))
    page = NetworkPage()

    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "0000")
    warn_mock = MagicMock()
    info_mock = MagicMock()
    release_mock = MagicMock(return_value=True)
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.warning", warn_mock)
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.information", info_mock)
    monkeypatch.setattr(
        "cbpos.ui.views.settings_pages.network.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(SyncTerminalService, "release_terminal", release_mock)
    monkeypatch.setattr(page, "_refresh_registered_terminals", lambda: None)

    # 1. Failed PIN -> authenticate_pin returns None (no TypeError!)
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: None))
    page._release_terminal_id("TERM-02")
    assert warn_mock.call_count == 1
    assert release_mock.call_count == 0

    # 2. Non-admin PIN -> rejected
    cashier = SimpleNamespace(id=5, role=SimpleNamespace(name="Cashier", access_level=1))
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: cashier))
    page._release_terminal_id("TERM-02")
    assert warn_mock.call_count == 2
    assert release_mock.call_count == 0

    # 3. Admin PIN -> calls release_terminal with admin user.id
    admin = SimpleNamespace(id=1, role=SimpleNamespace(name="Admin", access_level=10))
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: admin))
    page._release_terminal_id("TERM-02")
    assert warn_mock.call_count == 2
    release_mock.assert_called_once_with("TERM-02", user_id=1)
    assert info_mock.call_count == 1
