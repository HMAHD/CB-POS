"""
UI-052 (#546): the global BarcodeScanner event filter returned True for
every Enter key press, so returnPressed never fired in any text field
app-wide (manager PIN, Stock Take add, refund lookup, ...). Enter must
only be consumed when it completes a genuine scanner burst.
"""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QDialog, QLineEdit, QPushButton, QTableWidget

from cbpos.infrastructure.hardware.scanner import BarcodeScanner

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture
def scanner_and_field():
    app = QApplication.instance()
    if app and app.focusWidget():
        app.focusWidget().clearFocus()
    scanner = BarcodeScanner(app)
    field = QLineEdit()
    field.show()
    field.activateWindow()
    field.setFocus()
    scans: list[str] = []
    returns: list[str] = []
    scanner.barcode_scanned.connect(scans.append)
    field.returnPressed.connect(lambda: returns.append(field.text()))
    yield scanner, field, scans, returns
    app.removeEventFilter(scanner)
    field.hide()
    field.deleteLater()
    if app and app.focusWidget():
        app.focusWidget().clearFocus()


class TestBarcodeScannerEnter:
    def test_human_enter_reaches_the_field_and_is_not_a_scan(self, scanner_and_field):
        _scanner, field, scans, returns = scanner_and_field
        field.setFocus()
        QTest.keyClick(field, Qt.Key.Key_5)
        QTest.qWait(120)  # human pause, longer than the scanner speed window
        QTest.keyClick(field, Qt.Key.Key_Return)

        assert returns == ["5"]
        assert scans == []

    def test_enter_on_empty_field_reaches_the_field(self, scanner_and_field):
        _scanner, field, scans, returns = scanner_and_field
        field.setFocus()
        QTest.keyClick(field, Qt.Key.Key_Enter)

        assert returns == [""]
        assert scans == []

    def test_burst_into_text_field_is_submitted_by_the_field_not_routed(self, scanner_and_field):
        """Scan typed into a QLineEdit submits via its own returnPressed (Sales search,
        Stock Take add, scanner test); routing it to the view too would double-handle it."""
        _scanner, field, scans, returns = scanner_and_field
        field.setFocus()
        QTest.keyClicks(field, "4791234567890")
        QTest.keyClick(field, Qt.Key.Key_Return)

        assert returns == ["4791234567890"]
        assert scans == []

    def test_burst_with_no_text_field_focused_is_routed_as_a_scan(self, scanner_and_field):
        scanner, field, scans, _returns = scanner_and_field
        field.clearFocus()
        button = QPushButton()
        button.show()
        button.activateWindow()
        button.setFocus()
        try:
            QTest.keyClicks(button, "4791234567890")
            QTest.keyClick(button, Qt.Key.Key_Return)
        finally:
            button.hide()
            button.deleteLater()

        assert scans == ["4791234567890"]
        assert scanner.buffer == ""

    def test_readonly_field_does_not_swallow_scan(self, scanner_and_field):
        _scanner, field, scans, _returns = scanner_and_field
        field.setReadOnly(True)
        field.setFocus()
        QTest.keyClicks(field, "4791234567890")
        QTest.keyClick(field, Qt.Key.Key_Return)

        assert scans == ["4791234567890"]

    def test_burst_into_a_scan_passthrough_editor_is_routed_as_a_scan(self, scanner_and_field):
        """A quantity cell editor (Stock Take Counted) opts out of keeping Enter, so a
        scan landing there is routed to the view instead of committed as a quantity (#547)."""
        _scanner, field, scans, returns = scanner_and_field
        field.setProperty(BarcodeScanner.SCAN_PASSTHROUGH_PROPERTY, True)
        field.setFocus()
        QTest.keyClicks(field, "4791234567890")
        QTest.keyClick(field, Qt.Key.Key_Return)

        assert scans == ["4791234567890"]
        assert returns == []

    def test_human_enter_in_a_scan_passthrough_editor_still_reaches_it(self, scanner_and_field):
        _scanner, field, scans, returns = scanner_and_field
        field.setProperty(BarcodeScanner.SCAN_PASSTHROUGH_PROPERTY, True)
        QTest.keyClick(field, Qt.Key.Key_7)
        QTest.qWait(120)
        QTest.keyClick(field, Qt.Key.Key_Return)

        assert returns == ["7"]
        assert scans == []


