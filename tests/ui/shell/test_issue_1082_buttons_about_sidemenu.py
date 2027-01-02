"""Regression tests for #1082 (D57): primary green button contrast, icon spacing, AboutDialog, SideMenu."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from PyQt6.QtCore import QSize
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QPushButton

from cbpos.core.services.theme_service import ThemeService
from cbpos.ui.dialogs.about_dialog import AboutDialog
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.views.user_view import UserView
from cbpos.ui.views.warranty_policies_view import WarrantyPoliciesView
from cbpos.ui.widgets.side_menu import SideMenu

I18N_DIR = Path(__file__).resolve().parents[3] / "cbpos" / "i18n"


def _sample_opaque_rgb(button: QPushButton) -> tuple[int, int, int]:
    """Return the RGB of a representative opaque pixel in the button's icon."""
    icon = button.icon()
    assert not icon.isNull(), f"{button.objectName() or button.text()} has null icon"
    img = icon.pixmap(button.iconSize()).toImage()
    for y in range(img.height()):
        for x in range(img.width()):
            c = QColor(img.pixelColor(x, y))
            if c.alpha() == 255:
                return (c.red(), c.green(), c.blue())
    # Fallback for icons rendered with slight anti-aliasing at small sizes
    for y in range(img.height()):
        for x in range(img.width()):
            c = QColor(img.pixelColor(x, y))
            if c.alpha() >= 200:
                return (c.red(), c.green(), c.blue())
    raise AssertionError(f"No opaque pixel found in icon for {button.objectName() or button.text()}")


def _extract_rule_body(qss: str, selector: str) -> str:
    """Return the concatenated declaration body for exact QSS selector blocks."""
    pattern = re.compile(rf"(?:^|\n)\s*{re.escape(selector)}\s*\{{([^}}]*)\}}", re.MULTILINE)
    matches = pattern.findall(qss)
    assert matches, f"Selector not found in rendered QSS: {selector!r}"
    return "\n".join(matches)


def test_issue_1082_icons_apply_button_icon_sets_padded_icon_size_and_clears_cache(qtbot):
    """Icons.apply_button_icon must set HiDPI 2x padded icon AND matching iconSize, and clear cache cleanly."""
    assert hasattr(Icons, "button_icon"), "Icons.button_icon helper missing"
    assert hasattr(Icons, "apply_button_icon"), "Icons.apply_button_icon helper missing"

    icon, icon_size = Icons.button_icon(Icons.ADD, "#FFFFFF", size=18, gap=6)
    assert icon_size == QSize(24, 18)
    pm = icon.pixmap(icon_size)
    assert not pm.isNull()
    pm_2x = icon.pixmap(icon_size, 2.0)
    assert pm_2x.devicePixelRatio() == 2.0
    assert pm_2x.width() == 48
    assert pm_2x.height() == 36

    # Right trailing gap column must remain transparent so Qt draws visible spacing
    img = pm.toImage()
    for y in range(img.height()):
        assert img.pixelColor(img.width() - 1, y).alpha() == 0

    btn = QPushButton("Add")
    qtbot.addWidget(btn)
    Icons.apply_button_icon(btn, Icons.ADD, "#FFFFFF", size=18, gap=6)
    assert btn.iconSize() == QSize(24, 18)
    assert not btn.icon().isNull()

    # Second call returns cached object; clear_cache() must invalidate it
    icon_cached, _ = Icons.button_icon(Icons.ADD, "#FFFFFF", size=18, gap=6)
    assert icon_cached.cacheKey() == icon.cacheKey()
    Icons.clear_cache()
    icon_after_clear, _ = Icons.button_icon(Icons.ADD, "#FFFFFF", size=18, gap=6)
    assert icon_after_clear.cacheKey() != icon.cacheKey()


