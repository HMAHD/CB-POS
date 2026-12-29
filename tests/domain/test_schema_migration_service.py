"""Tests for SchemaMigrationService (#837)."""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from cbpos.core.models import Base
from cbpos.core.services.schema_migration_service import (
    MigrationError,
    SchemaMigrationService,
)
from tests.fixtures.models_v122 import Base as BaseV122


@pytest.mark.domain
def test_issue_837_empty_db_is_stamped_head(tmp_path):
    """An empty database with no tables is stamped directly at head."""
    db_file = tmp_path / "empty.db"
    # Create empty sqlite file
    create_engine(f"sqlite:///{db_file}").dispose()
    db_uri = f"sqlite:///{db_file}"

    SchemaMigrationService.migrate_to_head(db_uri)

    head = SchemaMigrationService.head_revision(db_uri)
    curr = SchemaMigrationService.current_revision(db_uri)
    assert curr == head
    assert curr is not None


@pytest.mark.domain
def test_issue_837_unstamped_v122_db_upgrades_to_head(tmp_path):
    """An unstamped DB from v1.2.2 models is stamped at v1.2.2 head and upgraded to head."""
    db_file = tmp_path / "v122.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    BaseV122.metadata.create_all(engine)
    engine.dispose()

    # Pre-condition: unstamped, has tables
    assert SchemaMigrationService.current_revision(db_uri) is None
    engine = create_engine(db_uri)
    insp = inspect(engine)
    assert "users" in insp.get_table_names()
    user_cols = {c["name"] for c in insp.get_columns("users")}
    assert "failed_login_attempts" not in user_cols
    engine.dispose()

    # Run migration
    SchemaMigrationService.migrate_to_head(db_uri)

    # Post-condition: at head revision and schema matches current Base.metadata
    head = SchemaMigrationService.head_revision(db_uri)
    curr = SchemaMigrationService.current_revision(db_uri)
    assert curr == head

    engine = create_engine(db_uri)
    with engine.connect() as conn:
        mc = MigrationContext.configure(conn)
        diffs = compare_metadata(mc, Base.metadata)
    engine.dispose()

    assert diffs == []


@pytest.mark.domain
def test_issue_837_unstamped_current_schema_is_stamped_head(tmp_path):
    """An unstamped DB created with current Base.metadata.create_all is stamped at head without error."""
    db_file = tmp_path / "current_unstamped.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    Base.metadata.create_all(engine)
    engine.dispose()

    assert SchemaMigrationService.current_revision(db_uri) is None

    SchemaMigrationService.migrate_to_head(db_uri)

    head = SchemaMigrationService.head_revision(db_uri)
    curr = SchemaMigrationService.current_revision(db_uri)
    assert curr == head


@pytest.mark.domain
def test_issue_837_unknown_schema_raises(tmp_path):
    """An unrecognised schema with tables missing or altered raises MigrationError('unknown_schema')."""
    db_file = tmp_path / "unknown.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    # Create subset of tables so schema does not match current and does not match v1.2.2
    for t in Base.metadata.sorted_tables:
        if t.name in ("users", "products"):
            t.create(engine)
    engine.dispose()

    # Note: users here has current columns like failed_login_attempts, but missing 35+ other tables
    with pytest.raises(MigrationError) as exc_info:
        SchemaMigrationService.migrate_to_head(db_uri)

    assert exc_info.value.code == "unknown_schema"
    # Ensure it did not stamp or modify
    assert SchemaMigrationService.current_revision(db_uri) is None


@pytest.mark.domain
def test_issue_837_newer_version_raises(tmp_path):
    """A database stamped at an unknown (future) revision raises MigrationError('newer_version')."""
    from alembic.config import Config as AlembicConfig

    from cbpos.config import Config

    db_file = tmp_path / "future.db"
    db_uri = f"sqlite:///{db_file}"
    alembic_cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_uri)
    alembic_cfg.attributes["configure_logger"] = False

    # Create alembic_version with future revision
    engine = create_engine(db_uri)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO alembic_version (version_num) VALUES ('f9e8d7c6b5a4')")
    engine.dispose()

    with pytest.raises(MigrationError) as exc_info:
        SchemaMigrationService.migrate_to_head(db_uri)

    assert exc_info.value.code == "newer_version"
    assert exc_info.value.detail == "f9e8d7c6b5a4"


