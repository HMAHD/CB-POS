"""Integration tests for AU05 LAN Stock & Cost Synchronization.

Covers:
- R04: protect pending unsynced StockMovement deltas for Product & ProductBatch
- R14: apply till-pushed GRN receipt AVCO once on Main against pre-receipt qty
- OPT-22: move SyncDeletion pruning out of every catalog poll
- OPT-23: batch _pull_stock SELECTs and skip unchanged products
- OPT-29: batch child loads and acknowledgement lookups in push/mark-as-synced
- OPT-30: group pending ledger sums by owner for each ledger
"""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from cbpos.core.models import (
    Customer,
    CustomerContact,
    CustomerLedgerEntry,
    LoyaltyLedgerEntry,
    Product,
    ProductBatch,
    Purchase,
    PurchaseItem,
    Sale,
    SaleItem,
    SalePayment,
    StockMovement,
    Supplier,
    SupplierLedgerEntry,
    SyncDeletion,
)
from tests.helpers.sync_two_machines import Shop, isolated_settings

TILL = "TERM-02"


@pytest.fixture
def shop(tmp_path):
    with isolated_settings(str(tmp_path), terminal_id=TILL, terminal_mode="terminal"):
        s = Shop(str(tmp_path))
        s.add_till(TILL)
        yield s


def _record_local_sale_movement(shop, product_id, user_id, qty_change: Decimal, batch_id: int | None = None):
    """Simulate a local sale decrementing stock & writing an unsynced StockMovement."""
    with shop.session(TILL) as s:
        p = s.get(Product, product_id)
        p.stock_qty += qty_change
        if batch_id is not None:
            b = s.get(ProductBatch, batch_id)
            b.qty_on_hand += qty_change
            b_after = b.qty_on_hand
        else:
            b_after = p.stock_qty
        mv = StockMovement(
            product_id=p.id,
            user_id=user_id,
            type="SALE",
            qty_change=qty_change,
            balance_after=b_after,
            terminal_id=TILL,
            batch_id=batch_id,
            synced=False,
        )
        s.add(mv)
        s.flush()
        return mv.id


def _create_grn_on_till(shop, supplier_id: int, user_id: int, doc_no: str, lines: list[tuple[int, Decimal, Decimal]]):
    """Create a till-side Purchase (GRN) with PurchaseItems and PURCHASE StockMovements."""
    with shop.session(TILL) as s:
        total = sum(qty * cost for _, qty, cost in lines)
        purchase = Purchase(
            document_number=doc_no,
            date=datetime.now(),
            type="purchase",
            status="COMPLETED",
            user_id=user_id,
            supplier_id=supplier_id,
            terminal_id=TILL,
            origin_terminal_id=TILL,
            total_cost=total,
            synced=False,
        )
        s.add(purchase)
        s.flush()
        for product_id, qty, unit_cost in lines:
            s.add(
                PurchaseItem(
                    purchase_id=purchase.id,
                    product_id=product_id,
                    qty_received=qty,
                    unit_cost=unit_cost,
                )
            )
            p = s.get(Product, product_id)
            p.stock_qty += qty
            s.add(
                StockMovement(
                    product_id=product_id,
                    user_id=user_id,
                    type="PURCHASE",
                    qty_change=qty,
                    balance_after=p.stock_qty,
                    document_id=purchase.id,
                    terminal_id=TILL,
                    synced=False,
                )
            )
        return purchase.id


