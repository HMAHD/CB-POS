"""Regression tests for #1084: DatabaseSetupDialog vector icons, button hierarchy, and i18n emoji cleanup."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import set_language
from cbpos.ui.dialogs.database_setup_dialog import DatabaseSetupDialog

I18N_DIR = Path(__file__).resolve().parents[3] / "cbpos" / "i18n"


@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_issue_1084_i18n_removes_db_setup_emojis(lang: str) -> None:
    """db_setup must no longer carry empty_icon / demo_icon emoji strings in EN/SI/TA."""
    data = json.loads((I18N_DIR / f"{lang}.json").read_text(encoding="utf-8"))
    db_setup = data["db_setup"]
    assert "empty_icon" not in db_setup, f"{lang}.json still contains db_setup.empty_icon"
    assert "demo_icon" not in db_setup, f"{lang}.json still contains db_setup.demo_icon"
    for key, val in db_setup.items():
        if isinstance(val, str):
            assert "📊" not in val, f"{lang}.json db_setup.{key} contains emoji 📊"
            assert "🎪" not in val, f"{lang}.json db_setup.{key} contains emoji 🎪"


@pytest.mark.parametrize("theme", ["Dark", "Light"])
@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_issue_1084_vector_icons_button_hierarchy_and_pre_db_safety(qtbot, monkeypatch, theme: str, lang: str) -> None:
    """DatabaseSetupDialog must render vector pixmaps, primary/secondary buttons, and never call ConfigService."""
    assert not hasattr(DatabaseSetupDialog, "_set_loading"), "Dead _set_loading() method should be removed"

    monkeypatch.setattr(ThemeService, "current_theme", theme)

    def _forbid_db(*_args, **_kwargs):
        raise AssertionError("DatabaseSetupDialog must not touch ConfigService/DB before setup")

    monkeypatch.setattr(ConfigService, "get", _forbid_db)

    set_language(lang)
    try:
        dlg = DatabaseSetupDialog()
        qtbot.addWidget(dlg)

        assert dlg.minimumWidth() >= 600
        assert dlg.minimumHeight() >= 420

        empty_pm = dlg.lbl_empty_icon.pixmap()
        demo_pm = dlg.lbl_demo_icon.pixmap()
        assert empty_pm is not None and not empty_pm.isNull()
        assert demo_pm is not None and not demo_pm.isNull()

        assert dlg.btn_empty.objectName() == "BtnStartFresh"
        assert dlg.btn_empty.property("class") == "primary"
        assert dlg.btn_empty.isDefault()
        assert dlg.btn_demo.objectName() == "BtnLoadDemo"
        assert dlg.btn_demo.property("class") == "secondary"

        dlg.show()
        qtbot.waitExposed(dlg)
        assert dlg.width() <= 1366
        assert dlg.height() <= 768
        assert abs(dlg.empty_card.width() - dlg.demo_card.width()) <= 1
        assert dlg.btn_demo.width() >= dlg.btn_demo.sizeHint().width()

        dlg.btn_empty.click()
        assert dlg.choice == DatabaseSetupDialog.CHOICE_EMPTY

        dlg2 = DatabaseSetupDialog()
        qtbot.addWidget(dlg2)
        dlg2.btn_demo.click()
        assert dlg2.choice == DatabaseSetupDialog.CHOICE_DEMO
    finally:
        set_language("en")
