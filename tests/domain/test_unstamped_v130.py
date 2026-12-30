"""SQLite stores created by v1.3.0 before the frozen logging.config fix."""

import sqlite3
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import URL, create_engine

from cbpos.core.models import Base
from cbpos.core.services.schema_migration_service import MigrationError, SchemaMigrationService

# Generated with Base.metadata.create_all() from tag v1.3.0 (19e42272).
SCHEMA = (Path(__file__).parents[1] / "fixtures/schema_v130.sql").read_text()


@pytest.fixture
def legacy_store(tmp_path):
    path = tmp_path / "old shop %20.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO roles VALUES (42, 'Existing role', 5, CURRENT_TIMESTAMP)")
        db.execute("INSERT INTO users VALUES (7, 'owner', 'existing-hash', 42, 1, 0, NULL, CURRENT_TIMESTAMP)")
        db.executescript((Path(__file__).parents[1] / "fixtures/sales_v130.sql").read_text())
    db.close()
    return path


@pytest.mark.parametrize("empty_version_table", [False, True])
def test_upgrade_unstamped_v130_preserves_user_and_restarts(legacy_store, empty_version_table):
    engine = create_engine(URL.create("sqlite", database=str(legacy_store)))
    if empty_version_table:
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
    for _ in range(2):
        SchemaMigrationService.migrate_to_head(engine.url)
        assert SchemaMigrationService.current_revision(engine.url) == SchemaMigrationService.head_revision(engine.url)
        with engine.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
            assert conn.exec_driver_sql("SELECT username, pin_hash, role_id FROM users WHERE id=7").one() == (
                "owner",
                "existing-hash",
                42,
            )
            assert conn.exec_driver_sql("""
                SELECT s.id, s.total_amount, c.id, c.current_debt, c.loyalty_points,
                       p.id, p.stock_qty, i.id, i.qty, pay.id, pay.amount
                FROM sales s JOIN customers c ON c.id=s.customer_id
                JOIN sale_items i ON i.sale_id=s.id JOIN products p ON p.id=i.product_id
                JOIN sale_payments pay ON pay.sale_id=s.id
            """).one() == (30, 250, 21, 75, 12, 12, 8, 33, 2, 34, 250)
            assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
            assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
    engine.dispose()


@pytest.mark.parametrize(
    "change", ["DROP TABLE sync_queue", "DROP INDEX ix_users_last_modified", "ALTER TABLE users ADD COLUMN custom TEXT"]
)
def test_unknown_v130_variant_is_unchanged(legacy_store, change):
    with sqlite3.connect(legacy_store) as db:
        db.execute(change)
    db.close()
    before = legacy_store.read_bytes()
    with pytest.raises(MigrationError, match="unknown_schema"):
        SchemaMigrationService.migrate_to_head(URL.create("sqlite", database=str(legacy_store)))
    assert legacy_store.read_bytes() == before
