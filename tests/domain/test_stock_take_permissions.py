from decimal import Decimal
from types import SimpleNamespace

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Product, StockMovement, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.stock_count_service import StockCountService as Counts
from tests.helpers.stock_take import stock_user


@pytest.fixture
def draft(db_session):
    owner = stock_user(db_session, "owner")
    product = Product(name_en="Bar", barcode="A123", price=Decimal(1), stock_qty=Decimal(5))
    db_session.add(product)
    db_session.flush()
    count = Counts.create_stock_count(owner.id)
    item = Counts.add_single_item(count.id, product.id)
    Counts.update_count(item.id, Decimal(3))
    return count.id, item.id, product.id


@pytest.mark.parametrize("actor", ["missing", "roleless", "inactive", "viewer"])
def test_create_requires_active_creator(db_session, actor):
    user_id = -1
    if actor == "roleless":
        user = User(username=actor, pin_hash="hash")
        db_session.add(user)
        db_session.flush()
        user_id = user.id
    elif actor != "missing":
        user = stock_user(
            db_session, actor, [Permissions.STOCK_TAKE_VIEW if actor == "viewer" else Permissions.STOCK_TAKE_CREATE]
        )
        user.is_active = actor != "inactive"
        db_session.flush()
        user_id = user.id
    AuthService._current_user = SimpleNamespace(id=user_id)
    with pytest.raises(PermissionError):
        Counts.create_stock_count(user_id)


@pytest.mark.parametrize(
    "action",
    [
        "add_all_products",
        "add_single_item",
        "update_count",
        "increment_count",
        "remove_item",
        "finalize_count",
        "void_stock_count",
    ],
)
def test_viewer_cannot_change_another_users_draft(db_session, draft, action):
    count, item, product = draft
    stock_user(db_session, "viewer", [Permissions.STOCK_TAKE_VIEW])
    args = {
        "add_single_item": (count, product),
        "update_count": (item, Decimal(2)),
        "increment_count": (item, Decimal(1)),
        "remove_item": (item,),
    }
    with pytest.raises(PermissionError):
        getattr(Counts, action)(*args.get(action, (count,)))


def test_missing_session_cannot_inherit_draft_owner(draft):
    AuthService._current_user = None
    with pytest.raises(PermissionError):
        Counts.finalize_count(draft[0])


@pytest.mark.parametrize("code", [Permissions.STOCK_TAKE_VIEW, Permissions.STOCK_TAKE_CREATE])
def test_approval_requires_separate_grant(db_session, draft, code):
    count, _, product = draft
    Counts.finalize_count(count)
    user = stock_user(db_session, "unauthorized", [code])
    with pytest.raises(PermissionError):
        Counts.approve_and_apply(count, user.id)
    assert Counts.get_stock_count(count).status == "COUNTED"
    assert db_session.get(Product, product).stock_qty == Decimal(5)
    assert db_session.query(StockMovement).count() == 0


def test_viewer_cannot_pass_another_users_id_to_approve(db_session, draft):
    count, _, _ = draft
    Counts.finalize_count(count)
    owner_id = AuthService.get_current_user().id
    stock_user(db_session, "viewer", [Permissions.STOCK_TAKE_VIEW])
    with pytest.raises(PermissionError):
        Counts.approve_and_apply(count, owner_id)


def test_revoked_manager_permission_is_rechecked_before_write(db_session, draft, monkeypatch):
    manager = AuthService.get_current_user()
    stock_user(db_session, "viewer", [Permissions.STOCK_TAKE_VIEW])
    monkeypatch.setattr("cbpos.core.utils.permission_helper._override_handler", lambda *a: manager)
    role = db_session.get(User, manager.id).role
    role.permissions.clear()
    db_session.flush()
    with pytest.raises(PermissionError):
        Counts.void_stock_count(draft[0], override_parent=object())


def test_viewer_cannot_supply_unissued_manager_authorization(db_session, draft):
    manager = AuthService.get_current_user()
    viewer = stock_user(db_session, "viewer", [Permissions.STOCK_TAKE_VIEW])
    forged = SimpleNamespace(operator_id=viewer.id, approver_id=manager.id, permission=Permissions.STOCK_TAKE_CREATE)
    with pytest.raises(PermissionError):
        Counts.finalize_count(draft[0], authorization=forged)


def test_manager_authorization_expires_at_end_of_draft_action(db_session, draft, monkeypatch):
    manager = AuthService.get_current_user()
    stock_user(db_session, "viewer", [Permissions.STOCK_TAKE_VIEW])
    monkeypatch.setattr("cbpos.core.utils.permission_helper._override_handler", lambda *a: manager)
    with Counts.authorize_draft(None) as grant:
        Counts.update_count(draft[1], Decimal(2), authorization=grant)
    with pytest.raises(PermissionError):
        Counts.finalize_count(draft[0], authorization=grant)
