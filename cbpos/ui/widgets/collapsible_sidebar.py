from typing import ClassVar

from PyQt6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t
from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.custom_widgets import SidebarButton

EXPANDED_WIDTH = 250
COLLAPSED_WIDTH = 70
ANIMATION_DURATION = 300
RESPONSIVE_BREAKPOINT = 1024

CHEVRON_EXPANDED = "‹"  # noqa: RUF001
CHEVRON_COLLAPSED = "›"  # noqa: RUF001

BUTTON_HEIGHT = 50
MIN_BUTTON_HEIGHT = 40
NAV_SPACING = 8
MIN_NAV_SPACING = 4


def _nav_dimensions(viewport: int, buttons: int, non_button_height: int, gaps: int) -> tuple[int, int]:
    """Spend spare height on full-size rows before increasing the gaps."""
    if not buttons:
        return BUTTON_HEIGHT, NAV_SPACING
    available = viewport - non_button_height
    spacing = NAV_SPACING
    if gaps:
        spacing = max(MIN_NAV_SPACING, min(NAV_SPACING, (available - buttons * BUTTON_HEIGHT) // gaps))
    height = (available - gaps * spacing) // buttons
    return max(MIN_BUTTON_HEIGHT, min(BUTTON_HEIGHT, height)), spacing


class _NavigationButton(SidebarButton):
    """Keep the full translation available even when the rail clips or hides it."""

    _unsaved_hint = ""

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setAccessibleName(text.replace("&&", "&"))
        self._update_tooltip()

    def set_unsaved(self, unsaved: bool, tooltip: str = "") -> None:
        super().set_unsaved(unsaved, tooltip)
        self._unsaved_hint = tooltip if unsaved else ""
        self._update_tooltip()

    def _update_tooltip(self) -> None:
        self.setToolTip("\n".join(filter(None, (self.accessibleName(), self._unsaved_hint))))


class CollapsibleSidebar(QFrame):
    """Reusable collapsible sidebar with logo, collapse toggle, and navigation buttons.

    Used by ManagementView and SettingsView to avoid duplicating sidebar
    construction, animation, and theme-update code.

    Signals:
        nav_clicked(int): Emitted when a navigation button is clicked, with its index.
    """

    nav_clicked = pyqtSignal(int)

    # Scaled logo pixmaps keyed by (path, collapsed): never re-decode PNGs on collapse/theme change (#1080).
    _logo_cache: ClassVar[dict[tuple[str, bool], QPixmap]] = {}
    _quit_hook_installed: ClassVar[bool] = False

    @classmethod
    def clear_logo_cache(cls) -> None:
        """Drop cached logo pixmaps (tests, asset changes)."""
        cls._logo_cache.clear()
        cls._quit_hook_installed = False

    @classmethod
    def _scaled_logo(cls, path: str, collapsed: bool) -> QPixmap:
        key = (path, collapsed)
        pix = cls._logo_cache.get(key)
        if pix is None:
            source = QPixmap(path)
            if source.isNull():
                return source
            if collapsed:
                pix = source.scaled(
                    44, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            else:
                pix = source.scaledToHeight(32, Qt.TransformationMode.SmoothTransformation)
            cls._logo_cache[key] = pix
            if not cls._quit_hook_installed:
                qapp = QApplication.instance()
                if qapp is not None:
                    qapp.aboutToQuit.connect(cls.clear_logo_cache)
                    cls._quit_hook_installed = True
        return pix

    def __init__(self, parent: QWidget | None = None) -> None:
        """Build the header and collapse animation.

        Restores the last-persisted collapsed state via ``ConfigService``.
        Call ``add_nav_button()``/``add_section_label()`` to populate the nav
        list, then ``finalize()`` once done.
        """
        super().__init__(parent)
        self.is_collapsed = bool(ConfigService.get("sidebar_collapsed"))
        self.nav_buttons: list[SidebarButton] = []
        self._section_labels: list[QLabel] = []

        self.setFixedWidth(EXPANDED_WIDTH)
        self.setObjectName("SidebarContainer")

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        # --- Header (Logo) ---
        self.sidebar_header = QWidget()
        self.sidebar_header.setObjectName("SidebarHeader")
        self.sidebar_header.setFixedHeight(56)
        self._header_layout = QHBoxLayout(self.sidebar_header)
        self._header_layout.setContentsMargins(16, 0, 16, 0)
        self._header_layout.setSpacing(0)

        self.lbl_logo = QLabel()
        self.lbl_logo.setObjectName("SidebarLogo")
        self._header_layout.addWidget(self.lbl_logo, 0, Qt.AlignmentFlag.AlignVCenter)
        self._load_logo()

        self._layout.addWidget(self.sidebar_header)
        self._layout.addSpacing(6)

        # --- Mid-Edge "Paper-Cut" Collapse Tab ---
        self.edge_toggle_btn = QPushButton(self)
        self.edge_toggle_btn.setObjectName("SidebarEdgeToggle")
        self.edge_toggle_btn.setFixedSize(16, 56)
        self.edge_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edge_toggle_btn.setText(CHEVRON_COLLAPSED if self.is_collapsed else CHEVRON_EXPANDED)
        self.edge_toggle_btn.setToolTip(
            _t("management.sidebar_expand") if self.is_collapsed else _t("management.sidebar_collapse")
        )
        self.edge_toggle_btn.clicked.connect(self.toggle)
        self.btn_toggle = self.edge_toggle_btn  # Compatibility alias

        # --- Nav list (scrollable) ---
        # The header actions remain outside this scroll area on short screens.
        self.nav_scroll = QScrollArea()
        self.nav_scroll.setObjectName("SidebarNavScroll")
        self.nav_scroll.setWidgetResizable(True)
        self.nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_inner = QWidget()
        nav_inner.setObjectName("SidebarNavInner")
        self.nav_layout = QVBoxLayout(nav_inner)
        self.nav_layout.setContentsMargins(0, 0, 0, 0)
        self.nav_layout.setSpacing(NAV_SPACING)
        self.nav_scroll.setWidget(nav_inner)
        nav_inner.installEventFilter(self)
        self.nav_scroll.viewport().installEventFilter(self)
        nav_row = QHBoxLayout()
        nav_row.setContentsMargins(0, 0, self.edge_toggle_btn.width(), 0)
        nav_row.addWidget(self.nav_scroll)
        self._layout.addLayout(nav_row, 1)

        # Stretch is added after nav buttons in finalize()
        self._stretch_added = False

        # --- Animation ---
        self._anim_min = QPropertyAnimation(self, b"minimumWidth")
        self._anim_min.setDuration(ANIMATION_DURATION)
        self._anim_min.setEasingCurve(QEasingCurve.Type.InOutQuart)

        self._anim_max = QPropertyAnimation(self, b"maximumWidth")
        self._anim_max.setDuration(ANIMATION_DURATION)
        self._anim_max.setEasingCurve(QEasingCurve.Type.InOutQuart)

        # Register theme callback
        ThemeService.register_theme_callback(self._on_theme_changed, owner=self)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def add_nav_button(self, text: str, icon: str, index: int) -> SidebarButton:
        """Create and add a navigation button to the sidebar.

        Args:
            text: Button label.
            icon: qtawesome icon name (e.g. ``"fa5s.store"``).
            index: Stack index this button switches to.

        Returns:
            The created ``SidebarButton`` instance.
        """
        btn = _NavigationButton(text, icon)
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        btn.clicked.connect(lambda checked=False, idx=index: self.nav_clicked.emit(idx))
        self.nav_layout.addWidget(btn)
        self.nav_buttons.append(btn)
        btn.installEventFilter(self)
        return btn

    def add_section_label(self, text: str) -> QLabel:
        """Insert a subtle section-break label into the nav list.

        Gives the eye a resting point between groups of nav items (e.g.
        day-to-day operational screens vs. management/admin ones)
        instead of one flat, undifferentiated list (#315). The divider
        line above the text stays visible even when collapsed; only the
        text itself hides, since there's no room for it on the icon-only
        rail -- mirroring ``add_nav_button()``'s own collapsed handling.

        Args:
            text: Section name, upper-cased automatically.

        Returns:
            The created label -- callers should call ``.setText(...)``
            directly on it (upper-cased) to retranslate, same as any
            other label; this widget doesn't cache the original text.
        """
        wrapper = QWidget()
        wrapper.setObjectName("SidebarSectionWrapper")
        wrapper_layout = QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(0, 0, 0, 0)
        wrapper_layout.setSpacing(0)

        divider = QFrame()
        divider.setObjectName("SidebarSectionDivider")
        divider.setFixedHeight(1)
        wrapper_layout.addWidget(divider)

        label = QLabel(text.upper())
        label.setObjectName("SidebarSectionLabel")
        wrapper_layout.addWidget(label)

        self.nav_layout.addWidget(wrapper)
        self._section_labels.append(label)
        return label

    def finalize(self) -> None:
        """Call after all nav buttons have been added.

        Inserts the stretch, applies initial collapsed state if needed,
        and refreshes styles.
        """
        if not self._stretch_added:
            self.nav_layout.addStretch()
            self._stretch_added = True

        if self.is_collapsed:
            self._apply_collapsed_state()

        self._update_all_styles()

    def highlight(self, index: int) -> None:
        """Highlight the nav button at *index* and deactivate all others."""
        for i, btn in enumerate(self.nav_buttons):
            is_active = i == index
            btn.set_active(is_active)
            btn.setProperty("active", is_active)
            refresh_style(btn)

    # ------------------------------------------------------------------
    # Collapse / Expand
    # ------------------------------------------------------------------

    def toggle(self) -> None:
        """Animate between expanded and collapsed states (manual user action -- persisted)."""
        self._apply_collapse(not self.is_collapsed, persist=True)

    def set_collapsed(self, collapsed: bool) -> None:
        """Programmatically set collapsed state (e.g. for responsive layout).

        Unlike ``toggle()``, this does not persist the change as a user
        preference -- a transient, automatic layout adjustment (see
        ``handle_resize()``) must never masquerade as the user's own
        explicit collapse/expand choice (#276), or a later, valid resize
        can never undo it.
        """
        if collapsed == self.is_collapsed:
            return
        self._apply_collapse(collapsed, persist=False)

    def _apply_collapse(self, collapsed: bool, persist: bool) -> None:
        """Animate to the given collapsed state, optionally persisting it."""
        start = self.width()

        if collapsed:
            end = COLLAPSED_WIDTH
            self.edge_toggle_btn.setText(CHEVRON_COLLAPSED)
            self.edge_toggle_btn.setToolTip(_t("management.sidebar_expand"))
            style = Qt.ToolButtonStyle.ToolButtonIconOnly
        else:
            end = EXPANDED_WIDTH
            self.edge_toggle_btn.setText(CHEVRON_EXPANDED)
            self.edge_toggle_btn.setToolTip(_t("management.sidebar_collapse"))
            style = Qt.ToolButtonStyle.ToolButtonTextBesideIcon

        self.is_collapsed = collapsed
        self._load_logo()

        if persist:
            ConfigService.set("sidebar_collapsed", self.is_collapsed)

        self._anim_min.setStartValue(start)
        self._anim_min.setEndValue(end)
        self._anim_min.start()

        self._anim_max.setStartValue(start)
        self._anim_max.setEndValue(end)
        self._anim_max.start()

        self._apply_button_style(style)
        self._update_all_styles()

    def resizeEvent(self, event) -> None:
        """Keep edge toggle centered."""
        super().resizeEvent(event)
        btn_w, btn_h = self.edge_toggle_btn.width(), self.edge_toggle_btn.height()
        self.edge_toggle_btn.move(self.width() - btn_w, (self.height() - btn_h) // 2)
        self.edge_toggle_btn.raise_()

    def eventFilter(self, watched, event):
        """Refit after layout changes and scroll focused destinations into view."""
        if event.type() == QEvent.Type.FocusIn and isinstance(watched, SidebarButton):
            self.nav_scroll.ensureWidgetVisible(watched)
        elif not isinstance(watched, SidebarButton) and event.type() in (
            QEvent.Type.LayoutRequest,
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self._fit_navigation()
        return super().eventFilter(watched, event)

    def _fit_navigation(self) -> None:
        buttons = [button for button in self.nav_buttons if not button.isHidden()]
        sections = [label.parentWidget() for label in self._section_labels if not label.parentWidget().isHidden()]
        margins = self.nav_layout.contentsMargins()
        occupied = margins.top() + margins.bottom() + sum(section.sizeHint().height() for section in sections)
        height, spacing = _nav_dimensions(
            self.nav_scroll.viewport().height(), len(buttons), occupied, max(0, len(buttons) + len(sections) - 1)
        )
        if self.nav_layout.spacing() != spacing:
            self.nav_layout.setSpacing(spacing)
        for button in buttons:
            if button.minimumHeight() != height or button.maximumHeight() != height:
                button.setFixedHeight(height)

    def handle_resize(self, width: int) -> None:
        """Auto-collapse/expand based on parent width.

        Call from the owning view's ``resizeEvent``. Collapses when below
        ``RESPONSIVE_BREAKPOINT`` and re-expands only if the user hasn't
        manually collapsed.
        """
        if width <= 0:
            return
        if width < RESPONSIVE_BREAKPOINT and not self.is_collapsed:
            self.set_collapsed(True)
        elif width >= RESPONSIVE_BREAKPOINT and self.is_collapsed:
            if not ConfigService.get("sidebar_collapsed"):
                self.set_collapsed(False)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _apply_collapsed_state(self) -> None:
        """Set sidebar to collapsed mode without animation (used at init)."""
        self.setFixedWidth(COLLAPSED_WIDTH)
        self.is_collapsed = True
        self.edge_toggle_btn.setText(CHEVRON_COLLAPSED)
        self.edge_toggle_btn.setToolTip(_t("management.sidebar_expand"))
        self._load_logo()
        self._apply_button_style(Qt.ToolButtonStyle.ToolButtonIconOnly)

    def _is_toggle_centered_when_collapsed(self) -> bool:
        """Return True if logo/mark is centered in header when collapsed."""
        return self.is_collapsed and self._header_layout.contentsMargins().left() == 0

    def _apply_button_style(self, style: Qt.ToolButtonStyle) -> None:
        """Set the tool-button style on all buttons.

        Also refreshes each button's icon, since SidebarButton pads its
        icon pixmap differently depending on whether it's showing text
        beside the icon or collapsed to icon-only (#314).
        """
        for btn in self.nav_buttons:
            btn.setToolButtonStyle(style)
            btn.update_icon()

    def _update_all_styles(self) -> None:
        """Refresh the ``collapsed`` QSS property on every button."""
        for btn in self.nav_buttons:
            btn.setProperty("collapsed", self.is_collapsed)
            refresh_style(btn)

        # Section-label text has no room on the icon-only rail; the
        # divider line above each one stays visible either way.
        for label in self._section_labels:
            label.setVisible(not self.is_collapsed)

    def _load_logo(self) -> None:
        """Load full brand banner when expanded or theme-specific mark (01.png / 02.png) when collapsed."""
        if self.is_collapsed:
            icon_path = ThemeService.get_collapsed_logo_path()
            pix = self._scaled_logo(icon_path, True)
            if not pix.isNull():
                self.lbl_logo.setPixmap(pix)
                self.lbl_logo.setText("")
            else:
                self.lbl_logo.setPixmap(QPixmap())
                self.lbl_logo.setText("C3")
            self._header_layout.setContentsMargins(0, 0, 0, 0)
            self._header_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lbl_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        else:
            logo_path = ThemeService.get_logo_path()
            pix = self._scaled_logo(logo_path, False)
            if not pix.isNull():
                self.lbl_logo.setPixmap(pix)
                self.lbl_logo.setText("")
            else:
                self.lbl_logo.setPixmap(QPixmap())
                self.lbl_logo.setText(_t("management.logo_fallback"))
            self._header_layout.setContentsMargins(16, 0, 16, 0)
            self._header_layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.lbl_logo.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_logo.setVisible(True)

    def _on_theme_changed(self) -> None:
        """Refresh all icons and the logo when the theme changes."""
        for btn in self.nav_buttons:
            if hasattr(btn, "update_icon"):
                btn.update_icon()

        self._load_logo()
        self._update_all_styles()
