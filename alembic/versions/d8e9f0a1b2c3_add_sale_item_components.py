"""add sale_item_components table for persisted bundle component and lot allocations (R08, R09, #1118)

Revision ID: d8e9f0a1b2c3
Revises: c7d8e9f0a1b2
Create Date: 2027-01-02 17:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8e9f0a1b2c3"
down_revision: str | None = "c7d8e9f0a1b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_NAME = "sale_item_components"


def upgrade() -> None:
    """Create sale_item_components table with FKs, indexes, and quantity invariants."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_tables = set(insp.get_table_names())

    if _TABLE_NAME not in existing_tables:
        op.create_table(
            _TABLE_NAME,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "sale_item_id",
                sa.Integer(),
                sa.ForeignKey("sale_items.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "child_product_id",
                sa.Integer(),
                sa.ForeignKey("products.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column(
                "batch_id",
                sa.Integer(),
                sa.ForeignKey("product_batches.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column("qty_per_unit", sa.Numeric(precision=12, scale=3), nullable=False),
            sa.Column("qty_deducted", sa.Numeric(precision=12, scale=3), nullable=False),
            sa.Column(
                "qty_returned",
                sa.Numeric(precision=12, scale=3),
                nullable=False,
                server_default="0.000",
            ),
            sa.CheckConstraint("qty_per_unit > 0", name="ck_sale_item_components_qty_per_unit_pos"),
            sa.CheckConstraint("qty_deducted > 0", name="ck_sale_item_components_qty_deducted_pos"),
            sa.CheckConstraint("qty_returned >= 0", name="ck_sale_item_components_qty_returned_nonneg"),
            sa.CheckConstraint("qty_returned <= qty_deducted", name="ck_sale_item_components_qty_returned_le_deducted"),
        )
        op.create_index("ix_sale_item_components_sale_item_id", _TABLE_NAME, ["sale_item_id"])
        op.create_index("ix_sale_item_components_child_product_id", _TABLE_NAME, ["child_product_id"])
        op.create_index("ix_sale_item_components_batch_id", _TABLE_NAME, ["batch_id"])


def downgrade() -> None:
    """Drop sale_item_components table and its indexes."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_tables = set(insp.get_table_names())

    if _TABLE_NAME in existing_tables:
        existing_indexes = {idx["name"] for idx in insp.get_indexes(_TABLE_NAME)}
        for idx_name in (
            "ix_sale_item_components_batch_id",
            "ix_sale_item_components_child_product_id",
            "ix_sale_item_components_sale_item_id",
        ):
            if idx_name in existing_indexes:
                op.drop_index(idx_name, table_name=_TABLE_NAME)
        op.drop_table(_TABLE_NAME)
