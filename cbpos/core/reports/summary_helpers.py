"""Pure Decimal KPI summary helpers for CB POS reports (no Qt imports)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd

from cbpos.core.services.config_service import ConfigService
from cbpos.core.utils.money import round_money, round_quantity
from cbpos.i18n import _t


def _to_decimal(val: Any) -> Decimal:
    if isinstance(val, bool) or val is None:
        return Decimal("0")
    try:
        if pd.isna(val):
            return Decimal("0")
    except (TypeError, ValueError):
        pass
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def sum_decimal_col(
    df: pd.DataFrame | None, col: str, *, exclude_col: str | None = None, exclude_values: set[str] | None = None
) -> Decimal:
    """Sum numeric values in ``col`` as exact ``Decimal`` (optionally skipping embedded total rows)."""
    if df is None or df.empty or col not in df.columns:
        return Decimal("0.00")
    subset = df
    if exclude_col and exclude_values and exclude_col in df.columns:
        subset = df[~df[exclude_col].isin(exclude_values)]
    total = Decimal("0")
    for val in subset[col]:
        total += _to_decimal(val)
    return total


def sum_int_col(df: pd.DataFrame | None, col: str) -> int:
    """Sum integer values in ``col``, treating None/NaN as 0."""
    if df is None or df.empty or col not in df.columns:
        return 0
    return int(sum(_to_decimal(v) for v in df[col]))


def currency_str(amount: Decimal | int) -> str:
    """Format monetary amount with currency symbol rounded via ROUND_HALF_UP."""
    currency = ConfigService.get("currency_symbol") or "Rs."
    rounded = round_money(_to_decimal(amount))
    return f"{currency} {rounded:,.2f}"


def qty_str(amount: Decimal | int) -> str:
    """Format stock/sold quantity rounded to 3 decimal places."""
    rounded = round_quantity(_to_decimal(amount))
    return f"{rounded:,.3f}"


def percent_str(value: Decimal | int) -> str:
    """Format percentage rounded to 2 decimal places."""
    rounded = round_money(_to_decimal(value))
    return f"{rounded:.2f}%"


def kpi_card(key: str, title_key: str, value: str, icon: str, color_token: str) -> dict[str, Any]:
    """Build a standard report KPI card dict using a semantic THEME_TOKENS key."""
    return {
        "key": key,
        "title": _t(title_key),
        "value": value,
        "icon": icon,
        "color": color_token,
    }