class TestR04StockDeltaProtection:
    def test_issue_1119_pull_stock_protects_unsynced_movement_on_failed_push(self, shop, monkeypatch):
        """Rejected/failed push leaves movement unsynced; Main 50 + delta(-1) = 49."""
        cat = shop.seed_catalog()
        _record_local_sale_movement(shop, cat["product"], cat["user"], Decimal("-1.000"))

        monkeypatch.setattr(shop.client(TILL), "_push_transactions", lambda: -1)
        shop.cycle(TILL)

        with shop.session(TILL) as s:
            assert s.query(StockMovement).filter_by(synced=False).count() == 1
            assert s.get(Product, cat["product"]).stock_qty == Decimal("49.000")

    def test_issue_1119_pull_stock_no_double_subtraction_after_ack(self, shop):
        """Once movement is acknowledged (synced=True), no double subtraction happens."""
        cat = shop.seed_catalog()
        _record_local_sale_movement(shop, cat["product"], cat["user"], Decimal("-1.000"))

        shop.cycle(TILL)
        with shop.session("main") as s:
            assert s.get(Product, cat["product"]).stock_qty == Decimal("49.000")

        # Pull stock and catalog again after ack
        with shop.on(TILL):
            shop.client(TILL)._pull_stock()
        shop.pull(TILL, full=True)

        with shop.session(TILL) as s:
            assert s.query(StockMovement).filter_by(synced=False).count() == 0
            assert s.get(Product, cat["product"]).stock_qty == Decimal("49.000")

    def test_issue_1119_pull_catalog_protects_unsynced_product_and_batch_movement(self, shop):
        """Catalog pull updating price must not clobber unsynced deltas for Product or ProductBatch."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            p.tracks_batches = True
            p.stock_qty = Decimal("10.000")
            b = ProductBatch(product_id=p.id, batch_no="B-R04", qty_on_hand=Decimal("10.000"))
            s.add(b)
            s.flush()
            batch_id = b.id

        shop.pull(TILL, full=True)
        _record_local_sale_movement(shop, cat["product"], cat["user"], Decimal("-2.000"), batch_id=batch_id)

        # Main edits product price and batch metadata (still sending qty 10)
        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            p.price = Decimal("150.00")
            p.last_modified = datetime.now()
            b = s.get(ProductBatch, batch_id)
            b.mrp = Decimal("160.00")
            b.last_modified = datetime.now()

        shop.pull(TILL)

        with shop.session(TILL) as s:
            p = s.get(Product, cat["product"])
            b = s.get(ProductBatch, batch_id)
            assert p.price == Decimal("150.00")
            assert p.stock_qty == Decimal("8.000")
            assert b.mrp == Decimal("160.00")
            assert b.qty_on_hand == Decimal("8.000")

    def test_issue_1119_pull_stock_protects_batch_snapshot_if_present(self, shop, monkeypatch):
        """If _pull_stock response carries batch snapshots, unsynced batch movements are preserved."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            p.tracks_batches = True
            p.stock_qty = Decimal("10.000")
            b = ProductBatch(product_id=p.id, batch_no="B-SNAP", qty_on_hand=Decimal("10.000"))
            s.add(b)
            s.flush()
            batch_id = b.id

        shop.pull(TILL, full=True)
        _record_local_sale_movement(shop, cat["product"], cat["user"], Decimal("-2.000"), batch_id=batch_id)

        client = shop.client(TILL)
        monkeypatch.setattr(
            client,
            "_request",
            lambda *a, **k: {
                "status": "ok",
                "products": [{"id": cat["product"], "stock_qty": "10.000", "version_id": 1}],
                "batches": [{"id": batch_id, "qty_on_hand": "10.000", "version_id": 1}],
            },
        )
        with shop.on(TILL):
            client._pull_stock()

        with shop.session(TILL) as s:
            assert s.get(Product, cat["product"]).stock_qty == Decimal("8.000")
            assert s.get(ProductBatch, batch_id).qty_on_hand == Decimal("8.000")

    def test_issue_1119_pull_stock_sale_between_snapshot_read_and_apply(self, shop, monkeypatch):
        """A sale committed between fetching Main's snapshot and applying it must not be wiped out."""
        cat = shop.seed_catalog()
        client = shop.client(TILL)
        orig_request = client._request

        def request_then_sell(method, endpoint, data=None, timeout=10):
            resp = orig_request(method, endpoint, data, timeout)
            if endpoint.startswith("/sync/pull-stock"):
                _record_local_sale_movement(shop, cat["product"], cat["user"], Decimal("-1.000"))
            return resp

        monkeypatch.setattr(client, "_request", request_then_sell)
        with shop.on(TILL):
            client._pull_stock()

        with shop.session(TILL) as s:
            assert s.get(Product, cat["product"]).stock_qty == Decimal("49.000")

    def test_issue_1119_pull_stock_reads_chunk_rows_before_pending_deltas(self, shop):
        """_pull_stock must read (id, qty, version_id) chunks BEFORE querying pending StockMovement deltas."""
        shop.seed_catalog()
        select_tables: list[str] = []
        with shop.on(TILL) as db:

            def log_select(conn, cur, stmt, *args):
                upper = stmt.lstrip().upper()
                if upper.startswith("SELECT"):
                    if "FROM PRODUCTS" in upper:
                        select_tables.append("products")
                    elif "FROM STOCK_MOVEMENTS" in upper:
                        select_tables.append("stock_movements")

            event.listen(db.engine, "before_cursor_execute", log_select)
            try:
                shop.client(TILL)._pull_stock()
            finally:
                event.remove(db.engine, "before_cursor_execute", log_select)

        assert select_tables == ["products", "stock_movements"]

    def test_issue_1119_pull_stock_optimistic_lock_concurrent_sale(self, shop):
        """A sale committing between _pull_stock's SELECT and UPDATE must not be clobbered."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            s.get(Product, cat["product"]).stock_qty = Decimal("40.000")

        injected = {"done": False}
        with shop.on(TILL) as db:

            def race_before_update(conn, cursor, stmt, params, context, executemany):
                if not injected["done"] and stmt.lstrip().upper().startswith("UPDATE PRODUCTS"):
                    injected["done"] = True
                    # Commit a concurrent local sale on a separate connection/session
                    with db.get_session() as other:
                        p = other.get(Product, cat["product"])
                        p.stock_qty -= Decimal("3.000")
                        other.add(
                            StockMovement(
                                product_id=p.id,
                                user_id=cat["user"],
                                type="SALE",
                                qty_change=Decimal("-3.000"),
                                balance_after=p.stock_qty,
                                terminal_id=TILL,
                                synced=False,
                            )
                        )
                        other.commit()

            event.listen(db.engine, "before_cursor_execute", race_before_update)
            try:
                shop.client(TILL)._pull_stock()
            finally:
                event.remove(db.engine, "before_cursor_execute", race_before_update)

        assert injected["done"] is True
        with shop.session(TILL) as s:
            # Main's 40 + concurrent local sale delta(-3) = 37
            assert s.get(Product, cat["product"]).stock_qty == Decimal("37.000")

    def test_issue_1119_pull_stock_retry_after_failure(self, shop, monkeypatch):
        """Retry after a failed _pull_stock preserves unsynced delta until push succeeds."""
        cat = shop.seed_catalog()
        _record_local_sale_movement(shop, cat["product"], cat["user"], Decimal("-1.000"))

        client = shop.client(TILL)
        orig_request = client._request
        monkeypatch.setattr(client, "_request", lambda *a, **k: None)
        with shop.on(TILL):
            assert client._pull_stock() == -1

        monkeypatch.setattr(client, "_request", orig_request)
        with shop.on(TILL):
            assert client._pull_stock() >= 0
        with shop.session(TILL) as s:
            assert s.get(Product, cat["product"]).stock_qty == Decimal("49.000")

        # Now push succeeds; subsequent pull converges to 49 without double subtraction
        shop.cycle(TILL)
        with shop.session(TILL) as s:
            assert s.get(Product, cat["product"]).stock_qty == Decimal("49.000")

    def test_issue_1152_pull_stock_lost_ack_no_double_subtraction(self, shop):
        """Lost ack after Main accepted push: _pull_stock() must converge both sides to 49.000."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        with shop.on(TILL):
            shop.client(TILL)._pull_stock()

        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("49.000"), machine
        with shop.session(TILL) as s:
            assert s.query(StockMovement).filter_by(synced=False).count() == 0

    def test_issue_1152_pull_catalog_lost_ack_no_double_subtraction(self, shop):
        """Lost ack after Main accepted push: _pull_catalog() must converge both sides to 49.000."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        with shop.session("main") as s:
            p = s.get(Product, pid)
            p.price = Decimal("125.00")
            p.last_modified = datetime.now() + timedelta(seconds=1)

        shop.pull(TILL)

        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("49.000"), machine
        with shop.session(TILL) as s:
            assert s.get(Product, pid).price == Decimal("125.00")
            assert s.query(StockMovement).filter_by(synced=False).count() == 0

    def test_issue_1152_lost_ack_batch_tracked_product(self, shop):
        """Lost ack for a batch-tracked product reconciles both Product and ProductBatch without double subtraction."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        with shop.session("main") as s:
            p = s.get(Product, pid)
            p.tracks_batches = True
            p.stock_qty = Decimal("20.000")
            b = ProductBatch(product_id=pid, batch_no="B-1152", qty_on_hand=Decimal("20.000"))
            s.add(b)
            s.flush()
            batch_id = b.id

        shop.pull(TILL, full=True)
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-3.000"), batch_id=batch_id)

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        with shop.on(TILL):
            shop.client(TILL)._pull_stock()

        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("17.000"), machine
                assert s.get(ProductBatch, batch_id).qty_on_hand == Decimal("17.000"), machine

        # Also verify _pull_catalog path for batch-tracked product after lost ack
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-2.000"), batch_id=batch_id)
        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        with shop.session("main") as s:
            p = s.get(Product, pid)
            p.price = Decimal("135.00")
            p.last_modified = datetime.now() + timedelta(seconds=2)
            b = s.get(ProductBatch, batch_id)
            b.mrp = Decimal("145.00")
            b.last_modified = datetime.now() + timedelta(seconds=2)

        shop.pull(TILL)

        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("15.000"), machine
                assert s.get(ProductBatch, batch_id).qty_on_hand == Decimal("15.000"), machine

    def test_issue_1152_rejected_push_keeps_pending_delta(self, shop, monkeypatch):
        """Rejected push (Main never accepted): pending delta stays subtracted on till."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        client = shop.client(TILL)
        orig_request = client._request

        def reject_push(method, endpoint, data=None, timeout=10):
            if method == "POST" and endpoint.startswith("/sync/push-transactions"):
                return None
            return orig_request(method, endpoint, data, timeout)

        monkeypatch.setattr(client, "_request", reject_push)
        assert shop.push(TILL) == -1

        with shop.on(TILL):
            client._pull_stock()

        with shop.session("main") as s:
            assert s.get(Product, pid).stock_qty == Decimal("50.000")
        with shop.session(TILL) as s:
            assert s.get(Product, pid).stock_qty == Decimal("49.000")
            assert s.query(StockMovement).filter_by(synced=False).count() == 1

    def test_issue_1152_lost_ack_new_sale_during_pull_preserved(self, shop, monkeypatch):
        """Lost ack plus a second sale between pull snapshot request and local apply yields 48.000."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        client = shop.client(TILL)
        orig_request = client._request

        def pull_then_sell(method, endpoint, data=None, timeout=10):
            resp = orig_request(method, endpoint, data, timeout)
            if endpoint.startswith("/sync/pull-stock"):
                _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))
            return resp

        monkeypatch.setattr(client, "_request", pull_then_sell)
        with shop.on(TILL):
            client._pull_stock()

        with shop.session("main") as s:
            assert s.get(Product, pid).stock_qty == Decimal("49.000")
        with shop.session(TILL) as s:
            assert s.get(Product, pid).stock_qty == Decimal("48.000")
            assert s.query(StockMovement).filter_by(synced=False).count() == 1

    def test_issue_1152_retry_push_after_lost_ack_pull_is_idempotent(self, shop):
        """Retrying push after lost-ack pull must not duplicate StockMovement or double-subtract."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        with shop.on(TILL):
            shop.client(TILL)._pull_stock()

        # Retry push after reconciliation
        assert shop.push(TILL) == 0

        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("49.000"), machine
        with shop.session("main") as s:
            assert s.query(StockMovement).filter_by(product_id=pid).count() == 1

    def test_issue_1152_legacy_server_omitting_accepted_ids_defers_uncertain_stock(self, shop, monkeypatch):
        """If server omits accepted_movement_ids after an uncertain push, defer stock overwrite for that product/batch."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        with shop.session("main") as s:
            p = s.get(Product, pid)
            p.tracks_batches = True
            p.stock_qty = Decimal("50.000")
            b = ProductBatch(product_id=pid, batch_no="B-LEG", qty_on_hand=Decimal("50.000"))
            s.add(b)
            s.flush()
            batch_id = b.id

        shop.pull(TILL, full=True)
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"), batch_id=batch_id)

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        client = shop.client(TILL)
        orig_request = client._request

        def strip_accepted(method, endpoint, data=None, timeout=10):
            resp = orig_request(method, endpoint, data, timeout)
            if resp is not None and endpoint.startswith(("/sync/pull-stock", "/sync/pull-catalog")):
                resp = dict(resp)
                resp.pop("accepted_movement_ids", None)
            return resp

        monkeypatch.setattr(client, "_request", strip_accepted)
        with shop.on(TILL):
            client._pull_stock()
            client._pull_catalog(full_sync=True)

        with shop.session(TILL) as s:
            assert s.get(Product, pid).stock_qty == Decimal("49.000")
            assert s.get(ProductBatch, batch_id).qty_on_hand == Decimal("49.000")
            assert s.query(StockMovement).filter_by(synced=False).count() == 1

        # Once retry push succeeds against Main, both sides stay 49.000 and movement is synced
        monkeypatch.setattr(client, "_request", orig_request)
        assert shop.push(TILL) >= 1
        with shop.on(TILL):
            client._pull_stock()
        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("49.000"), machine
                assert s.get(ProductBatch, batch_id).qty_on_hand == Decimal("49.000"), machine

    def test_issue_1152_malformed_pending_ids_and_terminal_isolation(self, shop):
        """Server ignores malformed tokens and scopes accepted_movement_ids to origin terminal & db instance."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        mv_id = _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        with shop.on(TILL):
            from cbpos.core.services.local_identity_service import LocalIdentityService

            db_id = LocalIdentityService.get()
            resp = shop.client(TILL)._request(
                "GET",
                f"/sync/pull-stock?terminal_id={TILL}&db_instance_id={db_id}&pending_movement_ids=abc,-5,0,{mv_id},99999",
            )
            other_resp = shop.client(TILL)._request(
                "GET",
                f"/sync/pull-stock?terminal_id=TERM-OTHER&db_instance_id={db_id}&pending_movement_ids={mv_id}",
            )
            wrong_instance_resp = shop.client(TILL)._request(
                "GET",
                f"/sync/pull-stock?terminal_id={TILL}&db_instance_id=wrong-instance&pending_movement_ids={mv_id}",
            )

        assert resp["accepted_movement_ids"] == [mv_id]
        assert other_resp["accepted_movement_ids"] == []
        assert wrong_instance_resp["accepted_movement_ids"] == []

    def test_issue_1152_pull_catalog_empty_delta_still_acks_accepted_movements(self, shop):
        """When _pull_catalog returns 0 records/deletions, accepted_movement_ids are still marked synced."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        shop.pull(TILL)

        with shop.session(TILL) as s:
            assert s.query(StockMovement).filter_by(synced=False).count() == 0
            assert s.get(Product, pid).stock_qty == Decimal("49.000")

    def test_issue_1152_fresh_client_after_restart_reconciles_lost_ack(self, shop):
        """A fresh SyncClient created after a lost-ack push (empty memory) still reconciles to 49.000."""
        from cbpos.infrastructure.sync_client import SyncClient

        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        # Simulate process restart: brand-new client with empty in-memory dict
        restarted_client = SyncClient(TILL, "127.0.0.1:1", shared_secret="")
        restarted_client._request = lambda method, endpoint, data=None, timeout=10: shop._serve(method, endpoint, data)
        assert restarted_client._uncertain_push_movement_ids == {}

        with shop.on(TILL):
            restarted_client._pull_stock()

        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("49.000"), machine
        with shop.session(TILL) as s:
            assert s.query(StockMovement).filter_by(synced=False).count() == 0

    def test_issue_1152_fresh_client_do_initial_sync_reconciles_lost_ack(self, shop):
        """A fresh SyncClient calling _do_initial_sync() after lost-ack push reconciles both sides to 49.000."""
        from cbpos.infrastructure.sync_client import SyncClient

        cat = shop.seed_catalog()
        pid = cat["product"]
        _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        restarted_client = SyncClient(TILL, "127.0.0.1:1", shared_secret="")
        restarted_client._request = lambda method, endpoint, data=None, timeout=10: shop._serve(method, endpoint, data)

        with shop.on(TILL):
            restarted_client._do_initial_sync()

        assert restarted_client._initial_sync_done is True
        for machine in ("main", TILL):
            with shop.session(machine) as s:
                assert s.get(Product, pid).stock_qty == Decimal("49.000"), machine
        with shop.session(TILL) as s:
            assert s.query(StockMovement).filter_by(synced=False).count() == 0

    def test_issue_1152_server_rejects_excess_and_ignores_non_ascii_or_huge_ids(self, shop):
        """Server ignores Unicode digits / huge ints / >PG_INT_MAX and returns 400 for >500 IDs."""
        cat = shop.seed_catalog()
        pid = cat["product"]
        mv_id = _record_local_sale_movement(shop, pid, cat["user"], Decimal("-1.000"))

        shop.drop_responses = True
        assert shop.push(TILL) == -1
        shop.drop_responses = False

        huge = "9" * 100
        too_many = ",".join(str(i) for i in range(1, 502))
        with shop.on(TILL):
            from cbpos.core.services.local_identity_service import LocalIdentityService

            db_id = LocalIdentityService.get()
            resp = shop.client(TILL)._request(
                "GET",
                f"/sync/pull-stock?terminal_id={TILL}&db_instance_id={db_id}"
                f"&pending_movement_ids=²,{huge},2147483648,0,{mv_id}",
            )
            assert resp["accepted_movement_ids"] == [mv_id]

            overflow_resp = shop.client(TILL)._request(
                "GET",
                f"/sync/pull-stock?terminal_id={TILL}&db_instance_id={db_id}&pending_movement_ids={too_many}",
            )
            assert overflow_resp is None
            assert shop.last_status == 400
            assert "Too many" in shop.last_response["error"]


