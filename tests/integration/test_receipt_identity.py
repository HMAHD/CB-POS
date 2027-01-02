"""Migration and schema tests for Purchase receipt identity fields (#1108)."""

from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal

import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from cbpos.config import Config
from cbpos.core.models import Base, Purchase

PREV_HEAD = "f7a8b9c0d1e2"


@pytest.fixture
def alembic_env(tmp_path, monkeypatch):
    db_path = tmp_path / "receipt_identity.db"
    uri = f"sqlite:///{db_path}"
    monkeypatch.setattr(Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Config, "DB_URI", uri)

    cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", uri)
    cfg.attributes["configure_logger"] = False
    return cfg, uri, db_path


def _build_pre_migration_db(cfg, uri):
    """Create schema at PREV_HEAD using current models minus the new columns/constraints."""
    from cbpos.core.database import Base

    engine = create_engine(uri)
    Base.metadata.create_all(engine)
    command.stamp(cfg, "head")
    # If the new migration already exists, downgrade to PREV_HEAD so we test real upgrade.
    command.downgrade(cfg, PREV_HEAD)
    return engine


def _seed_historical_purchases(engine):
    """Seed two completed duplicates (' D-100 ' and 'd-100'), a draft, another supplier,
    punctuation/leading-zero invoice, and a blank historical reference."""
    now = datetime(2026, 6, 15, 10, 30, 0)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO roles (id, name, access_level, last_modified) VALUES (1, 'Admin', 9, :now)"), {"now": now}
        )
        conn.execute(
            text(
                "INSERT INTO users (id, username, pin_hash, role_id, is_active, last_modified) "
                "VALUES (1, 'owner', 'h', 1, :t, :now)"
            ),
            {"t": True, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO suppliers (id, company_name, current_payable, payment_terms, is_active, last_modified) "
                "VALUES (1, 'Alpha Foods', 450.00, 30, :t, :now), (2, 'Beta Foods', 200.00, 15, :t, :now)"
            ),
            {"t": True, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO products (id, name_en, barcode, price, cost, stock_qty, is_weighted, is_active, "
                "is_composite, is_service, purchase_factor, tracks_batches, price_change_allowed, price_changes_often, "
                "is_age_restricted, reorder_point, preferred_qty, warranty_override, serial_mode, is_warranty_plan, "
                "version_id, last_modified) "
                "VALUES (1, 'Mango', 'M-1', 60.00, 40.00, 15.000, :f, :t, :f, :f, 1.000, :f, :f, :f, :f, "
                "0, 0, 'INHERIT', 'OFF', :f, 1, :now)"
            ),
            {"t": True, "f": False, "now": now},
        )

        docs = [
            (10, "GRN-2026-0001", "COMPLETED", " D-100 ", 1, Decimal("100.00")),
            (11, "GRN-2026-0002", "COMPLETED", "d-100", 1, Decimal("150.00")),
            (12, "GRN-2026-0003", "DRAFT", "D-100", 1, Decimal("0.00")),
            (13, "GRN-2026-0004", "COMPLETED", "d-100", 2, Decimal("200.00")),
            (14, "GRN-2026-0005", "COMPLETED", "  00-AB/01  ", 1, Decimal("120.00")),
            (15, "GRN-2026-0006", "COMPLETED", "00AB01", 1, Decimal("80.00")),
            (16, "GRN-2026-0007", "COMPLETED", "   ", 1, Decimal("50.00")),
            (17, "GRN-2026-0008", "COMPLETED", None, 1, Decimal("30.00")),
        ]
        for doc_id, doc_no, status, ref, sup_id, total in docs:
            conn.execute(
                text(
                    "INSERT INTO documents (id, document_number, type, date, user_id, status, reference_external, synced) "
                    "VALUES (:id, :doc_no, 'purchase', :now, 1, :status, :ref, :f)"
                ),
                {"id": doc_id, "doc_no": doc_no, "now": now, "status": status, "ref": ref, "f": False},
            )
            conn.execute(
                text(
                    "INSERT INTO purchases (id, supplier_id, total_cost, input_vat) VALUES (:id, :sup_id, :total, 0.00)"
                ),
                {"id": doc_id, "sup_id": sup_id, "total": str(total)},
            )

        conn.execute(
            text(
                "INSERT INTO supplier_ledger (id, supplier_id, entry_type, amount, balance_after, reference_id, "
                "reference_doc, user_id, timestamp, synced) "
                "VALUES (1, 1, 'PURCHASE', 100.00, 100.00, 10, 'GRN-2026-0001', 1, :now, :f), "
                "(2, 1, 'PURCHASE', 150.00, 250.00, 11, 'GRN-2026-0002', 1, :now, :f), "
                "(3, 2, 'PURCHASE', 200.00, 200.00, 13, 'GRN-2026-0004', 1, :now, :f)"
            ),
            {"now": now, "f": False},
        )


def _snapshot_totals(engine):
    with engine.connect() as conn:
        docs = conn.execute(
            text("SELECT id, document_number, status, reference_external FROM documents ORDER BY id")
        ).fetchall()
        stock = conn.execute(text("SELECT id, stock_qty FROM products ORDER BY id")).fetchall()
        payables = conn.execute(text("SELECT id, current_payable FROM suppliers ORDER BY id")).fetchall()
        ledger = conn.execute(
            text("SELECT id, supplier_id, amount, balance_after, reference_id FROM supplier_ledger ORDER BY id")
        ).fetchall()
        purchases = conn.execute(text("SELECT id, supplier_id, total_cost FROM purchases ORDER BY id")).fetchall()
        return {
            "docs": docs,
            "stock": stock,
            "payables": payables,
            "ledger": ledger,
            "purchases": purchases,
        }


def test_purchase_model_declares_receipt_identity_fields():
    cols = Purchase.__table__.c
    assert "invoice_key" in cols
    assert "delivery_ordinal" in cols
    assert "submission_id" in cols
    assert cols["invoice_key"].nullable is True
    assert cols["delivery_ordinal"].nullable is True
    assert cols["submission_id"].nullable is True

    constraint_cols = {
        tuple(col.name for col in c.columns)
        for c in Purchase.__table__.constraints
        if c.__class__.__name__ == "UniqueConstraint"
    }
    assert ("supplier_id", "invoice_key", "delivery_ordinal") in constraint_cols
    assert ("submission_id",) in constraint_cols


def test_receipt_identity_migration_backfills_without_altering_balances(alembic_env):
    cfg, uri, _ = alembic_env
    engine = _build_pre_migration_db(cfg, uri)
    try:
        _seed_historical_purchases(engine)
        before = _snapshot_totals(engine)

        # Upgrade twice (second run is an idempotent no-op at head)
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")

        after = _snapshot_totals(engine)
        assert after == before

        insp = inspect(engine)
        p_cols = {c["name"] for c in insp.get_columns("purchases")}
        assert {"invoice_key", "delivery_ordinal", "submission_id"}.issubset(p_cols)

        with engine.connect() as conn:
            rows = {
                row.id: (row.supplier_id, row.invoice_key, row.delivery_ordinal, row.submission_id)
                for row in conn.execute(
                    text(
                        "SELECT id, supplier_id, invoice_key, delivery_ordinal, submission_id FROM purchases ORDER BY id"
                    )
                ).fetchall()
            }

        # Historical completed duplicates get ordinals 1 and 2 in ID order
        assert rows[10] == (1, "d-100", 1, None)
        assert rows[11] == (1, "d-100", 2, None)
        # Draft stays unclaimed
        assert rows[12] == (1, None, None, None)
        # Different supplier has its own independent sequence starting at 1
        assert rows[13] == (2, "d-100", 1, None)
        # Punctuation and leading zeros preserved as distinct keys
        assert rows[14] == (1, "00-ab/01", 1, None)
        assert rows[15] == (1, "00ab01", 1, None)
        # Blank and NULL historical references stay unclaimed
        assert rows[16] == (1, None, None, None)
        assert rows[17] == (1, None, None, None)

        # Unique constraints enforce uniqueness for non-null keys and submission_ids
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO documents (id, document_number, type, date, user_id, status, reference_external, synced) "
                        "VALUES (99, 'GRN-DUP', 'purchase', :now, 1, 'COMPLETED', 'D-100', :f)"
                    ),
                    {"now": datetime(2026, 6, 15, 10, 0, 0), "f": False},
                )
                conn.execute(
                    text(
                        "INSERT INTO purchases (id, supplier_id, total_cost, input_vat, invoice_key, delivery_ordinal) "
                        "VALUES (99, 1, 10.00, 0.00, 'd-100', 1)"
                    )
                )

        # Downgrade and re-upgrade round-trip cleanly
        command.downgrade(cfg, PREV_HEAD)
        assert "invoice_key" not in {c["name"] for c in inspect(engine).get_columns("purchases")}
        command.upgrade(cfg, "head")
        assert "invoice_key" in {c["name"] for c in inspect(engine).get_columns("purchases")}
    finally:
        engine.dispose()


