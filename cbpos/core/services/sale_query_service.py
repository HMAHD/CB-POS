import logging
from datetime import datetime
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import joinedload, selectinload

from cbpos.core.database import Database
from cbpos.core.models import (
    Customer,
    Sale,
    SaleItem,
)
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.formatters import escape_like

logger = logging.getLogger(__name__)


class SaleQueryService:
    """
    Read-only service for querying sales data.
    Provides methods for fetching sale history, details, and recent sales.
    """

    @staticmethod
    def get_last_sale() -> Sale:
        """Return the most recent sale, detached from session."""
        db = Database()
        with db.get_session() as session:
            sale = (
                session.query(Sale)
                .options(
                    joinedload(Sale.items).joinedload(SaleItem.product),
                    joinedload(Sale.items).joinedload(SaleItem.batch),
                    joinedload(Sale.user),
                    joinedload(Sale.customer),
                    joinedload(Sale.payments),
                )
                .order_by(Sale.id.desc())
                .first()
            )
            if sale:
                _ = sale.customer
                _ = sale.user
                for it in sale.items:
                    _ = it.product
                    _ = it.batch
                    _ = it.warranties
                _ = sale.payments
                session.expunge_all()
            return sale

    @staticmethod
    def get_sales_history(
        from_date: datetime | None = None,
        to_date: datetime | None = None,
        search_term: str = None,
        limit: int = 500,
    ) -> list:
        """
        Fetch sales within a date range with optional search filter.

        Args:
            from_date: Optional start datetime
            to_date: Optional end datetime
            search_term: Optional receipt# or customer name/phone filter
            limit: Maximum number of results (default 500)

        Returns:
            List of detached Sale objects with eager-loaded relationships
        """
        start_dt, end_dt = range_for(from_date, to_date)
        db = Database()
        with db.get_session() as session:
            query = session.query(Sale)
            if start_dt is not None:
                query = query.filter(Sale.date >= start_dt)
            if end_dt is not None:
                query = query.filter(Sale.date < end_dt)

            if search_term:
                term = f"%{escape_like(search_term)}%"
                query = query.filter(
                    (Sale.document_number.like(term))
                    | (Sale.customer.has(Customer.name.ilike(term)))
                    | (Sale.customer.has(Customer.phone.like(term)))
                )

            sales = (
                query.options(
                    joinedload(Sale.user),
                    joinedload(Sale.customer),
                    selectinload(Sale.items).joinedload(SaleItem.product),
                    selectinload(Sale.items).joinedload(SaleItem.batch),
                    selectinload(Sale.payments),
                    selectinload(Sale.warranties),
                )
                .order_by(Sale.date.desc(), Sale.id.desc())
                .limit(limit)
                .all()
            )

            # Detach from session
            for sale in sales:
                for it in sale.items:
                    _ = it.batch
                session.expunge(sale)

            return sales

    @staticmethod
    def is_refund_document(sale) -> bool:
        """Return True when a sale record represents a credit note / refund document."""
        doc_number = getattr(sale, "document_number", None) or ""
        return (
            getattr(sale, "payment_method", "") == "REFUND"
            or bool(getattr(sale, "refund_of_sale_id", None))
            or str(doc_number).startswith("CN-")
        )

    @classmethod
    def resolve_display_status(cls, sale, refund_state: str = "NONE") -> tuple[str, str]:
        """Map a sale and its derived refund state to ``(label_key_or_status, pill_meaning)``.

        Shared across ReceiptReprintDialog and SaleHistoryDialog (AU14 B08).
        VOID always takes precedence so voided return documents render as Void (danger).
        """
        status = getattr(sale, "status", None) or "COMPLETED"
        if status == "VOID":
            return ("sale_history.status_void", "danger")
        if cls.is_refund_document(sale):
            return ("sale_history.status_refunded", "warning")
        if refund_state == "FULL":
            return ("history.pill_refunded", "info")
        if refund_state == "PARTIAL":
            return ("history.pill_part_refunded", "info")
        if status == "COMPLETED":
            return ("sale_history.status_completed", "success")
        return (status, "neutral")

    @staticmethod
    def get_refund_states(sale_ids: list[int], session=None) -> dict[int, str]:
        """Batch-load derived refund states for sales in a single SQL query (AU14 B08).

        Ignores VOID credit notes so a voided return never falsely marks the
        original sale as fully refunded.
        """
        if not sale_ids:
            return {}

        def _query(s) -> dict[int, str]:
            item_summary = (
                select(
                    SaleItem.sale_id.label("sale_id"),
                    func.count(SaleItem.id).label("item_count"),
                    func.sum(case((SaleItem.refunded_qty >= SaleItem.qty, 1), else_=0)).label("fully_refunded_count"),
                    func.sum(SaleItem.refunded_qty).label("total_refunded_qty"),
                )
                .where(SaleItem.sale_id.in_(sale_ids), SaleItem.qty > 0)
                .group_by(SaleItem.sale_id)
                .subquery()
            )
            refund_docs = (
                select(
                    Sale.refund_of_sale_id.label("refund_of_sale_id"),
                    func.count(Sale.id).label("refund_count"),
                )
                .where(Sale.refund_of_sale_id.in_(sale_ids), Sale.status != "VOID")
                .group_by(Sale.refund_of_sale_id)
                .subquery()
            )
            stmt = (
                select(
                    Sale.id,
                    func.coalesce(item_summary.c.item_count, 0).label("item_count"),
                    func.coalesce(item_summary.c.fully_refunded_count, 0).label("fully_refunded_count"),
                    func.coalesce(item_summary.c.total_refunded_qty, Decimal("0")).label("total_refunded_qty"),
                    func.coalesce(refund_docs.c.refund_count, 0).label("refund_count"),
                )
                .select_from(Sale)
                .outerjoin(item_summary, item_summary.c.sale_id == Sale.id)
                .outerjoin(refund_docs, refund_docs.c.refund_of_sale_id == Sale.id)
                .where(Sale.id.in_(sale_ids))
            )
            rows = s.execute(stmt).all()
            results: dict[int, str] = dict.fromkeys(sale_ids, "NONE")
            for row in rows:
                if row.item_count > 0:
                    if row.fully_refunded_count == row.item_count:
                        results[row.id] = "FULL"
                    elif row.total_refunded_qty > Decimal("0"):
                        results[row.id] = "PARTIAL"
                    elif row.refund_count > 0:
                        results[row.id] = "FULL"
                elif row.refund_count > 0:
                    results[row.id] = "FULL"
            return results

        if session is not None:
            return _query(session)
        with Database().get_session() as s:
            return _query(s)

    @staticmethod
    def find_receipts(search: str, from_date: datetime, to_date: datetime) -> dict[str, int]:
        """Resolve an exact number before suggesting recent partial matches."""
        with Database().get_session() as session:
            receipts = session.query(Sale.document_number, Sale.id)
            exact = receipts.add_columns(Sale.date).filter(Sale.document_number == search).one_or_none()
            if exact:
                # An older exact receipt must never fall through to a newer partial match.
                return {search: exact.id} if from_date <= exact.date < to_date else {}
            # Match the partial search's case rules before applying the time window.
            term = escape_like(search)
            matches = receipts.add_columns(Sale.date).filter(Sale.document_number.ilike(term, escape="\\")).all()
            if matches:
                return {row.document_number: row.id for row in matches if from_date <= row.date < to_date}
            return dict(
                receipts.filter(
                    Sale.date >= from_date,
                    Sale.date < to_date,
                    Sale.document_number.ilike(f"%{term}%", escape="\\"),
                )
                .order_by(Sale.date.desc())
                .limit(500)
                .all()
            )

    @staticmethod
    def get_sale_details(sale_id: int) -> Sale:
        """
        Fetch a single sale with all relationships loaded.

        Args:
            sale_id: Sale ID to fetch

        Returns:
            Detached Sale object or None
        """
        db = Database()
        with db.get_session() as session:
            sale = session.get(
                Sale,
                sale_id,
                options=[
                    joinedload(Sale.items).joinedload(SaleItem.product),
                    joinedload(Sale.items).joinedload(SaleItem.batch),
                    joinedload(Sale.user),
                    joinedload(Sale.customer),
                    joinedload(Sale.payments),
                ],
            )
            if sale:
                _ = sale.customer
                _ = sale.user
                for it in sale.items:
                    _ = it.product
                    _ = it.batch
                    _ = it.warranties
                _ = sale.payments
                session.expunge_all()
            return sale