@pytest.fixture
def table_with_enter_shortcut():
    """A focused table whose Enter is a widget shortcut (Stock Take History, #594)."""
    table = QTableWidget(1, 1)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)  # like History
    fired: list[int] = []
    shortcut = QShortcut(QKeySequence(Qt.Key.Key_Return), table)
    shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
    shortcut.activated.connect(lambda: fired.append(1))
    table.show()
    table.activateWindow()
    QTest.qWaitForWindowActive(table)
    table.setFocus()
    yield table, fired
    table.hide()
    table.deleteLater()


class TestBarcodeScannerVsEnterShortcut:
    def test_burst_is_routed_as_a_scan_not_taken_by_the_shortcut(self, scanner_and_field, table_with_enter_shortcut):
        """#548: a scan on a widget with an Enter shortcut used to fire the shortcut
        and lose the scan."""
        scanner, _field, scans, _returns = scanner_and_field
        table, fired = table_with_enter_shortcut

        QTest.keyClicks(table, "4791234567890")
        QTest.keyClick(table, Qt.Key.Key_Return)

        assert scans == ["4791234567890"]
        assert fired == []
        assert scanner.buffer == ""

    def test_human_enter_still_fires_the_shortcut(self, scanner_and_field, table_with_enter_shortcut):
        _scanner, _field, scans, _returns = scanner_and_field
        table, fired = table_with_enter_shortcut

        QTest.keyClick(table, Qt.Key.Key_Return)

        assert fired == [1]
        assert scans == []

    def test_modal_dialog_enter_shortcut_keeps_its_enter(self, scanner_and_field):
        """Behind a modal (payment, quantity) the scan must not reach the view; the
        dialog's own Enter shortcut keeps the key, as before #548."""
        _scanner, _field, scans, _returns = scanner_and_field
        dialog = QDialog()
        dialog.setModal(True)
        button = QPushButton(dialog)
        fired: list[int] = []
        QShortcut(QKeySequence(Qt.Key.Key_Return), dialog).activated.connect(lambda: fired.append(1))
        dialog.show()
        dialog.activateWindow()
        QTest.qWaitForWindowActive(dialog)
        button.setFocus()
        try:
            QTest.keyClicks(button, "4791234567890")
            QTest.keyClick(button, Qt.Key.Key_Return)
        finally:
            dialog.hide()
            dialog.deleteLater()

        assert fired == [1]
        assert scans == []

    def test_issue_890_scan_with_modal_open_not_emitted(self, scanner_and_field):
        """With a modal dialog open and a focused QPushButton (no shortcut), scan burst emits nothing (#890)."""
        _scanner, _field, scans, _returns = scanner_and_field
        dialog = QDialog()
        dialog.setModal(True)
        button = QPushButton("OK", dialog)
        clicks: list[int] = []
        button.clicked.connect(lambda: clicks.append(1))
        dialog.show()
        dialog.activateWindow()
        QTest.qWaitForWindowActive(dialog)
        button.setFocus()
        try:
            QTest.keyClicks(button, "4791234567890")
            QTest.keyClick(button, Qt.Key.Key_Return)
        finally:
            dialog.hide()
            dialog.deleteLater()

        assert scans == []
        assert clicks == [1]

    def test_issue_841_focus_on_nested_button_emits_exact_code(self, scanner_and_field):
        """#841: with focus on a nested QPushButton, scan keypresses propagate up
        parent widgets. Each key must be buffered once, emitting the exact barcode."""
        from PyQt6.QtWidgets import QVBoxLayout, QWidget

        _scanner, _field, scans, _returns = scanner_and_field
        window = QWidget()
        outer_layout = QVBoxLayout(window)
        panel = QWidget()
        outer_layout.addWidget(panel)
        inner_layout = QVBoxLayout(panel)
        button = QPushButton("Action", panel)
        inner_layout.addWidget(button)

        window.show()
        window.activateWindow()
        QTest.qWaitForWindowActive(window)
        button.setFocus()

        try:
            QTest.keyClicks(button, "4791234567890")
            QTest.keyClick(button, Qt.Key.Key_Return)
        finally:
            window.hide()
            window.deleteLater()

        assert scans == ["4791234567890"]

    def test_issue_841_repeated_digits_barcode_emitted_accurately(self, scanner_and_field):
        """#841: a barcode with genuine repeated digits ('444777999') must not be
        deduplicated into single digits."""
        from PyQt6.QtWidgets import QVBoxLayout, QWidget

        _scanner, _field, scans, _returns = scanner_and_field
        window = QWidget()
        outer_layout = QVBoxLayout(window)
        panel = QWidget()
        outer_layout.addWidget(panel)
        inner_layout = QVBoxLayout(panel)
        button = QPushButton("Action", panel)
        inner_layout.addWidget(button)

        window.show()
        window.activateWindow()
        QTest.qWaitForWindowActive(window)
        button.setFocus()

        try:
            QTest.keyClicks(button, "444777999")
            QTest.keyClick(button, Qt.Key.Key_Return)
        finally:
            window.hide()
            window.deleteLater()

        assert scans == ["444777999"]

    def test_issue_841_ordinary_keyboard_typing_not_a_false_scan(self, scanner_and_field):
        """#841: ordinary slow human typing outside a text field does not become a scan."""
        _scanner, _field, scans, _returns = scanner_and_field
        button = QPushButton("Action")
        button.show()
        button.activateWindow()
        QTest.qWaitForWindowActive(button)
        button.setFocus()

        try:
            for char in "1234":
                key = getattr(Qt.Key, f"Key_{char}")
                QTest.keyClick(button, key)
                QTest.qWait(120)  # slow human typing > 50ms buffer window
            QTest.keyClick(button, Qt.Key.Key_Return)
        finally:
            button.hide()
            button.deleteLater()

        assert scans == []