def test_receipt_identity_migration_rolls_back_on_error(alembic_env):
    from sqlalchemy import event

    cfg, uri, _ = alembic_env
    engine = _build_pre_migration_db(cfg, uri)
    try:
        _seed_historical_purchases(engine)
        before = _snapshot_totals(engine)

        # Match production transactional SQLite DDL (isolation_level=None + explicit BEGIN).
        tx_engine = create_engine(uri, connect_args={"isolation_level": None})

        def _inject_failure(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("UPDATE PURCHASES"):
                raise RuntimeError("Injected migration failure")

        try:
            with tx_engine.connect() as conn:
                conn.exec_driver_sql("BEGIN EXCLUSIVE")
                event.listen(conn, "before_cursor_execute", _inject_failure)
                cfg.attributes["connection"] = conn
                try:
                    with pytest.raises(RuntimeError, match="Injected migration failure"):
                        command.upgrade(cfg, "head")
                finally:
                    event.remove(conn, "before_cursor_execute", _inject_failure)
                    cfg.attributes.pop("connection", None)
                    conn.exec_driver_sql("ROLLBACK")
        finally:
            tx_engine.dispose()

        # Schema & data must remain at PREV_HEAD without partial columns or altered totals
        after = _snapshot_totals(engine)
        assert after == before
        cols_after = {c["name"] for c in inspect(engine).get_columns("purchases")}
        assert "invoice_key" not in cols_after
        assert "delivery_ordinal" not in cols_after
        assert "submission_id" not in cols_after
    finally:
        engine.dispose()


@pytest.mark.postgres
@pytest.mark.integration
def test_receipt_identity_migration_postgres(pg_engine, monkeypatch):
    """Populated upgrade f7a8b9c0d1e2 -> head on PostgreSQL preserves balances and enforces constraints."""
    pg_url = os.environ.get("CBPOS_TEST_PG_URL")
    assert pg_url

    monkeypatch.setattr(Config, "DB_URI", pg_url)
    with pg_engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))

    Base.metadata.create_all(pg_engine)

    cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False

    command.stamp(cfg, "head")
    command.downgrade(cfg, PREV_HEAD)

    cols_before = {c["name"] for c in inspect(pg_engine).get_columns("purchases")}
    assert "invoice_key" not in cols_before
    assert "delivery_ordinal" not in cols_before
    assert "submission_id" not in cols_before

    _seed_historical_purchases(pg_engine)
    before = _snapshot_totals(pg_engine)

    # Upgrade twice: second run must be an idempotent no-op at head.
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")

    after = _snapshot_totals(pg_engine)
    assert after == before

    p_cols = {c["name"] for c in inspect(pg_engine).get_columns("purchases")}
    assert {"invoice_key", "delivery_ordinal", "submission_id"}.issubset(p_cols)

    with pg_engine.connect() as conn:
        rows = {
            row.id: (row.supplier_id, row.invoice_key, row.delivery_ordinal, row.submission_id)
            for row in conn.execute(
                text("SELECT id, supplier_id, invoice_key, delivery_ordinal, submission_id FROM purchases ORDER BY id")
            ).fetchall()
        }

    assert rows[10] == (1, "d-100", 1, None)
    assert rows[11] == (1, "d-100", 2, None)
    assert rows[12] == (1, None, None, None)
    assert rows[13] == (2, "d-100", 1, None)
    assert rows[14] == (1, "00-ab/01", 1, None)
    assert rows[15] == (1, "00ab01", 1, None)
    assert rows[16] == (1, None, None, None)
    assert rows[17] == (1, None, None, None)

    now = datetime(2026, 6, 15, 10, 0, 0)
    # Unique constraint on (supplier_id, invoice_key, delivery_ordinal)
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents (id, document_number, type, date, user_id, status, reference_external, synced) "
                    "VALUES (99, 'GRN-PG-DUP-ORD', 'purchase', :now, 1, 'COMPLETED', 'D-100', :f)"
                ),
                {"now": now, "f": False},
            )
            conn.execute(
                text(
                    "INSERT INTO purchases (id, supplier_id, total_cost, input_vat, invoice_key, delivery_ordinal) "
                    "VALUES (99, 1, 10.00, 0.00, 'd-100', 1)"
                )
            )

    # Unique constraint on submission_id
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO documents (id, document_number, type, date, user_id, status, reference_external, synced) "
                "VALUES (100, 'GRN-PG-SUB-1', 'purchase', :now, 1, 'COMPLETED', 'S-1', :f)"
            ),
            {"now": now, "f": False},
        )
        conn.execute(
            text(
                "INSERT INTO purchases (id, supplier_id, total_cost, input_vat, invoice_key, delivery_ordinal, submission_id) "
                "VALUES (100, 1, 10.00, 0.00, 's-1', 1, 'pg-sub-001')"
            )
        )
    with pytest.raises(IntegrityError):
        with pg_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents (id, document_number, type, date, user_id, status, reference_external, synced) "
                    "VALUES (101, 'GRN-PG-SUB-2', 'purchase', :now, 1, 'COMPLETED', 'S-2', :f)"
                ),
                {"now": now, "f": False},
            )
            conn.execute(
                text(
                    "INSERT INTO purchases (id, supplier_id, total_cost, input_vat, invoice_key, delivery_ordinal, submission_id) "
                    "VALUES (101, 1, 10.00, 0.00, 's-2', 1, 'pg-sub-001')"
                )
            )

    # Downgrade and re-upgrade round-trip cleanly on PostgreSQL
    command.downgrade(cfg, PREV_HEAD)
    assert "invoice_key" not in {c["name"] for c in inspect(pg_engine).get_columns("purchases")}
    command.upgrade(cfg, "head")
    assert "invoice_key" in {c["name"] for c in inspect(pg_engine).get_columns("purchases")}
