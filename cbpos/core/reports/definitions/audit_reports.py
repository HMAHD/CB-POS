from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import func

from cbpos.core.database import get_db_session
from cbpos.core.models import CashMovement, Product, StockMovement, User
from cbpos.core.reports.base_report import CATEGORY_AUDIT, DATE, MONEY, QTY, TEXT, BaseReport, report_columns
from cbpos.core.reports.summary_helpers import _to_decimal, currency_str, kpi_card, qty_str
from cbpos.core.utils.money import round_quantity
from cbpos.i18n import _t


class StockMovementReport(BaseReport):
    """Audit trail of every stock change (sale, purchase, adjustment, return, void)."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "stock_movement"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.stock_movement")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_AUDIT

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range filter only."""
        return [{"name": "date_range", "label": _t("reports.filter_date_range"), "type": "date_range"}]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so quantity changes and balances right-align."""
        return {
            "columns": report_columns(
                {
                    "Date": DATE,
                    "User": TEXT,
                    "Product": TEXT,
                    "Type": TEXT,
                    "Qty Change": QTY,
                    "Balance": QTY,
                    "Reference": TEXT,
                }
            ),
            "total_columns": ["Qty Change"],
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Movements, Stock In, Stock Out."""
        if df is None or df.empty:
            return [
                kpi_card("movements", "reports.summary_movements", "0", "fa5s.exchange-alt", "ACCENT"),
                kpi_card("stock_in", "reports.summary_stock_in", "0.000", "fa5s.arrow-down", "SUCCESS"),
                kpi_card("stock_out", "reports.summary_stock_out", "0.000", "fa5s.arrow-up", "DANGER"),
            ]
        stock_in = Decimal("0")
        stock_out = Decimal("0")
        if "Qty Change" in df.columns:
            for val in df["Qty Change"]:
                d = _to_decimal(val)
                if d > 0:
                    stock_in += d
                elif d < 0:
                    stock_out += abs(d)
        return [
            kpi_card("movements", "reports.summary_movements", f"{len(df):,}", "fa5s.exchange-alt", "ACCENT"),
            kpi_card("stock_in", "reports.summary_stock_in", qty_str(stock_in), "fa5s.arrow-down", "SUCCESS"),
            kpi_card("stock_out", "reports.summary_stock_out", qty_str(stock_out), "fa5s.arrow-up", "DANGER"),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """List stock movements within the date range, newest first.

        Includes user, product, movement type, quantity change, resulting
        balance, and the originating document (sale/purchase) if any.
        """
        with get_db_session() as session:
            date_range = filters.get("date_range", {})
            start_date = date_range.get("start")
            end_date = date_range.get("end")

            query = session.query(StockMovement).join(Product).join(User)

            if start_date:
                query = query.filter(func.date(StockMovement.timestamp) >= start_date)
            if end_date:
                query = query.filter(func.date(StockMovement.timestamp) <= end_date)

            movements = query.order_by(StockMovement.timestamp.desc()).all()

            data = []
            for m in movements:
                data.append(
                    {
                        "Date": m.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                        "User": m.user.username,
                        "Product": m.product.name_en,
                        "Type": m.type,
                        "Qty Change": round_quantity(m.qty_change or 0),
                        "Balance": round_quantity(m.balance_after or 0),
                        "Reference": (f"Doc #{m.document_id}" if m.document_id else "N/A"),
                    }
                )

            return pd.DataFrame(data)


class CashMovementAuditReport(BaseReport):
    """Audit trail of manual cash drawer movements (e.g. cash-in, cash-out, float)."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "cash_movement_audit"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.cash_movement_audit")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_AUDIT

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range filter only."""
        return [{"name": "date_range", "label": _t("reports.filter_date_range"), "type": "date_range"}]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so amounts right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Date": DATE,
                    "User": TEXT,
                    "Type": TEXT,
                    "Amount": MONEY,
                    "Reason": TEXT,
                }
            ),
            "total_columns": [],
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Cash In, Cash Out, Net Movement."""
        if df is None or df.empty:
            return [
                kpi_card("cash_in", "reports.summary_cash_in", currency_str(0), "fa5s.arrow-down", "SUCCESS"),
                kpi_card("cash_out", "reports.summary_cash_out", currency_str(0), "fa5s.arrow-up", "DANGER"),
                kpi_card(
                    "net_movement", "reports.summary_net_movement", currency_str(0), "fa5s.money-bill-wave", "ACCENT"
                ),
            ]
        cash_in = Decimal("0.00")
        cash_out = Decimal("0.00")
        for _, row in df.iterrows():
            m_type = str(row.get("Type") or "").upper()
            amt = _to_decimal(row.get("Amount"))
            if m_type in ("IN", "CASH_IN"):
                cash_in += abs(amt)
            elif m_type in ("OUT", "CASH_OUT", "DROP", "PAYOUT"):
                cash_out += abs(amt)
        net = cash_in - cash_out
        return [
            kpi_card("cash_in", "reports.summary_cash_in", currency_str(cash_in), "fa5s.arrow-down", "SUCCESS"),
            kpi_card("cash_out", "reports.summary_cash_out", currency_str(cash_out), "fa5s.arrow-up", "DANGER"),
            kpi_card(
                "net_movement",
                "reports.summary_net_movement",
                currency_str(net),
                "fa5s.money-bill-wave",
                "SUCCESS" if net >= 0 else "DANGER",
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """List cash movements within the date range, newest first, with user and reason."""
        with get_db_session() as session:
            date_range = filters.get("date_range", {})
            start_date = date_range.get("start")
            end_date = date_range.get("end")

            query = session.query(CashMovement).join(User)

            if start_date:
                query = query.filter(func.date(CashMovement.timestamp) >= start_date)
            if end_date:
                query = query.filter(func.date(CashMovement.timestamp) <= end_date)

            movements = query.order_by(CashMovement.timestamp.desc()).all()

            data = []
            for m in movements:
                data.append(
                    {
                        "Date": m.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                        "User": m.user.username,
                        "Type": m.type,
                        "Amount": m.amount,
                        "Reason": m.reason,
                    }
                )

            df = pd.DataFrame(data)
            if not df.empty:
                # Calculate Net Movement for Footer/Summary
                # This logic might be better handled in the UI or a separate
                # summary dict,
                # but for a DataFrame report, we can just return the raw data.
                pass

            return df
