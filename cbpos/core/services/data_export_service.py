"""
Data export service for CB-POS.

Builds pandas DataFrames from database tables for export
to CSV, Excel, or PDF via ExportService.
"""

import logging
from datetime import datetime
from decimal import Decimal

import pandas as pd
from sqlalchemy.orm import joinedload

from cbpos.core.constants.features import Features
from cbpos.core.database import Database
from cbpos.core.models import Customer, Product, Sale
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.utils.date_ranges import range_for

logger = logging.getLogger(__name__)


def _flag_on(flag: str) -> bool:
    try:
        return FeatureFlags.is_on(flag)
    except Exception:
        return False


class DataExportService:
    """Builds DataFrames of business data for export."""

    @staticmethod
    def get_products_dataframe() -> pd.DataFrame:
        """Get all active products with round-trip-ready core and feature-enabled columns (#1095)."""
        include_unit_conv = _flag_on(Features.UNIT_CONVERSION)
        include_batches = _flag_on(Features.BATCHES) or _flag_on(Features.EXPIRY_DATES)
        include_weight = _flag_on(Features.WEIGHT_SCALE)
        include_price_board = _flag_on(Features.PRICE_BOARD)
        include_serial = _flag_on(Features.SERIAL_TRACKING)
        include_warranty = _flag_on(Features.WARRANTY)

        expected_cols = [
            "Barcode",
            "Name",
            "Name (Sinhala)",
            "Name (Tamil)",
            "Price",
            "Cost",
            "Stock",
            "Category",
            "Unit",
            "Reorder Point",
            "Preferred Qty",
            "Default Supplier",
        ]
        if include_unit_conv:
            expected_cols.extend(["Purchase Unit", "Purchase Factor"])
        if include_batches:
            expected_cols.append("Track Batches")
        if include_weight:
            expected_cols.append("Weighted")
        if include_price_board:
            expected_cols.append("Daily Price Board")
        if include_serial:
            expected_cols.append("Serial Mode")
        if include_warranty:
            expected_cols.append("Warranty Policy")

        def _stream_rows(session):
            query = (
                session.query(Product)
                .options(
                    joinedload(Product.category),
                    joinedload(Product.unit),
                    joinedload(Product.purchase_unit),
                    joinedload(Product.default_supplier),
                    joinedload(Product.warranty_policy),
                )
                .filter(Product.is_active.is_(True))
                .order_by(Product.name_en)
                .yield_per(500)
            )
            for p in query:
                row = {
                    "Barcode": p.barcode,
                    "Name": p.name_en,
                    "Name (Sinhala)": p.name_si or "",
                    "Name (Tamil)": p.name_ta or "",
                    "Price": p.price if p.price is not None else Decimal("0.00"),
                    "Cost": p.cost if p.cost is not None else Decimal("0.00"),
                    "Stock": p.stock_qty if p.stock_qty is not None else Decimal("0.000"),
                    "Category": p.category.name if p.category else "",
                    "Unit": p.unit.name if p.unit else "",
                    "Reorder Point": p.reorder_point if p.reorder_point is not None else Decimal("0.000"),
                    "Preferred Qty": p.preferred_qty,
                    "Default Supplier": p.default_supplier.company_name if p.default_supplier else "",
                }
                if include_unit_conv:
                    row["Purchase Unit"] = p.purchase_unit.name if p.purchase_unit else ""
                    row["Purchase Factor"] = p.purchase_factor
                if include_batches:
                    row["Track Batches"] = "Yes" if p.tracks_batches else "No"
                if include_weight:
                    row["Weighted"] = "Yes" if p.is_weighted else "No"
                if include_price_board:
                    row["Daily Price Board"] = "Yes" if p.price_changes_often else "No"
                if include_serial:
                    row["Serial Mode"] = p.serial_mode or "OFF"
                if include_warranty:
                    row["Warranty Policy"] = p.warranty_policy.name if p.warranty_policy else ""
                yield row

        db = Database()
        with db.get_session() as session:
            rows = list(_stream_rows(session))
            return pd.DataFrame(rows, columns=expected_cols)

    @staticmethod
    def get_customers_dataframe() -> pd.DataFrame:
        """
        Get all active customers.

        Returns:
            DataFrame with columns: Name, Company, Phone, Email, Credit Limit, Current Debt.
        """

        def _stream_rows(session):
            query = session.query(Customer).filter(Customer.is_active.is_(True)).order_by(Customer.name).yield_per(500)
            for c in query:
                yield {
                    "Name": c.name,
                    "Company": c.company_name or "",
                    "Phone": c.phone or "",
                    "Email": c.email or "",
                    "Credit Limit": c.credit_limit if c.credit_limit is not None else Decimal("0.00"),
                    "Current Debt": c.current_debt if c.current_debt is not None else Decimal("0.00"),
                }

        db = Database()
        with db.get_session() as session:
            rows = list(_stream_rows(session))
            return pd.DataFrame(rows)

    @staticmethod
    def get_sales_dataframe(
        start_date: datetime | None = None,
        end_date: datetime | None = None,
    ) -> pd.DataFrame:
        """
        Get sales with optional date range filter.

        Args:
            start_date: Filter sales on or after this date.
            end_date: Filter sales on or before this date.

        Returns:
            DataFrame with columns: Invoice, Date, Customer, Total, Payment, Status.
        """

        def _stream_rows(session):
            query = session.query(Sale).options(joinedload(Sale.customer)).order_by(Sale.date.desc())

            start_dt, end_dt = range_for(start_date, end_date)
            if start_dt:
                query = query.filter(Sale.date >= start_dt)
            if end_dt:
                query = query.filter(Sale.date < end_dt)

            for s in query.yield_per(500):
                yield {
                    "Invoice": s.document_number,
                    "Date": s.date.strftime("%Y-%m-%d %H:%M") if s.date else "",
                    "Customer": s.customer.name if s.customer else "Walk-in",
                    "Total": s.total_amount if s.total_amount is not None else Decimal("0.00"),
                    "VAT": s.tax_vat if s.tax_vat is not None else Decimal("0.00"),
                    "Payment": s.payment_method,
                    "Status": s.status,
                }

        db = Database()
        with db.get_session() as session:
            rows = list(_stream_rows(session))
            return pd.DataFrame(rows)
