"""UI regression tests for AU07 Batch 2: X14-X17 and D23-D26."""

import json
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox, QVBoxLayout, QWidget

from cbpos.core.constants.features import Features
from cbpos.core.models import AuditLog, FeatureFlag, Role, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.services.warranty_service import WarrantyService
from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.views.settings_pages import HardwarePage, SalesTaxPage, ShopInfoPage, SystemPage

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture(autouse=True)
def english_lang():
    original = get_language()
    set_language("en")
    yield
    set_language(original)


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ConfigService, "SETTINGS_FILE", str(path))
    monkeypatch.setattr(ConfigService, "_settings", {})
    monkeypatch.setattr(ConfigService, "_loaded_from_defaults_after_failure", False)
    monkeypatch.setattr(ConfigService, "_rename_failed", False)
    monkeypatch.setattr(ConfigService, "_recovery_reason", None)
    monkeypatch.setattr(ConfigService, "_corrupt_filename", None)
    monkeypatch.setattr(ConfigService, "_frozen", False)
    return path


@pytest.fixture
def admin_actor(db_session, monkeypatch):
    role = Role(name="AdminAU07UIB2", access_level=1)
    db_session.add(role)
    db_session.flush()
    user = User(username="admin_au07_ui_b2", pin_hash=AuthService.hash_pin("1234"), role_id=role.id, is_active=True)
    db_session.add(user)
    db_session.flush()
    monkeypatch.setattr(AuthService, "get_current_user", lambda: SimpleNamespace(id=user.id))
    return user


# ---------------------------------------------------------------------------
# X14 — Failed reset propagates error, restores fields/dirty state, no success
# ---------------------------------------------------------------------------


def test_x14_failed_reset_shows_error_and_preserves_ui_memory_disk_and_dirty(
    isolated_settings, db_session, admin_actor, monkeypatch
):
    from cbpos.ui.views.settings_view import SettingsView

    initial = dict(ConfigService.DEFAULTS)
    initial.update({"vat_registered": True, "tax_vat_rate": 15.0})
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda p, w: True)
    view = SettingsView()
    try:
        tax_page: SalesTaxPage = view.pages[view.SALES_TAX_PAGE]
        # Dirty the page before attempting reset
        tax_page.spin_vat.setValue(14.0)
        QApplication.processEvents()
        assert view.btn_sales_tax.is_unsaved()

        info_calls = []
        crit_calls = []

        def fail_write(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(ConfigService, "_write_restricted", staticmethod(fail_write))
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: info_calls.append(a))
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: crit_calls.append(a))

        tax_page._reset_to_defaults()
        QApplication.processEvents()

        # Must report error, NOT success
        assert len(crit_calls) == 1
        assert info_calls == []
        # UI fields and dirty marker must stay untouched
        assert tax_page.chk_vat_registered.isChecked() is True
        assert tax_page.spin_vat.value() == 14.0
        assert view.btn_sales_tax.is_unsaved()
        # Memory, disk, and simulated restart must all match original saved values
        assert ConfigService.get("vat_registered") is True
        assert ConfigService.get("tax_vat_rate") == 15.0
        assert json.loads(isolated_settings.read_text(encoding="utf-8"))["tax_vat_rate"] == 15.0
        ConfigService.reload()
        assert ConfigService.get("vat_registered") is True
        assert ConfigService.get("tax_vat_rate") == 15.0
        # No audit record written on failure
        assert db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").count() == 0
    finally:
        view.deleteLater()


# ---------------------------------------------------------------------------
# X15 — Successful tax reset writes one AuditLog row; failed reset writes none
# ---------------------------------------------------------------------------


def test_x15_tax_reset_writes_single_audit_record_with_actor_and_old_new(
    isolated_settings, db_session, admin_actor, monkeypatch
):
    initial = dict(ConfigService.DEFAULTS)
    initial.update({"vat_registered": True, "tax_vat_rate": 15.0})
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    page = SalesTaxPage()
    try:
        page.load(ConfigService.get_all())
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)

        page._reset_to_defaults()

        assert ConfigService.get("vat_registered") is False
        assert ConfigService.get("tax_vat_rate") == 18.0
        disk = json.loads(isolated_settings.read_text(encoding="utf-8"))
        assert disk["vat_registered"] is False
        assert disk["tax_vat_rate"] == 18.0

        rows = db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").all()
        assert len(rows) == 1
        assert rows[0].user_id == admin_actor.id
        details = json.loads(rows[0].details)
        assert details == {
            "tax_vat_rate": {"old": 15.0, "new": 18.0},
            "vat_registered": {"old": True, "new": False},
        }
    finally:
        page.deleteLater()


# ---------------------------------------------------------------------------
# X16 — Invalid input does not block Reset to Defaults
# ---------------------------------------------------------------------------


