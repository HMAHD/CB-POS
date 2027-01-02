"""
Sync Client for CB-POS Multi-Terminal LAN Sync.

Runs a background QThread on Terminal PCs.  Periodically pushes
local transactions to the Main PC and pulls catalog/stock updates.

Features:

- Automatic reconnection on network failure
- Resumable sync via sequence numbers
- Qt signals for UI status feedback
- Initial full sync on first connection
"""

import logging
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal
from sqlalchemy import func, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import class_mapper, selectinload

from cbpos.core.database import Database
from cbpos.core.models import (
    AuditLog,
    CashMovement,
    Customer,
    CustomerLedgerEntry,
    CustomerPayment,
    Document,
    InventoryLog,
    LoyaltyLedgerEntry,
    Product,
    ProductBatch,
    Purchase,
    Sale,
    Shift,
    StockMovement,
    SupplierLedgerEntry,
    SupplierPayment,
    Warranty,
    WarrantyClaim,
    WarrantyClaimEvent,
)
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.sync_change_tracking import SKIP_CHANGE_TRACKING
from cbpos.core.services.sync_customer_renumber import renumber_customers
from cbpos.core.services.sync_protocol import (
    CATALOG_DELETION_ORDER,
    CATALOG_TABLES,
    EP_PULL_CATALOG,
    EP_PULL_STOCK,
    EP_PUSH_TRANSACTIONS,
    EP_REGISTER,
    REJECTED_TABLE_ERROR,
    SYNC_PROTOCOL_VERSION,
    dict_to_model,
    get_model_for_table,
    make_envelope,
    model_to_dict,
    sync_json_dumps,
    sync_json_loads,
)
from cbpos.core.utils.money import round_qty

logger = logging.getLogger(__name__)

# Pushed tables without children, in push order: (table name, model).
_FLAT_PUSH_TABLES: tuple[tuple[str, type], ...] = (
    ("warranties", Warranty),
    ("stock_movements", StockMovement),
    ("shifts", Shift),
    ("cash_movements", CashMovement),
    ("audit_logs", AuditLog),
    ("customer_payments", CustomerPayment),
    ("customer_ledger", CustomerLedgerEntry),
    ("loyalty_ledger", LoyaltyLedgerEntry),
    ("supplier_payments", SupplierPayment),
    ("supplier_ledger", SupplierLedgerEntry),
    ("inventory_logs", InventoryLog),
)

# Children pushed with their document: relationship names per document type.
_PUSHED_CHILDREN: dict[type, tuple[str, ...]] = {
    Sale: ("items", "payments"),
    Purchase: ("items",),
    WarrantyClaim: ("events",),
}


def _is_cert_verify_error(e: Exception) -> bool:
    """Return True if exception indicates a TLS certificate verification failure."""
    if isinstance(e, ssl.SSLCertVerificationError):
        return True
    if isinstance(e, urllib.error.URLError):
        reason = getattr(e, "reason", None)
        if isinstance(reason, ssl.SSLCertVerificationError):
            return True
        if reason and (
            "CERTIFICATE_VERIFY_FAILED" in str(reason) or "certificate verify failed" in str(reason).lower()
        ):
            return True
    err_str = str(e)
    return "CERTIFICATE_VERIFY_FAILED" in err_str or "certificate verify failed" in err_str.lower()


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _points(value: Any) -> int:
    return int(Decimal(str(value or 0)))


@dataclass(frozen=True, slots=True)
class _Balance:
    """A Main-owned figure that this till's ledger rows move (#678, #716)."""

    owner_table: str  # catalog table holding the figure
    balance_column: str
    ledger: type
    owner_column: str  # ledger column naming the owner row
    amount_column: str  # ledger column the figure moves by
    parse: Callable[[Any], Any]


# Key in the push acknowledgement's "balances" -> the figure.
_BALANCES: dict[str, _Balance] = {
    "customers": _Balance("customers", "current_debt", CustomerLedgerEntry, "customer_id", "amount", _money),
    "suppliers": _Balance("suppliers", "current_payable", SupplierLedgerEntry, "supplier_id", "amount", _money),
    "loyalty_points": _Balance("customers", "loyalty_points", LoyaltyLedgerEntry, "customer_id", "points", _points),
}


_QUERY_CHUNK_SIZE = 500


def _chunks(items: list[Any], size: int = _QUERY_CHUNK_SIZE):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _unpushed_by_owner(session: Any, balance: _Balance, owner_ids: set[int] | None = None) -> dict[int, Any]:
    """Sum of this till's unpushed ledger rows grouped by owner id."""
    ledger = balance.ledger
    owner_col = getattr(ledger, balance.owner_column)
    amount_col = getattr(ledger, balance.amount_column)
    query = session.query(owner_col, func.coalesce(func.sum(amount_col), 0)).filter(ledger.synced.is_(False))
    if owner_ids is not None:
        if not owner_ids:
            return {}
        if len(owner_ids) <= _QUERY_CHUNK_SIZE:
            query = query.filter(owner_col.in_(owner_ids))
    rows = query.group_by(owner_col).all()
    return {int(owner_id): balance.parse(total) for owner_id, total in rows if owner_id is not None}


def _apply_balance_updates(session: Any, balance: _Balance, main_values: dict[int, Any]) -> None:
    """Apply Main PC figures to multiple owners using one grouped ledger query."""
    if not main_values:
        return
    owner_model = get_model_for_table(balance.owner_table)
    if owner_model is None:
        return
    owner_ids = list(main_values.keys())
    owners: dict[int, Any] = {}
    for chunk in _chunks(owner_ids):
        for owner in session.query(owner_model).filter(owner_model.id.in_(chunk)).all():
            owners[int(owner.id)] = owner
    unpushed = _unpushed_by_owner(session, balance, set(owner_ids))
    zero = balance.parse(0)
    for owner_id, main_value in main_values.items():
        owner = owners.get(owner_id)
        if owner is None:
            continue
        figure = balance.parse(main_value) + unpushed.get(owner_id, zero)
        if balance.balance_column == "loyalty_points" and figure < 0:
            figure = 0
        setattr(owner, balance.balance_column, figure)


def _unpushed_stock_deltas(session: Any, product_ids: set[int] | None = None) -> dict[int, Decimal]:
    """Sum of unsynced StockMovement qty_change values grouped by product_id."""
    query = session.query(
        StockMovement.product_id,
        func.coalesce(func.sum(StockMovement.qty_change), 0),
    ).filter(StockMovement.synced.is_(False))
    if product_ids is not None:
        if not product_ids:
            return {}
        if len(product_ids) <= _QUERY_CHUNK_SIZE:
            query = query.filter(StockMovement.product_id.in_(product_ids))
    rows = query.group_by(StockMovement.product_id).all()
    return {int(pid): round_qty(total) for pid, total in rows if pid is not None}


def _unpushed_batch_deltas(session: Any, batch_ids: set[int] | None = None) -> dict[int, Decimal]:
    """Sum of unsynced StockMovement qty_change values grouped by batch_id."""
    query = session.query(
        StockMovement.batch_id,
        func.coalesce(func.sum(StockMovement.qty_change), 0),
    ).filter(StockMovement.synced.is_(False), StockMovement.batch_id.isnot(None))
    if batch_ids is not None:
        if not batch_ids:
            return {}
        if len(batch_ids) <= _QUERY_CHUNK_SIZE:
            query = query.filter(StockMovement.batch_id.in_(batch_ids))
    rows = query.group_by(StockMovement.batch_id).all()
    return {int(bid): round_qty(total) for bid, total in rows if bid is not None}