class TestR14GrnAvcoSync:
    def test_issue_1119_grn_push_applies_avco_once_on_main(self, shop):
        """Main has 10 @ 100; till pushes GRN of 10 @ 200 -> Main reaches 20 @ 150.00; replay is idempotent."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            sup = Supplier(company_name="AVCO Supplier")
            s.add(sup)
            s.flush()
            sup_id = sup.id
            p = s.get(Product, cat["product"])
            p.stock_qty = Decimal("10.000")
            p.cost = Decimal("100.00")

        shop.pull(TILL, full=True)
        _create_grn_on_till(
            shop, sup_id, cat["user"], "T2-GRN-0001", [(cat["product"], Decimal("10.000"), Decimal("200.00"))]
        )

        # Drop first response so till re-sends the exact same GRN on second push
        shop.drop_responses = True
        shop.push(TILL)
        shop.drop_responses = False
        shop.push(TILL)

        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            assert p.stock_qty == Decimal("20.000")
            assert p.cost == Decimal("150.00")

    def test_issue_1119_grn_push_uses_main_pre_receipt_qty(self, shop):
        """AVCO uses Main's pre-receipt quantity (8), not the till's stale snapshot (10)."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            sup = Supplier(company_name="AVCO Supplier 2")
            s.add(sup)
            s.flush()
            sup_id = sup.id
            p = s.get(Product, cat["product"])
            p.stock_qty = Decimal("10.000")
            p.cost = Decimal("100.00")

        shop.pull(TILL, full=True)

        # Main sells 2 units locally before GRN arrives
        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            p.stock_qty = Decimal("8.000")

        _create_grn_on_till(
            shop, sup_id, cat["user"], "T2-GRN-0002", [(cat["product"], Decimal("10.000"), Decimal("200.00"))]
        )
        shop.push(TILL)

        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            # (8 * 100 + 10 * 200) / 18 = 2800 / 18 = 155.56
            assert p.stock_qty == Decimal("18.000")
            assert p.cost == Decimal("155.56")

    def test_issue_1119_grn_push_zero_stock_uses_receipt_cost(self, shop):
        """When Main pre-receipt stock <= 0, AVCO becomes the receipt unit cost."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            sup = Supplier(company_name="AVCO Supplier 3")
            s.add(sup)
            s.flush()
            sup_id = sup.id
            p = s.get(Product, cat["product"])
            p.stock_qty = Decimal("0.000")
            p.cost = Decimal("100.00")

        shop.pull(TILL, full=True)
        _create_grn_on_till(
            shop, sup_id, cat["user"], "T2-GRN-0003", [(cat["product"], Decimal("10.000"), Decimal("200.00"))]
        )
        shop.push(TILL)

        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            assert p.stock_qty == Decimal("10.000")
            assert p.cost == Decimal("200.00")

    def test_issue_1119_grn_push_multiple_lines_same_product(self, shop):
        """Multiple GRN lines for the same product each apply AVCO once in sequence."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            sup = Supplier(company_name="AVCO Supplier 4")
            s.add(sup)
            s.flush()
            sup_id = sup.id
            p = s.get(Product, cat["product"])
            p.stock_qty = Decimal("10.000")
            p.cost = Decimal("100.00")

        shop.pull(TILL, full=True)
        _create_grn_on_till(
            shop,
            sup_id,
            cat["user"],
            "T2-GRN-0004",
            [
                (cat["product"], Decimal("5.000"), Decimal("140.00")),
                (cat["product"], Decimal("5.000"), Decimal("260.00")),
            ],
        )
        shop.drop_responses = True
        shop.push(TILL)
        shop.drop_responses = False
        shop.push(TILL)

        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            # Step 1: (10*100 + 5*140)/15 = 113.33
            # Step 2: (15*113.33 + 5*260)/20 = 149.9975 -> 150.00
            assert p.stock_qty == Decimal("20.000")
            assert p.cost == Decimal("150.00")

    def test_issue_1119_grn_movement_without_purchase_item_logs_warning(self, shop, caplog):
        """A PURCHASE stock movement with no matching PurchaseItem logs a warning and skips AVCO."""
        cat = shop.seed_catalog()
        with shop.session("main") as s:
            sup = Supplier(company_name="AVCO Warn Supplier")
            s.add(sup)
            s.flush()
            sup_id = sup.id
            p = s.get(Product, cat["product"])
            p.stock_qty = Decimal("10.000")
            p.cost = Decimal("100.00")

        shop.pull(TILL, full=True)
        with shop.session(TILL) as s:
            purchase = Purchase(
                document_number="T2-GRN-NOITEM",
                date=datetime.now(),
                type="purchase",
                status="COMPLETED",
                user_id=cat["user"],
                supplier_id=sup_id,
                terminal_id=TILL,
                origin_terminal_id=TILL,
                total_cost=Decimal("0.00"),
                synced=False,
            )
            s.add(purchase)
            s.flush()
            s.add(
                StockMovement(
                    product_id=cat["product"],
                    user_id=cat["user"],
                    type="PURCHASE",
                    qty_change=Decimal("5.000"),
                    balance_after=Decimal("15.000"),
                    document_id=purchase.id,
                    terminal_id=TILL,
                    synced=False,
                )
            )

        with caplog.at_level("WARNING"):
            shop.push(TILL)

        assert any("no matching PurchaseItem" in rec.message for rec in caplog.records)
        with shop.session("main") as s:
            p = s.get(Product, cat["product"])
            assert p.stock_qty == Decimal("15.000")
            assert p.cost == Decimal("100.00")


