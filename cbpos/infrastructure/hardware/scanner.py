import weakref

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QPlainTextEdit, QTextEdit

_PURE_MODIFIER_KEYS = frozenset(
    {
        Qt.Key.Key_Control.value,
        Qt.Key.Key_Meta.value,
        Qt.Key.Key_Alt.value,
        Qt.Key.Key_AltGr.value,
        Qt.Key.Key_CapsLock.value,
        Qt.Key.Key_Super_L.value,
        Qt.Key.Key_Super_R.value,
    }
)

_MODIFIER_CHORD_MASK = (
    Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
)


def _live_widget(widget):
    """Return widget if it exists and its wrapped Qt C++ object is still alive."""
    if widget is None:
        return None
    try:
        if sip.isdeleted(widget):
            return None
    except TypeError:
        return None
    return widget


class BarcodeScanner(QObject):
    """
    Global event filter to capture barcode scanner input.
    Scanners usually send rapid keystrokes followed by Enter.
    """

    barcode_scanned = pyqtSignal(str)

    # ponytail: fixed threshold; a fast typist's 1-2 keys + Enter inside the
    # 50ms window stay plain Enter. Make configurable if shops use <3-char codes.
    MIN_SCAN_LENGTH = 3

    # Set True on a text field that must never receive a scan as input (a
    # quantity cell editor): a burst + Enter there is routed as a scan and
    # the view discards the typed digits, instead of committing a barcode
    # as a quantity (#547). Human Enter still reaches the field.
    SCAN_PASSTHROUGH_PROPERTY = "scanPassthrough"

    def __init__(self, app: QApplication, parent: QObject | None = None):
        """Install a global key-event filter on the application to catch scanner input."""
        super().__init__(parent)
        self.app = app
        self.buffer = ""
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.clear_buffer)
        self._last_event_ts = None
        self._last_event_key = None
        self._last_event_target_ref: weakref.ReferenceType | None = None

        # Install event filter on the application
        self.app.installEventFilter(self)

    def detach(self) -> None:
        """Stop timers, clear state, and remove the global application event filter."""
        self.timer.stop()
        self.clear_buffer()
        if self.app is not None and not sip.isdeleted(self.app):
            try:
                self.app.removeEventFilter(self)
            except Exception:
                pass

    @staticmethod
    def _modal_allows_scan() -> bool:
        """True when no modal is open, or the active modal opts in via ``accepts_scans = True``."""
        modal = _live_widget(QApplication.activeModalWidget())
        return modal is None or bool(getattr(modal, "accepts_scans", False))

    @staticmethod
    def _is_target_widget(obj) -> bool:
        """True only if `obj` is the initial target of the key event.

        In Qt, unaccepted key events propagate from the focused widget up
        through its parent widgets to the window (#841). The application event
        filter sees every hop. Buffer a key only at QApplication.focusWidget()
        (or the active window when no widget has focus, or root/unparented widget
        in headless tests).
        """
        obj = _live_widget(obj)
        if obj is None:
            return False
        focus_widget = _live_widget(QApplication.focusWidget())
        if focus_widget is not None:
            return obj is focus_widget
        active_window = _live_widget(QApplication.activeWindow())
        if active_window is not None and obj.window() is active_window:
            return obj is active_window
        return obj.parentWidget() is None

    def eventFilter(self, obj, event):
        """Buffer printable keystrokes and emit ``barcode_scanned`` on Enter.

        The buffer is cleared after 50ms of inactivity, since a real
        scanner sends its whole payload faster than that; a human typing
        normally won't trigger a false match. Consumes the Enter keystroke
        (returns True) only when it completed a scanner burst of at least
        ``MIN_SCAN_LENGTH`` characters while focus is NOT in a text field;
        any other Enter reaches the focused widget so ``returnPressed``
        fires normally (#546). Such an Enter also claims its shortcut
        override, so an Enter shortcut on the focused widget doesn't take
        it first (#548).
        """
        if _live_widget(obj) is None:
            return False

        ev_type = event.type()
        if ev_type in (QEvent.Type.WindowDeactivate, QEvent.Type.ApplicationDeactivate):
            self.clear_buffer()
            return super().eventFilter(obj, event)

        if not obj.isWidgetType():
            return super().eventFilter(obj, event)

        if ev_type not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) or not self._is_target_widget(obj):
            return super().eventFilter(obj, event)

        key = event.key()
        is_enter = key in (Qt.Key.Key_Return.value, Qt.Key.Key_Enter.value)
        # A shortcut may consume the press before Qt delivers KeyPress.
        modifiers = event.modifiers()
        if modifiers & _MODIFIER_CHORD_MASK or (is_enter and modifiers & Qt.KeyboardModifier.ShiftModifier):
            self.clear_buffer()
            return super().eventFilter(obj, event)

        # A scan's Enter must not fire an Enter shortcut on the focused
        # widget (Stock Take History's Enter-to-open, #548/#594): Qt offers
        # a key to shortcuts before delivering it, so claim the override
        # and let the KeyPress below route the scan. Non-scan modals keep
        # their own Enter shortcut; scan-capable modals allow routing.
        if ev_type == QEvent.Type.ShortcutOverride:
            if is_enter and self._modal_allows_scan() and self._completes_scan(obj):
                event.accept()
                return True

        # App-level filters see unaccepted keys propagate up to each parent
        # widget (#841). Accept only the initial target widget and guard
        # against duplicate physical events without retaining strong widget refs.
        if ev_type == QEvent.Type.KeyPress:
            if event.isAutoRepeat():
                return super().eventFilter(obj, event)

            if key in _PURE_MODIFIER_KEYS:
                self.clear_buffer()
                return super().eventFilter(obj, event)

            if not self._modal_allows_scan():
                self.clear_buffer()
                return super().eventFilter(obj, event)

            last_target = _live_widget(self._last_event_target_ref() if self._last_event_target_ref else None)
            if last_target is None:
                self._last_event_target_ref = None

            ts = event.timestamp()
            # A scanner can send repeated digits in one millisecond. Only a
            # matching key propagating to an ancestor is a duplicate (#1123).
            if (
                last_target is not None
                and obj is not last_target
                and self._last_event_ts == ts
                and self._last_event_key == key
                and obj.isAncestorOf(last_target)
            ):
                return super().eventFilter(obj, event)

            if last_target is not None and obj is not last_target:
                self.clear_buffer()

            # Shift prepares the next printable character. Leave the original
            # burst timeout running and pass Shift through to Qt.
            if key == Qt.Key.Key_Shift.value:
                return super().eventFilter(obj, event)

            self._last_event_ts = ts if ts > 0 else None
            self._last_event_key = key
            try:
                self._last_event_target_ref = weakref.ref(obj)
            except TypeError:
                self._last_event_target_ref = None

            if is_enter:
                barcode = self.buffer.strip()
                is_scan = self._completes_scan(obj) and self._modal_allows_scan()
                self.clear_buffer()
                if is_scan:
                    self.barcode_scanned.emit(barcode)
                    return True
            else:
                text = event.text()
                if text and all(ch.isprintable() for ch in text):
                    self.buffer += text
                    self.timer.start(50)  # Reset buffer if no input for 50ms (Scanner is fast)
                else:
                    self.clear_buffer()

        return super().eventFilter(obj, event)

    def _completes_scan(self, widget) -> bool:
        """True if an Enter now ends a scanner burst that should be routed as a scan.

        That is a buffer of at least ``MIN_SCAN_LENGTH`` characters, with
        focus outside a text field that submits scans itself.
        """
        return len(self.buffer.strip()) >= self.MIN_SCAN_LENGTH and not self._is_text_input(widget)

    @staticmethod
    def _is_text_input(widget) -> bool:
        """True if ``widget`` is an editable text field that handles its own Enter.

        A scan typed into such a field is submitted by the field's own
        ``returnPressed`` (Sales search, Stock Take add, scanner test, ...),
        so it must not also be routed to the active view. Fields marked
        with ``SCAN_PASSTHROUGH_PROPERTY`` don't count as text input.
        """
        if widget.property(BarcodeScanner.SCAN_PASSTHROUGH_PROPERTY):
            return False
        if isinstance(widget, QLineEdit):
            return not widget.isReadOnly()
        if isinstance(widget, (QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return not widget.isReadOnly()
        return False

    def clear_buffer(self):
        """Clear the keystroke buffer (called when the inter-key timer expires)."""
        self.buffer = ""
        self._last_event_target_ref = None
        self._last_event_ts = None
        self._last_event_key = None