class TestBarcodeScannerLifecycleAndModifiers:
    """Regression tests for deleted-target crashes, modifier keys, and modal scan handling (#1100)."""

    def test_issue_1100_win_key_after_deleted_button_does_not_crash(self, scanner_and_field):
        """Pressing Win/Meta after a focused QPushButton is deleted must not raise RuntimeError."""
        from PyQt6.QtWidgets import QVBoxLayout, QWidget

        _scanner, _field, scans, _returns = scanner_and_field
        window = QWidget()
        layout = QVBoxLayout(window)
        button = QPushButton("Close", window)
        layout.addWidget(button)
        window.show()
        window.activateWindow()
        QTest.qWaitForWindowActive(window)
        button.setFocus()

        # Simulate pressing Win/Meta on the button before deleting it
        QTest.keyClick(button, Qt.Key.Key_Meta)
        button.setParent(None)
        button.deleteLater()
        QApplication.processEvents()
        QApplication.processEvents()

        # Pressing Win/Meta or scanning on another widget must not crash on deleted button ref
        window.setFocus()
        QTest.keyClick(window, Qt.Key.Key_Meta)
        QTest.keyClicks(window, "4791234567890")
        QTest.keyClick(window, Qt.Key.Key_Return)

        window.hide()
        window.deleteLater()
        assert scans == ["4791234567890"]

    def test_issue_1100_modifier_chords_and_control_chars_not_buffered(self, scanner_and_field):
        """Ctrl/Alt/Meta chords, Escape, Backspace, and auto-repeat must never pollute the buffer."""
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QKeyEvent

        scanner, _field, scans, _returns = scanner_and_field
        button = QPushButton("Action")
        button.show()
        button.activateWindow()
        QTest.qWaitForWindowActive(button)
        button.setFocus()
        try:
            QTest.keyClick(button, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(button, Qt.Key.Key_A, Qt.KeyboardModifier.AltModifier)
            QTest.keyClick(button, Qt.Key.Key_L, Qt.KeyboardModifier.MetaModifier)
            QTest.keyClick(button, Qt.Key.Key_Escape)
            QTest.keyClick(button, Qt.Key.Key_Backspace)
            # Auto-repeat event should be ignored
            rep = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_9, Qt.KeyboardModifier.NoModifier, "9", True)
            QApplication.sendEvent(button, rep)
            assert scanner.buffer == ""
            QTest.keyClick(button, Qt.Key.Key_Return)
            assert scans == []
        finally:
            button.hide()
            button.deleteLater()

    def test_issue_1100_modal_with_accepts_scans_routes_scan_and_non_scan_modal_does_not_leak(self, scanner_and_field):
        """Scan-capable modals route barcode_scanned; non-scan modals never leak buffer after close."""
        scanner, _field, scans, _returns = scanner_and_field

        # 1. Modal declaring accepts_scans = True
        scan_modal = QDialog()
        scan_modal.accepts_scans = True
        scan_modal.setModal(True)
        btn_s = QPushButton("Focus", scan_modal)
        scan_modal.show()
        scan_modal.activateWindow()
        QTest.qWaitForWindowActive(scan_modal)
        btn_s.setFocus()
        try:
            QTest.keyClicks(btn_s, "4790001112223")
            QTest.keyClick(btn_s, Qt.Key.Key_Return)
        finally:
            scan_modal.hide()
            scan_modal.deleteLater()
        assert scans == ["4790001112223"]

        # 2. Non-scan modal does not leak buffered chars when closed before Enter
        scans.clear()
        plain_modal = QDialog()
        plain_modal.setModal(True)
        btn_p = QPushButton("OK", plain_modal)
        plain_modal.show()
        plain_modal.activateWindow()
        QTest.qWaitForWindowActive(plain_modal)
        btn_p.setFocus()
        QTest.keyClicks(btn_p, "999888")
        plain_modal.close()
        plain_modal.deleteLater()
        QApplication.processEvents()
        assert scanner.buffer == ""
        assert scans == []


