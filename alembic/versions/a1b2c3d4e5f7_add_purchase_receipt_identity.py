"""add purchase receipt identity columns and constraints (#1108)

Revision ID: a1b2c3d4e5f7
Revises: f7a8b9c0d1e2
Create Date: 2027-01-02 05:30:00.000000
"""

from collections import defaultdict
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f7"
down_revision: str | None = "f7a8b9c0d1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UQ_SUPPLIER_INVOICE_ORDINAL = "uq_purchases_supplier_invoice_ordinal"
_UQ_SUBMISSION_ID = "uq_purchases_submission_id"
_IX_INVOICE_KEY = "ix_purchases_invoice_key"


def _normalize_invoice_key(reference: str | None) -> str:
    """Trim and casefold a supplier reference while preserving punctuation and leading zeros."""
    if not isinstance(reference, str):
        return ""
    return reference.strip().casefold()


def _backfill_receipt_identity(conn: sa.Connection) -> None:
    """Assign invoice_key and sequential delivery_ordinal to historical COMPLETED purchases only."""
    purchases_tbl = sa.table(
        "purchases",
        sa.column("id", sa.Integer),
        sa.column("supplier_id", sa.Integer),
        sa.column("invoice_key", sa.String),
        sa.column("delivery_ordinal", sa.Integer),
    )
    documents_tbl = sa.table(
        "documents",
        sa.column("id", sa.Integer),
        sa.column("status", sa.String),
        sa.column("reference_external", sa.String),
    )

    stmt = (
        sa.select(
            purchases_tbl.c.id,
            purchases_tbl.c.supplier_id,
            documents_tbl.c.reference_external,
        )
        .select_from(purchases_tbl.join(documents_tbl, documents_tbl.c.id == purchases_tbl.c.id))
        .where(documents_tbl.c.status == "COMPLETED")
        .order_by(purchases_tbl.c.id.asc())
    )
    rows = conn.execute(stmt).all()

    next_ordinal: dict[tuple[int, str], int] = defaultdict(int)
    for purchase_id, supplier_id, reference_external in rows:
        key = _normalize_invoice_key(reference_external)
        if not key:
            continue
        bucket = (supplier_id, key)
        next_ordinal[bucket] += 1
        conn.execute(
            sa.update(purchases_tbl)
            .where(purchases_tbl.c.id == purchase_id)
            .values(invoice_key=key, delivery_ordinal=next_ordinal[bucket])
        )


def upgrade() -> None:
    """Add nullable receipt identity columns, backfill completed purchases, and add unique constraints."""
    with op.batch_alter_table("purchases", schema=None) as batch_op:
        batch_op.add_column(sa.Column("invoice_key", sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column("delivery_ordinal", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("submission_id", sa.String(length=100), nullable=True))

    _backfill_receipt_identity(op.get_bind())

    with op.batch_alter_table("purchases", schema=None) as batch_op:
        batch_op.create_index(_IX_INVOICE_KEY, ["invoice_key"], unique=False)
        batch_op.create_unique_constraint(
            _UQ_SUPPLIER_INVOICE_ORDINAL,
            ["supplier_id", "invoice_key", "delivery_ordinal"],
        )
        batch_op.create_unique_constraint(_UQ_SUBMISSION_ID, ["submission_id"])


def downgrade() -> None:
    """Remove receipt identity constraints, index, and columns from purchases."""
    with op.batch_alter_table("purchases", schema=None) as batch_op:
        batch_op.drop_constraint(_UQ_SUBMISSION_ID, type_="unique")
        batch_op.drop_constraint(_UQ_SUPPLIER_INVOICE_ORDINAL, type_="unique")
        batch_op.drop_index(_IX_INVOICE_KEY)
        batch_op.drop_column("submission_id")
        batch_op.drop_column("delivery_ordinal")
        batch_op.drop_column("invoice_key")
