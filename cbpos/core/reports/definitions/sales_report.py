from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import case, func, select

from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import Database
from cbpos.core.models import Sale
from cbpos.core.reports.base_report import CATEGORY_SALES, DATE, INT, MONEY, BaseReport, report_columns
from cbpos.core.reports.sale_filters import date_bounds
from cbpos.core.reports.summary_helpers import currency_str, kpi_card, sum_decimal_col, sum_int_col
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t


class DailySalesSummaryReport(BaseReport):
    """Transaction count and total sales revenue grouped by day."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "daily_sales_summary"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.daily_sales_summary")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_SALES

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range filter, defaulting to today."""
        return [
            {
                "name": "date_range",
                "type": "date_range",
                "label": _t("reports.filter_date_range"),
                "default_start": date.today(),
                "default_end": date.today(),
            }
        ]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so counts and money right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Date": DATE,
                    "Transactions": INT,
                    "Total Sales": MONEY,
                }
            )
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """Calculate KPI summary cards for daily sales: Total Sales, Invoices, Avg Ticket (#543)."""
        if df is None or df.empty:
            return [
                kpi_card(
                    "total_sales", "reports.summary_total_sales", currency_str(0), "fa5s.shopping-cart", "SUCCESS"
                ),
                kpi_card("invoices", "reports.summary_invoices", "0", "fa5s.chart-line", "ACCENT"),
                kpi_card(
                    "avg_ticket", "reports.summary_avg_ticket", currency_str(0), "fa5s.money-bill-wave", "WARNING"
                ),
            ]

        total_sales = sum_decimal_col(df, "Total Sales")
        if "Transactions" in df.columns:
            invoices = sum_int_col(df, "Transactions")
        elif "Total Invoices" in df.columns:
            invoices = sum_int_col(df, "Total Invoices")
        else:
            invoices = len(df)

        avg_ticket = round_money(total_sales / Decimal(invoices)) if invoices > 0 else Decimal("0.00")

        return [
            kpi_card(
                "total_sales", "reports.summary_total_sales", currency_str(total_sales), "fa5s.shopping-cart", "SUCCESS"
            ),
            kpi_card("invoices", "reports.summary_invoices", f"{invoices:,}", "fa5s.chart-line", "ACCENT"),
            kpi_card(
                "avg_ticket", "reports.summary_avg_ticket", currency_str(avg_ticket), "fa5s.money-bill-wave", "WARNING"
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """Group completed sales and refunds by calendar date within the range, summing count and total.

        Voided transactions are strictly excluded (#845).
        Refund documents reduce total sales but do not increment transaction count.
        """
        start_date = filters.get("date_range", {}).get("start")
        end_date = filters.get("date_range", {}).get("end")

        if not start_date or not end_date:
            return pd.DataFrame(columns=["Date", "Transactions", "Total Sales"])

        start_dt, end_dt = date_bounds(filters.get("date_range", {}))

        with Database().get_session() as session:
            stmt = select(
                func.date(Sale.date).label("sale_date"),
                func.count(case((Sale.refund_of_sale_id.is_(None), Sale.id))).label("transaction_count"),
                func.sum(
                    case(
                        (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                        else_=Sale.total_amount,
                    )
                ).label("total_sales"),
            ).where(Sale.status == DocumentStatus.COMPLETED)

            if start_dt:
                stmt = stmt.where(Sale.date >= start_dt)
            if end_dt:
                stmt = stmt.where(Sale.date < end_dt)

            stmt = stmt.group_by(func.date(Sale.date)).order_by(func.date(Sale.date))

            results = session.execute(stmt).all()

            data = []
            for row in results:
                data.append(
                    {
                        "Date": row.sale_date,
                        "Transactions": int(row.transaction_count or 0),
                        "Total Sales": row.total_sales if row.total_sales is not None else Decimal("0.00"),
                    }
                )

            df = pd.DataFrame(data)
            if df.empty:
                df = pd.DataFrame(columns=["Date", "Transactions", "Total Sales"])

            return df
