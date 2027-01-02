"""Tests for network schema startup gate (#799)."""

from unittest.mock import patch

import pytest

from cbpos.ui.network_schema_gate import GateAction, NetworkSchemaGate, UpgradeWorker, decide


@pytest.mark.domain
def test_issue_799_gate_decide_pure_matrix():
    """Verify decide() pure function covers all branching conditions."""
    head = "e9f2a1b4c803"
    known = {"07efbe333f81", "e9f2a1b4c803"}

    # 1. Matches head -> CONTINUE
    assert decide(rev=head, head=head, known=known, is_owner=False) == GateAction.CONTINUE
    assert decide(rev=head, head=head, known=known, is_owner=True) == GateAction.CONTINUE

    # 2. None (fresh DB) -> CONTINUE
    assert decide(rev=None, head=head, known=known, is_owner=False) == GateAction.CONTINUE
    assert decide(rev=None, head=head, known=known, is_owner=True) == GateAction.CONTINUE

    # 3. Revision not in known set (DB is newer than this client) -> BLOCK_APP_TOO_OLD
    assert decide(rev="future_rev_999", head=head, known=known, is_owner=False) == GateAction.BLOCK_APP_TOO_OLD
    assert decide(rev="future_rev_999", head=head, known=known, is_owner=True) == GateAction.BLOCK_APP_TOO_OLD

    # 4. Revision behind head, machine is not owner -> BLOCK_NEEDS_OWNER_UPDATE
    assert decide(rev="07efbe333f81", head=head, known=known, is_owner=False) == GateAction.BLOCK_NEEDS_OWNER_UPDATE

    # 5. Revision behind head, machine is owner -> PROMPT_OWNER_UPDATE
    assert decide(rev="07efbe333f81", head=head, known=known, is_owner=True) == GateAction.PROMPT_OWNER_UPDATE


@pytest.mark.domain
def test_issue_799_upgrade_worker_signals():
    """Verify UpgradeWorker signals on success and failure."""
    worker = UpgradeWorker("sqlite:///:memory:", user_id=1)

    success_called = []
    error_called = []

    worker.success.connect(lambda: success_called.append(True))
    worker.error.connect(lambda err: error_called.append(err))

    with patch("cbpos.core.services.schema_migration_service.SchemaMigrationService.upgrade_with_lock") as mock_upgrade:
        mock_upgrade.return_value = None
        worker.run()
        assert len(success_called) == 1
        assert len(error_called) == 0

    with patch("cbpos.core.services.schema_migration_service.SchemaMigrationService.upgrade_with_lock") as mock_upgrade:
        mock_upgrade.side_effect = RuntimeError("Lock timeout")
        worker.run()
        assert len(error_called) == 1
        assert "Lock timeout" in error_called[0]


@pytest.mark.domain
def test_issue_799_gate_skipped_when_not_network_mode():
    """When DB_MODE is not network, check_and_gate proceeds immediately."""
    with patch("cbpos.core.services.config_service.ConfigService.get", return_value="local"):
        assert NetworkSchemaGate.check_and_gate() is True


def test_network_saved_password_and_bad_config(monkeypatch):
    from sqlalchemy.engine import make_url

    from cbpos.core.services.config_service import ConfigService

    settings = {"db_mode": "network", "network_db_password": "example%/@:!"}
    monkeypatch.setattr(ConfigService, "get", settings.get)
    uri = ConfigService.get_postgres_uri()
    assert make_url(uri).password == settings["network_db_password"]
    assert "example" not in str(uri)
    settings["network_db_port"] = "invalid"
    with patch("cbpos.ui.network_schema_gate.QMessageBox.critical"):
        assert not NetworkSchemaGate.check_and_gate()


def test_network_ignores_broken_local_db(tmp_path, monkeypatch):
    import main
    from cbpos.core.services.config_service import ConfigService

    (tmp_path / "cbpos.db").write_bytes(b"invalid" * 512)
    monkeypatch.setattr(main.Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main.Config, "DB_URI", f"sqlite:///{tmp_path / 'cbpos.db'}")
    monkeypatch.setattr(ConfigService, "get", {"db_mode": "network"}.get)
    assert main.run_migrations() is None


def test_issue_1115_r21_owner_upgrade_handles_failed_pin_without_unpack_error(qapp, monkeypatch):
    """Failed/None PIN response shows warning and returns False instead of raising TypeError."""
    from PyQt6.QtWidgets import QMessageBox

    from cbpos.core.services.auth_service import AuthService
    from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog

    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "0000")
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: None))

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a))

    assert NetworkSchemaGate._run_owner_upgrade("postgresql://u:p@host/db") is False
    assert len(warnings) == 1


def test_issue_1115_r21_owner_upgrade_rejects_non_admin_user(qapp, monkeypatch):
    """Valid PIN for a non-admin role is rejected without launching the upgrade worker."""
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QMessageBox

    from cbpos.core.services.auth_service import AuthService
    from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog

    cashier = SimpleNamespace(id=9, role=SimpleNamespace(name="Cashier", access_level=1))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "1234")
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: cashier))

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a))

    assert NetworkSchemaGate._run_owner_upgrade("postgresql://u:p@host/db") is False
    assert len(warnings) == 1


