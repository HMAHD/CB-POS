"""Shared FormDialog foundation built on top of ``make_dialog_footer`` (#965)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QAbstractButton,
    QDialog,
    QFormLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from cbpos.ui.utils.style_helpers import refresh_style
from cbpos.ui.widgets.dialog_footer import make_dialog_footer


@dataclass
class _FieldEntry:
    label_widget: QLabel
    widget: QWidget
    error_label: QLabel
    error_text: str = ""


class FormDialog(QDialog):
    """Base modal dialog with aligned two-column form layout, inline validation, and standard footer.

    Enforces D16 / Stage 4 contracts:
    - Single window title (no duplicate in-body heading text).
    - Consistent right-aligned labels and expanding input widgets.
    - Per-field inline validation errors (``FormFieldError`` + ``[invalid="true"]``).
    - Keyboard contract: Enter submits valid data unless a multiline field has focus;
      Escape cancels without mutation; invalid submission focuses the first errored field.
    """

    def __init__(
        self,
        title: str,
        *,
        primary_key: str = "common.save",
        cancel_key: str = "common.cancel",
        primary_object_name: str = "BtnSave",
        cancel_object_name: str = "BtnCancel",
        min_width: int = 480,
        left_widget: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("FormDialog")
        self.setWindowTitle(title)
        self.setMinimumWidth(min_width)

        self._fields: dict[str, _FieldEntry] = {}
        self._field_order: list[str] = []
        self._validator: Callable[[], bool] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        self._form_layout = QFormLayout()
        self._form_layout.setContentsMargins(0, 0, 0, 0)
        self._form_layout.setHorizontalSpacing(14)
        self._form_layout.setVerticalSpacing(10)
        self._form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self._form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(self._form_layout, 1)

        footer_layout, self.btn_primary, self.btn_cancel = make_dialog_footer(
            primary_key=primary_key,
            on_primary=self.submit,
            cancel_key=cancel_key,
            on_cancel=self.reject,
            primary_object_name=primary_object_name,
            cancel_object_name=cancel_object_name,
            left_widget=left_widget,
        )
        root.addLayout(footer_layout)

    def add_section(self, title: str) -> QLabel:
        """Append a full-width section heading row into the form grid."""
        heading = QLabel(title)
        heading.setObjectName("FormSectionHeading")
        self._form_layout.addRow(heading)
        return heading

    def add_field(
        self,
        key: str,
        label: str,
        widget: QWidget,
        *,
        required: bool = False,
        hint: str = "",
    ) -> QWidget:
        """Append one labeled field with optional hint and hidden inline error label."""
        if key in self._fields:
            raise ValueError(f"Duplicate form field key: {key!r}")

        label_text = f"{label} *" if required else label
        lbl = QLabel(label_text)
        lbl.setObjectName("FormFieldLabel")
        lbl.setBuddy(widget)

        container = QWidget()
        col = QVBoxLayout(container)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        policy = widget.sizePolicy()
        if not isinstance(widget, QAbstractButton) and policy.horizontalPolicy() in (
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Minimum,
            QSizePolicy.Policy.MinimumExpanding,
        ):
            policy.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
            widget.setSizePolicy(policy)
        col.addWidget(widget)

        if hint:
            hint_lbl = QLabel(hint)
            hint_lbl.setObjectName("FormFieldHint")
            hint_lbl.setWordWrap(True)
            col.addWidget(hint_lbl)

        err_lbl = QLabel()
        err_lbl.setObjectName("FormFieldError")
        err_lbl.setProperty("field_key", key)
        err_lbl.setWordWrap(True)
        err_lbl.setVisible(False)
        col.addWidget(err_lbl)

        widget.setProperty("invalid", "false")
        refresh_style(widget)

        self._form_layout.addRow(lbl, container)
        self._fields[key] = _FieldEntry(label_widget=lbl, widget=widget, error_label=err_lbl)
        self._field_order.append(key)
        return widget

    def field_widget(self, key: str) -> QWidget:
        """Return the registered input widget for ``key``."""
        return self._fields[key].widget

    def set_validator(self, validator: Callable[[], bool] | None) -> None:
        """Register an optional external validation callable used by ``submit()``."""
        self._validator = validator

    def set_field_error(self, key: str, message: str) -> None:
        """Display an inline validation error under ``key`` and mark it invalid."""
        entry = self._fields[key]
        entry.error_text = message
        entry.error_label.setText(message)
        entry.error_label.setVisible(bool(message))
        entry.widget.setProperty("invalid", "true" if message else "false")
        refresh_style(entry.widget)

    def clear_field_error(self, key: str) -> None:
        """Hide the inline error for ``key`` and clear its invalid state."""
        self.set_field_error(key, "")

    def clear_errors(self) -> None:
        """Clear all inline field errors across the form."""
        for key in self._field_order:
            self.clear_field_error(key)

    def has_errors(self) -> bool:
        """Return whether any registered field currently displays a validation error."""
        return any(bool(entry.error_text) for entry in self._fields.values())

    def field_error(self, key: str) -> str:
        """Return the current inline error text for ``key``."""
        return self._fields[key].error_text

    def validate(self) -> bool:
        """Validate form contents before accepting. Override or set via ``set_validator``."""
        if self._validator is not None:
            return bool(self._validator())
        return not self.has_errors()

    def submit(self) -> bool:
        """Validate the form and accept on success, or focus the first errored field."""
        if not self.validate():
            for key in self._field_order:
                if self._fields[key].error_text:
                    self._fields[key].widget.setFocus()
                    break
            return False
        self.accept()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Submit on Enter unless a multiline editor has focus; cancel on Escape."""
        if event is None:
            return
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            focus = self.focusWidget()
            if isinstance(focus, (QTextEdit, QPlainTextEdit)):
                event.ignore()
                return
            if isinstance(focus, QAbstractButton):
                focus.click()
                event.accept()
                return
            event.accept()
            self.submit()
            return
        if key == Qt.Key.Key_Escape:
            event.accept()
            self.reject()
            return
        super().keyPressEvent(event)
