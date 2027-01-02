"""Regression tests for off-UI-thread Network setup workers (#1057 / U0-SETTINGS-002)."""

import os
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.migration_service import MigrationService
from cbpos.core.services.schema_migration_service import SchemaMigrationService
from cbpos.i18n import _t
from cbpos.infrastructure import sync_tls
from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog
from cbpos.ui.views.settings_pages.network import NetworkPage
from cbpos.ui.workers import running_background_jobs, wait_for_background_jobs


@pytest.fixture
def network_page(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(sync_tls, "CERT_FILE", os.path.join(tmp_path, "sync_tls_cert.pem"))
    monkeypatch.setattr(sync_tls, "KEY_FILE", os.path.join(tmp_path, "sync_tls_key.pem"))
    page = NetworkPage()
    page.input_host.setText("10.0.0.5")
    page.input_port.setValue(5432)
    page.input_dbname.setText("cbpos")
    page.input_user.setText("posadmin")
    page.input_password.setText("Sup3r$ecret!Pass")
    yield page
    wait_for_background_jobs(3000)
    page.deleteLater()
    QApplication.processEvents()


def _make_heartbeat_counter(parent):
    ticks = [0]
    timer = QTimer(parent)
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))
    timer.start()
    return timer, ticks


@pytest.mark.parametrize(
    ("schema_state", "expected_confirm", "expected_copy_visible", "expected_empty_visible", "expected_update_visible"),
    [
        ("empty", False, True, True, False),
        ("ok", True, False, False, False),
        ("behind", False, False, False, True),
        ("newer", False, False, False, False),
    ],
)
def test_issue_1057_test_connection_runs_off_ui_thread_and_updates_schema_states(
    network_page,
    qtbot,
    monkeypatch,
    schema_state,
    expected_confirm,
    expected_copy_visible,
    expected_empty_visible,
    expected_update_visible,
):
    entered = threading.Event()
    release = threading.Event()
    observed_threads = []
    call_count = [0]

    @classmethod
    def fake_test_conn(cls, *, host, port, dbname, user, password):
        call_count[0] += 1
        observed_threads.append(("test", threading.current_thread()))
        entered.set()
        assert release.wait(timeout=5)
        return True, "Connected"

    @classmethod
    def fake_inspect(cls, db_uri):
        observed_threads.append(("inspect", threading.current_thread()))
        return schema_state

    monkeypatch.setattr(SchemaMigrationService, "test_network_connection", fake_test_conn)
    monkeypatch.setattr(SchemaMigrationService, "inspect_schema_state", fake_inspect)
    info_mock = MagicMock()
    monkeypatch.setattr(
        "cbpos.ui.views.settings_pages.network.QMessageBox.information",
        info_mock,
    )

    timer, ticks = _make_heartbeat_counter(network_page)
    try:
        network_page._test_connection()
        assert entered.wait(timeout=5)

        assert network_page._network_busy is True
        assert not network_page.btn_test.isEnabled()
        assert not network_page.btn_migrate.isEnabled()
        assert not network_page.btn_switch.isEnabled()

        # Re-entrant clicks while in flight are ignored.
        network_page._test_connection()
        qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)

        release.set()
        qtbot.waitUntil(lambda: not network_page._network_busy, timeout=3000)
    finally:
        timer.stop()

    assert call_count[0] == 1
    assert len(observed_threads) == 2
    assert all(t is not threading.main_thread() for _, t in observed_threads)
    assert info_mock.call_count == 1
    assert network_page.connection_tested is True
    assert network_page.btn_test.isEnabled()
    assert network_page.btn_migrate.isEnabled()
    assert network_page.database_card.isEnabled()
    assert network_page.confirm_card.isEnabled() is expected_confirm
    assert (not network_page.btn_copy_data.isHidden()) is expected_copy_visible
    assert (not network_page.btn_start_empty.isHidden()) is expected_empty_visible
    assert (not network_page.btn_make_main_update.isHidden()) is expected_update_visible


