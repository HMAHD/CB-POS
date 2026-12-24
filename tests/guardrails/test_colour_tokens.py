"""Theme colours come only from cbpos/ui/styles/tokens.py (D20).

The QSS files may reference colours only as {{TOKEN}}; hex values inside
attribute selectors (e.g. [btnColor="#FFDC00"]) match values set in code
and are allowed.
"""

import re
from pathlib import Path

from cbpos.ui.styles.tokens import THEME_TOKENS

STYLES = Path(__file__).resolve().parents[2] / "cbpos" / "ui" / "styles"
_NON_COLOUR_PLACEHOLDERS = {"FONT_FAMILY", "FONT_SIZE"}


def _declarations(name: str) -> str:
    text = (STYLES / name).read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"\[[^\]]*\]", "", text)  # attribute selectors


def test_qss_has_no_raw_hex_colours():
    for name in ("dark.qss", "light.qss"):
        assert re.findall(r"#[0-9A-Fa-f]{3,8}\b", _declarations(name)) == [], f"{name}: use a {{{{TOKEN}}}}"


def test_every_placeholder_is_a_defined_token():
    for name in ("dark.qss", "light.qss"):
        used = set(re.findall(r"\{\{([A-Z0-9_]+)\}\}", (STYLES / name).read_text(encoding="utf-8")))
        unknown = used - _NON_COLOUR_PLACEHOLDERS - set(THEME_TOKENS["Dark"])
        assert unknown == set(), f"{name} uses undefined tokens: {sorted(unknown)}"


def test_both_themes_define_the_same_tokens():
    assert set(THEME_TOKENS["Dark"]) == set(THEME_TOKENS["Light"])


def test_token_values_are_hex_colours():
    for theme, tokens in THEME_TOKENS.items():
        for name, value in tokens.items():
            assert re.fullmatch(r"#[0-9A-F]{6}", value), f"{theme}.{name} = {value!r}"


def _relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.1 relative luminance for a #RRGGBB hex string."""
    hex_color = hex_color.lstrip("#")
    channels = []
    for i in (0, 2, 4):
        c = int(hex_color[i : i + 2], 16) / 255.0
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two #RRGGBB hex strings."""
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def test_issue_1082_primary_btn_wcag_aa_contrast():
    """Primary green button tokens must meet WCAG AA (>= 4.5:1) in both themes (D57)."""
    for theme in ("Dark", "Light"):
        tokens = THEME_TOKENS[theme]
        for key in ("PRIMARY_BTN", "PRIMARY_BTN_HOVER", "ON_PRIMARY"):
            assert key in tokens, f"{theme} missing {key}"
        assert tokens["PRIMARY_BTN"] != "#16A34A", f"{theme}.PRIMARY_BTN must not use failing #16A34A"
        normal_ratio = _contrast_ratio(tokens["ON_PRIMARY"], tokens["PRIMARY_BTN"])
        hover_ratio = _contrast_ratio(tokens["ON_PRIMARY"], tokens["PRIMARY_BTN_HOVER"])
        assert normal_ratio >= 4.5, f"{theme} PRIMARY_BTN contrast {normal_ratio:.2f}:1 < 4.5:1"
        assert hover_ratio >= 4.5, f"{theme} PRIMARY_BTN_HOVER contrast {hover_ratio:.2f}:1 < 4.5:1"
