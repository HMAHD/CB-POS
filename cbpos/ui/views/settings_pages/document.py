"""Document numbering and formatting settings page."""

import logging

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QComboBox, QLabel, QLineEdit

from cbpos.core.services.document_service import (
    DOC_NUMBER_MAX_LENGTH,
    DocumentService,
    terminal_prefix,
)
from cbpos.i18n import _t, register_language_callback
from cbpos.ui.utils.style_helpers import set_status_class
from cbpos.ui.views.settings_pages.base import SettingsPage

logger = logging.getLogger(__name__)
_DATE_TOKENS = ("{Y}", "{M}", "{D}")
_PREVIEW_DEBOUNCE_MS = 200
_LOOKUP_FAILED = object()


class DocumentPage(SettingsPage):
    """Documents + Terminal ID."""

    def init_ui(self):
        """Build the document numbering tab (terminal ID, reset period, number formats)."""
        # Previews hit the DB; stay silent until load() supplies real values (#1080).
        self._loaded = False
        _, self.tabs = self._create_page_layout("", "")

        self._tab_docs, self._form_docs = self._build_form_tab()

        self.input_terminal_id = QLineEdit()
        self.input_terminal_id.setMaximumWidth(420)
        self._lbl_terminal_id = QLabel()
        self._form_docs.addRow(self._lbl_terminal_id, self.input_terminal_id)

        self.combo_reset_period = QComboBox()
        self.combo_reset_period.setMaximumWidth(420)
        self._lbl_reset_period = QLabel()
        self._form_docs.addRow(self._lbl_reset_period, self.combo_reset_period)

        self.input_fmt_sale = QLineEdit()
        self.input_fmt_sale.setMaximumWidth(420)
        self._lbl_sale_fmt = QLabel()
        self._form_docs.addRow(self._lbl_sale_fmt, self.input_fmt_sale)
        self._preview_sale = self._add_preview_row()

        self.input_fmt_purchase = QLineEdit()
        self.input_fmt_purchase.setMaximumWidth(420)
        self._lbl_purchase_fmt = QLabel()
        self._form_docs.addRow(self._lbl_purchase_fmt, self.input_fmt_purchase)
        self._preview_purchase = self._add_preview_row()

        self.input_fmt_return = QLineEdit()
        self.input_fmt_return.setMaximumWidth(420)
        self._lbl_return_fmt = QLabel()
        self._form_docs.addRow(self._lbl_return_fmt, self.input_fmt_return)
        self._preview_return = self._add_preview_row()

        self._lbl_fmt_legend = QLabel()
        self._lbl_fmt_legend.setProperty("class", "muted")
        self._lbl_fmt_legend.setWordWrap(True)
        self._form_docs.addRow(self._lbl_fmt_legend)

        # (input, label, preview, document type the format numbers)
        self._fmt_fields = [
            (self.input_fmt_sale, self._lbl_sale_fmt, self._preview_sale, "SALE"),
            (self.input_fmt_purchase, self._lbl_purchase_fmt, self._preview_purchase, "PURCHASE"),
            (self.input_fmt_return, self._lbl_return_fmt, self._preview_return, "RETURN"),
        ]
        self._pending_doc_types: set[str] = set()
        self._pending_terminal_check = False
        self._cached_terminal_id: str | None = None
        self._cached_terminal_conflict: str | None = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(_PREVIEW_DEBOUNCE_MS)
        self._preview_timer.timeout.connect(self._flush_pending_previews)

        for field, _lbl, _preview, doc_type in self._fmt_fields:
            field.textChanged.connect(lambda _text, dt=doc_type: self._schedule_preview(doc_type=dt))
        self.input_terminal_id.textChanged.connect(
            lambda _text: self._schedule_preview(all_fields=True, check_terminal=True)
        )
        self.combo_reset_period.currentIndexChanged.connect(lambda _idx: self._schedule_preview(all_fields=True))

        self.tabs.addTab(self._tab_docs, "")

        self.retranslate_ui()
        register_language_callback(self.retranslate_ui, owner=self)

    def retranslate_ui(self) -> None:
        """Update all widget text and tab labels from the translation system."""
        self._page_title.setText(_t("settings.documents.title"))
        self.btn_reset_defaults.setText(_t("settings.btn_reset_defaults"))
        self._page_subtitle.setText(_t("settings.documents.subtitle"))

        self.tabs.setTabText(0, _t("settings.documents.tab_numbering"))

        self._lbl_terminal_id.setText(_t("settings.documents.terminal_id"))
        self.input_terminal_id.setPlaceholderText(_t("settings.documents.terminal_id_placeholder"))

        self._lbl_reset_period.setText(_t("settings.documents.reset_period"))

        # Re-populate reset period combo preserving selection
        current_data = self.combo_reset_period.currentData()
        blocked = self.combo_reset_period.blockSignals(True)
        self.combo_reset_period.clear()
        self.combo_reset_period.addItem(_t("settings.documents.reset_yearly"), "YEARLY")
        self.combo_reset_period.addItem(_t("settings.documents.reset_monthly"), "MONTHLY")
        self.combo_reset_period.addItem(_t("settings.documents.reset_never"), "NEVER")
        if current_data:
            idx = self.combo_reset_period.findData(current_data)
            if idx >= 0:
                self.combo_reset_period.setCurrentIndex(idx)
        self.combo_reset_period.blockSignals(blocked)

        self._lbl_sale_fmt.setText(_t("settings.documents.sale_format"))
        self.input_fmt_sale.setPlaceholderText(_t("settings.documents.sale_format_placeholder"))
        self._lbl_purchase_fmt.setText(_t("settings.documents.purchase_format"))
        self.input_fmt_purchase.setPlaceholderText(_t("settings.documents.purchase_format_placeholder"))
        self._lbl_return_fmt.setText(_t("settings.documents.return_format"))
        self.input_fmt_return.setPlaceholderText(_t("settings.documents.return_format_placeholder"))
        self._lbl_fmt_legend.setText(_t("settings.documents.fmt_legend"))
        if self._loaded:
            self._update_previews(check_terminal=False)
        self.equalize_form_labels()

    def _add_preview_row(self) -> QLabel:
        """Add an empty preview/error label under the format field just added."""
        label = QLabel()
        label.setWordWrap(True)
        label.setVisible(False)
        self._form_docs.addRow("", label)
        return label

    def _schedule_preview(
        self,
        *,
        doc_type: str | None = None,
        all_fields: bool = False,
        check_terminal: bool = False,
    ) -> None:
        """Debounce preview database reads; refresh only the changed field when possible."""
        if not self._loaded:
            return
        if all_fields:
            self._pending_doc_types.update(dt for *_rest, dt in self._fmt_fields)
        elif doc_type:
            self._pending_doc_types.add(doc_type)
        if check_terminal:
            self._pending_terminal_check = True
        self._preview_timer.start()

    def _flush_pending_previews(self) -> None:
        """Run the debounced preview refresh for queued document types."""
        if not self._pending_doc_types:
            return
        targets = set(self._pending_doc_types)
        check_terminal = self._pending_terminal_check
        self._pending_doc_types.clear()
        self._pending_terminal_check = False
        self._update_previews(doc_types=targets, check_terminal=check_terminal)

    def _lookup_terminal_conflict(self, terminal_id: str, *, force_refresh: bool) -> str | object | None:
        """Return cached or freshly queried terminal prefix conflict, or ``_LOOKUP_FAILED`` on error."""
        if not force_refresh and terminal_id == self._cached_terminal_id:
            return self._cached_terminal_conflict
        try:
            conflict = DocumentService.find_terminal_prefix_conflict(terminal_id)
        except Exception as e:
            logger.warning("Terminal prefix conflict lookup failed: %s", e)
            # Never cache a failed lookup as clean; next edit/validate must retry.
            self._cached_terminal_id = None
            self._cached_terminal_conflict = None
            return _LOOKUP_FAILED
        self._cached_terminal_id = terminal_id
        self._cached_terminal_conflict = conflict
        return conflict

    def _update_previews(
        self,
        *,
        force: bool = False,
        doc_types: set[str] | None = None,
        check_terminal: bool = True,
    ) -> int:
        """Refresh preview or inline error for all formats (or only ``doc_types``).

        Returns:
            The number of invalid formats among the refreshed fields.
        """
        if not self._loaded and not force:
            return 0
        if force or doc_types is None:
            self._preview_timer.stop()
            self._pending_doc_types.clear()
            self._pending_terminal_check = False
            targets = {dt for *_rest, dt in self._fmt_fields}
        else:
            targets = doc_types

        terminal_id = self.input_terminal_id.text().strip() or "TERM-01"
        reset_period = self.combo_reset_period.currentData() or "YEARLY"
        terminal_conflict: str | None = None
        terminal_checked = False
        invalid = 0
        for field, _label, preview, doc_type in self._fmt_fields:
            if doc_type not in targets:
                continue
            raw = field.text().strip()
            error = DocumentService.validate_pattern(raw, terminal_id, doc_type=doc_type)
            adds_prefix = DocumentService.adds_terminal_prefix(raw, doc_type)
            uses_terminal = adds_prefix or "{T}" in raw or "{terminal}" in raw
            if error:
                invalid += 1
                # Only the length message takes a parameter; the others show
                # literal {seq}-style codes that str.format would choke on.
                text = _t(error, max=DOC_NUMBER_MAX_LENGTH) if error.endswith("too_long") else _t(error)
                css_class = "error"
            else:
                if uses_terminal and not terminal_checked:
                    terminal_conflict = self._lookup_terminal_conflict(
                        terminal_id, force_refresh=check_terminal or force
                    )
                    terminal_checked = True
                if uses_terminal and terminal_conflict is _LOOKUP_FAILED:
                    invalid += 1
                    text = _t("settings.documents.fmt_error_terminal_check_failed")
                    css_class = "error"
                elif uses_terminal and terminal_conflict:
                    invalid += 1
                    text = _t(
                        "settings.documents.fmt_error_terminal_prefix_conflict",
                        prefix=terminal_prefix(terminal_id),
                        other=terminal_conflict,
                    )
                    css_class = "error"
                else:
                    number = DocumentService.preview_number(raw, reset_period, terminal_id, doc_type)
                    text = _t("settings.documents.fmt_preview_next", number=number)
                    if adds_prefix:
                        text += "\n" + _t("settings.documents.fmt_terminal_added")
                    if reset_period == "NEVER" and any(tok in raw for tok in _DATE_TOKENS):
                        text += "\n" + _t("settings.documents.fmt_never_continues")
                    css_class = "muted"
            preview.setText(text)
            preview.setVisible(bool(text))
            if preview.property("class") != css_class:
                set_status_class(preview, css_class)
        return invalid

    def validate(self) -> None:
        """Flush pending debounce and block saving invalid formats synchronously.

        Raises:
            ValueError: naming the first invalid field and why.
        """
        if not self._update_previews(force=True, check_terminal=True):
            return
        for field, label, preview, _doc_type in self._fmt_fields:
            if preview.property("class") == "error":
                field.setFocus()
                raise ValueError(f"{label.text()} {preview.text()}")

    def load(self, settings: dict):
        """Populate terminal ID, reset period and document number formats from the settings dict."""
        self._preview_timer.stop()
        self._pending_doc_types.clear()
        self._pending_terminal_check = False
        # Block signals so the five inputs trigger one preview refresh, not six (#1080).
        widgets = [self.input_terminal_id, self.combo_reset_period, *(f for f, *_ in self._fmt_fields)]
        previous = [w.blockSignals(True) for w in widgets]
        try:
            self.input_terminal_id.setText(settings.get("terminal_id", "TERM-01"))
            period = settings.get("doc_reset_period", "YEARLY")
            idx = self.combo_reset_period.findData(period)
            if idx >= 0:
                self.combo_reset_period.setCurrentIndex(idx)
            self.input_fmt_sale.setText(settings.get("doc_format_sale", "INV-{Y}-{seq:05d}"))
            self.input_fmt_purchase.setText(settings.get("doc_format_purchase", "GRN-{Y}-{seq:05d}"))
            self.input_fmt_return.setText(settings.get("doc_format_return", "CN-{Y}-{seq:05d}"))
        finally:
            for w, was_blocked in zip(widgets, previous, strict=True):
                w.blockSignals(was_blocked)
        self._loaded = True
        self._update_previews(check_terminal=True)

    def save(self) -> dict:
        """Return terminal ID, reset period and document number formats as a settings dict."""
        return {
            "terminal_id": (self.input_terminal_id.text().strip() or "TERM-01").upper(),
            "doc_reset_period": self.combo_reset_period.currentData() or "YEARLY",
            "doc_format_sale": self.input_fmt_sale.text().strip(),
            "doc_format_purchase": self.input_fmt_purchase.text().strip(),
            "doc_format_return": self.input_fmt_return.text().strip(),
        }


__all__ = ["DocumentPage"]
