"""UI regression tests for T11 (StartShiftDialog forced expiry) and T13 (SettingsView session reload)."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QApplication

from cbpos.core.models import Permission, Role, Shift, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.ui.dialogs.start_shift_dialog import StartShiftDialog
from cbpos.ui.main_window import MainWindow

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture
def shift_user(db_session):
    perm = Permission(code="sales.create")
    role = Role(name="T11Cashier", permissions=[perm])
    user = User(username="t11_user", pin_hash="hash", role=role, is_active=True)
    db_session.add_all([perm, role, user])
    db_session.flush()
    return user


def test_t11_force_close_closes_start_shift_dialog_and_blocks_shift_open(db_session, qtbot, shift_user):
    """Session expiry must close StartShiftDialog despite reject guard and refuse to open a shift."""
    AuthService._current_user = shift_user
    dlg = StartShiftDialog(shift_user.id)
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg.isVisible()

    # Normal reject is still ignored
    dlg.reject()
    assert dlg.isVisible()

    # Forced session expiry closes cleanly
    dlg.force_close_for_session_end()
    assert not dlg.isVisible()

    # Attempting to start shift after forced close opens nothing
    dlg.starting_cash = Decimal("2500.00")
    dlg._start_shift()
    assert db_session.query(Shift).filter_by(user_id=shift_user.id).count() == 0
    AuthService._current_user = None


def test_t11_start_shift_refuses_when_active_session_missing(db_session, qtbot, shift_user):
    """If AuthService session expired before clicking Start, no shift may open."""
    AuthService._current_user = None
    dlg = StartShiftDialog(shift_user.id)
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.starting_cash = Decimal("1000.00")
    dlg._start_shift()

    assert not dlg.isVisible()
    assert db_session.query(Shift).filter_by(user_id=shift_user.id).count() == 0


def test_t11_main_window_logout_closes_open_start_shift_dialog(db_session, qtbot, shift_user):
    """MainWindow.logout(reason='TIMEOUT') closes a visible StartShiftDialog cleanly."""
    window = MainWindow()
    try:
        AuthService._current_user = shift_user
        window.user = shift_user
        dlg = StartShiftDialog(shift_user.id, parent=window)
        dlg.show()
        assert dlg.isVisible()

        with patch.object(window.sales_view, "end_session", return_value=None):
            window.logout(reason="TIMEOUT")

        assert not dlg.isVisible()
        assert window.user is None
        assert window.stack.currentWidget() is window.login_view
    finally:
        AuthService._current_user = None
        window.deleteLater()
        QApplication.processEvents()


def test_t11_on_login_success_logs_out_when_shift_dialog_force_closed_externally(db_session, shift_user):
    """If StartShiftDialog is force-closed while self.user is still set, on_login_success logs out cleanly."""
    window = MainWindow()
    try:

        def fake_force_close(self):
            self._force_closing = True
            return 0

        with (
            patch("cbpos.ui.main_window.ShiftService.get_current_shift", return_value=None),
            patch("cbpos.ui.main_window.StartShiftDialog.exec", fake_force_close),
            patch.object(window.sales_view, "end_session", return_value=None),
            patch.object(window, "_check_config_recovery_notices") as mock_notices,
        ):
            window.on_login_success(shift_user)

        assert window.user is None
        assert window.stack.currentWidget() is window.login_view
        mock_notices.assert_not_called()
    finally:
        window.deleteLater()
        QApplication.processEvents()


def test_t13_main_window_timeout_reloads_settings_so_user_a_edits_do_not_leak_to_user_b(db_session):
    """Unsaved Settings edits from User A are discarded on timeout/session switch."""
    perm = Permission(code="admin.settings")
    role = Role(name="T13Admin", permissions=[perm])
    user_a = User(username="t13_user_a", pin_hash="hash_a", role=role, is_active=True)
    user_b = User(username="t13_user_b", pin_hash="hash_b", role=role, is_active=True)
    db_session.add_all([perm, role, user_a, user_b])
    db_session.flush()

    original_shop_name = ConfigService.get("shop_name") or ""
    window = MainWindow()
    try:
        with (
            patch("cbpos.ui.main_window.ShiftService.get_current_shift", return_value=object()),
            patch.object(window, "_check_config_recovery_notices"),
        ):
            window.on_login_success(user_a)
            assert window.switch_to_settings() is True
            shop_page = window.settings_view.pages[window.settings_view.SHOP_INFO_PAGE]
            shop_page.input_shop_name.setText("USER A UNSAVED EDIT")
            assert shop_page.input_shop_name.text() == "USER A UNSAVED EDIT"

            # Session times out while User A has unsaved edits
            with patch.object(window.sales_view, "end_session", return_value=None):
                window._on_session_expired()

            assert shop_page.input_shop_name.text() == original_shop_name

            # User B logs in and opens Settings -- User A's edit must not be present
            window.on_login_success(user_b)
            assert shop_page.input_shop_name.text() == original_shop_name
    finally:
        window.deleteLater()
        QApplication.processEvents()
