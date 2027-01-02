"""Domain regression tests for T21: atomic bulk role permission updates."""

from unittest.mock import patch

import pytest

from cbpos.core.models import AuditLog, Permission, Role, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.permission_service import PermissionService


def test_t21_update_roles_permissions_rolls_back_all_roles_on_midway_failure(db_session):
    """If updating the second role fails midway, the first role's changes and audit logs roll back."""
    p1 = Permission(code="t21.perm_one", description="One", group="Sales")
    p2 = Permission(code="t21.perm_two", description="Two", group="Sales")
    role_a = Role(name="T21RoleA", permissions=[p1])
    role_b = Role(name="T21RoleB", permissions=[p2])
    db_session.add_all([p1, p2, role_a, role_b])
    db_session.commit()

    audit_before = db_session.query(AuditLog).filter_by(action="UPDATE_PERMISSIONS").count()

    orig_apply = PermissionService._apply_role_permissions
    call_count = 0

    def fail_on_second(session, role_id, permission_ids, *args, **kwargs):
        nonlocal call_count
        call_count += 1
        result = orig_apply(session, role_id, permission_ids, *args, **kwargs)
        if call_count == 2:
            raise RuntimeError("injected midway failure")
        return result

    with (
        patch.object(AuthService, "get_current_user", return_value=None),
        patch.object(PermissionService, "_apply_role_permissions", side_effect=fail_on_second),
        pytest.raises(RuntimeError, match="injected midway failure"),
    ):
        PermissionService.update_roles_permissions(
            {
                role_a.id: [p1.id, p2.id],
                role_b.id: [p1.id],
            }
        )

    db_session.expire_all()
    assert {p.code for p in db_session.get(Role, role_a.id).permissions} == {"t21.perm_one"}
    assert {p.code for p in db_session.get(Role, role_b.id).permissions} == {"t21.perm_two"}
    assert db_session.query(AuditLog).filter_by(action="UPDATE_PERMISSIONS").count() == audit_before


def test_update_roles_permissions_missing_role_raises_and_rolls_back(db_session):
    """A missing role_id in a bulk update raises ValueError and rolls back earlier valid updates."""
    p1 = Permission(code="t21.missing_p1", description="One", group="Sales")
    p2 = Permission(code="t21.missing_p2", description="Two", group="Sales")
    role_a = Role(name="T21MissingRoleA", permissions=[p1])
    db_session.add_all([p1, p2, role_a])
    db_session.commit()

    audit_before = db_session.query(AuditLog).filter_by(action="UPDATE_PERMISSIONS").count()

    with (
        patch.object(AuthService, "get_current_user", return_value=None),
        pytest.raises(ValueError, match="role_not_found:999999"),
    ):
        PermissionService.update_roles_permissions(
            {
                role_a.id: [p1.id, p2.id],
                999999: [],
            }
        )

    db_session.expire_all()
    assert {p.code for p in db_session.get(Role, role_a.id).permissions} == {"t21.missing_p1"}
    assert db_session.query(AuditLog).filter_by(action="UPDATE_PERMISSIONS").count() == audit_before


def test_update_roles_permissions_rejects_missing_or_inactive_actor(db_session):
    """Unknown or inactive acting_user_id fails closed without modifying role permissions."""
    p1 = Permission(code="t21.actor_p1", description="One", group="Sales")
    role = Role(name="T21ActorRole", permissions=[p1])
    db_session.add_all([p1, role])
    db_session.flush()

    inactive_user = User(
        username="t21_inactive_actor",
        pin_hash=AuthService.hash_pin("1234"),
        role_id=role.id,
        is_active=False,
    )
    db_session.add(inactive_user)
    db_session.commit()

    with pytest.raises(ValueError, match="invalid_acting_user"):
        PermissionService.update_roles_permissions({role.id: []}, acting_user_id=999999)

    with pytest.raises(ValueError, match="invalid_acting_user"):
        PermissionService.update_roles_permissions({role.id: []}, acting_user_id=inactive_user.id)

    db_session.expire_all()
    assert {p.code for p in db_session.get(Role, role.id).permissions} == {"t21.actor_p1"}


def test_update_roles_permissions_enforces_active_session_non_admin_when_actor_omitted(db_session):
    """Omitting acting_user_id while logged in as a non-admin cannot bypass permission checks."""
    p_sales = Permission(code="t21.bypass_sales", description="Sales", group="Sales")
    actor_role = Role(name="T21NoManageRoles", permissions=[p_sales])
    target_role = Role(name="T21TargetBypass", permissions=[p_sales])
    db_session.add_all([p_sales, actor_role, target_role])
    db_session.flush()

    non_admin = User(
        username="t21_non_admin_bypass",
        pin_hash=AuthService.hash_pin("1234"),
        role_id=actor_role.id,
        is_active=True,
    )
    db_session.add(non_admin)
    db_session.commit()

    with (
        patch.object(AuthService, "get_current_user", return_value=non_admin),
        pytest.raises(ValueError, match="permission_denied"),
    ):
        PermissionService.update_roles_permissions({target_role.id: []})

    db_session.expire_all()
    assert {p.code for p in db_session.get(Role, target_role.id).permissions} == {"t21.bypass_sales"}
