"""Stock take users with real database grants and a detached login snapshot."""

from copy import deepcopy

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Role, User
from cbpos.core.services.auth_service import AuthService


def stock_user(session, name, codes=(Permissions.STOCK_TAKE_CREATE, Permissions.STOCK_TAKE_APPROVE)):
    grants = []
    for code in codes:
        grant = session.query(Permission).filter_by(code=code).first()
        grants.append(grant or Permission(code=code, description=code, group="Inventory"))
    user = User(username=name, pin_hash="hash", role=Role(name=name, permissions=grants))
    session.add(user)
    session.flush()
    AuthService._current_user = deepcopy(user)
    return user