class TestOPT22DeletionPruning:
    def test_issue_1119_idle_catalog_poll_performs_zero_cleanup_writes(self, shop):
        """Idle catalog poll must execute zero DELETE/INSERT/UPDATE writes while keeping stale-watermark rule."""
        shop.seed_catalog()
        with shop.session("main") as s:
            old = SyncDeletion(table_name="products", row_id=999, deleted_at=datetime.now() - timedelta(days=200))
            recent = SyncDeletion(table_name="products", row_id=998, deleted_at=datetime.now() - timedelta(days=1))
            s.add_all([old, recent])

        writes: list[str] = []

        def log_write(conn, cursor, stmt, *args):
            verb = stmt.lstrip().split(" ", 1)[0].upper()
            if verb in ("DELETE", "INSERT", "UPDATE"):
                writes.append(stmt)

        event.listen(shop.main.engine, "before_cursor_execute", log_write)
        try:
            shop.pull(TILL)
            assert writes == []
            # Stale watermark (>180 days) still forces full replace
            stale_since = (datetime.now() - timedelta(days=200)).isoformat()
            resp = shop._serve("GET", f"/sync/pull-catalog?terminal_id={TILL}&since={stale_since}", None)
            assert resp["requires_full_replace"] is True
            assert writes == []
        finally:
            event.remove(shop.main.engine, "before_cursor_execute", log_write)

        # Standalone pruning deletes only tombstones older than 180 days
        from cbpos.infrastructure.sync_server import prune_old_sync_deletions

        deleted = prune_old_sync_deletions(db=shop.main)
        assert deleted == 1
        with shop.session("main") as s:
            remaining = s.query(SyncDeletion).all()
            assert [r.row_id for r in remaining] == [998]


