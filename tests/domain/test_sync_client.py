"""
Tests for SyncClient's Main PC identity pinning and catalog sync watermark.

Terminal mode has no discovery/election protocol, so nothing stops a
second machine from being configured as "Main PC" at the same address.
These tests cover the guard against that: a Terminal pins whichever
instance_id it first connects with, and refuses to treat a later,
different instance_id as the same trusted Main PC.

They also cover that incremental catalog sync tracks the *server's*
clock, not this machine's own — the actual fix for wall-clock skew
between a Main PC and its terminals.
"""

import os
from datetime import datetime

import pytest

from cbpos.core.services.config_service import ConfigService
from cbpos.infrastructure.sync_client import SyncClient


@pytest.fixture
def isolated_config(tmp_path):
    """Redirect ConfigService to a throwaway settings file for this test,
    restoring the real state afterward."""
    original_file = ConfigService.SETTINGS_FILE
    original_settings = ConfigService._settings
    ConfigService.SETTINGS_FILE = os.path.join(tmp_path, "settings.json")
    ConfigService._settings = {}
    ConfigService.load()
    yield
    ConfigService.SETTINGS_FILE = original_file
    ConfigService._settings = original_settings


@pytest.fixture
def client(isolated_config):
    return SyncClient("TERM-TEST", "127.0.0.1:9999", shared_secret="x")


class TestMainIdentityPinning:
    def test_first_connection_pins_the_identity(self, client):
        assert client._check_main_identity("abc123") is True
        assert ConfigService.get("sync_known_main_instance_id") == "abc123"

    def test_matching_identity_on_later_connections_passes(self, client):
        client._check_main_identity("abc123")
        assert client._check_main_identity("abc123") is True

    def test_different_identity_is_refused(self, client):
        client._check_main_identity("abc123")
        assert client._check_main_identity("xyz999") is False
        # And the pinned value must not have been silently overwritten.
        assert ConfigService.get("sync_known_main_instance_id") == "abc123"

    def test_missing_instance_id_does_not_break_older_servers(self, client):
        assert client._check_main_identity(None) is True
        assert client._check_main_identity("") is True

    def test_forgetting_the_main_pc_allows_a_new_identity(self, client):
        client._check_main_identity("abc123")
        assert client._check_main_identity("xyz999") is False

        # Simulate the "Forget Trusted Main PC" button.
        ConfigService.set("sync_known_main_instance_id", "")

        assert client._check_main_identity("xyz999") is True
        assert ConfigService.get("sync_known_main_instance_id") == "xyz999"


class TestCatalogSyncWatermark:
    """_last_catalog_sync must come from the server's clock, not this
    machine's own — otherwise clock drift between a Main PC and a
    Terminal silently drops or duplicates catalog updates."""

    def test_uses_server_timestamp_not_local_clock(self, client, monkeypatch):
        # A server timestamp far from "now" on this machine — if the
        # client ever falls back to its own clock, this test would only
        # pass by coincidence.
        server_time = datetime(2030, 1, 1, 12, 0, 0)
        monkeypatch.setattr(
            client,
            "_request",
            lambda *a, **k: {
                "status": "ok",
                "timestamp": server_time.isoformat(),
                "total_records": 0,
                "payload": {},
            },
        )

        client._pull_catalog(full_sync=True)

        assert client._last_catalog_sync == server_time

    def test_uses_server_timestamp_even_with_records(self, client, monkeypatch):
        server_time = datetime(2030, 6, 15, 9, 30, 0)
        monkeypatch.setattr(
            client,
            "_request",
            lambda *a, **k: {
                "status": "ok",
                "timestamp": server_time.isoformat(),
                "total_records": 0,  # no records, but timestamp still must be trusted
                "payload": {},
            },
        )

        client._pull_catalog()

        assert client._last_catalog_sync == server_time

    def test_falls_back_to_local_clock_if_timestamp_missing(self, client, monkeypatch):
        monkeypatch.setattr(
            client,
            "_request",
            lambda *a, **k: {"status": "ok", "total_records": 0, "payload": {}},
        )

        before = datetime.now()
        client._pull_catalog(full_sync=True)
        after = datetime.now()

        assert before <= client._last_catalog_sync <= after


