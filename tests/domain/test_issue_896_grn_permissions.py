from datetime import datetime
from decimal import Decimal

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.models import (
    AuditLog,
    Permission,
    Product,
    Purchase,
    Role,
    StockMovement,
    Supplier,
    SupplierLedgerEntry,
    User,
)
from cbpos.core.services.purchase_service import GrnLine, GrnRequest, PurchaseService
from cbpos.core.services.supplier_service import SupplierService

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return str(_counter)


@pytest.fixture
def supplier(db_session):
    s = Supplier(company_name=f"Test Supplier {_uid()}")
    db_session.add(s)
    db_session.commit()
    return s


@pytest.fixture
def product(db_session):
    p = Product(
        name_en=f"Test Product {_uid()}",
        barcode=f"BAR{_uid()}",
        price=Decimal("150.00"),
        cost=Decimal("100.00"),
        stock_qty=Decimal("10"),
    )
    db_session.add(p)
    db_session.commit()
    return p


@pytest.fixture
def unprivileged_user(db_session):
    uid = _uid()
    p = Permission(code=f"dummy_{uid}", description="dummy", group="Sales")
    role = Role(name=f"Role_{uid}", permissions=[p])
    user = User(username=f"user_{uid}", pin_hash="hash", role=role)
    db_session.add_all([p, role, user])
    db_session.commit()
    return user


@pytest.fixture
def privileged_user(db_session):
    uid = _uid()
    p_grn = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_CREATE_GRN).first()
    if not p_grn:
        p_grn = Permission(
            code=Permissions.PURCHASE_CREATE_GRN,
            description="Create GRN",
            group="Purchase",
        )
        db_session.add(p_grn)

    p_sup = db_session.query(Permission).filter_by(code="suppliers.manage").first()
    if not p_sup:
        p_sup = Permission(
            code="suppliers.manage",
            description="Manage Suppliers",
            group="Purchase",
        )
        db_session.add(p_sup)

    role = Role(name=f"PrivRole_{uid}", permissions=[p_grn, p_sup])
    user = User(username=f"priv_user_{uid}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.commit()
    return user


def test_issue_896_receive_goods_requires_permission(db_session, supplier, product, unprivileged_user, privileged_user):
    """Calling receive_goods with a user lacking purchase.create_grn raises PermissionError."""
    req_denied = GrnRequest(
        supplier_id=supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no=f"INV-{_uid()}",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=product.id, qty=Decimal("5"), unit_cost=Decimal("100.00"))],
        user_id=unprivileged_user.id,
    )

    with pytest.raises(PermissionError) as exc_info:
        PurchaseService.receive_goods(req_denied)
    assert "purchase.create_grn" in str(exc_info.value)

    # With privileged user, receive_goods succeeds
    req_allowed = GrnRequest(
        supplier_id=supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no=f"INV-{_uid()}",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=product.id, qty=Decimal("5"), unit_cost=Decimal("100.00"))],
        user_id=privileged_user.id,
    )
    purchase = PurchaseService.receive_goods(req_allowed)
    assert purchase is not None
    assert purchase.document_number is not None

    # With unprivileged user but supervisor override (approved_by=privileged_user.id), it succeeds
    req_override = GrnRequest(
        supplier_id=supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no=f"INV-{_uid()}",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=product.id, qty=Decimal("5"), unit_cost=Decimal("100.00"))],
        user_id=unprivileged_user.id,
        approved_by=privileged_user.id,
    )
    purchase_ovr = PurchaseService.receive_goods(req_override)
    assert purchase_ovr is not None


def test_issue_896_supplier_crud_requires_suppliers_manage(db_session, unprivileged_user, privileged_user):
    """SupplierService mutators require suppliers.manage when an acting user is provided."""
    # 1. create_supplier without permission fails
    with pytest.raises(PermissionError) as exc_info:
        SupplierService.create_supplier(
            company_name=f"Denied Supplier {_uid()}",
            acting_user_id=unprivileged_user.id,
        )
    assert "suppliers.manage" in str(exc_info.value)

    # 2. create_supplier with permission succeeds
    sup = SupplierService.create_supplier(
        company_name=f"Allowed Supplier {_uid()}",
        acting_user_id=privileged_user.id,
    )
    assert sup.id is not None

    # 3. update_supplier without permission fails
    with pytest.raises(PermissionError) as exc_info:
        SupplierService.update_supplier(
            supplier_id=sup.id,
            company_name=f"Updated Denied {_uid()}",
            acting_user_id=unprivileged_user.id,
        )
    assert "suppliers.manage" in str(exc_info.value)

    # 4. update_supplier with permission succeeds
    updated = SupplierService.update_supplier(
        supplier_id=sup.id,
        company_name=f"Updated Allowed {_uid()}",
        acting_user_id=privileged_user.id,
    )
    assert updated.company_name.startswith("Updated Allowed")

    # 5. deactivate without permission fails
    with pytest.raises(PermissionError) as exc_info:
        SupplierService.update_supplier(
            supplier_id=sup.id,
            is_active=False,
            acting_user_id=unprivileged_user.id,
        )
    assert "suppliers.manage" in str(exc_info.value)