def test_issue_1123_shift_inside_mixed_case_scan_preserves_prefix(scanner_and_field):
    """Z03: keyboard-wedge scanners send a separate Shift press for uppercase letters."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QKeyEvent

    _, field, scans, _ = scanner_and_field
    field.setReadOnly(True)
    QTest.keyClicks(field, "123")
    QTest.keyPress(field, Qt.Key.Key_Shift)
    QApplication.sendEvent(field, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.ShiftModifier, "A"))
    QTest.keyRelease(field, Qt.Key.Key_Shift)
    QTest.keyClicks(field, "b456")
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert scans == ["123Ab456"]


def test_issue_1123_ctrl_shortcut_interrupts_scan(scanner_and_field):
    _, field, scans, _ = scanner_and_field
    field.setReadOnly(True)
    QTest.keyClicks(field, "123")
    QTest.keyClick(field, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert scans == []


def test_issue_1123_repeated_digits_in_same_millisecond_are_distinct(scanner_and_field):
    """Z04: two separate presses may have identical nonzero device timestamps."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QKeyEvent

    class SameTickPress(QKeyEvent):
        def timestamp(self):
            return 101

    _, field, scans, _ = scanner_and_field
    field.setReadOnly(True)
    for digit in "12234":
        QApplication.sendEvent(
            field, SameTickPress(QEvent.Type.KeyPress, ord(digit), Qt.KeyboardModifier.NoModifier, digit)
        )
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert scans == ["12234"]


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_issue_1123_shift_enter_shortcut_interrupts_scan(scanner_and_field, table_with_enter_shortcut, key):
    scanner, _, scans, _ = scanner_and_field
    table, _ = table_with_enter_shortcut
    fired = []
    shortcut = QShortcut(QKeySequence(Qt.KeyboardModifier.ShiftModifier | key), table)
    shortcut.activated.connect(lambda: fired.append(True))

    QTest.keyClicks(table, "123")
    QTest.keyClick(table, key, Qt.KeyboardModifier.ShiftModifier)

    assert fired == [True]
    assert scans == []
    assert scanner.buffer == ""
