"""UI regression tests for T13: SettingsView reloads persisted values on user/session change."""

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Role, User
from cbpos.core.services.config_service import ConfigService
from cbpos.ui.views.settings_view import SettingsView


def test_t13_settings_view_reloads_on_user_change(db_session, qtbot):
    """Unsaved edits from User A are discarded when set_user switches to User B."""
    perm = Permission(code=Permissions.ADMIN_SETTINGS)
    role = Role(name="T13SettingsRole", permissions=[perm])
    user_a = User(username="t13_s_a", pin_hash="ha", role=role, is_active=True)
    user_b = User(username="t13_s_b", pin_hash="hb", role=role, is_active=True)
    db_session.add_all([perm, role, user_a, user_b])
    db_session.flush()

    original_shop_name = ConfigService.get("shop_name") or ""
    view = SettingsView()
    qtbot.addWidget(view)
    view.set_user(user_a)

    shop_page = view.pages[view.SHOP_INFO_PAGE]
    shop_page.input_shop_name.setText("UNSAVED_A")
    assert shop_page.input_shop_name.text() == "UNSAVED_A"

    # Direct user change (without intermediate None) must still reload persisted values
    view.set_user(user_b)
    assert shop_page.input_shop_name.text() == original_shop_name
