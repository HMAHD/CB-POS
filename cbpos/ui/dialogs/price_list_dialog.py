"""Dialog for creating or editing a price list's name and validity dates."""

from datetime import date, datetime, time, timedelta

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.utils.date_ranges import range_for
from cbpos.i18n import _t
from cbpos.ui.widgets.dialog_footer import make_dialog_footer
from cbpos.ui.widgets.wheel_guard import install_wheel_guard


class PriceListDialog(QDialog):
    """Dialog for creating or editing a price list's name and validity dates."""

    def __init__(self, parent=None, price_list=None):
        """Build the form and pre-fill fields when editing an existing price list."""
        super().__init__(parent)
        self.price_list = price_list
        self._orig_start: datetime | None = price_list.start_date if price_list else None
        self._orig_end: datetime | None = price_list.end_date if price_list else None
        self._orig_start_date: date | None = None
        self._orig_end_date: date | None = None
        self.init_ui()
        self.retranslate_ui()
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

        if price_list:
            self.name_input.setText(price_list.name)
            if price_list.start_date:
                self._orig_start_date = price_list.start_date.date()
                self.chk_start_enabled.setChecked(True)
                self.start_date.setDate(
                    QDate(price_list.start_date.year, price_list.start_date.month, price_list.start_date.day)
                )
            else:
                self.chk_start_enabled.setChecked(False)
            if price_list.end_date:
                display_end = _inclusive_end_date(price_list.end_date)
                self._orig_end_date = display_end
                self.chk_end_enabled.setChecked(True)
                self.end_date.setDate(QDate(display_end.year, display_end.month, display_end.day))
            else:
                self.chk_end_enabled.setChecked(False)
            self.active_check.setChecked(bool(price_list.is_active))
        else:
            self.chk_start_enabled.setChecked(True)
            self.chk_end_enabled.setChecked(True)
        self.start_date.setEnabled(self.chk_start_enabled.isChecked())
        self.end_date.setEnabled(self.chk_end_enabled.isChecked())

    def init_ui(self):
        """Build the name and date-range form with Save/Cancel buttons."""
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(12)

        self.name_input = QLineEdit()

        self.chk_start_enabled = QCheckBox()
        self.start_date = QDateEdit()
        self.start_date.setDate(QDate.currentDate())
        self.start_date.setCalendarPopup(True)
        self.chk_start_enabled.toggled.connect(self.start_date.setEnabled)
        start_row = QWidget()
        start_layout = QHBoxLayout(start_row)
        start_layout.setContentsMargins(0, 0, 0, 0)
        start_layout.setSpacing(8)
        start_layout.addWidget(self.chk_start_enabled)
        start_layout.addWidget(self.start_date, 1)

        self.chk_end_enabled = QCheckBox()
        self.end_date = QDateEdit()
        self.end_date.setDate(QDate.currentDate().addYears(1))
        self.end_date.setCalendarPopup(True)
        self.chk_end_enabled.toggled.connect(self.end_date.setEnabled)
        end_row = QWidget()
        end_layout = QHBoxLayout(end_row)
        end_layout.setContentsMargins(0, 0, 0, 0)
        end_layout.setSpacing(8)
        end_layout.addWidget(self.chk_end_enabled)
        end_layout.addWidget(self.end_date, 1)

        self.active_check = QCheckBox()
        self.active_check.setChecked(True)

        self.lbl_name = QLabel()
        self.lbl_start = QLabel()
        self.lbl_end = QLabel()
        self.lbl_active = QLabel()

        form.addRow(self.lbl_name, self.name_input)
        form.addRow(self.lbl_start, start_row)
        form.addRow(self.lbl_end, end_row)
        form.addRow(self.lbl_active, self.active_check)

        layout.addLayout(form)

        footer_layout, self.btn_save, self.btn_cancel = make_dialog_footer(
            primary_key="common.save",
            on_primary=self.validate_and_accept,
            on_cancel=self.reject,
        )
        layout.addLayout(footer_layout)

    def retranslate_ui(self) -> None:
        """Update all translatable strings."""
        title_key = "pricelist.dialog_edit_title" if self.price_list else "pricelist.dialog_title"
        self.setWindowTitle(_t(title_key))
        self.lbl_name.setText(_t("pricelist.form_name"))
        self.lbl_start.setText(_t("pricelist.form_start_date"))
        self.lbl_end.setText(_t("pricelist.form_end_date"))
        self.lbl_active.setText(_t("pricelist.form_active"))
        self.active_check.setText(_t("pricelist.form_active_hint"))
        self.btn_save.setText(_t("common.save"))
        self.btn_cancel.setText(_t("common.cancel"))

    def validate_and_accept(self) -> None:
        """Validate form fields before accepting the dialog."""
        name = self.name_input.text().strip()
        if not name:
            QMessageBox.warning(
                self,
                _t("common.validation_error"),
                _t("pricelist.name_required"),
            )
            return

        if self.chk_start_enabled.isChecked() and self.chk_end_enabled.isChecked():
            start = self.start_date.date()
            end = self.end_date.date()
            if start > end:
                QMessageBox.warning(
                    self,
                    _t("common.validation_error"),
                    _t("pricelist.start_before_end"),
                )
                return

        self.accept()

    def get_data(self):
        """Return the entered (name, start, end, is_active), preserving open bounds and explicit times (A01, A02)."""
        d_start = self.start_date.date().toPyDate() if self.chk_start_enabled.isChecked() else None
        d_end = self.end_date.date().toPyDate() if self.chk_end_enabled.isChecked() else None

        start, end = range_for(d_start, d_end)
        # Preserve explicit timestamps when the user kept the same calendar day (e.g. noon cutoff)
        if d_start is not None and self._orig_start is not None and d_start == self._orig_start_date:
            start = self._orig_start
        if d_end is not None and self._orig_end is not None and d_end == self._orig_end_date:
            end = self._orig_end

        return self.name_input.text().strip(), start, end, self.active_check.isChecked()


def _inclusive_end_date(end_dt: datetime) -> date:
    """Convert an exclusive midnight bound back to its inclusive calendar day for UI display/edit (A01)."""
    if end_dt.time() == time.min:
        return end_dt.date() - timedelta(days=1)
    return end_dt.date()
