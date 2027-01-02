from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import case, func, select
from sqlalchemy.orm import joinedload

from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import get_db_session
from cbpos.core.models import Product, Sale, SaleItem, User
from cbpos.core.reports.base_report import CATEGORY_SALES, INT, MONEY, QTY, TEXT, BaseReport, report_columns
from cbpos.core.reports.sale_filters import date_bounds
from cbpos.core.reports.summary_helpers import currency_str, kpi_card, qty_str, sum_decimal_col, sum_int_col
from cbpos.core.services.refund_service import RefundService
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t


class SalesByCategoryReport(BaseReport):
    """Quantity sold and gross revenue per product category within a date range."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "sales_by_category"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.sales_by_category")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_SALES

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range filter only."""
        return [{"name": "date_range", "label": _t("reports.filter_date_range"), "type": "date_range"}]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so quantities and money right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Category": TEXT,
                    "Qty Sold": QTY,
                    "Gross Revenue": MONEY,
                }
            )
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Gross Revenue, Units Sold, Top Category."""
        if df is None or df.empty:
            return [
                kpi_card(
                    "gross_revenue", "reports.summary_gross_revenue", currency_str(0), "fa5s.shopping-cart", "SUCCESS"
                ),
                kpi_card("units_sold", "reports.summary_units_sold", "0.000", "fa5s.boxes", "ACCENT"),
                kpi_card("top_category", "reports.summary_top_category", "-", "fa5s.tags", "WARNING"),
            ]
        gross_rev = sum_decimal_col(df, "Gross Revenue")
        units_sold = sum_decimal_col(df, "Qty Sold")
        top_cat = "-"
        if "Category" in df.columns and "Gross Revenue" in df.columns:
            sorted_df = df.sort_values("Gross Revenue", ascending=False)
            top_cat = str(sorted_df.iloc[0]["Category"])
        return [
            kpi_card(
                "gross_revenue",
                "reports.summary_gross_revenue",
                currency_str(gross_rev),
                "fa5s.shopping-cart",
                "SUCCESS",
            ),
            kpi_card("units_sold", "reports.summary_units_sold", qty_str(units_sold), "fa5s.boxes", "ACCENT"),
            kpi_card("top_category", "reports.summary_top_category", top_cat, "fa5s.tags", "WARNING"),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """Sum quantity sold and net-of-bill-discount revenue per category for completed sales and refunds.

        Uses ``RefundService._allocate_sale_item_net_values`` so sales and refunds share the
        same discount basis (X18). Voided sales are strictly excluded (#845).
        """
        date_range = filters.get("date_range", {})
        start_dt, end_dt = date_bounds(date_range)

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

            agg: dict[str | None, list[Decimal]] = {}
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
                    cat_name = product.category.name if product.category else None
                    bucket = agg.setdefault(cat_name, [Decimal("0"), Decimal("0.00")])
                    if is_refund:
                        bucket[0] += -abs(item.qty or Decimal("0"))
                        bucket[1] += -abs(item.subtotal or Decimal("0"))
                    else:
                        bucket[0] += item.qty or Decimal("0")
                        bucket[1] += net_by_item.get(item.id, item.subtotal or Decimal("0"))

            sorted_rows = sorted(agg.items(), key=lambda entry: entry[1][1], reverse=True)
            data = [
                {
                    "Category": cat_name or _t("reports.uncategorized"),
                    "Qty Sold": qty,
                    "Gross Revenue": rev,
                }
                for cat_name, (qty, rev) in sorted_rows
            ]

            df = pd.DataFrame(data)
            if df.empty:
                df = pd.DataFrame(columns=["Category", "Qty Sold", "Gross Revenue"])
            return df


class CashierPerformanceReport(BaseReport):
    """Transaction count and total sales per cashier within a date range."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "cashier_performance"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.cashier_performance")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_SALES

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range filter only."""
        return [{"name": "date_range", "label": _t("reports.filter_date_range"), "type": "date_range"}]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so counts and money right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Cashier Name": TEXT,
                    "Transaction Count": INT,
                    "Total Sales": MONEY,
                }
            )
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Total Sales, Transactions, Avg Ticket."""
        if df is None or df.empty:
            return [
                kpi_card(
                    "total_sales", "reports.summary_total_sales", currency_str(0), "fa5s.shopping-cart", "SUCCESS"
                ),
                kpi_card("invoices", "reports.summary_invoices", "0", "fa5s.users", "ACCENT"),
                kpi_card(
                    "avg_ticket", "reports.summary_avg_ticket", currency_str(0), "fa5s.money-bill-wave", "WARNING"
                ),
            ]
        total_sales = sum_decimal_col(df, "Total Sales")
        txns = sum_int_col(df, "Transaction Count")
        avg_ticket = round_money(total_sales / Decimal(txns)) if txns > 0 else Decimal("0.00")
        return [
            kpi_card(
                "total_sales", "reports.summary_total_sales", currency_str(total_sales), "fa5s.shopping-cart", "SUCCESS"
            ),
            kpi_card("invoices", "reports.summary_invoices", f"{txns:,}", "fa5s.users", "ACCENT"),
            kpi_card(
                "avg_ticket", "reports.summary_avg_ticket", currency_str(avg_ticket), "fa5s.money-bill-wave", "WARNING"
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """Sum transaction count and total sales per cashier for completed sales and refunds.

        Voided sales are strictly excluded (#845).
        Refund documents reduce total sales but do not increment transaction count.
        """
        date_range = filters.get("date_range", {})
        start_dt, end_dt = date_bounds(date_range)

        with get_db_session() as session:
            stmt = (
                select(
                    User.username.label("cashier_name"),
                    func.count(case((Sale.refund_of_sale_id.is_(None), Sale.id))).label("txn_count"),
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                            else_=Sale.total_amount,
                        )
                    ).label("total_sales"),
                )
                .join(User, Sale.user_id == User.id)
                .where(Sale.status == DocumentStatus.COMPLETED)
            )

            if start_dt:
                stmt = stmt.where(Sale.date >= start_dt)
            if end_dt:
                stmt = stmt.where(Sale.date < end_dt)

            results = session.execute(stmt.group_by(User.username).order_by(func.sum(Sale.total_amount).desc())).all()

            data = []
            for row in results:
                data.append(
                    {
                        "Cashier Name": row.cashier_name,
                        "Transaction Count": int(row.txn_count or 0),
                        "Total Sales": row.total_sales if row.total_sales is not None else Decimal("0.00"),
                    }
                )

            df = pd.DataFrame(data)
            if df.empty:
                df = pd.DataFrame(columns=["Cashier Name", "Transaction Count", "Total Sales"])
            return df
