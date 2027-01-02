import logging

from PyQt6.QtCore import QRect, QSize, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtPrintSupport import QPrinterInfo
from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyleOptionToolButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cbpos.core.constants.features import ShopTypes
from cbpos.core.constants.hardware import PrinterType
from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t
from cbpos.ui.dialogs.admin_pin_dialog import validate_pin
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS
from cbpos.ui.widgets.wheel_guard import install_wheel_guard

logger = logging.getLogger(__name__)


class ShopTypeTileButton(QToolButton):
    """QToolButton tile that wraps long localized shop-type labels without clipping."""

    def __init__(self, parent=None):
        """Initialize a checkable shop-type tile with wrapped label rendering."""
        super().__init__(parent)
        self._tile_inner_padding = 12
        self._tile_spacing = 6
        self._tile_text_width = 110

    def set_text_width_hint(self, width: int) -> None:
        """Record the available text width used to compute wrapped tile height."""
        self._tile_text_width = max(60, width)
        self.updateGeometry()

    def _wrapped_text_rect(self, width: int) -> QRect:
        text = self.text() or ""
        return self.fontMetrics().boundingRect(
            QRect(0, 0, max(40, width), 1000),
            Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
            text,
        )

    def sizeHint(self) -> QSize:
        """Return size accommodating the icon plus full wrapped label text."""
        text_rect = self._wrapped_text_rect(self._tile_text_width)
        icon_h = self.iconSize().height() if not self.icon().isNull() else 0
        min_w = max(110, self._tile_text_width + self._tile_inner_padding * 2)
        min_h = max(88, self._tile_inner_padding * 2 + icon_h + self._tile_spacing + text_rect.height() + 4)
        return QSize(min_w, min_h)

    def minimumSizeHint(self) -> QSize:
        """Ensure layouts never crush the wrapped label vertically."""
        return self.sizeHint()

    def paintEvent(self, event) -> None:
        """Paint QSS button chrome, centered icon, wrapped label, and checked mark."""
        opt = QStyleOptionToolButton()
        self.initStyleOption(opt)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.style().drawComplexControl(QStyle.ComplexControl.CC_ToolButton, opt, painter, self)

        pad = self._tile_inner_padding
        rect = self.rect().adjusted(pad, pad, -pad, -pad)
        icon_size = self.iconSize()
        text_w = max(40, rect.width())
        text_h = self._wrapped_text_rect(text_w).height()
        total_h = icon_size.height() + self._tile_spacing + text_h
        top = rect.top() + max(0, (rect.height() - total_h) // 2)

        if not self.icon().isNull():
            icon_x = rect.left() + (rect.width() - icon_size.width()) // 2
            mode = opt.state & QStyle.StateFlag.State_Enabled
            self.icon().paint(
                painter,
                QRect(icon_x, top, icon_size.width(), icon_size.height()),
                Qt.AlignmentFlag.AlignCenter,
                mode=self.icon().Mode.Normal if mode else self.icon().Mode.Disabled,
            )

        text_rect = QRect(
            rect.left(),
            top + icon_size.height() + self._tile_spacing,
            rect.width(),
            rect.bottom() - (top + icon_size.height() + self._tile_spacing) + 1,
        )
        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])
        painter.setPen(QColor(tokens["TEXT"] if self.isChecked() else tokens["TEXT_SOFT"]))
        painter.setFont(self.font())
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            self.text(),
        )

        # Clear non-color selected marker in the top-right corner
        if self.isChecked():
            badge_r = 9
            cx = self.width() - badge_r - 8
            cy = badge_r + 8
            painter.setBrush(QColor(tokens["ACCENT"]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRect(cx - badge_r, cy - badge_r, badge_r * 2, badge_r * 2))
            painter.setPen(QColor(tokens["ON_ACCENT"]))
            check_font = painter.font()
            check_font.setBold(True)
            if check_font.pointSize() > 0:
                check_font.setPointSize(max(7, check_font.pointSize() - 2))
            elif check_font.pixelSize() > 0:
                check_font.setPixelSize(max(9, check_font.pixelSize() - 2))
            painter.setFont(check_font)
            painter.drawText(
                QRect(cx - badge_r, cy - badge_r, badge_r * 2, badge_r * 2),
                Qt.AlignmentFlag.AlignCenter,
                "✓",
            )
        painter.end()


class SetupWizard(QDialog):
    """First-run setup wizard for new CB-POS installations."""

    def __init__(self, parent=None, ask_admin_pin: bool = True):
        """Build the wizard, starting on step 1 (shop information)."""
        super().__init__(parent)
        self.ask_admin_pin = ask_admin_pin
        self.admin_pin: str | None = None
        self.selected_shop_type: str = ShopTypes.GROCERY
        self.setWindowTitle(_t("setup_wizard.title"))
        self.setMinimumSize(640, 520)
        self.resize(640, 520)
        self.setObjectName("SetupWizard")
        self.init_ui()
        install_wheel_guard(self)  # hover + wheel scrolls, never changes a field (#598)

    def init_ui(self):
        """Build the three stacked pages (shop info, hardware, admin PIN) and navigation buttons."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 30, 40, 30)
        layout.setSpacing(20)

        # Title
        self.lbl_title = QLabel("")
        self.lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_title.setObjectName("WizardTitle")
        layout.addWidget(self.lbl_title)

        # Step indicator
        self.lbl_step = QLabel("")
        self.lbl_step.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_step.setProperty("class", "muted")
        layout.addWidget(self.lbl_step)

        # Stacked pages
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

        # Step 1: Shop Information
        self.page_shop = QWidget()
        shop_layout = QVBoxLayout(self.page_shop)
        self.shop_form = QFormLayout()
        self.shop_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.shop_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.shop_form.setVerticalSpacing(15)
        self.shop_form.setHorizontalSpacing(20)

        self.input_shop_name = QLineEdit()
        self.input_shop_name.setPlaceholderText(_t("setup_wizard.shop_name_placeholder"))

        self.input_address = QLineEdit()
        self.input_address.setPlaceholderText(_t("setup_wizard.address_placeholder"))

        self.input_phone = QLineEdit()
        self.input_phone.setPlaceholderText(_t("setup_wizard.phone_placeholder"))

        self.input_vat = QLineEdit()
        self.input_vat.setPlaceholderText(_t("setup_wizard.vat_placeholder"))

        self.shop_form.addRow(_t("setup_wizard.shop_name"), self.input_shop_name)
        self.shop_form.addRow(_t("setup_wizard.address"), self.input_address)
        self.shop_form.addRow(_t("setup_wizard.phone"), self.input_phone)
        self.shop_form.addRow(_t("setup_wizard.vat_number"), self.input_vat)

        shop_layout.addLayout(self.shop_form)
        shop_layout.addStretch()
        self.stack.addWidget(self.page_shop)

        # Step 2: Shop Type
        self.page_preset = QWidget()
        preset_layout = QVBoxLayout(self.page_preset)
        preset_layout.setContentsMargins(10, 10, 10, 10)
        preset_layout.setSpacing(14)

        self.lbl_preset_title = QLabel(_t("setup_wizard.shop_type_title"))
        self.lbl_preset_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = self.lbl_preset_title.font()
        font.setPointSize(font.pointSize() + 2)
        font.setBold(True)
        self.lbl_preset_title.setFont(font)
        preset_layout.addWidget(self.lbl_preset_title)

        self.lbl_preset_subtitle = QLabel(_t("setup_wizard.shop_type_subtitle"))
        self.lbl_preset_subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preset_subtitle.setProperty("class", "muted")
        self.lbl_preset_subtitle.setWordWrap(True)
        preset_layout.addWidget(self.lbl_preset_subtitle)

        self._shop_type_order = [
            (ShopTypes.GROCERY, Icons.GROCERY),
            (ShopTypes.PHARMACY, Icons.PHARMACY),
            (ShopTypes.HARDWARE, Icons.HARDWARE),
            (ShopTypes.CLOTHING, Icons.CLOTHING),
            (ShopTypes.PHONE_ELECTRONICS, Icons.PHONE),
            (ShopTypes.BOOKSHOP, Icons.BOOKSHOP),
            (ShopTypes.BAKERY, Icons.BAKERY),
            (ShopTypes.OTHER, Icons.STORE),
        ]
        self._shop_type_cols = 4

        self.shop_type_scroll = QScrollArea()
        self.shop_type_scroll.setWidgetResizable(True)
        self.shop_type_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.shop_type_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._shop_type_container = QWidget()
        self.shop_type_grid = QGridLayout(self._shop_type_container)
        self.shop_type_grid.setContentsMargins(2, 2, 2, 2)
        self.shop_type_grid.setSpacing(12)

        self.btn_group_shop_types = QButtonGroup(self)
        self.btn_group_shop_types.setExclusive(True)
        self.shop_type_buttons: dict[str, QToolButton] = {}

        for st_name, icon_name in self._shop_type_order:
            btn = ShopTypeTileButton()
            btn.setObjectName("ShopTypeTile")
            btn.setCheckable(True)
            btn.setIcon(Icons.get(icon_name))
            btn.setIconSize(QSize(34, 34))
            btn.setText(_t(f"presets.shop_type.{st_name}"))
            btn.setToolTip(_t(f"presets.shop_type.{st_name}_desc"))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            btn.setMinimumSize(110, 88)
            btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            btn.clicked.connect(lambda checked=False, s=st_name: self.select_shop_type(s))

            self.btn_group_shop_types.addButton(btn)
            self.shop_type_buttons[st_name] = btn

        self.shop_type_scroll.setWidget(self._shop_type_container)
        preset_layout.addWidget(self.shop_type_scroll, 1)
        self._relayout_shop_type_grid()
        self.stack.addWidget(self.page_preset)

        # Select default
        self.select_shop_type(ShopTypes.GROCERY)

        # Step 3: Hardware
        self.page_hardware = QWidget()
        hw_layout = QVBoxLayout(self.page_hardware)
        self.hw_form = QFormLayout()
        self.hw_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.hw_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.hw_form.setVerticalSpacing(15)
        self.hw_form.setHorizontalSpacing(20)

        # Only real printer names carry data -- the "none detected" filler
        # used to be saved as if it were a printer.
        system_printers = QPrinterInfo.availablePrinterNames()

        # Same connection choice as Settings -> Hardware, saved to the same
        # printer_type / printer_path keys the print driver reads (#622).
        self.combo_printer_type = QComboBox()
        for p_type, key in zip(PrinterType.REAL, ("conn_win32", "conn_network", "conn_usb"), strict=True):
            self.combo_printer_type.addItem(_t(f"settings.hardware.{key}"), p_type)

        self.combo_receipt_printer = QComboBox()
        self.combo_receipt_printer.addItem(_t("setup_wizard.printer_none"), None)
        for p in system_printers:
            self.combo_receipt_printer.addItem(p, p)
        if not system_printers:
            self.combo_receipt_printer.addItem(_t("setup_wizard.none_detected"), None)

        self.input_printer_ip = QLineEdit()
        self.input_printer_ip.setPlaceholderText(_t("settings.hardware.printer_ip_placeholder"))
        self.input_usb_id = QLineEdit()
        self.input_usb_id.setPlaceholderText(_t("settings.hardware.usb_id_placeholder"))

        self.combo_a4_printer = QComboBox()
        self.combo_a4_printer.addItem(_t("setup_wizard.printer_none"), None)
        for p in system_printers or [_t("setup_wizard.none_detected")]:
            self.combo_a4_printer.addItem(p, p if system_printers else None)

        self.combo_paper_width = QComboBox()
        self.combo_paper_width.addItem(_t("setup_wizard.paper_80mm"), "80mm")
        self.combo_paper_width.addItem(_t("setup_wizard.paper_58mm"), "58mm")

        self.hw_form.addRow(_t("settings.hardware.connection_type"), self.combo_printer_type)
        self.hw_form.addRow(_t("setup_wizard.receipt_printer"), self.combo_receipt_printer)
        self.hw_form.addRow(_t("settings.hardware.printer_ip"), self.input_printer_ip)
        self.hw_form.addRow(_t("settings.hardware.usb_id"), self.input_usb_id)
        self.hw_form.addRow(_t("setup_wizard.a4_printer"), self.combo_a4_printer)
        self.combo_printer_type.currentIndexChanged.connect(self._update_connection_fields)
        self._update_connection_fields()
        self.hw_form.addRow(_t("setup_wizard.paper_width"), self.combo_paper_width)

        hw_layout.addLayout(self.hw_form)
        hw_layout.addStretch()
        self.stack.addWidget(self.page_hardware)

        # Step 3: Security
        self.page_security = QWidget()
        sec_layout = QVBoxLayout(self.page_security)
        self.sec_form = QFormLayout()
        self.sec_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.sec_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.sec_form.setVerticalSpacing(15)
        self.sec_form.setHorizontalSpacing(20)

        self.lbl_sec_info = QLabel("")
        self.lbl_sec_info.setProperty("class", "muted")
        self.lbl_sec_info.setWordWrap(True)
        sec_layout.addWidget(self.lbl_sec_info)

        self.input_pin = QLineEdit()
        self.input_pin.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_pin.setPlaceholderText(_t("setup_wizard.pin_placeholder"))
        self.input_pin.setMaxLength(6)

        self.input_pin_confirm = QLineEdit()
        self.input_pin_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_pin_confirm.setPlaceholderText(_t("setup_wizard.pin_confirm_placeholder"))
        self.input_pin_confirm.setMaxLength(6)

        self.sec_form.addRow(_t("setup_wizard.admin_pin"), self.input_pin)
        self.sec_form.addRow(_t("setup_wizard.confirm_pin"), self.input_pin_confirm)

        sec_layout.addLayout(self.sec_form)
        sec_layout.addStretch()
        if self.ask_admin_pin:
            self.stack.addWidget(self.page_security)

        # Navigation buttons
        nav_layout = QHBoxLayout()
        nav_layout.setSpacing(15)

        self.btn_back = QPushButton("")
        self.btn_back.setFixedSize(120, 40)
        self.btn_back.setObjectName("BtnCancel")
        self.btn_back.clicked.connect(self.go_back)
        self.btn_back.setVisible(False)

        nav_layout.addWidget(self.btn_back)
        nav_layout.addStretch()

        self.btn_next = QPushButton("")
        self.btn_next.setFixedSize(120, 40)
        self.btn_next.setObjectName("BtnSave")
        self.btn_next.clicked.connect(self.go_next)

        self.btn_cancel = QPushButton("")
        self.btn_cancel.setFixedSize(120, 40)
        self.btn_cancel.setObjectName("BtnCancel")
        self.btn_cancel.clicked.connect(self.reject)

        nav_layout.addWidget(self.btn_cancel)
        nav_layout.addWidget(self.btn_next)

        layout.addLayout(nav_layout)

        # Apply translations
        self.retranslate_ui()

    @property
    def shop_type(self) -> str:
        """The currently selected shop type preset."""
        return self.selected_shop_type

    def select_shop_type(self, shop_type: str) -> None:
        """Select a shop type preset and update button check states."""
        if shop_type in self.shop_type_buttons:
            self.selected_shop_type = shop_type
            btn = self.shop_type_buttons[shop_type]
            if not btn.isChecked():
                btn.setChecked(True)

    def _choose_shop_type_columns(self, available_width: int) -> int:
        """Choose 4, 3, 2, or 1 columns so every localized shop-type name fits cleanly."""
        spacing = self.shop_type_grid.spacing()
        padding = 28
        for cols in (4, 3, 2):
            tile_w = (available_width - spacing * (cols - 1)) // cols
            text_w = tile_w - padding
            if text_w < 90:
                continue
            fits_all = True
            for btn in self.shop_type_buttons.values():
                fm = btn.fontMetrics()
                text = btn.text() or ""
                # Any single unbreakable word wider than text_w requires fewer columns
                if any(fm.horizontalAdvance(word) > text_w for word in text.split()):
                    fits_all = False
                    break
                # Limit wrapping to at most 2 comfortable lines when choosing higher column counts
                wrapped_h = fm.boundingRect(
                    QRect(0, 0, text_w, 1000),
                    Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                    text,
                ).height()
                if wrapped_h > fm.lineSpacing() * 2 + 4:
                    fits_all = False
                    break
            if fits_all:
                return cols
        return 1

    def _relayout_shop_type_grid(self) -> None:
        """Reflow shop-type tiles into a column count suited to current width and label lengths."""
        if not hasattr(self, "shop_type_grid") or not self.shop_type_buttons:
            return
        vp_w = self.shop_type_scroll.viewport().width() if self.shop_type_scroll.isVisible() else 0
        available_w = max(220, vp_w if vp_w > 120 else self.width() - 120)
        cols = self._choose_shop_type_columns(available_w)
        self._shop_type_cols = cols

        while self.shop_type_grid.count():
            self.shop_type_grid.takeAt(0)

        spacing = self.shop_type_grid.spacing()
        tile_w = max(110, (available_w - spacing * (cols - 1)) // cols)
        text_w = max(60, tile_w - 28)

        for idx, (st_name, _icon_name) in enumerate(self._shop_type_order):
            btn = self.shop_type_buttons[st_name]
            if isinstance(btn, ShopTypeTileButton):
                btn.set_text_width_hint(text_w)
            self.shop_type_grid.addWidget(btn, idx // cols, idx % cols)

        for col in range(4):
            self.shop_type_grid.setColumnStretch(col, 1 if col < cols else 0)

    def resizeEvent(self, event) -> None:
        """Reflow shop-type tiles when the wizard is resized."""
        super().resizeEvent(event)
        self._relayout_shop_type_grid()

    def retranslate_ui(self) -> None:
        """Set all translatable text using _t()."""
        self.setWindowTitle(_t("setup_wizard.title"))
        self.lbl_title.setText(_t("setup_wizard.welcome"))
        current = self.stack.currentIndex()
        if self.ask_admin_pin:
            steps = [
                _t("setup_wizard.step1_of_4"),
                _t("setup_wizard.step2_of_4"),
                _t("setup_wizard.step3_of_4"),
                _t("setup_wizard.step4_of_4"),
            ]
        else:
            steps = [
                _t("setup_wizard.step1_of_3"),
                _t("setup_wizard.step2_of_3"),
                _t("setup_wizard.step3_of_3"),
            ]
        if 0 <= current < len(steps):
            self.lbl_step.setText(steps[current])

        if hasattr(self, "lbl_preset_title"):
            self.lbl_preset_title.setText(_t("setup_wizard.shop_type_title"))
        if hasattr(self, "lbl_preset_subtitle"):
            self.lbl_preset_subtitle.setText(_t("setup_wizard.shop_type_subtitle"))
        if hasattr(self, "shop_type_buttons"):
            for st_name, btn in self.shop_type_buttons.items():
                btn.setText(_t(f"presets.shop_type.{st_name}"))
                btn.setToolTip(_t(f"presets.shop_type.{st_name}_desc"))
            self._relayout_shop_type_grid()

        self.lbl_sec_info.setText(_t("setup_wizard.security_info"))
        self.btn_back.setText(_t("setup_wizard.btn_back"))
        is_last = current == 3 if self.ask_admin_pin else current == 2
        self.btn_next.setText(_t("setup_wizard.btn_finish") if is_last else _t("setup_wizard.btn_next"))
        self.btn_cancel.setText(_t("setup_wizard.btn_cancel"))

    def go_next(self):
        """Validate the current step and advance, or run `finish_wizard()` on the last step."""
        current = self.stack.currentIndex()

        if current == 0:
            # Validate shop name
            if not self.input_shop_name.text().strip():
                QMessageBox.warning(self, _t("setup_wizard.required_title"), _t("setup_wizard.shop_name_required"))
                self.input_shop_name.setFocus()
                return
            self.stack.setCurrentIndex(1)
            self.lbl_step.setText(
                _t("setup_wizard.step2_of_4") if self.ask_admin_pin else _t("setup_wizard.step2_of_3")
            )
            self.btn_back.setVisible(True)

        elif current == 1:
            if not self.selected_shop_type:
                QMessageBox.warning(self, _t("setup_wizard.required_title"), _t("setup_wizard.shop_type_required"))
                return
            self.stack.setCurrentIndex(2)
            self.lbl_step.setText(
                _t("setup_wizard.step3_of_4") if self.ask_admin_pin else _t("setup_wizard.step3_of_3")
            )
            self.btn_back.setVisible(True)
            if not self.ask_admin_pin:
                self.btn_next.setText(_t("setup_wizard.btn_finish"))

        elif current == 2:
            error = self._printer_error()
            if error:
                QMessageBox.warning(self, _t("setup_wizard.invalid_title"), error)
                return
            if not self.ask_admin_pin:
                self.finish_wizard()
                return
            self.stack.setCurrentIndex(3)
            self.lbl_step.setText(_t("setup_wizard.step4_of_4"))
            self.btn_next.setText(_t("setup_wizard.btn_finish"))

        elif current == 3:
            # Validate PIN
            pin = self.input_pin.text()
            pin_confirm = self.input_pin_confirm.text()

            err = validate_pin(pin, pin_confirm)
            if err is not None:
                title_key, msg_key = err
                QMessageBox.warning(self, _t(title_key), _t(msg_key))
                if title_key == "setup_wizard.mismatch_title":
                    self.input_pin_confirm.setFocus()
                else:
                    self.input_pin.setFocus()
                return

            self.admin_pin = pin
            self.finish_wizard()

    def _update_connection_fields(self) -> None:
        """Show only the field that belongs to the chosen connection type."""
        p_type = self.combo_printer_type.currentData()
        self.hw_form.setRowVisible(self.combo_receipt_printer, p_type == PrinterType.WIN32)
        self.hw_form.setRowVisible(self.input_printer_ip, p_type == PrinterType.NETWORK)
        self.hw_form.setRowVisible(self.input_usb_id, p_type == PrinterType.USB)

    def printer_target(self) -> tuple[str, str]:
        """The receipt printer chosen on the hardware step.

        Returns:
            (printer_type, printer_path), as Settings -> Hardware saves them;
            a Windows printer with nothing chosen is ("NONE", "").
        """
        p_type = self.combo_printer_type.currentData() or PrinterType.WIN32
        if p_type == PrinterType.NETWORK:
            return p_type, self.input_printer_ip.text().strip()
        if p_type == PrinterType.USB:
            return p_type, self.input_usb_id.text().strip()
        name = self.combo_receipt_printer.currentData() or ""
        return (PrinterType.WIN32, name) if name else (PrinterType.NONE, "")

    def _printer_error(self) -> str:
        """Translated problem with the hardware step's printer fields, or "" if they are fine."""
        from cbpos.infrastructure.hardware.escpos_driver import parse_usb_id

        p_type, p_path = self.printer_target()
        if p_type == PrinterType.NETWORK and not p_path:
            return _t("settings.hardware.ip_required")
        if p_type == PrinterType.USB and parse_usb_id(p_path) is None:
            return _t("settings.hardware.usb_id_invalid")
        return ""

    def go_back(self):
        """Return to the previous step, updating the step label and button text."""
        current = self.stack.currentIndex()
        if current > 0:
            target = current - 1
            self.stack.setCurrentIndex(target)
            if target == 0:
                self.btn_back.setVisible(False)
                self.lbl_step.setText(
                    _t("setup_wizard.step1_of_4") if self.ask_admin_pin else _t("setup_wizard.step1_of_3")
                )
                self.btn_next.setText(_t("setup_wizard.btn_next"))
            elif target == 1:
                self.btn_back.setVisible(True)
                self.lbl_step.setText(
                    _t("setup_wizard.step2_of_4") if self.ask_admin_pin else _t("setup_wizard.step2_of_3")
                )
                self.btn_next.setText(_t("setup_wizard.btn_next"))
            elif target == 2:
                self.btn_back.setVisible(True)
                self.lbl_step.setText(
                    _t("setup_wizard.step3_of_4") if self.ask_admin_pin else _t("setup_wizard.step3_of_3")
                )
                self.btn_next.setText(
                    _t("setup_wizard.btn_finish") if not self.ask_admin_pin else _t("setup_wizard.btn_next")
                )

    def finish_wizard(self):
        """Save all wizard settings."""
        from cbpos.core.services.config_service import ConfigService

        # Save config
        settings = {
            "shop_name": self.input_shop_name.text().strip(),
            "shop_address": self.input_address.text().strip(),
            "shop_phone": self.input_phone.text().strip(),
            "vat_number": self.input_vat.text().strip(),
            "paper_width": self.combo_paper_width.currentData(),
            "shop_type": self.selected_shop_type,
        }

        # Receipt printer: the same keys Settings -> Hardware writes
        p_type, p_path = self.printer_target()
        settings["printer_type"] = p_type
        settings["printer_path"] = p_path
        settings["receipt_printer_name"] = p_path if p_type == PrinterType.WIN32 else ""

        a4_printer = self.combo_a4_printer.currentData()
        if a4_printer is not None:
            settings["a4_printer_name"] = a4_printer

        ConfigService.update_all(settings)
        self.accept()
