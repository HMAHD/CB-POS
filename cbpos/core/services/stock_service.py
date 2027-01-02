import logging
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from cbpos.core.constants.status import MovementType
from cbpos.core.database import Database
from cbpos.core.models import Product, ProductBatch, StockMovement
from cbpos.core.services.product_service import ProductService

logger = logging.getLogger(__name__)

_VALID_MOVEMENT_TYPES = frozenset(
    {
        MovementType.SALE,
        MovementType.PURCHASE,
        MovementType.ADJUSTMENT,
        MovementType.RETURN,
        MovementType.VOID,
        MovementType.OPENING,
        MovementType.WARRANTY,
    }
)


@dataclass(frozen=True)
class ReorderRow:
    """Row representing a product needing reordering with its resolved supplier."""

    product_id: int
    name_en: str
    barcode: str
    stock_qty: Decimal
    reorder_point: Decimal
    preferred_qty: Decimal
    supplier_id: int | None
    supplier_name: str | None
    cost: Decimal = Decimal("0.00")
    is_weighted: bool = False

    @property
    def id(self) -> int:
        """Return the product ID."""
        return self.product_id


class StockService:
    """Records stock movements (sale, purchase, adjustment, return, void) and keeps
    `Product.stock_qty` in sync, enforcing the negative-stock policy."""

    @staticmethod
    def record_movement(
        product_id: int,
        qty_change: Decimal,
        movement_type: str,
        user_id: int,
        document_id: int | None = None,
        session: Session | None = None,
        enforce_non_negative: bool = True,
        batch_id: int | None = None,
    ) -> StockMovement | None:
        """Record a stock movement and update product quantity (and batch quantity if tracked).

        Atomic operation with negative stock validation.
        """
        if movement_type not in _VALID_MOVEMENT_TYPES:
            raise ValueError(
                "Invalid movement type '{}'. Must be one of: {}".format(
                    movement_type, ", ".join(sorted(_VALID_MOVEMENT_TYPES))
                )
            )

        if session:
            return StockService._execute_movement(
                session,
                product_id,
                qty_change,
                movement_type,
                user_id,
                document_id,
                commit=False,
                enforce_non_negative=enforce_non_negative,
                batch_id=batch_id,
            )

        db = Database()
        with db.get_session() as db_session:
            return StockService._execute_movement(
                db_session,
                product_id,
                qty_change,
                movement_type,
                user_id,
                document_id,
                commit=True,
                enforce_non_negative=enforce_non_negative,
                batch_id=batch_id,
            )

    @staticmethod
    def _execute_movement(
        session: Session,
        product_id: int,
        qty_change: Decimal,
        movement_type: str,
        user_id: int,
        document_id: int | None,
        commit: bool,
        enforce_non_negative: bool = True,
        batch_id: int | None = None,
    ) -> StockMovement | None:
        product = session.get(Product, product_id)
        if not product:
            raise ValueError(f"Product {product_id} not found")

        # Skip inventory tracking for service items
        if product.is_service:
            return None

        if getattr(product, "tracks_batches", False) and batch_id is None:
            raise ValueError(f"Batch ID required for batch-tracked product '{product.name_en}' ({product.barcode})")

        batch = None
        if batch_id is not None:
            batch = session.get(ProductBatch, batch_id, with_for_update=True)
            if not batch:
                raise ValueError(f"Batch {batch_id} not found")
            if batch.product_id != product_id:
                raise ValueError(f"Batch {batch_id} does not belong to product {product_id}")

        # Check for negative stock (if deducting)
        if qty_change < 0 and enforce_non_negative:
            from cbpos.core.services.config_service import ConfigService

            allow_negative = bool(ConfigService.get("allow_negative_stock"))

            new_balance = product.stock_qty + qty_change
            if not allow_negative and new_balance < 0:
                raise ValueError(
                    f"Insufficient Stock: {product.name_en} (Available: {product.stock_qty:.3f}, Required: {abs(qty_change):.3f})"
                )

            if batch is not None:
                new_batch_balance = batch.qty_on_hand + qty_change
                if not allow_negative and new_batch_balance < 0:
                    raise ValueError(
                        f"Insufficient Batch Stock: {product.name_en} batch {batch.batch_no or '(no batch)'} "
                        f"(Available: {batch.qty_on_hand:.3f}, Required: {abs(qty_change):.3f})"
                    )

        # Update Stock
        product.stock_qty += qty_change
        if batch is not None:
            batch.qty_on_hand += qty_change
            if qty_change > 0 and not batch.is_active:
                batch.is_active = True

        # Create Movement Record
        from cbpos.core.services.config_service import ConfigService

        movement = StockMovement(
            product_id=product_id,
            user_id=user_id,
            qty_change=qty_change,
            balance_after=product.stock_qty,
            document_id=document_id,
            type=movement_type,
            terminal_id=ConfigService.get("terminal_id") or "TERM-01",
            batch_id=batch_id,
        )
        session.add(movement)

        if commit:
            session.commit()
            session.refresh(movement)
        else:
            session.flush()

        return movement

    @staticmethod
    def get_history(product_id: int, limit: int = 500, offset: int = 0) -> list[StockMovement]:
        """Get stock movement history for a product, newest first by ``(timestamp, id)``.

        Args:
            product_id: Product whose movements to fetch.
            limit: Maximum number of rows to return.
            offset: Number of leading rows to skip.

        Returns:
            Detached movements with ``user`` and ``document`` eager-loaded.
        """
        rows, _total = StockService.get_history_page(product_id, limit=limit, offset=offset)
        return rows

    @staticmethod
    def get_history_page(
        product_id: int,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[StockMovement], int]:
        """Get a deterministic page of stock movements ordered by ``(timestamp DESC, id DESC)``.

        Args:
            product_id: Product whose movements to fetch.
            limit: Page size (must be >= 1).
            offset: Zero-based row offset.

        Returns:
            Tuple of ``(detached_movements, total_count)``.
        """
        safe_limit = max(1, int(limit))
        safe_offset = max(0, int(offset))
        db = Database()
        with db.get_session() as session:
            total = (
                session.scalar(
                    select(func.count()).select_from(StockMovement).where(StockMovement.product_id == product_id)
                )
                or 0
            )
            stmt = (
                select(StockMovement)
                .where(StockMovement.product_id == product_id)
                .options(joinedload(StockMovement.user), joinedload(StockMovement.document))
                .order_by(StockMovement.timestamp.desc(), StockMovement.id.desc())
                .offset(safe_offset)
                .limit(safe_limit)
            )
            results = list(session.scalars(stmt).all())
            for r in results:
                session.expunge(r)
            return results, int(total)

    @staticmethod
    def get_reorder_rows() -> list[ReorderRow]:
        """Get list of products that need reordering with resolved suppliers.

        Supplier is resolved as default_supplier or the first associated supplier.
        """
        db = Database()
        with db.get_session() as session:
            stmt = (
                select(Product)
                .where(
                    Product.is_active.is_(True),
                    ProductService.stock_tracked(),
                    Product.stock_qty <= Product.reorder_point,
                )
                .options(
                    joinedload(Product.default_supplier),
                    joinedload(Product.suppliers),
                )
            )
            products = list(session.scalars(stmt).unique().all())
            rows: list[ReorderRow] = []
            for p in products:
                supplier = p.default_supplier or (p.suppliers[0] if p.suppliers else None)
                rows.append(
                    ReorderRow(
                        product_id=p.id,
                        name_en=p.name_en,
                        barcode=p.barcode,
                        stock_qty=Decimal(str(p.stock_qty)),
                        reorder_point=Decimal(str(p.reorder_point)),
                        preferred_qty=Decimal(str(p.preferred_qty)),
                        supplier_id=supplier.id if supplier else None,
                        supplier_name=supplier.company_name if supplier else None,
                        cost=Decimal(str(p.cost or 0)),
                        is_weighted=bool(p.is_weighted),
                    )
                )
            rows.sort(key=lambda r: (r.supplier_id is None, (r.supplier_name or "").lower(), r.name_en.lower()))
            return rows

    @staticmethod
    def get_reorder_list() -> list[Product]:
        """Get list of products that need reordering."""
        db = Database()
        with db.get_session() as session:
            stmt = (
                select(Product)
                .where(
                    Product.is_active.is_(True),
                    ProductService.stock_tracked(),
                    Product.stock_qty <= Product.reorder_point,
                )
                .options(
                    joinedload(Product.default_supplier),
                    joinedload(Product.suppliers),
                )
            )
            products = list(session.scalars(stmt).unique().all())
            for p in products:
                session.expunge(p)
            return products
