"""Pure locale-safe decimal and search multiplier parsing helpers for POS dialogs."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from PyQt6.QtCore import QLocale
from PyQt6.QtGui import QDoubleValidator

QTY_MAX_VALUE = Decimal("999999999")
PRICE_MIN_VALUE = Decimal("0.01")
PRICE_MAX_VALUE = Decimal("999999999.99")

_QTY_MULTIPLIER_RE = re.compile(r"^(\d+(?:\.\d{1,3})?)\*(.+)$", flags=re.ASCII)


def make_decimal_validator(
    min_value: Decimal,
    max_value: Decimal,
    max_decimals: int,
    parent=None,
) -> QDoubleValidator:
    """Build a C-locale, standard-notation QDoubleValidator matching parse_strict_decimal."""
    locale = QLocale.c()
    locale.setNumberOptions(QLocale.NumberOption.RejectGroupSeparator)
    validator = QDoubleValidator(float(min_value), float(max_value), max_decimals, parent)
    validator.setNotation(QDoubleValidator.Notation.StandardNotation)
    validator.setLocale(locale)
    return validator


def parse_strict_decimal(
    text: str,
    *,
    min_value: Decimal,
    max_value: Decimal,
    max_decimals: int,
) -> Decimal | None:
    """Parse a C-locale standard-notation decimal string within bounds and precision.

    Rejects empty strings, signs, scientific notation, underscores, locale commas,
    non-ASCII digits, NaN/Infinity, extra fractional digits, and out-of-range values.
    """
    clean = (text or "").strip()
    if not clean:
        return None
    if max_decimals <= 0:
        pattern = r"^\d+$"
    else:
        pattern = rf"^(?:\d+(?:\.\d{{1,{max_decimals}}})?|\.\d{{1,{max_decimals}}})$"
    if not re.match(pattern, clean, flags=re.ASCII):
        return None
    try:
        value = Decimal(clean)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite():
        return None
    if value < min_value or value > max_value:
        return None
    return value


def parse_search_query_and_qty(raw_query: str) -> tuple[Decimal, str]:
    """Parse an optional ``qty*term`` prefix for product search dialogs.

    Returns ``(quantity, query_text)``. Ordinary searches default to ``Decimal("1")``.
    Invalid prefixes (such as ``0*123``) are returned unchanged with quantity ``1``
    so they never silently turn into a different quantity.
    """
    clean = (raw_query or "").strip()
    if not clean:
        return Decimal("1"), ""
    match = _QTY_MULTIPLIER_RE.match(clean)
    if not match:
        return Decimal("1"), clean
    qty_text, term = match.group(1), match.group(2).strip()
    if not term:
        return Decimal("1"), clean
    parsed_qty = parse_strict_decimal(
        qty_text,
        min_value=Decimal("0.001"),
        max_value=QTY_MAX_VALUE,
        max_decimals=3,
    )
    if parsed_qty is None:
        return Decimal("1"), clean
    return parsed_qty, term
