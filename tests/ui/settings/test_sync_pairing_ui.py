"""UI tests for LAN Sync TLS certificate pairing and status display (#800)."""

import os
from unittest.mock import MagicMock

from PyQt6.QtWidgets import QApplication

from cbpos.core.models import AuditLog
from cbpos.core.services.config_service import ConfigService
from cbpos.i18n import _t
from cbpos.infrastructure import sync_tls
from cbpos.ui.dialogs.sync_pairing_dialog import SyncPairingDialog
from cbpos.ui.views.settings_pages.network import NetworkPage
from cbpos.ui.widgets.sync_status_widget import SyncStatusWidget


def test_issue_800_sync_status_widget_unpaired_and_mismatch(qapp):
    widget = SyncStatusWidget()
    widget.set_mode("terminal")

    # Test unpaired state
    widget.set_state("unpaired")
    assert widget._dot.property("status") == "unpaired"
    assert widget._label.text() == _t("sync_pairing.not_paired_short")
    details_unpaired = widget._build_details_text()
    assert _t("sync_pairing.not_paired") in details_unpaired

    # Test cert mismatch state
    widget.set_state("error", error_code="cert_mismatch")
    assert widget._dot.property("status") == "error"
    assert widget._label.text() == _t("sync_pairing.changed")
    details_mismatch = widget._build_details_text()
    assert _t("sync_pairing.changed") in details_mismatch


def test_issue_800_network_page_sync_cards(qapp, tmp_path, monkeypatch):
    # Isolated config
    monkeypatch.setattr(ConfigService, "SETTINGS_FILE", os.path.join(tmp_path, "settings.json"))
    monkeypatch.setattr(ConfigService, "_settings", {})
    ConfigService.load()

    cert_path = os.path.join(tmp_path, "test_cert.pem")
    key_path = os.path.join(tmp_path, "test_key.pem")
    monkeypatch.setattr(sync_tls, "CERT_FILE", cert_path)
    monkeypatch.setattr(sync_tls, "KEY_FILE", key_path)
    sync_tls.get_or_create_certificate()

    page = NetworkPage()
    page.show()
    page.tabs.setCurrentIndex(3)

    # 1. Standalone mode: both cards hidden
    page.cmb_terminal_mode.setCurrentIndex(page.cmb_terminal_mode.findData("standalone"))
    assert not page.main_code_card.isVisible()
    assert not page.terminal_pairing_card.isVisible()

    # 2. Main PC mode: main_code_card visible, terminal_pairing_card hidden
    page.cmb_terminal_mode.setCurrentIndex(page.cmb_terminal_mode.findData("main"))
    assert page.main_code_card.isVisible()
    assert not page.terminal_pairing_card.isVisible()
    assert page.lbl_main_code_fp.text() != ""
    assert len(page.lbl_main_code_fp.text().split("\n")) == 4

    # Test copy main code
    page._copy_main_code()
    assert QApplication.clipboard().text() == page._main_canonical_fp

    # 3. Terminal mode: terminal_pairing_card visible, main_code_card hidden
    page.cmb_terminal_mode.setCurrentIndex(page.cmb_terminal_mode.findData("terminal"))
    assert not page.main_code_card.isVisible()
    assert page.terminal_pairing_card.isVisible()

    # 3a. Unpaired state
    assert _t("sync_pairing.not_paired") in page.lbl_tp_status.text()
    assert page.btn_pair_action.text() == _t("sync_pairing.title")

    # 3b. Paired state
    ConfigService.set("sync_pinned_cert_fp", "AA:BB:CC:DD:EE:FF:00:11")
    page._update_terminal_pairing_card()
    assert _t("sync_pairing.paired") in page.lbl_tp_status.text()
    assert page.btn_pair_action.text() == _t("sync_pairing.change")

    # 3c. Mismatch state
    page._cert_mismatch = True
    page._update_terminal_pairing_card()
    assert _t("sync_pairing.changed") in page.lbl_tp_status.text()
    assert page.btn_pair_action.text() == _t("sync_pairing.review")


