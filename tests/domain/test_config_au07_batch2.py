"""Domain regression tests for AU07 Batch 2: D23, D24, D25, D26."""

import json
from types import SimpleNamespace

import pytest

from cbpos.core.models import AuditLog, Role, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.settings_audit_service import SettingsAuditService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.audit_format import format_audit_details


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    """Point ConfigService at a throwaway settings.json and restore class state."""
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
    role = Role(name="AdminAU07Batch2", access_level=1)
    db_session.add(role)
    db_session.flush()
    user = User(username="admin_au07_b2", pin_hash=AuthService.hash_pin("1234"), role_id=role.id, is_active=True)
    db_session.add(user)
    db_session.flush()
    monkeypatch.setattr(AuthService, "get_current_user", lambda: SimpleNamespace(id=user.id))
    return user


# ---------------------------------------------------------------------------
# D23 — Atomic save with backup write failure rollback
# ---------------------------------------------------------------------------


def test_d23_backup_write_failure_rolls_back_main_file_memory_and_audit(
    isolated_settings, db_session, admin_actor, monkeypatch
):
    """When writing settings.json.bak fails, main file, backup, memory, reload, and audit stay on old state."""
    initial = dict(ConfigService.DEFAULTS)
    initial["vat_registered"] = False
    initial["tax_vat_rate"] = 18.0
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    bak_path = isolated_settings.with_name("settings.json.bak")
    assert json.loads(isolated_settings.read_text(encoding="utf-8"))["vat_registered"] is False
    assert json.loads(bak_path.read_text(encoding="utf-8"))["vat_registered"] is False

    real_write = ConfigService._write_restricted

    def fail_backup_only(path: str, content: str, encoding: str = "utf-8"):
        if path.endswith(".bak"):
            raise OSError("Simulated backup write failure")
        return real_write(path, content, encoding)

    monkeypatch.setattr(ConfigService, "_write_restricted", staticmethod(fail_backup_only))

    before_audit = db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").count()

    with pytest.raises(OSError, match="Simulated backup write failure"):
        SettingsAuditService.save_settings({"vat_registered": True}, user_id=admin_actor.id)

    # In-memory state, main file, backup file, and audit log must all agree VAT stayed False.
    assert ConfigService.get("vat_registered") is False
    assert json.loads(isolated_settings.read_text(encoding="utf-8"))["vat_registered"] is False
    assert json.loads(bak_path.read_text(encoding="utf-8"))["vat_registered"] is False
    assert db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").count() == before_audit

    # Simulated restart must also agree VAT stayed False.
    ConfigService.reload()
    assert ConfigService.get("vat_registered") is False


def test_d23_backup_replace_failure_rolls_back_main_file(isolated_settings, monkeypatch):
    """When os.replace fails specifically on settings.json.bak, main file is rolled back."""
    import os

    initial = dict(ConfigService.DEFAULTS)
    initial["vat_registered"] = False
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    real_replace = os.replace

    def fail_bak_replace(src, dst):
        if str(dst).endswith(".bak"):
            raise OSError("Simulated backup replace failure")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_bak_replace)

    with pytest.raises(OSError, match="Simulated backup replace failure"):
        ConfigService.update_all({"vat_registered": True}, raise_errors=True)

    assert ConfigService.get("vat_registered") is False
    assert json.loads(isolated_settings.read_text(encoding="utf-8"))["vat_registered"] is False
    bak_path = isolated_settings.with_name("settings.json.bak")
    assert json.loads(bak_path.read_text(encoding="utf-8"))["vat_registered"] is False


def test_d23_snapshot_read_failure_fails_closed_without_overwriting_main_file(isolated_settings, monkeypatch):
    """If capturing the raw-byte rollback snapshot fails, save() raises before overwriting settings.json."""
    import builtins

    original_bytes = b'{\r\n    "vat_registered": false,\r\n    "shop_name": "Keep Me"\r\n}\r\n'
    isolated_settings.write_bytes(original_bytes)
    ConfigService._settings = {**ConfigService.DEFAULTS, "vat_registered": True, "shop_name": "Overwrite Attempt"}

    real_open = builtins.open

    def fail_rb_open(path, mode="r", *args, **kwargs):
        if str(path) == str(isolated_settings) and "b" in mode and "r" in mode:
            raise OSError("Simulated snapshot read failure")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fail_rb_open)

    with pytest.raises(OSError, match="Simulated snapshot read failure"):
        ConfigService.save(raise_errors=True)

    assert isolated_settings.read_bytes() == original_bytes