@pytest.mark.parametrize("theme", ["Dark", "Light"])
def test_issue_1082_green_qss_selectors_use_primary_btn_tokens(qapp, theme):
    """All primary green button selectors must resolve to PRIMARY_BTN / PRIMARY_BTN_HOVER / ON_PRIMARY."""
    qss = ThemeService.render_stylesheet(theme)
    tokens = THEME_TOKENS[theme]
    primary_bg = tokens["PRIMARY_BTN"].lower()
    primary_hover = tokens["PRIMARY_BTN_HOVER"].lower()
    on_primary = tokens["ON_PRIMARY"].lower()

    selectors = [
        'QPushButton#BtnSave, QPushButton#PayBtn, QPushButton[class="primary"]',
        "QPushButton#BtnPay",
        "QPushButton#BtnFinishSale:enabled",
        "QPushButton#BtnApplyDiscount",
        "QPushButton#CreditPayBtn",
    ]
    for sel in selectors:
        body = _extract_rule_body(qss, sel).lower()
        assert f"background-color: {primary_bg}" in body, f"{theme} {sel} missing PRIMARY_BTN bg:\n{body}"
        assert f"color: {on_primary}" in body, f"{theme} {sel} missing ON_PRIMARY text:\n{body}"
        assert "#39ff14" not in body, f"{theme} {sel} still uses neon #39FF14"
        assert "#001f3f" not in body, f"{theme} {sel} still uses dark navy #001F3F"

    hover_selectors = [
        'QPushButton#BtnSave:hover, QPushButton#PayBtn:hover, QPushButton[class="primary"]:hover,\n'
        'QPushButton#BtnSave:pressed, QPushButton#PayBtn:pressed, QPushButton[class="primary"]:pressed',
        "QPushButton#BtnPay:hover",
        "QPushButton#BtnPay:pressed",
        "QPushButton#BtnFinishSale:enabled:hover,\nQPushButton#BtnFinishSale:enabled:pressed",
        "QPushButton#BtnApplyDiscount:hover",
        "QPushButton#BtnApplyDiscount:pressed",
        "QPushButton#CreditPayBtn:hover,\nQPushButton#CreditPayBtn:pressed",
    ]
    for sel in hover_selectors:
        body = _extract_rule_body(qss, sel).lower()
        assert f"background-color: {primary_hover}" in body, f"{theme} {sel} missing PRIMARY_BTN_HOVER:\n{body}"

    focus_sel = (
        "QPushButton#BtnSave:focus,\n"
        "QPushButton#PayBtn:focus,\n"
        'QPushButton[class="primary"]:focus,\n'
        "QPushButton#BtnPay:focus,\n"
        "QPushButton#BtnFinishSale:enabled:focus,\n"
        "QPushButton#BtnApplyDiscount:focus,\n"
        "QPushButton#CreditPayBtn:focus"
    )
    focus_body = _extract_rule_body(qss, focus_sel).lower()
    assert "outline: none" in focus_body
    assert f"border: 2px solid {tokens['TEXT'].lower()}" in focus_body

    # #CreditPayBtn:focus must not remain in the old accent-button outline-color rule
    accent_focus_blocks = re.findall(r"([^{}]*outline-color\s*:[^}]*\})", qss)
    for block in accent_focus_blocks:
        assert "CreditPayBtn:focus" not in block, f"{theme}: #CreditPayBtn:focus leaked into accent outline-color"

    shortcut_body = _extract_rule_body(qss, "QPushButton#BtnPay QLabel#lblShortcut").lower()
    assert f"color: {on_primary}" in shortcut_body
    assert "rgba(0, 0, 0, 0.40)" in shortcut_body

    # Cyan accent buttons must stay on ACCENT / ON_ACCENT (not migrated to PRIMARY_BTN)
    accent_body = _extract_rule_body(qss, 'QPushButton[class="accent"]').lower()
    assert f"background-color: {tokens['ACCENT'].lower()}" in accent_body
    assert f"color: {tokens['ON_ACCENT'].lower()}" in accent_body


