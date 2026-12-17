"""Shared context-menu builder enforcing consistent theme-aware icons."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMenu, QWidget

from cbpos.core.services.theme_service import ThemeService
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS


@dataclass(frozen=True)
class MenuAction:
    """Declarative specification for one item in a context menu."""

    label: str
    icon: str
    callback: Callable[[], Any] | None = None
    enabled: bool = True
    danger: bool = False
    visible: bool = True
    shortcut: str | None = None
    separator_before: bool = False
    color_token: str | None = None
    data: Any = None


def build_menu(actions: Iterable[MenuAction], parent: QWidget | None = None) -> QMenu:
    """Build a themed ``QMenu`` whose every visible action has a ``THEME_TOKENS`` icon."""
    menu = QMenu(parent)
    tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])

    for spec in actions:
        if not spec.visible:
            continue
        if spec.separator_before and menu.actions():
            menu.addSeparator()

        token_name = spec.color_token or ("DANGER" if spec.danger else "TEXT")
        color = tokens.get(token_name, tokens["TEXT"])
        action = QAction(Icons.get(spec.icon, color), spec.label, menu)
        action.setEnabled(spec.enabled)
        if spec.shortcut:
            action.setShortcut(spec.shortcut)
        if spec.data is not None:
            action.setData(spec.data)
        if spec.callback is not None:
            action.triggered.connect(lambda _checked=False, cb=spec.callback: cb())
        menu.addAction(action)

    return menu
