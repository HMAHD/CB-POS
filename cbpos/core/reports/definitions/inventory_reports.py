from decimal import Decimal
from typing import Any

import pandas as pd

from cbpos.core.database import get_db_session
from cbpos.core.models import Category, Product, Supplier
from cbpos.core.reports.base_report import CATEGORY_INVENTORY, MONEY, QTY, TEXT, BaseReport, report_columns
from cbpos.core.reports.summary_helpers import currency_str, kpi_card, qty_str, sum_decimal_col
from cbpos.core.services.product_service import ProductService
from cbpos.core.utils.money import round_money, round_quantity
from cbpos.i18n import _t


def _sum_decimal_column(df: pd.DataFrame, column: str) -> Decimal:
    """Sum numeric cells in a DataFrame column using Decimal precision."""
    if column not in df.columns:
        return Decimal("0.00")
    total = Decimal("0.00")
    for val in df[column]:
        if isinstance(val, Decimal):
            total += val
        elif val is not None and not pd.isna(val):
            total += Decimal(str(val))
    return round_money(total)


class InventoryValuationReport(BaseReport):
    """Current stock quantity and cost/retail value per active product."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "inventory_valuation"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.inventory_valuation")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_INVENTORY

    @property
    def required_permission(self) -> str:
        """Required permission code."""
        from cbpos.core.constants.permissions import Permissions

        return Permissions.INVENTORY_VIEW

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Optional category filter, populated from active categories in the DB."""
        with get_db_session() as session:
            categories = session.query(Category).all()
            cat_options = [{"id": c.id, "label": c.name} for c in categories]

        return [
            {
                "name": "category_id",
                "label": _t("reports.filter_category"),
                "type": "combo",
                "options": [{"id": None, "label": _t("reports.all_categories")}, *cat_options],
            }
        ]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so quantities and money right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Barcode": TEXT,
                    "Name": TEXT,
                    "Category": TEXT,
                    "Qty": QTY,
                    "Cost": MONEY,
                    "Retail Price": MONEY,
                    "Total Cost Value": MONEY,
                    "Total Retail Value": MONEY,
                }
            ),
            "total_columns": ["Qty", "Total Cost Value", "Total Retail Value"],
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """Compute KPI summary cards for inventory valuation: Total Items, Asset Cost, Retail Value, Potential Profit (#543)."""
        if df is None or df.empty:
            return [
                kpi_card("total_items", "reports.summary_total_items", "0", "fa5s.boxes", "ACCENT"),
                kpi_card("cost_value", "reports.summary_cost_value", currency_str(0), "fa5s.truck", "WARNING"),
                kpi_card("retail_value", "reports.summary_retail_value", currency_str(0), "fa5s.tags", "SUCCESS"),
            ]

        total_items = len(df)
        cost_value = sum_decimal_col(df, "Total Cost Value")
        retail_value = sum_decimal_col(df, "Total Retail Value")

        return [
            kpi_card("total_items", "reports.summary_total_items", f"{total_items:,}", "fa5s.boxes", "ACCENT"),
            kpi_card("cost_value", "reports.summary_cost_value", currency_str(cost_value), "fa5s.truck", "WARNING"),
            kpi_card(
                "retail_value", "reports.summary_retail_value", currency_str(retail_value), "fa5s.tags", "SUCCESS"
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """List active products with on-hand qty, cost, retail price, and their totals.

        Total Cost Value / Total Retail Value are ``stock_qty * cost`` and
        ``stock_qty * price`` respectively. Filter by ``category_id`` to scope
        to one category.
        """
        with get_db_session() as session:
            query = session.query(Product).filter(Product.is_active)

            category_id = filters.get("category_id")
            if category_id:
                query = query.filter(Product.category_id == category_id)

            products = query.all()

            data = []
            for p in products:
                qty = Decimal(str(p.stock_qty or 0))
                cost = Decimal(str(p.cost or 0))
                price = Decimal(str(p.price or 0))
                total_cost = round_money(qty * cost)
                total_retail = round_money(qty * price)

                data.append(
                    {
                        "Barcode": p.barcode,
                        "Name": p.name_en,
                        "Category": p.category.name if p.category else _t("reports.uncategorized"),
                        "Qty": round_quantity(qty),
                        "Cost": round_money(cost),
                        "Retail Price": round_money(price),
                        "Total Cost Value": total_cost,
                        "Total Retail Value": total_retail,
                    }
                )

            return pd.DataFrame(data)


class LowStockReport(BaseReport):
    """Active products at or below their reorder point, for restocking."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "low_stock"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.low_stock")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_INVENTORY

    @property
    def required_permission(self) -> str:
        """Required permission code."""
        from cbpos.core.constants.permissions import Permissions

        return Permissions.INVENTORY_VIEW

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """No filters; always shows all products at or below their reorder point."""
        return []

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so quantities right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Name": TEXT,
                    "Supplier": TEXT,
                    "Current Stock": QTY,
                    "Reorder Point": QTY,
                    "Preferred Qty": QTY,
                }
            ),
            "total_columns": ["Current Stock"],
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Items Below Reorder, Out of Stock, Est. Restock Qty."""
        if df is None or df.empty:
            return [
                kpi_card("below_reorder", "reports.summary_below_reorder", "0", "fa5s.exclamation-triangle", "WARNING"),
                kpi_card("out_of_stock", "reports.summary_out_of_stock", "0", "fa5s.times-circle", "DANGER"),
                kpi_card("restock_qty", "reports.summary_restock_qty", "0.000", "fa5s.dolly", "ACCENT"),
            ]
        below_reorder = len(df)
        out_of_stock = 0
        restock_qty = Decimal("0.000")
        for _, row in df.iterrows():
            cur = Decimal(str(row.get("Current Stock") or 0))
            pref = Decimal(str(row.get("Preferred Qty") or 0))
            if cur <= 0:
                out_of_stock += 1
            if pref > cur:
                restock_qty += pref - cur
        return [
            kpi_card(
                "below_reorder",
                "reports.summary_below_reorder",
                f"{below_reorder:,}",
                "fa5s.exclamation-triangle",
                "WARNING",
            ),
            kpi_card(
                "out_of_stock", "reports.summary_out_of_stock", f"{out_of_stock:,}", "fa5s.times-circle", "DANGER"
            ),
            kpi_card("restock_qty", "reports.summary_restock_qty", qty_str(restock_qty), "fa5s.dolly", "ACCENT"),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """List products where stock <= reorder point, with their default supplier."""
        with get_db_session() as session:
            # Filter products where stock <= reorder_point (excluding services and bundles #909)
            rows = (
                session.query(
                    Product.name_en,
                    Supplier.company_name.label("supplier_name"),
                    Product.stock_qty,
                    Product.reorder_point,
                    Product.preferred_qty,
                )
                .outerjoin(Supplier, Product.default_supplier_id == Supplier.id)
                .filter(Product.is_active)
                .filter(ProductService.stock_tracked())
                .filter(Product.stock_qty <= Product.reorder_point)
                .all()
            )

            data = [
                {
                    "Name": row.name_en,
                    "Supplier": row.supplier_name or "Unknown",
                    "Current Stock": round_quantity(row.stock_qty or 0),
                    "Reorder Point": round_quantity(row.reorder_point or 0),
                    "Preferred Qty": round_quantity(row.preferred_qty or 0),
                }
                for row in rows
            ]

            return pd.DataFrame(data)