def test_receive_goods_fails_closed_when_user_id_is_none(db_session, supplier, product):
    """receive_goods must deny requests with no acting/approving user."""
    req = GrnRequest(
        supplier_id=supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no=f"INV-NONE-{_uid()}",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=product.id, qty=Decimal("2"), unit_cost=Decimal("50.00"))],
        user_id=None,  # type: ignore[arg-type]
    )
    with pytest.raises(PermissionError, match=Permissions.PURCHASE_CREATE_GRN):
        PurchaseService.receive_goods(req)


def test_commit_purchase_requires_grn_permission_even_without_duplicates(
    db_session, supplier, product, unprivileged_user, privileged_user
):
    """Legacy commit_purchase must reject unauthorized users even when no duplicate exists."""
    draft = PurchaseService.create_purchase(supplier.id, f"INV-LEG-PERM-{_uid()}", unprivileged_user.id)
    with pytest.raises(PermissionError, match=Permissions.PURCHASE_CREATE_GRN):
        PurchaseService.commit_purchase(
            draft.id,
            [{"product_id": product.id, "qty": Decimal("3"), "cost": Decimal("50.00")}],
        )

    # Succeeds when an authorized approver is explicitly supplied
    committed = PurchaseService.commit_purchase(
        draft.id,
        [{"product_id": product.id, "qty": Decimal("3"), "cost": Decimal("50.00")}],
        approved_by_user_id=privileged_user.id,
    )
    assert committed.status == "COMPLETED"


def _make_grn_approver(db_session):
    uid = _uid()
    p_grn = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_CREATE_GRN).first()
    if not p_grn:
        p_grn = Permission(code=Permissions.PURCHASE_CREATE_GRN, description="Create GRN", group="Purchase")
        db_session.add(p_grn)
    role = Role(name=f"SplitApproverRole_{uid}", permissions=[p_grn])
    user = User(username=f"split_approver_{uid}", pin_hash="hash", role=role, is_active=True)
    db_session.add_all([role, user])
    db_session.commit()
    return user


def _grn_state_snapshot(db_session, supplier_id: int, product_id: int) -> dict:
    db_session.expire_all()
    product = db_session.get(Product, product_id)
    supplier = db_session.get(Supplier, supplier_id)
    return {
        "purchase_count": db_session.query(Purchase).filter_by(supplier_id=supplier_id).count(),
        "completed_count": (
            db_session.query(Purchase).filter_by(supplier_id=supplier_id, status=DocumentStatus.COMPLETED).count()
        ),
        "stock_qty": product.stock_qty,
        "payable": supplier.current_payable,
        "movement_count": db_session.query(StockMovement).filter_by(product_id=product_id).count(),
        "ledger_count": db_session.query(SupplierLedgerEntry).filter_by(supplier_id=supplier_id).count(),
    }


def _invalidate_actor(db_session, case: str, operator: User, approver: User) -> int:
    if case == "approver_disabled":
        approver.is_active = False
        db_session.commit()
        return approver.id
    if case == "operator_disabled":
        operator.is_active = False
        db_session.commit()
        return approver.id
    if case == "approver_revoked":
        approver.role.permissions = [p for p in approver.role.permissions if p.code != Permissions.PURCHASE_CREATE_GRN]
        db_session.commit()
        return approver.id
    if case == "approver_missing":
        return 999999
    raise ValueError(f"Unknown case: {case}")


@pytest.mark.parametrize(
    "case",
    ["approver_disabled", "operator_disabled", "approver_revoked", "approver_missing"],
)
def test_issue_1151_receive_goods_revalidates_actors(
    db_session, supplier, product, unprivileged_user, privileged_user, case
):
    """receive_goods must reject disabled/missing operators and disabled/revoked/missing approvers."""
    approver_id = _invalidate_actor(db_session, case, unprivileged_user, privileged_user)
    before = _grn_state_snapshot(db_session, supplier.id, product.id)

    req = GrnRequest(
        supplier_id=supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no=f"REV-DIRECT-{_uid()}",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product.id, Decimal("5"), Decimal("100.00"))],
        user_id=unprivileged_user.id,
        approved_by=approver_id,
    )
    with pytest.raises(PermissionError, match=Permissions.PURCHASE_CREATE_GRN):
        PurchaseService.receive_goods(req)

    assert _grn_state_snapshot(db_session, supplier.id, product.id) == before


@pytest.mark.parametrize(
    "case",
    ["approver_disabled", "operator_disabled", "approver_revoked", "approver_missing"],
)
def test_issue_1151_commit_purchase_revalidates_actors(
    db_session, supplier, product, unprivileged_user, privileged_user, case
):
    """commit_purchase must reject disabled/missing operators and disabled/revoked/missing approvers."""
    draft = PurchaseService.create_purchase(supplier.id, f"REV-DRAFT-{_uid()}", unprivileged_user.id)
    approver_id = _invalidate_actor(db_session, case, unprivileged_user, privileged_user)
    before = _grn_state_snapshot(db_session, supplier.id, product.id)

    with pytest.raises(PermissionError, match=Permissions.PURCHASE_CREATE_GRN):
        PurchaseService.commit_purchase(
            draft.id,
            [{"product_id": product.id, "qty": Decimal("5"), "cost": Decimal("100.00")}],
            approved_by_user_id=approver_id,
        )

    assert _grn_state_snapshot(db_session, supplier.id, product.id) == before
    assert db_session.get(Purchase, draft.id).status == DocumentStatus.DRAFT


