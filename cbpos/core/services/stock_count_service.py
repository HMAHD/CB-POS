"""Service for managing physical stock take (count → compare → adjust) workflow."""

import logging
from collections import defaultdict
from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, update
from sqlalchemy.orm import Session, joinedload

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import Database
from cbpos.core.models import AuditLog, Document, Product, ProductBatch, Role, StockCount, StockCountItem, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.document_service import DocumentService
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.stock_service import StockService
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.money import round_money, round_qty

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class VarianceTotals:
    """A stock count's two value-variance figures (#644).

    Attributes:
        net: Signed sum of every line's variance value -- surpluses minus
            shortages. +500 and -500 give 0.
        discrepancy: Sum of the absolute variance values -- how far the
            shelf is from the records in total. +500 and -500 give 1,000.
            This is what ``StockCount.total_variance_value`` stores.
    """

    net: Decimal
    discrepancy: Decimal


@dataclass(frozen=True, slots=True)
class _Authorization:
    operator_id: int
    approver_id: int
    permission: str


_draft_grant: ContextVar[_Authorization | None] = ContextVar("stock_count_draft", default=None)


class OverrideCancelled(PermissionError):
    """The operator dismissed or failed the manager prompt."""


class StockCountService:
    """Service for physical stock count lifecycle."""

    @staticmethod
    def variance_totals(items: Iterable[StockCountItem]) -> VarianceTotals:
        """
        Net variance and total discrepancy of stock count lines, at cost.

        The single place both figures are computed, so every screen shows
        the same numbers (#644). Lines not counted yet (no variance value)
        are skipped.

        Args:
            items: Stock count lines (anything with ``variance_value``).

        Returns:
            VarianceTotals with ``net`` and ``discrepancy``, rounded to money.
        """
        values = [item.variance_value for item in items if item.variance_value is not None]
        net = sum(values, Decimal("0"))
        discrepancy = sum((abs(value) for value in values), Decimal("0"))
        return VarianceTotals(net=round_money(net), discrepancy=round_money(discrepancy))

    @staticmethod
    @contextmanager
    def authorize_draft(parent):
        """Share one manager prompt across the writes made by a single scan or edit."""
        grant = StockCountService._request_authorization(Permissions.STOCK_TAKE_CREATE, parent)
        token = _draft_grant.set(grant)
        try:
            yield grant
        finally:
            _draft_grant.reset(token)

    @staticmethod
    def _approval(parent) -> _Authorization | None:
        if parent is None:
            return None
        grant = StockCountService._request_authorization(Permissions.STOCK_TAKE_APPROVE, parent)
        if not grant:
            raise OverrideCancelled
        return grant

    @staticmethod
    def _request_authorization(permission: str, parent) -> _Authorization | None:
        """Prompt for a manager if necessary, retaining the identity of the logged-in operator."""
        from cbpos.core.utils.permission_helper import check_permission_with_override

        operator = AuthService.get_current_user()
        if not operator:
            return None
        operator_id = operator.id
        approver = check_permission_with_override(permission, parent)
        return _Authorization(operator_id, approver.id, permission) if approver else None

    @staticmethod
    def _authorize(
        session: Session, permission: str, authorization: _Authorization | None, user_id: int | None = None
    ) -> tuple[int, int]:
        """Recheck the operator and authorizing account in the write transaction."""
        current = AuthService.get_current_user()
        if current is None or (user_id is not None and user_id != current.id):
            raise PermissionError("Stock count requires the signed-in operator")
        operator_id = current.id
        if (
            permission == Permissions.STOCK_TAKE_CREATE
            and authorization is not None
            and authorization is not _draft_grant.get()
        ):
            raise PermissionError("Draft authorization is invalid or has expired")
        if authorization and (authorization.operator_id != operator_id or authorization.permission != permission):
            raise PermissionError("Stock count authorization does not match this action")
        actor_id = authorization.approver_id if authorization else operator_id
        actor = session.get(
            User, actor_id, options=[joinedload(User.role).joinedload(Role.permissions)], populate_existing=True
        )
        operator = actor if operator_id == actor_id else session.get(User, operator_id, populate_existing=True)
        if (
            not operator
            or not operator.is_active
            or not operator.role_id
            or not actor
            or not actor.is_active
            or not PermissionService.user_has_permission(actor, permission)
        ):
            raise PermissionError(f"Permission denied: {permission} required")
        return operator_id, actor_id

    @staticmethod
    def _audit(session: Session, count_id: int, operator_id: int, approver_id: int, action: str) -> None:
        session.add(
            AuditLog(
                user_id=operator_id,
                action=action,
                event_type="TRANSACTION",
                details=f"stock_count_id={count_id}, operator_id={operator_id}, approver_id={approver_id}",
            )
        )

    @staticmethod
    def create_stock_count(
        user_id: int, note: str | None = None, *, authorization: _Authorization | None = None
    ) -> StockCount:
        """
        Create a new stock count document in DRAFT status.

        Args:
            user_id: User initiating the count.
            note: Optional description/note for this count.

        Returns:
            The created StockCount document.
        """
        db = Database()
        with db.get_session() as session:
            operator_id, actor_id = StockCountService._authorize(
                session, Permissions.STOCK_TAKE_CREATE, authorization, user_id
            )
            document_number = DocumentService.generate_number("STOCK_COUNT", session=session)
            stock_count = StockCount(
                document_number=document_number,
                type="stock_count",
                date=datetime.now(),
                user_id=operator_id,
                status=DocumentStatus.DRAFT,
                note=note,
                total_variance_value=Decimal("0.00"),
            )
            session.add(stock_count)
            if actor_id != operator_id:
                session.flush()
                StockCountService._audit(session, stock_count.id, operator_id, actor_id, "STOCK_COUNT_CREATE")
            session.commit()
            session.refresh(stock_count)
            return stock_count

    @staticmethod
    def _validate_count_lines(items: Iterable[StockCountItem]) -> None:
        """Refuse ambiguous historical rows rather than choosing which count to keep."""
        seen: dict[int, set[int | None]] = {}
        for item in items:
            if item.product and item.product.tracks_batches != (item.batch_id is not None):
                raise ValueError("stock_count_tracking_changed")
            lots = seen.setdefault(item.product_id, set())
            # A null lot covers the entire product, so it overlaps every individual lot.
            if item.batch_id in lots or None in lots or (item.batch_id is None and lots):
                raise ValueError("Product already in this stock count.")
            lots.add(item.batch_id)

    @staticmethod
    def add_all_products(
        stock_count_id: int, category_id: int | None = None, *, authorization: _Authorization | None = None
    ) -> int:
        """
        Snapshot current stock for all active products as expected quantities.

        Args:
            stock_count_id: The stock count to add items to.
            category_id: Optional filter by category.

        Returns:
            Number of items added.
        """
        db = Database()
        with db.get_session() as session:
            StockCountService._authorize(session, Permissions.STOCK_TAKE_CREATE, authorization)
            stock_count = session.get(StockCount, stock_count_id)
            if not stock_count or stock_count.status != DocumentStatus.DRAFT:
                raise ValueError("Stock count not found or not in DRAFT status.")

            existing: dict[int, set[int | None]] = {}
            for product_id, batch_id in session.query(StockCountItem.product_id, StockCountItem.batch_id).filter(
                StockCountItem.stock_count_id == stock_count_id
            ):
                existing.setdefault(product_id, set()).add(batch_id)

            query = session.query(Product).filter(
                Product.is_active.is_(True),
                Product.is_service.is_(False),
            )
            if category_id:
                query = query.filter(Product.category_id == category_id)

            products = query.all()
            tracked = [p.id for p in products if p.tracks_batches and None not in existing.get(p.id, ())]
            active: dict[int, list[ProductBatch]] = defaultdict(list)
            # Bound the number of parameters on older SQLite installations.
            for start in range(0, len(tracked), 500):
                for batch in session.query(ProductBatch).filter(
                    ProductBatch.product_id.in_(tracked[start : start + 500]), ProductBatch.is_active.is_(True)
                ):
                    active[batch.product_id].append(batch)
            count = 0

            for product in products:
                lots = existing.get(product.id, set())
                if None in lots:
                    continue
                if product.tracks_batches:
                    batches = active[product.id]
                    if not batches:
                        from cbpos.core.services.batch_service import BatchService

                        opening_b = BatchService.create_synthetic_opening_batch(product, session=session)
                        batches = [opening_b] if opening_b else []

                    for b in batches:
                        if b.id in lots:
                            continue
                        item = StockCountItem(
                            stock_count_id=stock_count_id,
                            product_id=product.id,
                            batch_id=b.id,
                            expected_qty=b.qty_on_hand,
                        )
                        session.add(item)
                        count += 1
                    continue

                if lots:
                    continue

                item = StockCountItem(
                    stock_count_id=stock_count_id,
                    product_id=product.id,
                    expected_qty=product.stock_qty,
                )
                session.add(item)
                count += 1

            session.commit()
            logger.info(
                "Added %d products to stock count %s",
                count,
                stock_count.document_number,
            )
            return count

    @staticmethod
    def add_single_item(
        stock_count_id: int,
        product_id: int,
        batch_id: int | None = None,
        *,
        authorization: _Authorization | None = None,
    ) -> StockCountItem:
        """Add a single product (or specific batch) to the stock count (e.g. via barcode scan)."""
        db = Database()
        with db.get_session() as session:
            StockCountService._authorize(session, Permissions.STOCK_TAKE_CREATE, authorization)
            stock_count = session.get(StockCount, stock_count_id)
            if not stock_count or stock_count.status != DocumentStatus.DRAFT:
                raise ValueError("Stock count not found or not in DRAFT status.")

            product = session.get(Product, product_id)
            if not product:
                raise ValueError("Product not found.")
            if product.is_service:
                raise ValueError("Service items are not stock-counted.")

            existing_lots = {
                lot
                for (lot,) in session.query(StockCountItem.batch_id).filter_by(
                    stock_count_id=stock_count_id, product_id=product_id
                )
            }
            if None in existing_lots:
                raise ValueError("Product already in this stock count.")

            if batch_id is not None:
                if batch_id in existing_lots:
                    raise ValueError("Product batch already in this stock count.")

                batch = session.get(ProductBatch, batch_id)
                expected = batch.qty_on_hand if batch else Decimal("0.000")
                item = StockCountItem(
                    stock_count_id=stock_count_id,
                    product_id=product_id,
                    batch_id=batch_id,
                    expected_qty=expected,
                )
                session.add(item)
                session.commit()
                session.refresh(item)
                return item

            # batch_id is None
            if getattr(product, "tracks_batches", False):
                from cbpos.core.services.batch_service import BatchService

                batches = (
                    session.query(ProductBatch)
                    .filter(ProductBatch.product_id == product_id, ProductBatch.is_active.is_(True))
                    .all()
                )
                if not batches:
                    opening_b = BatchService.create_synthetic_opening_batch(product, session=session)
                    batches = [opening_b] if opening_b else []

                if batches:
                    first_item = None
                    for b in batches:
                        if b.id not in existing_lots:
                            it = StockCountItem(
                                stock_count_id=stock_count_id,
                                product_id=product_id,
                                batch_id=b.id,
                                expected_qty=b.qty_on_hand,
                            )
                            session.add(it)
                            if first_item is None:
                                first_item = it
                    if first_item is not None:
                        session.commit()
                        session.refresh(first_item)
                        return first_item
                    raise ValueError("Product already in this stock count.")

            if existing_lots:
                raise ValueError("Product already in this stock count.")

            item = StockCountItem(
                stock_count_id=stock_count_id,
                product_id=product_id,
                expected_qty=product.stock_qty,
            )
            session.add(item)
            session.commit()
            session.refresh(item)
            return item

    @staticmethod
    def update_count(
        item_id: int, counted_qty: Decimal, *, authorization: _Authorization | None = None
    ) -> StockCountItem:
        """
        Set the counted quantity for an item and calculate variance.

        Args:
            item_id: StockCountItem ID.
            counted_qty: Physical count entered by user.

        Returns:
            Updated StockCountItem with variance calculated.
        """
        db = Database()
        with db.get_session() as session:
            StockCountService._authorize(session, Permissions.STOCK_TAKE_CREATE, authorization)
            item = session.get(StockCountItem, item_id)
            if not item:
                raise ValueError("Stock count item not found.")

            stock_count = session.get(StockCount, item.stock_count_id)
            if stock_count and stock_count.status != DocumentStatus.DRAFT:
                raise ValueError("Stock count is not in DRAFT status.")

            product = session.get(Product, item.product_id)

            # #861: Snapshot expected_qty when the line is first counted
            if item.counted_qty is None:
                if item.batch_id:
                    batch = session.get(ProductBatch, item.batch_id)
                    if batch:
                        item.expected_qty = batch.qty_on_hand
                elif product:
                    item.expected_qty = product.stock_qty

            item.counted_qty = round_qty(counted_qty)
            item.variance_qty = round_qty(item.counted_qty - item.expected_qty)

            # Calculate variance value using product cost
            if product:
                item.variance_value = round_money(item.variance_qty * product.cost)
            else:
                item.variance_value = Decimal("0.00")

            session.commit()
            session.refresh(item)
            return item

    @staticmethod
    def increment_count(item_id: int, by: Decimal, *, authorization: _Authorization | None = None) -> StockCountItem:
        """
        Add ``by`` to an item's counted quantity (uncounted counts as 0).

        Used when a product already in the count is scanned or added again,
        so it is counted up instead of rejected (#615). The addition runs in
        SQL against the stored count, so a count saved meanwhile (a quick
        second scan, another terminal) is added to, never overwritten with
        a stale value plus ``by`` (#548).

        Args:
            item_id: StockCountItem ID.
            by: Quantity to add to the current count.

        Returns:
            Updated StockCountItem with variance recalculated.

        Raises:
            ValueError: If the item is missing or its count is not in DRAFT.
        """
        db = Database()
        with db.get_session() as session:
            StockCountService._authorize(session, Permissions.STOCK_TAKE_CREATE, authorization)
            item = session.get(StockCountItem, item_id)
            if not item:
                raise ValueError("Stock count item not found.")

            stock_count = session.get(StockCount, item.stock_count_id)
            if not stock_count or stock_count.status != DocumentStatus.DRAFT:
                raise ValueError("Stock count not found or not in DRAFT status.")

            product = session.get(Product, item.product_id)

            # #861: Snapshot expected_qty when the line is first counted
            if item.counted_qty is None:
                if item.batch_id:
                    batch = session.get(ProductBatch, item.batch_id)
                    if batch:
                        item.expected_qty = batch.qty_on_hand
                elif product:
                    item.expected_qty = product.stock_qty

            session.execute(
                update(StockCountItem)
                .where(StockCountItem.id == item_id)
                .values(
                    counted_qty=func.coalesce(StockCountItem.counted_qty, 0) + by,
                    expected_qty=item.expected_qty,
                )
                .execution_options(synchronize_session=False)
            )
            session.refresh(item)
            item.counted_qty = round_qty(item.counted_qty)
            item.variance_qty = round_qty(item.counted_qty - item.expected_qty)

            if product:
                item.variance_value = round_money(item.variance_qty * product.cost)
            else:
                item.variance_value = Decimal("0.00")

            session.commit()
            session.refresh(item)
            return item

    @staticmethod
    def remove_item(item_id: int, *, authorization: _Authorization | None = None) -> bool:
        """
        Remove an uncounted item from the stock count.

        Args:
            item_id: StockCountItem ID.

        Returns:
            True if removed.
        """
        db = Database()
        with db.get_session() as session:
            StockCountService._authorize(session, Permissions.STOCK_TAKE_CREATE, authorization)
            item = session.get(StockCountItem, item_id)
            if not item:
                raise ValueError("Stock count item not found.")

            stock_count = session.get(StockCount, item.stock_count_id)
            if stock_count and stock_count.status != DocumentStatus.DRAFT:
                raise ValueError("Cannot remove items from a finalized count.")

            session.delete(item)
            session.commit()
            return True

    @staticmethod
    def finalize_count(stock_count_id: int, *, authorization: _Authorization | None = None) -> StockCount:
        """
        Finalize the count: validate all items are counted, calculate variances,
        and set status to COUNTED.

        Args:
            stock_count_id: Stock count document ID.

        Returns:
            The finalized StockCount.

        Raises:
            ValueError: If any items are not yet counted.
        """
        db = Database()
        with db.get_session() as session:
            StockCountService._authorize(session, Permissions.STOCK_TAKE_CREATE, authorization)
            stock_count = session.get(
                StockCount,
                stock_count_id,
                options=[joinedload(StockCount.items).joinedload(StockCountItem.product)],
            )
            if not stock_count:
                raise ValueError("Stock count not found.")
            if stock_count.status != DocumentStatus.DRAFT:
                raise ValueError("Stock count is not in DRAFT status.")

            if not stock_count.items:
                raise ValueError("No items in stock count.")

            StockCountService._validate_count_lines(stock_count.items)

            # Validate all items have been counted
            uncounted = [item for item in stock_count.items if item.counted_qty is None]
            if uncounted:
                raise ValueError(f"{len(uncounted)} item(s) have not been counted yet.")

            # Recalculate all variances
            for item in stock_count.items:
                item.variance_qty = round_qty(item.counted_qty - item.expected_qty)
                if item.product:
                    item.variance_value = round_money(item.variance_qty * item.product.cost)
                else:
                    item.variance_value = Decimal("0.00")

            stock_count.total_variance_value = StockCountService.variance_totals(stock_count.items).discrepancy
            stock_count.status = DocumentStatus.COUNTED

            session.commit()
            session.refresh(stock_count)
            logger.info(
                "Stock count %s finalized. Total variance: %s",
                stock_count.document_number,
                stock_count.total_variance_value,
            )
            return stock_count

    @staticmethod
    def approve_and_apply(stock_count_id: int, user_id: int, *, override_parent=None) -> StockCount:
        """
        Approve the count and apply stock adjustments.
        For each item with variance != 0, record a stock movement (ADJUSTMENT).

        Args:
            stock_count_id: Stock count document ID.
            user_id: Signed-in operator initiating the approval.

        Returns:
            The completed StockCount.
        """
        authorization = StockCountService._approval(override_parent)
        db = Database()
        with db.get_session() as session:
            operator_id, approver_id = StockCountService._authorize(
                session, Permissions.STOCK_TAKE_APPROVE, authorization, user_id
            )
            stock_count = session.get(
                StockCount,
                stock_count_id,
                options=[joinedload(StockCount.items).joinedload(StockCountItem.product)],
            )
            if not stock_count:
                raise ValueError("Stock count not found.")
            if stock_count.status != DocumentStatus.COUNTED:
                raise ValueError("Stock count must be in COUNTED status to approve.")

            StockCountService._validate_count_lines(stock_count.items)
            # Atomic status claim guarantees a COUNTED stock count is applied exactly once.
            claimed = session.execute(
                update(Document)
                .where(Document.id == stock_count_id, Document.status == DocumentStatus.COUNTED)
                .values(status=DocumentStatus.COMPLETED)
                .execution_options(synchronize_session=False)
            ).rowcount
            if claimed != 1:
                session.rollback()
                raise ValueError("Stock count must be in COUNTED status to approve.")

            for item in stock_count.items:
                if item.variance_qty and item.variance_qty != 0:
                    StockService.record_movement(
                        product_id=item.product_id,
                        qty_change=item.variance_qty,
                        movement_type="ADJUSTMENT",
                        user_id=approver_id,
                        document_id=stock_count.id,
                        session=session,
                        enforce_non_negative=False,
                        batch_id=item.batch_id,
                    )

            stock_count.total_variance_value = StockCountService.variance_totals(stock_count.items).discrepancy
            stock_count.status = DocumentStatus.COMPLETED

            StockCountService._audit(session, stock_count.id, operator_id, approver_id, "STOCK_COUNT_APPROVE")
            session.commit()
            session.refresh(stock_count)
            logger.info(
                "Stock count %s approved and applied by user %d.",
                stock_count.document_number,
                approver_id,
            )
            return stock_count

    @staticmethod
    def void_stock_count(stock_count_id: int, *, override_parent=None) -> StockCount:
        """
        Void a stock count. Only DRAFT or COUNTED counts can be voided.

        Args:
            stock_count_id: Stock count document ID.

        Returns:
            The voided StockCount.
        """
        authorization = StockCountService._approval(override_parent)
        db = Database()
        with db.get_session() as session:
            operator_id, approver_id = StockCountService._authorize(
                session, Permissions.STOCK_TAKE_APPROVE, authorization
            )
            stock_count = session.get(StockCount, stock_count_id)
            if not stock_count:
                raise ValueError("Stock count not found.")
            if stock_count.status not in (
                DocumentStatus.DRAFT,
                DocumentStatus.COUNTED,
            ):
                raise ValueError("Only DRAFT or COUNTED counts can be voided.")

            claimed = session.execute(
                update(Document)
                .where(
                    Document.id == stock_count_id,
                    Document.status.in_((DocumentStatus.DRAFT, DocumentStatus.COUNTED)),
                )
                .values(status=DocumentStatus.VOID)
                .execution_options(synchronize_session=False)
            ).rowcount
            if claimed != 1:
                session.rollback()
                raise ValueError("Only DRAFT or COUNTED counts can be voided.")

            stock_count.status = DocumentStatus.VOID
            StockCountService._audit(session, stock_count.id, operator_id, approver_id, "STOCK_COUNT_VOID")
            session.commit()
            session.refresh(stock_count)
            return stock_count

    @staticmethod
    def get_stock_count(stock_count_id: int) -> StockCount | None:
        """Get a stock count with eager-loaded items and products."""
        db = Database()
        with db.get_session() as session:
            stock_count = session.get(
                StockCount,
                stock_count_id,
                options=[
                    joinedload(StockCount.items).joinedload(StockCountItem.product),
                    joinedload(StockCount.items).joinedload(StockCountItem.batch),
                    joinedload(StockCount.user),
                ],
            )
            if stock_count:
                _ = stock_count.items
                for it in stock_count.items:
                    _ = it.product
                    _ = it.batch
                _ = stock_count.user
                session.expunge_all()
            return stock_count

    @staticmethod
    def get_all_stock_counts(
        status: str | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
    ) -> list[StockCount]:
        """
        Get stock count history with optional filters.

        Args:
            status: Filter by status.
            date_from: Filter from date.
            date_to: Filter to date.

        Returns:
            List of StockCount objects ordered by date descending.
        """
        db = Database()
        with db.get_session() as session:
            query = session.query(StockCount).options(
                joinedload(StockCount.items),
                joinedload(StockCount.user),
            )

            if status:
                query = query.filter(StockCount.status == status)
            start_dt, end_dt = range_for(date_from, date_to)
            if start_dt:
                query = query.filter(StockCount.date >= start_dt)
            if end_dt:
                query = query.filter(StockCount.date < end_dt)

            counts = query.order_by(StockCount.date.desc()).all()
            for c in counts:
                session.expunge(c)
            return counts
