"""Unit tests for DateRangePicker and date preset calculations (#540)."""

from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
from PyQt6.QtCore import QDate, QSize
from PyQt6.QtWidgets import QCalendarWidget, QDateEdit, QToolButton

from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.date_ranges import range_for
from cbpos.i18n import set_language
from cbpos.ui.views.reports.filter_widget import FilterWidget
from cbpos.ui.widgets.date_range_picker import (
    PRESET_CUSTOM,
    PRESET_LAST_7_DAYS,
    PRESET_LAST_30_DAYS,
    PRESET_LAST_MONTH,
    PRESET_LAST_WEEK,
    PRESET_THIS_MONTH,
    PRESET_THIS_WEEK,
    PRESET_TODAY,
    PRESET_YESTERDAY,
    DateRangePicker,
    compute_preset_range,
    configure_calendar_popup,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.usefixtures("qapp")


class TestComputePresetRange:
    """Tests the mathematical calculations for each date preset."""

    def test_preset_today(self):
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_TODAY, ref)
        assert start == ref
        assert end == ref

    def test_preset_yesterday(self):
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_YESTERDAY, ref)
        assert start == date(2026, 10, 15)
        assert end == date(2026, 10, 15)

    def test_preset_this_week_starts_monday(self):
        # 2026-10-16 is a Friday (weekday=4). Monday is 2026-10-12, Sunday is 2026-10-18.
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_THIS_WEEK, ref)
        assert start == date(2026, 10, 12)
        assert start.weekday() == 0  # Monday
        assert end == date(2026, 10, 18)
        assert end.weekday() == 6  # Sunday

    def test_preset_last_week(self):
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_LAST_WEEK, ref)
        assert start == date(2026, 10, 5)
        assert start.weekday() == 0
        assert end == date(2026, 10, 11)
        assert end.weekday() == 6

    def test_preset_this_month(self):
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_THIS_MONTH, ref)
        assert start == date(2026, 10, 1)
        assert end == date(2026, 10, 31)

    def test_preset_last_month_standard(self):
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_LAST_MONTH, ref)
        assert start == date(2026, 9, 1)
        assert end == date(2026, 9, 30)

    def test_preset_last_month_year_boundary(self):
        ref = date(2026, 1, 15)
        start, end = compute_preset_range(PRESET_LAST_MONTH, ref)
        assert start == date(2025, 12, 1)
        assert end == date(2025, 12, 31)

    def test_preset_last_7_days(self):
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_LAST_7_DAYS, ref)
        assert start == date(2026, 10, 10)
        assert end == date(2026, 10, 16)
        assert (end - start).days == 6  # 7 days inclusive

    def test_preset_last_30_days(self):
        ref = date(2026, 10, 16)
        start, end = compute_preset_range(PRESET_LAST_30_DAYS, ref)
        assert start == date(2026, 9, 17)
        assert end == date(2026, 10, 16)
        assert (end - start).days == 29  # 30 days inclusive


