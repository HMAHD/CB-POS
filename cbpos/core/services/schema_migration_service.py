"""Database schema migration service (#837).

Provides engine-agnostic schema migration and version tracking via Alembic,
with evidence-based fingerprinting for legacy unversioned databases and safety
guards against corrupt or newer schemas.
"""

import hashlib
import logging
import os
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

from alembic.autogenerate import compare_metadata
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Connection, create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from alembic import command
from cbpos.config import Config
from cbpos.core.models import Base
from cbpos.core.services.legacy_schema import V122_COLUMNS

logger = logging.getLogger(__name__)


class MigrationError(Exception):
    """Raised when a schema migration cannot proceed safely."""

    def __init__(self, code: str, detail: Any = None):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _matches_v130_sqlite(conn: Connection) -> bool:
    """Match the full create_all DDL from v1.3.0, including constraints and indexes."""
    if conn.dialect.name != "sqlite":
        return False
    # Frozen from tests/fixtures/schema_v130.sql. Ignore an empty Alembic
    # table left by a failed stamp, SQLite internals and trailing line spaces.
    statements = conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL "
        "AND tbl_name != 'alembic_version' AND substr(name,1,7) != 'sqlite_' ORDER BY type, name"
    ).scalars()
    ddl = "\n".join(line.rstrip() for statement in statements for line in statement.splitlines())
    return (
        hashlib.sha256(ddl.encode()).hexdigest() == "06bcbf9a73dfe96a371646cedc434b9428b0cd2624d66f6b39a15a4104e691af"
    )


