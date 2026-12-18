"""add supplier_payments.payment_date column and backfill from timestamp (Issue #969)

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
Create Date: 2026-12-18 12:15:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5e6f7a8b9c0"
down_revision: str | None = "c4d5e6f7a8b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "ix_supplier_payments_payment_date"


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if "supplier_payments" not in set(insp.get_table_names()):
        return

    cols = {col["name"] for col in insp.get_columns("supplier_payments")}
    if "payment_date" not in cols:
        op.add_column("supplier_payments", sa.Column("payment_date", sa.Date(), nullable=True))

    indexes = {idx["name"] for idx in insp.get_indexes("supplier_payments")}
    if INDEX_NAME not in indexes:
        op.create_index(INDEX_NAME, "supplier_payments", ["payment_date"])

    if conn.dialect.name == "sqlite":
        conn.execute(sa.text("UPDATE supplier_payments SET payment_date = DATE(timestamp) WHERE payment_date IS NULL"))
    else:
        conn.execute(
            sa.text("UPDATE supplier_payments SET payment_date = CAST(timestamp AS DATE) WHERE payment_date IS NULL")
        )


def downgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if "supplier_payments" not in set(insp.get_table_names()):
        return

    indexes = {idx["name"] for idx in insp.get_indexes("supplier_payments")}
    if INDEX_NAME in indexes:
        op.drop_index(INDEX_NAME, table_name="supplier_payments")

    cols = {col["name"] for col in insp.get_columns("supplier_payments")}
    if "payment_date" in cols:
        with op.batch_alter_table("supplier_payments") as batch_op:
            batch_op.drop_column("payment_date")
