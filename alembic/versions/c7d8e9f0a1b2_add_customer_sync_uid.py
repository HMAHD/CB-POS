"""add customers.sync_uid for durable customer identity across tills (#1116)

Revision ID: c7d8e9f0a1b2
Revises: a1b2c3d4e5f7
Create Date: 2027-01-02 10:30:00.000000
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7d8e9f0a1b2"
down_revision: str | None = "a1b2c3d4e5f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UQ_CUSTOMERS_SYNC_UID = "uq_customers_sync_uid"
_IX_CUSTOMERS_SYNC_UID = "ix_customers_sync_uid"


def _backfill_sync_uids(conn: sa.Connection) -> None:
    """Assign a unique UUID4 sync_uid to any customer row missing or duplicating one."""
    customers_tbl = sa.table(
        "customers",
        sa.column("id", sa.Integer),
        sa.column("sync_uid", sa.String),
    )
    rows = conn.execute(
        sa.select(customers_tbl.c.id, customers_tbl.c.sync_uid).order_by(customers_tbl.c.id.asc())
    ).all()
    seen: set[str] = set()
    for customer_id, raw_uid in rows:
        uid = raw_uid.strip() if isinstance(raw_uid, str) else ""
        if uid and uid not in seen:
            seen.add(uid)
            continue
        new_uid = str(uuid.uuid4())
        while new_uid in seen:
            new_uid = str(uuid.uuid4())
        seen.add(new_uid)
        conn.execute(sa.update(customers_tbl).where(customers_tbl.c.id == customer_id).values(sync_uid=new_uid))


def upgrade() -> None:
    """Add nullable sync_uid, backfill unique UUID4 values, enforce NOT NULL + unique + index."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_cols = {c["name"]: c for c in insp.get_columns("customers")}

    if "sync_uid" not in existing_cols:
        with op.batch_alter_table("customers", schema=None) as batch_op:
            batch_op.add_column(sa.Column("sync_uid", sa.String(length=36), nullable=True))

    _backfill_sync_uids(conn)

    insp = sa.inspect(conn)
    sync_uid_col = {c["name"]: c for c in insp.get_columns("customers")}.get("sync_uid")
    need_not_null = bool(sync_uid_col and sync_uid_col.get("nullable", True))
    existing_indexes = {idx["name"] for idx in insp.get_indexes("customers")}
    existing_uqs = {uq["name"] for uq in insp.get_unique_constraints("customers")}
    need_ix = _IX_CUSTOMERS_SYNC_UID not in existing_indexes
    need_uq = _UQ_CUSTOMERS_SYNC_UID not in existing_uqs

    if need_not_null or need_ix or need_uq:
        with op.batch_alter_table("customers", schema=None) as batch_op:
            if need_not_null:
                batch_op.alter_column("sync_uid", existing_type=sa.String(length=36), nullable=False)
            if need_ix:
                batch_op.create_index(_IX_CUSTOMERS_SYNC_UID, ["sync_uid"], unique=False)
            if need_uq:
                batch_op.create_unique_constraint(_UQ_CUSTOMERS_SYNC_UID, ["sync_uid"])


def downgrade() -> None:
    """Remove sync_uid unique constraint, index, and column from customers."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_cols = {c["name"] for c in insp.get_columns("customers")}
    existing_indexes = {idx["name"] for idx in insp.get_indexes("customers")}
    existing_uqs = {uq["name"] for uq in insp.get_unique_constraints("customers")}

    if (
        _UQ_CUSTOMERS_SYNC_UID in existing_uqs
        or _IX_CUSTOMERS_SYNC_UID in existing_indexes
        or "sync_uid" in existing_cols
    ):
        with op.batch_alter_table("customers", schema=None) as batch_op:
            if _UQ_CUSTOMERS_SYNC_UID in existing_uqs:
                batch_op.drop_constraint(_UQ_CUSTOMERS_SYNC_UID, type_="unique")
            if _IX_CUSTOMERS_SYNC_UID in existing_indexes:
                batch_op.drop_index(_IX_CUSTOMERS_SYNC_UID)
            if "sync_uid" in existing_cols:
                batch_op.drop_column("sync_uid")
