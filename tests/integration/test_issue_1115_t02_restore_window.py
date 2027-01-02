"""Regression tests for #1115 (AU01 T02): exclusive restore window.

Verifies that BackupService.restore_backup() drains in-flight SyncServer
requests before taking its pre-restore safety snapshot, rejects new sync
requests with HTTP 503 {"error": "restore_in_progress"} while restoring,
keeps the gate closed after commit or rollback_failed until restart,
resumes cleanly on pre-swap failure or drain timeout, and that SyncClient
keeps local rows unsynced on HTTP 503.
"""

import json
import os
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
import pyzipper
from sqlalchemy import URL, create_engine, event
from sqlalchemy.orm import sessionmaker

from cbpos.core.models import Base, Permission, Product, Role, Sale, SaleItem, StockMovement, SyncDeletion, User
from cbpos.core.services.backup_service import BackupError, BackupService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.schema_migration_service import MigrationError, SchemaMigrationService
from cbpos.core.services.sync_apply_service import SyncApplyService
from cbpos.core.services.sync_protocol import (
    EP_HEARTBEAT,
    EP_PULL_CATALOG,
    EP_PULL_STOCK,
    EP_PUSH_AUDIT,
    EP_PUSH_TRANSACTIONS,
    EP_REGISTER,
    make_envelope,
    model_to_dict,
    sync_json_dumps,
)
from cbpos.infrastructure import sync_server, sync_tls
from cbpos.infrastructure.sync_client import SyncClient
from cbpos.infrastructure.sync_server import SyncServer, prune_old_sync_deletions
from tests.helpers.backup_helpers import isolate_config_service, make_pos_db, read_marker

SHOP_PASSWORD = "shop-secret-1115"
SYNC_SECRET = "sync-secret-1115"
MAIN_ID = "TERM-01"
TILL_ID = "TILL-02"


