"""Batch and Expiry Tracking Domain Service (#926).

Implements FEFO (First-Expiry-First-Out) allocation, per-batch pricing, expiry date parsing,
concurrency locking, and synthetic opening batch generation.
"""

import calendar
import re
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import case, select
from sqlalchemy.orm import Session, joinedload

from cbpos.core.database import Database
from cbpos.core.models import Product, ProductBatch


class ExpiredBatchError(ValueError):
    """Raised when an operation attempts to allocate or sell an expired batch without override."""

    def __init__(self, batch: ProductBatch, message: str | None = None):
        self.batch = batch
        self.batch_id = getattr(batch, "id", None)
        self.product_id = getattr(batch, "product_id", None)
        self.batch_no = getattr(batch, "batch_no", None)
        self.expiry_date = getattr(batch, "expiry_date", None)
        super().__init__(message or f"Batch {self.batch_no or '(no batch)'} expired on {self.expiry_date}.")


class InsufficientStockError(ValueError):
    """Raised when insufficient unexpired batch stock is available."""


class BatchService:
    """Service managing ProductBatch domain operations and FEFO allocation."""

    @staticmethod
    def parse_mmyy_to_month_end(mmyy_str: str) -> date:
        """Parse an MM/YY or MM/YYYY string into a Date representing the last day of that month.

        Supports formats: 'MM/YY', 'MM-YY', 'MMYY', 'MM/YYYY', 'MM-YYYY'.
        Accurately handles February leap days.
        """
        raw = mmyy_str.strip()
        if not raw:
            raise ValueError("Expiry date string cannot be empty")

        month: int
        year: int

        # Check for separator
        if "/" in raw or "-" in raw:
            parts = [p.strip() for p in re.split(r"[/\\-]", raw) if p.strip()]
            if len(parts) != 2:
                raise ValueError(f"Invalid expiry format: {mmyy_str}")
            try:
                month = int(parts[0])
                year = int(parts[1])
            except ValueError as e:
                raise ValueError(f"Non-numeric expiry components: {mmyy_str}") from e
        elif raw.isdigit() and len(raw) in (4, 6):
            try:
                month = int(raw[:2])
                year = int(raw[2:])
            except ValueError as e:
                raise ValueError(f"Invalid numeric expiry string: {mmyy_str}") from e
        else:
            raise ValueError(f"Unrecognized expiry date format: {mmyy_str}")

        if not (1 <= month <= 12):
            raise ValueError(f"Expiry month must be between 1 and 12, got {month}")

        # Expand 2-digit year to 4-digit year
        if year < 100:
            year += 2000

        _, last_day = calendar.monthrange(year, month)
        return date(year, month, last_day)

    @staticmethod
    def get_batches_for_product(
        product_id: int,
        include_zero_stock: bool = False,
        session: Session | None = None,
    ) -> list[ProductBatch]:
        """Fetch active batches for a product in FEFO order:

        (expiry_date ASC NULLS LAST, received_at ASC, id ASC).
        """

        def _query(s: Session) -> list[ProductBatch]:
            query = s.query(ProductBatch).filter(
                ProductBatch.product_id == product_id,
                ProductBatch.is_active.is_(True),
            )
            if not include_zero_stock:
                query = query.filter(ProductBatch.qty_on_hand > 0)

            # Order: expiry_date ASC with NULLs last, then received_at ASC, then id ASC
            null_last_order = case(
                (ProductBatch.expiry_date.is_(None), 1),
                else_=0,
            )
            return query.order_by(
                null_last_order,
                ProductBatch.expiry_date.asc(),
                ProductBatch.received_at.asc(),
                ProductBatch.id.asc(),
            ).all()

        if session is not None:
            return _query(session)
        with Database().get_session() as s:
            return _query(s)

    @staticmethod
    def get_batch_qty_on_hand(
        batch_id: int,
        session: Session | None = None,
    ) -> Decimal | None:
        """Return qty_on_hand for a batch ID, or None if the batch does not exist."""

        def _query(s: Session) -> Decimal | None:
            batch = s.get(ProductBatch, batch_id)
            if batch is None or batch.qty_on_hand is None:
                return None
            return Decimal(str(batch.qty_on_hand))

        if session is not None:
            return _query(session)
        with Database().get_session() as s:
            return _query(s)

    @staticmethod
    def effective_batch_mrp(
        batch_mrp: Decimal | None,
        fallback_price: Decimal | None,
    ) -> Decimal:
        """Return effective batch MRP, inheriting fallback only when MRP is None."""
        if batch_mrp is not None:
            return Decimal(str(batch_mrp))
        if fallback_price is not None:
            return Decimal(str(fallback_price))
        return Decimal("0.00")

    @staticmethod
    def get_active_differing_mrps(
        product_id: int,
        session: Session | None = None,
    ) -> list[Decimal]:
        """Return distinct effective active MRP values on hand for a tracked product."""

        def _query(s: Session) -> list[Decimal]:
            product_price = s.execute(select(Product.price).where(Product.id == product_id)).scalar_one_or_none()
            fallback_mrp = BatchService.effective_batch_mrp(None, product_price)
            raw_mrps = (
                s.execute(
                    select(ProductBatch.mrp)
                    .distinct()
                    .where(
                        ProductBatch.product_id == product_id,
                        ProductBatch.is_active.is_(True),
                        ProductBatch.qty_on_hand > 0,
                    )
                )
                .scalars()
                .all()
            )
            effective_mrps = {BatchService.effective_batch_mrp(mrp, fallback_mrp) for mrp in raw_mrps}
            return sorted(effective_mrps)

        if session is not None:
            return _query(session)
        with Database().get_session() as s:
            return _query(s)

    @staticmethod
    def requires_batch_picker(
        product_id: int,
        session: Session | None = None,
    ) -> bool:
        """True if the product has multiple active batches on shelf with differing MRPs."""
        mrps = BatchService.get_active_differing_mrps(product_id, session=session)
        return len(mrps) > 1

    @staticmethod
    def allocate_fefo_stock(
        product_id: int,
        requested_qty: Decimal,
        allow_negative_stock: bool = False,
        allow_expired: bool = False,
        session: Session | None = None,
    ) -> list[tuple[ProductBatch, Decimal]]:
        """Allocate requested stock across active batches in strict FEFO order.

        Returns list of (batch, allocated_qty) tuples.
        By default excludes expired batches unless allow_expired=True (manager override).
        If available unexpired stock is insufficient:
        - If allow_negative_stock=True: newest active batch absorbs overdraft balance.
        - If not allow_negative_stock and active expired stock exists when allow_expired=False:
          raises ExpiredBatchError so manager override can be requested.
        - Otherwise: raises InsufficientStockError.
        """
        if requested_qty <= Decimal("0.000"):
            return []

        def _allocate(s: Session) -> list[tuple[ProductBatch, Decimal]]:
            today = date.today()

            # Query candidate batches (active, qty_on_hand > 0; unexpired unless allow_expired=True)
            null_last_order = case(
                (ProductBatch.expiry_date.is_(None), 1),
                else_=0,
            )
            filters = [
                ProductBatch.product_id == product_id,
                ProductBatch.is_active.is_(True),
                ProductBatch.qty_on_hand > 0,
            ]
            if not allow_expired:
                filters.append((ProductBatch.expiry_date >= today) | (ProductBatch.expiry_date.is_(None)))

            candidate_query = (
                s.query(ProductBatch)
                .filter(*filters)
                .order_by(
                    null_last_order,
                    ProductBatch.expiry_date.asc(),
                    ProductBatch.received_at.asc(),
                    ProductBatch.id.asc(),
                )
            )

            # Concurrency row-locking in deterministic ascending ID order
            candidate_ids = [b_id for (b_id,) in candidate_query.with_entities(ProductBatch.id).all()]
            candidate_batches: list[ProductBatch] = []
            locked_map: dict[int, ProductBatch] = {}
            if candidate_ids:
                sorted_ids = sorted(candidate_ids)
                locked_batches = (
                    s.query(ProductBatch)
                    .filter(ProductBatch.id.in_(sorted_ids))
                    .order_by(ProductBatch.id.asc())
                    .with_for_update()
                    .populate_existing()
                    .all()
                )
                locked_map = {b.id: b for b in locked_batches}
                candidate_batches = [locked_map[b_id] for b_id in candidate_ids if b_id in locked_map]

            allocations: list[tuple[ProductBatch, Decimal]] = []
            remaining_qty = requested_qty

            for batch in candidate_batches:
                if remaining_qty <= Decimal("0.000"):
                    break
                take_qty = min(batch.qty_on_hand, remaining_qty)
                if take_qty > Decimal("0.000"):
                    allocations.append((batch, take_qty))
                    remaining_qty -= take_qty

            if remaining_qty > Decimal("0.000"):
                if not allow_negative_stock:
                    allocated_so_far = sum(qty for _, qty in allocations)
                    if not allow_expired and allocated_so_far == Decimal("0.000"):
                        expired_batch = (
                            s.query(ProductBatch)
                            .filter(
                                ProductBatch.product_id == product_id,
                                ProductBatch.is_active.is_(True),
                                ProductBatch.qty_on_hand > 0,
                                ProductBatch.expiry_date.is_not(None),
                                ProductBatch.expiry_date < today,
                            )
                            .order_by(
                                ProductBatch.expiry_date.asc(),
                                ProductBatch.received_at.asc(),
                                ProductBatch.id.asc(),
                            )
                            .first()
                        )
                        if expired_batch is not None:
                            raise ExpiredBatchError(expired_batch)
                    raise InsufficientStockError(
                        f"Insufficient unexpired stock for product {product_id}. "
                        f"Available: {allocated_so_far:.3f}, Requested: {requested_qty:.3f}"
                    )

                # Negative stock permitted: newest active batch absorbs overdraft
                newest_batch_id_row = (
                    s.query(ProductBatch.id)
                    .filter(
                        ProductBatch.product_id == product_id,
                        ProductBatch.is_active.is_(True),
                    )
                    .order_by(
                        ProductBatch.received_at.desc(),
                        ProductBatch.id.desc(),
                    )
                    .first()
                )
                newest_batch = None
                if newest_batch_id_row is not None:
                    n_id = newest_batch_id_row[0]
                    if n_id in locked_map:
                        newest_batch = locked_map[n_id]
                    else:
                        newest_batch = (
                            s.query(ProductBatch)
                            .filter(ProductBatch.id == n_id)
                            .with_for_update()
                            .populate_existing()
                            .first()
                        )

                if newest_batch is not None:
                    # Check if already in allocations
                    found = False
                    for i, (b, q) in enumerate(allocations):
                        if b.id == newest_batch.id:
                            allocations[i] = (b, q + remaining_qty)
                            found = True
                            break
                    if not found:
                        allocations.append((newest_batch, remaining_qty))
                else:
                    # Product has no active batches at all -> create overdraft batch
                    overdraft_batch = ProductBatch(
                        product_id=product_id,
                        batch_no="OVERDRAFT",
                        expiry_date=None,
                        qty_on_hand=Decimal("0.000"),
                        is_active=True,
                    )
                    s.add(overdraft_batch)
                    s.flush()
                    allocations.append((overdraft_batch, remaining_qty))

            return allocations

        if session is not None:
            return _allocate(session)
        with Database().get_session() as s:
            return _allocate(s)

    @staticmethod
    def validate_batch_allocation(
        product_id: int,
        batch_id: int,
        requested_qty: Decimal,
        allow_expired: bool = False,
        session: Session | None = None,
    ) -> ProductBatch:
        """Validate and lock an explicit batch selection for a sale.

        Rejects expired batches unless allow_expired=True (manager override)
        and rejects deactivated batches.
        """

        def _validate(s: Session) -> ProductBatch:
            batch = (
                s.query(ProductBatch).filter(ProductBatch.id == batch_id).with_for_update().populate_existing().first()
            )
            if batch is None:
                raise ValueError(f"Batch {batch_id} not found")
            if batch.product_id != product_id:
                raise ValueError(f"Batch {batch_id} belongs to product {batch.product_id}, not {product_id}")

            if not batch.is_active:
                raise ValueError(f"Batch {batch.batch_no or batch.id} is inactive and cannot be sold.")

            if batch.is_expired and not allow_expired:
                raise ExpiredBatchError(batch)

            return batch

        if session is not None:
            return _validate(session)
        with Database().get_session() as s:
            return _validate(s)

    @staticmethod
    def _check_reconciliation_no_negative(
        product: Product,
        existing_batches: list[ProductBatch],
    ) -> tuple[Decimal, ProductBatch | None]:
        """Validate batch reconciliation cannot leave any lot negative (D27).

        Returns ``(discrepancy, opening_batch)`` when safe to reconcile.
        Raises ``ValueError`` if any existing lot is negative or if a negative
        discrepancy cannot be absorbed by an ``OPENING`` lot without going negative.
        """
        target_qty = Decimal(str(product.stock_qty or 0))
        if target_qty < Decimal("0.000"):
            raise ValueError(
                f"Cannot enable batch tracking for '{product.name_en}': product stock "
                f"({target_qty:.3f}) is negative. Reconcile stock to non-negative first."
            )

        negative_lot = next(
            (b for b in existing_batches if Decimal(str(b.qty_on_hand or 0)) < Decimal("0.000")),
            None,
        )
        if negative_lot is not None:
            raise ValueError(
                f"Cannot enable batch tracking for '{product.name_en}': batch "
                f"'{negative_lot.batch_no or negative_lot.id}' has negative quantity "
                f"({Decimal(str(negative_lot.qty_on_hand)):.3f}). Allocate the discrepancy first."
            )

        total_batch_qty = sum((Decimal(str(b.qty_on_hand or 0)) for b in existing_batches), Decimal("0.000"))
        discrepancy = target_qty - total_batch_qty
        opening_batch = next((b for b in existing_batches if b.batch_no == "OPENING"), None)

        if discrepancy < Decimal("0.000"):
            if opening_batch is None or (Decimal(str(opening_batch.qty_on_hand or 0)) + discrepancy) < Decimal("0.000"):
                raise ValueError(
                    f"Cannot enable batch tracking for '{product.name_en}': batch quantities "
                    f"({total_batch_qty:.3f}) exceed product stock ({target_qty:.3f}) by "
                    f"{abs(discrepancy):.3f}. Allocate the discrepancy to specific lots first."
                )

        return discrepancy, opening_batch

    @staticmethod
    def validate_tracking_enable(
        product: Product,
        session: Session,
    ) -> None:
        """Fail closed before enabling ``tracks_batches`` if reconciliation would create negative lots (D27)."""
        existing_batches = (
            session.query(ProductBatch)
            .filter(ProductBatch.product_id == product.id)
            .order_by(ProductBatch.id.asc())
            .all()
        )
        BatchService._check_reconciliation_no_negative(product, existing_batches)

    @staticmethod
    def create_synthetic_opening_batch(
        product: Product,
        session: Session,
    ) -> ProductBatch | None:
        """Generate or reconcile a synthetic opening batch when tracking is enabled.

        Preserves invariant: sum(batch.qty_on_hand) == product.stock_qty, and
        refuses to create negative OPENING/RECONCILE lots or drive OPENING negative (D27).
        """
        if not product.tracks_batches:
            return None

        # Check existing batches deterministically by ID
        existing_batches = (
            session.query(ProductBatch)
            .filter(ProductBatch.product_id == product.id)
            .order_by(ProductBatch.id.asc())
            .all()
        )
        discrepancy, opening_batch = BatchService._check_reconciliation_no_negative(product, existing_batches)
        if not existing_batches:
            opening = ProductBatch(
                product_id=product.id,
                batch_no="OPENING",
                expiry_date=None,
                qty_on_hand=Decimal(str(product.stock_qty or 0)),
                cost=Decimal(str(product.cost or 0)),
                mrp=Decimal(str(product.price or 0)),
                is_active=True,
            )
            session.add(opening)
            session.flush()
            return opening
        if discrepancy != Decimal("0.000"):
            if opening_batch is not None:
                opening_batch.qty_on_hand = Decimal(str(opening_batch.qty_on_hand or 0)) + discrepancy
                if opening_batch.qty_on_hand > Decimal("0.000") and not opening_batch.is_active:
                    opening_batch.is_active = True
                session.flush()
                return opening_batch
            reconcile_batch = ProductBatch(
                product_id=product.id,
                batch_no="RECONCILE",
                expiry_date=None,
                qty_on_hand=discrepancy,
                cost=Decimal(str(product.cost or 0)),
                mrp=Decimal(str(product.price or 0)),
                is_active=True,
            )
            session.add(reconcile_batch)
            session.flush()
            return reconcile_batch

        return existing_batches[0]

    @staticmethod
    def resolve_fallback_batch_id(
        product_id: int,
        session: Session,
        preferred_batch_id: int | None = None,
    ) -> int | None:
        """Resolve a batch ID for legacy/untargeted batch movements (OPENING -> active -> inactive -> create)."""
        if preferred_batch_id is not None:
            return preferred_batch_id

        prod = session.get(Product, product_id)
        if not prod or not getattr(prod, "tracks_batches", False):
            return None

        for query_filter in (
            (ProductBatch.product_id == product_id, ProductBatch.batch_no == "OPENING"),
            (ProductBatch.product_id == product_id, ProductBatch.is_active.is_(True)),
            (ProductBatch.product_id == product_id,),
        ):
            fallback = (
                session.query(ProductBatch)
                .filter(*query_filter)
                .order_by(ProductBatch.received_at.desc(), ProductBatch.id.desc())
                .first()
            )
            if fallback is not None:
                return fallback.id

        opening = BatchService.create_synthetic_opening_batch(prod, session)
        return opening.id if opening is not None else None

    @staticmethod
    def get_expiring_batches(
        days_ahead: int = 30,
        session: Session | None = None,
    ) -> list[ProductBatch]:
        """Fetch active batches expiring within `days_ahead` days."""

        def _query(s: Session) -> list[ProductBatch]:
            cutoff = date.today() + timedelta(days=days_ahead)
            return (
                s.query(ProductBatch)
                .filter(
                    ProductBatch.is_active.is_(True),
                    ProductBatch.qty_on_hand > 0,
                    ProductBatch.expiry_date.is_not(None),
                    ProductBatch.expiry_date <= cutoff,
                )
                .order_by(
                    ProductBatch.expiry_date.asc(),
                    ProductBatch.qty_on_hand.desc(),
                )
                .all()
            )

        if session is not None:
            return _query(session)
        with Database().get_session() as s:
            return _query(s)

    @staticmethod
    def get_expiring_batches_summary(session: Session | None = None) -> dict[str, int]:
        """Return counts of batches that are expired, or expiring within 30, 60, 90 days (#926)."""

        def _query(s: Session) -> dict[str, int]:
            today = date.today()
            cutoff_30 = today + timedelta(days=30)
            cutoff_60 = today + timedelta(days=60)
            cutoff_90 = today + timedelta(days=90)

            active_q = s.query(ProductBatch).filter(
                ProductBatch.is_active.is_(True),
                ProductBatch.qty_on_hand > 0,
                ProductBatch.expiry_date.is_not(None),
            )
            expired = active_q.filter(ProductBatch.expiry_date < today).count()
            in_30 = active_q.filter(ProductBatch.expiry_date >= today, ProductBatch.expiry_date <= cutoff_30).count()
            in_60 = active_q.filter(ProductBatch.expiry_date >= today, ProductBatch.expiry_date <= cutoff_60).count()
            in_90 = active_q.filter(ProductBatch.expiry_date >= today, ProductBatch.expiry_date <= cutoff_90).count()

            return {
                "expired": expired,
                "expiring_30": in_30,
                "expiring_60": in_60,
                "expiring_90": in_90,
                "total_actionable": expired + in_30,
            }

        if session is not None:
            return _query(session)
        with Database().get_session() as s:
            return _query(s)

    @staticmethod
    def get_expiring_batches_by_filter(
        filter_mode: str = "30",
        session: Session | None = None,
    ) -> list[ProductBatch]:
        """Fetch active batches filtered by horizon: '30', '60', '90', or 'expired' (#926)."""

        def _query(s: Session) -> list[ProductBatch]:
            today = date.today()
            q = (
                s.query(ProductBatch)
                .options(joinedload(ProductBatch.product))
                .filter(
                    ProductBatch.is_active.is_(True),
                    ProductBatch.qty_on_hand > 0,
                    ProductBatch.expiry_date.is_not(None),
                )
            )
            if filter_mode == "expired":
                q = q.filter(ProductBatch.expiry_date < today)
            elif filter_mode == "60":
                cutoff = today + timedelta(days=60)
                q = q.filter(ProductBatch.expiry_date >= today, ProductBatch.expiry_date <= cutoff)
            elif filter_mode == "90":
                cutoff = today + timedelta(days=90)
                q = q.filter(ProductBatch.expiry_date >= today, ProductBatch.expiry_date <= cutoff)
            else:  # "30" or default
                cutoff = today + timedelta(days=30)
                q = q.filter(ProductBatch.expiry_date >= today, ProductBatch.expiry_date <= cutoff)

            batches = q.order_by(ProductBatch.expiry_date.asc(), ProductBatch.qty_on_hand.desc()).all()
            if session is None:
                for b in batches:
                    _ = b.product
                    s.expunge(b)
            return batches

        if session is not None:
            return _query(session)
        with Database().get_session() as s:
            return _query(s)