class TestOPT23PullStockBatching:
    def test_issue_1119_pull_stock_1000_unchanged_products_batched_queries(self, shop):
        """1,000 unchanged products must use <=5 SELECTs and 0 UPDATEs in _pull_stock()."""
        with shop.session("main") as s:
            s.add_all(
                [
                    Product(barcode=f"OPT23-{i}", name_en=f"Sync{i}", price=Decimal("10"), stock_qty=Decimal("5"))
                    for i in range(1000)
                ]
            )
        assert shop.pull(TILL, full=True) >= 1000

        with shop.on(TILL) as db:
            selects: list[str] = []
            updates: list[str] = []

            def log_sql(conn, cursor, stmt, *args):
                verb = stmt.lstrip().split(" ", 1)[0].upper()
                if verb == "SELECT":
                    selects.append(stmt)
                elif verb == "UPDATE":
                    updates.append(stmt)

            event.listen(db.engine, "before_cursor_execute", log_sql)
            try:
                updated_count = shop.client(TILL)._pull_stock()
            finally:
                event.remove(db.engine, "before_cursor_execute", log_sql)

        print(
            f"[OPT-23] 1000 unchanged products: SELECT={len(selects)}, UPDATE={len(updates)}, updated={updated_count}"
        )
        assert updated_count == 0

        assert len(selects) <= 5, f"Expected <=5 SELECTs, got {len(selects)}"
        assert len(updates) == 0, f"Expected 0 UPDATEs on unchanged stock, got {len(updates)}"

        # Change exactly 3 products on Main and confirm parity
        with shop.session("main") as s:
            changed = s.query(Product).order_by(Product.id).limit(3).all()
            changed_ids = [p.id for p in changed]
            for idx, p in enumerate(changed, start=1):
                p.stock_qty = Decimal(str(10 + idx))

        with shop.on(TILL):
            assert shop.client(TILL)._pull_stock() == 3

        with shop.session(TILL) as s:
            for idx, pid in enumerate(changed_ids, start=1):
                assert s.get(Product, pid).stock_qty == Decimal(str(10 + idx))


