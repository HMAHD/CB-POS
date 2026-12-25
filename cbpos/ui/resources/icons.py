from functools import lru_cache

import qtawesome as qta
from PyQt6.QtCore import QRect, QSize, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QAbstractButton, QApplication


@lru_cache(maxsize=256)
def _cached_qta_icon(icon_name: str, color_hex: str) -> QIcon:
    """Cached instantiation of QIcon via qtawesome."""
    return qta.icon(icon_name, color=color_hex)


def _render_padded_button_icon(icon_name: str, color_hex: str, size: int, gap: int) -> QIcon:
    """Render a 2x HiDPI icon with transparent trailing horizontal gap."""
    safe_size = max(size, 1)
    base_icon = (
        _cached_qta_icon(icon_name, color_hex)
        if QApplication.instance() is not None
        else qta.icon(icon_name, color=color_hex)
    )
    if gap <= 0:
        return base_icon
    dpr = 2
    src = base_icon.pixmap(safe_size * dpr, safe_size * dpr)
    canvas = QPixmap((safe_size + gap) * dpr, safe_size * dpr)
    canvas.fill(Qt.GlobalColor.transparent)
    canvas.setDevicePixelRatio(float(dpr))
    painter = QPainter(canvas)
    try:
        painter.drawPixmap(QRect(0, 0, safe_size, safe_size), src)
    finally:
        painter.end()
    return QIcon(canvas)


@lru_cache(maxsize=256)
def _cached_button_icon(icon_name: str, color_hex: str, size: int, gap: int) -> QIcon:
    """Cached HiDPI button QIcon with trailing horizontal gap."""
    return _render_padded_button_icon(icon_name, color_hex, size, gap)


class Icons:
    """
    Centralized icon management using FontAwesome via qtawesome.
    """

    # Navigation
    DASHBOARD = "fa5s.tachometer-alt"
    SALES = "fa5s.shopping-cart"
    INVENTORY = "fa5s.boxes"
    REPORTS = "fa5s.chart-line"
    CUSTOMERS = "fa5s.users"
    USERS = "fa5s.user-shield"
    HISTORY = "fa5s.history"
    SETTINGS = "fa5s.cog"
    LOGOUT = "fa5s.sign-out-alt"
    PURCHASE = "fa5s.truck"
    PRICE_LIST = "fa5s.tags"
    PROMOTION = "fa5s.bullhorn"
    DOCUMENTS = "fa5s.folder-open"
    CREDIT_BOOK = "fa5s.book"
    STOCK_TAKE = "fa5s.clipboard-check"
    ADMIN_TOOLS = "fa5s.toolbox"
    CUSTOMER = "fa5s.user-circle"
    POINTS = "fa5s.star"
    STAR_FILLED = "fa5s.star"
    STAR_OUTLINE = "fa5.star"
    REORDER = "fa5s.dolly"
    WARRANTY = "fa5s.shield-alt"
    FEATURES = "fa5s.sliders-h"

    # Shop Types (#942)
    GROCERY = "fa5s.shopping-basket"
    PHARMACY = "fa5s.pills"
    HARDWARE = "fa5s.tools"
    CLOTHING = "fa5s.tshirt"
    PHONE = "fa5s.mobile-alt"
    BOOKSHOP = "fa5s.book-open"
    BAKERY = "fa5s.bread-slice"
    STORE = "fa5s.store"

    # Actions
    BACK = "fa5s.arrow-left"
    ADD = "fa5s.plus"
    EDIT = "fa5s.edit"
    DELETE = "fa5s.trash"
    SAVE = "fa5s.save"
    CANCEL = "fa5s.times"
    SEARCH = "fa5s.search"
    SEARCH_BARCODE = "fa5s.barcode"
    SEARCH_CODE = "fa5s.hashtag"
    SEARCH_NAME = "fa5s.font"
    PRINT = "fa5s.print"
    PAY = "fa5s.money-bill-wave"
    HOLD = "fa5s.hand-paper"
    RECALL = "fa5s.history"
    VOID = "fa5s.ban"
    DRAWER = "fa5s.cash-register"
    NOTE = "fa5s.sticky-note"
    PERCENT = "fa5s.percent"
    QTY = "fa5s.sort-numeric-up"

    # Status
    SUCCESS = "fa5s.check-circle"
    WARNING = "fa5s.exclamation-triangle"
    ERROR = "fa5s.times-circle"
    INFO = "fa5s.info-circle"

    @staticmethod
    def get(name: str, color: str | None = None) -> QIcon:
        """Helper to get QIcon with specific color, memoized via LRU cache."""
        resolved_color = color if color is not None else "white"
        if QApplication.instance() is not None:
            return _cached_qta_icon(name, resolved_color)
        return qta.icon(name, color=resolved_color)

    @classmethod
    def button_icon(
        cls,
        name: str,
        color: str | None = None,
        *,
        size: int = 18,
        gap: int = 6,
    ) -> tuple[QIcon, QSize]:
        """Return a HiDPI-padded ``(QIcon, QSize)`` pair with trailing icon-to-text gap (#1082)."""
        resolved_color = color if color is not None else "white"
        safe_size = max(size, 1)
        safe_gap = max(gap, 0)
        icon_size = QSize(safe_size + safe_gap, safe_size)
        if QApplication.instance() is not None:
            return _cached_button_icon(name, resolved_color, safe_size, safe_gap), icon_size
        return _render_padded_button_icon(name, resolved_color, safe_size, safe_gap), icon_size

    @classmethod
    def apply_button_icon(
        cls,
        btn: QAbstractButton,
        name: str,
        color: str | None = None,
        *,
        size: int = 18,
        gap: int = 6,
    ) -> None:
        """Apply a HiDPI-padded icon AND matching ``iconSize`` so Qt preserves the gap (#1082)."""
        icon, icon_size = cls.button_icon(name, color, size=size, gap=gap)
        btn.setIcon(icon)
        btn.setIconSize(icon_size)

    @classmethod
    def clear_cache(cls) -> None:
        """Clear cached QIcon instances (e.g. on theme switch)."""
        _cached_qta_icon.cache_clear()
        _cached_button_icon.cache_clear()