class _TempDatabase:
    """Drop-in stand-in for cbpos.core.database.Database bound to a tmp_path SQLite file."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.engine = None
        self.SessionLocal = None
        self._init_engine()

    def _init_engine(self) -> None:
        self.engine = create_engine(
            URL.create("sqlite", database=str(self.db_path)),
            echo=False,
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(self.engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )

    @contextmanager
    def get_session(self):
        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def _seed_pos_db(db_path: Path, marker: str = "live data") -> tuple[_TempDatabase, dict[str, int]]:
    """Create a migrated schema DB with user, product, and an old SyncDeletion."""
    db = _TempDatabase(db_path)
    Base.metadata.create_all(db.engine)
    with db.get_session() as s:
        perm = Permission(code="sell")
        role = Role(name="Cashier", permissions=[perm])
        user = User(username="cashier", pin_hash="hash", role=role)
        product = Product(
            name_en=marker,
            barcode="123456",
            price=Decimal("100.00"),
            cost=Decimal("50.00"),
            stock_qty=Decimal("20"),
        )
        old_del = SyncDeletion(
            table_name="products",
            row_id=999,
            deleted_at=datetime(2020, 1, 1, 0, 0, 0),
        )
        s.add_all([perm, role, user, product, old_del])
        s.flush()
        ids = {"user_id": user.id, "product_id": product.id}
    SchemaMigrationService.stamp_head(db.engine.url)
    return db, ids


def _encrypted_zip(path: Path, members: dict[str, bytes], password: str = SHOP_PASSWORD) -> str:
    with pyzipper.AESZipFile(path, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as zf:
        zf.setpassword(password.encode())
        for name, data in members.items():
            zf.writestr(name, data)
    return str(path)


def _http_request(
    port: int,
    cert_pem: str,
    method: str,
    path: str,
    payload: dict | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict]:
    ctx = sync_tls.build_client_ssl_context(cert_pem)
    headers = {"X-Sync-Token": SYNC_SECRET}
    data = None
    if payload is not None:
        data = sync_json_dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(f"https://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _make_movement_envelope(product_id: int, user_id: int, movement_id: int, sequence: int = 1) -> dict:
    movement = StockMovement(
        id=movement_id,
        product_id=product_id,
        user_id=user_id,
        timestamp=datetime.now(),
        qty_change=Decimal("-2"),
        balance_after=Decimal("18"),
        type="SALE",
        terminal_id=TILL_ID,
    )
    return make_envelope(
        TILL_ID,
        "PUSH_TRANSACTIONS",
        {"stock_movements": [model_to_dict(movement)]},
        sequence=sequence,
        db_instance_id="inst-till-02",
    )


@pytest.fixture
def live_env(tmp_path, monkeypatch):
    """Isolated DATA_DIR, ConfigService, temp DB, and real TLS SyncServer."""
    isolate_config_service(monkeypatch, tmp_path)
    ConfigService.set_backup_password(SHOP_PASSWORD)
    ConfigService.set("sync_shared_secret", SYNC_SECRET)
    ConfigService.set("terminal_mode", "main")
    ConfigService.set("terminal_id", MAIN_ID)
    ConfigService.set("db_mode", "standalone")

    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    monkeypatch.setattr(sync_tls, "CERT_FILE", str(cert_path))
    monkeypatch.setattr(sync_tls, "KEY_FILE", str(key_path))
    sync_tls.get_or_create_certificate()
    cert_pem = cert_path.read_text(encoding="ascii")

    db_path = tmp_path / "cbpos.db"
    live_db, ids = _seed_pos_db(db_path, marker="live data")

    backup_src = tmp_path / "backup_src.db"
    make_pos_db(backup_src, marker="restored data")
    backup_zip = _encrypted_zip(
        tmp_path / "backup.zip",
        {
            "cbpos.db": backup_src.read_bytes(),
            "settings.json": (tmp_path / "settings.json").read_bytes(),
        },
    )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    with (
        patch("cbpos.core.services.backup_service.Config") as mock_config,
        patch("cbpos.core.database.Database", return_value=live_db),
        patch("cbpos.infrastructure.sync_server.Database", return_value=live_db),
    ):
        mock_config.BASE_DIR = tmp_path
        mock_config.DATA_DIR = tmp_path
        mock_config.DB_URI = str(URL.create("sqlite", database=str(db_path)))

        server = SyncServer(port=port)
        server.start()
        try:
            for _ in range(200):
                if server._running and server._server is not None:
                    break
                time.sleep(0.02)
            else:
                pytest.fail("SyncServer did not start in time")

            yield {
                "tmp_path": tmp_path,
                "db_path": db_path,
                "live_db": live_db,
                "ids": ids,
                "backup_zip": backup_zip,
                "snapshots": tmp_path / "snaps",
                "port": port,
                "cert_pem": cert_pem,
                "server": server,
            }
        finally:
            server.stop()
            live_db.engine.dispose()
            if hasattr(sync_server, "reset_restore_gate"):
                sync_server.reset_restore_gate()


def test_issue_1115_mid_swap_push_and_all_routes_return_503(live_env, monkeypatch):
    """While restore is paused mid-swap, every sync route returns HTTP 503 restore_in_progress."""
    entered_publish = threading.Event()
    release_publish = threading.Event()
    real_publish = BackupService._publish_restore

    def paused_publish(archive, db_file):
        entered_publish.set()
        assert release_publish.wait(timeout=10), "timed out waiting to release publish"
        return real_publish(archive, db_file)

    monkeypatch.setattr(BackupService, "_publish_restore", paused_publish)

    result_box: dict = {}

    def run_restore():
        try:
            result_box["ok"] = BackupService.restore_backup(
                live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"])
            )
        except BaseException as exc:
            result_box["error"] = exc

    t = threading.Thread(target=run_restore)
    t.start()
    try:
        assert entered_publish.wait(timeout=10), "restore never reached _publish_restore"

        port, cert_pem = live_env["port"], live_env["cert_pem"]
        env = _make_movement_envelope(live_env["ids"]["product_id"], live_env["ids"]["user_id"], movement_id=101)
        checks = [
            ("POST", EP_PUSH_TRANSACTIONS, env),
            (
                "POST",
                EP_PUSH_AUDIT,
                make_envelope(TILL_ID, "PUSH_AUDIT", {"audit_logs": []}, db_instance_id="inst-till-02"),
            ),
            (
                "POST",
                EP_REGISTER,
                {"terminal_id": TILL_ID, "protocol_version": "1.1", "db_instance_id": "inst-till-02"},
            ),
            ("GET", EP_PULL_CATALOG, None),
            ("GET", EP_PULL_STOCK, None),
            ("GET", EP_HEARTBEAT, None),
        ]
        for method, path, payload in checks:
            status, body = _http_request(port, cert_pem, method, path, payload)
            assert status == 503, f"{method} {path} returned {status} ({body}) during restore"
            assert body == {"error": "restore_in_progress"}

        assert prune_old_sync_deletions(db=live_env["live_db"]) == 0
    finally:
        release_publish.set()
        t.join(timeout=10)

    assert result_box.get("ok") is True, result_box
    assert read_marker(live_env["db_path"]) == "restored data"


def test_issue_1115_inflight_push_drains_before_safety_snapshot(live_env, monkeypatch):
    """An in-flight push finishes and is captured in the safety snapshot before swap."""
    entered_apply = threading.Event()
    release_apply = threading.Event()
    snapshot_started = threading.Event()
    real_apply = SyncApplyService.apply_batch
    real_create_backup = BackupService.create_backup

    first_call = True
    lock = threading.Lock()

    def paused_apply(self, payload):
        nonlocal first_call
        should_pause = False
        with lock:
            if first_call:
                first_call = False
                should_pause = True
        if should_pause:
            entered_apply.set()
            assert release_apply.wait(timeout=10), "timed out waiting to release apply_batch"
        return real_apply(self, payload)

    def watched_create_backup(destination_dir, password, kind="manual"):
        if kind == "snapshot":
            snapshot_started.set()
        return real_create_backup(destination_dir, password, kind=kind)

    monkeypatch.setattr(SyncApplyService, "apply_batch", paused_apply)
    monkeypatch.setattr(BackupService, "create_backup", watched_create_backup)

    inflight_box: dict = {}
    restore_box: dict = {}
    port, cert_pem = live_env["port"], live_env["cert_pem"]
    env1 = _make_movement_envelope(
        live_env["ids"]["product_id"], live_env["ids"]["user_id"], movement_id=201, sequence=1
    )
    env2 = _make_movement_envelope(
        live_env["ids"]["product_id"], live_env["ids"]["user_id"], movement_id=202, sequence=2
    )

    def run_inflight_push():
        inflight_box["resp"] = _http_request(port, cert_pem, "POST", EP_PUSH_TRANSACTIONS, env1)

    def run_restore():
        try:
            restore_box["ok"] = BackupService.restore_backup(
                live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"])
            )
        except BaseException as exc:
            restore_box["error"] = exc

    t_push = threading.Thread(target=run_inflight_push)
    t_push.start()
    t_restore = threading.Thread(target=run_restore)
    try:
        assert entered_apply.wait(timeout=10), "in-flight push never entered apply_batch"

        t_restore.start()

        # Poll deterministically until restore has claimed the exclusive gate
        # (no fixed sleep race on slow CI workers).
        deadline = time.monotonic() + 5.0
        while not sync_server._restore_active:
            assert time.monotonic() < deadline, "restore never acquired _restore_active"
            time.sleep(0.01)

        assert not snapshot_started.wait(timeout=0.05), "safety snapshot started before in-flight push finished"

        # A second push arriving while restore is waiting to drain must get 503 immediately.
        status2, body2 = _http_request(port, cert_pem, "POST", EP_PUSH_TRANSACTIONS, env2)
        assert status2 == 503
        assert body2 == {"error": "restore_in_progress"}
    finally:
        # Let the in-flight push finish and commit.
        release_apply.set()
        t_push.join(timeout=10)
        if t_restore.is_alive() or t_restore.ident is not None:
            t_restore.join(timeout=10)

    assert inflight_box["resp"][0] == 200
    assert restore_box.get("ok") is True, restore_box

    # The pre-restore safety snapshot must contain the stock movement from thread 1.
    (snapshot_zip,) = live_env["snapshots"].glob("*.pre_restore.zip")
    snap_db = live_env["tmp_path"] / "extracted_snap.db"
    with pyzipper.AESZipFile(snapshot_zip, "r") as zf:
        zf.setpassword(SHOP_PASSWORD.encode())
        snap_db.write_bytes(zf.read("cbpos.db"))
    conn = sqlite3.connect(snap_db)
    try:
        count = conn.execute("SELECT COUNT(*) FROM stock_movements WHERE terminal_id = ?", (TILL_ID,)).fetchone()[0]
    finally:
        conn.close()
    assert count == 1, "safety snapshot missed the in-flight committed stock movement"


def test_issue_1115_drain_timeout_fails_closed_and_resumes(live_env, monkeypatch):
    """If in-flight requests don't drain in time, restore raises db_in_use and server resumes."""
    entered_apply = threading.Event()
    release_apply = threading.Event()
    real_apply = SyncApplyService.apply_batch
    real_window = sync_server.exclusive_restore_window

    def paused_apply(self, payload):
        entered_apply.set()
        assert release_apply.wait(timeout=10)
        return real_apply(self, payload)

    monkeypatch.setattr(SyncApplyService, "apply_batch", paused_apply)
    monkeypatch.setattr(sync_server, "exclusive_restore_window", lambda timeout=30.0: real_window(timeout=0.15))

    port, cert_pem = live_env["port"], live_env["cert_pem"]
    env1 = _make_movement_envelope(live_env["ids"]["product_id"], live_env["ids"]["user_id"], movement_id=301)
    inflight_box: dict = {}

    t_push = threading.Thread(
        target=lambda: inflight_box.setdefault(
            "resp", _http_request(port, cert_pem, "POST", EP_PUSH_TRANSACTIONS, env1)
        )
    )
    t_push.start()
    try:
        assert entered_apply.wait(timeout=10)

        with pytest.raises(BackupError) as exc:
            BackupService.restore_backup(live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"]))

        assert exc.value.code == "db_in_use"
        assert read_marker(live_env["db_path"]) == "live data"
        assert not live_env["snapshots"].exists() or not list(live_env["snapshots"].glob("*.pre_restore.zip"))
    finally:
        release_apply.set()
        t_push.join(timeout=10)

    assert inflight_box["resp"][0] == 200

    # After timeout rollback of the gate, the server resumes accepting requests.
    hb_status, hb_body = _http_request(port, cert_pem, "GET", EP_HEARTBEAT)
    assert hb_status == 200
    assert hb_body["status"] == "ok"


def test_issue_1115_post_restore_success_keeps_server_closed(live_env):
    """After a successful restore, SyncServer stays in 503 mode until restart."""
    assert (
        BackupService.restore_backup(live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"]))
        is True
    )
    assert read_marker(live_env["db_path"]) == "restored data"

    port, cert_pem = live_env["port"], live_env["cert_pem"]
    env = _make_movement_envelope(live_env["ids"]["product_id"], live_env["ids"]["user_id"], movement_id=401)
    for method, path, payload in (
        ("POST", EP_PUSH_TRANSACTIONS, env),
        ("GET", EP_PULL_CATALOG, None),
        ("GET", EP_HEARTBEAT, None),
    ):
        status, body = _http_request(port, cert_pem, method, path, payload)
        assert status == 503
        assert body == {"error": "restore_in_progress"}


def test_issue_1115_preswap_failures_resume_serving(live_env, monkeypatch):
    """Pre-swap failures (wrong password, no_password, snapshot_failed, migration_failed) reopen the gate."""
    port, cert_pem = live_env["port"], live_env["cert_pem"]

    # 1. Wrong password
    with pytest.raises(BackupError) as exc:
        BackupService.restore_backup(live_env["backup_zip"], "wrong-pwd", snapshot_dir=str(live_env["snapshots"]))
    assert exc.value.code == "wrong_password"
    assert _http_request(port, cert_pem, "GET", EP_HEARTBEAT)[0] == 200

    # 2. Missing shop backup password (fails inside exclusive_restore_window before snapshot)
    (live_env["tmp_path"] / ".backup_password").unlink()
    try:
        with pytest.raises(BackupError) as exc:
            BackupService.restore_backup(live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"]))
        assert exc.value.code == "no_password"
        assert _http_request(port, cert_pem, "GET", EP_HEARTBEAT)[0] == 200
    finally:
        ConfigService.set_backup_password(SHOP_PASSWORD)

    # 3. Snapshot failure
    real_create = BackupService.create_backup

    def fail_snapshot(destination_dir, password, kind="manual"):
        if kind == "snapshot":
            raise OSError("disk full")
        return real_create(destination_dir, password, kind=kind)

    with (
        patch.object(BackupService, "create_backup", side_effect=fail_snapshot),
        pytest.raises(BackupError) as exc,
    ):
        BackupService.restore_backup(live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"]))
    assert exc.value.code == "snapshot_failed"
    assert _http_request(port, cert_pem, "GET", EP_HEARTBEAT)[0] == 200

    # 4. Migration failure (only on the restored DB, not the safety snapshot verification)
    real_migrate = SchemaMigrationService.migrate_to_head

    def fail_migrate(db_uri, status=None):
        if read_marker(Path(db_uri.database)) == "live data":
            return real_migrate(db_uri, status)
        raise MigrationError("corrupt_schema", "injected migration error")

    with (
        patch.object(SchemaMigrationService, "migrate_to_head", side_effect=fail_migrate),
        pytest.raises(BackupError) as exc,
    ):
        BackupService.restore_backup(live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"]))
    assert exc.value.code == "migration_failed"
    assert _http_request(port, cert_pem, "GET", EP_HEARTBEAT)[0] == 200
    assert read_marker(live_env["db_path"]) == "live data"


def test_issue_1115_rollback_failed_keeps_server_closed(live_env, monkeypatch):
    """When rollback_failed happens, SyncServer stays permanently closed (503) until restart."""
    replace = os.replace
    published_settings = False
    settings_path = live_env["tmp_path"] / "settings.json"
    db_path = live_env["db_path"]

    def fail_commit_and_rollback(src, dest):
        nonlocal published_settings
        if Path(dest) == db_path:
            raise PermissionError("db locked")
        if Path(dest) == settings_path:
            if published_settings:
                raise PermissionError("rollback locked")
            published_settings = True
        return replace(src, dest)

    monkeypatch.setattr(os, "replace", fail_commit_and_rollback)

    with pytest.raises(BackupError) as exc:
        BackupService.restore_backup(live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"]))
    assert exc.value.code == "rollback_failed"

    port, cert_pem = live_env["port"], live_env["cert_pem"]
    env = _make_movement_envelope(live_env["ids"]["product_id"], live_env["ids"]["user_id"], movement_id=601)
    status, body = _http_request(port, cert_pem, "POST", EP_PUSH_TRANSACTIONS, env)
    assert status == 503
    assert body == {"error": "restore_in_progress"}


def test_issue_1115_sync_client_keeps_rows_unsynced_on_503(live_env):
    """SyncClient._push_transactions() receiving HTTP 503 keeps local rows unsynced for retry."""
    till_db_path = live_env["tmp_path"] / "till.db"
    till_db, till_ids = _seed_pos_db(till_db_path, marker="till product")
    try:
        with till_db.get_session() as s:
            sale = Sale(
                document_number="TILL02-INV-2027-00001",
                date=datetime.now(),
                user_id=till_ids["user_id"],
                terminal_id=TILL_ID,
                origin_terminal_id=TILL_ID,
                total_amount=Decimal("100.00"),
                net_revenue=Decimal("100.00"),
                payment_method="CASH",
                synced=False,
            )
            sale.items.append(
                SaleItem(
                    product_id=till_ids["product_id"],
                    qty=Decimal("1"),
                    unit_price=Decimal("100.00"),
                    original_price=Decimal("100.00"),
                    subtotal=Decimal("100.00"),
                )
            )
            mv = StockMovement(
                product_id=till_ids["product_id"],
                user_id=till_ids["user_id"],
                timestamp=datetime.now(),
                qty_change=Decimal("-1"),
                balance_after=Decimal("19"),
                type="SALE",
                terminal_id=TILL_ID,
                synced=False,
            )
            s.add_all([sale, mv])
            s.flush()
            sale_id, mv_id = sale.id, mv.id

        ConfigService.set("sync_pinned_cert_pem", live_env["cert_pem"])
        client = SyncClient(
            terminal_id=TILL_ID,
            server_address=f"127.0.0.1:{live_env['port']}",
            shared_secret=SYNC_SECRET,
        )

        with (
            patch("cbpos.infrastructure.sync_client.Database", return_value=till_db),
            patch("cbpos.core.services.local_identity_service.Database", return_value=till_db),
            sync_server.exclusive_restore_window(),
        ):
            pushed = client._push_transactions()

        assert pushed == -1
        assert client._last_request_status == 503
        assert client.error_code == "restore_in_progress"
        assert client.state == SyncClient.STATE_ERROR
        assert mv_id in client._uncertain_push_movement_ids

        with till_db.get_session() as s:
            assert s.get(Sale, sale_id).synced is False
            assert s.get(StockMovement, mv_id).synced is False

        # Once restore window closes without committing, retry succeeds cleanly.
        with (
            patch("cbpos.infrastructure.sync_client.Database", return_value=till_db),
            patch("cbpos.core.services.local_identity_service.Database", return_value=till_db),
        ):
            pushed_retry = client._push_transactions()

        assert pushed_retry > 0
        with till_db.get_session() as s:
            assert s.get(Sale, sale_id).synced is True
            assert s.get(StockMovement, mv_id).synced is True
    finally:
        till_db.engine.dispose()


def test_issue_1115_second_restore_fails_closed_after_keep_closed(live_env):
    """Concurrent and sequential restore attempts fail closed once keep_closed() is set."""
    # Part A: Concurrent caller B blocked in exclusive_restore_window fails closed
    # when caller A commits with gate.keep_closed().
    entered_a = threading.Event()
    release_a = threading.Event()
    b_error: list[BaseException] = []
    b_started = threading.Event()

    def caller_a():
        with sync_server.exclusive_restore_window(timeout=5.0) as gate:
            entered_a.set()
            assert release_a.wait(timeout=5.0)
            gate.keep_closed()

    def caller_b():
        b_started.set()
        try:
            with sync_server.exclusive_restore_window(timeout=5.0):
                pass
        except BaseException as exc:
            b_error.append(exc)

    ta = threading.Thread(target=caller_a)
    tb = threading.Thread(target=caller_b)
    ta.start()
    try:
        assert entered_a.wait(timeout=5.0)
        tb.start()
        assert b_started.wait(timeout=5.0)
        # Ensure caller B is actually blocked in _restore_cond.wait() before releasing A.
        time.sleep(0.05)
        assert tb.is_alive()
    finally:
        release_a.set()
        ta.join(timeout=5.0)
        tb.join(timeout=5.0)

    assert len(b_error) == 1
    assert isinstance(b_error[0], RuntimeError)
    assert "restart required" in str(b_error[0]).lower()
    assert sync_server._restore_keep_closed is True
    assert sync_server._restore_active is False

    # Part B: Sequential BackupService.restore_backup() after commit fails closed
    # with BackupError("db_in_use") and leaves the DB untouched.
    with pytest.raises(BackupError) as exc:
        BackupService.restore_backup(live_env["backup_zip"], SHOP_PASSWORD, snapshot_dir=str(live_env["snapshots"]))
    assert exc.value.code == "db_in_use"
    assert read_marker(live_env["db_path"]) == "live data"
    assert _http_request(live_env["port"], live_env["cert_pem"], "GET", EP_HEARTBEAT)[0] == 503
