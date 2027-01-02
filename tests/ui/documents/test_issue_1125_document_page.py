"""Regression tests for #1125 Batch 2: DocumentPage (C09, C10, C11, OPT-47)."""

from unittest.mock import patch

import pytest

from cbpos.core.models import SyncTerminal
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.document_service import DocumentService
from cbpos.i18n import _t
from cbpos.ui.views.settings_pages.document import DocumentPage

pytestmark = pytest.mark.usefixtures("qapp", "db_session")


@pytest.fixture
def page(db_session, monkeypatch):
    monkeypatch.setattr(ConfigService, "get", lambda key, default=None: default)
    p = DocumentPage()
    p.load(
        {
            "terminal_id": "TERM-01",
            "doc_reset_period": "YEARLY",
            "doc_format_sale": "INV-{Y}-{seq:05d}",
            "doc_format_purchase": "GRN-{Y}-{seq:05d}",
            "doc_format_return": "CN-{Y}-{seq:05d}",
        }
    )
    yield p
    p._preview_timer.stop()
    p.deleteLater()


def test_issue_1125_c09_ui_rejects_colliding_terminal_prefix(page, db_session, monkeypatch):
    """DocumentPage.validate() blocks saving TERM01 when active TERM-01 exists in sync mode."""
    db_session.add(SyncTerminal(terminal_id="TERM-01", db_instance_id="inst-1", released=False))
    db_session.flush()
    monkeypatch.setattr(ConfigService, "get", lambda key, default=None: {"terminal_mode": "terminal"}.get(key, default))

    page.input_terminal_id.setText("TERM01")

    with pytest.raises(ValueError) as excinfo:
        page.validate()

    assert "TERM-01" in str(excinfo.value)
    assert "TERM01" in str(excinfo.value)
    assert page._preview_sale.property("class") == "error"


@pytest.mark.parametrize(
    ("total_len", "expected_valid"),
    [
        (49, True),
        (50, True),
        (51, False),
    ],
)
def test_issue_1125_c10_ui_validates_scoped_format_length(page, monkeypatch, total_len, expected_valid):
    """In sync mode, DocumentPage validates the final scoped length including ``TERM01-``."""
    monkeypatch.setattr(ConfigService, "get", lambda key, default=None: {"terminal_mode": "terminal"}.get(key, default))
    prefix_len = total_len - len("TERM01-") - 5
    page.input_fmt_sale.setText(f"{'A' * prefix_len}{{seq:05d}}")

    if expected_valid:
        page.validate()
        assert page._preview_sale.property("class") != "error"
    else:
        with pytest.raises(ValueError):
            page.validate()
        assert page._preview_sale.property("class") == "error"


def test_issue_1125_c11_ui_explains_never_continues_across_dates(page, qtbot):
    """When reset is NEVER and format contains date tokens, the preview explains continuous numbering."""
    idx = page.combo_reset_period.findData("NEVER")
    page.combo_reset_period.setCurrentIndex(idx)
    page.validate()

    assert _t("settings.documents.fmt_never_continues") in page._preview_sale.text()


def test_issue_1125_opt47_debounces_single_format_edit(page, qtbot):
    """Rapid edits to one format field debounce into a single DB lookup for that doc type only."""
    with patch.object(DocumentService, "preview_number", wraps=DocumentService.preview_number) as spy_preview:
        page.input_fmt_sale.setText("S-{Y}-{seq:04d}")
        page.input_fmt_sale.setText("SL-{Y}-{seq:04d}")
        page.input_fmt_sale.setText("SLS-{Y}-{seq:04d}")

        assert page._preview_timer.isActive() is True
        assert spy_preview.call_count == 0

        qtbot.waitUntil(lambda: not page._preview_timer.isActive(), timeout=2000)
        assert spy_preview.call_count == 1
        assert spy_preview.call_args.args[3] == "SALE"


def test_issue_1125_opt47_terminal_and_reset_changes_refresh_all_fields(page, qtbot):
    """Changing terminal ID or reset period refreshes all three format previews after debounce."""
    with patch.object(DocumentService, "preview_number", wraps=DocumentService.preview_number) as spy_preview:
        page.input_terminal_id.setText("TERM-02")
        assert page._preview_timer.isActive() is True
        assert spy_preview.call_count == 0

        qtbot.waitUntil(lambda: not page._preview_timer.isActive(), timeout=2000)
        assert spy_preview.call_count == 3
        assert {c.args[3] for c in spy_preview.call_args_list} == {"SALE", "PURCHASE", "RETURN"}

        spy_preview.reset_mock()
        idx = page.combo_reset_period.findData("MONTHLY")
        page.combo_reset_period.setCurrentIndex(idx)
        assert page._preview_timer.isActive() is True
        assert spy_preview.call_count == 0

        qtbot.waitUntil(lambda: not page._preview_timer.isActive(), timeout=2000)
        assert spy_preview.call_count == 3
        assert {c.args[3] for c in spy_preview.call_args_list} == {"SALE", "PURCHASE", "RETURN"}


def test_issue_1125_opt47_validate_flushes_synchronously_before_timer(page):
    """validate() stops the debounce timer and validates all fields synchronously before save."""
    page.input_fmt_purchase.setText("GRN-{Y}")
    assert page._preview_timer.isActive() is True

    with pytest.raises(ValueError):
        page.validate()

    assert page._preview_timer.isActive() is False
    assert page._preview_purchase.property("class") == "error"


def test_issue_1125_c09_ui_fails_closed_and_does_not_cache_lookup_error(page, monkeypatch):
    """A DB error during terminal conflict lookup blocks save and is never cached as clean."""
    monkeypatch.setattr(ConfigService, "get", lambda key, default=None: {"terminal_mode": "terminal"}.get(key, default))
    calls = {"n": 0}

    def _flaky_conflict(_terminal_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db offline")
        return None

    monkeypatch.setattr(DocumentService, "find_terminal_prefix_conflict", staticmethod(_flaky_conflict))
    with pytest.raises(ValueError) as excinfo:
        page.validate()

    assert _t("settings.documents.fmt_error_terminal_check_failed") in str(excinfo.value)
    assert page._preview_sale.property("class") == "error"
    assert page._cached_terminal_id is None

    # Subsequent validate retries the DB lookup instead of reusing a poisoned None cache.
    page.validate()
    assert calls["n"] == 2
    assert page._preview_sale.property("class") != "error"


def test_issue_1125_opt47_retranslate_reuses_terminal_conflict_cache(page, monkeypatch):
    """Switching UI language does not trigger a redundant terminal prefix DB scan."""
    monkeypatch.setattr(ConfigService, "get", lambda key, default=None: {"terminal_mode": "terminal"}.get(key, default))
    # Populate cache via one explicit refresh.
    page._lookup_terminal_conflict("TERM-01", force_refresh=True)
    with patch.object(
        DocumentService, "find_terminal_prefix_conflict", wraps=DocumentService.find_terminal_prefix_conflict
    ) as spy_conflict:
        page.retranslate_ui()
        assert spy_conflict.call_count == 0
