"""reconcile pre-release schema drift on inventory_logs, sync_id_map, audit_logs, and warranties (Issue #1078)

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-19 10:25:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e6f7a8b9c0d1"
down_revision: str | None = "d5e6f7a8b9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Idempotently reconcile columns, nullability, constraints, and indexes skipped on rebased pre-release DBs."""
    conn = op.get_bind()
    insp = sa.inspect(conn)
    existing_tables = set(insp.get_table_names())

    # 1. inventory_logs.synced + ix_inventory_logs_synced (#903 / 2b3c4d5e6f7a)
    if "inventory_logs" in existing_tables:
        inv_cols = {col["name"] for col in insp.get_columns("inventory_logs")}
        if "synced" not in inv_cols:
            op.add_column(
                "inventory_logs",
                sa.Column("synced", sa.Boolean(), nullable=False, server_default=sa.false()),
            )

        inv_indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("inventory_logs")}
        if "ix_inventory_logs_synced" not in inv_indexes:
            op.create_index("ix_inventory_logs_synced", "inventory_logs", ["synced"], unique=False)

    # 2. sync_id_map.origin_db_instance_id + uq_sync_id_map_origin_instance_local (#866 / 7a8f1b2c3d4e)
    if "sync_id_map" in existing_tables:
        sync_cols = {col["name"] for col in insp.get_columns("sync_id_map")}
        sync_uqs = {uq["name"] for uq in insp.get_unique_constraints("sync_id_map") if uq.get("name")}
        needs_col = "origin_db_instance_id" not in sync_cols
        needs_uq = "uq_sync_id_map_origin_instance_local" not in sync_uqs
        has_old_uq = "uq_sync_id_map_origin_local" in sync_uqs
        if needs_col or needs_uq or has_old_uq:
            with op.batch_alter_table("sync_id_map", schema=None) as batch_op:
                if needs_col:
                    batch_op.add_column(
                        sa.Column(
                            "origin_db_instance_id",
                            sa.String(length=36),
                            nullable=False,
                            server_default="legacy",
                        )
                    )
                if has_old_uq:
                    batch_op.drop_constraint("uq_sync_id_map_origin_local", type_="unique")
                if needs_uq:
                    batch_op.create_unique_constraint(
                        "uq_sync_id_map_origin_instance_local",
                        ["origin_terminal_id", "origin_db_instance_id", "table_name", "local_id"],
                    )

    # 3. audit_logs.user_id nullable (#856 / D22 / 07efbe333f81)
    if "audit_logs" in existing_tables:
        audit_nullability = {col["name"]: col["nullable"] for col in insp.get_columns("audit_logs")}
        if "user_id" in audit_nullability and not audit_nullability["user_id"]:
            with op.batch_alter_table("audit_logs", schema=None) as batch_op:
                batch_op.alter_column("user_id", existing_type=sa.Integer(), nullable=True)

    # 4. warranties self-FK indexes (#827/#829)
    if "warranties" in existing_tables:
        warr_insp = sa.inspect(conn)
        warr_cols = {col["name"] for col in warr_insp.get_columns("warranties")}
        warr_indexes = {idx["name"] for idx in warr_insp.get_indexes("warranties")}
        if "covers_warranty_id" in warr_cols and "ix_warranties_covers_warranty_id" not in warr_indexes:
            op.create_index("ix_warranties_covers_warranty_id", "warranties", ["covers_warranty_id"], unique=False)
        if "replaces_warranty_id" in warr_cols and "ix_warranties_replaces_warranty_id" not in warr_indexes:
            op.create_index("ix_warranties_replaces_warranty_id", "warranties", ["replaces_warranty_id"], unique=False)


def downgrade() -> None:
    """No-op: reconciled schema elements belong to earlier baseline migrations and must not be dropped."""
