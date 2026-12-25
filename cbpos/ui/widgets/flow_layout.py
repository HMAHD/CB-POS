"""A layout that lays widgets out in a row and wraps onto more rows when narrow."""

from PyQt6.QtCore import QPoint, QRect, QSize, Qt
from PyQt6.QtWidgets import QLayout, QLayoutItem, QWidget


class FlowLayout(QLayout):
    """Row of widgets that wraps onto more rows instead of squeezing them.

    Each widget always gets its full size hint, so a button never shrinks
    below its label. When the row doesn't fit, the remaining widgets move
    to a new row, and the layout reports the taller height via
    ``heightForWidth`` so the parent makes room (#611). Rows hug the left
    edge by default, or the right edge with ``align_right=True``.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        spacing: int = 8,
        align_right: bool = False,
        stretch_items: bool = False,
        space_between: bool = False,
    ) -> None:
        """Create the layout with the given gap between widgets and between rows."""
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._align_right = align_right
        self._stretch_items = stretch_items
        self._space_between = space_between
        self.setSpacing(spacing)

    # -- QLayout item bookkeeping ------------------------------------

    def addItem(self, item: QLayoutItem) -> None:
        """Append an item (called by addWidget)."""
        self._items.append(item)

    def count(self) -> int:
        """Number of items in the layout."""
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        """Item at index, or None."""
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        """Remove and return the item at index, or None."""
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    # -- Sizing --------------------------------------------------------

    def expandingDirections(self) -> Qt.Orientation:
        """Never ask for more space than the widgets need."""
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        """Height depends on how many rows the width allows."""
        return True

    def heightForWidth(self, width: int) -> int:
        """Height needed to show every widget at this width."""
        return self._do_layout(QRect(0, 0, width, 0), apply=False)

    def sizeHint(self) -> QSize:
        """Everything on a single row."""
        items = self._visible_items()
        width = sum(i.sizeHint().width() for i in items) + self.spacing() * max(len(items) - 1, 0)
        height = max((i.sizeHint().height() for i in items), default=0)
        return self._with_margins(QSize(width, height))

    def minimumSize(self) -> QSize:
        """The widest single widget (or wrapped child minimum): narrower than that would clip it."""
        size = QSize()
        for item in self._visible_items():
            item_min = item.minimumSize() if item.hasHeightForWidth() else item.sizeHint()
            size = size.expandedTo(item_min)
        return self._with_margins(size)

    def setGeometry(self, rect: QRect) -> None:
        """Place the widgets inside rect."""
        super().setGeometry(rect)
        self._do_layout(rect, apply=True)

    # -- Internals -----------------------------------------------------

    def _visible_items(self) -> list[QLayoutItem]:
        return [i for i in self._items if i.widget() is None or not i.widget().isHidden()]

    def _item_size_for_width(self, item: QLayoutItem, available_width: int) -> QSize:
        hint = item.sizeHint()
        if item.hasHeightForWidth() and available_width > 0 and hint.width() > available_width:
            return QSize(available_width, item.heightForWidth(available_width))
        return hint

    def _with_margins(self, size: QSize) -> QSize:
        m = self.contentsMargins()
        return QSize(size.width() + m.left() + m.right(), size.height() + m.top() + m.bottom())

    def _do_layout(self, rect: QRect, apply: bool) -> int:
        """Split the widgets into rows that fit rect's width, and place them if apply.

        Returns the total height used, margins included.
        """
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        gap = self.spacing()

        rows: list[list[tuple[QLayoutItem, QSize]]] = []
        row_width = 0
        for item in self._visible_items():
            hint = self._item_size_for_width(item, area.width())
            w = hint.width()
            if rows and rows[-1] and row_width + gap + w <= area.width():
                rows[-1].append((item, hint))
                row_width += gap + w
            else:
                rows.append([(item, hint)])
                row_width = w

        y = area.y()
        for index, row in enumerate(rows):
            if index:
                y += gap
            row_height = max(hint.height() for _item, hint in row)
            width = sum(hint.width() for _item, hint in row) + gap * (len(row) - 1)
            extra = max(area.width() - width, 0)
            if self._stretch_items and row and area.width() > 0:
                equal_space = max(area.width() - gap * (len(row) - 1), 0)
                equal_w = equal_space // len(row)
                equal_rem = equal_space % len(row)
                if all(hint.width() <= equal_w for _item, hint in row):
                    x = area.x()
                    for col_idx, (item, hint) in enumerate(row):
                        w = equal_w + (1 if col_idx < equal_rem else 0)
                        if apply:
                            item.setGeometry(
                                QRect(QPoint(x, y + (row_height - hint.height()) // 2), QSize(w, hint.height()))
                            )
                        x += w + gap
                else:
                    base_add = extra // len(row)
                    rem = extra % len(row)
                    x = area.x()
                    for col_idx, (item, hint) in enumerate(row):
                        add_w = base_add + (1 if col_idx < rem else 0)
                        w = hint.width() + add_w
                        if apply:
                            item.setGeometry(
                                QRect(QPoint(x, y + (row_height - hint.height()) // 2), QSize(w, hint.height()))
                            )
                        x += w + gap
            elif self._space_between and len(row) >= 2 and extra > 0:
                step_extra = extra // (len(row) - 1)
                step_rem = extra % (len(row) - 1)
                x = area.x()
                for col_idx, (item, hint) in enumerate(row):
                    if apply:
                        item.setGeometry(QRect(QPoint(x, y + (row_height - hint.height()) // 2), hint))
                    x += (
                        hint.width()
                        + gap
                        + (step_extra + (1 if col_idx < step_rem else 0) if col_idx < len(row) - 1 else 0)
                    )
            else:
                x = area.x() + (extra if self._align_right else 0)
                for item, hint in row:
                    if apply:
                        item.setGeometry(QRect(QPoint(x, y + (row_height - hint.height()) // 2), hint))
                    x += hint.width() + gap
            y += row_height
        return y - rect.y() + m.bottom()