@pytest.mark.parametrize("theme", ["Dark", "Light"])
def test_issue_1082_about_dialog_primary_buttons_use_on_primary_and_spacing(qtbot, monkeypatch, theme):
    """AboutDialog primary green buttons must use ON_PRIMARY white icons with gap spacing (not cyan ACCENT)."""
    monkeypatch.setattr(ThemeService, "current_theme", theme)
    dlg = AboutDialog()
    qtbot.addWidget(dlg)

    expected_primary = QColor(THEME_TOKENS[theme]["ON_PRIMARY"])
    expected_rgb = (expected_primary.red(), expected_primary.green(), expected_primary.blue())
    accent = QColor(ThemeService.get_accent_color())
    accent_rgb = (accent.red(), accent.green(), accent.blue())

    for btn in (dlg.btn_user_guide, dlg.btn_check_updates):
        assert btn.iconSize().width() > btn.iconSize().height(), "Primary button icon must include trailing gap"
        rgb = _sample_opaque_rgb(btn)
        assert rgb == expected_rgb, f"{theme} primary icon RGB {rgb} != ON_PRIMARY {expected_rgb}"
        assert rgb != accent_rgb, f"{theme} primary icon must not use ACCENT {accent_rgb}"

    for btn in (dlg.btn_report_problem, dlg.btn_suggest_feature, dlg.btn_licence, dlg.btn_privacy):
        assert btn.iconSize().width() > btn.iconSize().height(), "Secondary button icon must include trailing gap"


def test_issue_1082_user_view_and_warranty_policies_theme_aware_icons(qtbot, db_session, monkeypatch):
    """UserView and WarrantyPoliciesView icons must use ON_PRIMARY on primary buttons and adapt on theme switch."""
    monkeypatch.setattr(ThemeService, "current_theme", "Dark")
    user_view = UserView()
    qtbot.addWidget(user_view)
    warranty_view = WarrantyPoliciesView()
    qtbot.addWidget(warranty_view)

    # Primary buttons must have trailing icon gap and white ON_PRIMARY icons
    for btn in (user_view.btn_add, warranty_view.btn_new):
        assert btn.iconSize().width() > btn.iconSize().height()
        assert _sample_opaque_rgb(btn) == (255, 255, 255)

    # Switch to Light theme via real ThemeService callback dispatch: secondary icons must NOT remain white
    monkeypatch.setattr(ThemeService, "current_theme", "Light")
    expected_light = QColor(ThemeService.get_icon_color())
    expected_light_rgb = (expected_light.red(), expected_light.green(), expected_light.blue())
    for cb in list(ThemeService.theme_change_callbacks):
        cb()

    for btn in (user_view.btn_perms, user_view.btn_roles, warranty_view.btn_lookup, warranty_view.btn_claims):
        assert btn.iconSize().width() > btn.iconSize().height()
        assert _sample_opaque_rgb(btn) == expected_light_rgb


@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_issue_1082_about_dialog_fits_without_horizontal_clipping(qtbot, lang: str):
    """AboutDialog must size cleanly for localized 2-column button rows without right-edge clipping."""
    from cbpos.i18n import set_language

    set_language(lang)
    try:
        dlg = AboutDialog()
        qtbot.addWidget(dlg)
        dlg.show()
        qtbot.waitExposed(dlg)
        assert dlg.width() <= 1366
        assert dlg._container.sizeHint().width() <= dlg._scroll_area.viewport().width()
    finally:
        set_language("en")


def test_issue_1082_side_menu_has_no_help_button(qtbot):
    """SideMenu must drop duplicate Help & About while keeping side_menu.help_about for header buttons."""
    menu = SideMenu()
    qtbot.addWidget(menu)
    assert not hasattr(menu, "btn_help")
    assert not hasattr(menu, "help_clicked")

    for lang in ("en", "si", "ta"):
        data = json.loads((I18N_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        assert "help_about" in data.get("side_menu", {}), f"{lang}.json missing side_menu.help_about"


def test_issue_1082_about_fits_wide_localized_action_row(qtbot):
    """Simulate wide fallback font metrics independently of the host's Tamil fonts."""
    dialog = AboutDialog()
    qtbot.addWidget(dialog)
    for button in (dialog.btn_report_problem, dialog.btn_suggest_feature):
        button.setMinimumWidth(372)
    dialog.show()
    qtbot.waitExposed(dialog)

    assert dialog._container.sizeHint().width() >= 802
    assert dialog._container.sizeHint().width() <= dialog._scroll_area.viewport().width()
    assert dialog.width() <= 1024
