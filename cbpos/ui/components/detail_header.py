"""Shared detail-page header component (back navigation, identity, KPI metrics, actions)."""

from __future__ import annotations

import weakref
from collections.abc import Sequence
from dataclasses import dataclass

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.ui.resources.icons import Icons
from cbpos.ui.utils.style_helpers import refresh_style

ALLOWED_MEANINGS = frozenset({"neutral", "success", "danger", "warning"})


@dataclass(frozen=True)
class MetricSpec:
    """Definition of one key metric shown inside ``DetailHeader``."""

    key: str
    label: str
    value: str
    meaning: str = "neutral"

    def __post_init__(self) -> None:
        if self.meaning not in ALLOWED_MEANINGS:
            raise ValueError(f"Unsupported metric meaning {self.meaning!r}; expected one of {sorted(ALLOWED_MEANINGS)}")


class DetailHeader(QFrame):
    """Shared top block for entity detail pages (Back + identity + semantic KPIs + actions)."""

    back_clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DetailHeader")

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # Navigation + quiet badge on left + right-side primary actions
        nav_row = QHBoxLayout()
        nav_row.setContentsMargins(0, 0, 0, 0)
        nav_row.setSpacing(10)

        self._back_btn = QPushButton()
        self._back_btn.setObjectName("DetailHeaderBackBtn")
        self._back_btn.setProperty("class", "secondary")
        self._back_btn.setIconSize(QSize(13, 13))
        self._back_btn.clicked.connect(self.back_clicked.emit)
        nav_row.addWidget(self._back_btn)

        self._badge_label = QLabel()
        self._badge_label.setObjectName("DetailHeaderBadge")
        self._badge_label.setVisible(False)
        nav_row.addWidget(self._badge_label)

        nav_row.addStretch(1)

        self._actions_layout = QHBoxLayout()
        self._actions_layout.setContentsMargins(0, 0, 0, 0)
        self._actions_layout.setSpacing(8)
        nav_row.addLayout(self._actions_layout)

        root.addLayout(nav_row)

        # Single horizontal identity row: Title + inline Subtitle + optional accessory (e.g. info icon)
        self._root_layout = root
        self._meta_widget: QWidget | None = None

        self._identity_layout = QHBoxLayout()
        self._identity_layout.setContentsMargins(0, 0, 0, 0)
        self._identity_layout.setSpacing(10)

        self._title_label = QLabel()
        self._title_label.setObjectName("DetailHeaderTitle")
        self._identity_layout.addWidget(self._title_label)

        self._subtitle_label = QLabel()
        self._subtitle_label.setObjectName("DetailHeaderSubtitle")
        self._subtitle_label.setVisible(False)
        self._identity_layout.addWidget(self._subtitle_label)

        self._accessory_layout = QHBoxLayout()
        self._accessory_layout.setContentsMargins(0, 0, 0, 0)
        self._accessory_layout.setSpacing(6)
        self._identity_layout.addLayout(self._accessory_layout)

        self._identity_layout.addStretch(1)
        root.addLayout(self._identity_layout)

        # Metrics row (populated via set_metrics)
        self._metrics_container = QWidget()
        self._metrics_container.setObjectName("DetailHeaderMetrics")
        self._metrics_layout = QHBoxLayout(self._metrics_container)
        self._metrics_layout.setContentsMargins(0, 4, 0, 0)
        self._metrics_layout.setSpacing(12)
        self._metrics_container.setVisible(False)
        root.addWidget(self._metrics_container)

        self._metric_widgets: dict[str, tuple[QLabel, QLabel]] = {}

        self._refresh_back_icon()
        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            widget = self_ref()
            if widget is not None:
                widget._on_theme_changed()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)

    def set_back_text(self, text: str) -> None:
        """Set translated Back button text."""
        self._back_btn.setText(text)

    def set_title(self, title: str) -> None:
        """Set the detail entity primary title."""
        self._title_label.setText(title)

    def set_subtitle(self, subtitle: str) -> None:
        """Set or hide the detail entity subtitle / metadata line."""
        self._subtitle_label.setText(subtitle)
        self._subtitle_label.setVisible(bool(subtitle))

    def set_badge(self, text: str) -> None:
        """Set or hide the optional top-right section badge."""
        self._badge_label.setText(text)
        self._badge_label.setVisible(bool(text))

    def set_meta_widget(self, widget: QWidget) -> None:
        """Mount or replace a compact metadata strip between subtitle and metrics."""
        if widget is self._meta_widget:
            return
        if self._meta_widget is not None:
            self._root_layout.removeWidget(self._meta_widget)
            self._meta_widget.setParent(None)
            self._meta_widget.deleteLater()
        self._meta_widget = widget
        insert_idx = self._root_layout.indexOf(self._metrics_container)
        if insert_idx < 0:
            self._root_layout.addWidget(widget)
        else:
            self._root_layout.insertWidget(insert_idx, widget)

    def add_title_accessory(self, widget: QWidget) -> None:
        """Append a compact inline accessory widget next to the title/subtitle (e.g. info button)."""
        self._accessory_layout.addWidget(widget)

    def add_action(self, widget: QWidget) -> None:
        """Append an action control on the right side of the header bar."""
        self._actions_layout.addWidget(widget)

    def clear_actions(self) -> None:
        """Remove all action controls from the header bar."""
        while self._actions_layout.count():
            item = self._actions_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def action_count(self) -> int:
        """Return the number of mounted action controls."""
        return self._actions_layout.count()

    def set_metrics(self, specs: Sequence[MetricSpec]) -> None:
        """Replace the metrics strip with ``specs``."""
        self._metric_widgets.clear()
        while self._metrics_layout.count():
            item = self._metrics_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        for spec in specs:
            card = QFrame()
            card.setObjectName("DetailHeaderMetric")
            card.setProperty("meaning", spec.meaning)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 10, 14, 10)
            card_layout.setSpacing(4)

            lbl_title = QLabel(spec.label)
            lbl_title.setObjectName("DetailHeaderMetricLabel")
            lbl_title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            card_layout.addWidget(lbl_title)

            lbl_val = QLabel(spec.value)
            lbl_val.setObjectName("DetailHeaderMetricValue")
            lbl_val.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            lbl_val.setProperty("metric_key", spec.key)
            lbl_val.setProperty("meaning", spec.meaning)
            lbl_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            refresh_style(lbl_val)
            refresh_style(card)
            card_layout.addWidget(lbl_val)

            self._metrics_layout.addWidget(card, 1)
            self._metric_widgets[spec.key] = (lbl_title, lbl_val)

        self._metrics_container.setVisible(bool(specs))

    def update_metric(
        self,
        key: str,
        value: str,
        *,
        meaning: str | None = None,
        label: str | None = None,
    ) -> None:
        """Update one metric card in place without rebuilding the strip."""
        if key not in self._metric_widgets:
            raise KeyError(f"Unknown metric key: {key!r}")
        lbl_title, lbl_val = self._metric_widgets[key]
        if label is not None:
            lbl_title.setText(label)
        lbl_val.setText(value)
        card = lbl_title.parentWidget()
        if meaning is not None:
            if meaning not in ALLOWED_MEANINGS:
                raise ValueError(f"Unsupported metric meaning {meaning!r}; expected one of {sorted(ALLOWED_MEANINGS)}")
            lbl_val.setProperty("meaning", meaning)
            refresh_style(lbl_val)
            if card is not None:
                card.setProperty("meaning", meaning)
                refresh_style(card)
        lbl_title.updateGeometry()
        lbl_val.updateGeometry()
        if card is not None:
            if card.layout() is not None:
                card.layout().invalidate()
                card.layout().activate()
            card.updateGeometry()
            card.adjustSize()
        self._metrics_layout.invalidate()
        self._metrics_layout.activate()
        self._metrics_container.updateGeometry()
        if self.layout() is not None:
            self.layout().invalidate()
            self.layout().activate()
        self.updateGeometry()

    def _refresh_back_icon(self) -> None:
        Icons.apply_button_icon(
            self._back_btn,
            "fa5s.arrow-left",
            ThemeService.get_icon_color(),
            size=14,
            gap=8,
        )

    def _on_theme_changed(self) -> None:
        self._refresh_back_icon()
