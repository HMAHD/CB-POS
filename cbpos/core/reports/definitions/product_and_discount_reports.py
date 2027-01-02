"""Sales by Product (Top & Slow Sellers) and Discounts & Price Overrides reports."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import get_db_session
from cbpos.core.models import Category, Product, Sale, SaleItem, User
from cbpos.core.reports.base_report import (
    CATEGORY_SALES,
    DATE,
    INT,
    MONEY,
    PERCENT,
    QTY,
    TEXT,
    BaseReport,
    report_columns,
)
from cbpos.core.reports.sale_filters import completed_sales, date_bounds
from cbpos.core.reports.summary_helpers import currency_str, kpi_card, qty_str, sum_decimal_col, sum_int_col
from cbpos.core.services.refund_service import RefundService
from cbpos.core.utils.money import round_money, round_quantity
from cbpos.i18n import _t


class SalesByProductReport(BaseReport):
    """Per-product quantity sold, gross revenue, and share of sales within a date range."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "sales_by_product"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.sales_by_product")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_SALES

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range and optional category filter."""
        with get_db_session() as session:
            categories = session.query(Category).order_by(Category.name).all()
            cat_options = [{"id": c.id, "label": c.name} for c in categories]

        return [
            {
                "name": "date_range",
                "type": "date_range",
                "label": _t("reports.filter_date_range"),
                "default_start": date.today(),
                "default_end": date.today(),
            },
            {
                "name": "category_id",
                "type": "combo",
                "label": _t("reports.filter_category"),
                "options": [{"id": None, "label": _t("reports.all_categories")}, *cat_options],
            },
        ]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types and totals for Qty Sold and Gross Revenue."""
        return {
            "columns": report_columns(
                {
                    "Barcode": TEXT,
                    "Product": TEXT,
                    "Category": TEXT,
                    "Qty Sold": QTY,
                    "Gross Revenue": MONEY,
                    "Share %": PERCENT,
                }
            ),
            "total_columns": ["Qty Sold", "Gross Revenue"],
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Products Sold, Units Sold, Gross Revenue."""
        if df is None or df.empty:
            return [
                kpi_card("products_sold", "reports.summary_products_sold", "0", "fa5s.boxes", "ACCENT"),
                kpi_card("units_sold", "reports.summary_units_sold", "0.000", "fa5s.shopping-cart", "WARNING"),
                kpi_card(
                    "gross_revenue", "reports.summary_gross_revenue", currency_str(0), "fa5s.money-bill-wave", "SUCCESS"
                ),
            ]
        products_sold = len(df)
        units_sold = sum_decimal_col(df, "Qty Sold")
        gross_rev = sum_decimal_col(df, "Gross Revenue")
        return [
            kpi_card("products_sold", "reports.summary_products_sold", f"{products_sold:,}", "fa5s.boxes", "ACCENT"),
            kpi_card("units_sold", "reports.summary_units_sold", qty_str(units_sold), "fa5s.shopping-cart", "WARNING"),
            kpi_card(
                "gross_revenue",
                "reports.summary_gross_revenue",
                currency_str(gross_rev),
                "fa5s.money-bill-wave",
                "SUCCESS",
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """Aggregate net quantity sold, gross revenue, and share % per product.

        Allocates bill-level discounts across original sale lines using the same
        ``RefundService._allocate_sale_item_net_values`` basis as refund lines so
        full and partial returns reconcile to zero (X18).
        """
        date_range = (filters or {}).get("date_range", {})
        start_dt, end_dt = date_bounds(date_range)
        category_id = (filters or {}).get("category_id")

        with get_db_session() as session:
            stmt = (
                select(Sale)
                .where(Sale.status == DocumentStatus.COMPLETED)
                .options(
                    joinedload(Sale.items).joinedload(SaleItem.product).joinedload(Product.category),
                )
            )
            if start_dt:
                stmt = stmt.where(Sale.date >= start_dt)
            if end_dt:
                stmt = stmt.where(Sale.date < end_dt)

            sales = session.scalars(stmt).unique().all()

            agg: dict[tuple[int, str, str, str], list[Decimal]] = {}
            for sale in sales:
                items = list(sale.items or [])
                if not items:
                    continue
                is_refund = sale.refund_of_sale_id is not None or sale.payment_method == "REFUND"
                net_by_item = (
                    {}
                    if (is_refund or sale.total_amount is None)
                    else RefundService._allocate_sale_item_net_values(sale, items)
                )
                for item in items:
                    product = item.product
                    if product is None:
                        continue
                    # Allocate bill discount across all lines before applying category filter
                    if category_id is not None and product.category_id != category_id:
                        continue
                    cat_name = product.category.name if product.category else ""
                    key = (product.id, product.barcode or "", product.name_en or "", cat_name)
                    bucket = agg.setdefault(key, [Decimal("0.000"), Decimal("0.00")])
                    if is_refund:
                        bucket[0] += -abs(item.qty or Decimal("0"))
                        bucket[1] += -abs(item.subtotal or Decimal("0"))
                    else:
                        bucket[0] += item.qty or Decimal("0")
                        bucket[1] += net_by_item.get(item.id, item.subtotal or Decimal("0"))

            sorted_rows = sorted(agg.items(), key=lambda entry: entry[1][1], reverse=True)
            total_rev = sum((round_money(vals[1]) for _, vals in sorted_rows), Decimal("0.00"))
            data = []
            for (_pid, barcode, prod_name, cat_name), (raw_qty, raw_rev) in sorted_rows:
                rev = round_money(raw_rev)
                qty = round_quantity(raw_qty)
                share = (
                    round_money((rev / total_rev) * Decimal("100")) if total_rev > Decimal("0.00") else Decimal("0.00")
                )
                data.append(
                    {
                        "Barcode": barcode,
                        "Product": prod_name,
                        "Category": cat_name or _t("reports.uncategorized"),
                        "Qty Sold": qty,
                        "Gross Revenue": rev,
                        "Share %": f"{share:.2f}%",
                    }
                )

            if not data:
                return pd.DataFrame(columns=["Barcode", "Product", "Category", "Qty Sold", "Gross Revenue", "Share %"])
            return pd.DataFrame(data)


class DiscountsOverridesReport(BaseReport):
    """Completed invoices with line discounts, bill discounts, loyalty redemptions, or manual price overrides."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "discounts_overrides"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.discounts_overrides")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_SALES

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range and optional cashier filter."""
        with get_db_session() as session:
            users = session.query(User).order_by(User.username).all()
            user_options = [{"id": u.id, "label": u.username} for u in users]

        return [
            {
                "name": "date_range",
                "type": "date_range",
                "label": _t("reports.filter_date_range"),
                "default_start": date.today(),
                "default_end": date.today(),
            },
            {
                "name": "user_id",
                "type": "combo",
                "label": _t("reports.filter_cashier"),
                "options": [{"id": None, "label": _t("reports.filter_all_cashiers")}, *user_options],
            },
        ]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types and totals for discounts and manual overrides."""
        return {
            "columns": report_columns(
                {
                    "Date": DATE,
                    "Invoice #": TEXT,
                    "Cashier": TEXT,
                    "Line Discounts": MONEY,
                    "Bill Discount": MONEY,
                    "Loyalty Discount": MONEY,
                    "Total Discount": MONEY,
                    "Manual Overrides": INT,
                }
            ),
            "total_columns": [
                "Line Discounts",
                "Bill Discount",
                "Loyalty Discount",
                "Total Discount",
                "Manual Overrides",
            ],
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Discounted Bills, Total Discounts, Manual Overrides."""
        if df is None or df.empty:
            return [
                kpi_card("discounted_bills", "reports.summary_discounted_bills", "0", "fa5s.file-invoice", "ACCENT"),
                kpi_card("total_discounts", "reports.summary_total_discounts", currency_str(0), "fa5s.tags", "WARNING"),
                kpi_card(
                    "manual_overrides", "reports.summary_manual_overrides", "0", "fa5s.exclamation-triangle", "DANGER"
                ),
            ]
        bills = len(df)
        total_disc = sum_decimal_col(df, "Total Discount")
        overrides = sum_int_col(df, "Manual Overrides")
        return [
            kpi_card(
                "discounted_bills", "reports.summary_discounted_bills", f"{bills:,}", "fa5s.file-invoice", "ACCENT"
            ),
            kpi_card(
                "total_discounts", "reports.summary_total_discounts", currency_str(total_disc), "fa5s.tags", "WARNING"
            ),
            kpi_card(
                "manual_overrides",
                "reports.summary_manual_overrides",
                f"{overrides:,}",
                "fa5s.exclamation-triangle",
                "DANGER",
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """List completed invoices with line, bill, or loyalty discounts or manual price overrides."""
        date_range = (filters or {}).get("date_range", {})
        start_dt, end_dt = date_bounds(date_range)
        user_id = (filters or {}).get("user_id")

        with get_db_session() as session:
            query = session.query(Sale).options(joinedload(Sale.items), joinedload(Sale.user)).filter(completed_sales())
            if start_dt:
                query = query.filter(Sale.date >= start_dt)
            if end_dt:
                query = query.filter(Sale.date < end_dt)
            if user_id is not None:
                query = query.filter(Sale.user_id == user_id)

            sales = query.order_by(Sale.date.desc()).all()
            data = []
            for sale in sales:
                line_disc = Decimal("0.00")
                line_subtotal_sum = Decimal("0.00")
                manual_overrides = 0

                for item in sale.items:
                    qty = Decimal(str(item.qty)) if item.qty is not None else Decimal("0.000")
                    unit_price = Decimal(str(item.unit_price)) if item.unit_price is not None else Decimal("0.00")
                    orig_price = Decimal(str(item.original_price)) if item.original_price is not None else None
                    is_manual = bool(getattr(item, "is_manual_price", False))

                    gross_line = round_money(unit_price * qty)
                    if item.subtotal is not None:
                        stored_subtotal = round_money(Decimal(str(item.subtotal)))
                        explicit_disc = max(Decimal("0.00"), round_money(gross_line - stored_subtotal))
                    else:
                        stored_subtotal = gross_line
                        explicit_disc = Decimal("0.00")
                        d_type = (item.discount_type or "").upper()
                        if item.discount_value and d_type not in ("", "NONE"):
                            d_val = Decimal(str(item.discount_value))
                            if d_type in ("PERCENTAGE", "PERCENT"):
                                explicit_disc = round_money(gross_line * (d_val / Decimal("100")))
                            else:
                                explicit_disc = round_money(d_val)
                            explicit_disc = max(Decimal("0.00"), min(explicit_disc, gross_line))

                    line_subtotal_sum += stored_subtotal
                    line_disc += explicit_disc

                    # Distinguish promotional/price-list pricing from explicit discounts:
                    # only count (original_price - unit_price) * qty when the line is a manual override.
                    if is_manual:
                        manual_overrides += 1
                        if orig_price is not None and orig_price > unit_price:
                            line_disc += round_money((orig_price - unit_price) * qty)

                line_disc = round_money(line_disc)

                bill_disc = Decimal("0.00")
                add_val = sale.additional_discount_value
                add_type = (sale.additional_discount_type or "").upper()
                if add_val and add_type not in ("", "NONE"):
                    d_val = Decimal(str(add_val))
                    if add_type in ("PERCENTAGE", "PERCENT"):
                        bill_disc = round_money(line_subtotal_sum * (d_val / Decimal("100")))
                    else:
                        bill_disc = round_money(d_val)

                loyalty_disc = round_money(sale.loyalty_points_value or Decimal("0.00"))
                total_disc = round_money(line_disc + bill_disc + loyalty_disc)

                if total_disc <= Decimal("0.00") and manual_overrides == 0:
                    continue

                data.append(
                    {
                        "Date": sale.date.strftime("%Y-%m-%d %H:%M") if sale.date else "",
                        "Invoice #": sale.document_number or "",
                        "Cashier": sale.user.username if sale.user else "",
                        "Line Discounts": line_disc,
                        "Bill Discount": bill_disc,
                        "Loyalty Discount": loyalty_disc,
                        "Total Discount": total_disc,
                        "Manual Overrides": manual_overrides,
                    }
                )

            if not data:
                return pd.DataFrame(
                    columns=[
                        "Date",
                        "Invoice #",
                        "Cashier",
                        "Line Discounts",
                        "Bill Discount",
                        "Loyalty Discount",
                        "Total Discount",
                        "Manual Overrides",
                    ]
                )
            return pd.DataFrame(data)