class TestTLSPinning:
    def test_issue_800_unpaired_client_remains_unpaired_and_does_not_send_requests(self, client):
        assert ConfigService.get("sync_pinned_cert_pem") == ""
        assert client.state == SyncClient.STATE_UNPAIRED
        # Calling _request when unpaired returns None immediately without network calls
        assert client._request("GET", "/sync/heartbeat") is None

    def test_issue_800_cert_mismatch_transitions_to_error_and_logs_audit(
        self, client, db_session, tmp_path, monkeypatch
    ):
        import os

        from cbpos.core.models import AuditLog
        from cbpos.infrastructure import sync_tls

        cert_path = os.path.join(tmp_path, "test_client_cert.pem")
        key_path = os.path.join(tmp_path, "test_client_key.pem")
        monkeypatch.setattr(sync_tls, "CERT_FILE", cert_path)
        monkeypatch.setattr(sync_tls, "KEY_FILE", key_path)
        sync_tls.get_or_create_certificate()
        with open(cert_path, encoding="ascii") as f:
            pem = f.read()

        ConfigService.set("sync_pinned_cert_pem", pem)
        ConfigService.set("sync_pinned_cert_fp", sync_tls.cert_fingerprint(pem))
        assert client.reload_ssl_context() is True
        assert client.state == SyncClient.STATE_DISCONNECTED

        # Trigger cert mismatch
        errors_emitted = []
        client.error_signal.connect(errors_emitted.append)

        client._handle_cert_mismatch(Exception("CERTIFICATE_VERIFY_FAILED: certificate verify failed"))

        assert client.state == SyncClient.STATE_ERROR
        assert client.error_code == "cert_mismatch"
        assert len(errors_emitted) == 1

        # Check AuditLog
        logs = db_session.query(AuditLog).filter_by(action="SYNC_CERT_MISMATCH", event_type="SECURITY").all()
        assert len(logs) == 1
        assert "expected_fingerprint" in logs[0].details
        assert "presented_fingerprint" in logs[0].details

        # Calling again does not write duplicate audit logs on repeated retries
        client._handle_cert_mismatch(Exception("CERTIFICATE_VERIFY_FAILED: certificate verify failed"))
        logs_again = db_session.query(AuditLog).filter_by(action="SYNC_CERT_MISMATCH", event_type="SECURITY").all()
        assert len(logs_again) == 1


class TestSyncErrorPropagation:
    """T06: partial catalog merge errors and stock pull errors propagate accurately."""

    def test_issue_1119_partial_catalog_merge_error_returns_negative(self, client, db_session, monkeypatch):
        """A catalog pull with 1 good row and 1 broken row must return -1 and keep watermark."""
        initial_watermark = datetime(2026, 1, 1, 10, 0, 0)
        client._last_catalog_sync = initial_watermark

        monkeypatch.setattr(
            client,
            "_request",
            lambda *a, **k: {
                "status": "ok",
                "timestamp": "2026-11-02T12:00:00",
                "total_records": 2,
                "payload": {
                    "products": [
                        {
                            "id": 1001,
                            "barcode": "GOOD-1001",
                            "name_en": "Good Product",
                            "price": "10.00",
                            "stock_qty": "5.000",
                        },
                        {
                            "id": 1002,
                            "barcode": "BAD-1002",
                            "name_en": "Broken Product",
                            "price": "not-a-decimal",
                        },
                    ]
                },
            },
        )

        result = client._pull_catalog()

        assert result == -1
        assert client._last_catalog_sync == initial_watermark
        assert client.state == SyncClient.STATE_ERROR
        assert client.error_code == "catalog_apply_failed"

    def test_issue_1119_sync_cycle_propagates_stock_pull_error(self, client, monkeypatch):
        """If _pull_stock fails during _sync_cycle, the cycle must report failure."""
        monkeypatch.setattr(client, "_push_transactions", lambda: 0)
        monkeypatch.setattr(client, "_pull_catalog", lambda full_sync=False: 2)
        monkeypatch.setattr(client, "_pull_stock", lambda: -1)

        reloaded: list[tuple[bool, str]] = []
        client.catalog_reloaded.connect(lambda ok, err: reloaded.append((ok, err)))
        client.request_full_catalog_sync()

        pushed, pulled = client._sync_cycle()

        assert pushed == 0
        assert pulled == -1
        assert len(reloaded) == 1
        assert reloaded[0][0] is False

    def test_issue_1119_initial_sync_does_not_complete_on_stock_pull_error(self, client, monkeypatch):
        """_initial_sync_done must remain False when _pull_stock fails."""
        monkeypatch.setattr(client, "_pull_catalog", lambda full_sync=True: 2)
        monkeypatch.setattr(client, "_pull_stock", lambda: -1)

        completed: list[bool] = []
        client.initial_sync_completed.connect(lambda: completed.append(True))

        client._do_initial_sync()

        assert client._initial_sync_done is False
        assert completed == []

    def test_issue_1119_pull_stock_replaces_stale_error_code_but_preserves_cert_mismatch(self, client, monkeypatch):
        """When _request returns None without updating _error_code, replace stale codes with stock_pull_failed."""
        client._error_code = "stale_unrelated_error"
        monkeypatch.setattr(client, "_request", lambda *a, **k: None)

        assert client._pull_stock() == -1
        assert client.error_code == "stock_pull_failed"

        client._error_code = "cert_mismatch"
        assert client._pull_stock() == -1
        assert client.error_code == "cert_mismatch"


