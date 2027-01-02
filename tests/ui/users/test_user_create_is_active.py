"""UI regression tests for V02: UserDialog passes is_active checkbox state on creation."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cbpos.core.models import Permission, Role, User
from cbpos.core.services.auth_service import AuthService
from cbpos.ui.dialogs.user_dialog import UserDialog
from cbpos.ui.views.user_view import UserView

pytestmark = pytest.mark.usefixtures("qapp")


def test_v02_user_dialog_creates_inactive_and_active_users(db_session, qtbot, monkeypatch):
    """Unchecking Active in Add User creates an inactive account; leaving it checked creates an active one."""
    perm = Permission(code="v02ui.sales")
    role = Role(name="V02UIRole", permissions=[perm])
    db_session.add_all([perm, role])
    db_session.commit()

    admin_like = SimpleNamespace(id=None, username="tester", role=SimpleNamespace(name="Admin"), role_id=role.id)
    monkeypatch.setattr(AuthService, "get_current_user", lambda: admin_like)

    # Create inactive user
    dlg_inactive = UserDialog()
    qtbot.addWidget(dlg_inactive)
    dlg_inactive.txt_username.setText("new_inactive_ui")
    dlg_inactive.txt_pin.setText("6101")
    dlg_inactive.cmb_role.setCurrentIndex(dlg_inactive.cmb_role.findData(role.id))
    dlg_inactive.chk_active.setChecked(False)
    with patch.object(dlg_inactive, "accept") as mock_accept:
        dlg_inactive.save()
        mock_accept.assert_called_once()

    # Create active user
    dlg_active = UserDialog()
    qtbot.addWidget(dlg_active)
    dlg_active.txt_username.setText("new_active_ui")
    dlg_active.txt_pin.setText("6102")
    dlg_active.cmb_role.setCurrentIndex(dlg_active.cmb_role.findData(role.id))
    dlg_active.chk_active.setChecked(True)
    with patch.object(dlg_active, "accept") as mock_accept:
        dlg_active.save()
        mock_accept.assert_called_once()

    db_session.expire_all()
    u_inactive = db_session.query(User).filter_by(username="new_inactive_ui").one()
    u_active = db_session.query(User).filter_by(username="new_active_ui").one()
    assert u_inactive.is_active is False
    assert u_active.is_active is True

    # Verify reloaded UserView table reflects both statuses accurately
    view = UserView()
    qtbot.addWidget(view)
    view.load_users()
    rows = {view.table.item(r, 1).text(): view.table.item(r, 3).text() for r in range(view.table.rowCount())}
    assert rows["new_inactive_ui"] == "Inactive"
    assert rows["new_active_ui"] == "Active"
