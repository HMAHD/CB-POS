"""Shared immutable export context and pure-Decimal formatting for Report PDF, Excel, Print & Email (D64)."""

from __future__ import annotations

import numbers
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd

from cbpos.core.reports.base_report import (
    DATE,
    INT,
    MONEY,
    NUMERIC_COLUMN_TYPES,
    PERCENT,
    QTY,
    TEXT,
    category_label,
)
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.receipt_logo_service import resolve_receipt_logo
from cbpos.core.utils.formatters import format_number, format_quantity, money_header
from cbpos.core.utils.money import round_money, round_quantity
from cbpos.i18n import _t

_NON_ADDITIVE_COLUMNS = frozenset(
    {
        "Cost",
        "Price",
        "Unit Price",
        "Unit Cost",
        "Retail Price",
        "Avg Price",
        "Avg Cost",
        "Balance",
        "Running Balance",
        "Reorder Point",
        "Preferred Qty",
        "Days Overdue",
        "Days Remaining",
        "Days Open",
        "Avg Turnaround Days",
    }
)

_RE_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9_-]+")


def is_numeric_scalar(value: Any) -> bool:
    """True for numeric scalars (int, float, Decimal, numpy scalars) excluding ``bool``."""
    return isinstance(value, numbers.Number) and not isinstance(value, bool)


def format_export_cell(val: Any, col_type: str | None) -> str:
    """Format one report cell deterministically for PDF/Print using pure Decimal formatters."""
    if val is None:
        return "—"
    try:
        if pd.isna(val):
            return "—"
    except (TypeError, ValueError):
        pass

    if isinstance(val, bool):
        return str(val)

    if col_type == MONEY:
        try:
            return format_number(val if isinstance(val, Decimal) else Decimal(str(val)), 2)
        except (InvalidOperation, ValueError):
            return str(val).strip()
    if col_type == QTY:
        try:
            return format_quantity(val if isinstance(val, Decimal) else Decimal(str(val)))
        except (InvalidOperation, ValueError):
            return str(val).strip()
    if col_type == INT:
        if is_numeric_scalar(val):
            return format_number(val, 0)
        return str(val).strip()
    if col_type == PERCENT:
        return str(val).strip()
    if is_numeric_scalar(val) and col_type is None:
        return format_number(val, 0 if isinstance(val, numbers.Integral) else 2)
    text = str(val).strip()
    return text if text else "—"


def suggested_filename(title: str, ext: str, when: datetime | None = None) -> str:
    """Build a safe, dated filename such as ``Sales_Profit_A_B_2026-12-25.pdf``."""
    stamp = (when or datetime.now()).strftime("%Y-%m-%d")
    slug = _RE_SAFE_FILENAME.sub("_", (title or "report").strip()).strip("_") or "report"
    clean_ext = ext.lstrip(".").lower()
    return f"{slug}_{stamp}.{clean_ext}"


@dataclass(frozen=True)
class ShopProfile:
    """Shop letterhead identity loaded from ConfigService."""

    name: str
    address: str = ""
    phone: str = ""
    tin: str = ""
    vat_no: str = ""
    logo_path: str = ""

    @classmethod
    def from_config(cls) -> ShopProfile:
        """Load current shop profile and resolved receipt logo path from ConfigService."""
        cfg = ConfigService.get_all()
        name = str(cfg.get("receipt_shop_name") or cfg.get("shop_name") or "CB POS").strip()
        address = str(cfg.get("shop_address") or "").strip()
        phone = str(cfg.get("shop_phone") or "").strip()
        tin = str(cfg.get("company_tax_id") or "").strip()
        vat_no = str(cfg.get("vat_number") or "").strip()
        logo_raw = cfg.get("receipt_logo_path") or ""
        logo_path = resolve_receipt_logo(str(logo_raw)) if logo_raw else ""
        return cls(name=name, address=address, phone=phone, tin=tin, vat_no=vat_no, logo_path=logo_path)


@dataclass(frozen=True)
class ColumnSpec:
    """Normalized column descriptor shared across PDF, Excel, and Print outputs."""

    raw_name: str
    header_label: str
    col_type: str
    align: str


@dataclass(frozen=True)
class ReportExportContext:
    """Single source of truth passed to PDF, Excel, Print, and Email report renderers."""

    report_id: str
    title: str
    category_label: str
    generated_at: datetime
    generated_by: str
    filter_summary: str
    shop: ShopProfile
    df: pd.DataFrame
    columns: tuple[ColumnSpec, ...]
    summary_cards: tuple[dict[str, Any], ...]
    render_hints: dict[str, Any]
    totals_df: pd.DataFrame | None
    totals_hints: dict[str, Any] | None
    has_builtin_totals: bool
    additive_columns: tuple[str, ...]


