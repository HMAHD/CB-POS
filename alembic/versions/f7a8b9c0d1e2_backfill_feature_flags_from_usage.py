"""backfill unconfigured feature_flags from transactional shop usage (Issue #1081, D56)

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-24 21:20:00.000000
"""

import logging
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa

from alembic import op

logger = logging.getLogger(__name__)

# revision identifiers, used by Alembic.
revision: str = "f7a8b9c0d1e2"
down_revision: str | None = "e6f7a8b9c0d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _table_columns(insp, existing_tables: set[str], cache: dict[str, set[str]], table_name: str) -> set[str]:
    if table_name not in existing_tables:
        return set()
    if table_name not in cache:
        cache[table_name] = {col["name"] for col in insp.get_columns(table_name)}
    return cache[table_name]


def _has_row(
    conn,
    insp,
    existing_tables: set[str],
    col_cache: dict[str, set[str]],
    table_name: str,
    required_cols: tuple[str, ...],
    *conditions,
) -> bool:
    if table_name not in existing_tables:
        return False
    cols = _table_columns(insp, existing_tables, col_cache, table_name)
    missing = [c for c in required_cols if c not in cols]
    if missing:
        logger.warning("Skipping feature_flags backfill check on %s (missing columns: %s)", table_name, missing)
        return False
    tbl = sa.table(table_name)
    stmt = sa.select(sa.literal(1)).select_from(tbl)
    for cond in conditions:
        stmt = stmt.where(cond)
    return conn.execute(stmt.limit(1)).first() is not None


def upgrade() -> None:
    """Insert missing feature_flags rows using transactional evidence only (never overwrites existing rows)."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_tables = set(insp.get_table_names())
    if "feature_flags" not in existing_tables:
        return

    col_cache: dict[str, set[str]] = {}
    ff_tbl = sa.table(
        "feature_flags",
        sa.column("name", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("last_modified", sa.DateTime),
        sa.column("updated_by", sa.Integer),
    )
    existing_flags = {row[0] for row in conn.execute(sa.select(ff_tbl.c.name)).all()}

    # Transactional evidence only: never inspect payment_methods.is_active, inactive template
    # warranty_policies, or units row counts (seeded by DatabaseSetupService).
    def check(table_name: str, required_cols: tuple[str, ...], *conditions) -> bool:
        return _has_row(conn, insp, existing_tables, col_cache, table_name, required_cols, *conditions)

    evidence = {
        "power_cut_autosave": check("users", ()),
        "warranty": (
            check("warranties", ())
            or check("warranty_claims", ())
            or check(
                "warranty_policies",
                ("is_active", "is_template"),
                sa.or_(sa.column("is_active") == sa.true(), sa.column("is_template") == sa.false()),
            )
            or check("products", ("warranty_policy_id",), sa.column("warranty_policy_id").is_not(None))
            or check("products", ("plan_policy_id",), sa.column("plan_policy_id").is_not(None))
            or check(
                "categories", ("default_warranty_policy_id",), sa.column("default_warranty_policy_id").is_not(None)
            )
        ),
        "serial_tracking": check(
            "warranties",
            ("serial_number",),
            sa.column("serial_number").is_not(None),
            sa.func.trim(sa.column("serial_number")) != "",
        ),
        "credit_book": (
            check("customer_ledger", ())
            or check("customer_payments", ())
            or check(
                "customers",
                ("current_debt", "credit_limit"),
                sa.or_(sa.column("current_debt") != 0, sa.column("credit_limit") > 0),
            )
            or check("sale_payments", ("method_kind",), sa.column("method_kind") == "CREDIT")
        ),
        "cheques": (
            check("sale_payments", ("method_kind",), sa.column("method_kind") == "CHEQUE")
            or check(
                "sale_payments",
                ("payment_method",),
                sa.func.lower(sa.func.trim(sa.column("payment_method"))).in_(("cheque", "check")),
            )
            or check(
                "customer_payments",
                ("payment_method",),
                sa.func.lower(sa.func.trim(sa.column("payment_method"))).in_(("cheque", "check")),
            )
        ),
        "batches": check(
            "product_batches",
            ("batch_no",),
            sa.column("batch_no").is_not(None),
            sa.func.trim(sa.column("batch_no")) != "",
        ),
        "expiry_dates": check("product_batches", ("expiry_date",), sa.column("expiry_date").is_not(None)),
        "price_board": check("products", ("price_changes_often",), sa.column("price_changes_often") == sa.true()),
        "unit_conversion": (
            check("products", ("purchase_unit_id",), sa.column("purchase_unit_id").is_not(None))
            or check("purchase_items", ("purchase_unit_id",), sa.column("purchase_unit_id").is_not(None))
        ),
    }

    now = datetime.now()
    rows_to_insert = [
        {"name": flag_name, "enabled": True, "last_modified": now, "updated_by": None}
        for flag_name, has_evidence in evidence.items()
        if has_evidence and flag_name not in existing_flags
    ]
    if rows_to_insert:
        conn.execute(ff_tbl.insert(), rows_to_insert)


def downgrade() -> None:
    """No-op: backfilled feature flags cannot be distinguished from user toggles."""
