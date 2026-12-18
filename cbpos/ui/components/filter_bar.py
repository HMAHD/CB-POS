"""Shared debounced FilterBar component combining search, DateRangePicker, choices, and actions (#966)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from cbpos.i18n import _t, register_language_callback
from cbpos.ui.constants import BAR_ITEM_SPACING, BAR_MARGIN_V
from cbpos.ui.widgets.date_range_picker import PRESET_TODAY, DateRangePicker


@dataclass
class _ChoiceEntry:
    key: str
    label_key: str
    label_widget: QLabel
    combo: QComboBox
    items: list[tuple[str, Any]]


def _translate_or_literal(text_or_key: str) -> str:
    if "." in text_or_key and " " not in text_or_key:
        translated = _t(text_or_key)
        if translated != text_or_key:
            return translated
    return text_or_key


class FilterBar(QFrame):
    """Composable toolbar for debounced search, date range, and choice filters."""

    filters_changed = pyqtSignal(dict)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        search_placeholder_key: str = "",
        include_date_range: bool = False,
        default_preset: str | None = None,
        debounce_ms: int = 250,
        show_clear: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SharedFilterBar")

        self._search_placeholder_key = search_placeholder_key
        self._include_date_range = include_date_range
        self._default_preset = default_preset or PRESET_TODAY
        self._choices: list[_ChoiceEntry] = []
        self._is_resetting = False

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(max(0, debounce_ms))
        self._debounce_timer.timeout.connect(self._emit_state)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, BAR_MARGIN_V, 0, BAR_MARGIN_V)
        layout.setSpacing(BAR_ITEM_SPACING)

        self.search_input: QLineEdit | None = None
        if search_placeholder_key:
            self.search_input = QLineEdit(self)
            self.search_input.setObjectName("SharedFilterSearchInput")
            self.search_input.setClearButtonEnabled(True)
            self.search_input.textChanged.connect(self._on_search_text_changed)
            layout.addWidget(self.search_input, 1)

        self.date_picker: DateRangePicker | None = None
        if include_date_range:
            self.date_picker = DateRangePicker(self, default_preset=self._default_preset)
            self.date_picker.range_changed.connect(self._on_immediate_change)
            layout.addWidget(self.date_picker)

        self._choices_layout = QHBoxLayout()
        self._choices_layout.setContentsMargins(0, 0, 0, 0)
        self._choices_layout.setSpacing(BAR_ITEM_SPACING)
        layout.addLayout(self._choices_layout)

        if not search_placeholder_key:
            layout.addStretch(1)

        self.clear_btn: QPushButton | None = None
        if show_clear:
            self.clear_btn = QPushButton(self)
            self.clear_btn.setObjectName("SharedFilterClearBtn")
            self.clear_btn.setProperty("class", "secondary")
            self.clear_btn.clicked.connect(self.reset)
            layout.addWidget(self.clear_btn)

        self._actions_layout = QHBoxLayout()
        self._actions_layout.setContentsMargins(0, 0, 0, 0)
        self._actions_layout.setSpacing(BAR_ITEM_SPACING)
        layout.addLayout(self._actions_layout)

        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

    def add_choice(
        self,
        key: str,
        label_key: str,
        items: Sequence[tuple[str, Any]],
    ) -> QComboBox:
        """Append a labeled combo box filter wired to ``filters_changed``."""
        if any(entry.key == key for entry in self._choices):
            raise ValueError(f"Duplicate filter choice key: {key!r}")

        lbl = QLabel(_translate_or_literal(label_key), self)
        lbl.setObjectName("SharedFilterLabel")
        combo = QComboBox(self)
        combo.setObjectName(f"SharedFilterChoice_{key}")
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        entry = _ChoiceEntry(
            key=key,
            label_key=label_key,
            label_widget=lbl,
            combo=combo,
            items=list(items),
        )
        self._populate_choice(entry)
        combo.currentIndexChanged.connect(self._on_immediate_change)

        self._choices_layout.addWidget(lbl)
        self._choices_layout.addWidget(combo)
        self._choices.append(entry)
        return combo

    def add_action(self, widget: QWidget) -> None:
        """Append an action control on the trailing end of the filter bar."""
        self._actions_layout.addWidget(widget)

    def get_state(self) -> dict[str, Any]:
        """Return a coherent snapshot of search, date range/bounds, and choice filters."""
        state: dict[str, Any] = {}
        if self.search_input is not None:
            state["search"] = self.search_input.text().strip()
        if self.date_picker is not None:
            state["date_range"] = self.date_picker.get_range()
            state["date_bounds"] = self.date_picker.get_datetime_range()
        for entry in self._choices:
            state[entry.key] = entry.combo.currentData()
        return state

    def flush(self) -> dict[str, Any]:
        """Stop any pending search debounce and return current state immediately."""
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
            self._emit_state()
        return self.get_state()

    def reset(self) -> None:
        """Reset search, date range, and choice combos to defaults, then emit once."""
        self._debounce_timer.stop()
        self._is_resetting = True
        try:
            if self.search_input is not None:
                self.search_input.clear()
            for entry in self._choices:
                if entry.combo.count() > 0:
                    entry.combo.setCurrentIndex(0)
            if self.date_picker is not None:
                self.date_picker.set_preset(self._default_preset)
        finally:
            self._is_resetting = False
        self._emit_state()

    def retranslate_ui(self) -> None:
        """Refresh translated labels, placeholders, and choice items."""
        if self.search_input is not None and self._search_placeholder_key:
            self.search_input.setPlaceholderText(_translate_or_literal(self._search_placeholder_key))
        if self.clear_btn is not None:
            self.clear_btn.setText(_t("common.clear"))
        for entry in self._choices:
            entry.label_widget.setText(_translate_or_literal(entry.label_key))
            prev_flag = self._is_resetting
            self._is_resetting = True
            try:
                self._populate_choice(entry)
            finally:
                self._is_resetting = prev_flag

    def _populate_choice(self, entry: _ChoiceEntry) -> None:
        current_data = entry.combo.currentData() if entry.combo.count() > 0 else None
        entry.combo.clear()
        for label_or_key, data in entry.items:
            entry.combo.addItem(_translate_or_literal(label_or_key), data)
        if current_data is not None:
            idx = entry.combo.findData(current_data)
            if idx >= 0:
                entry.combo.setCurrentIndex(idx)
        entry.combo.adjustSize()
        entry.combo.updateGeometry()

    def _on_search_text_changed(self, _text: str) -> None:
        if self._is_resetting:
            return
        self._debounce_timer.start()

    def _on_immediate_change(self, *_args: Any) -> None:
        if self._is_resetting:
            return
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
        self._emit_state()

    def _emit_state(self) -> None:
        self.filters_changed.emit(self.get_state())
