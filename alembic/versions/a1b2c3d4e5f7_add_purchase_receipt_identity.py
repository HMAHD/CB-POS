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
            purchases_tbl.c.invoice_key,
            purchases_tbl.c.delivery_ordinal,
        )
        .select_from(purchases_tbl.join(documents_tbl, documents_tbl.c.id == purchases_tbl.c.id))
        .where(documents_tbl.c.status == "COMPLETED")
        .order_by(purchases_tbl.c.id.asc())
    )
    rows = conn.execute(stmt).all()

    next_ordinal: dict[tuple[int, str], int] = defaultdict(int)
    for _pid, supplier_id, _ref, existing_key, existing_ord in rows:
        if existing_key and existing_ord is not None:
            bucket = (supplier_id, existing_key)
            if existing_ord > next_ordinal[bucket]:
                next_ordinal[bucket] = existing_ord

    for purchase_id, supplier_id, reference_external, existing_key, existing_ord in rows:
        if existing_key and existing_ord is not None:
            continue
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
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_cols = {c["name"] for c in insp.get_columns("purchases")}
    cols_to_add = [
        col
        for name, col in (
            ("invoice_key", sa.Column("invoice_key", sa.String(length=200), nullable=True)),
            ("delivery_ordinal", sa.Column("delivery_ordinal", sa.Integer(), nullable=True)),
            ("submission_id", sa.Column("submission_id", sa.String(length=100), nullable=True)),
        )
        if name not in existing_cols
    ]
    if cols_to_add:
        with op.batch_alter_table("purchases", schema=None) as batch_op:
            for col in cols_to_add:
                batch_op.add_column(col)

    _backfill_receipt_identity(conn)

    insp = sa.inspect(conn)
    existing_indexes = {idx["name"] for idx in insp.get_indexes("purchases")}
    existing_uqs = {uq["name"] for uq in insp.get_unique_constraints("purchases")}
    need_ix = _IX_INVOICE_KEY not in existing_indexes
    need_uq_ord = _UQ_SUPPLIER_INVOICE_ORDINAL not in existing_uqs
    need_uq_sub = _UQ_SUBMISSION_ID not in existing_uqs
    if need_ix or need_uq_ord or need_uq_sub:
        with op.batch_alter_table("purchases", schema=None) as batch_op:
            if need_ix:
                batch_op.create_index(_IX_INVOICE_KEY, ["invoice_key"], unique=False)
            if need_uq_ord:
                batch_op.create_unique_constraint(
                    _UQ_SUPPLIER_INVOICE_ORDINAL,
                    ["supplier_id", "invoice_key", "delivery_ordinal"],
                )
            if need_uq_sub:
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
