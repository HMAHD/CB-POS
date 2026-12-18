"""Regression tests for Purchase Order lifecycle, audit log, permissions, PDF, and migration (#967)."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa

from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import (
    AuditLog,
    Permission,
    Product,
    Role,
    Supplier,
    User,
)
from cbpos.core.services.purchase_order_pdf_builder import build_purchase_order_pdf
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.core.services.purchase_service import GrnLine, GrnRequest, PurchaseService


def _make_user(db_session, username: str, perm_codes: list[str]) -> User:
    perms: list[Permission] = []
    for code in perm_codes:
        perm = db_session.query(Permission).filter_by(code=code).first()
        if perm is None:
            perm = Permission(code=code)
            db_session.add(perm)
            db_session.flush()
        perms.append(perm)
    role = Role(name=f"Role_{username}", permissions=perms)
    user = User(username=username, pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.commit()
    return user


def _make_supplier_and_products(db_session, prefix: str = "967"):
    supplier_a = Supplier(company_name=f"Supplier A {prefix}", phone="0771112233")
    supplier_b = Supplier(company_name=f"Supplier B {prefix}", phone="0774445566")
    prod_a = Product(
        name_en=f"Rice Bag {prefix}",
        barcode=f"BC_{prefix}_1",
        price=Decimal("250.00"),
        cost=Decimal("180.00"),
        stock_qty=Decimal("5.000"),
    )
    prod_b = Product(
        name_en=f"Sugar Pack {prefix}",
        barcode=f"BC_{prefix}_2",
        price=Decimal("150.00"),
        cost=Decimal("110.00"),
        stock_qty=Decimal("3.000"),
    )
    db_session.add_all([supplier_a, supplier_b, prod_a, prod_b])
    db_session.commit()
    return supplier_a, supplier_b, prod_a, prod_b


def test_issue_967_po_full_lifecycle_draft_to_received(db_session):
    """Create Draft -> edit Draft -> Mark Ordered -> partial GRN -> final GRN with AuditLog records."""
    manager = _make_user(
        db_session,
        "po_mgr_life",
        [Permissions.PURCHASE_CREATE_PO, Permissions.PURCHASE_CREATE_GRN],
    )
    sup_a, sup_b, prod_a, prod_b = _make_supplier_and_products(db_session, "life")

    order = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("5"), "expected_cost": Decimal("175.00")}],
        notes="Initial draft note",
        status="DRAFT",
    )
    assert order.status == "DRAFT"
    assert order.notes == "Initial draft note"
    assert order.total_amount == Decimal("875.00")

    updated = PurchaseOrderService.update_draft(
        order.id,
        supplier_id=sup_b.id,
        items=[
            {"product_id": prod_a.id, "qty_ordered": Decimal("10"), "expected_cost": Decimal("170.00")},
            {"product_id": prod_b.id, "qty_ordered": Decimal("4"), "expected_cost": Decimal("105.00")},
        ],
        notes="Updated supplier & quantities",
        user_id=manager.id,
    )
    assert updated.status == "DRAFT"
    assert updated.supplier_id == sup_b.id
    assert len(updated.items) == 2
    assert updated.total_amount == Decimal("2120.00")

    ordered = PurchaseOrderService.mark_ordered(order.id, user_id=manager.id)
    assert ordered.status == "ORDERED"

    # Receive partial delivery (only prod_a = 6 out of 10)
    PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=sup_b.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-967-1",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product_id=prod_a.id, qty=Decimal("6"), unit_cost=Decimal("170.00"))],
            user_id=manager.id,
            purchase_order_id=order.id,
        )
    )
    after_partial = PurchaseOrderService.get_order(order.id)
    assert after_partial.status == "PARTIALLY_RECEIVED"

    # Receive remaining lines
    PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=sup_b.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-967-2",
            input_vat=Decimal("0.00"),
            lines=[
                GrnLine(product_id=prod_a.id, qty=Decimal("4"), unit_cost=Decimal("170.00")),
                GrnLine(product_id=prod_b.id, qty=Decimal("4"), unit_cost=Decimal("105.00")),
            ],
            user_id=manager.id,
            purchase_order_id=order.id,
        )
    )
    after_full = PurchaseOrderService.get_order(order.id)
    assert after_full.status == "RECEIVED"

    actions = [
        log.action
        for log in db_session.query(AuditLog)
        .filter(AuditLog.event_type == "PURCHASE_ORDER")
        .order_by(AuditLog.id.asc())
        .all()
    ]
    assert "CREATE_PURCHASE_ORDER" in actions
    assert "UPDATE_PURCHASE_ORDER" in actions
    assert "MARK_PURCHASE_ORDER_ORDERED" in actions


def test_issue_967_non_draft_cannot_edit_or_mark_ordered(db_session):
    """update_draft and mark_ordered fail closed once a PO is no longer DRAFT."""
    manager = _make_user(db_session, "po_mgr_nondraft", [Permissions.PURCHASE_CREATE_PO])
    sup_a, _, prod_a, _ = _make_supplier_and_products(db_session, "nondraft")

    order = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("3")}],
        status="ORDERED",
    )

    with pytest.raises(ValueError, match="draft"):
        PurchaseOrderService.update_draft(
            order.id,
            supplier_id=sup_a.id,
            items=[{"product_id": prod_a.id, "qty_ordered": Decimal("4")}],
            user_id=manager.id,
        )

    with pytest.raises(ValueError, match="draft"):
        PurchaseOrderService.mark_ordered(order.id, user_id=manager.id)


def test_issue_967_cancel_requires_reason_audits_and_blocks_received(db_session):
    """Cancelling requires a non-empty reason, writes AuditLog, and blocks RECEIVED/CANCELLED orders."""
    manager = _make_user(
        db_session,
        "po_mgr_cancel",
        [Permissions.PURCHASE_CREATE_PO, Permissions.PURCHASE_CREATE_GRN],
    )
    sup_a, _, prod_a, _ = _make_supplier_and_products(db_session, "cancel")

    po_open = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("5")}],
        status="ORDERED",
    )
    with pytest.raises(ValueError, match="reason"):
        PurchaseOrderService.cancel(po_open.id, reason="   ", user_id=manager.id)

    cancelled = PurchaseOrderService.cancel(po_open.id, reason="Supplier out of stock", user_id=manager.id)
    assert cancelled.status == "CANCELLED"
    assert cancelled.cancel_reason == "Supplier out of stock"

    audit = (
        db_session.query(AuditLog)
        .filter_by(event_type="PURCHASE_ORDER", action="CANCEL_PURCHASE_ORDER")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None
    assert "Supplier out of stock" in audit.details

    with pytest.raises(ValueError, match="cancelled"):
        PurchaseOrderService.cancel(po_open.id, reason="Retry", user_id=manager.id)

    # Received order cannot be cancelled
    po_done = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("2")}],
        status="ORDERED",
    )
    PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=sup_a.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-967-DONE",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product_id=prod_a.id, qty=Decimal("2"), unit_cost=Decimal("180.00"))],
            user_id=manager.id,
            purchase_order_id=po_done.id,
        )
    )
    with pytest.raises(ValueError, match="received"):
        PurchaseOrderService.cancel(po_done.id, reason="Too late", user_id=manager.id)


def test_issue_967_receive_goods_rejects_draft_and_cancelled_po(db_session):
    """receive_goods fails closed against DRAFT or CANCELLED orders with zero stock/payable changes."""
    manager = _make_user(
        db_session,
        "po_mgr_guard",
        [Permissions.PURCHASE_CREATE_PO, Permissions.PURCHASE_CREATE_GRN],
    )
    sup_a, _, prod_a, _ = _make_supplier_and_products(db_session, "guard")
    initial_stock = prod_a.stock_qty

    draft_po = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("5")}],
        status="DRAFT",
    )
    with pytest.raises(ValueError, match="draft"):
        PurchaseService.receive_goods(
            GrnRequest(
                supplier_id=sup_a.id,
                date_received=datetime.now(),
                supplier_invoice_no="INV-DRAFT-PO",
                input_vat=Decimal("0.00"),
                lines=[GrnLine(product_id=prod_a.id, qty=Decimal("5"), unit_cost=Decimal("180.00"))],
                user_id=manager.id,
                purchase_order_id=draft_po.id,
            )
        )

    cancelled_po = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("5")}],
        status="ORDERED",
    )
    PurchaseOrderService.cancel(cancelled_po.id, reason="Voided", user_id=manager.id)

    with pytest.raises(ValueError, match="cancelled"):
        PurchaseService.receive_goods(
            GrnRequest(
                supplier_id=sup_a.id,
                date_received=datetime.now(),
                supplier_invoice_no="INV-CANCEL-PO",
                input_vat=Decimal("0.00"),
                lines=[GrnLine(product_id=prod_a.id, qty=Decimal("5"), unit_cost=Decimal("180.00"))],
                user_id=manager.id,
                purchase_order_id=cancelled_po.id,
            )
        )

    db_session.expire_all()
    assert db_session.get(Product, prod_a.id).stock_qty == initial_stock
    assert db_session.get(Supplier, sup_a.id).current_payable == Decimal("0.00")


def test_issue_967_permission_enforced_across_po_mutations(db_session):
    """Every PO mutation requires Permissions.PURCHASE_CREATE_PO."""
    cashier = _make_user(db_session, "po_cashier_denied", [Permissions.PURCHASE_VIEW])
    manager = _make_user(db_session, "po_mgr_allowed", [Permissions.PURCHASE_CREATE_PO])
    sup_a, _, prod_a, _ = _make_supplier_and_products(db_session, "perm")

    with pytest.raises(PermissionError, match=r"purchase\.create_po"):
        PurchaseOrderService.create_purchase_order(
            supplier_id=sup_a.id,
            user_id=cashier.id,
            items=[{"product_id": prod_a.id, "qty_ordered": Decimal("2")}],
            status="DRAFT",
        )

    draft = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("2")}],
        status="DRAFT",
    )

    with pytest.raises(PermissionError, match=r"purchase\.create_po"):
        PurchaseOrderService.update_draft(
            draft.id,
            supplier_id=sup_a.id,
            items=[{"product_id": prod_a.id, "qty_ordered": Decimal("3")}],
            user_id=cashier.id,
        )

    with pytest.raises(PermissionError, match=r"purchase\.create_po"):
        PurchaseOrderService.mark_ordered(draft.id, user_id=cashier.id)

    with pytest.raises(PermissionError, match=r"purchase\.create_po"):
        PurchaseOrderService.cancel(draft.id, reason="Denied", user_id=cashier.id)

    # Override user succeeds even when acting user lacks permission
    ordered = PurchaseOrderService.mark_ordered(draft.id, user_id=cashier.id, approved_by=manager.id)
    assert ordered.status == "ORDERED"


def test_issue_967_list_orders_filters(db_session):
    """list_orders filters cleanly by status, supplier, date range, and search."""
    manager = _make_user(db_session, "po_mgr_filter", [Permissions.PURCHASE_CREATE_PO])
    sup_a, sup_b, prod_a, prod_b = _make_supplier_and_products(db_session, "flt")

    po1 = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[
            {"product_id": prod_a.id, "qty_ordered": Decimal("2")},
            {"product_id": prod_b.id, "qty_ordered": Decimal("3")},
        ],
        notes="Urgent spice restock",
        status="DRAFT",
    )
    po2 = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_b.id,
        user_id=manager.id,
        items=[{"product_id": prod_b.id, "qty_ordered": Decimal("5")}],
        notes="Monthly milk order",
        status="ORDERED",
    )

    drafts = PurchaseOrderService.list_orders(status="DRAFT")
    assert [o.id for o in drafts] == [po1.id]

    for_b = PurchaseOrderService.list_orders(supplier_id=sup_b.id)
    assert [o.id for o in for_b] == [po2.id]

    by_search = PurchaseOrderService.list_orders(search="spice")
    assert [o.id for o in by_search] == [po1.id]

    now = datetime.now()
    in_range = PurchaseOrderService.list_orders(
        date_from=now - timedelta(hours=1),
        date_to=now + timedelta(hours=1),
    )
    assert {o.id for o in in_range} >= {po1.id, po2.id}


def test_issue_967_pdf_builder_generates_valid_pdf(db_session, tmp_path: Path):
    """build_purchase_order_pdf produces a valid non-empty PDF for EN/SI/TA text."""
    manager = _make_user(db_session, "po_mgr_pdf", [Permissions.PURCHASE_CREATE_PO])
    sup_a, _, prod_a, _ = _make_supplier_and_products(db_session, "pdf")
    po = PurchaseOrderService.create_purchase_order(
        supplier_id=sup_a.id,
        user_id=manager.id,
        items=[{"product_id": prod_a.id, "qty_ordered": Decimal("4"), "expected_cost": Decimal("180.00")}],
        notes="Morning delivery please",
        status="ORDERED",
    )

    for lang in ("en", "si", "ta"):
        out = tmp_path / f"po_{lang}.pdf"
        result = build_purchase_order_pdf(po.id, out, language=lang)
        assert result.exists()
        raw = result.read_bytes()
        assert raw.startswith(b"%PDF-")
        assert len(raw) > 500


def test_issue_967_migration_upgrade_and_downgrade():
    """Migration c4d5e6f7a8b9 upgrades columns + grants purchase.create_po and downgrades cleanly on SQLite."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE documents (id INTEGER PRIMARY KEY, document_number VARCHAR(50))"))
        conn.execute(sa.text("CREATE TABLE suppliers (id INTEGER PRIMARY KEY, company_name VARCHAR(100))"))
        conn.execute(sa.text("CREATE TABLE products (id INTEGER PRIMARY KEY, name_en VARCHAR(100))"))
        conn.execute(
            sa.text(
                "CREATE TABLE purchase_orders (id INTEGER PRIMARY KEY, supplier_id INTEGER REFERENCES suppliers(id))"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE purchase_order_items ("
                "id INTEGER PRIMARY KEY, "
                "purchase_order_id INTEGER REFERENCES purchase_orders(id), "
                "product_id INTEGER REFERENCES products(id), "
                "qty_ordered NUMERIC(10,3) NOT NULL, "
                "qty_received NUMERIC(10,3))"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE permissions (id INTEGER PRIMARY KEY AUTOINCREMENT, code VARCHAR(100) UNIQUE, "
                'description VARCHAR(255), "group" VARCHAR(50), last_modified DATETIME)'
            )
        )
        conn.execute(sa.text("CREATE TABLE roles (id INTEGER PRIMARY KEY AUTOINCREMENT, name VARCHAR(50) UNIQUE)"))
        conn.execute(
            sa.text(
                "CREATE TABLE role_permissions ("
                "role_id INTEGER REFERENCES roles(id), "
                "permission_id INTEGER REFERENCES permissions(id), "
                "PRIMARY KEY (role_id, permission_id))"
            )
        )
        conn.execute(sa.text("INSERT INTO roles (id, name) VALUES (1, 'Admin'), (2, 'Storekeeper'), (3, 'Cashier')"))
        conn.execute(
            sa.text(
                'INSERT INTO permissions (id, code, description, "group") '
                "VALUES (1, 'purchase.create_grn', 'Create GRN', 'Purchase')"
            )
        )
        conn.execute(sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (2, 1)"))

        migration_path = (
            Config.BASE_DIR / "alembic" / "versions" / "c4d5e6f7a8b9_add_po_fields_and_create_po_permission.py"
        )
        spec = importlib.util.spec_from_file_location("migration_967", migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        ctx = MigrationContext.configure(conn)
        operations = Operations(ctx)
        migration.op = operations
        migration.upgrade()

        insp = sa.inspect(conn)
        assert {"notes", "cancel_reason"} <= {c["name"] for c in insp.get_columns("purchase_orders")}
        assert "expected_cost" in {c["name"] for c in insp.get_columns("purchase_order_items")}

        perm_id = conn.execute(sa.text("SELECT id FROM permissions WHERE code = 'purchase.create_po'")).scalar_one()
        granted_roles = {
            row[0]
            for row in conn.execute(
                sa.text("SELECT role_id FROM role_permissions WHERE permission_id = :pid"),
                {"pid": perm_id},
            ).fetchall()
        }
        assert granted_roles == {1, 2}

        migration.downgrade()
        insp = sa.inspect(conn)
        assert "notes" not in {c["name"] for c in insp.get_columns("purchase_orders")}
        assert "cancel_reason" not in {c["name"] for c in insp.get_columns("purchase_orders")}
        assert "expected_cost" not in {c["name"] for c in insp.get_columns("purchase_order_items")}
        assert (
            conn.execute(sa.text("SELECT id FROM permissions WHERE code = 'purchase.create_po'")).scalar_one_or_none()
            is None
        )
