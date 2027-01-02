"""
Data Migration Service for CB-POS
Handles one-click migration from SQLite (Standalone) to PostgreSQL (Network).
"""

import logging
import re
from decimal import Decimal
from typing import Any

from sqlalchemy import URL, Connection, Integer, Table, create_engine, event, inspect, select, text

import cbpos.core.models  # noqa: F401 - ensure all tables are registered on Base.metadata
from cbpos.core.database import Base
from cbpos.core.services.schema_migration_service import SchemaMigrationService

# Setup logger for this module
logger = logging.getLogger(__name__)

# Metadata/internal tables managed outside row copying
_INTERNAL_TABLES = frozenset({"alembic_version", "sqlite_sequence"})

# Authoritative (table_name, column_name) balances reconciled with exact Decimal equality
_BALANCE_CHECKS: tuple[tuple[str, str], ...] = (
    ("customers", "current_debt"),
    ("customers", "loyalty_points"),
    ("customer_ledger", "amount"),
    ("loyalty_ledger", "points"),
    ("suppliers", "current_payable"),
    ("supplier_ledger", "amount"),
    ("products", "stock_qty"),
    ("stock_movements", "qty_change"),
    ("product_batches", "qty_on_hand"),
    ("sales", "total_amount"),
    ("purchases", "total_cost"),
    ("sale_payments", "amount"),
    ("customer_payments", "amount"),
    ("supplier_payments", "amount"),
)

# Conservative batch size to stay well below SQLite's bind-parameter limit on wide tables
_COPY_BATCH_SIZE = 200


