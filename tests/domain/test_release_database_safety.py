"""Public setup and migration contracts for installed shops."""

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import OperationalError

from cbpos.core.models import AuditLog, Base, User
from cbpos.core.services.database_setup_service import DatabaseSetupService, DatabaseUnavailableError
from cbpos.core.services.schema_migration_service import MigrationError, SchemaMigrationService


@pytest.fixture
def shop(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'shop.db'}")
    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: SimpleNamespace(engine=engine))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.mark.parametrize(("table", "reason"), [("unrelated", "unknown_schema"), ("users", "partial_schema")])
def test_incomplete_store_is_unchanged(shop, table, reason):
    with shop.begin() as conn:
        conn.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
    with pytest.raises(DatabaseUnavailableError) as error:
        DatabaseSetupService.create_empty_database(admin_pin="836519")
    assert error.value.code == reason
    assert inspect(shop).get_table_names() == [table]


def test_demo_cannot_replace_future_revision(shop):
    Base.metadata.create_all(shop)
    with shop.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('future')")
    with pytest.raises(MigrationError, match="unknown_schema"):
        DatabaseSetupService.create_demo_database(admin_pin="836519")
    assert SchemaMigrationService.current_revision(shop.url) == "future"
    with shop.connect() as conn:
        assert conn.scalar(select(User.id)) is None


def test_setup_rolls_back_when_stamp_silently_does_nothing(shop, monkeypatch):
    Base.metadata.create_all(shop)
    monkeypatch.setattr("alembic.migration.MigrationContext.stamp", lambda *args: None)
    with pytest.raises(MigrationError, match="stamp_failed"):
        DatabaseSetupService.create_empty_database(admin_pin="836519")
    with shop.connect() as conn:
        assert conn.scalar(select(User.id)) is None


def test_stamp_failure_leaves_store_pending_until_retry(shop, monkeypatch):
    Base.metadata.create_all(shop)
    with monkeypatch.context() as patch:
        patch.setattr("alembic.command.stamp", lambda *args: None)
        with pytest.raises(MigrationError, match="stamp_failed"):
            DatabaseSetupService.stamp_alembic_head()
    assert SchemaMigrationService.pending(shop.url)
    DatabaseSetupService.stamp_alembic_head()
    assert not SchemaMigrationService.pending(shop.url)


def test_unversioned_upgrade_audited_only_once(shop):
    Base.metadata.create_all(shop)
    SchemaMigrationService.upgrade_with_lock(shop.url)
    SchemaMigrationService.upgrade_with_lock(shop.url)
    head = SchemaMigrationService.head_revision(shop.url)
    assert SchemaMigrationService.current_revision(shop.url) == head
    with shop.connect() as conn:
        details = conn.scalars(select(AuditLog.details).where(AuditLog.action == "SCHEMA_UPGRADE")).all()
        assert details == [f"Upgraded schema from None to {head}"]


def test_unreachable_schema_owner_read_and_write(tmp_path, caplog):
    uri = f"sqlite:///{tmp_path / 'missing-directory' / 'db.sqlite'}"
    assert SchemaMigrationService.get_schema_owner_host(uri) is None
    with pytest.raises(OperationalError):
        SchemaMigrationService.set_schema_owner_host(uri, "main-pc")
    assert uri not in caplog.text
    assert "Could not query schema_owner_host" in caplog.text
    assert "Could not set schema_owner_host" in caplog.text