def _unpushed(session: Any, balance: _Balance, owner_id: int) -> Any:
    """Sum of this till's ledger rows for ``owner_id`` that the Main PC doesn't have yet."""
    return _unpushed_by_owner(session, balance, {owner_id}).get(owner_id, balance.parse(0))


def _set_local_balance(session: Any, balance: _Balance, owner_id: int, main_value: Any) -> None:
    """Set a debt / payable / points figure on this till from the Main PC's figure.

    The Main PC's figure covers every till's *pushed* ledger rows; this
    till's own rows that are not pushed yet are added on top, so a credit
    sale or points earned since the last push aren't wiped out by a
    catalog pull.
    """
    _apply_balance_updates(session, balance, {owner_id: main_value})


def _rejected_tables(errors: Any) -> set[str]:
    """Tables the Main PC turned away in a ``partial`` push reply.

    A Main PC older than this till rejects tables it doesn't know (e.g.
    "loyalty_ledger" before #716) and applies the rest. Those rows must stay
    unsynced, to go out once the Main PC is upgraded.
    """
    if not isinstance(errors, list):
        return set()
    return {e[len(REJECTED_TABLE_ERROR) :] for e in errors if isinstance(e, str) and e.startswith(REJECTED_TABLE_ERROR)}


def _unpushed_customer_keys(session: Any, existing_tables: set[str] | None = None) -> dict[str, set[Any]]:
    """Ids, phones and loyalty cards of the customers this till created and hasn't pushed."""
    keys: dict[str, set[Any]] = {"id": set(), "phone": set(), "loyalty_card_code": set(), "sync_uid": set()}
    if existing_tables is not None and "customers" not in existing_tables:
        return keys
    for customer in session.query(Customer).filter_by(synced=False):
        for column, values in keys.items():
            value = getattr(customer, column)
            if value is not None:
                values.add(value)
    return keys


def _clashes(record: dict[str, Any], unpushed: dict[str, set[Any]]) -> bool:
    return any(record.get(column) is not None and record.get(column) in values for column, values in unpushed.items())


def _fingerprint(obj: Any) -> str:
    """Snapshot a pushed row (and the children pushed with it), ignoring ``synced``."""
    row = model_to_dict(obj)
    row.pop("synced", None)
    for relationship in _PUSHED_CHILDREN.get(type(obj), ()):
        children = []
        for child in getattr(obj, relationship):
            c_dict = model_to_dict(child)
            c_dict.pop("synced", None)
            children.append(c_dict)
        row[relationship] = sorted(children, key=lambda c: c.get("id") or 0)
    return sync_json_dumps(row)