class TestOPT29PushBatching:
    def test_issue_1119_push_batches_child_loads_and_ack_lookups(self, shop):
        """Collecting and marking 20 sales + 5 purchases + 10 customers must not N+1 query."""
        cat = shop.seed_catalog()
        with shop.session(TILL) as s:
            sup = Supplier(company_name="Batch Supplier")
            s.add(sup)
            s.flush()
            sup_id = sup.id
            for i in range(10):
                c = Customer(name=f"Cust {i}", phone=f"07110000{i:02d}")
                c.contacts.append(CustomerContact(name=f"Contact {i}", phone=f"07110000{i:02d}"))
                s.add(c)
            for i in range(20):
                sale = Sale(
                    document_number=f"OPT29-S-{i:03d}",
                    date=datetime.now(),
                    user_id=cat["user"],
                    terminal_id=TILL,
                    origin_terminal_id=TILL,
                    total_amount=Decimal("200.00"),
                    net_revenue=Decimal("200.00"),
                    payment_method="CASH",
                    synced=False,
                )
                sale.items.extend(
                    [
                        SaleItem(
                            product_id=cat["product"],
                            qty=Decimal("1"),
                            unit_price=Decimal("100"),
                            original_price=Decimal("100"),
                            subtotal=Decimal("100"),
                        )
                        for _ in range(2)
                    ]
                )
                sale.payments.append(SalePayment(payment_method="Cash", amount=Decimal("200.00")))
                s.add(sale)
            for i in range(5):
                pur = Purchase(
                    document_number=f"OPT29-P-{i:03d}",
                    date=datetime.now(),
                    user_id=cat["user"],
                    supplier_id=sup_id,
                    terminal_id=TILL,
                    origin_terminal_id=TILL,
                    total_cost=Decimal("100.00"),
                    synced=False,
                )
                pur.items.extend(
                    [
                        PurchaseItem(
                            product_id=cat["product"],
                            qty_received=Decimal("1"),
                            unit_cost=Decimal("50.00"),
                        )
                        for _ in range(2)
                    ]
                )
                s.add(pur)

        client = shop.client(TILL)
        collect_selects: list[str] = []
        mark_selects: list[str] = []

        with shop.on(TILL) as db:

            def log_collect(conn, cur, stmt, *args):
                if stmt.lstrip().upper().startswith("SELECT"):
                    collect_selects.append(stmt)

            event.listen(db.engine, "before_cursor_execute", log_collect)
            try:
                payload, fingerprints = client._collect_unsynced()
            finally:
                event.remove(db.engine, "before_cursor_execute", log_collect)

            # Mutate one sale during push; it must stay unsynced after _mark_as_synced
            edited_sale_id = payload["sales"][0]["id"]
            with db.get_session() as s:
                s.get(Sale, edited_sale_id).status = "VOID"

            def log_mark(conn, cur, stmt, *args):
                if stmt.lstrip().upper().startswith("SELECT"):
                    mark_selects.append(stmt)

            event.listen(db.engine, "before_cursor_execute", log_mark)
            try:
                client._mark_as_synced(fingerprints)
            finally:
                event.remove(db.engine, "before_cursor_execute", log_mark)

        print(f"[OPT-29] collect SELECT={len(collect_selects)}, mark SELECT={len(mark_selects)}")
        assert len(collect_selects) <= 25, f"Expected batched collect SELECTs (<=25), got {len(collect_selects)}"
        assert len(mark_selects) <= 10, f"Expected batched mark SELECTs (<=10), got {len(mark_selects)}"

        with shop.session(TILL) as s:
            assert s.get(Sale, edited_sale_id).synced is False
            assert s.query(Sale).filter_by(synced=True).count() == 19
            assert s.query(Purchase).filter_by(synced=True).count() == 5