class TestDateRangePickerWidget:
    """Tests DateRangePicker widget behavior, signals, and manual switches."""

    def test_preset_selection_updates_dates_and_emits_signal(self):
        picker = DateRangePicker(default_preset=PRESET_TODAY)
        emitted = []
        picker.range_changed.connect(lambda s, e: emitted.append((s, e)))

        # Select 'this_month'
        idx = picker.preset_combo.findData(PRESET_THIS_MONTH)
        assert idx >= 0
        picker.preset_combo.setCurrentIndex(idx)

        expected_start, expected_end = compute_preset_range(PRESET_THIS_MONTH)
        assert picker.start_date == expected_start
        assert picker.end_date == expected_end
        assert picker.get_preset() == PRESET_THIS_MONTH
        assert len(emitted) == 1
        assert emitted[0] == (expected_start, expected_end)

    def test_manual_date_edit_switches_preset_to_custom(self):
        picker = DateRangePicker(default_preset=PRESET_TODAY)
        assert picker.get_preset() == PRESET_TODAY

        emitted = []
        picker.range_changed.connect(lambda s, e: emitted.append((s, e)))

        # User edits start date manually
        new_start = date.today() - timedelta(days=4)
        picker.start_date_edit.setDate(QDate(new_start.year, new_start.month, new_start.day))

        assert picker.get_preset() == PRESET_CUSTOM
        assert picker.start_date == new_start
        assert picker.end_date == date.today()
        assert len(emitted) >= 1
        assert emitted[-1] == (new_start, date.today())

    def test_set_range_auto_matches_or_sets_custom(self):
        picker = DateRangePicker()
        today = date.today()
        picker.set_range(today, today)
        assert picker.get_preset() == PRESET_TODAY

        custom_start = today - timedelta(days=12)
        custom_end = today - timedelta(days=3)
        picker.set_range(custom_start, custom_end)
        assert picker.get_preset() == PRESET_CUSTOM
        assert picker.start_date == custom_start
        assert picker.end_date == custom_end

    def test_trilingual_translations(self):
        picker = DateRangePicker()

        # English
        set_language("en")
        picker.retranslate_ui()
        today_idx = picker.preset_combo.findData(PRESET_TODAY)
        assert picker.preset_combo.itemText(today_idx) == "Today"
        custom_idx = picker.preset_combo.findData(PRESET_CUSTOM)
        assert picker.preset_combo.itemText(custom_idx) == "Custom"

        # Sinhala
        set_language("si")
        picker.retranslate_ui()
        assert picker.preset_combo.itemText(today_idx) == "අද"
        assert picker.preset_combo.itemText(custom_idx) == "අභිරුචි"

        # Tamil
        set_language("ta")
        picker.retranslate_ui()
        assert picker.preset_combo.itemText(today_idx) == "இன்று"
        assert picker.preset_combo.itemText(custom_idx) == "தனிப்பயன்"

        # Reset to en
        set_language("en")

    def test_calendar_popup_is_configured_readable(self):
        standalone = QDateEdit()
        cal = configure_calendar_popup(standalone)
        assert standalone.calendarPopup()
        assert cal.isGridVisible()
        assert cal.verticalHeaderFormat() == QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader
        assert cal.minimumSize().width() >= 380
        assert cal.minimumSize().height() >= 280

        prev_btn = cal.findChild(QToolButton, "qt_calendar_prevmonth")
        next_btn = cal.findChild(QToolButton, "qt_calendar_nextmonth")
        assert prev_btn is not None and not prev_btn.icon().isNull()
        assert next_btn is not None and not next_btn.icon().isNull()

        previous_theme = ThemeService.current_theme
        try:
            ThemeService.apply_theme("Light")
            assert not prev_btn.icon().isNull()
            ThemeService.apply_theme("Dark")
            assert not next_btn.icon().isNull()
        finally:
            ThemeService.apply_theme(previous_theme)

        picker = DateRangePicker()
        for edit in (picker.start_date_edit, picker.end_date_edit):
            popup = edit.calendarWidget()
            assert edit.calendarPopup()
            assert popup.isGridVisible()
            assert popup.verticalHeaderFormat() == QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader
            assert popup.minimumSize().width() >= QSize(380, 280).width()
            assert popup.minimumSize().height() >= QSize(380, 280).height()

    def test_get_datetime_range_returns_half_open_bounds(self):
        start = date(2026, 10, 10)
        end = date(2026, 10, 16)
        picker = DateRangePicker(default_start=start, default_end=end)

        start_dt, end_dt = picker.get_datetime_range()
        assert (start_dt, end_dt) == range_for(start, end)
        assert start_dt == datetime.combine(start, time.min)
        assert end_dt == datetime.combine(end + timedelta(days=1), time.min)
        assert start_dt < end_dt

    def test_inverted_manual_date_edit_clamps_opposite_bound(self):
        d1 = date(2026, 10, 10)
        d2 = date(2026, 10, 15)
        picker = DateRangePicker(default_start=d1, default_end=d2)

        # Moving start past end clamps end up to start
        d_future = date(2026, 10, 20)
        picker.start_date_edit.setDate(QDate(d_future.year, d_future.month, d_future.day))
        assert picker.start_date == d_future
        assert picker.end_date == d_future
        s_dt, e_dt = picker.get_datetime_range()
        assert s_dt < e_dt

        # Moving end before start clamps start down to end
        d_earlier = date(2026, 10, 5)
        picker.end_date_edit.setDate(QDate(d_earlier.year, d_earlier.month, d_earlier.day))
        assert picker.end_date == d_earlier
        assert picker.start_date == d_earlier

    def test_calendar_qss_contract_in_both_themes(self):
        for rel in ("cbpos/ui/styles/dark.qss", "cbpos/ui/styles/light.qss"):
            css = (REPO_ROOT / rel).read_text(encoding="utf-8")
            assert "min-width: 380px;" in css
            assert "min-height: 280px;" in css
            assert "selection-color: {{ON_ACCENT}};" in css
            assert "QDateEdit::down-arrow" in css
            assert "QCalendarWidget QTableView::item:selected" in css

    def test_max_date_clamps_presets_and_enforces_maximum(self):
        from cbpos.ui.widgets.date_range_picker import PRESET_THIS_MONTH, PRESET_THIS_WEEK

        today = date(2026, 6, 10)
        picker = DateRangePicker(
            default_start=date(2026, 6, 1),
            default_end=today,
            max_date=today,
        )
        assert picker.start_date_edit.maximumDate() == QDate(2026, 6, 10)
        assert picker.end_date_edit.maximumDate() == QDate(2026, 6, 10)

        picker.set_preset(PRESET_THIS_MONTH)
        assert picker.end_date <= date.today() or picker.end_date == today
        # Set preset directly against clamped range check via compute_preset_range vs _clamp_bounds
        clamped_s, clamped_e = picker._clamp_bounds(date(2026, 6, 1), date(2026, 6, 30))
        assert (clamped_s, clamped_e) == (date(2026, 6, 1), today)

        picker.set_range(date(2026, 12, 1), date(2026, 12, 31))
        assert picker.start_date == today
        assert picker.end_date == today
        assert picker._find_matching_preset(*picker._clamp_bounds(date(2026, 6, 8), date(2026, 6, 14))) in (
            PRESET_THIS_WEEK,
            None,
        )


class TestFilterWidgetIntegration:
    """Tests DateRangePicker integration with reports FilterWidget."""

    def test_filter_widget_builds_picker_and_returns_values(self):
        widget = FilterWidget()
        widget.build_filters([{"type": "date_range", "name": "period", "label": "Period"}])

        input_data = widget.inputs["period"]
        assert "picker" in input_data
        picker = input_data["picker"]
        assert isinstance(picker, DateRangePicker)

        # Select 'yesterday'
        picker.set_preset(PRESET_YESTERDAY)
        values = widget.get_filter_values()
        y = date.today() - timedelta(days=1)
        assert values["period"] == {"start": y, "end": y}
