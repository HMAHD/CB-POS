"""Report filter widget for building dynamic date-range and combo-box filter inputs."""

import calendar
from datetime import date
from typing import Any

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from cbpos.i18n import _t
from cbpos.ui.widgets.flow_layout import FlowLayout


class FilterWidget(QWidget):
    """
    Widget that dynamically generates filter inputs based on definitions.
    """

    filters_changed = pyqtSignal()

    def __init__(self):
        """Initialize the widget with a wrapping flow layout for filters."""
        super().__init__()
        self.setObjectName("ReportFilterWidget")
        self.layout = FlowLayout(self, spacing=10)
        self.layout.setContentsMargins(0, 0, 0, 0)
        sp = self.sizePolicy()
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.inputs = {}
        self._building = False

    def set_building(self, building: bool) -> None:
        """Suppress ``filters_changed`` emissions during programmatic filter rebuilds."""
        self._building = bool(building)

    def _on_filter_value_changed(self, *_args) -> None:
        """Emit ``filters_changed`` only for user-driven edits."""
        if not self._building:
            self.filters_changed.emit()

    def hasHeightForWidth(self) -> bool:
        """Height adapts as filters wrap onto multiple rows."""
        return True

    def heightForWidth(self, width: int) -> int:
        """Compute wrapped filter height for the given width."""
        return self.layout.heightForWidth(width)

    def clear_filters(self):
        """Removes all current filter widgets."""
        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self.inputs = {}

    def build_filters(self, definitions: list[dict[str, Any]]):
        """
        Builds filter widgets based on the provided definitions.
        """
        was_building = self._building
        self._building = True
        try:
            self.clear_filters()

            for filter_def in definitions:
                f_type = filter_def.get("type")
                f_name = filter_def.get("name")
                f_label = filter_def.get("label", f_name)

                if f_type == "date_range":
                    self._add_date_range(f_name, f_label, filter_def)
                elif f_type == "combo":
                    self._add_combo(f_name, f_label, filter_def)

            # Initialize linked period preset if present (#796)
            if "period" in self.inputs:
                self._on_period_changed("period")

            self.updateGeometry()
        finally:
            self._building = was_building

    def _add_date_range(self, name: str, label: str, definition: dict):
        from cbpos.ui.widgets.date_range_picker import DateRangePicker

        container = QWidget()
        container.setObjectName("ReportFilterGroup")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        lbl = QLabel(f"{label}:")
        lbl.setObjectName("ReportFilterLabel")

        default_start = definition.get("default_start", date.today())
        default_end = definition.get("default_end", date.today())
        default_preset = definition.get("default_preset")

        picker = DateRangePicker(
            parent=container,
            default_start=default_start,
            default_end=default_end,
            default_preset=default_preset,
        )
        picker.setObjectName("ReportDateRangePicker")
        if picker.layout() is not None:
            picker.layout().setSpacing(4)
        picker.preset_combo.setObjectName("ReportFilterCombo")
        picker.start_date_edit.setObjectName("ReportDateEdit")
        picker.end_date_edit.setObjectName("ReportDateEdit")
        picker.range_changed.connect(self._on_filter_value_changed)

        layout.addWidget(lbl)
        layout.addWidget(picker)

        self.layout.addWidget(container)
        self.inputs[name] = {
            "type": "date_range",
            "start": picker.start_date_edit,
            "end": picker.end_date_edit,
            "picker": picker,
        }

    def _add_combo(self, name: str, label: str, definition: dict):
        container = QWidget()
        container.setObjectName("ReportFilterGroup")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        lbl = QLabel(f"{label}:")
        lbl.setObjectName("ReportFilterLabel")

        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(4)

        combo = QComboBox()
        combo.setObjectName("ReportFilterCombo")
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)

        options = definition.get("options", [])
        for opt in options:
            if isinstance(opt, dict):
                combo.addItem(opt.get("label"), opt.get("id"))
            else:
                combo.addItem(str(opt), opt)

        if "default" in definition:
            default_idx = combo.findData(definition["default"])
            if default_idx >= 0:
                combo.setCurrentIndex(default_idx)

        controls_row.addWidget(combo)
        layout.addWidget(lbl)
        layout.addLayout(controls_row)

        if name == "period":
            month_combo = QComboBox()
            month_combo.setObjectName("ReportMonthCombo")
            month_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            for m in range(1, 13):
                month_combo.addItem(_t(f"reports.month_{m}"), m)
            month_combo.setCurrentIndex(date.today().month - 1)

            quarter_combo = QComboBox()
            quarter_combo.setObjectName("ReportQuarterCombo")
            quarter_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            for q_id in range(1, 5):
                quarter_combo.addItem(_t(f"reports.quarter_{q_id}"), q_id)
            cur_quarter = (date.today().month - 1) // 3 + 1
            quarter_combo.setCurrentIndex(cur_quarter - 1)

            year_combo = QComboBox()
            year_combo.setObjectName("ReportYearCombo")
            year_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            cur_year = date.today().year
            for y in range(cur_year - 5, cur_year + 2):
                year_combo.addItem(str(y), y)
            year_combo.setCurrentIndex(year_combo.findData(cur_year))

            controls_row.addWidget(month_combo)
            controls_row.addWidget(quarter_combo)
            controls_row.addWidget(year_combo)

            self.inputs[name] = {
                "type": "combo",
                "widget": combo,
                "month_combo": month_combo,
                "quarter_combo": quarter_combo,
                "year_combo": year_combo,
            }

            combo.currentIndexChanged.connect(lambda: self._on_period_changed(name))
            month_combo.currentIndexChanged.connect(lambda: self._on_period_changed(name))
            quarter_combo.currentIndexChanged.connect(lambda: self._on_period_changed(name))
            year_combo.currentIndexChanged.connect(lambda: self._on_period_changed(name))
        else:
            self.inputs[name] = {"type": "combo", "widget": combo}
            combo.currentIndexChanged.connect(self._on_filter_value_changed)

        self.layout.addWidget(container)

    def _on_period_changed(self, name: str):
        period_data = self.inputs.get(name)
        if not period_data or "month_combo" not in period_data:
            return

        date_input = self.inputs.get("date_range")
        if not date_input:
            for inp in self.inputs.values():
                if inp.get("type") == "date_range":
                    date_input = inp
                    break

        period_type = period_data["widget"].currentData()
        month_combo = period_data["month_combo"]
        quarter_combo = period_data["quarter_combo"]
        year_combo = period_data["year_combo"]

        was_building = self._building
        self._building = True
        try:
            if period_type == "month":
                month_combo.setVisible(True)
                quarter_combo.setVisible(False)
                year_combo.setVisible(True)

                month = month_combo.currentData() or date.today().month
                year = year_combo.currentData() or date.today().year
                _, last_day = calendar.monthrange(year, month)
                start_d = date(year, month, 1)
                end_d = date(year, month, last_day)

                if date_input:
                    picker = date_input.get("picker")
                    if picker and hasattr(picker, "set_range"):
                        picker.set_range(start_d, end_d)
                    if "start" in date_input:
                        date_input["start"].setReadOnly(True)
                    if "end" in date_input:
                        date_input["end"].setReadOnly(True)
                    if picker and hasattr(picker, "preset_combo"):
                        picker.preset_combo.setEnabled(False)

            elif period_type == "quarter":
                month_combo.setVisible(False)
                quarter_combo.setVisible(True)
                year_combo.setVisible(True)

                q = quarter_combo.currentData() or 1
                year = year_combo.currentData() or date.today().year

                if q == 1:
                    start_d = date(year, 1, 1)
                    end_d = date(year, 3, 31)
                elif q == 2:
                    start_d = date(year, 4, 1)
                    end_d = date(year, 6, 30)
                elif q == 3:
                    start_d = date(year, 7, 1)
                    end_d = date(year, 9, 30)
                else:
                    start_d = date(year, 10, 1)
                    end_d = date(year, 12, 31)

                if date_input:
                    picker = date_input.get("picker")
                    if picker and hasattr(picker, "set_range"):
                        picker.set_range(start_d, end_d)
                    if "start" in date_input:
                        date_input["start"].setReadOnly(True)
                    if "end" in date_input:
                        date_input["end"].setReadOnly(True)
                    if picker and hasattr(picker, "preset_combo"):
                        picker.preset_combo.setEnabled(False)

            else:  # custom
                month_combo.setVisible(False)
                quarter_combo.setVisible(False)
                year_combo.setVisible(False)

                if date_input:
                    picker = date_input.get("picker")
                    if "start" in date_input:
                        date_input["start"].setReadOnly(False)
                    if "end" in date_input:
                        date_input["end"].setReadOnly(False)
                    if picker and hasattr(picker, "preset_combo"):
                        picker.preset_combo.setEnabled(True)
        finally:
            self._building = was_building

        self._on_filter_value_changed()

    def get_filter_values(self) -> dict[str, Any]:
        """
        Returns a dictionary of current filter values.
        """
        values = {}
        for name, input_data in self.inputs.items():
            if input_data["type"] == "date_range":
                start_date = input_data["start"].date().toPyDate()
                end_date = input_data["end"].date().toPyDate()
                values[name] = {"start": start_date, "end": end_date}
            elif input_data["type"] == "combo":
                values[name] = input_data["widget"].currentData()
        return values

    def get_filter_summary(self) -> str:
        """Build a concise localized summary of active filter values for exports and email."""
        parts: list[str] = []
        for input_data in self.inputs.values():
            if input_data["type"] == "date_range":
                start_s = input_data["start"].date().toString("yyyy-MM-dd")
                end_s = input_data["end"].date().toString("yyyy-MM-dd")
                parts.append(start_s if start_s == end_s else f"{start_s} - {end_s}")
            elif input_data["type"] == "combo":
                combo = input_data["widget"]
                txt = combo.currentText().strip()
                if txt and combo.currentData() is not None:
                    parts.append(txt)
        return " · ".join(parts)
