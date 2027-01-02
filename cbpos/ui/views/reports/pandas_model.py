"""Qt table model that adapts a pandas DataFrame for display in a QTableView."""

import numbers
from typing import Any

import pandas as pd
from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication

from cbpos.core.reports.base_report import INT, MONEY, NUMERIC_COLUMN_TYPES, QTY
from cbpos.core.services.theme_service import ThemeService
from cbpos.core.utils.formatters import format_number, format_quantity, money_header
from cbpos.i18n import _t
from cbpos.ui.resources.status_colors import PALETTE, status_color

RIGHT_ALIGNED = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
LEFT_ALIGNED = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_HANDLED_ROLES = frozenset(
    {
        Qt.ItemDataRole.DisplayRole,
        Qt.ItemDataRole.TextAlignmentRole,
        Qt.ItemDataRole.FontRole,
        Qt.ItemDataRole.BackgroundRole,
        Qt.ItemDataRole.ForegroundRole,
    }
)


def _is_numeric(value: Any) -> bool:
    """True for a number of any kind -- int, float, Decimal, numpy scalars -- but not a bool (#556)."""
    return isinstance(value, numbers.Number) and not isinstance(value, bool)


def _format_value(value: Any, col_type: str | None) -> str:
    """Display text for one cell, by the column's declared type, else by the value's own type."""
    if col_type == MONEY:
        return format_number(value, 2)
    if col_type == INT:
        return format_number(value, 0)
    if col_type == QTY:
        return format_quantity(value)
    if value is None:
        return ""
    if _is_numeric(value):
        return format_number(value, 0 if isinstance(value, numbers.Integral) else 2)
    return str(value)


