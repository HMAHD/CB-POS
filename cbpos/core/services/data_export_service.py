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
from cbpos.core.services.import_service import PRODUCT_EXPORT_HEADERS
from cbpos.core.utils.date_ranges import range_for

logger = logging.getLogger(__name__)


def _flag_on(flag: str) -> bool:
    try:
        return FeatureFlags.is_on(flag)
    except Exception:
        return False


CUSTOMER_EXPORT_COLUMNS = ["Name", "Company", "Phone", "Email", "Credit Limit", "Current Debt"]
SALES_EXPORT_COLUMNS = ["Invoice", "Date", "Customer", "Total", "VAT", "Payment", "Status"]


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
            PRODUCT_EXPORT_HEADERS["barcode"],
            PRODUCT_EXPORT_HEADERS["name_en"],
            PRODUCT_EXPORT_HEADERS["name_si"],
            PRODUCT_EXPORT_HEADERS["name_ta"],
            PRODUCT_EXPORT_HEADERS["price"],
            PRODUCT_EXPORT_HEADERS["cost"],
            PRODUCT_EXPORT_HEADERS["stock_qty"],
            PRODUCT_EXPORT_HEADERS["category"],
            PRODUCT_EXPORT_HEADERS["unit"],
            PRODUCT_EXPORT_HEADERS["reorder_point"],
            PRODUCT_EXPORT_HEADERS["preferred_qty"],
            PRODUCT_EXPORT_HEADERS["default_supplier"],
            PRODUCT_EXPORT_HEADERS["is_service"],
            PRODUCT_EXPORT_HEADERS["is_age_restricted"],
            PRODUCT_EXPORT_HEADERS["price_change_allowed"],
        ]
        if include_unit_conv:
            expected_cols.extend([PRODUCT_EXPORT_HEADERS["purchase_unit"], PRODUCT_EXPORT_HEADERS["purchase_factor"]])
        if include_batches:
            expected_cols.append(PRODUCT_EXPORT_HEADERS["tracks_batches"])
        if include_weight:
            expected_cols.append(PRODUCT_EXPORT_HEADERS["is_weighted"])
        if include_price_board:
            expected_cols.append(PRODUCT_EXPORT_HEADERS["price_changes_often"])
        if include_serial:
            expected_cols.append(PRODUCT_EXPORT_HEADERS["serial_mode"])
        if include_warranty:
            expected_cols.append(PRODUCT_EXPORT_HEADERS["warranty_policy"])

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
                    PRODUCT_EXPORT_HEADERS["barcode"]: p.barcode,
                    PRODUCT_EXPORT_HEADERS["name_en"]: p.name_en,
                    PRODUCT_EXPORT_HEADERS["name_si"]: p.name_si or "",
                    PRODUCT_EXPORT_HEADERS["name_ta"]: p.name_ta or "",
                    PRODUCT_EXPORT_HEADERS["price"]: p.price if p.price is not None else Decimal("0.00"),
                    PRODUCT_EXPORT_HEADERS["cost"]: p.cost if p.cost is not None else Decimal("0.00"),
                    PRODUCT_EXPORT_HEADERS["stock_qty"]: p.stock_qty if p.stock_qty is not None else Decimal("0.000"),
                    PRODUCT_EXPORT_HEADERS["category"]: p.category.name if p.category else "",
                    PRODUCT_EXPORT_HEADERS["unit"]: p.unit.name if p.unit else "",
                    PRODUCT_EXPORT_HEADERS["reorder_point"]: (
                        p.reorder_point if p.reorder_point is not None else Decimal("0.000")
                    ),
                    PRODUCT_EXPORT_HEADERS["preferred_qty"]: p.preferred_qty,
                    PRODUCT_EXPORT_HEADERS["default_supplier"]: (
                        p.default_supplier.company_name if p.default_supplier else ""
                    ),
                    PRODUCT_EXPORT_HEADERS["is_service"]: "Yes" if p.is_service else "No",
                    PRODUCT_EXPORT_HEADERS["is_age_restricted"]: "Yes" if p.is_age_restricted else "No",
                    PRODUCT_EXPORT_HEADERS["price_change_allowed"]: "Yes" if p.price_change_allowed else "No",
                }
                if include_unit_conv:
                    row[PRODUCT_EXPORT_HEADERS["purchase_unit"]] = p.purchase_unit.name if p.purchase_unit else ""
                    row[PRODUCT_EXPORT_HEADERS["purchase_factor"]] = p.purchase_factor
                if include_batches:
                    row[PRODUCT_EXPORT_HEADERS["tracks_batches"]] = "Yes" if p.tracks_batches else "No"
                if include_weight:
                    row[PRODUCT_EXPORT_HEADERS["is_weighted"]] = "Yes" if p.is_weighted else "No"
                if include_price_board:
                    row[PRODUCT_EXPORT_HEADERS["price_changes_often"]] = "Yes" if p.price_changes_often else "No"
                if include_serial:
                    row[PRODUCT_EXPORT_HEADERS["serial_mode"]] = p.serial_mode or "OFF"
                if include_warranty:
                    row[PRODUCT_EXPORT_HEADERS["warranty_policy"]] = p.warranty_policy.name if p.warranty_policy else ""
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
            return pd.DataFrame(rows, columns=CUSTOMER_EXPORT_COLUMNS)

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
            return pd.DataFrame(rows, columns=SALES_EXPORT_COLUMNS)