class SyncClient(QThread):
    """Background sync client that connects to the Main PC.

    Signals:

    - status_changed: connection status changed ('connected', 'syncing',
      'disconnected', 'error')
    - sync_completed: a sync cycle finished (pushed_count, pulled_count)
    - initial_sync_completed: the first full catalog sync finished
    - error_signal: an error occurred (error message)
    """

    status_changed = pyqtSignal(str)  # status string
    pending_changed = pyqtSignal(int)  # unsynced row count
    sync_errors_updated = pyqtSignal(list)  # list of recent error messages
    sync_completed = pyqtSignal(int, int)  # pushed, pulled
    initial_sync_completed = pyqtSignal()
    catalog_reloaded = pyqtSignal(bool, str)
    roles_changed = pyqtSignal()
    error_signal = pyqtSignal(str)

    # Connection states
    STATE_DISCONNECTED = "disconnected"
    STATE_CONNECTED = "connected"
    STATE_SYNCING = "syncing"
    STATE_ERROR = "error"
    STATE_UNPAIRED = "unpaired"

    def __init__(
        self,
        terminal_id: str,
        server_address: str,
        sync_interval: int = 3,
        shared_secret: str = "",
        parent=None,
    ):
        """Initialize the client for a given terminal and Main PC address.

        Normalizes ``server_address`` to always use ``https://`` — sync is
        always over TLS regardless of whether a bare "host:port" or a
        leftover pre-TLS "http://" value was configured.

        Args:
            terminal_id: This terminal's identifier, sent on every request.
            server_address: Main PC host[:port], with or without a scheme.
            sync_interval: Seconds between sync cycles.
            shared_secret: Token sent as ``X-Sync-Token`` on every request.
            parent: Optional QObject parent.
        """
        super().__init__(parent)
        self._terminal_id = terminal_id
        self._server_address = server_address.rstrip("/")
        self._sync_interval = sync_interval  # seconds
        self._shared_secret = shared_secret
        self._running = False
        self._state = self.STATE_DISCONNECTED
        self._error_code: str | None = None
        self._push_error: str | None = None
        self._retry_requested = False
        self._recent_errors: list[str] = []
        self._push_sequence = 0
        self._last_catalog_sync: datetime | None = None
        self._initial_sync_done = False
        self._consecutive_failures = 0
        self._max_retries = 3
        self._full_sync_requested = False
        self._last_request_status: int | None = None
        # Maps uncertain pushed StockMovement id -> (product_id, batch_id) when
        # a push may have reached Main without an acknowledgement (R04 / #1152).
        self._uncertain_push_movement_ids: dict[int, tuple[int | None, int | None]] = {}
        # After startup/crash/restart, in-memory uncertain IDs are empty; scan
        # local unsynced StockMovements once on the first pull to reconcile any
        # pre-crash lost-ack pushes (R04 / #1152).
        self._needs_full_pending_reconcile = True

        # Sync is always over TLS — normalize to https:// regardless of
        # what was typed in (bare "host:port", or an old "http://" value
        # left over from before TLS support).
        if self._server_address.startswith("http://"):
            self._server_address = "https://" + self._server_address[len("http://") :]
        elif not self._server_address.startswith("https://"):
            self._server_address = f"https://{self._server_address}"

        self._ssl_context: ssl.SSLContext | None = None
        self._loaded_pinned_pem: str = ""
        self.reload_ssl_context()

    @property
    def error_code(self) -> str | None:
        """Return the specific error code if state is STATE_ERROR."""
        return self._error_code

    def reload_ssl_context(self) -> bool:
        """Reload client SSLContext using the currently pinned certificate PEM."""
        from cbpos.infrastructure.sync_tls import build_client_ssl_context

        pinned_pem = ConfigService.get("sync_pinned_cert_pem")
        if not pinned_pem:
            self._ssl_context = None
            self._loaded_pinned_pem = ""
            self._set_state(self.STATE_UNPAIRED)
            return False

        try:
            self._ssl_context = build_client_ssl_context(pinned_pem)
            self._loaded_pinned_pem = pinned_pem
            if self._state in (self.STATE_UNPAIRED, self.STATE_ERROR):
                self._set_state(self.STATE_DISCONNECTED)
            self._error_code = None
            return True
        except Exception as e:
            logger.warning("Could not build pinned SSL context: %s", e)
            self._ssl_context = None
            self._loaded_pinned_pem = ""
            self._set_state(self.STATE_UNPAIRED)
            return False

    @property
    def state(self) -> str:
        """Return the current connection state string."""
        return self._state

    @property
    def terminal_id(self) -> str:
        """Return this terminal's configured identifier."""
        return self._terminal_id

    @property
    def is_connected(self) -> bool:
        """Return True if currently connected or mid-sync-cycle."""
        return self._state in (self.STATE_CONNECTED, self.STATE_SYNCING)

    @property
    def pending_count(self) -> int:
        """Return number of unsynced transactions and documents."""
        try:
            db = Database()
            with db.get_session() as session:
                docs = session.query(Document).filter_by(synced=False).count()
                custs = session.query(Customer).filter_by(synced=False).count()
                return docs + custs
        except Exception:
            return 0

    def trigger_sync(self) -> None:
        """Interrupt sleep to retry sync immediately."""
        self._retry_requested = True

    def _record_error(self, err: str) -> None:
        """Record a sync error in the recent errors list (max 10)."""
        if err and err not in self._recent_errors:
            self._recent_errors.insert(0, err)
            self._recent_errors = self._recent_errors[:10]
            self.sync_errors_updated.emit(list(self._recent_errors))

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.status_changed.emit(state)

    # --- HTTP Helpers ---

    def _request(
        self,
        method: str,
        endpoint: str,
        data: dict | None = None,
        timeout: int = 10,
    ) -> dict[str, Any] | None:
        """Make an HTTP request to the sync server.

        Returns the parsed JSON response or None on error.
        """
        if self._ssl_context is None:
            self._set_state(self.STATE_UNPAIRED)
            return None

        self._last_request_status = None
        url = f"{self._server_address}{endpoint}"
        try:
            headers = {"X-Sync-Token": self._shared_secret}
            if data is not None:
                body = sync_json_dumps(data).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
                req = urllib.request.Request(url, data=body, method=method, headers=headers)
            else:
                req = urllib.request.Request(url, method=method, headers=headers)

            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_context) as resp:
                self._last_request_status = getattr(resp, "status", 200)
                raw = resp.read().decode("utf-8")
                return sync_json_loads(raw)

        except urllib.error.HTTPError as e:
            self._last_request_status = e.code
            try:
                raw = e.read().decode("utf-8")
                err_data = sync_json_loads(raw)
                err_msg = err_data.get("error", str(e))
            except Exception:
                err_msg = str(e)
            logger.error("Sync HTTP %d on %s %s: %s", e.code, method, endpoint, err_msg)
            self._error_code = err_msg
            self._set_state(self.STATE_ERROR)
            self.error_signal.emit(err_msg)
            return None
        except (urllib.error.URLError, ssl.SSLCertVerificationError) as e:
            if _is_cert_verify_error(e):
                self._handle_cert_mismatch(e)
            else:
                logger.debug("Sync request failed (%s %s): %s", method, endpoint, e)
            return None
        except Exception as e:
            if _is_cert_verify_error(e):
                self._handle_cert_mismatch(e)
            else:
                logger.error("Sync request error (%s %s): %s", method, endpoint, e)
            return None

    def _handle_cert_mismatch(self, error: Exception) -> None:
        """Handle a TLS certificate verification failure (potential MITM or replaced cert)."""
        already_mismatch = self._error_code == "cert_mismatch"
        self._error_code = "cert_mismatch"
        self._set_state(self.STATE_ERROR)

        if already_mismatch:
            return  # Avoid repeated audit logs on every retry

        import json
        from urllib.parse import urlsplit

        from cbpos.core.services.logging_service import LoggingService
        from cbpos.i18n import _t
        from cbpos.infrastructure.sync_tls import cert_fingerprint, fetch_server_certificate

        parsed = urlsplit(self._server_address)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 8443

        bad_fp = "unknown"
        try:
            pem = fetch_server_certificate(host, port, timeout=5.0)
            bad_fp = cert_fingerprint(pem)
        except Exception as e:
            logger.warning("Could not fetch presented certificate on mismatch: %s", e)

        expected_fp = ConfigService.get("sync_pinned_cert_fp") or "unknown"
        logger.error(
            "Sync TLS certificate mismatch! Expected %s, server presented %s",
            expected_fp,
            bad_fp,
        )

        try:
            details = json.dumps(
                {
                    "presented_fingerprint": bad_fp,
                    "expected_fingerprint": expected_fp,
                    "server_address": self._server_address,
                    "error": str(error),
                }
            )
            LoggingService.log_action(
                user_id=None,
                action="SYNC_CERT_MISMATCH",
                event_type="SECURITY",
                details=details,
            )
        except Exception as e:
            logger.error("Failed to write SYNC_CERT_MISMATCH audit log: %s", e)

        self.error_signal.emit(_t("sync_pairing.changed"))

    # --- Main Thread Loop ---

    def run(self):
        """Main sync loop — register, then periodically push and pull."""
        self._running = True
        logger.info(
            "SyncClient starting: terminal=%s, server=%s, interval=%ds",
            self._terminal_id,
            self._server_address,
            self._sync_interval,
        )

        while self._running:
            self._retry_requested = False
            try:
                # Emit pending count at start of cycle
                self.pending_changed.emit(self.pending_count)

                # Step 0: Ensure client is paired and SSL context is loaded
                if self._ssl_context is None or self._state == self.STATE_UNPAIRED:
                    if not self.reload_ssl_context():
                        self._set_state(self.STATE_UNPAIRED)
                        self._sleep(self._sync_interval)
                        continue

                # Step 0.5: If certificate mismatch, wait until re-paired
                if self._error_code == "cert_mismatch":
                    current_pin = ConfigService.get("sync_pinned_cert_pem") or ""
                    if current_pin != getattr(self, "_loaded_pinned_pem", ""):
                        if not self.reload_ssl_context():
                            self._sleep(self._sync_interval)
                            continue
                    else:
                        self._sleep(self._sync_interval)
                        continue

                # Step 1: Ensure we're registered
                if not self.is_connected:
                    if self._try_register():
                        self._consecutive_failures = 0
                        if not self._push_error:
                            self._set_state(self.STATE_CONNECTED)
                        else:
                            self._set_state(self.STATE_ERROR)

                        # Do initial full sync on first connection
                        if not self._initial_sync_done:
                            self._do_initial_sync()
                    else:
                        self._consecutive_failures += 1
                        self._set_state(self.STATE_DISCONNECTED)
                        # Back off on repeated failures
                        backoff = min(self._sync_interval * self._consecutive_failures, 30)
                        self._sleep(backoff)
                        continue

                # Step 2: Run a sync cycle
                if not self._push_error:
                    self._set_state(self.STATE_SYNCING)
                pushed, pulled = self._sync_cycle()

                # Emit pending count after each cycle
                self.pending_changed.emit(self.pending_count)

                if pushed >= 0 and pulled >= 0 and not self._push_error:
                    self._consecutive_failures = 0
                    self._set_state(self.STATE_CONNECTED)
                    self.sync_completed.emit(max(pushed, 0), max(pulled, 0))
                else:
                    self._consecutive_failures += 1
                    if self._push_error:
                        self._set_state(self.STATE_ERROR)
                    elif self._consecutive_failures >= self._max_retries:
                        self._set_state(self.STATE_DISCONNECTED)

            except Exception as e:
                logger.error("Sync cycle error: %s", e, exc_info=True)
                self._set_state(self.STATE_ERROR)
                self.error_signal.emit(str(e))

            # Wait for next cycle
            self._sleep(self._sync_interval)

        logger.info("SyncClient stopped")

    def request_full_catalog_sync(self) -> None:
        """Schedule a full catalog replacement on the next sync cycle."""
        self._full_sync_requested = True

    def _sync_cycle(self) -> tuple[int, int]:
        """Push local changes, then pull the catalog and stock.

        Returns:
            (records pushed, catalog records pulled); -1 for a failed step.
        """
        full_sync = getattr(self, "_full_sync_requested", False)
        self._full_sync_requested = False
        pushed = self._push_transactions()
        pulled = self._pull_catalog(full_sync=full_sync)
        stock_pulled = self._pull_stock()
        if stock_pulled < 0 and pulled >= 0:
            pulled = -1
        if full_sync:
            if pulled >= 0:
                self.catalog_reloaded.emit(True, "")
            else:
                self.catalog_reloaded.emit(False, self._error_code or "catalog_apply_failed")
        return pushed, pulled

    def _sleep(self, seconds: int) -> None:
        """Sleep that can be interrupted by stop(), full sync request, or retry request."""
        for _ in range(seconds * 10):  # Check every 100ms
            if (
                not self._running
                or getattr(self, "_full_sync_requested", False)
                or getattr(self, "_retry_requested", False)
            ):
                return
            self.msleep(100)

    def stop(self):
        """Stop the sync client gracefully."""
        self._running = False
        self.quit()
        self.wait(5000)

    # --- Registration ---

    def _try_register(self) -> bool:
        """Register with the Main PC."""
        from cbpos.core.services.local_identity_service import LocalIdentityService

        db_instance_id = LocalIdentityService.get()
        result = self._request(
            "POST",
            EP_REGISTER,
            {
                "terminal_id": self._terminal_id,
                "db_instance_id": db_instance_id,
                "protocol_version": SYNC_PROTOCOL_VERSION,
            },
        )
        if result and result.get("status") == "registered":
            if not self._check_main_identity(result.get("main_instance_id")):
                return False
            logger.info("Registered with Main PC as %s", self._terminal_id)
            return True
        return False

    def _check_main_identity(self, main_instance_id: str | None) -> bool:
        """Verify the Main PC we just registered with is the one we've
        trusted since our first successful connection.

        Terminal mode has no discovery/election protocol — nothing stops
        a second machine from being configured as "Main PC" at the same
        address. Pinning the instance_id on first connection and refusing
        to silently follow a change is what catches that, rather than
        quietly syncing against a different machine than the shop
        actually intended.
        """
        if not main_instance_id:
            return True  # unrecognized server response shape — don't break on it

        known = ConfigService.get("sync_known_main_instance_id") or ""
        if not known:
            ConfigService.set("sync_known_main_instance_id", main_instance_id)
            return True
        if known != main_instance_id:
            logger.error(
                "Main PC identity changed (expected %s, got %s) — refusing to "
                "sync. If you intentionally replaced the Main PC, clear the "
                "trusted identity in Settings > Network > LAN Sync.",
                known,
                main_instance_id,
            )
            return False
        return True

    # --- Initial Full Sync ---

    def _do_initial_sync(self) -> None:
        """Pull the complete catalog from Main PC on first connection."""
        logger.info("Starting initial full catalog sync...")
        self._set_state(self.STATE_SYNCING)

        pulled = self._pull_catalog(full_sync=True)
        stock_pulled = self._pull_stock()

        if pulled >= 0 and stock_pulled >= 0:
            self._initial_sync_done = True
            self.initial_sync_completed.emit()
            logger.info("Initial sync complete: %d records pulled", pulled)
        else:
            logger.warning("Initial sync failed, will retry")

    # --- Push Transactions ---

    def _push_transactions(self) -> int:
        """Push unsynced local transactions to the Main PC.

        A row is unsynced when it is new or changed since its last push
        (#677, see sync_change_tracking), so voids, GRN commits and shift
        closes are sent again and the Main PC updates its copy in place.

        Returns the number of records pushed, or -1 on error.
        """
        try:
            payload, fingerprints = self._collect_unsynced()
        except Exception as e:
            logger.error("Error collecting unsynced transactions: %s", e)
            self._push_error = str(e)
            self._set_state(self.STATE_ERROR)
            self._record_error(str(e))
            self.pending_changed.emit(self.pending_count)
            return -1

        if not payload:
            return 0  # Nothing to push

        # Track StockMovements included in this push so a dropped response can be
        # reconciled against Main's SyncIdMap on the next pull (R04 / #1152).
        pushed_movements: dict[int, tuple[int | None, int | None]] = {}
        for row in payload.get("stock_movements", []):
            mid = row.get("id")
            if mid is not None:
                pid = int(row["product_id"]) if row.get("product_id") is not None else None
                bid = int(row["batch_id"]) if row.get("batch_id") is not None else None
                pushed_movements[int(mid)] = (pid, bid)

        # Send to server
        self._push_sequence += 1
        envelope = make_envelope(
            self._terminal_id,
            "PUSH_TRANSACTIONS",
            payload,
            sequence=self._push_sequence,
        )

        result = self._request("POST", EP_PUSH_TRANSACTIONS, envelope)
        if result is None:
            if pushed_movements:
                status_code = self._last_request_status
                if status_code is not None and 400 <= status_code < 500 and status_code != 408:
                    # Explicit client-side rejection: do not mark brand-new IDs
                    # uncertain, and keep any ID already uncertain from an
                    # earlier ambiguous attempt (e.g. retry hit 409/400).
                    pass
                else:
                    # Transport failure / dropped response / 408 timeout / 5xx:
                    # server may have applied it.
                    self._uncertain_push_movement_ids.update(pushed_movements)
            self._push_error = self._error_code or "500"
            self._set_state(self.STATE_ERROR)
            self._record_error(self._push_error)
            self.pending_changed.emit(self.pending_count)
            return -1

        status = result.get("status")
        if status in ("ok", "partial", "duplicate"):
            self._push_error = None
            if pushed_movements:
                self._clear_uncertain_movements(pushed_movements.keys())
            server_errors = result.get("errors") or []
            for err in server_errors:
                self._record_error(err)
            # Mark local records as synced
            total_pushed = sum(len(v) for v in payload.values() if isinstance(v, list))
            rejected = _rejected_tables(result.get("errors"))
            if rejected:
                logger.warning("Main PC did not take %s; kept to re-send after it is upgraded", sorted(rejected))
                fingerprints = {key: sent for key, sent in fingerprints.items() if key[0] not in rejected}
            self._mark_as_synced(fingerprints)
            self._adopt_customer_ids((result.get("id_map") or {}).get("customers") or {})
            self._apply_main_balances(result.get("balances") or {})
            logger.info("Pushed %d records (status=%s)", total_pushed, status)
            self.pending_changed.emit(self.pending_count)
            return total_pushed
        else:
            self._push_error = result.get("error") or "push_failed"
            self._set_state(self.STATE_ERROR)
            self._record_error(self._push_error)
            self.pending_changed.emit(self.pending_count)
            logger.warning("Push failed: %s", result)
            return -1

    def _collect_unsynced(self) -> tuple[dict[str, list[dict[str, Any]]], dict[tuple[str, int], str]]:
        """Build the push payload from every unsynced row.

        Returns:
            (payload, fingerprints): ``fingerprints`` maps each pushed row
            that carries the ``synced`` flag, as ``(table, id)``, to a
            snapshot of what was sent (see :func:`_fingerprint`), so that a
            row edited while the push was in flight is not marked synced.
        """
        payload: dict[str, list[dict[str, Any]]] = {}
        fingerprints: dict[tuple[str, int], str] = {}
        db = Database()
        with db.get_session() as session:
            # Customers created on this till first: sales and credit book
            # rows in this batch may point at them (#680).
            new_customers = (
                session.query(Customer).filter_by(synced=False).options(selectinload(Customer.contacts)).all()
            )
            if new_customers:
                unpushed_loyalty = _unpushed_by_owner(
                    session, _BALANCES["loyalty_points"], {c.id for c in new_customers}
                )
                payload["customers"] = [
                    self._new_customer_row(session, c, unpushed_loyalty=unpushed_loyalty) for c in new_customers
                ]
                # Their contacts go with them (#717); the Main PC stores them
                # under its own id for the customer.
                contacts = [model_to_dict(contact) for c in new_customers for contact in c.contacts]
                if contacts:
                    payload["customer_contacts"] = contacts

            # Find unsynced sales (with items and payments)
            unsynced_sales = (
                session.query(Sale)
                .filter_by(synced=False)
                .options(selectinload(Sale.items), selectinload(Sale.payments))
                .all()
            )

            if unsynced_sales:
                # Get parent Document data for each sale
                docs = []
                sales = []
                items = []
                payments = []
                for sale in unsynced_sales:
                    docs.append(self._document_row(sale))
                    sales.append(model_to_dict(sale))
                    for item in sale.items:
                        items.append(model_to_dict(item))
                    for pmt in sale.payments:
                        payments.append(model_to_dict(pmt))
                    fingerprints[("sales", sale.id)] = _fingerprint(sale)

                payload["documents"] = docs
                payload["sales"] = sales
                payload["sale_items"] = items
                payload["sale_payments"] = payments

            # Find unsynced purchases
            unsynced_purchases = (
                session.query(Purchase).filter_by(synced=False).options(selectinload(Purchase.items)).all()
            )
            if unsynced_purchases:
                p_docs = []
                purchases = []
                p_items = []
                for purchase in unsynced_purchases:
                    p_docs.append(self._document_row(purchase))
                    purchases.append(model_to_dict(purchase))
                    for item in purchase.items:
                        p_items.append(model_to_dict(item))
                    fingerprints[("purchases", purchase.id)] = _fingerprint(purchase)
                payload.setdefault("documents", []).extend(p_docs)
                payload["purchases"] = purchases
                payload["purchase_items"] = p_items

            # Find unsynced warranty claims (with events)
            unsynced_claims = (
                session.query(WarrantyClaim).filter_by(synced=False).options(selectinload(WarrantyClaim.events)).all()
            )
            if unsynced_claims:
                c_docs = []
                claims = []
                c_events = []
                for claim in unsynced_claims:
                    c_docs.append(self._document_row(claim))
                    claims.append(model_to_dict(claim))
                    for evt in claim.events:
                        c_events.append(model_to_dict(evt))
                        fingerprints[("warranty_claim_events", evt.id)] = _fingerprint(evt)
                    fingerprints[("warranty_claims", claim.id)] = _fingerprint(claim)
                payload.setdefault("documents", []).extend(c_docs)
                payload["warranty_claims"] = claims
                if c_events:
                    payload["warranty_claim_events"] = c_events

            # Any remaining unsynced warranty claim events whose claim was already synced
            unsynced_events = session.query(WarrantyClaimEvent).filter_by(synced=False).all()
            if unsynced_events:
                existing_evts = payload.setdefault("warranty_claim_events", [])
                existing_evt_ids = {e["id"] for e in existing_evts}
                for evt in unsynced_events:
                    if evt.id not in existing_evt_ids:
                        existing_evts.append(model_to_dict(evt))
                        fingerprints[("warranty_claim_events", evt.id)] = _fingerprint(evt)

            for table_name, model_class in _FLAT_PUSH_TABLES:
                query = session.query(model_class).filter_by(synced=False)
                if table_name == "audit_logs":
                    query = query.limit(500)
                rows = query.all()
                if rows:
                    payload[table_name] = [model_to_dict(r) for r in rows]
                    for row in rows:
                        fingerprints[(table_name, row.id)] = _fingerprint(row)

        return payload, fingerprints

    @staticmethod
    def _new_customer_row(
        session: Any,
        customer: Customer,
        unpushed_loyalty: dict[int, int] | None = None,
    ) -> dict[str, Any]:
        """A till-created customer as pushed.

        Its points go out as loyalty ledger rows (#716), so the row carries
        only the points no unpushed ledger row accounts for -- the Main PC
        keeps that figure, and every ledger row then adds its own points once.
        """
        row = model_to_dict(customer)
        if unpushed_loyalty is not None:
            pending = unpushed_loyalty.get(customer.id, 0)
        else:
            pending = _unpushed(session, _BALANCES["loyalty_points"], customer.id)
        row["loyalty_points"] = (customer.loyalty_points or 0) - pending
        return row

    def _document_row(self, doc: Document) -> dict[str, Any]:
        """The base ``documents`` columns of a sale/purchase, as pushed."""
        return {
            "id": doc.id,
            "document_number": doc.document_number,
            "date": doc.date.isoformat() if doc.date else None,
            "type": doc.type,
            "status": doc.status,
            "user_id": doc.user_id,
            "void_reason_id": doc.void_reason_id,
            "terminal_id": doc.terminal_id,
            "origin_terminal_id": doc.origin_terminal_id or self._terminal_id,
            "synced": True,
        }

    def _mark_as_synced(self, fingerprints: dict[tuple[str, int], str]) -> None:
        """Mark the pushed rows synced after the Main PC acknowledged them.

        A row whose content no longer matches what was sent changed while
        the push was in flight; it stays unsynced so that change goes out
        with the next push instead of being lost (#677).
        """
        if not fingerprints:
            return
        by_table: dict[str, dict[int, str]] = {}
        for (table_name, record_id), sent in fingerprints.items():
            by_table.setdefault(table_name, {})[record_id] = sent

        db = Database()
        try:
            with db.get_session() as session:
                for table_name, expected_by_id in by_table.items():
                    model_class = get_model_for_table(table_name)
                    if model_class is None:
                        continue
                    load_opts = [
                        selectinload(getattr(model_class, rel)) for rel in _PUSHED_CHILDREN.get(model_class, ())
                    ]
                    for chunk in _chunks(list(expected_by_id.keys())):
                        query = session.query(model_class)
                        if load_opts:
                            query = query.options(*load_opts)
                        for obj in query.filter(model_class.id.in_(chunk)).all():
                            sent = expected_by_id[obj.id]
                            if _fingerprint(obj) == sent:
                                obj.synced = True
                            else:
                                logger.info("Sync: %s[%s] changed during push; will re-send", table_name, obj.id)
        except Exception as e:
            logger.error("Error marking records as synced: %s", e)

    def _adopt_customer_ids(self, id_map: dict[str, int]) -> None:
        """Renumber the customers this till created to the ids the Main PC gave them (#680)."""
        if not id_map:
            return
        db = Database()
        try:
            with db.get_session() as session:
                renumber_customers(session, {int(local): int(server) for local, server in id_map.items()})
        except Exception as e:
            # They stay unsynced and are re-sent; the Main PC answers with
            # the same ids, so the next push tries again.
            logger.error("Error renumbering pushed customers: %s", e)

    def _apply_main_balances(self, balances: dict[str, dict[str, str]]) -> None:
        """Take the shop-wide figures the Main PC sent back with a push (#678, #716).

        Each becomes this till's figure plus the ledger amounts this till
        has not pushed yet (see :func:`_set_local_balance`).
        """
        if not balances:
            return
        db = Database()
        try:
            with db.get_session() as session:
                for reply_key, rows in balances.items():
                    balance = _BALANCES.get(reply_key)
                    if balance is None or not isinstance(rows, dict):
                        continue
                    main_values = {int(owner_id): main_value for owner_id, main_value in rows.items()}
                    _apply_balance_updates(session, balance, main_values)
        except Exception as e:
            logger.error("Error applying Main PC balances: %s", e)

    # --- Lost-Ack Reconciliation Helpers (R04 / #1152) ---

    def _clear_uncertain_movements(self, movement_ids: Iterable[int]) -> None:
        for mid in movement_ids:
            self._uncertain_push_movement_ids.pop(int(mid), None)

    def _load_pending_reconcile_movements(self) -> None:
        """Scan local unsynced StockMovements once after startup to survive crash/restart."""
        if not self._needs_full_pending_reconcile:
            return
        try:
            db = Database()
            with db.get_session() as session:
                if not sa_inspect(session.get_bind()).has_table("stock_movements"):
                    self._needs_full_pending_reconcile = False
                    return
                rows = (
                    session.query(StockMovement.id, StockMovement.product_id, StockMovement.batch_id)
                    .filter(StockMovement.synced.is_(False))
                    .all()
                )
            for mid, pid, bid in rows:
                self._uncertain_push_movement_ids.setdefault(
                    int(mid),
                    (int(pid) if pid is not None else None, int(bid) if bid is not None else None),
                )
            self._needs_full_pending_reconcile = False
        except Exception as e:
            logger.debug("Could not load pending stock movements for reconciliation: %s", e)

    def _pending_movement_query_params(self) -> tuple[str, list[int], list[int]]:
        """Build pull query parameters and optional pending_movement_ids chunk.

        Returns ``(query_string, sent_ids, unsent_ids)``. Scans local unsynced
        movements once on startup (when ``_needs_full_pending_reconcile`` is set),
        then sends zero pending IDs and performs zero DB queries when no push is
        uncertain.
        """
        self._load_pending_reconcile_movements()
        parts = [f"terminal_id={urllib.parse.quote(self._terminal_id, safe='')}"]
        sent_ids: list[int] = []
        unsent_ids: list[int] = []
        if self._uncertain_push_movement_ids:
            try:
                from cbpos.core.services.local_identity_service import LocalIdentityService

                db_instance_id = LocalIdentityService.get()
            except Exception:
                db_instance_id = ""
            if db_instance_id:
                parts.append(f"db_instance_id={urllib.parse.quote(db_instance_id, safe='')}")

            all_ids = sorted(self._uncertain_push_movement_ids.keys())
            max_param_len = 4000
            cur_len = 0
            for mid in all_ids:
                tok = str(mid)
                extra = len(tok) + (1 if sent_ids else 0)
                if len(sent_ids) >= _QUERY_CHUNK_SIZE or cur_len + extra > max_param_len:
                    unsent_ids.append(mid)
                else:
                    sent_ids.append(mid)
                    cur_len += extra
            if sent_ids:
                parts.append(f"pending_movement_ids={','.join(str(mid) for mid in sent_ids)}")
        return "&".join(parts), sent_ids, unsent_ids

    def _resolve_accepted_response(
        self,
        result: dict[str, Any],
        sent_ids: list[int],
        unsent_ids: list[int],
    ) -> tuple[set[int], bool, set[int], set[int]]:
        """Interpret server ``accepted_movement_ids`` and compute deferred products/batches.

        When the server omits ``accepted_movement_ids`` (older server), uncertain
        movements remain unresolved and their products/batches are deferred rather
        than overwritten or double-subtracted.
        """
        has_accepted_key = "accepted_movement_ids" in result
        if has_accepted_key:
            sent_set = set(sent_ids)
            accepted_ids = {
                mid
                for mid in (result.get("accepted_movement_ids") or [])
                if isinstance(mid, int) and not isinstance(mid, bool) and mid in sent_set
            }
            unresolved_ids = set(unsent_ids)
        else:
            accepted_ids = set()
            unresolved_ids = set(sent_ids) | set(unsent_ids)

        deferred_product_ids: set[int] = set()
        deferred_batch_ids: set[int] = set()
        for mid in unresolved_ids:
            meta = self._uncertain_push_movement_ids.get(mid)
            if meta is None:
                continue
            pid, bid = meta
            if pid is not None:
                deferred_product_ids.add(pid)
            if bid is not None:
                deferred_batch_ids.add(bid)

        return accepted_ids, has_accepted_key, deferred_product_ids, deferred_batch_ids

    @staticmethod
    def _mark_accepted_movements_synced(session: Any, accepted_ids: set[int]) -> None:
        """Mark server-accepted StockMovements synced inside the caller's transaction."""
        if not accepted_ids:
            return
        for chunk in _chunks(sorted(accepted_ids)):
            session.query(StockMovement).filter(
                StockMovement.id.in_(chunk),
                StockMovement.synced.is_(False),
            ).update({StockMovement.synced: True}, synchronize_session=False)
        session.flush()

    # --- Pull Catalog ---

    def _pull_catalog(self, full_sync: bool = False) -> int:
        """Pull catalog updates from the Main PC.

        Args:
            full_sync: If True, pull all records (initial sync).
                       If False, only pull records modified since last sync.

        Returns:
            Number of records pulled, or -1 on error.
        """
        query_params, sent_pending_ids, unsent_pending_ids = self._pending_movement_query_params()
        endpoint = f"{EP_PULL_CATALOG}?{query_params}"
        if full_sync:
            endpoint += "&full_replace=1"
        elif self._last_catalog_sync:
            endpoint += f"&since={self._last_catalog_sync.isoformat()}"

        result = self._request("GET", endpoint)
        if result is None:
            return -1

        payload = result.get("payload", {})
        total_records = result.get("total_records", 0)
        deletions = result.get("deletions", [])
        requires_full_replace = result.get("requires_full_replace", False) or full_sync
        server_timestamp = self._parse_server_timestamp(result)
        accepted_ids, has_accepted_key, deferred_product_ids, deferred_batch_ids = self._resolve_accepted_response(
            result, sent_pending_ids, unsent_pending_ids
        )

        if total_records == 0 and not deletions and not requires_full_replace:
            if accepted_ids:
                try:
                    db = Database()
                    with db.get_session() as session:
                        if "stock_movements" in set(sa_inspect(session.get_bind()).get_table_names()):
                            self._mark_accepted_movements_synced(session, accepted_ids)
                except Exception as e:
                    logger.error("Error marking accepted movements synced: %s", e)
                    self._error_code = "catalog_apply_failed"
                    self._set_state(self.STATE_ERROR)
                    return -1
            if has_accepted_key and sent_pending_ids:
                self._clear_uncertain_movements(sent_pending_ids)
            self._last_catalog_sync = server_timestamp
            return 0

        # Apply catalog updates to local database
        db = Database()
        records_applied = 0
        pulled_balances: dict[_Balance, dict[int, Any]] = {}
        held_back = 0
        has_errors = False
        roles_modified = False
        flags_modified = False
        try:
            with db.get_session() as session:
                session.info[SKIP_CHANGE_TRACKING] = True
                bind = session.get_bind()
                insp = sa_inspect(bind)
                existing_tables = set(insp.get_table_names())
                if accepted_ids and "stock_movements" in existing_tables:
                    self._mark_accepted_movements_synced(session, accepted_ids)
                pending_product_deltas = (
                    _unpushed_stock_deltas(session)
                    if "stock_movements" in existing_tables and payload.get("products")
                    else {}
                )
                pending_batch_deltas = (
                    _unpushed_batch_deltas(session)
                    if "stock_movements" in existing_tables and payload.get("product_batches")
                    else {}
                )

                # 1. Process deletions or full replace before upserts to avoid unique constraint collisions
                if requires_full_replace:
                    for table_name in CATALOG_DELETION_ORDER:
                        if table_name == "customers":
                            continue
                        model_class = get_model_for_table(table_name)
                        if model_class is None:
                            continue
                        if getattr(model_class, "__tablename__", None) not in existing_tables:
                            continue
                        incoming_records = payload.get(table_name, [])
                        incoming_ids = {r["id"] for r in incoming_records if "id" in r}
                        local_rows = session.query(model_class).all()
                        for row in local_rows:
                            if row.id not in incoming_ids:
                                try:
                                    with session.begin_nested():
                                        session.delete(row)
                                        session.flush()
                                        if table_name == "feature_flags":
                                            flags_modified = True
                                except Exception as e:
                                    logger.warning(
                                        "Full replace: could not hard-delete %s[%s]: %s",
                                        table_name,
                                        row.id,
                                        e,
                                    )
                                    if hasattr(row, "is_active"):
                                        try:
                                            row.is_active = False
                                            session.flush()
                                        except Exception as e2:
                                            has_errors = True
                                            logger.error("Failed to soft-delete %s[%s]: %s", table_name, row.id, e2)
                elif deletions:
                    order_map = {tbl: i for i, tbl in enumerate(CATALOG_DELETION_ORDER)}
                    sorted_deletions = sorted(deletions, key=lambda d: order_map.get(d.get("table", ""), 999))
                    for item in sorted_deletions:
                        table_name = item.get("table")
                        row_id = item.get("row_id")
                        if table_name == "customers" or not table_name or not row_id:
                            continue
                        model_class = get_model_for_table(table_name)
                        if model_class is None:
                            continue
                        if getattr(model_class, "__tablename__", None) not in existing_tables:
                            continue
                        row = session.get(model_class, row_id)
                        if row is None:
                            continue
                        try:
                            with session.begin_nested():
                                session.delete(row)
                                session.flush()
                                if table_name == "feature_flags":
                                    flags_modified = True
                        except Exception as e:
                            logger.warning(
                                "Could not hard-delete %s[%s] (referenced by local sales): %s",
                                table_name,
                                row_id,
                                e,
                            )
                            if hasattr(row, "is_active"):
                                try:
                                    row.is_active = False
                                    session.flush()
                                except Exception as e2:
                                    has_errors = True
                                    logger.error("Failed to soft-delete %s[%s]: %s", table_name, row_id, e2)

                # 2. Process upserts
                unpushed_customers = (
                    _unpushed_customer_keys(session, existing_tables)
                    if "customers" in existing_tables
                    else {"id": set(), "phone": set(), "loyalty_card_code": set(), "sync_uid": set()}
                )
                for table_name in CATALOG_TABLES:
                    records = payload.get(table_name, [])
                    if not records:
                        continue

                    model_class = get_model_for_table(table_name)
                    if model_class is None:
                        continue
                    if getattr(model_class, "__tablename__", None) not in existing_tables:
                        continue

                    mapper = class_mapper(model_class)
                    version_key = mapper.version_id_col.key if mapper.version_id_col is not None else None

                    for record_data in records:
                        if table_name == "customers" and _clashes(record_data, unpushed_customers):
                            # Would overwrite (or duplicate the phone of) a
                            # customer this till created and hasn't pushed:
                            # wait until the push renumbers it (#680).
                            held_back += 1
                            continue
                        perm_codes = None
                        if table_name == "roles":
                            perm_codes = record_data.get("permission_codes")
                        if table_name == "feature_flags":
                            flags_modified = True
                        if version_key:
                            record_data.pop(version_key, None)
                        try:
                            # Keep unsynced local StockMovement deltas on top of Main's stock snapshot (R04).
                            if table_name == "products":
                                pid = record_data.get("id")
                                raw_qty = record_data.get("stock_qty")
                                if pid is not None and int(pid) in deferred_product_ids:
                                    local_p = session.get(Product, int(pid))
                                    if local_p is not None:
                                        record_data = dict(record_data)
                                        record_data["stock_qty"] = str(local_p.stock_qty)
                                elif pending_product_deltas and pid is not None and raw_qty is not None:
                                    delta = pending_product_deltas.get(int(pid))
                                    if delta:
                                        record_data = dict(record_data)
                                        record_data["stock_qty"] = str(round_qty(Decimal(str(raw_qty)) + delta))
                            elif table_name == "product_batches":
                                bid = record_data.get("id")
                                raw_qty = record_data.get("qty_on_hand")
                                if bid is not None and int(bid) in deferred_batch_ids:
                                    local_b = session.get(ProductBatch, int(bid))
                                    if local_b is not None:
                                        record_data = dict(record_data)
                                        record_data["qty_on_hand"] = str(local_b.qty_on_hand)
                                elif pending_batch_deltas and bid is not None and raw_qty is not None:
                                    delta = pending_batch_deltas.get(int(bid))
                                    if delta:
                                        record_data = dict(record_data)
                                        record_data["qty_on_hand"] = str(round_qty(Decimal(str(raw_qty)) + delta))
                            instance = dict_to_model(model_class, record_data)
                            merged = session.merge(instance)
                            if table_name == "roles" and perm_codes is not None:
                                session.flush()
                                from cbpos.core.models import Permission

                                target_perms = session.query(Permission).filter(Permission.code.in_(perm_codes)).all()
                                merged.permissions = target_perms
                                roles_modified = True
                            # The Main PC's figures don't include what this till
                            # hasn't pushed yet -- keep that on top (#678, #716).
                            for balance in _BALANCES.values():
                                if balance.owner_table == table_name and balance.owner_table in existing_tables:
                                    main_value = getattr(merged, balance.balance_column)
                                    pulled_balances.setdefault(balance, {})[int(merged.id)] = main_value
                            records_applied += 1
                        except Exception as e:
                            has_errors = True
                            logger.error(
                                "Error applying catalog record %s[%s]: %s",
                                table_name,
                                record_data.get("id", "?"),
                                e,
                            )

                for balance, main_values in pulled_balances.items():
                    if (
                        balance.owner_table in existing_tables
                        and getattr(balance.ledger, "__tablename__", None) in existing_tables
                    ):
                        _apply_balance_updates(session, balance, main_values)

                if (
                    flags_modified
                    and "feature_flags" in existing_tables
                    and "suspended_transactions" in existing_tables
                ):
                    from cbpos.core.constants.features import Features
                    from cbpos.core.models import FeatureFlag
                    from cbpos.core.services.cart_autosave_service import CartAutosaveService

                    flag_row = (
                        session.query(FeatureFlag).filter(FeatureFlag.name == Features.POWER_CUT_AUTOSAVE).first()
                    )
                    # When power_cut_autosave is disabled centrally or deleted, tombstone all local autosaves (Defect 5)
                    if not flag_row or not flag_row.enabled:
                        CartAutosaveService.delete_all_autosaves_in_session(session)

        except Exception as e:
            logger.error("Error applying catalog update: %s", e)
            self._error_code = "catalog_apply_failed"
            self._set_state(self.STATE_ERROR)
            return -1

        # Transaction committed! Clear resolved uncertain movements and
        # invalidate feature flags / emit roles_changed regardless of errors on
        # individual records or held-back items (P1 Defect 3).
        if has_accepted_key and sent_pending_ids:
            self._clear_uncertain_movements(sent_pending_ids)
        if flags_modified:
            try:
                from cbpos.core.services.feature_flags import FeatureFlags

                FeatureFlags.invalidate_cache()
            except Exception as ex:
                logger.debug("Failed to invalidate feature flags cache: %s", ex)

        if roles_modified:
            try:
                self.roles_changed.emit()
            except Exception as ex:
                logger.debug("Failed to emit roles_changed: %s", ex)

        if held_back or has_errors:
            if has_errors:
                logger.warning("One or more catalog records failed to apply; watermark not advanced")
                self._error_code = "catalog_apply_failed"
                self._set_state(self.STATE_ERROR)
                return -1
            if held_back:
                logger.info("Held back %d pulled customer(s) until this till's new customers are pushed", held_back)
        else:
            self._last_catalog_sync = server_timestamp
        logger.info("Pulled %d catalog records", records_applied)
        return records_applied

    @staticmethod
    def _parse_server_timestamp(result: dict[str, Any]) -> datetime:
        """Return the Main PC's own clock reading from a pull-catalog
        response, used as the next ``since`` watermark.

        Using the server's timestamp (rather than this machine's own
        ``datetime.now()``) means catalog sync never depends on the
        Main PC and Terminal agreeing on the time of day — only on the
        Main PC agreeing with itself between one request and the next,
        which it always does.
        """
        raw = result.get("timestamp")
        if raw:
            try:
                return datetime.fromisoformat(raw)
            except ValueError:
                pass
        return datetime.now()

    # --- Pull Stock ---

    def _pull_stock(self) -> int:
        """Pull current stock quantities from the Main PC.

        Fetches ``(id, qty, version_id)`` in chunks, preserves unsynced local
        ``StockMovement`` deltas for both products and batches (R04), and only
        updates rows whose effective target quantity differs using conditional
        optimistic locking (OPT-23).

        Returns number of rows updated, or -1 on error.
        """
        error_before = self._error_code
        query_params, sent_pending_ids, unsent_pending_ids = self._pending_movement_query_params()
        endpoint = f"{EP_PULL_STOCK}?{query_params}"
        result = self._request("GET", endpoint)
        if result is None:
            if self._error_code != "cert_mismatch" and (not self._error_code or self._error_code == error_before):
                self._error_code = "stock_pull_failed"
            return -1

        accepted_ids, has_accepted_key, deferred_product_ids, deferred_batch_ids = self._resolve_accepted_response(
            result, sent_pending_ids, unsent_pending_ids
        )
        products = result.get("products", [])
        batches = result.get("batches", [])
        incoming_products: dict[int, Decimal] = {}
        for stock_data in products:
            product_id = stock_data.get("id")
            stock_qty = stock_data.get("stock_qty")
            if product_id is None or stock_qty is None:
                continue
            incoming_products[int(product_id)] = round_qty(Decimal(str(stock_qty)))

        incoming_batches: dict[int, Decimal] = {}
        for batch_data in batches:
            batch_id = batch_data.get("id")
            qty_on_hand = batch_data.get("qty_on_hand")
            if batch_id is None or qty_on_hand is None:
                continue
            incoming_batches[int(batch_id)] = round_qty(Decimal(str(qty_on_hand)))

        db = Database()
        if not incoming_products and not incoming_batches:
            if accepted_ids:
                try:
                    with db.get_session() as session:
                        self._mark_accepted_movements_synced(session, accepted_ids)
                except Exception as e:
                    logger.error("Error marking accepted movements synced: %s", e)
                    self._error_code = "stock_apply_failed"
                    self._set_state(self.STATE_ERROR)
                    return -1
            if has_accepted_key and sent_pending_ids:
                self._clear_uncertain_movements(sent_pending_ids)
            return 0

        updated = 0
        try:
            with db.get_session() as session:
                # Fetch (id, qty, version_id) chunks FIRST, then mark accepted
                # movements and read pending deltas, so a sale committing
                # between reads bumps version_id and triggers retry.
                product_rows: list[tuple[int, Decimal | None, int]] = []
                if incoming_products:
                    for chunk in _chunks(list(incoming_products.keys())):
                        product_rows.extend(
                            session.query(Product.id, Product.stock_qty, Product.version_id)
                            .filter(Product.id.in_(chunk))
                            .all()
                        )
                batch_rows: list[tuple[int, Decimal | None, int]] = []
                if incoming_batches:
                    for chunk in _chunks(list(incoming_batches.keys())):
                        batch_rows.extend(
                            session.query(ProductBatch.id, ProductBatch.qty_on_hand, ProductBatch.version_id)
                            .filter(ProductBatch.id.in_(chunk))
                            .all()
                        )

                if accepted_ids:
                    self._mark_accepted_movements_synced(session, accepted_ids)

                if incoming_products:
                    pending_product_deltas = _unpushed_stock_deltas(session)
                    for pid, current_qty, version_id in product_rows:
                        if pid in deferred_product_ids:
                            continue
                        target_qty = round_qty(
                            incoming_products[pid] + pending_product_deltas.get(pid, Decimal("0.000"))
                        )
                        if current_qty is not None and round_qty(current_qty) == target_qty:
                            continue
                        if self._update_stock_row_optimistic(
                            session,
                            Product,
                            Product.stock_qty,
                            pid,
                            version_id,
                            incoming_products[pid],
                            target_qty,
                            _unpushed_stock_deltas,
                        ):
                            updated += 1

                if incoming_batches:
                    pending_batch_deltas = _unpushed_batch_deltas(session)
                    for bid, current_qty, version_id in batch_rows:
                        if bid in deferred_batch_ids:
                            continue
                        target_qty = round_qty(incoming_batches[bid] + pending_batch_deltas.get(bid, Decimal("0.000")))
                        if current_qty is not None and round_qty(current_qty) == target_qty:
                            continue
                        if self._update_stock_row_optimistic(
                            session,
                            ProductBatch,
                            ProductBatch.qty_on_hand,
                            bid,
                            version_id,
                            incoming_batches[bid],
                            target_qty,
                            _unpushed_batch_deltas,
                        ):
                            updated += 1

        except Exception as e:
            logger.error("Error applying stock update: %s", e)
            self._error_code = "stock_apply_failed"
            self._set_state(self.STATE_ERROR)
            return -1

        if has_accepted_key and sent_pending_ids:
            self._clear_uncertain_movements(sent_pending_ids)
        if updated > 0:
            logger.debug("Updated stock for %d rows", updated)
        return updated

    @staticmethod
    def _update_stock_row_optimistic(
        session: Any,
        model_class: type,
        qty_column: Any,
        row_id: int,
        version_id: int,
        main_qty: Decimal,
        target_qty: Decimal,
        delta_loader: Callable[..., dict[int, Decimal]],
        max_attempts: int = 3,
    ) -> bool:
        """Update a single stock quantity column using conditional optimistic locking."""
        cur_version = version_id
        cur_target = target_qty
        col_name = qty_column.key
        for attempt in range(1, max_attempts + 1):
            res = session.execute(
                update(model_class)
                .where(model_class.id == row_id, model_class.version_id == cur_version)
                .values({col_name: cur_target, "version_id": cur_version + 1})
            )
            if res.rowcount == 1:
                return True
            if attempt == max_attempts:
                break
            fresh = session.execute(select(qty_column, model_class.version_id).where(model_class.id == row_id)).first()
            if fresh is None:
                return False
            fresh_qty, cur_version = fresh
            fresh_delta = delta_loader(session, {row_id}).get(row_id, Decimal("0.000"))
            cur_target = round_qty(main_qty + fresh_delta)
            if fresh_qty is not None and round_qty(fresh_qty) == cur_target:
                return False
        logger.warning(
            "Skipped stock update for %s[%s]: concurrent local modification", model_class.__tablename__, row_id
        )
        return False
