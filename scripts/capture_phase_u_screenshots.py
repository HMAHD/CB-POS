"""Capture the Phase U dark/light and trilingual visual baseline."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PIL import Image  # noqa: E402
from PyQt6.QtCore import QEvent  # noqa: E402
from PyQt6.QtGui import QFont  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QWidget  # noqa: E402

from cbpos.core.database import Database  # noqa: E402
from cbpos.core.reports import register_all_reports  # noqa: E402
from cbpos.core.services.theme_service import ThemeService  # noqa: E402
from cbpos.i18n import set_language  # noqa: E402
from cbpos.infrastructure.resource_loader import ResourceLoader  # noqa: E402

THEMES = ("dark", "light")
LANGUAGES = ("en", "si", "ta")
VIEWPORT = (1366, 768)
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "docs/remediation/phase-u/evidence/screenshots"
DEFAULT_MANIFEST = PROJECT_ROOT / "docs/remediation/phase-u/evidence/screenshot_manifest.json"


@dataclass(frozen=True)
class CaptureSpec:
    """One stable surface/state included in every theme/language combination."""

    name: str
    factory: Callable[[], QWidget]
    prepare: Callable[[QWidget], None] | None = None
    journey_state: str = ""
    evidence_kind: Literal["real-flow", "synthetic"] = "synthetic"


def _login_factory() -> QWidget:
    from cbpos.ui.views.login_view import LoginView

    return LoginView()


def _sales_factory() -> QWidget:
    from cbpos.ui.views.sales_view import SalesView

    return SalesView()


def _prepare_sales(widget: QWidget) -> None:
    """Keep the empty-cart state independent of the one-shot printer notice."""
    widget.printer_notice.hide()


def _management_factory() -> QWidget:
    from cbpos.ui.views.management_view import ManagementView

    return ManagementView()


def _settings_factory() -> QWidget:
    from cbpos.ui.views.settings_view import SettingsView

    return SettingsView()


def _management_tab(index: int) -> Callable[[QWidget], None]:
    def prepare(widget: QWidget) -> None:
        widget.switch_tab(index)

    return prepare


def _settings_page(index: int) -> Callable[[QWidget], None]:
    def prepare(widget: QWidget) -> None:
        widget.switch_page(index)

    return prepare


def capture_specs() -> list[CaptureSpec]:
    """Return the ordered primary-surface capture contract."""
    management = (
        ("dashboard", 0, "J10/dashboard-seeded"),
        ("inventory", 1, "J08/inventory-seeded"),
        ("purchasing", 2, "J09/purchasing-seeded"),
        ("credit_book", 3, "J07/credit-book-seeded"),
        ("reports", 4, "J11/reports-initial"),
        ("documents", 5, "J06/documents-seeded"),
        ("users", 6, "J14/users-seeded"),
        ("price_lists", 7, "J08/price-lists-seeded"),
        ("promotions", 8, "J08/promotions-seeded"),
        ("stock_take", 9, "J10/stock-count-initial"),
        ("reorder", 10, "J10/reorder-seeded"),
        ("warranty", 11, "J15/warranty-seeded"),
    )
    settings = (
        ("shop_info", 0, "J13/shop-info"),
        ("sales_tax", 1, "J13/sales-tax"),
        ("documents", 2, "J13/document-settings"),
        ("hardware", 3, "J13/hardware-unconfigured"),
        ("receipts", 4, "J13/receipt-preview"),
        ("system", 5, "J13/system-update"),
        ("network", 6, "J13/network-standalone"),
        ("payment_methods", 7, "J04/payment-methods-seeded"),
        ("data_safety", 8, "J12/data-safety-seeded"),
        ("admin_tools", 9, "J13/admin-tools-initial"),
        ("features", 10, "J13/features-seeded"),
    )

    specs = [
        CaptureSpec("login", _login_factory, journey_state="J01/login-ready"),
        CaptureSpec("sales", _sales_factory, _prepare_sales, journey_state="J03/empty-cart"),
    ]
    specs.extend(
        CaptureSpec(
            f"management_{name}",
            _management_factory,
            _management_tab(index),
            journey_state,
        )
        for name, index, journey_state in management
    )
    specs.extend(
        CaptureSpec(
            f"settings_{name}",
            _settings_factory,
            _settings_page(index),
            journey_state,
        )
        for name, index, journey_state in settings
    )
    return specs


def filename_for(surface: str, theme: str, language: str) -> str:
    """Return a stable, relative PNG filename for one matrix cell."""
    return f"phase_u__{surface}__{theme}__{language}__1366x768.png"


def manifest_rows(specs: Sequence[CaptureSpec], baseline_sha: str) -> list[dict]:
    """Build the deterministic manifest rows before manual review."""
    return [
        {
            "surface": spec.name,
            "journey_state": spec.journey_state,
            "theme": theme,
            "language": language,
            "viewport": list(VIEWPORT),
            "baseline_sha": baseline_sha,
            "file": filename_for(spec.name, theme, language),
            "evidence_kind": spec.evidence_kind,
            "manual_review": "pending-review",
            "review_notes": "",
        }
        for theme in THEMES
        for language in LANGUAGES
        for spec in specs
    ]


def check_rows(rows: Sequence[dict], output_dir: Path) -> list[str]:
    """Check file readability and manual disposition without pixel comparison."""
    errors: list[str] = []
    allowed_dispositions = {"pass", "finding", "blocked"}
    required_keys = {
        "surface",
        "journey_state",
        "theme",
        "language",
        "viewport",
        "baseline_sha",
        "file",
        "evidence_kind",
        "manual_review",
    }

    for index, row in enumerate(rows, start=1):
        missing_keys = sorted(required_keys - set(row))
        if missing_keys:
            errors.append(f"row {index}: missing keys {missing_keys}")
            continue

        target = output_dir / row["file"]
        if not target.is_file():
            errors.append(f"{row['file']}: missing PNG")
        else:
            try:
                with Image.open(target) as image:
                    image.verify()
                    if image.format != "PNG":
                        raise ValueError(f"format is {image.format}")
            except Exception as exc:
                errors.append(f"{row['file']}: unreadable PNG ({exc})")

        disposition = row["manual_review"]
        if disposition not in allowed_dispositions:
            errors.append(f"{row['file']}: manual review is {disposition!r}")

    return errors


def check_manifest(manifest_path: Path, output_dir: Path) -> list[str]:
    """Check exact matrix completeness, PNG readability, and review completion."""
    if not manifest_path.is_file():
        return [f"manifest missing: {manifest_path}"]
    try:
        rows = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"manifest unreadable: {exc}"]
    if not isinstance(rows, list):
        return ["manifest root must be a list"]

    expected = {(spec.name, theme, language) for spec in capture_specs() for theme in THEMES for language in LANGUAGES}
    actual = {(row.get("surface"), row.get("theme"), row.get("language")) for row in rows if isinstance(row, dict)}
    errors: list[str] = []
    if actual != expected or len(rows) != len(expected):
        errors.append(
            "manifest matrix mismatch: "
            f"missing={sorted(expected - actual)}, extra={sorted(actual - expected)}, "
            f"rows={len(rows)}, expected={len(expected)}"
        )
    errors.extend(check_rows([row for row in rows if isinstance(row, dict)], output_dir))
    return errors


def redact_local_paths(widget: QWidget, roots: Sequence[Path] | None = None) -> None:
    """Replace machine-local roots in captured labels and fields."""
    sensitive_roots = roots or (Path.home(), PROJECT_ROOT)

    def redact(text: str) -> str:
        for root in sensitive_roots:
            text = text.replace(str(root), "/AUDIT")
        return text

    for widget_type in (QLabel, QLineEdit):
        for child in widget.findChildren(widget_type):
            child.setText(redact(child.text()))
            child.setToolTip(redact(child.toolTip()))


def _cleanup_widgets(app: QApplication, widgets: Sequence[QWidget]) -> None:
    for widget in widgets:
        widget.close()
        widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def capture_all(output_dir: Path, manifest_path: Path, baseline_sha: str) -> list[dict]:
    """Capture every primary surface across the six theme/language combinations."""
    Database()
    register_all_reports()
    app = QApplication.instance() or QApplication(sys.argv)
    primary_font = ResourceLoader.load_fonts()
    font = QFont(primary_font, 10)
    font.setFamilies(ResourceLoader.get_font_families())
    app.setFont(font)
    ThemeService.set_stylesheet_handler(app.setStyleSheet)

    specs = capture_specs()
    rows = manifest_rows(specs, baseline_sha)
    rows_by_key = {(row["surface"], row["theme"], row["language"]): row for row in rows}
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    for theme in THEMES:
        ThemeService.apply_theme(theme.capitalize())
        for language in LANGUAGES:
            set_language(language)
            cache: dict[Callable[[], QWidget], QWidget] = {}
            try:
                for spec in specs:
                    widget = cache.get(spec.factory)
                    if widget is None:
                        widget = spec.factory()
                        cache[spec.factory] = widget
                        widget.resize(*VIEWPORT)
                        widget.show()
                        app.processEvents()
                        QTest.qWait(25)
                    if spec.prepare is not None:
                        spec.prepare(widget)
                    widget.resize(*VIEWPORT)
                    widget.show()
                    app.processEvents()
                    QTest.qWait(25)

                    row = rows_by_key[(spec.name, theme, language)]
                    redact_local_paths(widget)
                    pixmap = widget.grab()
                    if pixmap.isNull() or not pixmap.save(str(output_dir / row["file"]), "PNG"):
                        raise RuntimeError(f"failed to capture {row['file']}")
                    print(f"captured {row['file']}", flush=True)
            finally:
                _cleanup_widgets(app, list(cache.values()))

    manifest_path.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return rows


def _current_sha() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=PROJECT_ROOT,
        text=True,
    ).strip()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--baseline-sha", default=None)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    output_dir = args.output_dir.resolve()
    manifest_path = args.manifest.resolve()
    if args.check:
        errors = check_manifest(manifest_path, output_dir)
        if errors:
            for error in errors:
                print(f"ERROR: {error}", file=sys.stderr)
            return 1
        print(f"PASS: {len(capture_specs()) * len(THEMES) * len(LANGUAGES)} reviewed screenshots")
        return 0

    capture_all(output_dir, manifest_path, args.baseline_sha or _current_sha())
    print(f"manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
