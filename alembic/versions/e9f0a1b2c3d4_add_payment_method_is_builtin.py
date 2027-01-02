"""add is_builtin column to payment_methods for durable built-in identity (#1124)

Revision ID: e9f0a1b2c3d4
Revises: d8e9f0a1b2c3
Create Date: 2027-01-02 18:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e9f0a1b2c3d4"
down_revision: str | None = "d8e9f0a1b2c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_NAME = "payment_methods"
_COL_NAME = "is_builtin"
_BUILTIN_NAMES = (
    "cash",
    "card",
    "credit",
    "qr/mobile",
    "cheque",
    "bank transfer",
    "transfer",
)


def upgrade() -> None:
    """Add payment_methods.is_builtin and backfill existing built-in rows."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if _TABLE_NAME not in set(insp.get_table_names()):
        return

    existing_cols = {col["name"] for col in insp.get_columns(_TABLE_NAME)}
    if _COL_NAME not in existing_cols:
        with op.batch_alter_table(_TABLE_NAME, schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(_COL_NAME, sa.Boolean(), nullable=False, server_default=sa.false()),
            )

    pm = sa.table(
        _TABLE_NAME,
        sa.column("id", sa.Integer()),
        sa.column("name", sa.String()),
        sa.column(_COL_NAME, sa.Boolean()),
    )
    conn.execute(
        pm.update()
        .where(
            sa.or_(
                pm.c.id <= 6,
                sa.func.lower(sa.func.trim(pm.c.name)).in_(_BUILTIN_NAMES),
            )
        )
        .values({_COL_NAME: True})
    )


def downgrade() -> None:
    """Drop payment_methods.is_builtin if present."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if _TABLE_NAME not in set(insp.get_table_names()):
        return

    existing_cols = {col["name"] for col in insp.get_columns(_TABLE_NAME)}
    if _COL_NAME in existing_cols:
        with op.batch_alter_table(_TABLE_NAME, schema=None) as batch_op:
            batch_op.drop_column(_COL_NAME)
