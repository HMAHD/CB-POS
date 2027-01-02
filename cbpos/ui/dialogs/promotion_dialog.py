"""Dialog for creating or editing a promotion's type, value, scope, and schedule."""

import weakref

from PyQt6.QtCore import QDateTime, Qt, QTime, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.services.category_service import CategoryService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.promotion_service import PromotionService
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.destroy_hooks import call_on_destroyed
from cbpos.core.utils.error_messages import translate_error
from cbpos.core.utils.formatters import get_currency_symbol
from cbpos.i18n import _t
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.widgets.decimal_line_edit import DecimalLineEdit
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.flow_layout import FlowLayout
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

_DAY_KEYS = [
    "promotion.day_mon",
    "promotion.day_tue",
    "promotion.day_wed",
    "promotion.day_thu",
    "promotion.day_fri",
    "promotion.day_sat",
    "promotion.day_sun",
]


class PromotionDialog(QDialog):
    """Dialog for creating or editing a promotion's type, value, scope, and schedule."""

    def __init__(self, parent=None, promotion=None):
        """Build the form and pre-fill fields when editing an existing promotion."""
        super().__init__(parent)
        self.promotion = promotion
        self.setObjectName("PromotionDialog")
        self.setWindowTitle(_t("promotion.edit_promotion") if promotion else _t("promotion.new_promotion"))
        self.setMinimumWidth(680)
        self._overlap_timer = QTimer(self)
        self._overlap_timer.setSingleShot(True)
        self._overlap_timer.setInterval(250)
        self._overlap_timer.timeout.connect(self.check_overlap)
        self.init_ui()
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)
        self._refresh_theme_icons()
        self_ref = weakref.ref(self)

        def _on_theme_changed() -> None:
            dlg = self_ref()
            if dlg is not None:
                dlg._refresh_theme_icons()

        ThemeService.register_theme_callback(_on_theme_changed, owner=self)
        call_on_destroyed(self, ThemeService.unregister_theme_callback, _on_theme_changed)

        if promotion:
            self.name_input.setText(promotion.name)
            # Keep a legacy BOGO promotion loadable/editable; new ones can't pick it (#635).
            if promotion.type == "BOGO":
                self.type_combo.addItem(_t("promotion.type_bogo"), "BOGO")
            index = self.type_combo.findData(promotion.type)
            if index >= 0:
                self.type_combo.setCurrentIndex(index)
            self.value_input.setValue(promotion.value)
            self.start_dt.setDateTime(QDateTime(promotion.start_time))
            self.end_dt.setDateTime(QDateTime(promotion.end_time))

            if promotion.daily_start and promotion.daily_end:
                self.chk_daily_window.setChecked(True)
                self.daily_start_time.setTime(QTime(promotion.daily_start.hour, promotion.daily_start.minute))
                self.daily_end_time.setTime(QTime(promotion.daily_end.hour, promotion.daily_end.minute))
            else:
                self.chk_daily_window.setChecked(False)
            self._toggle_daily_window(self.chk_daily_window.isChecked())

            cat_index = self.category_combo.findData(promotion.category_id)
            if cat_index >= 0:
                self.category_combo.setCurrentIndex(cat_index)

            checked_days = set((promotion.days_of_week or "").split(",")) if promotion.days_of_week else None
            for i, checkbox in enumerate(self.day_checkboxes):
                checkbox.setChecked(checked_days is None or str(i) in checked_days)
        else:
            self._toggle_daily_window(False)

        self._update_value_unit()

        # Wire debounced live overlap detection and value unit indicator
        self.type_combo.currentIndexChanged.connect(self._update_value_unit)
        self.start_dt.dateTimeChanged.connect(self._schedule_overlap_check)
        self.end_dt.dateTimeChanged.connect(self._schedule_overlap_check)
        self.category_combo.currentIndexChanged.connect(self._schedule_overlap_check)
        self.chk_daily_window.toggled.connect(self._schedule_overlap_check)
        self.daily_start_time.timeChanged.connect(self._schedule_overlap_check)
        self.daily_end_time.timeChanged.connect(self._schedule_overlap_check)
        for cb in self.day_checkboxes:
            cb.toggled.connect(self._schedule_overlap_check)

        self.check_overlap()

    def _refresh_theme_icons(self) -> None:
        """Refresh the warning icon inside the overlap banner for the active theme."""
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        if hasattr(self, "lbl_overlap_icon"):
            self.lbl_overlap_icon.setPixmap(Icons.get(Icons.WARNING, tokens["WARNING_TEXT"]).pixmap(16, 16))

    def _sync_dialog_height(self) -> None:
        """Grow the dialog cleanly so banner/time controls never get vertically crushed."""
        if self.layout() is not None:
            self.layout().activate()
        hint = self.sizeHint()
        if hint.height() > self.height() or hint.width() > self.width():
            self.resize(max(self.width(), hint.width()), max(self.height(), hint.height()))

    def done(self, result: int) -> None:
        """Cancel pending debounced overlap timer before closing."""
        if hasattr(self, "_overlap_timer"):
            self._overlap_timer.stop()
        super().done(result)

    def _schedule_overlap_check(self, *_args) -> None:
        """Coalesce rapid field edits into a single overlap query."""
        self._overlap_timer.start()

    def _update_value_unit(self) -> None:
        """Update the unit cue beside Value (% vs currency symbol)."""
        promo_type = self.type_combo.currentData()
        if promo_type == "PERCENTAGE":
            self.lbl_value_unit.setText("%")
            self.lbl_value_unit.setVisible(True)
            self.value_input.setPlaceholderText("10.00")
        elif promo_type == "FIXED_AMOUNT":
            self.lbl_value_unit.setText(get_currency_symbol())
            self.lbl_value_unit.setVisible(True)
            self.value_input.setPlaceholderText("250.00")
        else:
            self.lbl_value_unit.setText("")
            self.lbl_value_unit.setVisible(False)
            self.value_input.setPlaceholderText("")

    def _toggle_daily_window(self, enabled: bool) -> None:
        """Enable or disable daily window time edits."""
        self.daily_start_time.setEnabled(enabled)
        self.lbl_time_to.setEnabled(enabled)
        self.daily_end_time.setEnabled(enabled)
        self._update_next_day_label()

    def _update_next_day_label(self) -> None:
        """Show (+1d) indicator when the daily window crosses midnight (T23)."""
        if not hasattr(self, "lbl_next_day"):
            return
        is_overnight = self.chk_daily_window.isChecked() and (self.daily_end_time.time() < self.daily_start_time.time())
        self.lbl_next_day.setVisible(is_overnight)

    def _set_days_checked(self, indices) -> None:
        """Check or uncheck day checkboxes by day index with one overlap query."""
        target = set(indices)
        for i, checkbox in enumerate(self.day_checkboxes):
            was_blocked = checkbox.blockSignals(True)
            checkbox.setChecked(i in target)
            checkbox.blockSignals(was_blocked)
        self._schedule_overlap_check()

    def init_ui(self):
        """Build the name, type, value, scope, schedule, and days-of-week form."""
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(16, 12, 16, 12)
        outer_layout.setSpacing(10)

        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("PromotionScrollArea")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        scroll_content = QWidget()
        layout = QVBoxLayout(scroll_content)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        self.name_input = QLineEdit()
        self.name_input.setMinimumHeight(34)
        self.name_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.type_combo = QComboBox()
        self.type_combo.setMinimumHeight(34)
        self.type_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.type_combo.addItem(_t("promotion.type_percentage"), "PERCENTAGE")
        self.type_combo.addItem(_t("promotion.type_fixed_amount"), "FIXED_AMOUNT")

        value_row = QWidget()
        value_layout = QHBoxLayout(value_row)
        value_layout.setContentsMargins(0, 0, 0, 0)
        value_layout.setSpacing(8)
        self.value_input = DecimalLineEdit(0.0, 100000.0, 2, self)
        self.value_input.setMinimumHeight(34)
        self.value_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.lbl_value_unit = QLabel("%")
        self.lbl_value_unit.setObjectName("PromoValueUnit")
        self.lbl_value_unit.setMinimumWidth(40)
        self.lbl_value_unit.setMinimumHeight(34)
        self.lbl_value_unit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        value_layout.addWidget(self.value_input, 1)
        value_layout.addWidget(self.lbl_value_unit, 0)

        self.category_combo = QComboBox()
        self.category_combo.setMinimumHeight(34)
        self.category_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.category_combo.addItem(_t("promotion.scope_all_products"), None)
        for category in CategoryService.get_all():
            self.category_combo.addItem(category.name, category.id)

        self.start_dt = QDateTimeEdit()
        self.start_dt.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.start_dt.setMinimumHeight(34)
        self.start_dt.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.start_dt.setDateTime(QDateTime.currentDateTime())
        self.start_dt.setCalendarPopup(True)

        self.end_dt = QDateTimeEdit()
        self.end_dt.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.end_dt.setMinimumHeight(34)
        self.end_dt.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.end_dt.setDateTime(QDateTime.currentDateTime().addDays(7))
        self.end_dt.setCalendarPopup(True)

        # Daily time window (optional) — 2-row layout prevents checkbox/time collisions
        self.daily_box = QWidget()
        self.daily_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        daily_layout = QVBoxLayout(self.daily_box)
        daily_layout.setContentsMargins(0, 0, 0, 0)
        daily_layout.setSpacing(6)

        self.chk_daily_window = QCheckBox(_t("promotion.enable_daily_window"))
        self.chk_daily_window.setMinimumHeight(max(24, self.chk_daily_window.fontMetrics().height() + 8))
        self.chk_daily_window.toggled.connect(self._toggle_daily_window)

        daily_time_host = QWidget()
        daily_time_row = FlowLayout(daily_time_host, spacing=8)
        daily_time_row.setContentsMargins(0, 0, 0, 0)

        self.daily_start_time = QTimeEdit()
        self.daily_start_time.setDisplayFormat("HH:mm")
        fm = self.daily_start_time.fontMetrics()
        time_min_w = max(116, fm.horizontalAdvance("00:00") + 48)
        time_min_h = max(34, fm.height() + 14)
        self.daily_start_time.setMinimumWidth(time_min_w)
        self.daily_start_time.setMinimumHeight(time_min_h)
        self.daily_start_time.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.daily_start_time.setTime(QTime(14, 0))

        self.lbl_time_to = QLabel(_t("promotion.time_to"))
        self.lbl_time_to.setObjectName("PromoTimeTo")

        self.daily_end_time = QTimeEdit()
        self.daily_end_time.setDisplayFormat("HH:mm")
        self.daily_end_time.setMinimumWidth(time_min_w)
        self.daily_end_time.setMinimumHeight(time_min_h)
        self.daily_end_time.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.daily_end_time.setTime(QTime(18, 0))

        self.lbl_next_day = QLabel("(+1d)")
        self.lbl_next_day.setObjectName("PromoNextDayLabel")
        self.lbl_next_day.setProperty("class", "muted")
        self.lbl_next_day.setVisible(False)
        self.daily_start_time.timeChanged.connect(lambda _t: self._update_next_day_label())
        self.daily_end_time.timeChanged.connect(lambda _t: self._update_next_day_label())

        daily_time_row.addWidget(self.daily_start_time)
        daily_time_row.addWidget(self.lbl_time_to)
        daily_time_row.addWidget(self.daily_end_time)
        daily_time_row.addWidget(self.lbl_next_day)

        daily_layout.addWidget(self.chk_daily_window)
        daily_layout.addWidget(daily_time_host)

        days_box = QWidget()
        days_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        days_box_layout = QVBoxLayout(days_box)
        days_box_layout.setContentsMargins(0, 0, 0, 0)
        days_box_layout.setSpacing(8)

        # Quick select buttons (All / Weekdays / Weekend) in wrapping FlowLayout
        quick_widget = QWidget()
        quick_layout = FlowLayout(quick_widget, spacing=6)
        quick_layout.setContentsMargins(0, 0, 0, 0)

        self.btn_all_days = QPushButton(_t("promotion.quick_all"))
        self.btn_all_days.setObjectName("PromoQuickDayBtn")
        self.btn_all_days.setProperty("class", "secondary")
        self.btn_all_days.setAutoDefault(False)
        self.btn_all_days.setMinimumHeight(max(30, self.btn_all_days.fontMetrics().height() + 12))
        self.btn_all_days.clicked.connect(lambda: self._set_days_checked(range(7)))

        self.btn_weekdays = QPushButton(_t("promotion.quick_weekdays"))
        self.btn_weekdays.setObjectName("PromoQuickDayBtn")
        self.btn_weekdays.setProperty("class", "secondary")
        self.btn_weekdays.setAutoDefault(False)
        self.btn_weekdays.setMinimumHeight(max(30, self.btn_weekdays.fontMetrics().height() + 12))
        self.btn_weekdays.clicked.connect(lambda: self._set_days_checked(range(5)))

        self.btn_weekend = QPushButton(_t("promotion.quick_weekend"))
        self.btn_weekend.setObjectName("PromoQuickDayBtn")
        self.btn_weekend.setProperty("class", "secondary")
        self.btn_weekend.setAutoDefault(False)
        self.btn_weekend.setMinimumHeight(max(30, self.btn_weekend.fontMetrics().height() + 12))
        self.btn_weekend.clicked.connect(lambda: self._set_days_checked([5, 6]))

        quick_layout.addWidget(self.btn_all_days)
        quick_layout.addWidget(self.btn_weekdays)
        quick_layout.addWidget(self.btn_weekend)
        days_box_layout.addWidget(quick_widget)

        # Wrapping flow layout for day checkboxes so en/si/ta labels never clip
        days_grid_widget = QWidget()
        days_flow = FlowLayout(days_grid_widget, spacing=10)
        days_flow.setContentsMargins(0, 0, 0, 0)
        self.day_checkboxes = []
        for key in _DAY_KEYS:
            checkbox = QCheckBox(_t(key))
            checkbox.setChecked(True)
            days_flow.addWidget(checkbox)
            self.day_checkboxes.append(checkbox)

        days_box_layout.addWidget(days_grid_widget)

        form.addRow(_t("promotion.name_label"), self.name_input)
        form.addRow(_t("promotion.type_label"), self.type_combo)
        form.addRow(_t("promotion.value_label"), value_row)
        form.addRow(_t("promotion.scope_label"), self.category_combo)
        form.addRow(_t("promotion.start_time_label"), self.start_dt)
        form.addRow(_t("promotion.end_time_label"), self.end_dt)
        form.addRow(_t("promotion.daily_window_label"), self.daily_box)
        form.addRow(_t("promotion.days_label"), days_box)

        layout.addLayout(form)

        # Price list stacking disclosure
        stacking_enabled = bool(ConfigService.get("promotion_stack_with_price_lists"))
        disc_text = (
            _t("promotion.stacking_disclosure_stack")
            if stacking_enabled
            else _t("promotion.stacking_disclosure_best_of")
        )
        self.lbl_stacking_disclosure = QLabel(disc_text)
        self.lbl_stacking_disclosure.setProperty("class", "muted")
        self.lbl_stacking_disclosure.setWordWrap(True)
        layout.addWidget(self.lbl_stacking_disclosure)

        # Informative overlap warning banner (initially hidden)
        self.banner_overlap_frame = QFrame()
        self.banner_overlap_frame.setObjectName("PromotionOverlapBanner")
        overlap_layout = QHBoxLayout(self.banner_overlap_frame)
        overlap_layout.setContentsMargins(10, 8, 12, 8)
        overlap_layout.setSpacing(8)
        self.lbl_overlap_icon = QLabel()
        self.lbl_overlap_icon.setFixedSize(16, 16)
        self.lbl_overlap_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner_overlap = QLabel()
        self.banner_overlap.setWordWrap(True)
        self.banner_overlap.setVisible(False)
        overlap_layout.addWidget(self.lbl_overlap_icon, 0, Qt.AlignmentFlag.AlignTop)
        overlap_layout.addWidget(self.banner_overlap, 1)
        self.banner_overlap_frame.setVisible(False)
        layout.addWidget(self.banner_overlap_frame)
        layout.addStretch()

        self.scroll_area.setWidget(scroll_content)
        outer_layout.addWidget(self.scroll_area, 1)

        footer_layout, self.btn_save, self.btn_cancel = make_dialog_footer(
            primary_key="common.save",
            on_primary=self.validate_and_accept,
            on_cancel=self.reject,
        )
        outer_layout.addLayout(footer_layout)

    def check_overlap(self) -> list:
        """Check for active promotions that overlap with the current form values."""
        try:
            data = self.get_data()
        except Exception:
            return []

        exclude_id = self.promotion.id if self.promotion else None
        try:
            overlapping = PromotionService().find_overlapping(
                start_time=data["start_time"],
                end_time=data["end_time"],
                days_of_week=data["days_of_week"],
                daily_start=data["daily_start"],
                daily_end=data["daily_end"],
                category_id=data["category_id"],
                exclude_id=exclude_id,
            )
        except Exception:
            overlapping = []

        if overlapping:
            names = ", ".join(f"'{p.name}'" for p in overlapping[:3])
            if len(overlapping) > 3:
                names += f" (+{len(overlapping) - 3})"
            self.banner_overlap.setText(_t("promotion.overlap_warning_message", names=names))
            self.banner_overlap.setVisible(True)
            self.banner_overlap_frame.setVisible(True)
            self._sync_dialog_height()
        else:
            self.banner_overlap.setVisible(False)
            self.banner_overlap_frame.setVisible(False)
        return overlapping

    def validate_and_accept(self) -> None:
        """Validate form fields before accepting the dialog."""
        if not self.name_input.text().strip():
            QMessageBox.warning(self, _t("common.validation_error"), _t("promotion.name_required"))
            return

        if self.start_dt.dateTime() >= self.end_dt.dateTime():
            QMessageBox.warning(self, _t("common.validation_error"), _t("promotion.start_before_end"))
            return

        if self.chk_daily_window.isChecked():
            if self.daily_start_time.time() == self.daily_end_time.time():
                QMessageBox.warning(self, _t("common.validation_error"), _t("promotion.daily_times_same"))
                return

        data = self.get_data()
        try:
            PromotionService().validate_promotion(
                data["type"],
                data["value"],
                data["days_of_week"],
                data["category_id"],
                daily_start=data["daily_start"],
                daily_end=data["daily_end"],
            )
        except ValueError as e:
            QMessageBox.warning(self, _t("common.validation_error"), translate_error(str(e)))
            return

        self._overlap_timer.stop()
        self.accept()

    def get_data(self):
        """Return the form values as a dict of promotion fields for the service layer."""
        checked_indices = [str(i) for i, cb in enumerate(self.day_checkboxes) if cb.isChecked()]
        all_checked = len(checked_indices) == len(self.day_checkboxes)

        if self.chk_daily_window.isChecked():
            daily_start = self.daily_start_time.time().toPyTime()
            daily_end = self.daily_end_time.time().toPyTime()
        else:
            daily_start = None
            daily_end = None

        return {
            "name": self.name_input.text().strip(),
            "type": self.type_combo.currentData(),
            "value": self.value_input.decimal_value(),
            "start_time": self.start_dt.dateTime().toPyDateTime(),
            "end_time": self.end_dt.dateTime().toPyDateTime(),
            "days_of_week": None if all_checked else ",".join(checked_indices),
            "category_id": self.category_combo.currentData(),
            "daily_start": daily_start,
            "daily_end": daily_end,
        }
