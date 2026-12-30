"""SQLite upgrades must preserve the last usable store even on interruption."""

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import URL, create_engine
from sqlalchemy.orm import Session

import main
from alembic import command
from cbpos.config import Config
from cbpos.core.models import Base, Role, Sale, SalePayment, User
from cbpos.core.services.schema_migration_service import SchemaMigrationService as Service


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "cbpos.db"
    uri = URL.create("sqlite", database=str(path))
    engine = create_engine(uri)
    Base.metadata.create_all(engine)
    engine.dispose()
    monkeypatch.setattr(Config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Config, "DB_URI", uri)
    return path


@pytest.mark.parametrize(
    "change,missing", [("DROP TABLE sales", "sales"), ("ALTER TABLE users DROP COLUMN pin_hash", "users.pin_hash")]
)
def test_incomplete_current_store_blocks_setup(store, change, missing, caplog):
    Service.stamp_head(Config.DB_URI)
    with closing(sqlite3.connect(store)) as db:
        db.execute(change)
    before = store.read_bytes()
    assert main.run_migrations() == "unknown_schema"
    assert missing in caplog.text and Service.head_revision() in caplog.text
    assert store.read_bytes() == before
    assert not (store.parent / "upgrade-backups").exists()


def test_wal_snapshot_preserved_on_restart(store):
    with closing(sqlite3.connect(store)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        engine = create_engine(Config.DB_URI)
        with Session(engine) as session:
            session.add(Role(id=1, name="Owner"))
            session.add(User(id=1, username="owner", role_id=1, pin_hash="test"))
            session.add(
                Sale(
                    id=30,
                    user_id=1,
                    document_number="S30",
                    payment_method="CASH",
                    total_amount=250,
                    payments=[SalePayment(payment_method="CASH", amount=250)],
                )
            )
            session.commit()
        engine.dispose()
        assert main.run_migrations() is None
    assert main.run_migrations() is None
    (snapshot,) = (store.parent / "upgrade-backups").glob("pre-upgrade-*.db")
    with closing(sqlite3.connect(snapshot)) as db:
        assert db.execute("SELECT amount FROM sale_payments").fetchall() == [(250,)]
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_backup_unavailable_blocks_stamp(store):
    (store.parent / "upgrade-backups").touch()
    before = store.read_bytes()
    assert main.run_migrations()
    assert store.read_bytes() == before


def test_writer_lock_refuses_upgrade(store):
    with closing(sqlite3.connect(store)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        assert main.run_migrations()
    assert Service.current_revision(Config.DB_URI) is None


@pytest.mark.parametrize("interrupt", [False, True])
def test_failed_stamp_rolls_back_and_recovery_survives_restart(store, monkeypatch, interrupt):
    stamp = command.stamp

    def fail(cfg, revision):
        stamp(cfg, revision)
        if interrupt:
            raise KeyboardInterrupt
        cfg.attributes["connection"].exec_driver_sql("DROP TABLE users")

    with monkeypatch.context() as patch:
        patch.setattr(command, "stamp", fail)
        if interrupt:
            with pytest.raises(KeyboardInterrupt):
                main.run_migrations()
        else:
            assert main.run_migrations()
    assert Service.current_revision(Config.DB_URI) is None
    assert main.run_migrations() == "upgrade_interrupted"
    with closing(sqlite3.connect(store)) as db:
        db.execute("CREATE TABLE failed_copy_only (id INTEGER)")
    Service.restore_upgrade_snapshot(store)
    assert main.run_migrations() is None
    (failed,) = (store.parent / "upgrade-backups").glob("failed-*.db")
    with closing(sqlite3.connect(failed)) as db:
        db.execute("SELECT * FROM failed_copy_only")


def test_disk_full_aborts_before_stamping(store, monkeypatch):
    import errno

    def disk_full(*args):
        raise OSError(errno.ENOSPC, "No space left on device")

    before = store.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(Service, "_digest", disk_full)
        assert main.run_migrations() == "migration_failed"
    assert store.read_bytes() == before
    assert main.run_migrations() is None


def test_corrupt_snapshot_cannot_replace_store_and_retry_is_explicit(store, monkeypatch):
    from cbpos.core.services.schema_migration_service import MigrationError

    with monkeypatch.context() as patch:
        patch.setattr(command, "stamp", lambda *args: None)
        assert main.run_migrations() == "stamp_failed"

    before = store.read_bytes()
    (snapshot,) = (store.parent / "upgrade-backups").glob("pre-upgrade-*.db")
    snapshot.write_bytes(b"truncated")
    with pytest.raises(MigrationError, match="integrity_failed"):
        Service.restore_upgrade_snapshot(store)
    assert store.read_bytes() == before
    assert main.run_migrations() == "upgrade_interrupted"
    assert main.run_migrations(retry=True) is None
    assert Service.current_revision(Config.DB_URI) == Service.head_revision()


def test_missing_interrupted_store_does_not_trigger_fresh_setup(store):
    Service.upgrade_marker(store).touch()
    store.unlink()
    assert main.run_migrations() == "upgrade_interrupted"
    assert main.run_migrations(retry=True) == "upgrade_interrupted"
    assert not store.exists()


def test_unverified_snapshot_is_discarded(store):
    with closing(sqlite3.connect(store)) as db:
        db.execute("INSERT INTO sale_payments (id,sale_id,payment_method,amount) VALUES (1,999,'CASH',250)")
        db.commit()
    before = store.read_bytes()
    assert main.run_migrations() == "integrity_failed"
    assert not list((store.parent / "upgrade-backups").glob("*.db"))
    assert store.read_bytes() == before


def test_cancelling_empty_setup_does_not_block_next_launch(tmp_path):
    path = tmp_path / "empty.db"
    path.touch()
    url = URL.create("sqlite", database=str(path))
    Service.migrate_to_head(url)
    Service.migrate_to_head(url)
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name!='alembic_version'"
        ).fetchall()
    assert not Service.upgrade_marker(path).exists()
