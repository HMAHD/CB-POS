from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

from cbpos.i18n import _t, register_language_callback


class OrderBar(QWidget):
    """
    A horizontal bar displaying active orders (Held Bills) as tabs.
    Implements 'Database-First' switching:
    - Switching tabs holds the current cart and recalls the target.
    """

    tab_switched = pyqtSignal(int)  # Emits suspended_id
    new_tab_requested = pyqtSignal()  # Request to clear current and start new

    def __init__(self, parent=None):
        """Build the bar and populate it with the currently held bills."""
        super().__init__(parent)
        self.setFixedHeight(60)
        self.setObjectName("OrderBar")
        self._active_bill_id: int | None = None  # Currently active (recalled) bill ID
        self._load_gen: int = 0
        self._destroyed_flag = [False]

        from cbpos.core.utils.destroy_hooks import call_on_destroyed

        def _mark_destroyed(flag):
            flag[0] = True

        call_on_destroyed(self, _mark_destroyed, self._destroyed_flag)

        self.init_ui()
        self.refresh_tabs()

        register_language_callback(self.retranslate_ui, owner=self)

    def init_ui(self):
        """Lay out the title label, scrollable tab strip, and new-order button."""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(10)

        # 1. Label -- always exactly as wide as its (translated) text, so
        # a long label like Sinhala "ඇණවුම් කළමනාකරණය" can never be
        # squeezed into, or run under, the order tabs beside it (#588).
        self.lbl_title = QLabel()
        self.lbl_title.setProperty("class", "muted")
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.lbl_title)

        # 2. Scroll Area for Tabs
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setProperty("class", "transparent")
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.tabs_container = QWidget()
        self.tabs_layout = QHBoxLayout(self.tabs_container)
        self.tabs_layout.setContentsMargins(0, 0, 0, 0)
        self.tabs_layout.setSpacing(5)

        self.scroll_area.setWidget(self.tabs_container)
        # The tab strip takes (and gives up) all the spare width; the label
        # and the "+" button keep their own size.
        layout.addWidget(self.scroll_area, 1)

        # 3. New Order Button (+)
        self.btn_new = QPushButton()
        self.btn_new.setFixedSize(50, 40)
        self.btn_new.setProperty("class", "primary")
        self.btn_new.clicked.connect(self.new_tab_requested.emit)
        layout.addWidget(self.btn_new)

        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """Update all translatable widget text (called on language change)."""
        self.lbl_title.setText(_t("orders.title"))
        self.btn_new.setText(_t("orders.new_order"))
        # Refresh tabs to re-translate "Current" label
        self.refresh_tabs()

    def set_active_bill(self, bill_id: int | None) -> None:
        """Track which bill is currently loaded in the cart."""
        self._active_bill_id = bill_id

    def _clear_tabs_with_current(self) -> None:
        """Clear tabs and add the active Current tab."""
        while self.tabs_layout.count():
            item = self.tabs_layout.takeAt(0)
            if item.widget():
                item.widget().setParent(None)

        if self._active_bill_id is not None:
            current_label = _t("orders.current_with_id", id=self._active_bill_id)
        else:
            current_label = _t("orders.current")
        btn_current = QPushButton(current_label)
        btn_current.setFixedHeight(40)
        btn_current.setCheckable(True)
        btn_current.setChecked(True)
        btn_current.setProperty("class", "accent")
        btn_current.setObjectName("ActiveOrderTab")
        btn_current.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tabs_layout.addWidget(btn_current)

    def refresh_tabs(self):
        """Fetch held bills off the UI thread and rebuild tabs."""
        from cbpos.ui.workers import OrderBarLoadWorker, start_background_job

        self._load_gen += 1
        gen = self._load_gen
        worker = OrderBarLoadWorker(gen)
        worker.finished_result.connect(self._on_held_bills_loaded)
        start_background_job(worker)

    def _on_held_bills_loaded(self, gen: int, held_bills: list, error: str) -> None:
        if self._destroyed_flag[0] or gen != self._load_gen:
            return
        if error:
            import logging

            logging.getLogger(__name__).warning("Failed to load held bills for order bar: %s", error)
            return
        self._clear_tabs_with_current()
        for bill in held_bills or []:
            time_str = bill.timestamp.strftime("%H:%M")
            label = f"#{bill.id} {time_str}"
            if bill.note:
                label += f" - {bill.note}"

            btn = QPushButton(label)
            btn.setFixedHeight(40)
            btn.setCheckable(True)
            btn.setProperty("class", "accent")
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda checked, bid=bill.id: self.tab_switched.emit(bid))
            self.tabs_layout.addWidget(btn)

        self.tabs_layout.addStretch()
