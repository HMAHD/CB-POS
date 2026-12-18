"""add purchase order notes/cancel_reason/expected_cost and purchase.create_po permission (Issue #967)

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
Create Date: 2026-12-18 10:00:00.000000
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4d5e6f7a8b9"
down_revision: str | None = "b3c4d5e6f7a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERM_CODE = "purchase.create_po"
PERM_DESC = "Create, edit, send and cancel purchase orders"
PERM_GROUP = "Purchase"


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_tables = set(insp.get_table_names())

    if "purchase_orders" in existing_tables:
        po_cols = {col["name"] for col in insp.get_columns("purchase_orders")}
        if "notes" not in po_cols:
            op.add_column("purchase_orders", sa.Column("notes", sa.Text(), nullable=True))
        if "cancel_reason" not in po_cols:
            op.add_column("purchase_orders", sa.Column("cancel_reason", sa.Text(), nullable=True))

    if "purchase_order_items" in existing_tables:
        poi_cols = {col["name"] for col in insp.get_columns("purchase_order_items")}
        if "expected_cost" not in poi_cols:
            op.add_column(
                "purchase_order_items",
                sa.Column(
                    "expected_cost",
                    sa.Numeric(precision=10, scale=2),
                    nullable=False,
                    server_default="0.00",
                ),
            )

    if {"permissions", "roles", "role_permissions"} <= existing_tables:
        existing_perm = conn.execute(
            sa.text("SELECT id FROM permissions WHERE code = :code"),
            {"code": PERM_CODE},
        ).scalar_one_or_none()
        if existing_perm is None:
            conn.execute(
                sa.text(
                    """
                    INSERT INTO permissions (code, description, "group", last_modified)
                    VALUES (:code, :desc, :grp, :now)
                    """
                ),
                {
                    "code": PERM_CODE,
                    "desc": PERM_DESC,
                    "grp": PERM_GROUP,
                    "now": datetime.now(UTC),
                },
            )

        conn.execute(
            sa.text(
                """
                INSERT INTO role_permissions (role_id, permission_id)
                SELECT DISTINCT r.id, p.id
                FROM roles r
                CROSS JOIN permissions p
                WHERE p.code = :code
                  AND (
                      LOWER(r.name) IN ('admin', 'manager')
                      OR r.id IN (
                          SELECT rp.role_id
                          FROM role_permissions rp
                          JOIN permissions p_grn
                            ON p_grn.id = rp.permission_id
                           AND p_grn.code = 'purchase.create_grn'
                      )
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM role_permissions rp2
                      WHERE rp2.role_id = r.id AND rp2.permission_id = p.id
                  )
                """
            ),
            {"code": PERM_CODE},
        )


def downgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_tables = set(insp.get_table_names())

    if "role_permissions" in existing_tables and "permissions" in existing_tables:
        conn.execute(
            sa.text(
                """
                DELETE FROM role_permissions
                WHERE permission_id IN (SELECT id FROM permissions WHERE code = :code)
                """
            ),
            {"code": PERM_CODE},
        )
    if "permissions" in existing_tables:
        conn.execute(
            sa.text("DELETE FROM permissions WHERE code = :code"),
            {"code": PERM_CODE},
        )

    if "purchase_order_items" in existing_tables:
        poi_cols = {col["name"] for col in insp.get_columns("purchase_order_items")}
        if "expected_cost" in poi_cols:
            with op.batch_alter_table("purchase_order_items") as batch_op:
                batch_op.drop_column("expected_cost")

    if "purchase_orders" in existing_tables:
        po_cols = {col["name"] for col in insp.get_columns("purchase_orders")}
        if "cancel_reason" in po_cols or "notes" in po_cols:
            with op.batch_alter_table("purchase_orders") as batch_op:
                if "cancel_reason" in po_cols:
                    batch_op.drop_column("cancel_reason")
                if "notes" in po_cols:
                    batch_op.drop_column("notes")