def compute_pinned_totals(
    df: pd.DataFrame | None,
    render_hints: dict[str, Any] | None,
    label: str,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """Build a 1-row summary DataFrame across all filtered rows for numeric totals.

    Returns ``None`` when the DataFrame is empty, the report already renders its own
    total row (``total_row_column``), or no summable numeric columns apply.
    """
    if df is None or df.empty:
        return None

    hints = render_hints or {}
    if hints.get("total_row_column"):
        return None

    summable = resolve_additive_columns(df, hints)
    if not summable:
        return None

    col_defs = hints.get("columns") or {}
    currency_cols = set(hints.get("currency_columns") or [])

    def _col_type(col_name: Any) -> str | None:
        definition = col_defs.get(col_name)
        if definition:
            return definition.get("type")
        if col_name in currency_cols:
            return MONEY
        return None

    label_col = next((c for c in df.columns if c not in summable), None)
    total_row: dict[str, Any] = dict.fromkeys(df.columns, "")
    for col in summable:
        total = Decimal("0")
        for val in df[col]:
            if isinstance(val, bool) or val is None:
                continue
            try:
                if pd.isna(val):
                    continue
            except (TypeError, ValueError):
                pass
            total += val if isinstance(val, Decimal) else Decimal(str(val))
        col_type = _col_type(col)
        if col_type == MONEY:
            total_row[col] = round_money(total)
        elif col_type == QTY:
            total_row[col] = round_quantity(total)
        else:
            total_row[col] = int(total)

    if label_col is not None:
        total_row[label_col] = label

    totals_df = pd.DataFrame([total_row], columns=list(df.columns))
    totals_hints = dict(hints)
    totals_hints["color_column"] = None
    totals_hints["color_map"] = None
    if label_col is not None:
        totals_hints["total_row_column"] = label_col
        totals_hints["total_row_values"] = [label]
    return totals_df, totals_hints


def resolve_additive_columns(df: pd.DataFrame, render_hints: dict[str, Any] | None) -> list[str]:
    """Return additive numeric column names respecting ``total_columns`` and non-additive exclusions."""
    hints = render_hints or {}
    col_defs = hints.get("columns") or {}
    currency_cols = set(hints.get("currency_columns") or [])
    summable_types = {MONEY, INT, QTY}

    def _col_type(col_name: Any) -> str | None:
        definition = col_defs.get(col_name)
        if definition:
            return definition.get("type")
        if col_name in currency_cols:
            return MONEY
        return None

    if "total_columns" in hints:
        return [c for c in hints["total_columns"] if c in df.columns and _col_type(c) in summable_types]
    return [c for c in df.columns if _col_type(c) in summable_types and c not in _NON_ADDITIVE_COLUMNS]


def _infer_column_type(col_name: str, series: pd.Series | None) -> str:
    """Fallback type inference when a caller supplies no ``render_hints`` (avoids substring traps)."""
    lower = str(col_name).strip().lower()
    if lower in ("qty", "quantity", "qty sold", "stock", "current stock", "qty change"):
        return QTY
    if lower in ("date", "sold date", "valid until", "intake date", "expected ready", "last payment"):
        return DATE
    if "%" in lower or "percent" in lower or "margin" in lower:
        return PERCENT
    if lower in (
        "price",
        "cost",
        "total",
        "subtotal",
        "amount",
        "total sales",
        "gross revenue",
        "revenue",
        "vat",
        "sscl",
        "credit limit",
        "outstanding",
        "available",
        "variance",
    ):
        return MONEY
    if series is not None and len(series) > 0:
        non_null = series.dropna()
        if not non_null.empty:
            sample = non_null.head(20)
            if all(isinstance(v, Decimal) for v in sample):
                return MONEY
            if all(isinstance(v, numbers.Integral) and not isinstance(v, bool) for v in sample):
                return INT
    return TEXT


def resolve_column_specs(df: pd.DataFrame, render_hints: dict[str, Any] | None) -> tuple[ColumnSpec, ...]:
    """Resolve display headers, types, and alignments once from ``render_hints``."""
    hints = render_hints or {}
    col_defs = hints.get("columns") or {}
    currency_cols = set(hints.get("currency_columns") or [])
    specs: list[ColumnSpec] = []

    for col in df.columns:
        raw_name = str(col)
        definition = col_defs.get(col) or {}
        if definition.get("type"):
            col_type = str(definition["type"])
        elif col in currency_cols:
            col_type = MONEY
        else:
            col_type = _infer_column_type(raw_name, df[col] if col in df.columns else None)

        label = raw_name
        label_key = definition.get("label_key")
        if label_key:
            translated = _t(label_key)
            if translated and translated != label_key:
                label = translated
        header_label = money_header(label) if col_type == MONEY else label
        align = "right" if col_type in NUMERIC_COLUMN_TYPES else "left"
        specs.append(ColumnSpec(raw_name=raw_name, header_label=header_label, col_type=col_type, align=align))
    return tuple(specs)


def build_report_export_context(
    report: Any,
    df: pd.DataFrame,
    *,
    filter_summary: str = "",
    generated_by: str = "",
    shop: ShopProfile | None = None,
    generated_at: datetime | None = None,
) -> ReportExportContext:
    """Build a complete ``ReportExportContext`` from a ``BaseReport`` and its full DataFrame."""
    hints = report.get_render_hints() if hasattr(report, "get_render_hints") else {}
    hints = dict(hints or {})
    cards = tuple(report.get_summary(df) or []) if hasattr(report, "get_summary") else ()
    has_builtin = bool(hints.get("total_row_column"))
    additive = tuple(resolve_additive_columns(df, hints)) if not has_builtin else ()

    totals_df: pd.DataFrame | None = None
    totals_hints: dict[str, Any] | None = None
    if not has_builtin and len(df) > 1 and additive:
        res = compute_pinned_totals(df, hints, _t("report_viewer.totals_label"))
        if res is not None:
            totals_df, totals_hints = res

    cat_id = getattr(report, "category", "")
    cat_lbl = category_label(cat_id) if cat_id else ""
    clean_title = str(getattr(report, "name", "Report")).replace("&&", "&")

    return ReportExportContext(
        report_id=str(getattr(report, "id", "")),
        title=clean_title,
        category_label=cat_lbl,
        generated_at=generated_at or datetime.now(),
        generated_by=generated_by,
        filter_summary=filter_summary,
        shop=shop or ShopProfile.from_config(),
        df=df,
        columns=resolve_column_specs(df, hints),
        summary_cards=cards,
        render_hints=hints,
        totals_df=totals_df,
        totals_hints=totals_hints,
        has_builtin_totals=has_builtin,
        additive_columns=additive,
    )
