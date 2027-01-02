"""Domain regression tests for V02: creating users respects is_active."""

from cbpos.core.models import AuditLog, Permission, Role, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.user_service import UserService


def test_v02_create_user_inactive_persists_and_stays_out_of_active_auth(db_session):
    """Creating a user with is_active=False persists inactive state and blocks PIN login."""
    perm = Permission(code="v02.sales")
    role = Role(name="V02Cashier", permissions=[perm])
    db_session.add_all([perm, role])
    db_session.commit()

    assert UserService.create_user("v02_inactive", "4321", role.id, is_active=False) is True
    assert UserService.create_user("v02_active", "4322", role.id, is_active=True) is True

    db_session.expire_all()
    inactive = db_session.query(User).filter_by(username="v02_inactive").one()
    active = db_session.query(User).filter_by(username="v02_active").one()
    assert inactive.is_active is False
    assert active.is_active is True

    # Inactive accounts must not appear in active PIN lookups or authenticate
    assert AuthService.is_pin_in_use("4321") is False
    assert AuthService.is_pin_in_use("4322") is True
    assert AuthService.login("4321") is None

    # AuditLog records is_active state on creation
    logs = db_session.query(AuditLog).filter_by(action="CREATE_USER").all()
    details = "\n".join(log.details or "" for log in logs)
    assert "v02_inactive (is_active=False)" in details
    assert "v02_active (is_active=True)" in details
