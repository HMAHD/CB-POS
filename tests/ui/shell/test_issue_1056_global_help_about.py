"""Regression tests for #1056: global Help & About access across roles and screens."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.infrastructure.hardware.escpos_driver import PrintWorker
from cbpos.ui.main_window import MainWindow

pytestmark = pytest.mark.usefixtures("qapp", "db_session")

ADMIN_CODES = Permissions.get_groups()["Admin"]


@pytest.fixture(autouse=True)
def _shutdown_print_worker():
    yield
    PrintWorker.shutdown()


def _make_user(role_name: str, codes: list[str]) -> SimpleNamespace:
    role = SimpleNamespace(name=role_name, permissions=[SimpleNamespace(code=c) for c in codes])
    return SimpleNamespace(id=1, username=f"{role_name.lower()}_u", role=role, is_active=True)


def test_issue_1056_cashier_can_open_about_from_sales_header_and_shift_f1_while_f1_stays_shortcuts(qapp, monkeypatch):
    monkeypatch.setattr("cbpos.core.services.shift_service.ShiftService.get_current_shift", lambda self, uid: object())

    win = MainWindow()
    try:
        # Before login, Shift+F1 must not open AboutDialog
        with patch("cbpos.ui.dialogs.about_dialog.AboutDialog") as mock_about:
            win._open_about_if_authenticated()
            mock_about.assert_not_called()

        cashier = _make_user("Cashier", [Permissions.SALES_VIEW])
        win.on_login_success(cashier)
        assert win.stack.currentWidget() is win.sales_view

        with patch("cbpos.ui.dialogs.about_dialog.AboutDialog") as mock_about:
            win.sales_view.btn_header_help.click()
            assert mock_about.return_value.exec.call_count == 1

            # SideMenu entry and global Shift+F1 shortcut route to the same AboutDialog seam
            win.sales_view.side_menu.help_clicked.emit()
            assert mock_about.return_value.exec.call_count == 2

            win._open_about_if_authenticated()
            assert mock_about.return_value.exec.call_count == 3

        # Sales F1 keeps opening contextual ShortcutsHelpDialog, not AboutDialog
        with (
            patch("cbpos.ui.dialogs.shortcuts_help_dialog.ShortcutsHelpDialog") as mock_shortcuts,
            patch("cbpos.ui.dialogs.about_dialog.AboutDialog") as mock_about,
        ):
            win.sales_view.shortcut_f1.activated.emit()
            assert mock_shortcuts.return_value.exec.call_count == 1
            mock_about.assert_not_called()
    finally:
        win.deleteLater()
        qapp.processEvents()


def test_issue_1056_restricted_management_and_settings_headers_open_about_dialog(qapp, monkeypatch):
    monkeypatch.setattr("cbpos.core.services.shift_service.ShiftService.get_current_shift", lambda self, uid: object())

    win = MainWindow()
    try:
        # Stock clerk has Management (Inventory only) but zero Settings permissions
        clerk = _make_user("Clerk", [Permissions.INVENTORY_VIEW])
        win.on_login_success(clerk)
        win.switch_to_management()
        assert win.stack.currentWidget() is win.management_view
        assert not win.management_view.btn_header_help.isHidden()
        assert "&&" in win.management_view.btn_header_help.text()

        with patch("cbpos.ui.dialogs.about_dialog.AboutDialog") as mock_about:
            win.management_view.btn_header_help.click()
            assert mock_about.return_value.exec.call_count == 1
            win._open_about_if_authenticated()
            assert mock_about.return_value.exec.call_count == 2

        # Admin on SettingsView gets SettingsHeaderHelpBtn opening AboutDialog
        admin = _make_user("Admin", ADMIN_CODES)
        win.on_login_success(admin)
        assert win.switch_to_settings() is True
        assert win.stack.currentWidget() is win.settings_view
        assert not win.settings_view.btn_header_help.isHidden()

        with patch("cbpos.ui.dialogs.about_dialog.AboutDialog") as mock_about:
            win.settings_view.btn_header_help.click()
            assert mock_about.return_value.exec.call_count == 1
    finally:
        win.deleteLater()
        qapp.processEvents()
