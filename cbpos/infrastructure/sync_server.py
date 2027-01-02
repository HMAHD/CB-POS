"""
Sync Server for CB-POS Multi-Terminal LAN Sync.

Runs an HTTP server in a QThread on the Main PC.  Terminals connect
over LAN to push transactions and pull catalog/stock updates.

The server is intentionally simple — uses Python's built-in
``http.server`` so there are zero external dependencies.
"""

import hmac
import logging
import secrets
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from PyQt6.QtCore import QThread, pyqtSignal
from sqlalchemy import text
from sqlalchemy.orm.exc import StaleDataError

from cbpos.core.database import Database
from cbpos.core.models import (
    Product,
    ProductBatch,
    SyncDeletion,
    SyncIdMap,
    SyncLog,
    SyncTerminal,
)
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.sync_apply_service import SyncApplyService
from cbpos.core.services.sync_protocol import (
    CATALOG_TABLES,
    EP_HEARTBEAT,
    EP_PULL_CATALOG,
    EP_PULL_STOCK,
    EP_PUSH_AUDIT,
    EP_PUSH_TRANSACTIONS,
    EP_REGISTER,
    SYNC_PROTOCOL_VERSION,
    get_model_for_table,
    model_to_dict,
    sync_json_dumps,
    sync_json_loads,
    validate_envelope,
)

logger = logging.getLogger(__name__)

_DELETION_RETENTION_DAYS = 180
_DELETION_PRUNE_INTERVAL_SECONDS = 24 * 60 * 60
_QUERY_CHUNK_SIZE = 500
_PG_INT_MAX = 2_147_483_647


def _parse_pending_movement_ids(params: dict[str, list[str]]) -> tuple[list[int], str | None]:
    """Parse optional comma-separated positive ASCII 32-bit integer movement IDs.

    Ignores malformed or out-of-range tokens; returns an error message when more
    than ``_QUERY_CHUNK_SIZE`` distinct valid IDs are requested.
    """
    ids: set[int] = set()
    for raw_value in params.get("pending_movement_ids", []):
        for token in raw_value.split(","):
            token = token.strip()
            if not (token.isascii() and token.isdigit()):
                continue
            stripped = token.lstrip("0")
            if not stripped or len(stripped) > 10:
                continue
            val = int(stripped)
            if val <= _PG_INT_MAX:
                ids.add(val)
                if len(ids) > _QUERY_CHUNK_SIZE:
                    return [], f"Too many pending_movement_ids (max {_QUERY_CHUNK_SIZE})"
    return sorted(ids), None


def _set_repeatable_read_if_postgres(session: Any) -> None:
    """Use REPEATABLE READ on PostgreSQL so snapshot reads and SyncIdMap agree."""
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))


def _query_accepted_movement_ids(
    session: Any,
    terminal_id: str | None,
    db_instance_id: str | None,
    pending_ids: list[int],
) -> list[int]:
    """Return pending movement IDs already recorded in SyncIdMap for this terminal/db instance.

    Executes zero SELECTs when ``terminal_id`` or ``pending_ids`` is empty.
    """
    if not terminal_id or not pending_ids:
        return []

    if db_instance_id:
        origin_db_instance_id = db_instance_id
    else:
        existing_terminal = session.query(SyncTerminal).filter_by(terminal_id=terminal_id).first()
        origin_db_instance_id = existing_terminal.db_instance_id if existing_terminal else "legacy"

    accepted: set[int] = set()
    for i in range(0, len(pending_ids), _QUERY_CHUNK_SIZE):
        chunk = pending_ids[i : i + _QUERY_CHUNK_SIZE]
        rows = (
            session.query(SyncIdMap.local_id)
            .filter(
                SyncIdMap.origin_terminal_id == terminal_id,
                SyncIdMap.origin_db_instance_id == origin_db_instance_id,
                SyncIdMap.table_name == "stock_movements",
                SyncIdMap.local_id.in_(chunk),
            )
            .all()
        )
        accepted.update(int(local_id) for (local_id,) in rows)
    return sorted(accepted)


