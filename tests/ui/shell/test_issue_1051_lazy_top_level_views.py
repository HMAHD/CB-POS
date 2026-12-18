"""Regression tests for #1051: lazy top-level ManagementView and SettingsView construction."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QWidget

from cbpos.core.constants.permissions import Permissions
from cbpos.ui.main_window import MainWindow

pytestmark = pytest.mark.usefixtures("qapp", "db_session")


ADMIN_CODES = Permissions.get_groups()["Admin"]


def _make_user(role_name: str, codes: list[str]) -> SimpleNamespace:
    role = SimpleNamespace(name=role_name, permissions=[SimpleNamespace(code=c) for c in codes])
    return SimpleNamespace(id=1, username=f"{role_name.lower()}_u", role=role, is_active=True)


class _StubManagementView(QWidget):
    logout_requested = pyqtSignal()
    request_pos_view = pyqtSignal()
    convert_proforma_to_sale = pyqtSignal(dict)
    open_settings_requested = pyqtSignal(int, int)

    def __init__(self) -> None:
        super().__init__()
        self.users_seen: list[object] = []
        self.tabs_switched: list[int] = []

    def set_user(self, user) -> None:
        self.users_seen.append(user)

    def switch_tab(self, index: int) -> None:
        self.tabs_switched.append(index)


class _StubSettingsView(QWidget):
    close_requested = pyqtSignal()
    logout_requested = pyqtSignal()
    settings_saved = pyqtSignal()
    request_pos_view = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.users_seen: list[object] = []
        self.pages_switched: list[tuple[int, int | None]] = []

    def set_user(self, user) -> None:
        self.users_seen.append(user)

    def switch_page(self, page_index: int, subtab_index: int | None = None) -> None:
        self.pages_switched.append((page_index, subtab_index))


@pytest.fixture
def patched_lazy_factories(monkeypatch):
    mgmt_calls: list[object] = []
    settings_calls: list[object] = []
    state = {"fail_mgmt": False, "fail_settings": False}

    def make_mgmt():
        if state["fail_mgmt"]:
            raise RuntimeError("management init boom")
        w = _StubManagementView()
        mgmt_calls.append(w)
        return w

    def make_settings():
        if state["fail_settings"]:
            raise RuntimeError("settings init boom")
        w = _StubSettingsView()
        settings_calls.append(w)
        return w

    monkeypatch.setattr("cbpos.ui.main_window.ManagementView", make_mgmt)
    monkeypatch.setattr("cbpos.ui.main_window.SettingsView", make_settings)
    return mgmt_calls, settings_calls, state


def test_issue_1051_startup_and_login_do_not_construct_management_or_settings(
    qapp, patched_lazy_factories, monkeypatch
):
    mgmt_calls, settings_calls, _ = patched_lazy_factories
    monkeypatch.setattr("cbpos.core.services.shift_service.ShiftService.get_current_shift", lambda self, uid: object())

    win = MainWindow()
    try:
        assert win.stack.currentWidget() is win.login_view
        assert len(mgmt_calls) == 0
        assert len(settings_calls) == 0
        assert win._management_view is None
        assert win._settings_view is None

        admin = _make_user("Admin", ADMIN_CODES)
        win.on_login_success(admin)

        assert win.stack.currentWidget() is win.sales_view
        assert len(mgmt_calls) == 0
        assert len(settings_calls) == 0
    finally:
        win.deleteLater()
        qapp.processEvents()


def test_issue_1051_restricted_user_navigation_never_constructs_unauthorized_views(
    qapp, patched_lazy_factories, monkeypatch
):
    mgmt_calls, settings_calls, _ = patched_lazy_factories
    monkeypatch.setattr("cbpos.core.services.shift_service.ShiftService.get_current_shift", lambda self, uid: object())

    win = MainWindow()
    try:
        cashier = _make_user("Cashier", [Permissions.SALES_VIEW])
        win.on_login_success(cashier)

        win.switch_to_management()
        win.switch_to_documents()
        opened = win.switch_to_settings()
        win.open_settings(2)

        assert opened is False
        assert len(mgmt_calls) == 0
        assert len(settings_calls) == 0
        assert win.stack.currentWidget() is win.sales_view
    finally:
        win.deleteLater()
        qapp.processEvents()


def test_issue_1051_settings_before_management_history_single_creation_and_signals(
    qapp, patched_lazy_factories, monkeypatch
):
    mgmt_calls, settings_calls, _ = patched_lazy_factories
    monkeypatch.setattr("cbpos.core.services.shift_service.ShiftService.get_current_shift", lambda self, uid: object())

    win = MainWindow()
    try:
        admin = _make_user("Admin", ADMIN_CODES)
        win.on_login_success(admin)

        # Visit Settings BEFORE Management (Settings occupies stack index 2, not 3)
        assert win.switch_to_settings() is True
        assert len(settings_calls) == 1
        assert len(mgmt_calls) == 0
        settings_widget = win._settings_view
        assert win.stack.currentWidget() is settings_widget
        assert settings_widget.users_seen == [admin]

        # Closing Settings returns cleanly to SalesView instead of jumping back to itself
        settings_widget.close_requested.emit()
        assert win.stack.currentWidget() is win.sales_view

        # Re-open Settings on a specific page: reuses existing instance without re-creating
        win.open_settings(3, subtab_index=1)
        assert len(settings_calls) == 1
        assert settings_widget.pages_switched[-1] == (3, 1)

        # Verify Settings -> MainWindow signals still work
        with patch.object(win.watchdog, "set_timeout") as mock_timeout:
            settings_widget.settings_saved.emit()
            mock_timeout.assert_called_once()

        # First visit to Management constructs it once and passes current user
        win.switch_to_documents()
        assert len(mgmt_calls) == 1
        mgmt_widget = win._management_view
        assert win.stack.currentWidget() is mgmt_widget
        assert mgmt_widget.users_seen == [admin]
        assert mgmt_widget.tabs_switched == [5]

        # From Management -> Settings -> Back returns to Management (even when Settings is index 2!)
        win.open_settings(1)
        assert len(settings_calls) == 1
        settings_widget.close_requested.emit()
        assert win.stack.currentWidget() is mgmt_widget

        # Management -> POS navigation and repeat Management visit do not reconstruct
        mgmt_widget.request_pos_view.emit()
        assert win.stack.currentWidget() is win.sales_view
        win.switch_to_management()
        assert len(mgmt_calls) == 1
        assert len(settings_calls) == 1
    finally:
        win.deleteLater()
        qapp.processEvents()


def test_issue_1051_construction_failure_is_recoverable_on_retry(qapp, patched_lazy_factories, monkeypatch):
    mgmt_calls, settings_calls, state = patched_lazy_factories
    monkeypatch.setattr("cbpos.core.services.shift_service.ShiftService.get_current_shift", lambda self, uid: object())

    win = MainWindow()
    try:
        admin = _make_user("Admin", ADMIN_CODES)
        win.on_login_success(admin)

        state["fail_mgmt"] = True
        state["fail_settings"] = True
        with patch("cbpos.ui.main_window.QMessageBox.critical") as mock_crit:
            win.switch_to_management()
            assert win._management_view is None
            assert win.stack.currentWidget() is win.sales_view

            assert win.switch_to_settings() is False
            assert win._settings_view is None
            assert win.stack.currentWidget() is win.sales_view
            assert mock_crit.call_count == 2

        state["fail_mgmt"] = False
        state["fail_settings"] = False
        win.switch_to_management()
        assert len(mgmt_calls) == 1
        assert win.stack.currentWidget() is win._management_view

        assert win.switch_to_settings() is True
        assert len(settings_calls) == 1
        assert win.stack.currentWidget() is win._settings_view
    finally:
        win.deleteLater()
        qapp.processEvents()
