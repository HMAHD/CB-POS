"""Tests for shared FilterBar component (#966)."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QPushButton

from cbpos.i18n import _t, get_language, set_language
from cbpos.ui.components.filter_bar import FilterBar
from cbpos.ui.widgets.date_range_picker import PRESET_TODAY, PRESET_YESTERDAY

REPO_ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.usefixtures("qapp")


def _cleanup(widget, qapp) -> None:
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


class TestFilterBar:
    def test_search_is_debounced_into_single_change_signal(self, qtbot, qapp):
        bar = FilterBar(
            search_placeholder_key="purchase.payable_search_placeholder",
            include_date_range=False,
            debounce_ms=40,
            show_clear=True,
        )
        emitted: list[dict] = []
        bar.filters_changed.connect(emitted.append)
        qtbot.addWidget(bar)
        bar.show()

        for ch in ("c", "ce", "cey", "ceylon"):
            bar.search_input.setText(ch)
        assert emitted == []

        qtbot.waitUntil(lambda: len(emitted) == 1, timeout=1000)
        assert emitted[0]["search"] == "ceylon"
        assert bar.get_state()["search"] == "ceylon"
        _cleanup(bar, qapp)

    def test_choices_date_range_bounds_and_reset_contract(self, qtbot, qapp):
        bar = FilterBar(
            search_placeholder_key="purchase.payable_search_placeholder",
            include_date_range=True,
            default_preset=PRESET_TODAY,
            debounce_ms=30,
            show_clear=True,
        )
        cmb_status = bar.add_choice(
            "status",
            "purchase.ledger_header_type",
            [
                ("purchase.all_statuses", None),
                ("purchase.status_completed", "COMPLETED"),
                ("purchase.status_draft", "DRAFT"),
            ],
        )
        btn_refresh = QPushButton("Refresh")
        bar.add_action(btn_refresh)
        assert btn_refresh.parentWidget() is bar

        emitted: list[dict] = []
        bar.filters_changed.connect(emitted.append)
        qtbot.addWidget(bar)
        bar.show()

        # Choice change emits immediately with complete state snapshot
        cmb_status.setCurrentIndex(1)
        assert len(emitted) == 1
        assert emitted[0]["status"] == "COMPLETED"
        today = date.today()
        assert emitted[0]["date_range"] == (today, today)
        assert emitted[0]["date_bounds"] == (
            datetime.combine(today, time.min),
            datetime.combine(today + timedelta(days=1), time.min),
        )

        # Date preset change emits immediately
        bar.date_picker.set_preset(PRESET_YESTERDAY)
        assert len(emitted) == 2
        y = today - timedelta(days=1)
        assert emitted[1]["date_range"] == (y, y)

        # Pending search + reset emits once cleanly with cleared defaults
        bar.search_input.setText("supplier-x")
        bar.reset()
        assert len(emitted) == 3
        state = emitted[2]
        assert state["search"] == ""
        assert state["status"] is None
        assert state["date_range"] == (today, today)
        assert cmb_status.currentIndex() == 0

        # Ensure debounce timer was stopped by reset
        qtbot.wait(80)
        assert len(emitted) == 3
        _cleanup(bar, qapp)

    @pytest.mark.parametrize("lang", ["en", "si", "ta"])
    def test_trilingual_filter_bar_fits_1366x768(self, qapp, lang):
        prev = get_language()
        try:
            set_language(lang)
            bar = FilterBar(
                search_placeholder_key="purchase.payable_search_placeholder",
                include_date_range=True,
                default_preset=PRESET_TODAY,
                show_clear=True,
            )
            bar.add_choice(
                "status",
                "purchase.ledger_header_type",
                [("purchase.all_statuses", None), ("purchase.status_completed", "COMPLETED")],
            )
            bar.resize(1300, bar.sizeHint().height())
            bar.show()
            qapp.processEvents()

            assert bar.sizeHint().width() <= 1366
            assert bar.clear_btn.text() == _t("common.clear")
            assert bar.clear_btn.width() >= bar.clear_btn.sizeHint().width()
            _cleanup(bar, qapp)
        finally:
            set_language(prev)

    def test_filter_bar_source_uses_no_raw_hex_or_inline_stylesheet(self):
        src = (REPO_ROOT / "cbpos/ui/components/filter_bar.py").read_text(encoding="utf-8")
        assert re.findall(r"#[0-9A-Fa-f]{6}\b", src) == []
        assert "setStyleSheet" not in src
