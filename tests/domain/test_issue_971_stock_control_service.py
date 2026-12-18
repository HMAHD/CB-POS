"""Domain tests for #971 (UM-5 Stock Control service seams)."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import AuditLog, InventoryLog, Permission, Product, ProductBatch, Role, Supplier, User
from cbpos.core.services.inventory_service import InventoryService
from cbpos.core.services.stock_service import StockService


def _user_with_perms(db_session, username: str, perm_codes: list[str]) -> User:
    perms = []
    for code in perm_codes:
        perm = db_session.query(Permission).filter_by(code=code).first() or Permission(code=code)
        perms.append(perm)
    role = Role(name=f"Role_{username}", permissions=perms)
    user = User(username=username, pin_hash="hash", role=role)
    db_session.add_all([*perms, role, user])
    db_session.flush()
    return user


def test_issue_971_reorder_rows_grouped_alphabetically_unassigned_last(db_session):
    sup_z = Supplier(company_name="Zeta Supplies")
    sup_a = Supplier(company_name="Alpha Distributors")
    db_session.add_all([sup_z, sup_a])
    db_session.flush()

    p_unassigned = Product(
        name_en="Orphan Sugar",
        barcode="GRP-001",
        price=Decimal("200.00"),
        cost=Decimal("120.00"),
        stock_qty=Decimal("1.000"),
        reorder_point=Decimal("5.000"),
        preferred_qty=Decimal("15.000"),
    )
    p_z = Product(
        name_en="Zeta Soap",
        barcode="GRP-002",
        price=Decimal("100.00"),
        cost=Decimal("70.00"),
        stock_qty=Decimal("2.000"),
        reorder_point=Decimal("4.000"),
        preferred_qty=Decimal("10.000"),
        default_supplier_id=sup_z.id,
    )
    p_a_second = Product(
        name_en="Alpha Tea",
        barcode="GRP-003",
        price=Decimal("300.00"),
        cost=Decimal("210.00"),
        stock_qty=Decimal("3.000"),
        reorder_point=Decimal("8.000"),
        preferred_qty=Decimal("20.000"),
        default_supplier_id=sup_a.id,
    )
    p_a_first = Product(
        name_en="Alpha Coffee",
        barcode="GRP-004",
        price=Decimal("400.00"),
        cost=Decimal("290.00"),
        stock_qty=Decimal("0.000"),
        reorder_point=Decimal("6.000"),
        preferred_qty=Decimal("12.000"),
        default_supplier_id=sup_a.id,
    )
    db_session.add_all([p_unassigned, p_z, p_a_second, p_a_first])
    db_session.commit()

    rows = StockService.get_reorder_rows()
    subset = [r for r in rows if r.barcode.startswith("GRP-")]
    assert [r.barcode for r in subset] == ["GRP-004", "GRP-003", "GRP-002", "GRP-001"]
    assert subset[0].cost == Decimal("290.00")


def test_issue_971_list_adjustments_filters_search_and_reason(db_session):
    user = _user_with_perms(db_session, "adj_lister_971", [Permissions.INVENTORY_STOCK_ADJUST])
    p1 = Product(
        name_en="Broken Glass",
        barcode="ADJ-1001",
        price=Decimal("500.00"),
        cost=Decimal("250.00"),
        stock_qty=Decimal("10.000"),
    )
    p2 = Product(
        name_en="Expired Milk",
        barcode="ADJ-1002",
        price=Decimal("300.00"),
        cost=Decimal("200.00"),
        stock_qty=Decimal("5.000"),
        tracks_batches=True,
    )
    db_session.add_all([p1, p2])
    db_session.flush()

    batch = ProductBatch(
        product_id=p2.id,
        batch_no="LOT-971",
        qty_on_hand=Decimal("5.000"),
        cost=Decimal("200.00"),
    )
    db_session.add(batch)
    db_session.flush()

    now = datetime.now()
    log1 = InventoryLog(
        product_id=p1.id,
        qty_change=Decimal("-2.000"),
        new_qty=Decimal("8.000"),
        reason="DAMAGED: Cracked in storage",
        user_id=user.id,
        timestamp=now - timedelta(minutes=10),
    )
    log2 = InventoryLog(
        product_id=p2.id,
        qty_change=Decimal("-1.000"),
        new_qty=Decimal("4.000"),
        reason="EXPIRED",
        user_id=user.id,
        timestamp=now,
        batch_id=batch.id,
    )
    db_session.add_all([log1, log2])
    db_session.commit()

    svc = InventoryService()
    all_rows = svc.list_adjustments()
    ids = [r.id for r in all_rows]
    assert ids.index(log2.id) < ids.index(log1.id)
    milk_row = next(r for r in all_rows if r.id == log2.id)
    assert milk_row.batch_label == "LOT-971"
    assert milk_row.username == user.username

    damaged_rows = svc.list_adjustments(reason="DAMAGED")
    assert [r.id for r in damaged_rows] == [log1.id]

    search_rows = svc.list_adjustments(search="Cracked")
    assert [r.id for r in search_rows] == [log1.id]


def test_issue_971_update_reorder_levels_permission_validation_and_audit(db_session):
    no_perm_user = _user_with_perms(db_session, "viewer_971", [Permissions.INVENTORY_VIEW])
    editor_user = _user_with_perms(db_session, "editor_971", [Permissions.INVENTORY_EDIT])
    product = Product(
        name_en="Adjustable Flour",
        barcode="RDL-971",
        price=Decimal("250.00"),
        cost=Decimal("180.00"),
        stock_qty=Decimal("3.000"),
        reorder_point=Decimal("5.000"),
        preferred_qty=Decimal("20.000"),
    )
    db_session.add(product)
    db_session.commit()

    svc = InventoryService()

    with pytest.raises(PermissionError):
        svc.update_reorder_levels(
            product.id,
            reorder_point=Decimal("10.000"),
            preferred_qty=Decimal("30.000"),
            user_id=no_perm_user.id,
        )

    with pytest.raises(ValueError):
        svc.update_reorder_levels(
            product.id,
            reorder_point=Decimal("-1.000"),
            preferred_qty=Decimal("30.000"),
            user_id=editor_user.id,
        )

    updated = svc.update_reorder_levels(
        product.id,
        reorder_point=Decimal("12.000"),
        preferred_qty=Decimal("40.000"),
        user_id=editor_user.id,
    )
    assert updated.reorder_point == Decimal("12.000")
    assert updated.preferred_qty == Decimal("40.000")

    audit = (
        db_session.query(AuditLog)
        .filter_by(user_id=editor_user.id, action="REORDER_LEVEL_UPDATE")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None
    assert "RDL-971" in audit.details
    assert "12.000" in audit.details
    assert "40.000" in audit.details