def prune_old_sync_deletions(now: datetime | None = None, db: Database | None = None) -> int:
    """Delete SyncDeletion tombstones older than the retention window."""
    with _sync_request_guard() as entered:
        if not entered:
            logger.debug("Skipping sync deletion cleanup during restore window")
            return 0
        cutoff = (now or datetime.now()) - timedelta(days=_DELETION_RETENTION_DAYS)
        database = db or Database()
        with database.get_session() as session:
            deleted = session.query(SyncDeletion).filter(SyncDeletion.deleted_at < cutoff).delete()
            session.commit()
    if deleted:
        logger.info("Pruned %d sync deletion tombstone(s) older than %d days", deleted, _DELETION_RETENTION_DAYS)
    return deleted


def get_or_create_main_instance_id() -> str:
    """Return this machine's persistent Main PC identity, generating one
    on first use.

    Terminals remember whichever instance_id they first synced with and
    refuse to keep syncing if it ever changes (see SyncClient) — this is
    what lets a terminal detect "I'm now talking to a different machine
    than the one I trusted", e.g. a second PC accidentally configured as
    Main PC at the same address, without needing any network discovery.
    """
    instance_id = ConfigService.get("main_pc_instance_id")
    if not instance_id:
        instance_id = secrets.token_hex(8)
        ConfigService.set("main_pc_instance_id", instance_id)
    return instance_id


# ---------------------------------------------------------------------------
# Connected Terminal Registry
# ---------------------------------------------------------------------------
class TerminalInfo:
    """In-memory state for a connected terminal."""

    __slots__ = (
        "ip_address",
        "last_catalog_sync",
        "last_heartbeat",
        "last_push_sequence",
        "registered_at",
        "terminal_id",
    )

    def __init__(self, terminal_id: str, ip_address: str):
        """Initialize registration and heartbeat timestamps for a newly connected terminal."""
        self.terminal_id = terminal_id
        self.ip_address = ip_address
        self.registered_at = datetime.now()
        self.last_heartbeat = datetime.now()
        self.last_push_sequence: int = 0
        self.last_catalog_sync: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize this terminal's state to a JSON-friendly dict."""
        return {
            "terminal_id": self.terminal_id,
            "ip_address": self.ip_address,
            "registered_at": self.registered_at.isoformat(),
            "last_heartbeat": self.last_heartbeat.isoformat(),
            "last_push_sequence": self.last_push_sequence,
            "last_catalog_sync": (self.last_catalog_sync.isoformat() if self.last_catalog_sync else None),
        }


class TerminalRegistry:
    """Thread-safe registry of connected terminals."""

    def __init__(self):
        """Initialize an empty, thread-safe terminal registry."""
        self._terminals: dict[str, TerminalInfo] = {}
        self._lock = threading.Lock()

    def register(self, terminal_id: str, ip_address: str) -> TerminalInfo:
        """Register a terminal by ID, or refresh its IP and heartbeat if already known."""
        with self._lock:
            if terminal_id in self._terminals:
                info = self._terminals[terminal_id]
                info.ip_address = ip_address
                info.last_heartbeat = datetime.now()
                logger.info("Terminal %s re-registered from %s", terminal_id, ip_address)
            else:
                info = TerminalInfo(terminal_id, ip_address)
                self._terminals[terminal_id] = info
                logger.info("Terminal %s registered from %s", terminal_id, ip_address)
            return info

    def heartbeat(self, terminal_id: str) -> bool:
        """Update the last-heartbeat timestamp for a terminal.

        Returns:
            True if the terminal was known and updated, False otherwise.
        """
        with self._lock:
            info = self._terminals.get(terminal_id)
            if info:
                info.last_heartbeat = datetime.now()
                return True
            return False

    def get(self, terminal_id: str) -> TerminalInfo | None:
        """Return the TerminalInfo for a terminal ID, or None if not registered."""
        with self._lock:
            return self._terminals.get(terminal_id)

    def get_all(self) -> list[TerminalInfo]:
        """Return a snapshot list of all registered terminals."""
        with self._lock:
            return list(self._terminals.values())

    def update_push_sequence(self, terminal_id: str, sequence: int) -> None:
        """Record the highest push sequence number seen from a terminal."""
        with self._lock:
            info = self._terminals.get(terminal_id)
            if info:
                info.last_push_sequence = max(info.last_push_sequence, sequence)

    def update_catalog_sync(self, terminal_id: str) -> None:
        """Record that a terminal just completed a catalog pull."""
        with self._lock:
            info = self._terminals.get(terminal_id)
            if info:
                info.last_catalog_sync = datetime.now()

    def remove(self, terminal_id: str) -> None:
        """Unregister a terminal."""
        with self._lock:
            self._terminals.pop(terminal_id, None)
            logger.info("Terminal %s unregistered", terminal_id)