def test_issue_1057_start_empty_runs_pin_and_init_off_ui_thread(network_page, qtbot, monkeypatch):
    network_page.connection_tested = True
    network_page._current_pg_url = "postgresql+psycopg2://posadmin:Sup3r$ecret!Pass@10.0.0.5:5432/cbpos"
    network_page.database_card.setEnabled(True)
    network_page.btn_copy_data.setVisible(True)
    network_page.btn_start_empty.setVisible(True)

    entered = threading.Event()
    release = threading.Event()
    observed_threads = []

    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "998877")

    @staticmethod
    def fake_auth_pin(pin):
        observed_threads.append(("auth", threading.current_thread()))
        entered.set()
        assert release.wait(timeout=5)
        return SimpleNamespace(id=7, role=SimpleNamespace(access_level=10, name="Admin"))

    @classmethod
    def fake_init_empty(cls, db_uri, owner_host):
        observed_threads.append(("init_empty", threading.current_thread()))

    @classmethod
    def fake_inspect(cls, db_uri):
        observed_threads.append(("inspect", threading.current_thread()))
        return "ok"

    monkeypatch.setattr(AuthService, "authenticate_pin", fake_auth_pin)
    monkeypatch.setattr(SchemaMigrationService, "initialize_empty_network_database", fake_init_empty)
    monkeypatch.setattr(SchemaMigrationService, "inspect_schema_state", fake_inspect)
    info_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.information", info_mock)

    timer, ticks = _make_heartbeat_counter(network_page)
    try:
        network_page._on_start_empty_clicked()
        assert entered.wait(timeout=5)

        assert network_page._network_busy is True
        assert not network_page.btn_start_empty.isEnabled()
        assert not network_page.btn_copy_data.isEnabled()
        qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)

        release.set()
        qtbot.waitUntil(lambda: not network_page._network_busy, timeout=3000)
    finally:
        timer.stop()

    assert len(observed_threads) == 3
    assert all(t is not threading.main_thread() for _, t in observed_threads)
    assert network_page._network_schema_owner is True
    assert network_page.confirm_card.isEnabled() is True
    assert info_mock.call_count == 1


def test_issue_1057_start_empty_auth_failure_re_enables_controls(network_page, qtbot, monkeypatch):
    network_page.connection_tested = True
    network_page._current_pg_url = "postgresql+psycopg2://posadmin:Sup3r$ecret!Pass@10.0.0.5:5432/cbpos"
    network_page.database_card.setEnabled(True)
    network_page.btn_start_empty.setVisible(True)
    network_page.btn_start_empty.setEnabled(True)

    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "0000")
    monkeypatch.setattr(AuthService, "authenticate_pin", staticmethod(lambda pin: None))
    warn_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.warning", warn_mock)

    network_page._on_start_empty_clicked()
    qtbot.waitUntil(lambda: not network_page._network_busy, timeout=3000)

    warn_mock.assert_called_once()
    assert warn_mock.call_args[0][2] == _t("permission.admin_override_failed")
    assert network_page.btn_start_empty.isEnabled() is True
    assert network_page._network_schema_owner is False


def test_issue_1057_make_main_update_runs_pin_and_upgrade_off_ui_thread(network_page, qtbot, monkeypatch):
    network_page.connection_tested = True
    network_page._current_pg_url = "postgresql+psycopg2://posadmin:Sup3r$ecret!Pass@10.0.0.5:5432/cbpos"
    network_page.database_card.setEnabled(True)
    network_page.btn_make_main_update.setVisible(True)

    entered = threading.Event()
    release = threading.Event()
    observed_threads = []

    monkeypatch.setattr(AdminPinDialog, "exec", lambda self: 1)
    monkeypatch.setattr(AdminPinDialog, "pin", lambda self: "998877")

    @staticmethod
    def fake_auth_pin(pin):
        observed_threads.append(("auth", threading.current_thread()))
        return SimpleNamespace(id=3, role=SimpleNamespace(access_level=9, name="Admin"))

    @classmethod
    def fake_upgrade(cls, db_uri, owner_host, user_id=None):
        observed_threads.append(("upgrade", threading.current_thread()))
        entered.set()
        assert release.wait(timeout=5)
        assert user_id == 3

    @classmethod
    def fake_inspect(cls, db_uri):
        observed_threads.append(("inspect", threading.current_thread()))
        return "ok"

    monkeypatch.setattr(AuthService, "authenticate_pin", fake_auth_pin)
    monkeypatch.setattr(SchemaMigrationService, "upgrade_and_set_owner_host", fake_upgrade)
    monkeypatch.setattr(SchemaMigrationService, "inspect_schema_state", fake_inspect)
    info_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.information", info_mock)

    timer, ticks = _make_heartbeat_counter(network_page)
    try:
        network_page._on_make_main_update_clicked()
        assert entered.wait(timeout=5)

        assert network_page._network_busy is True
        assert not network_page.btn_make_main_update.isEnabled()
        qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)

        release.set()
        qtbot.waitUntil(lambda: not network_page._network_busy, timeout=3000)
    finally:
        timer.stop()

    assert len(observed_threads) == 3
    assert all(t is not threading.main_thread() for _, t in observed_threads)
    assert network_page._network_schema_owner is True
    assert network_page.confirm_card.isEnabled() is True
    info_mock.assert_called_once()


