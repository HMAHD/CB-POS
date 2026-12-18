"""Shared Date Range Picker widget with quick presets and manual date inputs.

Supports quick presets:
- Today
- Yesterday
- This Week (Monday - Sunday)
- Last Week (Monday - Sunday)
- This Month (1st - last day)
- Last Month (1st - last day)
- Last 7 Days
- Last 30 Days
- Custom

Manual date edits automatically switch the preset combo to 'Custom'.
Fully localized in English, Sinhala, and Tamil.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

from PyQt6.QtCore import QDate, QObject, QSize, pyqtSignal
from PyQt6.QtWidgets import (
    QCalendarWidget,
    QComboBox,
    QDateEdit,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QWidget,
)

from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.date_ranges import range_for
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.resources.icons import Icons

PRESET_TODAY = "today"
PRESET_YESTERDAY = "yesterday"
PRESET_THIS_WEEK = "this_week"
PRESET_LAST_WEEK = "last_week"
PRESET_THIS_MONTH = "this_month"
PRESET_LAST_MONTH = "last_month"
PRESET_LAST_7_DAYS = "last_7_days"
PRESET_LAST_30_DAYS = "last_30_days"
PRESET_CUSTOM = "custom"

ALL_PRESETS = [
    PRESET_TODAY,
    PRESET_YESTERDAY,
    PRESET_THIS_WEEK,
    PRESET_LAST_WEEK,
    PRESET_THIS_MONTH,
    PRESET_LAST_MONTH,
    PRESET_LAST_7_DAYS,
    PRESET_LAST_30_DAYS,
    PRESET_CUSTOM,
]


class _CalendarThemeSync(QObject):
    """Keeps QCalendarWidget prev/next arrow icons legible on theme switch."""

    def __init__(self, cal: QCalendarWidget) -> None:
        super().__init__(cal)
        self._cal = cal

    def refresh(self) -> None:
        color = ThemeService.get_icon_color()
        prev_btn = self._cal.findChild(QToolButton, "qt_calendar_prevmonth")
        next_btn = self._cal.findChild(QToolButton, "qt_calendar_nextmonth")
        if prev_btn is not None:
            prev_btn.setIcon(Icons.get("fa5s.chevron-left", color))
        if next_btn is not None:
            next_btn.setIcon(Icons.get("fa5s.chevron-right", color))


def style_calendar_widget(cal: QCalendarWidget, min_size: tuple[int, int] = (380, 280)) -> QCalendarWidget:
    """Configure a QCalendarWidget for readable cells, crisp nav icons, and keyboard use."""
    cal.setGridVisible(True)
    cal.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
    cal.setNavigationBarVisible(True)
    cal.setMinimumSize(QSize(*min_size))

    if not isinstance(getattr(cal, "_theme_sync", None), _CalendarThemeSync):
        sync = _CalendarThemeSync(cal)
        cal._theme_sync = sync  # type: ignore[attr-defined]
        ThemeService.register_theme_callback(sync.refresh, owner=cal)
    cal._theme_sync.refresh()  # type: ignore[attr-defined]
    return cal


def configure_calendar_popup(date_edit: QDateEdit, min_size: tuple[int, int] = (380, 280)) -> QCalendarWidget:
    """Enable and configure a readable, keyboard-friendly QCalendarWidget popup."""
    date_edit.setCalendarPopup(True)
    return style_calendar_widget(date_edit.calendarWidget(), min_size=min_size)


def compute_preset_range(preset: str, ref_date: date | None = None) -> tuple[date, date]:
    """Calculates start and end dates for a given preset key.

    Week starts on Monday (ISO-8601).
    """
    today = ref_date or date.today()
    if preset == PRESET_TODAY:
        return today, today
    elif preset == PRESET_YESTERDAY:
        y = today - timedelta(days=1)
        return y, y
    elif preset == PRESET_THIS_WEEK:
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=6)
        return start, end
    elif preset == PRESET_LAST_WEEK:
        this_mon = today - timedelta(days=today.weekday())
        start = this_mon - timedelta(days=7)
        end = start + timedelta(days=6)
        return start, end
    elif preset == PRESET_THIS_MONTH:
        start = today.replace(day=1)
        _, last_day = calendar.monthrange(today.year, today.month)
        end = today.replace(day=last_day)
        return start, end
    elif preset == PRESET_LAST_MONTH:
        if today.month == 1:
            py, pm = today.year - 1, 12
        else:
            py, pm = today.year, today.month - 1
        _, last_day = calendar.monthrange(py, pm)
        return date(py, pm, 1), date(py, pm, last_day)
    elif preset == PRESET_LAST_7_DAYS:
        return today - timedelta(days=6), today
    elif preset == PRESET_LAST_30_DAYS:
        return today - timedelta(days=29), today
    return today, today


class DateRangePicker(QWidget):
    """Composite date range selector combining quick preset shortcuts with manual QDateEdit inputs.

    Signals:
        range_changed(date, date): Emitted when either the preset changes or dates are manually edited.
    """

    range_changed = pyqtSignal(object, object)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        default_start: date | None = None,
        default_end: date | None = None,
        default_preset: str | None = None,
        presets: list[str] | None = None,
        max_date: date | None = None,
    ):
        super().__init__(parent)
        self._presets = list(presets) if presets else list(ALL_PRESETS)
        self._is_updating = False
        self._max_date: date | None = max_date

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.preset_combo = QComboBox(self)
        self.preset_combo.setObjectName("DateRangePresetCombo")
        self.preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)

        self.start_date_edit = QDateEdit(self)
        self.start_date_edit.setObjectName("DateRangeStartEdit")
        self.start_date_edit.setDisplayFormat("yyyy-MM-dd")
        configure_calendar_popup(self.start_date_edit)

        self.separator_label = QLabel("-", self)
        self.separator_label.setObjectName("DateRangeSeparator")

        self.end_date_edit = QDateEdit(self)
        self.end_date_edit.setObjectName("DateRangeEndEdit")
        self.end_date_edit.setDisplayFormat("yyyy-MM-dd")
        configure_calendar_popup(self.end_date_edit)

        if max_date is not None:
            self.set_max_date(max_date)

        layout.addWidget(self.preset_combo)
        layout.addWidget(self.start_date_edit)
        layout.addWidget(self.separator_label)
        layout.addWidget(self.end_date_edit)

        self.retranslate_ui()

        # Connect signals
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        self.start_date_edit.dateChanged.connect(self._on_date_manually_edited)
        self.end_date_edit.dateChanged.connect(self._on_date_manually_edited)

        # Wire language switching
        register_language_callback(self.retranslate_ui, owner=self)

        # Initialize dates and selected preset
        if default_start is not None and default_end is not None:
            self.set_range(default_start, default_end, preset=default_preset)
        elif default_preset is not None:
            self.set_preset(default_preset)
        else:
            self.set_preset(PRESET_TODAY)

    def _clamp_bounds(self, start: date, end: date) -> tuple[date, date]:
        """Clamp bounds to optional ``max_date`` and keep ``start <= end``."""
        if self._max_date is not None:
            if start > self._max_date:
                start = self._max_date
            if end > self._max_date:
                end = self._max_date
        if start > end:
            start = end
        return start, end

    def set_max_date(self, max_date: date | None) -> None:
        """Apply or clear upper bound on both date inputs."""
        self._max_date = max_date
        if max_date is not None:
            max_qd = QDate(max_date.year, max_date.month, max_date.day)
            self.start_date_edit.setMaximumDate(max_qd)
            self.end_date_edit.setMaximumDate(max_qd)
        else:
            max_qd = QDate(9999, 12, 31)
            self.start_date_edit.setMaximumDate(max_qd)
            self.end_date_edit.setMaximumDate(max_qd)

    def retranslate_ui(self):
        """Populate preset combo items with current language translations."""
        current_key = self.preset_combo.currentData() or PRESET_CUSTOM
        self._is_updating = True
        try:
            self.preset_combo.clear()
            for key in self._presets:
                label = _t(f"date_presets.{key}")
                if label.startswith("date_presets."):
                    label = key.replace("_", " ").title()
                self.preset_combo.addItem(label, key)

            idx = self.preset_combo.findData(current_key)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
            self.preset_combo.adjustSize()
            self.preset_combo.updateGeometry()
        finally:
            self._is_updating = False

    @property
    def start_date(self) -> date:
        """Returns the currently selected start date."""
        return self.start_date_edit.date().toPyDate()

    @property
    def end_date(self) -> date:
        """Returns the currently selected end date."""
        return self.end_date_edit.date().toPyDate()

    def get_range(self) -> tuple[date, date]:
        """Returns the (start_date, end_date) tuple."""
        return self.start_date, self.end_date

    def get_datetime_range(self) -> tuple[datetime, datetime]:
        """Return half-open [start_inclusive, end_exclusive) datetime bounds."""
        start_dt, end_dt = range_for(self.start_date, self.end_date)
        assert start_dt is not None and end_dt is not None
        return start_dt, end_dt

    def get_preset(self) -> str:
        """Returns the active preset key, or 'custom'."""
        return self.preset_combo.currentData() or PRESET_CUSTOM

    def set_range(self, start: date, end: date, preset: str | None = None):
        """Sets both date inputs and updates the preset selection."""
        start, end = self._clamp_bounds(start, end)
        self._is_updating = True
        try:
            self.start_date_edit.setDate(QDate(start.year, start.month, start.day))
            self.end_date_edit.setDate(QDate(end.year, end.month, end.day))

            if preset:
                idx = self.preset_combo.findData(preset)
                if idx >= 0:
                    self.preset_combo.setCurrentIndex(idx)
            else:
                matched = self._find_matching_preset(start, end)
                idx = self.preset_combo.findData(matched or PRESET_CUSTOM)
                if idx >= 0:
                    self.preset_combo.setCurrentIndex(idx)
        finally:
            self._is_updating = False

    def set_preset(self, preset_key: str):
        """Selects a preset by key and updates date inputs."""
        idx = self.preset_combo.findData(preset_key)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        if preset_key != PRESET_CUSTOM:
            start, end = self._clamp_bounds(*compute_preset_range(preset_key))
            self._is_updating = True
            try:
                self.start_date_edit.setDate(QDate(start.year, start.month, start.day))
                self.end_date_edit.setDate(QDate(end.year, end.month, end.day))
            finally:
                self._is_updating = False

    def _find_matching_preset(self, start: date, end: date) -> str | None:
        """Finds if given (start, end) matches any known non-custom preset."""
        for p in self._presets:
            if p == PRESET_CUSTOM:
                continue
            if self._clamp_bounds(*compute_preset_range(p)) == (start, end):
                return p
        return None

    def _on_preset_changed(self, index: int):
        if self._is_updating or index < 0:
            return
        preset_key = self.preset_combo.itemData(index)
        if preset_key == PRESET_CUSTOM:
            return
        start, end = self._clamp_bounds(*compute_preset_range(preset_key))
        self._is_updating = True
        try:
            self.start_date_edit.setDate(QDate(start.year, start.month, start.day))
            self.end_date_edit.setDate(QDate(end.year, end.month, end.day))
        finally:
            self._is_updating = False
        self.range_changed.emit(self.start_date, self.end_date)

    def _on_date_manually_edited(self, _qdate: QDate):
        if self._is_updating:
            return
        self._is_updating = True
        try:
            sender = self.sender()
            if self.start_date > self.end_date:
                if sender is self.end_date_edit:
                    self.start_date_edit.setDate(self.end_date_edit.date())
                else:
                    self.end_date_edit.setDate(self.start_date_edit.date())
            idx = self.preset_combo.findData(PRESET_CUSTOM)
            if idx >= 0 and self.preset_combo.currentIndex() != idx:
                self.preset_combo.setCurrentIndex(idx)
        finally:
            self._is_updating = False
        self.range_changed.emit(self.start_date, self.end_date)