class PandasModel(QAbstractTableModel):
    """
    A model to interface a Qt view with pandas dataframe.

    ``render_hints`` lets a report mark up its own data without every
    report type sharing identical, generic styling (#290): which
    columns hold money (formatted via the app's currency formatter
    instead of raw "{:.2f}"), which column/row marks the grand total
    (bold + tinted), and which column carries a directional tag (e.g.
    Inflow/Outflow) mapped to a text color. All keys are optional --
    omitting a key (or the whole dict) renders exactly as before.

    Supported keys:
        columns (dict[str, dict]): per-column ``type`` (money/int/qty/
            percent/date/text) and ``label_key``, see
            ``cbpos.core.reports.base_report.report_columns`` (#556). Typed
            numeric columns right-align with separators; money headers
            carry the currency symbol. Untyped columns fall back to the
            value's own type (any number right-aligns).
        currency_columns (list[str]): legacy shorthand for money columns.
        total_row_column (str): column name whose value identifies a total row.
        total_row_values (list[str]): values in that column marking a total row.
        color_column (str): column name carrying a directional tag.
        color_map (dict[str, str]): tag value -> palette meaning
            (success/danger/warning/info/neutral, theme-aware) or a hex color.
    """

    def __init__(self, data: pd.DataFrame = None, render_hints: dict[str, Any] | None = None):
        """Initialize the model with a DataFrame and optional render hints."""
        super().__init__()
        self._data = data if data is not None else pd.DataFrame()
        self._hints = render_hints or {}
        self._column_types: list[str | None] = []
        self._numeric_columns: set[int] = set()
        self._total_rows: frozenset[int] = frozenset()
        self._color_column_name: Any = None
        self._color_column_idx: int | None = None
        self._color_map: dict[str, str] = {}
        self._font_cache: dict[tuple[bool, bool], QFont] = {}
        self._cached_font_key: str | None = None
        self._cached_accent: tuple[str, QColor] | None = None
        self._rebuild_metadata()

    def _rebuild_metadata(self) -> None:
        """Precompute column types, numeric column indices, total rows, and color lookup."""
        self._column_types = [self._column_type(col_name) for col_name in self._data.columns]
        self._numeric_columns = self._find_numeric_columns()
        self._total_rows = self._find_total_rows()
        color_column = self._hints.get("color_column")
        self._color_column_name = color_column
        self._color_map = self._hints.get("color_map") or {}
        if color_column and color_column in self._data.columns:
            self._color_column_idx = int(self._data.columns.get_loc(color_column))
        else:
            self._color_column_idx = None
        self._font_cache.clear()
        self._cached_font_key = None

    def _find_total_rows(self) -> frozenset[int]:
        """Precompute indices of summary/total rows to avoid per-cell row slicing."""
        total_col = self._hints.get("total_row_column")
        total_values = self._hints.get("total_row_values")
        if not total_col or not total_values or total_col not in self._data.columns or self._data.empty:
            return frozenset()
        mask = self._data[total_col].isin(total_values).to_numpy()
        return frozenset(int(i) for i, flag in enumerate(mask) if flag)

    def _get_font(self, is_total: bool, is_num_col: bool) -> QFont:
        """Return a cached font variant, invalidating automatically if the app font changes."""
        app = QGuiApplication.instance()
        base_font = app.font() if app is not None else QFont()
        base_key = base_font.key()
        if base_key != self._cached_font_key:
            self._font_cache.clear()
            self._cached_font_key = base_key
        cache_key = (is_total, is_num_col)
        font = self._font_cache.get(cache_key)
        if font is None:
            font = QFont(base_font)
            if is_total:
                font.setBold(True)
            if is_num_col and hasattr(QFont, "Tag"):
                font.setFeature(QFont.Tag(b"tnum"), 1)
            self._font_cache[cache_key] = font
        return font

    def _get_total_row_background(self) -> QColor:
        accent_hex = ThemeService.get_accent_color()
        if self._cached_accent is None or self._cached_accent[0] != accent_hex:
            accent = QColor(accent_hex)
            accent.setAlpha(35)
            self._cached_accent = (accent_hex, accent)
        return self._cached_accent[1]

    def rowCount(self, parent=QModelIndex()):
        """Return the number of rows in the underlying DataFrame."""
        return self._data.shape[0]

    def columnCount(self, parent=QModelIndex()):
        """Return the number of columns in the underlying DataFrame."""
        return self._data.shape[1]

    def _column_type(self, column_name: Any) -> str | None:
        """The declared type of a column, if the report declared one."""
        definition = (self._hints.get("columns") or {}).get(column_name)
        if definition:
            return definition.get("type")
        if column_name in (self._hints.get("currency_columns") or []):
            return MONEY
        return None

    def _find_numeric_columns(self) -> set[int]:
        """Columns whose every cell is right-aligned, so the header can match (#554)."""
        if self._data.empty:
            return set()
        return {
            col
            for col in range(self._data.shape[1])
            # to_numpy() yields the same scalars as iloc[row, col] in data();
            # tolist() would turn np.int64 into int and disagree with the cells.
            if all(self._is_right_aligned(col, value) for value in self._data.iloc[:, col].to_numpy())
        }

    def _is_right_aligned(self, col: int, value: Any) -> bool:
        col_type = (
            self._column_types[col] if col < len(self._column_types) else self._column_type(self._data.columns[col])
        )
        if col_type is not None:
            return col_type in NUMERIC_COLUMN_TYPES
        return _is_numeric(value)

    def _header_label(self, col: int) -> str:
        """The column's translated label (once its key exists), with the currency symbol on money."""
        column_name = self._data.columns[col]
        definition = (self._hints.get("columns") or {}).get(column_name) or {}
        label = str(column_name)
        label_key = definition.get("label_key")
        if label_key and _t(label_key) != label_key:
            label = _t(label_key)
        col_type = self._column_types[col] if col < len(self._column_types) else self._column_type(column_name)
        return money_header(label) if col_type == MONEY else label

    def _is_total_row(self, row: int) -> bool:
        return row in self._total_rows

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        """Return the display value, alignment, font, or color for a cell based on role and render hints."""
        if not index.isValid() or role not in _HANDLED_ROLES:
            return None

        row, col = index.row(), index.column()
        col_type = self._column_types[col]

        if role == Qt.ItemDataRole.FontRole:
            is_total = row in self._total_rows
            is_num_col = col_type in NUMERIC_COLUMN_TYPES
            if is_total or is_num_col:
                return self._get_font(is_total, is_num_col)
            return None

        if role == Qt.ItemDataRole.BackgroundRole:
            return self._get_total_row_background() if row in self._total_rows else None

        value = self._data.iat[row, col]

        if role == Qt.ItemDataRole.DisplayRole:
            return _format_value(value, col_type)

        if role == Qt.ItemDataRole.TextAlignmentRole:
            return (
                RIGHT_ALIGNED
                if (col_type in NUMERIC_COLUMN_TYPES if col_type is not None else _is_numeric(value))
                else LEFT_ALIGNED
            )

        # ForegroundRole
        if self._color_column_idx is not None and col == self._color_column_idx:
            color = self._color_map.get(value)
            if color in PALETTE:
                return status_color(color)  # theme-aware meaning (#559)
            if color:
                return QColor(color)
        if col_type in (MONEY, QTY) and _is_numeric(value) and value < 0:
            return status_color("danger")
        return None

    def headerData(self, col, orientation, role):
        """Return the column name, right-aligned over all-numeric columns; None for vertical headers."""
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self._header_label(col)
        if role == Qt.ItemDataRole.TextAlignmentRole and col in self._numeric_columns:
            return RIGHT_ALIGNED
        return None

    def set_data(self, data: pd.DataFrame, render_hints: dict[str, Any] | None = None):
        """Replace the underlying DataFrame and render hints, resetting the model."""
        self.beginResetModel()
        self._data = data
        self._hints = render_hints or {}
        self._rebuild_metadata()
        self.endResetModel()

    def get_dataframe(self) -> pd.DataFrame:
        """Return the underlying DataFrame."""
        return self._data
