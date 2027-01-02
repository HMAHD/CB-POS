"""Dashboard data service for KPIs, charts, and periodic reports."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Integer, and_, case, extract, func
from sqlalchemy.orm import joinedload

from cbpos.core.constants.status import DocumentStatus, ShiftStatus
from cbpos.core.database import Database
from cbpos.core.models import (
    Category,
    Customer,
    Product,
    Sale,
    SaleItem,
    SalePayment,
    Shift,
)
from cbpos.core.reports.sale_filters import completed_sales, revenue_documents
from cbpos.core.services.product_service import ProductService
from cbpos.core.utils.date_ranges import day_range, range_for

MONTH_NAMES = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


@contextmanager
def _session():
    """Yield a DB session via the Database singleton."""
    db = Database()
    with db.get_session() as session:
        yield session


def _decimal(value) -> Decimal:
    """Safely convert a query scalar to Decimal."""
    return Decimal(str(value)) if value else Decimal("0")


class DashboardService:
    """Read-only aggregation queries backing the management dashboard's KPIs and charts."""

    # ------------------------------------------------------------------
    # Today / Yesterday KPIs (kept for backward compatibility)
    # ------------------------------------------------------------------

    @staticmethod
    def get_kpis() -> dict:
        """Today's KPIs: total_sales, txn_count, items_sold, avg_sale,
        low_stock_count, active_staff."""
        with _session() as session:
            start_dt, end_dt = day_range(date.today())

            total_sales = _decimal(
                session.query(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                            else_=Sale.total_amount,
                        )
                    )
                )
                .filter(Sale.date >= start_dt, Sale.date < end_dt, revenue_documents())
                .scalar()
            )

            txn_count = (
                session.query(func.count(Sale.id))
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    completed_sales(),
                )
                .scalar()
                or 0
            )

            items_sold = _decimal(
                session.query(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.qty)),
                            else_=SaleItem.qty,
                        )
                    )
                )
                .join(Sale, SaleItem.sale_id == Sale.id)
                .filter(Sale.date >= start_dt, Sale.date < end_dt, revenue_documents())
                .scalar()
            )

            avg_sale = total_sales / Decimal(str(txn_count)) if txn_count > 0 else Decimal("0")

            low_stock_count = (
                session.query(func.count(Product.id))
                .filter(Product.is_active)
                .filter(ProductService.stock_tracked())
                .filter(Product.stock_qty <= Product.reorder_point)
                .scalar()
                or 0
            )

            active_staff = session.query(func.count(Shift.id)).filter(Shift.status == ShiftStatus.OPEN).scalar() or 0

            return {
                "total_sales": total_sales,
                "txn_count": txn_count,
                "items_sold": items_sold,
                "avg_sale": avg_sale,
                "low_stock_count": low_stock_count,
                "active_staff": active_staff,
            }

    @staticmethod
    def get_yesterday_kpis() -> dict:
        """Yesterday's KPIs for trend calculation."""
        with _session() as session:
            start_dt, end_dt = day_range(date.today() - timedelta(days=1))

            total_sales = _decimal(
                session.query(func.sum(Sale.total_amount))
                .filter(Sale.date >= start_dt, Sale.date < end_dt, revenue_documents())
                .scalar()
            )

            txn_count = (
                session.query(func.count(Sale.id))
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    completed_sales(),
                )
                .scalar()
                or 0
            )

            items_sold = _decimal(
                session.query(func.sum(SaleItem.qty))
                .join(Sale, SaleItem.sale_id == Sale.id)
                .filter(Sale.date >= start_dt, Sale.date < end_dt, revenue_documents())
                .scalar()
            )

            avg_sale = total_sales / Decimal(str(txn_count)) if txn_count > 0 else Decimal("0")

            return {
                "total_sales": total_sales,
                "txn_count": txn_count,
                "items_sold": items_sold,
                "avg_sale": avg_sale,
            }

    @staticmethod
    def get_today_tax_summary() -> dict:
        """Today's tax summary: VAT collected, SSCL liability, net revenue."""
        with _session() as session:
            start_dt, end_dt = day_range(date.today())

            row = (
                session.query(
                    func.coalesce(func.sum(Sale.tax_vat), 0),
                    func.coalesce(func.sum(Sale.tax_sscl), 0),
                    func.coalesce(func.sum(Sale.net_revenue), 0),
                )
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .one()
            )

            return {
                "vat": _decimal(row[0]),
                "sscl": _decimal(row[1]),
                "net_revenue": _decimal(row[2]),
            }

    # ------------------------------------------------------------------
    # Yearly / Monthly
    # ------------------------------------------------------------------

    @staticmethod
    def _monthly_sales_query(session, year: int):
        """Build the query for monthly sales aggregation across a year."""
        year_start = datetime(year, 1, 1)
        year_end = datetime(year + 1, 1, 1)
        return (
            session.query(
                func.cast(extract("month", Sale.date), Integer).label("month"),
                func.sum(
                    case(
                        (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                        else_=Sale.total_amount,
                    )
                ).label("total"),
            )
            .filter(
                Sale.date >= year_start,
                Sale.date < year_end,
                Sale.status == DocumentStatus.COMPLETED,
            )
            .group_by("month")
        )

    @staticmethod
    def get_monthly_sales(year: int) -> list[dict]:
        """Monthly sales totals for a given year (12 entries)."""
        with _session() as session:
            rows = DashboardService._monthly_sales_query(session, year).all()

            month_map = {r.month: _decimal(r.total) for r in rows}
            return [
                {
                    "month": i,
                    "label": MONTH_NAMES[i - 1][:3],
                    "total": month_map.get(i, Decimal("0")),
                }
                for i in range(1, 13)
            ]

    @staticmethod
    def summarize_monthly_sales(monthly: list[dict]) -> dict:
        """Derive yearly total and top performing month from pre-fetched monthly rows."""
        if not monthly:
            return {
                "total": Decimal("0"),
                "top_month_name": MONTH_NAMES[0],
                "top_month_total": Decimal("0"),
            }
        yearly_total = sum((m["total"] for m in monthly), Decimal("0"))
        top = max(monthly, key=lambda m: m["total"])
        return {
            "total": yearly_total,
            "top_month_name": MONTH_NAMES[top["month"] - 1],
            "top_month_total": top["total"],
        }

    @staticmethod
    def get_yearly_summary(year: int, monthly: list[dict] | None = None) -> dict:
        """Yearly total and top performing month, reusing ``monthly`` when already fetched."""
        if monthly is None:
            monthly = DashboardService.get_monthly_sales(year)
        return DashboardService.summarize_monthly_sales(monthly)

    # ------------------------------------------------------------------
    # Periodic (date-range) queries
    # ------------------------------------------------------------------

    @staticmethod
    def get_period_top_products(start_date: date, end_date: date, limit: int = 5) -> list[dict]:
        """Top products by revenue within a date range."""
        with _session() as session:
            start_dt, end_dt = range_for(start_date, end_date)
            rows = (
                session.query(
                    Product.name_en,
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.subtotal)),
                            else_=SaleItem.subtotal,
                        )
                    ).label("total"),
                )
                .join(SaleItem, SaleItem.product_id == Product.id)
                .join(Sale, SaleItem.sale_id == Sale.id)
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .group_by(Product.id)
                .order_by(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.subtotal)),
                            else_=SaleItem.subtotal,
                        )
                    ).desc()
                )
                .limit(limit)
                .all()
            )

            return [{"name": r[0], "total": _decimal(r[1])} for r in rows]

    @staticmethod
    def _hourly_sales_query(session, start_date: date, end_date: date):
        """Build the query for hourly sales distribution within a date range."""
        start_dt, end_dt = range_for(start_date, end_date)
        return (
            session.query(
                func.cast(extract("hour", Sale.date), Integer).label("hour"),
                func.sum(
                    case(
                        (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                        else_=Sale.total_amount,
                    )
                ).label("total"),
            )
            .filter(
                Sale.date >= start_dt,
                Sale.date < end_dt,
                revenue_documents(),
            )
            .group_by("hour")
        )

    @staticmethod
    def get_hourly_sales(start_date: date, end_date: date) -> list[dict]:
        """Hourly sales distribution across all 24 hours (0-23) within a date range."""
        with _session() as session:
            rows = DashboardService._hourly_sales_query(session, start_date, end_date).all()

            hour_map = {r.hour: _decimal(r.total) for r in rows}

            results = []
            for h in range(24):
                if h == 0:
                    label = "12AM"
                elif h < 12:
                    label = f"{h}AM"
                elif h == 12:
                    label = "12PM"
                else:
                    label = f"{h - 12}PM"
                results.append(
                    {
                        "hour": h,
                        "label": label,
                        "total": hour_map.get(h, Decimal("0")),
                    }
                )
            return results

    @staticmethod
    def get_period_stats(start_date: date, end_date: date) -> dict:
        """Quick stats for a date range: total_sales, txn_count, avg_order,
        items_sold, unique_customers.

        ``total_sales`` and ``items_sold`` include completed sales and refunds
        (voids excluded). ``txn_count`` and ``unique_customers`` count ordinary
        completed sales only so void-only and refund-only customers do not
        inflate unique customer counts alongside zero transactions.
        """
        with _session() as session:
            start_dt, end_dt = range_for(start_date, end_date)
            is_completed_sale = completed_sales()

            header = (
                session.query(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                            else_=Sale.total_amount,
                        )
                    ).label("total_sales"),
                    func.count(case((is_completed_sale, Sale.id))).label("txn_count"),
                    func.count(
                        func.distinct(case((and_(is_completed_sale, Sale.customer_id.is_not(None)), Sale.customer_id)))
                    ).label("unique_customers"),
                )
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .one()
            )

            total_sales = _decimal(header.total_sales)
            txn_count = header.txn_count or 0
            unique_customers = header.unique_customers or 0

            # Keep item quantity aggregation separate so joining SaleItem never multiplies money.
            items_sold = _decimal(
                session.query(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.qty)),
                            else_=SaleItem.qty,
                        )
                    )
                )
                .join(Sale, SaleItem.sale_id == Sale.id)
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .scalar()
            )

            avg_order = total_sales / Decimal(str(txn_count)) if txn_count > 0 else Decimal("0")

            return {
                "total_sales": total_sales,
                "txn_count": txn_count,
                "avg_order": avg_order,
                "items_sold": items_sold,
                "unique_customers": unique_customers,
            }

    @staticmethod
    def get_top_categories(start_date: date, end_date: date, limit: int = 6) -> list[dict]:
        """Top selling categories by revenue within a date range."""
        with _session() as session:
            start_dt, end_dt = range_for(start_date, end_date)
            rows = (
                session.query(
                    Category.name,
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.subtotal)),
                            else_=SaleItem.subtotal,
                        )
                    ).label("total"),
                )
                .select_from(SaleItem)
                .join(Product, SaleItem.product_id == Product.id)
                .outerjoin(Category, Product.category_id == Category.id)
                .join(Sale, SaleItem.sale_id == Sale.id)
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .group_by(Category.name)
                .order_by(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.subtotal)),
                            else_=SaleItem.subtotal,
                        )
                    ).desc()
                )
                .limit(limit)
                .all()
            )

            return [{"name": r[0], "total": _decimal(r[1])} for r in rows]

    @staticmethod
    def get_top_customers(start_date: date, end_date: date, limit: int = 5) -> list[dict]:
        """Top customers by spend within a date range."""
        with _session() as session:
            start_dt, end_dt = range_for(start_date, end_date)
            rows = (
                session.query(
                    Customer.name,
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                            else_=Sale.total_amount,
                        )
                    ).label("total"),
                )
                .join(Sale, Sale.customer_id == Customer.id)
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .group_by(Customer.id)
                .order_by(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(Sale.total_amount)),
                            else_=Sale.total_amount,
                        )
                    ).desc()
                )
                .limit(limit)
                .all()
            )

            return [{"name": r[0], "total": _decimal(r[1])} for r in rows]

    # ------------------------------------------------------------------
    # Legacy helpers (kept for backward compatibility)
    # ------------------------------------------------------------------

    @staticmethod
    def get_recent_sales(limit: int = 10) -> list:
        """Last N completed sales with time, doc#, customer, payment, total."""
        with _session() as session:
            sales = (
                session.query(Sale)
                .options(
                    joinedload(Sale.customer),
                    joinedload(Sale.payments),
                )
                .filter(Sale.status == DocumentStatus.COMPLETED)
                .order_by(Sale.date.desc())
                .limit(limit)
                .all()
            )

            results = []
            for sale in sales:
                payment_methods = ", ".join(p.payment_method for p in sale.payments) if sale.payments else "N/A"
                customer_name = sale.customer.name if sale.customer else "Walk-in"
                results.append(
                    {
                        "time": (sale.date.strftime("%H:%M") if sale.date else ""),
                        "doc_number": sale.document_number or "",
                        "customer": customer_name,
                        "payment": payment_methods,
                        "total": (
                            _decimal(-abs(sale.total_amount or 0))
                            if sale.refund_of_sale_id is not None
                            else _decimal(sale.total_amount)
                        ),
                    }
                )
            return results

    @staticmethod
    def get_top_selling_today(limit: int = 5) -> list:
        """Top products by quantity sold today."""
        with _session() as session:
            start_dt, end_dt = day_range(date.today())

            rows = (
                session.query(
                    Product.name_en,
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.qty)),
                            else_=SaleItem.qty,
                        )
                    ).label("total_qty"),
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.subtotal)),
                            else_=SaleItem.subtotal,
                        )
                    ).label("total_revenue"),
                )
                .join(SaleItem, SaleItem.product_id == Product.id)
                .join(Sale, SaleItem.sale_id == Sale.id)
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .group_by(Product.id)
                .order_by(
                    func.sum(
                        case(
                            (Sale.refund_of_sale_id.is_not(None), -func.abs(SaleItem.qty)),
                            else_=SaleItem.qty,
                        )
                    ).desc()
                )
                .limit(limit)
                .all()
            )

            return [
                {
                    "name": row[0],
                    "qty": _decimal(row[1]),
                    "revenue": _decimal(row[2]),
                }
                for row in rows
            ]

    @staticmethod
    def get_payment_breakdown() -> list:
        """Payment method totals for today, grouped by method_kind (#845)."""
        with _session() as session:
            start_dt, end_dt = day_range(date.today())

            rows = (
                session.query(
                    SalePayment.method_kind,
                    func.sum(SalePayment.amount).label("total"),
                )
                .join(Sale, SalePayment.sale_id == Sale.id)
                .filter(
                    Sale.date >= start_dt,
                    Sale.date < end_dt,
                    revenue_documents(),
                )
                .group_by(SalePayment.method_kind)
                .order_by(func.sum(SalePayment.amount).desc())
                .all()
            )

            return [
                {
                    "method": row[0],
                    "method_kind": row[0],
                    "total": _decimal(row[1]),
                }
                for row in rows
            ]