@pytest.mark.domain
def test_issue_837_main_run_migrations_wrapper(tmp_path, monkeypatch):
    """main.run_migrations translates MigrationError to code strings."""
    import main
    from cbpos.config import Config

    db_file = tmp_path / "cbpos.db"
    monkeypatch.setattr(Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Config, "DB_URI", f"sqlite:///{db_file}")

    # No DB file -> returns None
    assert main.run_migrations() is None

    # Unknown schema -> returns 'unknown_schema'
    engine = create_engine(f"sqlite:///{db_file}")
    for t in Base.metadata.sorted_tables:
        if t.name == "users":
            t.create(engine)
    engine.dispose()

    err = main.run_migrations()
    assert err == "unknown_schema"


@pytest.mark.domain
def test_issue_799_stamp_head_and_pending(tmp_path):
    """Test stamp_head stamps current alembic head, and pending() checks correctly."""
    db_file = tmp_path / "stamp_test.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    Base.metadata.create_all(engine)
    engine.dispose()

    # Before stamp, current revision is None
    assert SchemaMigrationService.current_revision(db_uri) is None

    # Stamp head
    SchemaMigrationService.stamp_head(db_uri)
    head = SchemaMigrationService.head_revision(db_uri)
    assert SchemaMigrationService.current_revision(db_uri) == head
    assert SchemaMigrationService.pending(db_uri) is False


@pytest.mark.domain
def test_issue_799_shop_meta_owner_host(tmp_path):
    """Test get_schema_owner_host and set_schema_owner_host on SQLite."""
    db_file = tmp_path / "meta_test.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    Base.metadata.create_all(engine)
    engine.dispose()

    # Initially empty
    assert SchemaMigrationService.get_schema_owner_host(db_uri) is None

    # Set host
    SchemaMigrationService.set_schema_owner_host(db_uri, "pos-main-terminal")
    assert SchemaMigrationService.get_schema_owner_host(db_uri) == "pos-main-terminal"

    # Update host
    SchemaMigrationService.set_schema_owner_host(db_uri, "pos-backup-terminal")
    assert SchemaMigrationService.get_schema_owner_host(db_uri) == "pos-backup-terminal"


@pytest.mark.domain
def test_issue_799_upgrade_with_lock_sqlite(tmp_path):
    """Test upgrade_with_lock succeeds on SQLite without crashing on advisory lock."""
    db_file = tmp_path / "upgrade_lock_test.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    Base.metadata.create_all(engine)
    engine.dispose()

    # Even if advisory locks are PG-specific, upgrade_with_lock gracefully handles sqlite
    SchemaMigrationService.stamp_head(db_uri)
    SchemaMigrationService.upgrade_with_lock(db_uri, user_id=1)
    head = SchemaMigrationService.head_revision(db_uri)
    assert SchemaMigrationService.current_revision(db_uri) == head