def test_x16_invalid_scale_prefix_does_not_block_hardware_reset(isolated_settings, db_session, monkeypatch):
    initial = dict(ConfigService.DEFAULTS)
    initial.update({"scale_barcode_prefix": "2", "tax_vat_rate": 21.0})
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    page = HardwarePage()
    try:
        page.load(ConfigService.get_all())
        assert page.input_scale_prefix.text() == "2"

        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)

        page._reset_to_defaults()

        assert page.input_scale_prefix.text() == "20"
        assert ConfigService.get("scale_barcode_prefix") == "20"
        # Other page's setting must remain untouched
        assert ConfigService.get("tax_vat_rate") == 21.0
    finally:
        page.deleteLater()


def test_x16_invalid_font_size_does_not_block_shop_info_reset(isolated_settings, db_session, monkeypatch):
    initial = dict(ConfigService.DEFAULTS)
    initial.update({"shop_name": "Broken Font Shop", "tax_vat_rate": 22.0})
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    page = ShopInfoPage()
    try:
        page.load(ConfigService.get_all())
        page.spin_font_size.setText("36")

        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)

        page._reset_to_defaults()

        assert page.spin_font_size.text() == str(ConfigService.DEFAULTS["font_size"])
        assert page.input_shop_name.text() == ConfigService.DEFAULTS["shop_name"]
        assert ConfigService.get("tax_vat_rate") == 22.0
    finally:
        page.deleteLater()


# ---------------------------------------------------------------------------
# X17 — System warranty switch reflects overriding Features flag
# ---------------------------------------------------------------------------


def test_x17_system_warranty_switch_respects_explicit_feature_flag(isolated_settings, db_session):
    FeatureFlags.invalidate_cache()
    flag = db_session.get(FeatureFlag, Features.WARRANTY)
    if flag is None:
        db_session.add(FeatureFlag(name=Features.WARRANTY, enabled=False))
    else:
        flag.enabled = False
    db_session.flush()
    FeatureFlags.invalidate_cache()

    page = SystemPage()
    try:
        page.load({"warranty_enabled": True})
        assert WarrantyService.is_enabled(session=db_session) is False
        assert page.chk_warranty_enabled.isChecked() is False
        assert page.chk_warranty_enabled.isEnabled() is False
        assert not page.lbl_warranty_override_hint.isHidden()
        assert page.save()["warranty_enabled"] is False

        # Even if code tries toggling the disabled checkbox directly, save() stays consistent
        page.chk_warranty_enabled.setChecked(True)
        assert page.save()["warranty_enabled"] is False

        # Flipping DB flag ON updates SystemPage on reload
        db_session.get(FeatureFlag, Features.WARRANTY).enabled = True
        db_session.flush()
        FeatureFlags.invalidate_cache()
        page.load({"warranty_enabled": False})
        assert WarrantyService.is_enabled(session=db_session) is True
        assert page.chk_warranty_enabled.isChecked() is True
        assert page.chk_warranty_enabled.isEnabled() is False
        assert page.save()["warranty_enabled"] is True
    finally:
        FeatureFlags.invalidate_cache()
        page.deleteLater()


def test_x17_system_warranty_unavailable_locks_ui_shows_unavailable_hint_and_preserves_setting(monkeypatch):
    """When feature flags cannot be read, UI fails closed without clobbering warranty_enabled in save()."""
    from cbpos.core.services.feature_flags import FEATURE_FLAG_UNAVAILABLE

    monkeypatch.setattr(
        FeatureFlags, "get_explicit", classmethod(lambda _cls, _name, session=None: FEATURE_FLAG_UNAVAILABLE)
    )

    page = SystemPage()
    try:
        page.load({"warranty_enabled": True})
        assert page.chk_warranty_enabled.isChecked() is False
        assert page.chk_warranty_enabled.isEnabled() is False
        assert not page.lbl_warranty_override_hint.isHidden()
        assert page.lbl_warranty_override_hint.text() == _t("settings.system.warranty_unavailable_hint")
        saved = page.save()
        assert "warranty_enabled" not in saved
    finally:
        page.deleteLater()


# ---------------------------------------------------------------------------
# D23 (UI end-to-end) — SettingsView.save_all() on backup error agrees everywhere
# ---------------------------------------------------------------------------


def test_d23_settings_view_backup_error_reconciles_all_surfaces(
    isolated_settings, db_session, admin_actor, monkeypatch
):
    from cbpos.ui.views.settings_view import SettingsView

    initial = dict(ConfigService.DEFAULTS)
    initial["vat_registered"] = False
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    monkeypatch.setattr("cbpos.core.utils.permission_helper.check_permission_with_override", lambda p, w: True)
    crit_messages = []
    info_messages = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _p, _t, msg, *a, **k: crit_messages.append(msg))
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, msg, *a, **k: info_messages.append(msg))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)

    view = SettingsView()
    try:
        view.pages[view.SALES_TAX_PAGE].chk_vat_registered.setChecked(True)

        real_write = ConfigService._write_restricted

        def fail_bak(path: str, content: str, encoding: str = "utf-8"):
            if path.endswith(".bak"):
                raise OSError("backup write failed")
            return real_write(path, content, encoding)

        monkeypatch.setattr(ConfigService, "_write_restricted", staticmethod(fail_bak))
        view.save_all()

        assert crit_messages == [_t("settings.save_failed")]
        assert info_messages == []
        assert ConfigService.get("vat_registered") is False
        assert json.loads(isolated_settings.read_text(encoding="utf-8"))["vat_registered"] is False
        assert (
            json.loads(isolated_settings.with_name("settings.json.bak").read_text(encoding="utf-8"))["vat_registered"]
            is False
        )
        assert db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").count() == 0

        ConfigService.reload()
        assert ConfigService.get("vat_registered") is False
    finally:
        view.deleteLater()