def test_d23_backup_failure_restores_exact_crlf_bytes(isolated_settings, monkeypatch):
    """Rollback writes raw bytes so CRLF line endings in the prior settings.json are preserved."""
    original_bytes = b'{\r\n    "vat_registered": false,\r\n    "shop_name": "CRLF Shop"\r\n}\r\n'
    isolated_settings.write_bytes(original_bytes)
    ConfigService._settings = {**ConfigService.DEFAULTS, "vat_registered": False, "shop_name": "CRLF Shop"}

    real_write = ConfigService._write_restricted

    def fail_bak_only(path: str, content: str, encoding: str = "utf-8"):
        if path.endswith(".bak"):
            raise OSError("Simulated backup write failure")
        return real_write(path, content, encoding)

    monkeypatch.setattr(
        ConfigService, "_write_restricted", classmethod(lambda _cls, p, c, e="utf-8": fail_bak_only(p, c, e))
    )

    with pytest.raises(OSError, match="Simulated backup write failure"):
        ConfigService.update_all({"vat_registered": True}, raise_errors=True)

    assert ConfigService.get("vat_registered") is False
    assert isolated_settings.read_bytes() == original_bytes


# ---------------------------------------------------------------------------
# D24 — sscl_registered tracked in SettingsAuditService
# ---------------------------------------------------------------------------


def test_d24_sscl_registered_toggle_audited_both_directions_and_unchanged_skipped(
    isolated_settings, db_session, admin_actor
):
    """Toggling sscl_registered False->True and True->False writes audit rows; unchanged save writes none."""
    initial = dict(ConfigService.DEFAULTS)
    initial["sscl_registered"] = False
    ConfigService._settings = initial
    ConfigService.save(raise_errors=True)

    # Unchanged save -> no audit row
    wrote = SettingsAuditService.save_settings({"sscl_registered": False}, user_id=admin_actor.id)
    assert wrote is False
    assert db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").count() == 0

    # False -> True -> one audit row
    wrote_on = SettingsAuditService.save_settings({"sscl_registered": True}, user_id=admin_actor.id)
    assert wrote_on is True
    rows = db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").all()
    assert len(rows) == 1
    assert rows[0].user_id == admin_actor.id
    assert json.loads(rows[0].details) == {"sscl_registered": {"old": False, "new": True}}
    assert "sscl_registered" in format_audit_details(rows[0].action, rows[0].details)

    # True -> True -> no extra row
    wrote_same = SettingsAuditService.save_settings({"sscl_registered": True}, user_id=admin_actor.id)
    assert wrote_same is False
    assert db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").count() == 1

    # True -> False -> one more audit row
    wrote_off = SettingsAuditService.save_settings({"sscl_registered": False}, user_id=admin_actor.id)
    assert wrote_off is True
    rows = db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").order_by(AuditLog.id).all()
    assert len(rows) == 2
    assert json.loads(rows[1].details) == {"sscl_registered": {"old": True, "new": False}}


def test_d24_legacy_config_without_sscl_registered_inherits_vat_registered(isolated_settings, db_session, admin_actor):
    """When legacy settings lack sscl_registered, saving True with vat_registered=True skips audit; False audits True->False."""
    legacy = dict(ConfigService.DEFAULTS)
    legacy["vat_registered"] = True
    legacy.pop("sscl_registered", None)
    ConfigService._settings = legacy
    ConfigService.save(raise_errors=True)

    # Matching inherited value -> no spurious None->True audit row
    wrote_same = SettingsAuditService.save_settings({"sscl_registered": True}, user_id=admin_actor.id)
    assert wrote_same is False
    assert db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").count() == 0

    # Changing from inherited True to False -> audits True -> False
    wrote_off = SettingsAuditService.save_settings({"sscl_registered": False}, user_id=admin_actor.id)
    assert wrote_off is True
    rows = db_session.query(AuditLog).filter_by(action="TAX_RATE_CHANGE").all()
    assert len(rows) == 1
    assert json.loads(rows[0].details) == {"sscl_registered": {"old": True, "new": False}}


