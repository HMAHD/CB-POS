"""Tests for first-run database setup safety (#833, #791).

Ensures that DatabaseSetupService:
1. Never treats DB errors, missing columns, or locked DBs as "needs setup".
2. Refuses to load demo data over a populated database.
3. Checks the actual active engine in network mode, not the local SQLite file.
"""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from cbpos.core.database import Database
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.database_setup_service import (
    DatabaseNotEmptyError,
    DatabaseSetupService,
    DatabaseUnavailableError,
    SetupState,
)


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Provide a throwaway SQLite database and isolate Config.DATA_DIR and Database singleton."""
    db_file = tmp_path / "cbpos.db"
    test_engine = create_engine(f"sqlite:///{db_file}")

    mock_db = MagicMock(spec=Database)
    mock_db.engine = test_engine

    # Isolate Database singleton and Config.DATA_DIR
    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: mock_db)
    monkeypatch.setattr("cbpos.core.database.Database", lambda: mock_db)
    monkeypatch.setattr("cbpos.config.Config.DATA_DIR", tmp_path)
    monkeypatch.setattr("cbpos.config.Config.DB_URI", f"sqlite:///{db_file}")

    return db_file, test_engine, mock_db


def test_issue_833_populated_db_with_missing_column_is_not_setup(isolated_db):
    _, engine, _ = isolated_db
    # Create users table missing the locked_until column that ORM User expects
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, pin_hash TEXT)"))
        conn.execute(text("INSERT INTO users (id, username, pin_hash) VALUES (1, 'admin', 'hash')"))

    # check_setup_state() must return READY because users exist, despite missing ORM column
    state = DatabaseSetupService.check_setup_state()
    assert state == SetupState.READY
    # needs_setup() wrapper must be False
    assert DatabaseSetupService.needs_setup() is False


def test_issue_833_query_error_raises_not_setup(isolated_db):
    _, engine, _ = isolated_db
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)"))

    # Simulate locked database / operational error during count
    def _failing_connect(*args, **kwargs):
        raise OperationalError("database is locked", {}, Exception("locked"))

    with patch.object(engine, "connect", side_effect=_failing_connect):
        with pytest.raises(DatabaseUnavailableError):
            DatabaseSetupService.check_setup_state()


def test_issue_833_demo_load_refuses_populated_db(isolated_db):
    _, engine, _ = isolated_db
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)"))
        conn.execute(text("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT)"))
        conn.execute(text("INSERT INTO customers (id, name) VALUES (1, 'REAL SHOP CUSTOMER')"))

    with pytest.raises(DatabaseNotEmptyError):
        DatabaseSetupService.create_demo_database()

    # Verify real customer data was NOT wiped by drop_all
    with engine.connect() as conn:
        customer = conn.execute(text("SELECT name FROM customers WHERE id = 1")).scalar()
        assert customer == "REAL SHOP CUSTOMER"


def test_issue_833_network_mode_does_not_use_local_file(tmp_path, monkeypatch):
    # In network mode, local cbpos.db does NOT exist
    local_db_file = tmp_path / "cbpos.db"
    assert not local_db_file.exists()

    remote_engine = create_engine(f"sqlite:///{tmp_path / 'remote.db'}")
    with remote_engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)"))
        conn.execute(text("INSERT INTO users (id, username) VALUES (1, 'admin')"))

    mock_db = MagicMock(spec=Database)
    mock_db.engine = remote_engine

    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: mock_db)
    monkeypatch.setattr("cbpos.config.Config.DATA_DIR", tmp_path)
    monkeypatch.setattr(ConfigService, "get", lambda key, *_: "network" if key == "db_mode" else None)

    state = DatabaseSetupService.check_setup_state()
    assert state == SetupState.READY
    assert DatabaseSetupService.needs_setup() is False


def test_issue_833_empty_file_and_missing_file_need_setup(tmp_path, monkeypatch):
    # Case 1: Missing file
    missing_file = tmp_path / "nonexistent.db"
    engine_missing = create_engine(f"sqlite:///{missing_file}")
    mock_db_missing = MagicMock(spec=Database)
    mock_db_missing.engine = engine_missing

    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: mock_db_missing)
    monkeypatch.setattr("cbpos.config.Config.DATA_DIR", tmp_path)
    monkeypatch.setattr(ConfigService, "get", lambda key, *_: "standalone")

    assert DatabaseSetupService.check_setup_state() == SetupState.NEEDS_SETUP
    assert DatabaseSetupService.needs_setup() is True

    # Case 2: 0-byte file
    empty_file = tmp_path / "empty.db"
    empty_file.touch()
    assert empty_file.stat().st_size == 0
    engine_empty = create_engine(f"sqlite:///{empty_file}")
    mock_db_empty = MagicMock(spec=Database)
    mock_db_empty.engine = engine_empty
    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: mock_db_empty)

    assert DatabaseSetupService.check_setup_state() == SetupState.NEEDS_SETUP
    assert DatabaseSetupService.needs_setup() is True


def test_issue_791_empty_db_uses_given_admin_pin(tmp_path, monkeypatch):
    """create_empty_database applies the provided admin_pin rather than fallback 1234."""
    db_file = tmp_path / "empty_test.db"
    real_engine = create_engine(f"sqlite:///{db_file}")

    class RealDB:
        engine = real_engine

        @contextmanager
        def get_session(self):
            session = Session(bind=real_engine)
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

    mock_db = RealDB()
    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: mock_db)
    monkeypatch.setattr("cbpos.core.services.auth_service.Database", lambda: mock_db)
    monkeypatch.setattr("cbpos.config.Config.DATA_DIR", tmp_path)
    monkeypatch.setattr(DatabaseSetupService, "stamp_alembic_head", lambda: None)

    DatabaseSetupService.create_empty_database(admin_pin="482913")
    assert AuthService.verify_pin("482913") is not None
    assert AuthService.verify_pin("482913").username == "admin"
    assert AuthService.verify_pin("1234") is None


def test_issue_791_demo_db_uses_given_admin_pin(tmp_path, monkeypatch):
    """create_demo_database applies the provided admin_pin to the seeded admin user."""
    db_file = tmp_path / "demo_test.db"
    real_engine = create_engine(f"sqlite:///{db_file}")

    class RealDB:
        engine = real_engine

        @contextmanager
        def get_session(self):
            session = Session(bind=real_engine)
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

    mock_db = RealDB()
    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: mock_db)
    monkeypatch.setattr("cbpos.core.services.auth_service.Database", lambda: mock_db)
    monkeypatch.setattr("scripts.seed.Database", lambda: mock_db)
    monkeypatch.setattr("cbpos.config.Config.DATA_DIR", tmp_path)
    monkeypatch.setattr(DatabaseSetupService, "stamp_alembic_head", lambda: None)

    DatabaseSetupService.create_demo_database(admin_pin="482913")
    assert AuthService.verify_pin("482913") is not None
    assert AuthService.verify_pin("482913").username == "admin"
    assert AuthService.verify_pin("1234") is None


def _make_real_sqlite_db(db_file):
    """Build a Database-like wrapper matching real standalone settings (FKs ON, autoflush=False)."""
    from sqlalchemy import event
    from sqlalchemy.orm import sessionmaker

    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _set_pragmas(dbapi_conn, _conn_record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    session_local = sessionmaker(bind=eng, autocommit=False, autoflush=False, expire_on_commit=False)

    class RealStandaloneDB:
        engine = eng

        @contextmanager
        def get_session(self):
            sess = session_local()
            try:
                yield sess
                sess.commit()
            except Exception:
                sess.rollback()
                raise
            finally:
                sess.close()

    return eng, RealStandaloneDB()


def test_u0_shell_002_create_demo_database_fresh_succeeds(tmp_path, monkeypatch):
    """Fresh demo database creation succeeds with autoflush=False and SQLite FKs ON (U0-SHELL-002)."""
    from cbpos.core.models import FeatureFlag, Product, ProductBatch, User, Warranty, WarrantyClaim

    db_file = tmp_path / "demo_fresh.db"
    eng, real_db = _make_real_sqlite_db(db_file)
    try:
        monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: real_db)
        monkeypatch.setattr("cbpos.core.services.auth_service.Database", lambda: real_db)
        monkeypatch.setattr("scripts.seed.Database", lambda: real_db)
        monkeypatch.setattr("cbpos.config.Config.DATA_DIR", tmp_path)
        monkeypatch.setattr(DatabaseSetupService, "stamp_alembic_head", lambda: None)

        DatabaseSetupService.create_demo_database(admin_pin="9999")

        assert AuthService.verify_pin("9999") is not None
        assert AuthService.verify_pin("9999").username == "admin"
        with real_db.get_session() as sess:
            assert sess.query(User).count() >= 3
            assert sess.query(FeatureFlag).count() > 0
            assert sess.query(Product).count() > 0
            assert sess.query(Warranty).count() > 0
            assert sess.query(WarrantyClaim).count() > 0
            assert sess.query(ProductBatch).count() >= 0
    finally:
        eng.dispose()


def test_u0_shell_002_seed_data_repeat_reset_succeeds(tmp_path, monkeypatch):
    """Repeat seed_data() reset drops and recreates schema cleanly with SQLite PRAGMA foreign_keys=ON (U0-SHELL-002)."""
    from cbpos.core.models import FeatureFlag, User, Warranty, WarrantyClaim
    from scripts.seed import seed_data

    db_file = tmp_path / "demo_repeat.db"
    eng, real_db = _make_real_sqlite_db(db_file)
    try:
        monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: real_db)
        monkeypatch.setattr("cbpos.core.services.auth_service.Database", lambda: real_db)
        monkeypatch.setattr("scripts.seed.Database", lambda: real_db)
        monkeypatch.setattr("cbpos.config.Config.DATA_DIR", tmp_path)
        monkeypatch.setattr(DatabaseSetupService, "stamp_alembic_head", lambda: None)

        seed_data()
        with real_db.get_session() as sess:
            first_users = sess.query(User).count()
            first_flags = sess.query(FeatureFlag).count()
            first_warranties = sess.query(Warranty).count()
            first_claims = sess.query(WarrantyClaim).count()
        assert first_warranties > 0 and first_claims > 0

        # Repeat reset must not fail on DROP TABLE warranties with FOREIGN KEY constraint failed
        seed_data()
        with real_db.get_session() as sess:
            assert sess.query(User).count() == first_users
            assert sess.query(FeatureFlag).count() == first_flags
            assert sess.query(Warranty).count() == first_warranties
            assert sess.query(WarrantyClaim).count() == first_claims
            fk_state = sess.execute(text("PRAGMA foreign_keys")).scalar()
            assert fk_state == 1
    finally:
        eng.dispose()


@pytest.mark.parametrize("mode", ["empty", "demo"])
def test_setup_revision_and_restart(mode, tmp_path, monkeypatch):
    from cbpos.core.services.schema_migration_service import SchemaMigrationService as migrations

    engine, db = _make_real_sqlite_db(tmp_path / "සියයට 90% CB POS.db")
    monkeypatch.setattr("cbpos.core.services.database_setup_service.Database", lambda: db)
    monkeypatch.setattr("scripts.seed.Database", lambda: db)
    monkeypatch.setattr("cbpos.core.services.auth_service.Database", lambda: db)
    getattr(DatabaseSetupService, f"create_{mode}_database")(admin_pin="482913")
    uri = str(engine.url)
    engine.dispose()
    assert migrations.current_revision(uri) == migrations.head_revision(uri)
    migrations.migrate_to_head(uri)
    assert AuthService.verify_pin("482913").username == "admin"
    assert not DatabaseSetupService.needs_setup()
    engine.dispose()
