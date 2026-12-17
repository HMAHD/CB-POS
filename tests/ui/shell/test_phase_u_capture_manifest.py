"""Structural contract for the Phase U visual-baseline capture manifest."""

from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path

from PIL import Image
from PyQt6.QtWidgets import QLabel, QLineEdit, QWidget

from scripts import capture_phase_u_screenshots as capture

EXPECTED_SURFACES = (
    "login",
    "sales",
    "management_dashboard",
    "management_inventory",
    "management_purchasing",
    "management_credit_book",
    "management_reports",
    "management_documents",
    "management_users",
    "management_price_lists",
    "management_promotions",
    "management_stock_take",
    "management_reorder",
    "management_warranty",
    "settings_shop_info",
    "settings_sales_tax",
    "settings_documents",
    "settings_hardware",
    "settings_receipts",
    "settings_system",
    "settings_network",
    "settings_payment_methods",
    "settings_data_safety",
    "settings_admin_tools",
    "settings_features",
)


def test_capture_specs_cover_every_primary_surface_once() -> None:
    specs = capture.capture_specs()

    assert tuple(spec.name for spec in specs) == EXPECTED_SURFACES
    assert len({spec.name for spec in specs}) == len(EXPECTED_SURFACES)
    assert [field.name for field in fields(capture.CaptureSpec)][:3] == ["name", "factory", "prepare"]
    assert all(callable(spec.factory) for spec in specs)
    assert {spec.evidence_kind for spec in specs} == {"synthetic"}


def test_sales_primary_state_hides_one_shot_printer_notice(qapp) -> None:
    widget = QWidget()
    widget.printer_notice = QLabel("printer warning", widget)
    widget.show()
    widget.printer_notice.show()
    spec = next(spec for spec in capture.capture_specs() if spec.name == "sales")

    assert spec.prepare is not None
    spec.prepare(widget)

    assert widget.printer_notice.isHidden()


def test_sensitive_local_paths_are_redacted_before_capture(qapp) -> None:
    widget = QWidget()
    label = QLabel("Database: /Users/person/private/cbpos.db", widget)
    field = QLineEdit("/Users/person/private/backups", widget)
    label.setToolTip("Open /Users/person/private")

    capture.redact_local_paths(widget, roots=(Path("/Users/person"),))

    assert label.text() == "Database: /AUDIT/private/cbpos.db"
    assert label.toolTip() == "Open /AUDIT/private"
    assert field.text() == "/AUDIT/private/backups"


def test_manifest_is_exact_six_combination_matrix_at_release_viewport() -> None:
    rows = capture.manifest_rows(capture.capture_specs(), baseline_sha="69fd64a")

    expected = {
        (surface, theme, language)
        for surface in EXPECTED_SURFACES
        for theme in ("dark", "light")
        for language in ("en", "si", "ta")
    }
    actual = {(row["surface"], row["theme"], row["language"]) for row in rows}

    assert actual == expected
    assert len(rows) == len(EXPECTED_SURFACES) * 6
    assert all(row["viewport"] == [1366, 768] for row in rows)
    assert all(row["baseline_sha"] == "69fd64a" for row in rows)
    assert all(row["journey_state"] for row in rows)
    assert all(row["evidence_kind"] in {"real-flow", "synthetic"} for row in rows)
    assert all(row["manual_review"] == "pending-review" for row in rows)


def test_manifest_filenames_are_stable_and_relative() -> None:
    rows = capture.manifest_rows(capture.capture_specs(), baseline_sha="69fd64a")

    for row in rows:
        expected = f"phase_u__{row['surface']}__{row['theme']}__{row['language']}__1366x768.png"
        assert row["file"] == expected
        assert not Path(row["file"]).is_absolute()


def test_check_rows_rejects_missing_unreadable_and_pending_files(tmp_path: Path) -> None:
    row = capture.manifest_rows(capture.capture_specs()[:1], baseline_sha="69fd64a")[0]

    errors = capture.check_rows([row], tmp_path)
    assert any("missing" in error for error in errors)

    target = tmp_path / row["file"]
    target.write_bytes(b"not a png")
    errors = capture.check_rows([row], tmp_path)
    assert any("unreadable PNG" in error for error in errors)

    Image.new("RGB", (1, 1), "white").save(target)
    errors = capture.check_rows([row], tmp_path)
    assert any("pending-review" in error for error in errors)

    row["manual_review"] = "pass"
    assert capture.check_rows([row], tmp_path) == []


def test_check_manifest_rejects_an_incomplete_matrix(tmp_path: Path) -> None:
    rows = capture.manifest_rows(capture.capture_specs(), baseline_sha="69fd64a")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(rows[:-1]), encoding="utf-8")

    errors = capture.check_manifest(manifest, tmp_path)

    assert any("matrix" in error for error in errors)


def test_capture_tool_contains_no_pixel_or_colour_comparison() -> None:
    source = Path(capture.__file__).read_text(encoding="utf-8")

    for forbidden in ("pixelColor(", "getpixel(", "ImageChops", "compare_ssim", "pixel("):
        assert forbidden not in source