# ---------------------------------------------------------------------------
# D25 — Per-terminal preferences consistent in get(), get_all(), update_all()
# ---------------------------------------------------------------------------


def test_d25_network_mode_per_terminal_get_all_and_update_all_match_get(isolated_settings):
    """In network mode, get_all() and update_all() resolve the active terminal's preference keys."""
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

    assert ConfigService.get("language") == "si"
    assert ConfigService.get_all()["language"] == "si"

    # Update language on T01 via update_all
    ConfigService.update_all({"language": "ta"}, raise_errors=True)
    ConfigService.reload()

    assert ConfigService.get("language") == "ta"
    assert ConfigService.get_all()["language"] == "ta"
    saved_disk = json.loads(isolated_settings.read_text(encoding="utf-8"))
    assert saved_disk["T01.language"] == "ta"
    assert saved_disk["language"] == "en"
    assert saved_disk["T02.language"] == "en"

    # Switch to T02 and verify it stays isolated on English
    saved_disk["terminal_id"] = "T02"
    isolated_settings.write_text(json.dumps(saved_disk), encoding="utf-8")
    ConfigService.reload()

    assert ConfigService.get("language") == "en"
    assert ConfigService.get_all()["language"] == "en"


def test_d25_update_all_preserves_explicit_global_and_terminal_override(isolated_settings):
    """When caller explicitly supplies both global fallback and prefixed key, neither clobbers the other."""
    ConfigService._settings = dict(ConfigService.DEFAULTS)
    ConfigService.update_all(
        {"db_mode": "network", "terminal_id": "T01", "language": "en", "T01.language": "si"},
        raise_errors=True,
    )
    saved_disk = json.loads(isolated_settings.read_text(encoding="utf-8"))
    assert saved_disk["language"] == "en"
    assert saved_disk["T01.language"] == "si"
    assert ConfigService.get("language") == "si"
    assert ConfigService.get_all()["language"] == "si"


def test_d25_update_all_get_all_roundtrip_routes_edit_to_active_terminal(isolated_settings):
    """Editing only the unprefixed key on a dict from get_all() updates the active terminal, not the global fallback."""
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

    cfg = ConfigService.get_all()
    assert cfg["language"] == "si"
    assert cfg["T01.language"] == "si"
    cfg["language"] = "ta"
    ConfigService.update_all(cfg, raise_errors=True)

    saved_disk = json.loads(isolated_settings.read_text(encoding="utf-8"))
    assert saved_disk["T01.language"] == "ta"
    assert saved_disk["language"] == "en"
    assert saved_disk["T02.language"] == "en"
    ConfigService.reload()
    assert ConfigService.get("language") == "ta"
    assert ConfigService.get_all()["language"] == "ta"


# ---------------------------------------------------------------------------
# D26 — ThemeService rejects font_size outside 8..24
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_size", [7, 25, 36, 0, -5, "abc", True, None])
def test_d26_theme_service_falls_back_to_12_for_out_of_range_font_size(monkeypatch, bad_size):
    monkeypatch.setattr(ConfigService, "get", lambda key: bad_size if key == "font_size" else None)
    css = ThemeService.render_stylesheet("Dark")
    assert "font-size: 12px;" in css


@pytest.mark.parametrize("valid_size", [8, 12, 24])
def test_d26_theme_service_accepts_font_size_limits(monkeypatch, valid_size):
    monkeypatch.setattr(ConfigService, "get", lambda key: valid_size if key == "font_size" else None)
    css = ThemeService.render_stylesheet("Dark")
    assert f"font-size: {valid_size}px;" in css