@pytest.mark.parametrize(
    "case",
    ["approver_disabled", "operator_disabled", "approver_revoked", "approver_missing"],
)
def test_issue_1151_receive_goods_split_delivery_revalidates_actors(
    db_session, supplier, product, unprivileged_user, privileged_user, case
):
    """Split delivery via receive_goods must revalidate operator and split approver inside posting tx."""
    inv = f"REV-SPLIT-{_uid()}"
    first = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no=inv,
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product.id, Decimal("2"), Decimal("100.00"))],
            user_id=privileged_user.id,
        )
    )
    split_approver = _make_grn_approver(db_session)
    # Keep entry-level approver active for approver_* cases so we specifically exercise split approval check.
    entry_approver_id = privileged_user.id
    split_approver_id = _invalidate_actor(db_session, case, unprivileged_user, split_approver)
    before = _grn_state_snapshot(db_session, supplier.id, product.id)

    req = GrnRequest(
        supplier_id=supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no=inv,
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product.id, Decimal("3"), Decimal("100.00"))],
        user_id=unprivileged_user.id,
        approved_by=entry_approver_id,
        reviewed_purchase_ids=(first.id,),
        split_reason="Second delivery truck",
        approved_by_user_id=split_approver_id,
    )
    with pytest.raises(PermissionError, match=Permissions.PURCHASE_CREATE_GRN):
        PurchaseService.receive_goods(req)

    assert _grn_state_snapshot(db_session, supplier.id, product.id) == before


@pytest.mark.parametrize(
    "case",
    ["approver_disabled", "operator_disabled", "approver_revoked", "approver_missing"],
)
def test_issue_1151_commit_purchase_split_delivery_revalidates_actors(
    db_session, supplier, product, unprivileged_user, privileged_user, case
):
    """Split delivery via commit_purchase must revalidate operator and split approver inside posting tx."""
    inv = f"REV-DRAFT-SPLIT-{_uid()}"
    first = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no=inv,
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product.id, Decimal("2"), Decimal("100.00"))],
            user_id=privileged_user.id,
        )
    )
    draft = PurchaseService.create_purchase(supplier.id, inv, unprivileged_user.id)
    split_approver = _make_grn_approver(db_session)
    approver_id = _invalidate_actor(db_session, case, unprivileged_user, split_approver)
    before = _grn_state_snapshot(db_session, supplier.id, product.id)

    with pytest.raises(PermissionError, match=Permissions.PURCHASE_CREATE_GRN):
        PurchaseService.commit_purchase(
            draft.id,
            [{"product_id": product.id, "qty": Decimal("3"), "cost": Decimal("100.00")}],
            reviewed_purchase_ids=(first.id,),
            split_reason="Second delivery draft",
            approved_by_user_id=approver_id,
        )

    assert _grn_state_snapshot(db_session, supplier.id, product.id) == before
    assert db_session.get(Purchase, draft.id).status == DocumentStatus.DRAFT


def test_issue_1151_audit_log_binds_operator_and_approver_ids(
    db_session, supplier, product, unprivileged_user, privileged_user
):
    """COMMIT_PURCHASE and SPLIT_PURCHASE_DELIVERY audit rows must bind operator and approver IDs."""
    inv = f"REV-AUDIT-{_uid()}"
    first = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no=inv,
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product.id, Decimal("2"), Decimal("100.00"))],
            user_id=unprivileged_user.id,
            approved_by=privileged_user.id,
        )
    )
    split_approver = _make_grn_approver(db_session)
    second = PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no=inv,
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product.id, Decimal("3"), Decimal("100.00"))],
            user_id=unprivileged_user.id,
            approved_by=privileged_user.id,
            reviewed_purchase_ids=(first.id,),
            split_reason="Second truck verified",
            approved_by_user_id=split_approver.id,
        )
    )

    commit_logs = db_session.query(AuditLog).filter_by(action="COMMIT_PURCHASE").order_by(AuditLog.id.asc()).all()
    assert len(commit_logs) == 2
    assert f"operator_user_id={unprivileged_user.id}" in commit_logs[0].details
    assert f"approver_user_id={privileged_user.id}" in commit_logs[0].details
    assert commit_logs[0].user_id == unprivileged_user.id

    assert f"operator_user_id={unprivileged_user.id}" in commit_logs[1].details
    assert f"approver_user_id={split_approver.id}" in commit_logs[1].details
    assert second.delivery_ordinal == 2

    split_logs = db_session.query(AuditLog).filter_by(action="SPLIT_PURCHASE_DELIVERY").all()
    assert len(split_logs) == 1
    assert f'"operator_user_id": {unprivileged_user.id}' in split_logs[0].details
    assert f'"approver_user_id": {split_approver.id}' in split_logs[0].details