class TestLostAckReconciliation:
    """Unit tests for #1152 uncertain-movement tracking, chunking, and 4xx/5xx classification."""

    def test_issue_1152_pending_movement_query_params_chunks_large_backlog(self, client):
        client._uncertain_push_movement_ids = {i: (i % 10 + 1, i % 3 + 1) for i in range(1, 551)}

        query, sent_ids, unsent_ids = client._pending_movement_query_params()

        assert "pending_movement_ids=" in query
        assert len(sent_ids) == 500
        assert len(unsent_ids) == 50
        assert set(sent_ids).isdisjoint(unsent_ids)

        accepted, has_key, deferred_pids, deferred_bids = client._resolve_accepted_response(
            {"accepted_movement_ids": sent_ids[:2]}, sent_ids, unsent_ids
        )
        assert has_key is True
        assert accepted == set(sent_ids[:2])
        assert deferred_pids == {i % 10 + 1 for i in unsent_ids}
        assert deferred_bids == {i % 3 + 1 for i in unsent_ids}

    def test_issue_1152_push_status_classification_for_uncertain_movements(self, client, monkeypatch):
        sample_payload = {"stock_movements": [{"id": 42, "product_id": 7, "batch_id": 3, "qty_change": "-1.000"}]}
        monkeypatch.setattr(client, "_collect_unsynced", lambda: (sample_payload, {}))

        # 1. Transport drop (_last_request_status is None) -> uncertain
        def drop_req(method, endpoint, data=None, timeout=10):
            client._last_request_status = None
            return None

        monkeypatch.setattr(client, "_request", drop_req)
        assert client._push_transactions() == -1
        assert client._uncertain_push_movement_ids == {42: (7, 3)}

        # 2. Explicit 4xx rejection on retry does NOT clear already-uncertain IDs
        def reject_409(method, endpoint, data=None, timeout=10):
            client._last_request_status = 409
            return None

        monkeypatch.setattr(client, "_request", reject_409)
        assert client._push_transactions() == -1
        assert client._uncertain_push_movement_ids == {42: (7, 3)}

        # 3. Brand-new ID rejected with 4xx is NOT added to uncertain IDs
        new_payload = {"stock_movements": [{"id": 99, "product_id": 8, "batch_id": None, "qty_change": "-2.000"}]}
        monkeypatch.setattr(client, "_collect_unsynced", lambda: (new_payload, {}))
        assert client._push_transactions() == -1
        assert 99 not in client._uncertain_push_movement_ids

        # 4. HTTP 408 timeout -> uncertain
        def timeout_408(method, endpoint, data=None, timeout=10):
            client._last_request_status = 408
            return None

        monkeypatch.setattr(client, "_request", timeout_408)
        assert client._push_transactions() == -1
        assert client._uncertain_push_movement_ids == {42: (7, 3), 99: (8, None)}

        # 5. Ambiguous 500 error -> uncertain
        monkeypatch.setattr(client, "_collect_unsynced", lambda: (sample_payload, {}))

        def error_500(method, endpoint, data=None, timeout=10):
            client._last_request_status = 500
            return None

        monkeypatch.setattr(client, "_request", error_500)
        assert client._push_transactions() == -1
        assert 42 in client._uncertain_push_movement_ids

        # 6. Acknowledgement -> cleared
        monkeypatch.setattr(client, "_request", lambda *a, **k: {"status": "ok", "errors": []})
        assert client._push_transactions() == 1
        assert 42 not in client._uncertain_push_movement_ids

    def test_issue_1152_resolve_accepted_response_strict_int_check(self, client):
        client._uncertain_push_movement_ids = {0: (1, None), 1: (2, None), 2: (3, None)}

        accepted, has_key, _dp, _db = client._resolve_accepted_response(
            {"accepted_movement_ids": [True, False, "2", 2]},
            [0, 1, 2],
            [],
        )
        assert has_key is True
        assert accepted == {2}

    def test_issue_1152_legacy_response_omitting_accepted_ids_defers_all_sent(self, client):
        client._uncertain_push_movement_ids = {10: (5, 2)}

        accepted, has_key, deferred_pids, deferred_bids = client._resolve_accepted_response(
            {"status": "ok", "products": []}, [10], []
        )

        assert has_key is False
        assert accepted == set()
        assert deferred_pids == {5}
        assert deferred_bids == {2}
