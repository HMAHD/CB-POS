"""Regression tests for #1085: UnitService fail-closed auth, set_active API, and AuditLog."""

import json

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import AuditLog, Permission, Product, Role, Unit, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.unit_service import UnitService
from cbpos.core.utils.terminal_guard import CatalogReadOnlyError


def _make_user(db_session, username: str, perm_codes: list[str]) -> User:
    perms = []
    for code in perm_codes:
        perm = db_session.query(Permission).filter(Permission.code == code).first()
        if perm is None:
            perm = Permission(code=code, description=code)
            db_session.add(perm)
            db_session.flush()
        perms.append(perm)
    role = Role(name=f"Role_{username}", permissions=perms)
    db_session.add(role)
    db_session.flush()
    user = User(username=username, pin_hash=f"pin_{username}", role_id=role.id, is_active=True)
    db_session.add(user)
    db_session.flush()
    return user


def test_issue_1085_unit_set_active_audits_and_fails_closed_without_actor(db_session, monkeypatch):
    """UnitService mutations must fail closed without an actor, audit state changes, and guard read-only tills."""
    assert AuthService.get_current_user() is None

    # 1. Fail closed when neither acting_user_id nor current session user is set
    with pytest.raises(PermissionError, match=r"inventory\.edit"):
        UnitService.create(name="FailClosed", abbreviation="fc")

    editor = _make_user(db_session, "unit_editor_1085_reg", [Permissions.INVENTORY_EDIT])
    viewer = _make_user(db_session, "unit_viewer_1085_reg", [Permissions.INVENTORY_VIEW])

    unit = UnitService.create(name="Carton", abbreviation="ctn", decimal_places=0, acting_user_id=editor.id)

    with pytest.raises(PermissionError, match=r"inventory\.edit"):
        UnitService.update(unit.id, name="Carton2", abbreviation="ctn2", decimal_places=0)
    with pytest.raises(PermissionError, match=r"inventory\.edit"):
        UnitService.delete(unit.id)
    with pytest.raises(PermissionError, match=r"inventory\.edit"):
        UnitService.set_active(unit.id, False)

    # 2. User lacking inventory.edit must also be denied
    with pytest.raises(PermissionError, match=r"inventory\.edit"):
        UnitService.set_active(unit.id, False, acting_user_id=viewer.id)

    # 3. Deactivate writes unit_deactivated AuditLog
    deactivated = UnitService.set_active(unit.id, False, acting_user_id=editor.id)
    assert deactivated.is_active is False
    log_off = (
        db_session.query(AuditLog)
        .filter(AuditLog.action == "unit_deactivated", AuditLog.user_id == editor.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert log_off is not None
    details_off = json.loads(log_off.details)
    assert details_off["unit_id"] == unit.id
    assert details_off["is_active"] is False

    # 4. Reactivate writes unit_reactivated AuditLog
    reactivated = UnitService.set_active(unit.id, True, acting_user_id=editor.id)
    assert reactivated.is_active is True
    log_on = (
        db_session.query(AuditLog)
        .filter(AuditLog.action == "unit_reactivated", AuditLog.user_id == editor.id)
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert log_on is not None
    details_on = json.loads(log_on.details)
    assert details_on["unit_id"] == unit.id
    assert details_on["is_active"] is True

    # 5. delete() delegates through set_active and writes AuditLog
    UnitService.delete(unit.id, acting_user_id=editor.id)
    db_row = db_session.get(Unit, unit.id)
    assert db_row.is_active is False
    delete_logs = (
        db_session.query(AuditLog).filter(AuditLog.action == "unit_deactivated", AuditLog.user_id == editor.id).all()
    )
    assert len(delete_logs) == 2

    # 6. Reactivate, link a product, verify deactivation fails atomically
    UnitService.set_active(unit.id, True, acting_user_id=editor.id)
    product = Product(
        name_en="Carton Item",
        barcode="UNIT-1085-001",
        price=50,
        stock_qty=5,
        unit_id=unit.id,
    )
    db_session.add(product)
    db_session.flush()

    with pytest.raises(ValueError, match=r"Cannot delete: 1 product\(s\) use this unit\."):
        UnitService.set_active(unit.id, False, acting_user_id=editor.id)
    reloaded = db_session.get(Unit, unit.id)
    assert reloaded is not None and reloaded.is_active is True
    assert (
        db_session.query(AuditLog).filter(AuditLog.action == "unit_deactivated", AuditLog.user_id == editor.id).count()
        == 2
    )

    # 7. Till terminal read-only guard blocks set_active without mutating state or AuditLog
    audit_count_before = db_session.query(AuditLog).filter(AuditLog.user_id == editor.id).count()
    monkeypatch.setattr(ConfigService, "get", lambda k: "terminal" if k == "terminal_mode" else None)
    with pytest.raises(CatalogReadOnlyError):
        UnitService.set_active(unit.id, False, acting_user_id=editor.id)
    assert db_session.get(Unit, unit.id).is_active is True
    assert db_session.query(AuditLog).filter(AuditLog.user_id == editor.id).count() == audit_count_before