def test_issue_800_sync_pairing_dialog_pairing(qapp, tmp_path, db_session, monkeypatch):
    monkeypatch.setattr(ConfigService, "SETTINGS_FILE", os.path.join(tmp_path, "settings.json"))
    monkeypatch.setattr(ConfigService, "_settings", {})
    ConfigService.load()

    cert_path = os.path.join(tmp_path, "srv_cert.pem")
    key_path = os.path.join(tmp_path, "srv_key.pem")
    monkeypatch.setattr(sync_tls, "CERT_FILE", cert_path)
    monkeypatch.setattr(sync_tls, "KEY_FILE", key_path)
    sync_tls.get_or_create_certificate()
    with open(cert_path, encoding="ascii") as f:
        pem = f.read()

    canonical_fp = sync_tls.cert_fingerprint(pem)

    monkeypatch.setattr(SyncPairingDialog, "_start_fetch", lambda self: None)
    dlg = SyncPairingDialog(host="127.0.0.1", port=5555, re_pair=False)
    dlg.show()
    # Simulate worker fetch completion
    dlg._on_cert_fetched(True, pem, canonical_fp)

    assert dlg.card_frame.isVisible()
    assert dlg.btn_pair.isEnabled()
    assert dlg.btn_cancel.isDefault()
    assert not dlg.btn_pair.isDefault()

    # Mock QMessageBox.information
    monkeypatch.setattr("cbpos.ui.dialogs.sync_pairing_dialog.QMessageBox.information", lambda *a, **k: None)
    dlg.accept = MagicMock()

    dlg._on_pair_clicked()

    assert ConfigService.get("sync_pinned_cert_pem") == pem
    assert ConfigService.get("sync_pinned_cert_fp") == canonical_fp
    dlg.accept.assert_called_once()

    # Verify AuditLog row was recorded
    logs = db_session.query(AuditLog).filter_by(action="SYNC_PAIRED", event_type="SECURITY").all()
    assert len(logs) == 1
    assert canonical_fp in logs[0].details


def test_issue_1115_r21_sync_pairing_re_pair_handles_failed_and_non_admin_pin(qapp, qtbot, tmp_path, monkeypatch):
    """re_pair handles None PIN and non-admin User without raising TypeError or saving cert."""
    from types import SimpleNamespace

    from cbpos.core.services.auth_service import AuthService
    from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog
    from cbpos.ui.workers import wait_for_background_jobs

    monkeypatch.setattr(ConfigService, "SETTINGS_FILE", os.path.join(tmp_path, "settings.json"))
    monkeypatch.setattr(ConfigService, "_settings", {})
    ConfigService.load()

    monkeypatch.setattr(SyncPairingDialog, "_start_fetch", lambda self: None)
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "0000")

    warnings = []
    monkeypatch.setattr("cbpos.ui.dialogs.sync_pairing_dialog.QMessageBox.warning", lambda *a, **k: warnings.append(a))

    dlg = SyncPairingDialog(host="127.0.0.1", port=5555, re_pair=True)
    dlg._presented_pem = "FAKE-PEM"
    dlg._presented_fp = "AA:BB"

    # 1. Failed PIN -> authenticate_pin returns None
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: None))
    dlg._on_pair_clicked()
    qtbot.waitUntil(lambda: not dlg._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert ConfigService.get("sync_pinned_cert_fp") in (None, "")
    assert len(warnings) == 1

    # 2. Non-admin PIN -> authenticate_pin returns cashier User
    cashier = SimpleNamespace(id=3, role=SimpleNamespace(name="Cashier", access_level=1))
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: cashier))
    dlg._on_pair_clicked()
    qtbot.waitUntil(lambda: not dlg._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert ConfigService.get("sync_pinned_cert_fp") in (None, "")
    assert len(warnings) == 2


def test_issue_1153_sync_pairing_re_pair_runs_pin_off_ui_thread_and_blocks_double_submit(
    qapp, qtbot, tmp_path, monkeypatch
):
    """re_pair runs AdminPinVerifyWorker off UI thread, prevents double submits, and re-enables btn_pair."""
    import threading

    from cbpos.core.services.auth_service import AuthService
    from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog
    from cbpos.ui.workers import wait_for_background_jobs

    monkeypatch.setattr(ConfigService, "SETTINGS_FILE", os.path.join(tmp_path, "settings.json"))
    monkeypatch.setattr(ConfigService, "_settings", {})
    ConfigService.load()

    monkeypatch.setattr(SyncPairingDialog, "_start_fetch", lambda self: None)
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "9999")

    entered = threading.Event()
    release = threading.Event()
    threads = []

    def fake_verify(pin):
        threads.append(threading.current_thread())
        entered.set()
        assert release.wait(timeout=5)
        return None

    monkeypatch.setattr(AuthService, "verify_admin_pin", staticmethod(fake_verify))
    warnings = []
    monkeypatch.setattr("cbpos.ui.dialogs.sync_pairing_dialog.QMessageBox.warning", lambda *a, **k: warnings.append(a))

    dlg = SyncPairingDialog(host="127.0.0.1", port=5555, re_pair=True)
    dlg._presented_pem = "FAKE-PEM"
    dlg._presented_fp = "AA:BB"
    dlg.btn_pair.setEnabled(True)

    dlg._on_pair_clicked()
    assert entered.wait(timeout=5)
    assert dlg._pin_worker_running is True
    assert not dlg.btn_pair.isEnabled()

    # Double submit while worker is running must not spawn a second worker
    dlg._on_pair_clicked()
    release.set()
    qtbot.waitUntil(lambda: not dlg._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)

    assert len(threads) == 1
    assert threads[0] is not threading.main_thread()
    assert len(warnings) == 1
    assert dlg.btn_pair.isEnabled() is True
    assert ConfigService.get("sync_pinned_cert_fp") in (None, "")


