"""Unit and Qt tests for the shared ContextMenu builder (#1050)."""

import pytest

from cbpos.core.services.theme_service import ThemeService
from cbpos.ui.components.context_menu import MenuAction, build_menu
from cbpos.ui.resources.icons import Icons

pytestmark = pytest.mark.usefixtures("qapp")


def test_build_menu_attaches_icons_in_both_themes():
    triggered = []
    for theme in ("Dark", "Light"):
        ThemeService.current_theme = theme
        menu = build_menu(
            [
                MenuAction(
                    label="Edit",
                    icon=Icons.EDIT,
                    callback=lambda _checked=False, current=theme: triggered.append(current),
                ),
                MenuAction(label="Hidden", icon=Icons.INFO, visible=False),
                MenuAction(label="Delete", icon=Icons.DELETE, danger=True, separator_before=True, enabled=False),
            ]
        )
        actions = menu.actions()
        assert len(actions) == 3  # Edit, separator, Delete
        assert actions[0].text() == "Edit"
        assert not actions[0].icon().isNull()
        assert actions[0].isEnabled() is True
        assert actions[1].isSeparator() is True
        assert actions[2].text() == "Delete"
        assert not actions[2].icon().isNull()
        assert actions[2].isEnabled() is False

        actions[0].trigger()

    assert triggered == ["Dark", "Light"]
    ThemeService.current_theme = "Dark"