def test_issue_1115_t07_upgrade_failure_exits_modal_cleanly_while_blocking_escape(qapp, monkeypatch):
    """Upgrade failure closes modal programmatically and returns False, while Escape stays blocked."""
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QDialog, QMessageBox

    from cbpos.core.services.auth_service import AuthService
    from cbpos.core.services.schema_migration_service import SchemaMigrationService
    from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog

    admin = SimpleNamespace(id=1, role=SimpleNamespace(name="Admin", access_level=10))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "9999")
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: admin))
    monkeypatch.setattr(
        SchemaMigrationService,
        "upgrade_with_lock",
        classmethod(lambda cls, uri, user_id=None: (_ for _ in ()).throw(RuntimeError("boom upgrade"))),
    )

    escape_blocked = []
    orig_exec = QDialog.exec

    def bounded_exec(self):
        # Attempt Escape/reject while upgrade is running — must NOT close the dialog
        self.reject()
        escape_blocked.append(self.result() == 0)
        # Run with a safety timer so a broken modal never hangs the test runner
        from PyQt6.QtCore import QTimer

        timed_out = []
        timer = QTimer(self)
        timer.setSingleShot(True)

        def on_timeout():
            timed_out.append(True)
            QDialog.reject(self)

        timer.timeout.connect(on_timeout)
        timer.start(1500)
        try:
            res = orig_exec(self)
        finally:
            timer.stop()
        assert not timed_out, "Progress modal was trapped after upgrade failure!"
        return res

    monkeypatch.setattr(QDialog, "exec", bounded_exec)
    criticals = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: criticals.append(a))

    assert NetworkSchemaGate._run_owner_upgrade("postgresql://u:p@host/db") is False
    assert escape_blocked == [True, True]
    assert len(criticals) == 1
    assert "boom upgrade" in criticals[0][2]


@pytest.mark.domain
def test_issue_1153_admin_pin_verify_worker_success_failure_and_exception():
    """AdminPinVerifyWorker emits (user, ''), (None, ''), and (None, sanitized_error)."""
    from types import SimpleNamespace

    from cbpos.core.services.auth_service import AuthService
    from cbpos.ui.workers import AdminPinVerifyWorker

    admin = SimpleNamespace(id=1, role=SimpleNamespace(name="Admin", access_level=10))
    worker = AdminPinVerifyWorker("4321")
    results = []
    worker.finished_result.connect(lambda user, err: results.append((user, err)))

    with patch.object(AuthService, "verify_admin_pin", return_value=admin):
        worker.run()
    assert results[-1] == (admin, "")

    with patch.object(AuthService, "verify_admin_pin", return_value=None):
        worker.run()
    assert results[-1] == (None, "")

    with patch.object(AuthService, "verify_admin_pin", side_effect=RuntimeError("db down for 4321")):
        worker.run()
    assert results[-1][0] is None
    assert "4321" not in results[-1][1]
    assert "***" in results[-1][1]


@pytest.mark.domain
def test_issue_1153_t06_reload_catalog_worker_reads_error_code_property():
    """T06: ReloadCatalogWorker reads SyncClient.error_code property without TypeError."""
    from cbpos.infrastructure.sync_client import SyncClient
    from cbpos.ui.workers import ReloadCatalogWorker

    class _FakeSyncClient:
        def __init__(self, **kwargs):
            self._error_code = "catalog_checksum_mismatch"

        @property
        def error_code(self):
            return self._error_code

        def reload_ssl_context(self):
            return True

        def _pull_catalog(self, full_sync=True):
            return -1

    worker = ReloadCatalogWorker("TERM-02", "https://127.0.0.1:5555", "secret")
    outcomes = []
    worker.finished_result.connect(lambda ok, err: outcomes.append((ok, err)))

    with patch.object(SyncClient, "__new__", return_value=_FakeSyncClient()):
        worker.run()

    assert outcomes == [(False, "catalog_checksum_mismatch")]


def test_issue_1153_owner_upgrade_verifies_pin_off_ui_thread(qapp, monkeypatch):
    """NetworkSchemaGate runs verify_admin_pin on a background thread via AdminPinVerifyWorker."""
    import threading

    from PyQt6.QtWidgets import QMessageBox

    from cbpos.core.services.auth_service import AuthService
    from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog

    observed_threads = []

    def fake_verify(pin):
        observed_threads.append(threading.current_thread())
        return None

    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "9999")
    monkeypatch.setattr(AuthService, "verify_admin_pin", staticmethod(fake_verify))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a))

    assert NetworkSchemaGate._run_owner_upgrade("postgresql://u:p@host/db") is False
    assert len(observed_threads) == 1
    assert observed_threads[0] is not threading.main_thread()
    assert len(warnings) == 1
