"""backfill unconfigured feature_flags from transactional shop usage (Issue #1081, D56)

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-24 21:20:00.000000
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f7a8b9c0d1e2"
down_revision: str | None = "e6f7a8b9c0d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_row(conn, existing_tables: set[str], table_name: str, *conditions) -> bool:
    if table_name not in existing_tables:
        return False
    tbl = sa.table(table_name)
    stmt = sa.select(sa.literal(1)).select_from(tbl)
    for cond in conditions:
        stmt = stmt.where(cond)
    return conn.execute(stmt.limit(1)).first() is not None


def upgrade() -> None:
    """Insert missing feature_flags rows using transactional evidence only (never overwrites existing rows)."""
    conn = op.get_bind()
    existing_tables = set(sa.inspect(conn).get_table_names())
    if "feature_flags" not in existing_tables:
        return

    ff_tbl = sa.table(
        "feature_flags",
        sa.column("name", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("last_modified", sa.DateTime),
        sa.column("updated_by", sa.Integer),
    )
    existing_flags = {row[0] for row in conn.execute(sa.select(ff_tbl.c.name)).all()}

    # Transactional evidence only: never inspect payment_methods.is_active, template
    # warranty_policies, or units row counts (seeded by DatabaseSetupService).
    evidence = {
        "power_cut_autosave": _has_row(conn, existing_tables, "users"),
        "warranty": (
            _has_row(conn, existing_tables, "warranties")
            or _has_row(conn, existing_tables, "warranty_claims")
            or _has_row(
                conn,
                existing_tables,
                "warranty_policies",
                sa.column("is_active") == sa.true(),
                sa.column("is_template") == sa.false(),
            )
            or _has_row(conn, existing_tables, "products", sa.column("warranty_policy_id").is_not(None))
            or _has_row(conn, existing_tables, "categories", sa.column("default_warranty_policy_id").is_not(None))
        ),
        "serial_tracking": _has_row(
            conn,
            existing_tables,
            "warranties",
            sa.column("serial_number").is_not(None),
            sa.column("serial_number") != "",
        ),
        "credit_book": (
            _has_row(conn, existing_tables, "customer_ledger")
            or _has_row(conn, existing_tables, "customer_payments")
            or _has_row(
                conn,
                existing_tables,
                "customers",
                sa.or_(sa.column("current_debt") != 0, sa.column("credit_limit") > 0),
            )
            or _has_row(conn, existing_tables, "sale_payments", sa.column("method_kind") == "CREDIT")
        ),
        "cheques": (
            _has_row(conn, existing_tables, "sale_payments", sa.column("method_kind") == "CHEQUE")
            or _has_row(
                conn, existing_tables, "customer_payments", sa.func.lower(sa.column("payment_method")) == "cheque"
            )
        ),
        "batches": _has_row(
            conn,
            existing_tables,
            "product_batches",
            sa.column("batch_no").is_not(None),
            sa.column("batch_no") != "",
        ),
        "expiry_dates": _has_row(conn, existing_tables, "product_batches", sa.column("expiry_date").is_not(None)),
        "price_board": _has_row(conn, existing_tables, "products", sa.column("price_changes_often") == sa.true()),
        "unit_conversion": (
            _has_row(conn, existing_tables, "products", sa.column("purchase_unit_id").is_not(None))
            or _has_row(conn, existing_tables, "purchase_items", sa.column("purchase_unit_id").is_not(None))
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
