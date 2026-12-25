"""Shared, compact top-of-screen title strip: icon + screen name.

A third of ManagementView's screens (Users, Stock Take, Purchasing)
showed nothing identifying which screen was open beyond the sidebar's
own highlighted nav button; others used one of three different ad-hoc
title conventions. This widget standardizes "where am I" across all of
them without touching whatever secondary navigation (tabs, a sidebar,
or none) each screen already uses for its own content (#316).
"""

import weakref
from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.ui.resources.icons import Icons


class PageHeader(QWidget):
    """Compact icon + title + optional subtitle/actions strip, placed at the top of a screen."""

    def __init__(
        self,
        icon_name: str = "",
        title: str = "",
        parent: QWidget | None = None,
        *,
        subtitle: str = "",
        actions: Sequence[QWidget] | None = None,
    ) -> None:
        """Build the icon+title row and register for theme-driven icon refresh.

        Args:
            icon_name: Initial ``Icons.*`` FontAwesome icon name.
            title: Initial screen-name text.
            parent: Optional parent widget.
            subtitle: Optional descriptive subtitle text shown below the title.
            actions: Optional right-aligned action widgets.
        """
        super().__init__(parent)
        self.setObjectName("PageHeader")
        self._icon_name = icon_name

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 8)
        layout.setSpacing(10)

        self._icon_label = QLabel()
        self._icon_label.setObjectName("PageHeaderIcon")
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self._icon_label.setContentsMargins(0, 3, 0, 0)
        self._icon_label.setVisible(False)
        layout.addWidget(self._icon_label, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        self._title_label = QLabel()
        self._title_label.setObjectName("PageHeaderTitle")
        text_col.addWidget(self._title_label)

        self._subtitle_label = QLabel()
        self._subtitle_label.setObjectName("PageHeaderSubtitle")
        self._subtitle_label.setWordWrap(True)
        self._subtitle_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._subtitle_label.setVisible(False)
        text_col.addWidget(self._subtitle_label)

        layout.addLayout(text_col, 1)

        self._actions_layout = QHBoxLayout()
        self._actions_layout.setContentsMargins(0, 0, 0, 0)
        self._actions_layout.setSpacing(8)
        layout.addLayout(self._actions_layout)

        if icon_name:
            self.set_icon(icon_name)
        if title:
            self.set_title(title)
        if subtitle:
            self.set_subtitle(subtitle)
        for widget in actions or ():
            self.add_action(widget)

        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            widget = self_ref()
            if widget is not None:
                widget._on_theme_changed()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)

    def set_icon(self, icon_name: str) -> None:
        """Set the header's icon (an ``Icons.*`` FontAwesome name)."""
        self._icon_name = icon_name
        self._refresh_icon()

    def set_title(self, title: str) -> None:
        """Set the header's screen-name text."""
        self._title_label.setText(title)

    def set_subtitle(self, subtitle: str) -> None:
        """Set or hide the optional subtitle text below the title."""
        self._subtitle_label.setText(subtitle)
        self._subtitle_label.setVisible(bool(subtitle))

    def add_action(self, widget: QWidget) -> None:
        """Append a right-aligned action widget to the header."""
        self._actions_layout.addWidget(widget)

    def clear_actions(self) -> None:
        """Remove all action widgets from the header."""
        while self._actions_layout.count():
            item = self._actions_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def action_count(self) -> int:
        """Return the number of mounted action widgets."""
        return self._actions_layout.count()

    def _refresh_icon(self) -> None:
        if not self._icon_name:
            self._icon_label.setVisible(False)
            return
        icon = Icons.get(self._icon_name, ThemeService.get_icon_color())
        self._icon_label.setPixmap(icon.pixmap(18, 18))
        self._icon_label.setVisible(True)

    def _on_theme_changed(self) -> None:
        self._refresh_icon()