# Module-level registry shared between the request handler and the server
_registry = TerminalRegistry()

# Module-level reference to the server's signal emitter
_signal_emitter: Optional["SyncServer"] = None

# Pushes are applied one at a time. Each request runs on its own thread,
# and applying a batch is "look up the till's id in sync_id_map, insert if
# absent": two overlapping pushes of the same batch (a till retrying while
# its first attempt is still being applied) would otherwise both miss the
# map and both insert. The map's unique constraint would reject the second
# commit anyway; the lock just keeps that from surfacing as a 500.
_push_apply_lock = threading.Lock()

# Process-wide RW drain gate for exclusive database restores (#1115 / T02).
# While _restore_active is True (or _restore_keep_closed is True after a
# committed restore or failed rollback), new sync requests immediately receive
# HTTP 503 {"error": "restore_in_progress"}. Requests already inside the gate
# finish before restore takes its pre-restore safety snapshot.
_restore_cond = threading.Condition()
_restore_active = False
_restore_keep_closed = False
_active_requests = 0


class _RestoreWindowHandle:
    """Controller yielded by :func:`exclusive_restore_window`."""

    __slots__ = ()

    def keep_closed(self) -> None:
        """Keep rejecting sync requests with HTTP 503 until process restart."""
        global _restore_keep_closed
        with _restore_cond:
            _restore_keep_closed = True


@contextmanager
def exclusive_restore_window(timeout: float = 30.0):
    """Block new sync requests with 503 and drain in-flight requests.

    If another restore already holds the window, waits up to ``timeout``
    seconds (total budget) for it to finish before taking ownership. Fails
    closed with ``RuntimeError`` if a restore has already committed (or failed
    rollback) pending restart. Raises ``TimeoutError`` and re-opens the gate
    if active requests do not drain in time.

    Call ``gate.keep_closed()`` on the yielded handle after a committed restore
    or failed rollback so sync requests keep returning HTTP 503 until restart.
    """
    global _restore_active
    deadline = time.monotonic() + timeout
    with _restore_cond:
        if _restore_keep_closed:
            raise RuntimeError("A database restore already completed; restart required before restoring again")
        while _restore_active:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for concurrent restore to finish")
            _restore_cond.wait(timeout=remaining)
            if _restore_keep_closed:
                raise RuntimeError("A database restore already completed; restart required before restoring again")
        _restore_active = True
        try:
            while _active_requests > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out after {timeout}s waiting for {_active_requests} active sync request(s) to finish"
                    )
                _restore_cond.wait(timeout=remaining)
        except BaseException:
            _restore_active = False
            _restore_cond.notify_all()
            raise

    handle = _RestoreWindowHandle()
    try:
        yield handle
    finally:
        with _restore_cond:
            _restore_active = False
            _restore_cond.notify_all()


@contextmanager
def _sync_request_guard():
    """Enter a DB-touching sync operation unless a restore holds the gate.

    Yields ``True`` when the caller may proceed, or ``False`` when a restore
    is active (or committed pending restart) and the caller must abort.
    """
    global _active_requests
    with _restore_cond:
        if _restore_active or _restore_keep_closed:
            entered = False
        else:
            _active_requests += 1
            entered = True
    try:
        yield entered
    finally:
        if entered:
            with _restore_cond:
                _active_requests -= 1
                if _active_requests == 0:
                    _restore_cond.notify_all()


def reset_restore_gate() -> None:
    """Reset restore gate flags back to open (for test isolation only)."""
    global _restore_active, _restore_keep_closed
    with _restore_cond:
        _restore_active = False
        _restore_keep_closed = False
        _restore_cond.notify_all()