@pytest.mark.domain
def test_issue_1078_reconciles_drifted_head_missing_inventory_logs_synced(tmp_path):
    """A database stamped at d5e6f7a8b9c0 with rebased pre-release schema drift reconciles cleanly (#1078)."""
    db_file = tmp_path / "drifted_prerelease.db"
    db_uri = f"sqlite:///{db_file}"
    engine = create_engine(db_uri)
    Base.metadata.create_all(engine)

    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        # 1. Simulate inventory_logs missing synced column
        conn.exec_driver_sql("DROP TABLE inventory_logs")
        conn.exec_driver_sql(
            """
            CREATE TABLE inventory_logs (
                id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                qty_change NUMERIC(10, 3) NOT NULL,
                new_qty NUMERIC(10, 3) NOT NULL,
                reason VARCHAR(200) NOT NULL,
                user_id INTEGER NOT NULL,
                timestamp DATETIME NOT NULL,
                batch_id INTEGER,
                PRIMARY KEY (id),
                CONSTRAINT fk_inventory_logs_batch_id FOREIGN KEY(batch_id) REFERENCES product_batches (id) ON DELETE RESTRICT,
                FOREIGN KEY(user_id) REFERENCES users (id),
                FOREIGN KEY(product_id) REFERENCES products (id)
            )
            """
        )
        conn.exec_driver_sql("CREATE INDEX ix_inventory_logs_batch_id ON inventory_logs (batch_id)")

        # 2. Simulate sync_id_map missing origin_db_instance_id
        conn.exec_driver_sql("DROP TABLE sync_id_map")
        conn.exec_driver_sql(
            """
            CREATE TABLE sync_id_map (
                id INTEGER NOT NULL PRIMARY KEY,
                origin_terminal_id VARCHAR(50) NOT NULL,
                table_name VARCHAR(50) NOT NULL,
                local_id INTEGER NOT NULL,
                server_id INTEGER NOT NULL,
                created_at DATETIME NOT NULL,
                CONSTRAINT uq_sync_id_map_origin_local UNIQUE (origin_terminal_id, table_name, local_id)
            )
            """
        )
        conn.exec_driver_sql("CREATE INDEX ix_sync_id_map_table_server ON sync_id_map (table_name, server_id)")

        # 3. Simulate audit_logs with user_id NOT NULL
        conn.exec_driver_sql("DROP TABLE audit_logs")
        conn.exec_driver_sql(
            """
            CREATE TABLE audit_logs (
                id INTEGER NOT NULL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                action VARCHAR(100) NOT NULL,
                event_type VARCHAR(50) NOT NULL,
                terminal_id VARCHAR(50),
                details VARCHAR,
                timestamp DATETIME NOT NULL,
                synced BOOLEAN DEFAULT '0' NOT NULL
            )
            """
        )
        conn.exec_driver_sql("CREATE INDEX ix_audit_logs_synced ON audit_logs (synced)")

        # 4. Simulate missing warranty self-FK indexes
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_warranties_covers_warranty_id")
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_warranties_replaces_warranty_id")

        # 5. Stamp at d5e6f7a8b9c0 (pre-U2 head)
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO alembic_version (version_num) VALUES ('d5e6f7a8b9c0')")
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    engine.dispose()

    SchemaMigrationService.migrate_to_head(db_uri)

    engine = create_engine(db_uri)
    try:
        insp = inspect(engine)
        inv_cols = {c["name"] for c in insp.get_columns("inventory_logs")}
        assert "synced" in inv_cols
        sync_cols = {c["name"] for c in insp.get_columns("sync_id_map")}
        assert "origin_db_instance_id" in sync_cols
        audit_cols = {c["name"]: c["nullable"] for c in insp.get_columns("audit_logs")}
        assert audit_cols["user_id"] is True

        with engine.connect() as conn:
            mc = MigrationContext.configure(conn)
            diffs = compare_metadata(mc, Base.metadata)
        assert diffs == []
    finally:
        engine.dispose()

    # Second run must be an idempotent no-op
    head = SchemaMigrationService.head_revision(db_uri)
    SchemaMigrationService.migrate_to_head(db_uri)
    assert SchemaMigrationService.current_revision(db_uri) == head

    # Downgrade to d5e6f7a8b9c0 must be a safe no-op that preserves inventory_logs.synced
    from alembic import command

    cfg = SchemaMigrationService._get_alembic_config(db_uri)
    command.downgrade(cfg, "d5e6f7a8b9c0")
    engine = create_engine(db_uri)
    try:
        inv_cols = {c["name"] for c in inspect(engine).get_columns("inventory_logs")}
        assert "synced" in inv_cols
    finally:
        engine.dispose()


def test_windows_url_roundtrip():
    from sqlalchemy.engine import URL

    uri = str(URL.create("sqlite", database=r"C:\Users\Demo\CB POS\cbpos.db"))
    assert SchemaMigrationService._get_alembic_config(uri).get_main_option("sqlalchemy.url") == uri


def test_partial_schema_untouched(tmp_path):
    uri = f"sqlite:///{tmp_path / 'partial.db'}"
    engine = create_engine(uri)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE users(id INTEGER PRIMARY KEY)")
    with pytest.raises(MigrationError, match="unknown_schema"):
        SchemaMigrationService.migrate_to_head(uri)
    assert inspect(engine).get_table_names() == ["users"]
    assert [c["name"] for c in inspect(engine).get_columns("users")] == ["id"]


def test_incomplete_v122_not_modified(tmp_path):
    uri = f"sqlite:///{tmp_path / 'legacy.db'}"
    engine = create_engine(uri)
    BaseV122.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE purchase_items")
    with pytest.raises(MigrationError, match="unknown_schema"):
        SchemaMigrationService.migrate_to_head(uri)
    assert not inspect(engine).has_table("alembic_version")


def test_recover_empty_version_table(tmp_path):
    uri = f"sqlite:///{tmp_path / 'recover.db'}"
    engine = create_engine(uri)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
    SchemaMigrationService.migrate_to_head(uri)
    assert SchemaMigrationService.current_revision(uri) == SchemaMigrationService.head_revision()