def test_issue_1057_copy_data_migration_runs_off_ui_thread_with_live_progress(network_page, qtbot, monkeypatch):
    network_page.connection_tested = True
    network_page._current_pg_url = "postgresql+psycopg2://posadmin:Sup3r$ecret!Pass@10.0.0.5:5432/cbpos"
    network_page.database_card.setEnabled(True)
    network_page.btn_copy_data.setVisible(True)

    entered = threading.Event()
    release = threading.Event()
    observed_threads = []

    monkeypatch.setattr(
        "cbpos.ui.views.settings_pages.network.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    info_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.information", info_mock)

    @staticmethod
    def fake_migrate(sqlite_url, postgres_url):
        observed_threads.append(("migrate", threading.current_thread()))
        entered.set()
        assert release.wait(timeout=5)
        return True, "12 rows"

    @classmethod
    def fake_inspect(cls, db_uri):
        observed_threads.append(("inspect", threading.current_thread()))
        return "ok"

    monkeypatch.setattr(MigrationService, "migrate_sqlite_to_postgres", fake_migrate)
    monkeypatch.setattr(SchemaMigrationService, "inspect_schema_state", fake_inspect)

    timer, ticks = _make_heartbeat_counter(network_page)
    try:
        network_page._on_copy_data_clicked()
        assert entered.wait(timeout=5)

        assert network_page._network_busy is True
        assert network_page._network_progress is not None
        assert not network_page.btn_copy_data.isEnabled()
        qtbot.waitUntil(lambda: ticks[0] >= 3, timeout=2000)

        release.set()
        qtbot.waitUntil(lambda: not network_page._network_busy, timeout=3000)
    finally:
        timer.stop()

    assert len(observed_threads) == 2
    assert all(t is not threading.main_thread() for _, t in observed_threads)
    assert network_page._network_progress is None
    assert network_page.confirm_card.isEnabled() is True
    info_mock.assert_called_once()


def test_issue_1057_error_messages_redact_password_and_pin(network_page, qtbot, monkeypatch):
    secret = "Sup3r$ecret!Pass"
    leaked_uri = f"postgresql+psycopg2://posadmin:{secret}@10.0.0.5:5432/cbpos"

    monkeypatch.setattr(
        SchemaMigrationService,
        "test_network_connection",
        classmethod(lambda cls, **kwargs: (False, f"Auth failed for {leaked_uri} (pw={secret})")),
    )
    crit_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.critical", crit_mock)

    network_page._test_connection()
    qtbot.waitUntil(lambda: not network_page._network_busy, timeout=3000)

    crit_mock.assert_called_once()
    msg = crit_mock.call_args[0][2]
    assert secret not in msg
    assert "***" in msg

    # Schema inspection error during successful connection also redacts secret.
    monkeypatch.setattr(
        SchemaMigrationService,
        "test_network_connection",
        classmethod(lambda cls, **kwargs: (True, "ok")),
    )

    @classmethod
    def fake_inspect_fail(cls, db_uri):
        raise RuntimeError(f"Broken URI {db_uri} with {secret}")

    monkeypatch.setattr(SchemaMigrationService, "inspect_schema_state", fake_inspect_fail)
    info_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.information", info_mock)

    network_page._test_connection()
    qtbot.waitUntil(lambda: not network_page._network_busy, timeout=3000)

    desc = network_page.lbl_db_state_desc.text()
    assert secret not in desc
    assert "***" in desc


def test_issue_1057_page_destroyed_mid_flight_does_not_crash(qapp, tmp_path, qtbot, monkeypatch):
    monkeypatch.setattr(sync_tls, "CERT_FILE", os.path.join(tmp_path, "sync_tls_cert.pem"))
    monkeypatch.setattr(sync_tls, "KEY_FILE", os.path.join(tmp_path, "sync_tls_key.pem"))
    page = NetworkPage()
    page.input_host.setText("10.0.0.5")
    page.input_port.setValue(5432)
    page.input_dbname.setText("cbpos")
    page.input_user.setText("posadmin")
    page.input_password.setText("Sup3r$ecret!Pass")

    entered = threading.Event()
    release = threading.Event()

    @classmethod
    def slow_test(cls, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return True, "ok"

    monkeypatch.setattr(SchemaMigrationService, "test_network_connection", slow_test)
    monkeypatch.setattr(SchemaMigrationService, "inspect_schema_state", classmethod(lambda cls, db_uri: "ok"))
    info_mock = MagicMock()
    monkeypatch.setattr("cbpos.ui.views.settings_pages.network.QMessageBox.information", info_mock)

    page._test_connection()
    assert entered.wait(timeout=5)

    page.deleteLater()
    qtbot.waitUntil(lambda: page._is_destroyed, timeout=2000)

    release.set()
    qtbot.waitUntil(lambda: not running_background_jobs(), timeout=3000)
    QApplication.processEvents()

    assert info_mock.call_count == 0