def test_issue_1153_sync_pairing_ignores_stale_pin_result_after_close_and_session_change(
    qapp, qtbot, tmp_path, monkeypatch
):
    """Closing dialog or switching logged-in user discards stale AdminPinVerifyWorker result."""
    import threading
    from types import SimpleNamespace

    from cbpos.core.services.auth_service import AuthService
    from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog
    from cbpos.ui.workers import wait_for_background_jobs

    monkeypatch.setattr(ConfigService, "SETTINGS_FILE", os.path.join(tmp_path, "settings.json"))
    monkeypatch.setattr(ConfigService, "_settings", {})
    ConfigService.load()

    admin = SimpleNamespace(id=1, role=SimpleNamespace(name="Admin", access_level=10))
    monkeypatch.setattr(SyncPairingDialog, "_start_fetch", lambda self: None)
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "1234")
    info_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.dialogs.sync_pairing_dialog.QMessageBox.information", info_mock)

    # Case 1: Dialog closed (rejected) while verification is in flight
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(
        AuthService,
        "verify_admin_pin",
        staticmethod(lambda pin: (entered.set(), release.wait(timeout=5), admin)[2]),
    )
    dlg = SyncPairingDialog(host="127.0.0.1", port=5555, re_pair=True)
    dlg._presented_pem = "FAKE-PEM"
    dlg._presented_fp = "AA:BB"
    dlg.btn_pair.setEnabled(True)
    dlg._on_pair_clicked()
    assert entered.wait(timeout=5)
    dlg.reject()
    release.set()
    wait_for_background_jobs(3000)
    qapp.processEvents()
    assert ConfigService.get("sync_pinned_cert_fp") in (None, "")
    assert info_mock.call_count == 0

    # Case 2: Active user session changes while verification is in flight
    active_user = [SimpleNamespace(id=10)]
    monkeypatch.setattr(AuthService, "get_current_user", staticmethod(lambda: active_user[0]))
    entered2 = threading.Event()
    release2 = threading.Event()
    monkeypatch.setattr(
        AuthService,
        "verify_admin_pin",
        staticmethod(lambda pin: (entered2.set(), release2.wait(timeout=5), admin)[2]),
    )
    dlg2 = SyncPairingDialog(host="127.0.0.1", port=5555, re_pair=True)
    dlg2._presented_pem = "FAKE-PEM-2"
    dlg2._presented_fp = "CC:DD"
    dlg2.btn_pair.setEnabled(True)
    dlg2._on_pair_clicked()
    assert entered2.wait(timeout=5)
    active_user[0] = SimpleNamespace(id=20)
    release2.set()
    qtbot.waitUntil(lambda: not dlg2._pin_worker_running, timeout=3000)
    wait_for_background_jobs(3000)
    assert ConfigService.get("sync_pinned_cert_fp") in (None, "")
    assert info_mock.call_count == 0
    assert dlg2.btn_pair.isEnabled() is True