class SchemaMigrationService:
    """Manages database schema migrations and version checks."""

    # Head revision when v1.2.2 shipped (b41b19d9b69a_add_tax_id_to_customer.py).
    # v1.2.2 created tables with create_all() and no alembic_version table.
    V1_2_2_HEAD = "b41b19d9b69a"
    V1_3_0_HEAD = "b4d6fbce9cf4"

    @classmethod
    def _get_alembic_config(cls, db_uri: str | URL) -> AlembicConfig:
        alembic_cfg = AlembicConfig(str(Config.BASE_DIR / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(Config.BASE_DIR / "alembic").replace("%", "%%"))
        uri = db_uri.render_as_string(hide_password=False) if isinstance(db_uri, URL) else db_uri
        alembic_cfg.set_main_option("sqlalchemy.url", uri.replace("%", "%%"))
        alembic_cfg.attributes["configure_logger"] = False
        return alembic_cfg

    @classmethod
    def known_revisions(cls, db_uri: str | URL | None = None) -> set[str]:
        """Return the set of all Alembic revision identifiers known to this codebase."""
        cfg = cls._get_alembic_config(db_uri or Config.DB_URI)
        script = ScriptDirectory.from_config(cfg)
        return {rev.revision for rev in script.walk_revisions()}

    @classmethod
    def head_revision(cls, db_uri: str | URL | None = None) -> str | None:
        """Return the current head revision identifier in the migration scripts."""
        cfg = cls._get_alembic_config(db_uri or Config.DB_URI)
        script = ScriptDirectory.from_config(cfg)
        return script.get_current_head()

    @classmethod
    def current_revision(cls, db_uri: str | URL) -> str | None:
        """Return the database's current stamped Alembic revision, or None if unversioned."""
        engine = create_engine(db_uri)
        try:
            inspector = inspect(engine)
            if "alembic_version" not in inspector.get_table_names():
                return None
            with engine.connect() as conn:
                context = MigrationContext.configure(conn)
                heads = context.get_current_heads()
                return heads[0] if heads else None
        finally:
            engine.dispose()

    @staticmethod
    def _check_layout(conn: Connection, revision: str | None) -> None:
        inspector = inspect(conn)
        tables = set(inspector.get_table_names())
        missing = set(Base.metadata.tables) - tables
        for name in tables.intersection(Base.metadata.tables):
            columns = {column["name"] for column in inspector.get_columns(name)}
            missing.update(f"{name}.{col}" for col in set(Base.metadata.tables[name].columns.keys()) - columns)
        if missing:
            logger.error("Revision %s is missing required objects: %s", revision, sorted(missing))
            raise MigrationError("unknown_schema")

    @classmethod
    def _classify(cls, conn: Connection, cfg: AlembicConfig) -> tuple[str | None, str | None]:
        """Return the stamped revision and any required baseline stamp."""
        inspector = inspect(conn)
        tables = set(inspector.get_table_names()) - {"alembic_version", "sqlite_sequence"}
        revisions = MigrationContext.configure(conn).get_current_heads()
        if revisions:
            known = {r.revision for r in ScriptDirectory.from_config(cfg).walk_revisions()}
            for rev in revisions:
                if rev not in known:
                    logger.error("Unrecognized database revision %.32r", rev)
                    raise MigrationError("newer_version", rev)
            if len(revisions) != 1:
                raise MigrationError("unknown_schema")
            return revisions[0], None
        if not tables:
            return None, "head"
        if tables == V122_COLUMNS.keys() and all(
            {column["name"] for column in inspector.get_columns(table)} == set(columns)
            for table, columns in V122_COLUMNS.items()
        ):
            return None, cls.V1_2_2_HEAD
        if _matches_v130_sqlite(conn):
            return None, cls.V1_3_0_HEAD
        if compare_metadata(MigrationContext.configure(conn), Base.metadata):
            logger.error("Unrecognized unstamped database layout")
            raise MigrationError("unknown_schema")
        return None, "head"

    @staticmethod
    def upgrade_marker(path: Path) -> Path:
        """Persist recovery state beside the store until verification succeeds."""
        return path.with_name(path.name + ".upgrading")

    @staticmethod
    def _verify_sqlite(db: sqlite3.Connection) -> None:
        if (
            db.execute("PRAGMA integrity_check").fetchone() != ("ok",)
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise MigrationError("integrity_failed")

    @classmethod
    def _snapshot(cls, db: sqlite3.Connection, path: Path, prefix: str) -> Path:
        folder = path.parent / "upgrade-backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        snapshot = folder / f"{prefix}-{uuid4().hex}.db"
        snapshot.touch(mode=0o600, exist_ok=False)
        try:
            with closing(sqlite3.connect(snapshot)) as target:
                db.backup(target)
                target.execute("PRAGMA journal_mode=DELETE")
                if prefix == "pre-upgrade":
                    cls._verify_sqlite(target)
        except BaseException:
            snapshot.unlink(missing_ok=True)
            raise
        return snapshot

    @staticmethod
    def _digest(path: Path) -> str:
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()

    @classmethod
    def restore_upgrade_snapshot(cls, path: Path) -> None:
        """Restore a confirmed snapshot through SQLite so journals stay consistent."""
        marker = cls.upgrade_marker(path)
        name, checksum = marker.read_text(encoding="ascii").splitlines()
        snapshot = path.parent / "upgrade-backups" / name
        if not re.fullmatch(r"pre-upgrade-[0-9a-f]{32}\.db", name) or cls._digest(snapshot) != checksum:
            raise MigrationError("integrity_failed")
        with closing(sqlite3.connect(snapshot.as_uri() + "?immutable=1", uri=True)) as source:
            cls._verify_sqlite(source)
            with closing(sqlite3.connect(path, timeout=0)) as live:
                # Exclusive locking mode keeps the lock even after COMMIT.
                live.execute("PRAGMA locking_mode=EXCLUSIVE")
                live.execute("BEGIN EXCLUSIVE")
                live.commit()
                cls._snapshot(live, path, "failed")
                source.backup(live)
                cls._verify_sqlite(live)
        marker.unlink()

    @classmethod
    def migrate_to_head(
        cls,
        db_uri: str | URL,
        status: Callable[[str], None] | None = None,
        *,
        retry: bool = False,
    ) -> None:
        """Classify before writing, then upgrade SQLite in one checked transaction."""
        cfg = cls._get_alembic_config(db_uri)
        engine = create_engine(db_uri)
        try:
            sqlite = engine.dialect.name == "sqlite"
            path = Path(engine.url.database) if sqlite and engine.url.database not in (None, "", ":memory:") else None
            marker = cls.upgrade_marker(path) if path else None
            interrupted = marker and marker.exists()
            if interrupted and (not retry or not path or not path.exists()):
                raise MigrationError("upgrade_interrupted")
            head = ScriptDirectory.from_config(cfg).get_current_head()
            with engine.connect() as conn:
                if sqlite:
                    conn.exec_driver_sql("PRAGMA busy_timeout=0")
                    version = conn.exec_driver_sql("PRAGMA data_version").scalar()
                current, baseline = cls._classify(conn, cfg)
                empty = not (set(inspect(conn).get_table_names()) - {"alembic_version", "sqlite_sequence"})
                # Cancelling first-run setup can leave only the current version stamp.
                # Setup accepts that state, but never bypass checks for a partial store.
                if sqlite and empty and current == head and not interrupted:
                    return
                if current == head:
                    if sqlite:
                        cls._check_layout(conn, head)
                        if interrupted and marker:
                            cls._verify_sqlite(conn.connection.driver_connection)
                            marker.unlink()
                    return
                if sqlite:
                    db = conn.connection.driver_connection
                    if empty and (interrupted or current):
                        raise MigrationError("unknown_schema")
                    if path and marker and not empty:
                        snapshot = cls._snapshot(db, path, "pre-upgrade")
                        digest = cls._digest(snapshot)
                    conn.exec_driver_sql("BEGIN EXCLUSIVE")
                    # A writer may have committed while we copied the WAL snapshot.
                    if version != conn.exec_driver_sql("PRAGMA data_version").scalar():
                        raise MigrationError("database_changed")
                    if path and marker and not empty:
                        with marker.open("w" if interrupted else "x", encoding="ascii") as file:
                            file.write(f"{snapshot.name}\n{digest}\n")
                            file.flush()
                            os.fsync(file.fileno())
                    cfg.attributes["connection"] = conn
                else:
                    # Release PostgreSQL inspection locks before Alembic opens its own connection.
                    conn.rollback()
                if baseline:
                    command.stamp(cfg, baseline)
                if baseline != "head":
                    if status:
                        status("startup.updating_data")
                    command.upgrade(cfg, "head")
                if sqlite:
                    if MigrationContext.configure(conn).get_current_heads() != (head,):
                        raise MigrationError("stamp_failed")
                    if not empty:
                        cls._check_layout(conn, head)
                        cls._verify_sqlite(db)
                    conn.commit()
                    if marker and not empty:
                        marker.unlink()
                logger.info("Schema upgraded from %s to %s", current or baseline, head)
        except MigrationError:
            raise
        except Exception as e:
            logger.error("Auto-migration failed (%s)", type(e).__name__)
            raise MigrationError("migration_failed") from e
        finally:
            engine.dispose()

    @classmethod
    def stamp_head(cls, db_uri: str | URL) -> None:
        """Stamp the database at db_uri with the latest Alembic head revision."""
        alembic_cfg = cls._get_alembic_config(db_uri)
        command.stamp(alembic_cfg, "head")
        if cls.current_revision(db_uri) != cls.head_revision(db_uri):
            raise MigrationError("stamp_failed")
        logger.info("Database stamped at head revision.")

    @classmethod
    def pending(cls, db_uri: str | URL) -> bool:
        """Return True if the database at db_uri requires a schema migration."""
        cur = cls.current_revision(db_uri)
        head = cls.head_revision(db_uri)
        if cur is None:
            engine = create_engine(db_uri)
            try:
                tables = inspect(engine).get_table_names()
                business_tables = set(tables) - {"alembic_version", "sqlite_sequence"}
                return bool(business_tables)
            finally:
                engine.dispose()
        return cur != head

    @classmethod
    def upgrade_with_lock(
        cls,
        db_uri: str | URL,
        user_id: int | None = None,
        status: Callable[[str], None] | None = None,
    ) -> None:
        """Run schema migration to head holding an advisory lock on PostgreSQL (#799).

        On PostgreSQL: acquires session-level pg_advisory_lock(727001) on a dedicated connection,
        runs migrate_to_head, releases the lock, and logs to AuditLog.
        On SQLite: runs migrate_to_head directly and logs to AuditLog.
        """
        engine = create_engine(db_uri)
        is_pg = engine.dialect.name == "postgresql"

        from_rev = cls.current_revision(db_uri)
        head_rev = cls.head_revision(db_uri)

        if is_pg and from_rev == head_rev and from_rev is not None:
            logger.info("Database is already at head revision %s.", head_rev)
            engine.dispose()
            return

        if is_pg:
            lock_conn = engine.connect()
            try:
                logger.info("Acquiring PostgreSQL advisory lock 727001...")
                lock_conn.execute(text("SELECT pg_advisory_lock(727001)"))
                logger.info("Advisory lock 727001 acquired. Checking current revision under lock...")

                cur_under_lock = cls.current_revision(db_uri)
                if cur_under_lock == head_rev and cur_under_lock is not None:
                    logger.info("Database was already upgraded by another process to %s.", head_rev)
                    return

                cls.migrate_to_head(db_uri, status=status)
                to_rev = cls.current_revision(db_uri)
                cls._record_upgrade_audit(db_uri, cur_under_lock, to_rev, user_id=user_id)
            finally:
                try:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(727001)"))
                    logger.info("Released PostgreSQL advisory lock 727001.")
                except Exception as e:
                    logger.warning("Error releasing pg_advisory_lock 727001: %s", e)
                lock_conn.close()
                engine.dispose()
        else:
            try:
                cls.migrate_to_head(db_uri, status=status)
                to_rev = cls.current_revision(db_uri)
                cls._record_upgrade_audit(db_uri, from_rev, to_rev, user_id=user_id)
            finally:
                engine.dispose()

    @classmethod
    def _record_upgrade_audit(
        cls,
        db_uri: str | URL,
        from_rev: str | None,
        to_rev: str | None,
        user_id: int | None = None,
    ) -> None:
        """Record an AuditLog entry for a schema upgrade."""
        if from_rev == to_rev:
            return
        try:
            from cbpos.core.models import AuditLog
            from cbpos.core.services.config_service import ConfigService

            engine = create_engine(db_uri)
            SessionMaker = sessionmaker(bind=engine)
            with SessionMaker() as session:
                log = AuditLog(
                    user_id=user_id,
                    action="SCHEMA_UPGRADE",
                    event_type="SCHEMA",
                    terminal_id=ConfigService.get("terminal_id") or "TERM-01",
                    details=f"Upgraded schema from {from_rev} to {to_rev}",
                )
                session.add(log)
                session.commit()
            engine.dispose()
            logger.info("Recorded SCHEMA_UPGRADE audit log from %s to %s.", from_rev, to_rev)
        except Exception as e:
            logger.warning("Could not record SCHEMA_UPGRADE audit log: %s", e)

    @classmethod
    def get_schema_owner_host(cls, db_uri: str | URL) -> str | None:
        """Query shop_meta for the designated schema owner hostname."""
        try:
            from cbpos.core.models import ShopMeta

            engine = create_engine(db_uri)
            inspector = inspect(engine)
            if "shop_meta" not in inspector.get_table_names():
                engine.dispose()
                return None
            SessionMaker = sessionmaker(bind=engine)
            with SessionMaker() as session:
                meta = session.get(ShopMeta, "schema_owner_host")
                host = meta.value if meta else None
            engine.dispose()
            return host
        except Exception as e:
            logger.warning("Could not query schema_owner_host: %s", e)
            return None

    @classmethod
    def set_schema_owner_host(cls, db_uri: str | URL, host: str) -> None:
        """Persist the designated schema owner hostname to shop_meta."""
        try:
            from cbpos.core.models import ShopMeta

            engine = create_engine(db_uri)
            inspector = inspect(engine)
            if "shop_meta" not in inspector.get_table_names():
                from cbpos.core.models import Base

                Base.metadata.create_all(engine)
            SessionMaker = sessionmaker(bind=engine)
            with SessionMaker() as session:
                meta = session.get(ShopMeta, "schema_owner_host")
                if meta:
                    meta.value = host
                else:
                    meta = ShopMeta(key="schema_owner_host", value=host)
                    session.add(meta)
                session.commit()
            engine.dispose()
            logger.info("Updated schema_owner_host to '%s' in shop_meta.", host)
        except Exception as e:
            logger.error("Could not set schema_owner_host: %s", e)
            raise

    @classmethod
    def test_network_connection(
        cls,
        *,
        host: str,
        port: int,
        dbname: str,
        user: str,
        password: str,
    ) -> tuple[bool, str]:
        """Test connectivity to a target PostgreSQL server via Database adapter."""
        from cbpos.core.database import Database

        return Database.test_connection(
            mode="network",
            host=host,
            port=port,
            dbname=dbname,
            user=user,
            password=password,
        )

    @classmethod
    def inspect_schema_state(cls, db_uri: str | URL) -> str:
        """Return target PostgreSQL schema state: 'empty', 'ok', 'behind', or 'newer'."""
        rev = cls.current_revision(db_uri)
        head = cls.head_revision(db_uri)
        known = cls.known_revisions(db_uri)

        if rev is None:
            eng = create_engine(db_uri)
            try:
                tables = set(inspect(eng).get_table_names()) - {"alembic_version", "sqlite_sequence"}
            finally:
                eng.dispose()
            if not tables:
                return "empty"

        if rev == head:
            return "ok"
        if rev in known and rev != head:
            return "behind"
        return "newer"

    @classmethod
    def initialize_empty_network_database(cls, db_uri: str | URL, owner_host: str) -> None:
        """Create baseline schema, stamp Alembic head, and record Main PC hostname."""
        from cbpos.core.services.database_setup_service import DatabaseSetupService

        eng = create_engine(db_uri)
        try:
            Base.metadata.create_all(eng)
        finally:
            eng.dispose()
        DatabaseSetupService.stamp_alembic_head(db_uri)
        cls.set_schema_owner_host(db_uri, owner_host)

    @classmethod
    def upgrade_and_set_owner_host(
        cls,
        db_uri: str | URL,
        owner_host: str,
        user_id: int | None = None,
    ) -> None:
        """Upgrade schema under PostgreSQL advisory lock and record Main PC hostname."""
        cls.upgrade_with_lock(db_uri, user_id=user_id)
        cls.set_schema_owner_host(db_uri, owner_host)