class MigrationService:
    """
    Service to migrate data from SQLite to PostgreSQL.
    Preserves all physical tables, association rows, ledgers, IDs, and relationships.
    """

    # Regex to validate SQL identifiers (table/column names) - alphanumeric + underscore only
    _VALID_IDENTIFIER = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

    @staticmethod
    def _safe_identifier(name: str) -> str:
        """Validate and quote a SQL identifier to prevent injection."""
        if not MigrationService._VALID_IDENTIFIER.match(name):
            raise ValueError(f"Invalid SQL identifier: {name!r}")
        return f'"{name}"'

    @staticmethod
    def get_migration_tables() -> list[Table]:
        """Return all physical SQLAlchemy tables in foreign-key-safe dependency order."""
        return list(Base.metadata.sorted_tables)

    @staticmethod
    def _self_referential_fk_columns(table: Table) -> list[str]:
        """Return column names in ``table`` that reference ``table`` itself."""
        cols: list[str] = []
        for col in table.columns:
            if any(fk.column.table.name == table.name for fk in col.foreign_keys):
                if not col.nullable:
                    raise ValueError(
                        f"Non-nullable self-referential FK {table.name}.{col.name} is not supported for two-pass copy"
                    )
                cols.append(col.name)
        return cols

    @staticmethod
    def _serial_pk_column(table: Table):
        """Return the single non-FK integer PK column for a table, if it has one.

        Includes base tables such as ``documents`` and excludes joined-table
        inheritance child tables (``sales``, ``purchases``, etc.), association
        tables, and string-PK tables.
        """
        pk_cols = list(table.primary_key.columns)
        if len(pk_cols) != 1:
            return None
        pk_col = pk_cols[0]
        if not isinstance(pk_col.type, Integer) or pk_col.foreign_keys:
            return None
        return pk_col

    @staticmethod
    def _sum_column_decimal(conn: Connection, table_name: str, column_name: str) -> Decimal:
        """Sum a numeric/integer column using exact Decimal arithmetic (never float)."""
        safe_table = MigrationService._safe_identifier(table_name)
        safe_col = MigrationService._safe_identifier(column_name)
        total = Decimal("0")
        result = conn.execution_options(stream_results=True).execute(text(f"SELECT {safe_col} FROM {safe_table}"))
        for (val,) in result:
            if val is not None:
                total += Decimal(str(val))
        return total

    @staticmethod
    def _copy_table(
        src_conn: Connection,
        tgt_conn: Connection,
        table: Table,
    ) -> int:
        """Copy all rows from ``table`` in ``src_conn`` to ``tgt_conn``.

        Self-referential nullable FK columns are copied in two passes (insert with
        NULL, then UPDATE) so arbitrary row ordering and cycles succeed under strict
        foreign-key enforcement.
        """
        self_fk_cols = MigrationService._self_referential_fk_columns(table)
        pk_col_names = [c.name for c in table.primary_key.columns]
        deferred_updates: list[tuple[dict[str, Any], dict[str, Any]]] = []
        batch: list[dict[str, Any]] = []
        record_count = 0

        result = src_conn.execute(select(table))
        for row in result.mappings():
            row_dict = dict(row)
            if self_fk_cols:
                updates = {col: row_dict[col] for col in self_fk_cols if row_dict.get(col) is not None}
                if updates:
                    pk_dict = {k: row_dict[k] for k in pk_col_names}
                    deferred_updates.append((pk_dict, updates))
                    for col in updates:
                        row_dict[col] = None
            batch.append(row_dict)
            if len(batch) >= _COPY_BATCH_SIZE:
                tgt_conn.execute(table.insert(), batch)
                record_count += len(batch)
                batch.clear()

        if batch:
            tgt_conn.execute(table.insert(), batch)
            record_count += len(batch)

        for pk_dict, updates in deferred_updates:
            stmt = table.update().where(*(table.c[k] == v for k, v in pk_dict.items())).values(**updates)
            tgt_conn.execute(stmt)

        return record_count

    @staticmethod
    def _reconcile_migration(
        src_conn: Connection,
        tgt_conn: Connection,
        tables: list[Table],
    ) -> None:
        """Verify row counts, key Decimal balances, and SQLite foreign keys match."""
        mismatches: list[str] = []

        for table in tables:
            safe_table = MigrationService._safe_identifier(table.name)
            src_count = src_conn.execute(text(f"SELECT COUNT(*) FROM {safe_table}")).scalar() or 0
            tgt_count = tgt_conn.execute(text(f"SELECT COUNT(*) FROM {safe_table}")).scalar() or 0
            if src_count != tgt_count:
                mismatches.append(f"Row count mismatch for '{table.name}': source={src_count}, target={tgt_count}")

        table_map = {t.name: t for t in tables}
        for table_name, col_name in _BALANCE_CHECKS:
            table = table_map.get(table_name)
            if table is None or col_name not in table.c:
                continue
            src_sum = MigrationService._sum_column_decimal(src_conn, table_name, col_name)
            tgt_sum = MigrationService._sum_column_decimal(tgt_conn, table_name, col_name)
            if src_sum != tgt_sum:
                mismatches.append(f"Balance mismatch for '{table_name}.{col_name}': source={src_sum}, target={tgt_sum}")

        if tgt_conn.dialect.name == "sqlite":
            fk_violations = tgt_conn.execute(text("PRAGMA foreign_key_check")).fetchall()
            if fk_violations:
                mismatches.append(f"Foreign key violations in target SQLite DB: {fk_violations[:5]}")

        if mismatches:
            raise RuntimeError("Migration reconciliation failed: " + "; ".join(mismatches))

    @staticmethod
    def _reset_sequences(
        src_conn: Connection,
        tgt_conn: Connection,
        tables: list[Table],
    ) -> int:
        """Reset and validate PostgreSQL serial sequences or SQLite ``sqlite_sequence`` rows."""
        reset_count = 0
        dialect = tgt_conn.dialect.name

        if dialect == "postgresql":
            for table in tables:
                pk_col = MigrationService._serial_pk_column(table)
                if pk_col is None:
                    continue
                seq_name = tgt_conn.execute(
                    text("SELECT pg_get_serial_sequence(:tbl, :pk)"),
                    {"tbl": table.name, "pk": pk_col.name},
                ).scalar()
                if not seq_name:
                    continue
                safe_table = MigrationService._safe_identifier(table.name)
                safe_pk = MigrationService._safe_identifier(pk_col.name)
                max_id = int(tgt_conn.execute(text(f"SELECT MAX({safe_pk}) FROM {safe_table}")).scalar() or 0)
                next_id = max_id + 1
                actual = tgt_conn.execute(
                    text("SELECT setval(:seq, :val, false)"),
                    {"seq": seq_name, "val": next_id},
                ).scalar()
                if actual is None or int(actual) <= max_id:
                    raise RuntimeError(
                        f"Sequence validation failed for '{table.name}' ({seq_name}): expected > {max_id}, got {actual}"
                    )
                reset_count += 1
            return reset_count

        if dialect == "sqlite":
            has_tgt_seq = (
                tgt_conn.execute(
                    text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'")
                ).scalar()
                is not None
            )
            if not has_tgt_seq:
                return 0

            src_seqs: dict[str, int] = {}
            has_src_seq = (
                src_conn.execute(
                    text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'")
                ).scalar()
                is not None
            )
            if has_src_seq:
                for name, seq in src_conn.execute(text("SELECT name, seq FROM sqlite_sequence")).fetchall():
                    src_seqs[name] = int(seq or 0)

            tgt_seqs: dict[str, int] = {}
            for name, seq in tgt_conn.execute(text("SELECT name, seq FROM sqlite_sequence")).fetchall():
                tgt_seqs[name] = int(seq or 0)

            for table in tables:
                pk_col = MigrationService._serial_pk_column(table)
                if pk_col is None:
                    continue
                safe_table = MigrationService._safe_identifier(table.name)
                safe_pk = MigrationService._safe_identifier(pk_col.name)
                max_id = int(tgt_conn.execute(text(f"SELECT MAX({safe_pk}) FROM {safe_table}")).scalar() or 0)
                desired_seq = max(max_id, src_seqs.get(table.name, 0), tgt_seqs.get(table.name, 0))

                if table.name in tgt_seqs:
                    tgt_conn.execute(
                        text("UPDATE sqlite_sequence SET seq = :val WHERE name = :tbl"),
                        {"val": desired_seq, "tbl": table.name},
                    )
                    verified = int(
                        tgt_conn.execute(
                            text("SELECT seq FROM sqlite_sequence WHERE name = :tbl"),
                            {"tbl": table.name},
                        ).scalar()
                        or 0
                    )
                    if verified < max_id:
                        raise RuntimeError(
                            f"SQLite sequence validation failed for '{table.name}': seq={verified} < max_id={max_id}"
                        )
                    reset_count += 1
                elif desired_seq > 0:
                    ddl = tgt_conn.execute(
                        text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :tbl"),
                        {"tbl": table.name},
                    ).scalar()
                    if ddl and "AUTOINCREMENT" in ddl.upper():
                        tgt_conn.execute(
                            text("INSERT INTO sqlite_sequence (name, seq) VALUES (:tbl, :val)"),
                            {"tbl": table.name, "val": desired_seq},
                        )
                        reset_count += 1

        return reset_count

    @staticmethod
    def migrate_sqlite_to_postgres(sqlite_url: str | URL, postgres_url: str | URL) -> tuple[bool, str]:
        """
        Migrate all physical tables and data from SQLite to PostgreSQL (or another target DB).

        Args:
            sqlite_url: Source SQLite database URL
            postgres_url: Target database URL (PostgreSQL in production)

        Returns:
            Tuple of (success: bool, message: str)
        """
        source_engine = None
        target_engine = None

        try:
            # 1. Create engines
            source_engine = create_engine(sqlite_url, echo=False)
            target_engine = create_engine(postgres_url, echo=False)

            if target_engine.dialect.name == "sqlite":

                @event.listens_for(target_engine, "connect")
                def _enable_sqlite_fk(dbapi_conn, _connection_record):
                    cursor = dbapi_conn.cursor()
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.close()

            # 2. Test connections
            try:
                with source_engine.connect() as src_conn:
                    src_conn.execute(text("SELECT 1"))
                with target_engine.connect() as tgt_conn:
                    tgt_conn.execute(text("SELECT 1"))
            except Exception as e:
                return False, f"Connection test failed: {e!s}"

            tables = MigrationService.get_migration_tables()

            # 3. Verify source contains all expected physical tables (fail closed)
            src_tables = set(inspect(source_engine).get_table_names())
            missing_src_tables = sorted(t.name for t in tables if t.name not in src_tables)
            if missing_src_tables:
                return (
                    False,
                    "Source database is missing required tables: " + ", ".join(missing_src_tables),
                )

            # 4. Verify target database has no existing rows across ALL non-internal tables
            existing_tables = inspect(target_engine).get_table_names()
            if existing_tables:
                with target_engine.connect() as conn:
                    for table in existing_tables:
                        if table in _INTERNAL_TABLES:
                            continue
                        safe_table = MigrationService._safe_identifier(table)
                        count = conn.execute(text(f"SELECT COUNT(*) FROM {safe_table}")).scalar() or 0
                        if count > 0:
                            return (
                                False,
                                f"Target database is not empty. Table '{table}' has {count} rows. "
                                "Please use an empty database for migration.",
                            )

            # 5. Create schema in target and stamp Alembic head (#799)
            Base.metadata.create_all(bind=target_engine)
            SchemaMigrationService.stamp_head(postgres_url)

            # 6. Copy, reconcile, and reset sequences inside a single target transaction
            total_records = 0
            try:
                with source_engine.connect() as src_conn, target_engine.begin() as tgt_conn:
                    for table in tables:
                        total_records += MigrationService._copy_table(src_conn, tgt_conn, table)

                    MigrationService._reconcile_migration(src_conn, tgt_conn, tables)
                    reset_count = MigrationService._reset_sequences(src_conn, tgt_conn, tables)

                return (
                    True,
                    f"✓ Migration completed successfully!\n\n"
                    f"Transferred {total_records} records across {len(tables)} tables.\n"
                    f"Reconciled row counts and key balances.\n"
                    f"Reset {reset_count} database sequences.\n\n"
                    f"You can now switch to Network mode and restart the application.",
                )

            except Exception as e:
                return False, f"Migration failed during data transfer: {e!s}"

        except Exception as e:
            return False, f"Migration setup error: {e!s}"
        finally:
            if source_engine:
                source_engine.dispose()
            if target_engine:
                target_engine.dispose()

    @staticmethod
    def get_table_counts(db_url: str | URL) -> tuple[bool, dict]:
        """
        Get record counts for all physical tables defined in SQLAlchemy metadata.

        Args:
            db_url: Database URL

        Returns:
            Tuple of (success: bool, counts: dict)
        """
        engine = None
        try:
            engine = create_engine(db_url, echo=False)
            tables = MigrationService.get_migration_tables()

            with engine.connect() as conn:
                counts = {}
                for table in tables:
                    try:
                        safe_name = MigrationService._safe_identifier(table.name)
                        result = conn.execute(text(f"SELECT COUNT(*) FROM {safe_name}"))
                        counts[table.name] = result.scalar() or 0
                    except Exception:
                        counts[table.name] = 0

            return True, counts

        except Exception as e:
            return False, {"error": str(e)}
        finally:
            if engine:
                engine.dispose()