# ---------------------------------------------------------------------------
# HTTP Request Handler
# ---------------------------------------------------------------------------
class SyncRequestHandler(BaseHTTPRequestHandler):
    """Handles incoming sync HTTP requests from terminals."""

    timeout = 30

    # Suppress default logging to stderr
    def log_message(self, fmt, *args):
        """Redirect BaseHTTPRequestHandler's default stderr access log to the app logger."""
        logger.debug("SyncServer HTTP: %s", fmt % args)

    def _send_json(self, data: Any, status: int = 200) -> None:
        """Send a JSON response."""
        body = sync_json_dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any] | None:
        """Read and parse the JSON request body."""
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length == 0:
                return None
            raw = self.rfile.read(length)
            return sync_json_loads(raw.decode("utf-8"))
        except Exception as e:
            logger.error("Failed to read JSON body: %s", e)
            return None

    def _authorized(self) -> bool:
        """Validate the caller against the configured shared secret.

        A blank/unconfigured secret does not mean "open to anyone" — it
        means sync is not correctly set up, so every request is refused
        until a non-empty secret is configured on both ends.
        """
        expected = ConfigService.get("sync_shared_secret") or ""
        if not expected:
            return False
        provided = self.headers.get("X-Sync-Token", "")
        return hmac.compare_digest(provided, expected)

    # --- Routing ---

    def do_GET(self):
        """Route an authorized GET request to heartbeat, pull-catalog, or pull-stock; 401/404/503 otherwise."""
        with _sync_request_guard() as entered:
            if not entered:
                self._send_json({"error": "restore_in_progress"}, 503)
                return
            if not self._authorized():
                self._send_json({"error": "Unauthorized"}, 401)
                return
            if self.path == EP_HEARTBEAT:
                self._handle_heartbeat()
            elif self.path.startswith(EP_PULL_CATALOG):
                self._handle_pull_catalog()
            elif self.path.startswith(EP_PULL_STOCK):
                self._handle_pull_stock()
            else:
                self._send_json({"error": "Not found"}, 404)

    def do_POST(self):
        """Route an authorized POST request to register, push-transactions, or push-audit; 401/404/503 otherwise."""
        with _sync_request_guard() as entered:
            if not entered:
                self._send_json({"error": "restore_in_progress"}, 503)
                return
            if not self._authorized():
                self._send_json({"error": "Unauthorized"}, 401)
                return
            if self.path == EP_REGISTER:
                self._handle_register()
            elif self.path == EP_PUSH_TRANSACTIONS:
                self._handle_push_transactions()
            elif self.path == EP_PUSH_AUDIT:
                self._handle_push_audit()
            else:
                self._send_json({"error": "Not found"}, 404)

    # --- Endpoint Implementations ---

    def _handle_heartbeat(self):
        """GET /sync/heartbeat — connection health check."""
        self._send_json(
            {
                "status": "ok",
                "protocol_version": SYNC_PROTOCOL_VERSION,
                "server_time": datetime.now().isoformat(),
                "terminals_connected": len(_registry.get_all()),
                "main_instance_id": get_or_create_main_instance_id(),
            }
        )

    def _handle_register(self):
        """POST /sync/register — terminal announces itself."""
        data = self._read_json()
        if not data:
            self._send_json({"error": "Empty body"}, 400)
            return

        terminal_id = data.get("terminal_id")
        if not terminal_id:
            self._send_json({"error": "terminal_id required"}, 400)
            return

        version = data.get("protocol_version", "1.0")
        try:
            parts = [int(p) for p in str(version).split(".")]
            if parts < [1, 1]:
                self._send_json({"error": "protocol_too_old"}, 400)
                return
        except Exception:
            self._send_json({"error": "protocol_too_old"}, 400)
            return

        db_instance_id = data.get("db_instance_id")
        if not db_instance_id:
            self._send_json({"error": "db_instance_id required"}, 400)
            return

        terminal_mode = ConfigService.get("terminal_mode")
        main_terminal_id = (ConfigService.get("terminal_id") or "TERM-01") if terminal_mode == "main" else "TERM-01"
        if terminal_id == main_terminal_id:
            self._send_json({"error": "terminal_id_is_main"}, 409)
            return

        ip = self.client_address[0] if hasattr(self, "client_address") and self.client_address else "127.0.0.1"
        db = Database()
        from cbpos.core.models import SyncTerminal

        with db.get_session() as session:
            existing = session.query(SyncTerminal).filter_by(terminal_id=terminal_id).first()
            if existing and existing.db_instance_id != db_instance_id and not existing.released:
                self._send_json({"error": "terminal_id_taken"}, 409)
                return
            if existing:
                existing.db_instance_id = db_instance_id
                existing.released = False
                existing.last_seen = datetime.now()
                existing.last_ip = ip
            else:
                new_terminal = SyncTerminal(
                    terminal_id=terminal_id,
                    db_instance_id=db_instance_id,
                    first_seen=datetime.now(),
                    last_seen=datetime.now(),
                    last_ip=ip,
                    released=False,
                )
                session.add(new_terminal)
            session.commit()

        _registry.register(terminal_id, ip)

        # Emit signal for UI updates
        if _signal_emitter:
            _signal_emitter.terminal_connected.emit(terminal_id)

        self._send_json(
            {
                "status": "registered",
                "terminal_id": terminal_id,
                "server_time": datetime.now().isoformat(),
                "protocol_version": SYNC_PROTOCOL_VERSION,
                "main_instance_id": get_or_create_main_instance_id(),
            }
        )

    def _handle_pull_catalog(self):
        """GET /sync/pull-catalog?since=ISO_TIMESTAMP&terminal_id=TERM-XX

        Returns all catalog records modified after ``since``.
        If ``since`` is omitted, returns all records (full sync).
        """
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        since_str = params.get("since", [None])[0]
        terminal_id = params.get("terminal_id", [None])[0]
        db_instance_id = params.get("db_instance_id", [None])[0]
        pending_movement_ids, pending_err = _parse_pending_movement_ids(params)
        if pending_err:
            self._send_json({"error": pending_err}, 400)
            return
        full_replace_req = params.get("full_replace", [None])[0] in ("1", "true", "True")

        since = None
        if since_str:
            try:
                since = datetime.fromisoformat(since_str)
            except ValueError:
                self._send_json({"error": f"Invalid since format: {since_str}"}, 400)
                return

        payload: dict[str, list[dict[str, Any]]] = {}
        total_records = 0

        # Captured before querying, not after: a row edited while this
        # request is running must have last_modified >= now so it's
        # picked up by the *next* pull. Capturing it after the query loop
        # would let that edit's timestamp fall inside the gap between
        # "already queried" and "new watermark", and it would never be
        # seen again — this is the server-side half of not depending on
        # wall-clock agreement between machines (see SyncClient._pull_catalog,
        # which trusts this timestamp rather than its own clock).
        now = datetime.now()
        prune_horizon = now - timedelta(days=_DELETION_RETENTION_DAYS)
        requires_full_replace = full_replace_req or (since is not None and since < prune_horizon)
        query_since = None if requires_full_replace else since

        deletions_data: list[dict[str, Any]] = []
        accepted_movement_ids: list[int] = []

        db = Database()
        with db.get_session() as session:
            if pending_movement_ids:
                _set_repeatable_read_if_postgres(session)
            for table_name in CATALOG_TABLES:
                model_class = get_model_for_table(table_name)
                if model_class is None:
                    continue

                query = session.query(model_class)

                # Apply since filter if the model has last_modified and not full replace
                if query_since and hasattr(model_class, "last_modified"):
                    query = query.filter(model_class.last_modified > query_since)

                records = query.all()
                if records:
                    if table_name == "roles":
                        role_dicts = []
                        for r in records:
                            d = model_to_dict(r)
                            d["permission_codes"] = [p.code for p in r.permissions]
                            role_dicts.append(d)
                        payload[table_name] = role_dicts
                    else:
                        payload[table_name] = [model_to_dict(r) for r in records]
                    total_records += len(records)

            if not requires_full_replace:
                del_query = session.query(SyncDeletion)
                if query_since:
                    del_query = del_query.filter(SyncDeletion.deleted_at > query_since)
                deletions = del_query.order_by(SyncDeletion.deleted_at.asc()).all()
                deletions_data = [
                    {
                        "table": d.table_name,
                        "row_id": d.row_id,
                        "deleted_at": d.deleted_at.isoformat(),
                    }
                    for d in deletions
                ]

            accepted_movement_ids = _query_accepted_movement_ids(
                session, terminal_id, db_instance_id, pending_movement_ids
            )

        if terminal_id:
            _registry.update_catalog_sync(terminal_id)

        logger.info(
            "Catalog pull for %s: %d records, %d deletions across %d tables (since=%s, full_replace=%s)",
            terminal_id or "unknown",
            total_records,
            len(deletions_data),
            len(payload),
            since_str or "full",
            requires_full_replace,
        )

        self._send_json(
            {
                "status": "ok",
                "timestamp": now.isoformat(),
                "total_records": total_records,
                "payload": payload,
                "deletions": deletions_data,
                "requires_full_replace": requires_full_replace,
                "accepted_movement_ids": accepted_movement_ids,
            }
        )

    def _handle_pull_stock(self):
        """GET /sync/pull-stock — returns current stock quantities for all products and batches."""
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        terminal_id = params.get("terminal_id", [None])[0]
        db_instance_id = params.get("db_instance_id", [None])[0]
        pending_movement_ids, pending_err = _parse_pending_movement_ids(params)
        if pending_err:
            self._send_json({"error": pending_err}, 400)
            return

        db = Database()
        with db.get_session() as session:
            if pending_movement_ids:
                _set_repeatable_read_if_postgres(session)
            products = session.query(Product.id, Product.stock_qty, Product.version_id).all()
            stock_data = [
                {
                    "id": p.id,
                    "stock_qty": str(p.stock_qty),
                    "version_id": p.version_id,
                }
                for p in products
            ]
            batches = session.query(
                ProductBatch.id, ProductBatch.product_id, ProductBatch.qty_on_hand, ProductBatch.version_id
            ).all()
            batch_data = [
                {
                    "id": b.id,
                    "product_id": b.product_id,
                    "qty_on_hand": str(b.qty_on_hand),
                    "version_id": b.version_id,
                }
                for b in batches
            ]
            accepted_movement_ids = _query_accepted_movement_ids(
                session, terminal_id, db_instance_id, pending_movement_ids
            )

        self._send_json(
            {
                "status": "ok",
                "timestamp": datetime.now().isoformat(),
                "products": stock_data,
                "batches": batch_data,
                "accepted_movement_ids": accepted_movement_ids,
            }
        )

    def _handle_push_transactions(self):
        """POST /sync/push-transactions — terminal pushes new sales/transactions."""
        data = self._read_json()
        if not data:
            self._send_json({"error": "Empty body"}, 400)
            return

        valid, err = validate_envelope(data)
        if not valid:
            self._send_json({"error": err}, 400)
            return

        terminal_id = data["terminal_id"]
        db_instance_id = data.get("db_instance_id", "legacy")
        sequence = data.get("sequence", 0)
        payload = data.get("payload", {})

        terminal_mode = ConfigService.get("terminal_mode")
        main_terminal_id = (ConfigService.get("terminal_id") or "TERM-01") if terminal_mode == "main" else "TERM-01"
        if terminal_id == main_terminal_id:
            self._send_json({"error": "terminal_id_is_main"}, 409)
            return

        db = Database()
        from cbpos.core.models import SyncTerminal

        with db.get_session() as session:
            existing = session.query(SyncTerminal).filter_by(terminal_id=terminal_id).first()
            if existing and existing.db_instance_id != db_instance_id and not existing.released:
                self._send_json({"error": "terminal_id_taken"}, 409)
                return
            if existing:
                existing.last_seen = datetime.now()
                if hasattr(self, "client_address") and self.client_address:
                    existing.last_ip = self.client_address[0]
                session.commit()
            elif db_instance_id != "legacy":
                new_terminal = SyncTerminal(
                    terminal_id=terminal_id,
                    db_instance_id=db_instance_id,
                    first_seen=datetime.now(),
                    last_seen=datetime.now(),
                    last_ip=self.client_address[0] if hasattr(self, "client_address") and self.client_address else None,
                    released=False,
                )
                session.add(new_terminal)
                session.commit()

        # No "sequence already seen -> acknowledge without applying" shortcut:
        # a till's sequence restarts at 1 whenever the till app restarts, while
        # this registry keeps the old high-water mark, so that shortcut acked
        # a restarted till's new sales as "duplicate" and the till then marked
        # them synced -- lost. Re-sends are safe to apply: each row is found
        # again through sync_id_map and stock moves only on first arrival.

        # Rows are re-keyed to Main PC ids through sync_id_map (see
        # SyncApplyService, #671), all or nothing: the till marks every row
        # it sent as synced once the push is acknowledged, so a half-applied
        # batch would silently lose the rows that failed. Wrapped in a
        # bounded retry: two terminals pushing StockMovements for the same
        # Product at nearly the same time can lose the optimistic-lock race
        # on Product's version_id column — expected under concurrency, so
        # retry with a fresh read rather than failing the whole batch.
        max_attempts = 3
        records_applied = 0
        errors: list[str] = []
        balances: dict[str, dict[str, str]] = {}
        id_map: dict[str, dict[str, int]] = {}

        for attempt in range(1, max_attempts + 1):
            try:
                with _push_apply_lock, db.get_session() as session:
                    applier = SyncApplyService(session, terminal_id, db_instance_id=db_instance_id)
                    records_applied, errors = applier.apply_batch(payload)
                    balances = applier.balances()
                    id_map = {"customers": applier.customer_id_map()}
                break  # success — exit retry loop

            except StaleDataError as e:
                logger.warning(
                    "Stock conflict applying push from %s (attempt %d/%d): %s",
                    terminal_id,
                    attempt,
                    max_attempts,
                    e,
                )
                if attempt == max_attempts:
                    self._send_json({"error": f"Conflict applying update, retries exhausted: {e}"}, 409)
                    return
                continue  # retry against a fresh session/read

            except Exception as e:
                logger.error("Transaction push failed: %s", e)
                self._send_json({"error": str(e)}, 500)
                return

        # Update sequence tracking
        if sequence:
            _registry.update_push_sequence(terminal_id, sequence)

        # Log the sync operation
        self._log_sync(terminal_id, "PUSH", "TRANSACTIONS", records_applied, errors)

        # Emit signal for UI updates
        if _signal_emitter:
            _signal_emitter.sync_completed.emit(terminal_id, records_applied)

        status = "ok" if not errors else "partial"
        self._send_json(
            {
                "status": status,
                "sequence": sequence,
                "records_applied": records_applied,
                "errors": errors,
                # Shop-wide credit/payable balances the batch touched (#678).
                "balances": balances,
                # Main PC ids for the customers the till created (#680).
                "id_map": id_map,
            }
        )

    def _handle_push_audit(self):
        """POST /sync/push-audit — terminal pushes audit log entries."""
        data = self._read_json()
        if not data:
            self._send_json({"error": "Empty body"}, 400)
            return

        valid, err = validate_envelope(data)
        if not valid:
            self._send_json({"error": err}, 400)
            return

        terminal_id = data["terminal_id"]
        db_instance_id = data.get("db_instance_id", "legacy")
        payload = data.get("payload", {})
        audit_records = payload.get("audit_logs", [])

        records_applied = 0
        db = Database()

        try:
            # Same id re-keying as transactions (#671): audit ids are per
            # till too, and merging by them overwrote the Main PC's own
            # audit entries and other tills'.
            with _push_apply_lock, db.get_session() as session:
                records_applied, _ = SyncApplyService(session, terminal_id, db_instance_id=db_instance_id).apply_batch(
                    {"audit_logs": audit_records}
                )

        except Exception as e:
            logger.error("Audit push failed: %s", e)
            self._send_json({"error": str(e)}, 500)
            return

        self._log_sync(terminal_id, "PUSH", "AUDIT", records_applied, [])

        self._send_json(
            {
                "status": "ok",
                "records_applied": records_applied,
            }
        )

    @staticmethod
    def _log_sync(
        terminal_id: str,
        direction: str,
        sync_type: str,
        records_count: int,
        errors: list[str],
    ) -> None:
        """Write a SyncLog entry to the database."""
        try:
            db = Database()
            with db.get_session() as session:
                log = SyncLog(
                    terminal_id=terminal_id,
                    direction=direction,
                    sync_type=sync_type,
                    records_count=records_count,
                    status="SUCCESS" if not errors else "PARTIAL",
                    error_message="; ".join(errors[:5]) if errors else None,
                    started_at=datetime.now(),
                    completed_at=datetime.now(),
                )
                session.add(log)
        except Exception as e:
            logger.error("Failed to write SyncLog: %s", e)


