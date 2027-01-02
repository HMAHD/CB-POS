"""Regression tests for R21: AuthService.verify_admin_pin centralized helper."""

import pytest

from cbpos.core.models import Role, User
from cbpos.core.services.auth_service import AuthService


@pytest.fixture
def admin_and_cashier(db_session):
    role_admin = Role(name="Admin", access_level=0)
    role_super = Role(name="SuperOwner", access_level=9)
    role_cashier = Role(name="Cashier", access_level=1)

    admin_by_name = User(username="admin_name", pin_hash=AuthService.hash_pin("1111"), role=role_admin, is_active=True)
    admin_by_level = User(username="admin_lvl", pin_hash=AuthService.hash_pin("2222"), role=role_super, is_active=True)
    cashier = User(username="cashier_r21", pin_hash=AuthService.hash_pin("3333"), role=role_cashier, is_active=True)
    no_role = User(username="orphan_r21", pin_hash=AuthService.hash_pin("4444"), role=None, is_active=True)

    db_session.add_all([role_admin, role_super, role_cashier, admin_by_name, admin_by_level, cashier, no_role])
    db_session.commit()
    yield admin_by_name, admin_by_level, cashier, no_role
    AuthService._current_user = None


@pytest.mark.domain
def test_issue_1115_r21_verify_admin_pin_matrix(db_session, admin_and_cashier):
    admin_by_name, admin_by_level, cashier, _no_role = admin_and_cashier

    AuthService.login("3333")
    assert AuthService.get_current_user().id == cashier.id

    # Invalid PIN returns None
    assert AuthService.verify_admin_pin("9999") is None

    # Cashier (non-admin) returns None
    assert AuthService.verify_admin_pin("3333") is None

    # User with no role returns None
    assert AuthService.verify_admin_pin("4444") is None

    # Admin by role name returns detached User with role loaded
    u1 = AuthService.verify_admin_pin("1111")
    assert u1 is not None and u1.id == admin_by_name.id
    assert u1.role.name == "Admin"

    # Admin by access_level >= 9 returns detached User with role loaded
    u2 = AuthService.verify_admin_pin("2222")
    assert u2 is not None and u2.id == admin_by_level.id
    assert u2.role.access_level == 9

    # Current logged-in session MUST remain unchanged
    assert AuthService.get_current_user().id == cashier.id