# ---------------------------------------------------------------------------
# D25 (UI end-to-end) — ShopInfoPage matches startup lookup on two terminals
# ---------------------------------------------------------------------------


def test_d25_shop_info_language_matches_startup_lookup_on_two_terminals(isolated_settings):
    raw = dict(ConfigService.DEFAULTS)
    raw.update(
        {
            "db_mode": "network",
            "terminal_id": "T01",
            "language": "en",
            "T01.language": "si",
            "T02.language": "en",
        }
    )
    isolated_settings.write_text(json.dumps(raw), encoding="utf-8")
    ConfigService.reload()

    page = ShopInfoPage()
    try:
        page.load(ConfigService.get_all())
        assert page.combo_language.currentData() == "si"
        assert ConfigService.get("language") == "si"

        # Choose Tamil on T01 and save
        ta_idx = page.combo_language.findData("ta")
        assert ta_idx >= 0
        page.combo_language.setCurrentIndex(ta_idx)
        ConfigService.update_all(page.save(), raise_errors=True)

        # Reopen after reload on T01
        ConfigService.reload()
        assert ConfigService.get("language") == "ta"
        page.load(ConfigService.get_all())
        assert page.combo_language.currentData() == "ta"

        # Switch to T02 and verify startup lookup & reopened page agree on English
        disk = json.loads(isolated_settings.read_text(encoding="utf-8"))
        disk["terminal_id"] = "T02"
        isolated_settings.write_text(json.dumps(disk), encoding="utf-8")
        ConfigService.reload()
        assert ConfigService.get("language") == "en"
        page.load(ConfigService.get_all())
        assert page.combo_language.currentData() == "en"
    finally:
        page.deleteLater()


# ---------------------------------------------------------------------------
# D26 — Font size validation, loaded bounds, and selector width at max size
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("valid", ["8", "12", "24"])
def test_d26_font_size_accepts_bounds(valid):
    page = ShopInfoPage()
    try:
        page.spin_font_size.setText(valid)
        page.validate()
        assert page.save()["font_size"] == int(valid)
    finally:
        page.deleteLater()


@pytest.mark.parametrize("invalid", ["", "7", "25", "36", "0", "-8", "12.5", "abc", " 12 "])
def test_d26_font_size_rejects_invalid_and_pasted_text(invalid):
    page = ShopInfoPage()
    try:
        page.spin_font_size.setText(invalid)
        with pytest.raises(ValueError):
            page.validate()
        with pytest.raises(ValueError):
            page.save()
    finally:
        page.deleteLater()


@pytest.mark.parametrize("bad_loaded", [7, 25, 36, "abc", None, True, False])
def test_d26_font_size_normalizes_invalid_loaded_values(bad_loaded):
    page = ShopInfoPage()
    try:
        page.load({"font_size": bad_loaded})
        assert page.spin_font_size.text() == "12"
        assert page.save()["font_size"] == 12
    finally:
        page.deleteLater()


def test_d26_theme_selector_fits_text_at_max_font_size(qapp, monkeypatch):
    from cbpos.infrastructure.resource_loader import ResourceLoader

    ResourceLoader.load_fonts()
    prev_handler = ThemeService._set_stylesheet
    prev_theme = ThemeService.current_theme
    prev_stylesheet = qapp.styleSheet()
    ThemeService.set_stylesheet_handler(qapp.setStyleSheet)
    monkeypatch.setattr(ConfigService, "get", lambda key: 24 if key == "font_size" else None)

    host = QWidget()
    host.setObjectName("SettingsContent")
    lay = QVBoxLayout(host)
    page = ShopInfoPage()
    lay.addWidget(page)
    try:
        ThemeService.apply_theme("Dark")
        host.show()
        QApplication.processEvents()
        page.combo_theme.ensurePolished()
        fm = page.combo_theme.fontMetrics()
        max_text = max(fm.horizontalAdvance(page.combo_theme.itemText(i)) for i in range(page.combo_theme.count()))
        assert page.combo_theme.maximumWidth() >= max_text
        assert page.combo_theme.width() >= max_text
    finally:
        host.close()
        host.deleteLater()
        ThemeService.set_stylesheet_handler(prev_handler)
        ThemeService.current_theme = prev_theme
        qapp.setStyleSheet(prev_stylesheet)
