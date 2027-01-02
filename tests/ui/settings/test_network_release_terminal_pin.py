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


def test_issue_1115_r21_release_terminal_handles_none_non_admin_and_admin_pin(qapp, qtbot, tmp_path, monkeypatch):
    from cbpos.ui.workers import wait_for_background_jobs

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
    qtbot.waitUntil(lambda: not page._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert warn_mock.call_count == 1
    assert release_mock.call_count == 0

    # 2. Non-admin PIN -> rejected
    cashier = SimpleNamespace(id=5, role=SimpleNamespace(name="Cashier", access_level=1))
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: cashier))
    page._release_terminal_id("TERM-02")
    qtbot.waitUntil(lambda: not page._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert warn_mock.call_count == 2
    assert release_mock.call_count == 0

    # 3. Admin PIN -> calls release_terminal with admin user.id
    admin = SimpleNamespace(id=1, role=SimpleNamespace(name="Admin", access_level=10))
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: admin))
    page._release_terminal_id("TERM-02")
    qtbot.waitUntil(lambda: not page._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert warn_mock.call_count == 2
    release_mock.assert_called_once_with("TERM-02", user_id=1)
    assert info_mock.call_count == 1


def test_issue_1153_release_terminal_runs_pin_off_ui_thread_and_blocks_double_submit(
    qapp, qtbot, tmp_path, monkeypatch
):
    """_release_terminal_id dispatches AdminPinVerifyWorker off UI thread and blocks double submits."""
    import threading

    from cbpos.ui.workers import wait_for_background_jobs

    monkeypatch.setattr(sync_tls, "CERT_FILE", os.path.join(tmp_path, "cert.pem"))
    monkeypatch.setattr(sync_tls, "KEY_FILE", os.path.join(tmp_path, "key.pem"))
    page = NetworkPage()

    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "9999")
    warn_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.warning", warn_mock)

    entered = threading.Event()
    release = threading.Event()
    threads = []

    def fake_verify(pin):
        threads.append(threading.current_thread())
        entered.set()
        assert release.wait(timeout=5)
        return None

    monkeypatch.setattr(AuthService, "verify_admin_pin", staticmethod(fake_verify))

    page._release_terminal_id("TERM-02")
    assert entered.wait(timeout=5)
    assert page._pin_worker_running is True
    assert not page.tbl_registered_terminals.isEnabled()

    # Re-entrant call while in flight must not spawn a second worker
    page._release_terminal_id("TERM-02")
    release.set()
    qtbot.waitUntil(lambda: not page._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)

    assert len(threads) == 1
    assert threads[0] is not threading.main_thread()
    assert warn_mock.call_count == 1
    assert page.tbl_registered_terminals.isEnabled() is True


def test_issue_1153_release_terminal_ignores_stale_result_after_close_or_session_change(
    qapp, qtbot, tmp_path, monkeypatch
):
    """Closing NetworkPage or changing active user discards stale AdminPinVerifyWorker result."""
    import threading

    from cbpos.ui.workers import wait_for_background_jobs

    monkeypatch.setattr(sync_tls, "CERT_FILE", os.path.join(tmp_path, "cert.pem"))
    monkeypatch.setattr(sync_tls, "KEY_FILE", os.path.join(tmp_path, "key.pem"))
    admin = SimpleNamespace(id=1, role=SimpleNamespace(name="Admin", access_level=10))
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "1234")
    release_mock = MagicMock(return_value=True)
    monkeypatch.setattr(SyncTerminalService, "release_terminal", release_mock)
    question_mock = MagicMock(return_value=QMessageBox.StandardButton.Yes)
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.question", question_mock)
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.information", MagicMock())

    # Case 1: Page closed while PIN check is running
    page = NetworkPage()
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(
        AuthService,
        "verify_admin_pin",
        staticmethod(lambda pin: (entered.set(), release.wait(timeout=5), admin)[2]),
    )
    page._release_terminal_id("TERM-02")
    assert entered.wait(timeout=5)
    page.close()
    release.set()
    wait_for_background_jobs(3000)
    qapp.processEvents()
    assert release_mock.call_count == 0
    assert question_mock.call_count == 0

    # Case 2: Active user session changes while PIN check is running
    active_user = [SimpleNamespace(id=10)]
    monkeypatch.setattr(AuthService, "get_current_user", staticmethod(lambda: active_user[0]))
    page2 = NetworkPage()
    entered2 = threading.Event()
    release2 = threading.Event()
    monkeypatch.setattr(
        AuthService,
        "verify_admin_pin",
        staticmethod(lambda pin: (entered2.set(), release2.wait(timeout=5), admin)[2]),
    )
    page2._release_terminal_id("TERM-03")
    assert entered2.wait(timeout=5)
    active_user[0] = SimpleNamespace(id=20)
    release2.set()
    qtbot.waitUntil(lambda: not page2._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert release_mock.call_count == 0
    assert question_mock.call_count == 0
    assert page2.tbl_registered_terminals.isEnabled() is True

    # Case 3: Page hidden (switching QStackedWidget tab / leaving Settings) mid-flight
    page3 = NetworkPage()
    page3.show()
    entered3 = threading.Event()
    release3 = threading.Event()
    monkeypatch.setattr(
        AuthService,
        "verify_admin_pin",
        staticmethod(lambda pin: (entered3.set(), release3.wait(timeout=5), admin)[2]),
    )
    page3._release_terminal_id("TERM-04")
    assert entered3.wait(timeout=5)
    page3.hide()
    release3.set()
    qtbot.waitUntil(lambda: not page3._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert release_mock.call_count == 0
    assert question_mock.call_count == 0
    assert page3.tbl_registered_terminals.isEnabled() is True
