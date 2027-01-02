"""Domain regression tests for T21: atomic bulk role permission updates."""

from unittest.mock import patch

import pytest

from cbpos.core.models import AuditLog, Permission, Role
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