# ---------------------------------------------------------------------------
# Threaded HTTP Server
# ---------------------------------------------------------------------------
class _ThreadedHTTPServer(ThreadingHTTPServer):
    """Handles each sync request in its own thread.

    Without this, a slow request (e.g. a full catalog pull while the
    product list is large) would block heartbeats, registrations, and
    pushes from every other terminal until it finished.
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *args, max_concurrency: int = 16, **kwargs):
        super().__init__(*args, **kwargs)
        self._semaphore = threading.Semaphore(max_concurrency)

    def process_request(self, request, client_address):
        """Throttle concurrent request threads using a semaphore."""
        if not self._semaphore.acquire(blocking=False):
            logger.warning(
                "Rejecting sync connection from %s: max concurrent requests (16) reached",
                client_address,
            )
            self.close_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._semaphore.release()

    def finish_request(self, request, client_address):
        """Perform TLS handshake inside the request thread with timeout."""
        if hasattr(request, "do_handshake"):
            request.settimeout(10)
            try:
                request.do_handshake()
            except (ssl.SSLError, OSError) as e:
                logger.debug("TLS handshake failed from %s: %s", client_address, e)
                return
        super().finish_request(request, client_address)

    def handle_error(self, request, client_address):
        """Log an unhandled request error instead of printing a traceback to stderr."""
        logger.error("SyncServer error from %s", client_address, exc_info=True)


# ---------------------------------------------------------------------------
# SyncServer QThread — runs the HTTP server in a background thread
# ---------------------------------------------------------------------------
class SyncServer(QThread):
    """QThread that runs the sync HTTP server on the Main PC.

    Signals:
        started_signal: Emitted when the server starts listening.
        stopped_signal: Emitted when the server shuts down.
        terminal_connected: Emitted when a terminal registers (terminal_id).
        sync_completed: Emitted after a sync push is processed (terminal_id, count).
        error_signal: Emitted on server error (error message).
    """

    started_signal = pyqtSignal(str)  # listening address
    stopped_signal = pyqtSignal()
    terminal_connected = pyqtSignal(str)  # terminal_id
    sync_completed = pyqtSignal(str, int)  # terminal_id, records_count
    error_signal = pyqtSignal(str)  # error message

    def __init__(self, port: int = 5555, parent=None):
        """Initialize the server thread on the given port, not yet listening.

        Args:
            port: TCP port to bind when ``run()`` starts the HTTP server.
            parent: Optional QObject parent.
        """
        super().__init__(parent)
        self._port = port
        self._server: _ThreadedHTTPServer | None = None
        self._running = False
        self._prune_stop = threading.Event()
        self._prune_thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        """Return the configured listening port."""
        return self._port

    @property
    def registry(self) -> TerminalRegistry:
        """Return the shared registry of connected terminals."""
        return _registry

    def get_server_address(self) -> str:
        """Return the LAN IP address of this machine."""
        try:
            # Create a UDP socket to determine the LAN IP
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.1)
            # Doesn't actually send data, just opens a route
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            s.close()
            return f"{ip}:{self._port}"
        except Exception:
            return f"127.0.0.1:{self._port}"

    def run(self):
        """Main thread loop — starts the HTTP server."""
        global _signal_emitter
        _signal_emitter = self

        try:
            self._server = _ThreadedHTTPServer(("0.0.0.0", self._port), SyncRequestHandler)

            from cbpos.infrastructure.sync_tls import build_server_ssl_context

            ssl_context = build_server_ssl_context()
            self._server.socket = ssl_context.wrap_socket(
                self._server.socket,
                server_side=True,
                do_handshake_on_connect=False,
            )

            self._running = True
            self._prune_stop.clear()
            try:
                prune_old_sync_deletions()
            except Exception as e:
                logger.warning("Initial sync deletion cleanup failed: %s", e)
            self._prune_thread = threading.Thread(target=self._prune_deletions_loop, daemon=True)
            self._prune_thread.start()

            address = self.get_server_address()
            logger.info("Sync server listening on %s (TLS)", address)
            self.started_signal.emit(address)

            # Blocks here, dispatching each request to its own thread,
            # until stop() calls self._server.shutdown().
            self._server.serve_forever(poll_interval=0.2)

        except OSError as e:
            error_msg = f"Sync server failed to start on port {self._port}: {e}"
            logger.error(error_msg)
            self.error_signal.emit(error_msg)
        except Exception as e:
            logger.error("Sync server error: %s", e, exc_info=True)
            self.error_signal.emit(str(e))
        finally:
            self._prune_stop.set()
            prune_thread = self._prune_thread
            if prune_thread is not None:
                prune_thread.join(timeout=2)
                self._prune_thread = None
            if self._server:
                self._server.server_close()
            self._running = False
            _signal_emitter = None
            self.stopped_signal.emit()
            logger.info("Sync server stopped")

    def _prune_deletions_loop(self) -> None:
        """Periodically prune expired SyncDeletion tombstones outside catalog polls."""
        while not self._prune_stop.wait(_DELETION_PRUNE_INTERVAL_SECONDS):
            try:
                prune_old_sync_deletions()
            except Exception as e:
                logger.warning("Periodic sync deletion cleanup failed: %s", e)

    def stop(self):
        """Stop the sync server gracefully."""
        self._running = False
        self._prune_stop.set()
        if self._server:
            self._server.shutdown()
        if self._prune_thread is not None:
            self._prune_thread.join(timeout=2)
            self._prune_thread = None
        self.quit()
        self.wait(5000)  # Wait up to 5 seconds for thread to finish