class TestOPT30GroupedLedgerSums:
    def test_issue_1119_ledger_sums_grouped_by_owner(self, shop):
        """Grouped unpushed ledger sums use 1 query per ledger and preserve exact parity."""
        cat = shop.seed_catalog()
        with shop.session(TILL) as s:
            cust_ids: list[int] = []
            for i in range(30):
                c = Customer(name=f"L-Cust {i}", current_debt=Decimal("0.00"), loyalty_points=0)
                s.add(c)
                s.flush()
                cust_ids.append(c.id)
                if i % 2 == 0:
                    s.add(
                        CustomerLedgerEntry(
                            customer_id=c.id,
                            entry_type="SALE",
                            amount=Decimal("25.00"),
                            balance_after=Decimal("25.00"),
                            user_id=cat["user"],
                            synced=False,
                        )
                    )
                    s.add(
                        LoyaltyLedgerEntry(
                            customer_id=c.id,
                            entry_type="EARN",
                            points=10,
                            balance_after=10,
                            synced=False,
                        )
                    )
                elif i == 1:
                    # Negative unpushed loyalty delta clamps at 0
                    s.add(
                        LoyaltyLedgerEntry(
                            customer_id=c.id,
                            entry_type="REVERSAL",
                            points=-50,
                            balance_after=0,
                            synced=False,
                        )
                    )

            sup_ids: list[int] = []
            for i in range(20):
                sup = Supplier(company_name=f"L-Sup {i}", current_payable=Decimal("0.00"))
                s.add(sup)
                s.flush()
                sup_ids.append(sup.id)
                if i % 2 == 0:
                    s.add(
                        SupplierLedgerEntry(
                            supplier_id=sup.id,
                            entry_type="PURCHASE",
                            amount=Decimal("40.00"),
                            balance_after=Decimal("40.00"),
                            user_id=cat["user"],
                            synced=False,
                        )
                    )

        with shop.on(TILL) as db:
            selects: list[str] = []

            def log_sql(conn, cur, stmt, *args):
                if stmt.lstrip().upper().startswith("SELECT"):
                    selects.append(stmt)

            event.listen(db.engine, "before_cursor_execute", log_sql)
            try:
                shop.client(TILL)._apply_main_balances(
                    {
                        "customers": {str(cid): "100.00" for cid in cust_ids},
                        "loyalty_points": {str(cid): "20" for cid in cust_ids},
                        "suppliers": {str(sid): "200.00" for sid in sup_ids},
                    }
                )
            finally:
                event.remove(db.engine, "before_cursor_execute", log_sql)

        print(f"[OPT-30] grouped balance SELECT={len(selects)}")
        # 3 owner chunk SELECTs + 3 grouped ledger SUM SELECTs = 6 total (vs 160 before)
        assert len(selects) <= 8, f"Expected <=8 SELECTs, got {len(selects)}"

        with shop.session(TILL) as s:
            for idx, cid in enumerate(cust_ids):
                c = s.get(Customer, cid)
                assert c.current_debt == (Decimal("125.00") if idx % 2 == 0 else Decimal("100.00"))
                expected_pts = 30 if idx % 2 == 0 else (0 if idx == 1 else 20)
                assert c.loyalty_points == expected_pts
            for idx, sid in enumerate(sup_ids):
                sup = s.get(Supplier, sid)
                assert sup.current_payable == (Decimal("240.00") if idx % 2 == 0 else Decimal("200.00"))
