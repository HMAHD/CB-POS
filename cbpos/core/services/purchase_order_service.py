"""Purchase Order lifecycle service: Draft, Ordered, Partially Received, Received, Cancelled."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from cbpos.core.constants.permissions import Permissions
from cbpos.core.database import Database
from cbpos.core.models import (
    AuditLog,
    Product,
    PurchaseOrder,
    PurchaseOrderItem,
    Role,
    Supplier,
    User,
)
from cbpos.core.services.document_service import DocumentService
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.utils.money import round_money, round_quantity


class PurchaseOrderService:
    """Manages Purchase Orders through Draft, Ordered, Receipt, and Cancel lifecycles (#486, #967)."""

    STATUS_DRAFT = "DRAFT"
    STATUS_ORDERED = "ORDERED"
    STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
    STATUS_RECEIVED = "RECEIVED"
    STATUS_CANCELLED = "CANCELLED"
    VALID_STATUSES = (
        STATUS_DRAFT,
        STATUS_ORDERED,
        STATUS_PARTIALLY_RECEIVED,
        STATUS_RECEIVED,
        STATUS_CANCELLED,
    )

    @staticmethod
    def _require_create_po_permission(
        session: Session,
        user_id: int | None,
        approved_by: int | None = None,
    ) -> User:
        """Fail closed unless acting/approving user holds ``purchase.create_po``."""
        effective_user_id = approved_by if approved_by is not None else user_id
        if effective_user_id is None:
            raise PermissionError(f"Permission denied: {Permissions.PURCHASE_CREATE_PO} required")
        user = session.get(
            User,
            effective_user_id,
            options=[joinedload(User.role).joinedload(Role.permissions)],
        )
        if not user or not PermissionService.user_has_permission(user, Permissions.PURCHASE_CREATE_PO):
            raise PermissionError(f"Permission denied: {Permissions.PURCHASE_CREATE_PO} required")
        return user

    @staticmethod
    def _validate_po_items(session: Session, items: list[dict[str, Any]]) -> list[tuple[int, Decimal, Decimal]]:
        """Validate PO line payloads and normalize quantity/expected_cost as Decimal."""
        if not items:
            raise ValueError("Purchase order must contain at least one item")

        normalized: list[tuple[int, Decimal, Decimal]] = []
        for raw_item in items:
            product_id = raw_item.get("product_id")
            if not product_id:
                raise ValueError("Product ID is required for every purchase order line")
            product = session.get(Product, int(product_id))
            if product is None:
                raise ValueError(f"Product {product_id} not found")

            try:
                qty_ordered = round_quantity(Decimal(str(raw_item.get("qty_ordered", "0"))))
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(f"Invalid ordered quantity for product {product_id}") from exc
            if qty_ordered <= Decimal("0"):
                raise ValueError(f"Ordered quantity must be positive for product {product_id}")

            raw_cost = raw_item.get("expected_cost")
            if raw_cost is None or str(raw_cost).strip() == "":
                raw_cost = product.cost if product.cost is not None else Decimal("0.00")
            try:
                expected_cost = round_money(Decimal(str(raw_cost)))
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(f"Invalid expected cost for product {product_id}") from exc
            if expected_cost < Decimal("0.00"):
                raise ValueError(f"Expected cost cannot be negative for product {product_id}")

            normalized.append((product.id, qty_ordered, expected_cost))
        return normalized

    @staticmethod
    def _load_order_in_session(session: Session, order_id: int) -> PurchaseOrder | None:
        return (
            session.query(PurchaseOrder)
            .options(
                joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.product),
                joinedload(PurchaseOrder.supplier),
            )
            .filter_by(id=order_id)
            .first()
        )

    @staticmethod
    def create_purchase_order(
        supplier_id: int,
        user_id: int,
        items: list[dict[str, Any]],
        *,
        notes: str | None = None,
        status: str = "ORDERED",
        approved_by: int | None = None,
    ) -> PurchaseOrder:
        """Create a Purchase Order in DRAFT or ORDERED status with atomic numbering and audit log."""
        target_status = (status or PurchaseOrderService.STATUS_ORDERED).upper()
        if target_status not in (PurchaseOrderService.STATUS_DRAFT, PurchaseOrderService.STATUS_ORDERED):
            raise ValueError(f"Invalid initial purchase order status: {status!r}")

        clean_notes = notes.strip() if isinstance(notes, str) and notes.strip() else None

        db = Database()
        with db.get_session() as session:
            actor = PurchaseOrderService._require_create_po_permission(session, user_id, approved_by)
            supplier = session.get(Supplier, supplier_id)
            if supplier is None:
                raise ValueError(f"Supplier {supplier_id} not found")

            validated_items = PurchaseOrderService._validate_po_items(session, items)
            document_number = DocumentService.generate_number("PURCHASE_ORDER", session=session)

            order = PurchaseOrder(
                document_number=document_number,
                type="purchase_order",
                date=datetime.now(),
                user_id=user_id,
                status=target_status,
                supplier_id=supplier_id,
                notes=clean_notes,
            )
            session.add(order)
            session.flush()

            for product_id, qty_ordered, expected_cost in validated_items:
                session.add(
                    PurchaseOrderItem(
                        purchase_order_id=order.id,
                        product_id=product_id,
                        qty_ordered=qty_ordered,
                        qty_received=Decimal("0"),
                        expected_cost=expected_cost,
                    )
                )

            session.flush()
            session.add(
                AuditLog(
                    user_id=actor.id,
                    action="CREATE_PURCHASE_ORDER",
                    event_type="PURCHASE_ORDER",
                    details=(
                        f"Created Purchase Order {document_number} ({target_status}) "
                        f"for supplier {supplier.company_name} with {len(validated_items)} line(s)."
                    ),
                )
            )
            session.commit()
            loaded = PurchaseOrderService._load_order_in_session(session, order.id)
            if loaded is not None:
                session.expunge(loaded)
                return loaded
            return order

    @staticmethod
    def list_orders(
        *,
        status: str | None = None,
        supplier_id: int | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        search: str | None = None,
    ) -> list[PurchaseOrder]:
        """List Purchase Orders with optional status, supplier, date, and search filters."""
        db = Database()
        with db.get_session() as session:
            query = (
                session.query(PurchaseOrder)
                .outerjoin(PurchaseOrder.supplier)
                .options(
                    joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.product),
                    joinedload(PurchaseOrder.supplier),
                )
            )
            if status:
                query = query.filter(PurchaseOrder.status == status)
            if supplier_id:
                query = query.filter(PurchaseOrder.supplier_id == supplier_id)
            if date_from is not None:
                query = query.filter(PurchaseOrder.date >= date_from)
            if date_to is not None:
                query = query.filter(PurchaseOrder.date <= date_to)
            clean_search = search.strip().lower() if isinstance(search, str) else ""
            if clean_search:
                like_term = f"%{clean_search}%"
                query = query.filter(
                    func.lower(func.coalesce(PurchaseOrder.document_number, "")).like(like_term)
                    | func.lower(func.coalesce(Supplier.company_name, "")).like(like_term)
                    | func.lower(func.coalesce(PurchaseOrder.notes, "")).like(like_term)
                )

            orders = query.order_by(PurchaseOrder.date.desc(), PurchaseOrder.id.desc()).all()
            for order in orders:
                session.expunge(order)
            return orders

    @staticmethod
    def get_open_orders(supplier_id: int | None = None) -> list[PurchaseOrder]:
        """List orders still awaiting full receipt (ORDERED or PARTIALLY_RECEIVED)."""
        db = Database()
        with db.get_session() as session:
            query = (
                session.query(PurchaseOrder)
                .options(
                    joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.product),
                    joinedload(PurchaseOrder.supplier),
                )
                .filter(
                    PurchaseOrder.status.in_(
                        [PurchaseOrderService.STATUS_ORDERED, PurchaseOrderService.STATUS_PARTIALLY_RECEIVED]
                    )
                )
            )
            if supplier_id:
                query = query.filter(PurchaseOrder.supplier_id == supplier_id)
            orders = query.order_by(PurchaseOrder.date.desc()).all()
            for order in orders:
                session.expunge(order)
            return orders

    @staticmethod
    def get_order(order_id: int) -> PurchaseOrder | None:
        """Fetch a single Purchase Order with items, products, and supplier eager-loaded."""
        db = Database()
        with db.get_session() as session:
            order = PurchaseOrderService._load_order_in_session(session, order_id)
            if order:
                session.expunge(order)
            return order

    @staticmethod
    def update_draft(
        order_id: int,
        *,
        supplier_id: int,
        items: list[dict[str, Any]],
        notes: str | None = None,
        user_id: int,
        approved_by: int | None = None,
    ) -> PurchaseOrder:
        """Replace supplier, notes, and line items on a DRAFT Purchase Order."""
        clean_notes = notes.strip() if isinstance(notes, str) and notes.strip() else None

        db = Database()
        with db.get_session() as session:
            actor = PurchaseOrderService._require_create_po_permission(session, user_id, approved_by)
            order = PurchaseOrderService._load_order_in_session(session, order_id)
            if order is None:
                raise ValueError(f"Purchase order {order_id} not found")
            if order.status != PurchaseOrderService.STATUS_DRAFT:
                raise ValueError("Only draft purchase orders can be edited")

            supplier = session.get(Supplier, supplier_id)
            if supplier is None:
                raise ValueError(f"Supplier {supplier_id} not found")

            validated_items = PurchaseOrderService._validate_po_items(session, items)

            order.supplier_id = supplier_id
            order.notes = clean_notes
            order.items.clear()
            session.flush()

            for product_id, qty_ordered, expected_cost in validated_items:
                order.items.append(
                    PurchaseOrderItem(
                        purchase_order_id=order.id,
                        product_id=product_id,
                        qty_ordered=qty_ordered,
                        qty_received=Decimal("0"),
                        expected_cost=expected_cost,
                    )
                )

            session.flush()
            session.add(
                AuditLog(
                    user_id=actor.id,
                    action="UPDATE_PURCHASE_ORDER",
                    event_type="PURCHASE_ORDER",
                    details=(
                        f"Updated Draft Purchase Order {order.document_number} "
                        f"for supplier {supplier.company_name} with {len(validated_items)} line(s)."
                    ),
                )
            )
            session.commit()
            loaded = PurchaseOrderService._load_order_in_session(session, order.id)
            if loaded is not None:
                session.expunge(loaded)
                return loaded
            return order

    @staticmethod
    def mark_ordered(order_id: int, *, user_id: int, approved_by: int | None = None) -> PurchaseOrder:
        """Transition a DRAFT Purchase Order to ORDERED and write an AuditLog entry."""
        db = Database()
        with db.get_session() as session:
            actor = PurchaseOrderService._require_create_po_permission(session, user_id, approved_by)
            order = PurchaseOrderService._load_order_in_session(session, order_id)
            if order is None:
                raise ValueError(f"Purchase order {order_id} not found")
            if order.status != PurchaseOrderService.STATUS_DRAFT:
                raise ValueError("Only draft purchase orders can be marked ordered")
            if not order.items:
                raise ValueError("Purchase order must contain at least one item")

            order.status = PurchaseOrderService.STATUS_ORDERED
            session.add(
                AuditLog(
                    user_id=actor.id,
                    action="MARK_PURCHASE_ORDER_ORDERED",
                    event_type="PURCHASE_ORDER",
                    details=f"Marked Purchase Order {order.document_number} as ORDERED.",
                )
            )
            session.commit()
            loaded = PurchaseOrderService._load_order_in_session(session, order.id)
            if loaded is not None:
                session.expunge(loaded)
                return loaded
            return order

    @staticmethod
    def cancel(order_id: int, *, reason: str, user_id: int, approved_by: int | None = None) -> PurchaseOrder:
        """Cancel a DRAFT, ORDERED, or PARTIALLY_RECEIVED Purchase Order with an audited reason."""
        clean_reason = reason.strip() if isinstance(reason, str) else ""
        if not clean_reason:
            raise ValueError("Cancel reason is required")

        db = Database()
        with db.get_session() as session:
            actor = PurchaseOrderService._require_create_po_permission(session, user_id, approved_by)
            order = PurchaseOrderService._load_order_in_session(session, order_id)
            if order is None:
                raise ValueError(f"Purchase order {order_id} not found")
            if order.status in (PurchaseOrderService.STATUS_RECEIVED, PurchaseOrderService.STATUS_CANCELLED):
                raise ValueError(f"Cannot cancel a {order.status.lower()} purchase order")

            prior_status = order.status
            order.status = PurchaseOrderService.STATUS_CANCELLED
            order.cancel_reason = clean_reason
            session.add(
                AuditLog(
                    user_id=actor.id,
                    action="CANCEL_PURCHASE_ORDER",
                    event_type="PURCHASE_ORDER",
                    details=(
                        f"Cancelled Purchase Order {order.document_number} "
                        f"(previous status {prior_status}): {clean_reason}"
                    ),
                )
            )
            session.commit()
            loaded = PurchaseOrderService._load_order_in_session(session, order.id)
            if loaded is not None:
                session.expunge(loaded)
                return loaded
            return order

    @staticmethod
    def group_order_items_by_product(order_items: list[PurchaseOrderItem]) -> dict[int, list[PurchaseOrderItem]]:
        """Group PO lines by product_id with each group ordered deterministically by id ASC (R12)."""
        grouped: dict[int, list[PurchaseOrderItem]] = {}
        for item in sorted(order_items, key=lambda row: row.id or 0):
            grouped.setdefault(item.product_id, []).append(item)
        return grouped

    @staticmethod
    def allocate_qty_to_order_items(rows: list[PurchaseOrderItem], qty: Decimal) -> PurchaseOrderItem | None:
        """Allocate a received base quantity deterministically across duplicate-product PO rows (R12).

        Fills each row's outstanding capacity (``qty_ordered - qty_received``) in ``id ASC`` order.
        Any over-delivery surplus after all rows are satisfied is placed on the last row so total
        received across rows matches the incoming receipt. Returns the primary (first allocated) row.
        """
        if not rows:
            return None
        remaining = qty
        primary_row: PurchaseOrderItem | None = None
        for row in rows:
            if remaining <= Decimal("0"):
                break
            outstanding = row.qty_ordered - row.qty_received
            if outstanding > Decimal("0"):
                alloc = min(remaining, outstanding)
                row.qty_received += alloc
                remaining -= alloc
                if primary_row is None:
                    primary_row = row
        if remaining > Decimal("0"):
            rows[-1].qty_received += remaining
            if primary_row is None:
                primary_row = rows[-1]
        return primary_row or rows[0]

    @staticmethod
    def check_receipt_discrepancies(order_id: int, items_data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Compare a GRN against what is still outstanding on a Purchase Order.

        Outstanding is ``qty_ordered - qty_received`` summed across all PO rows
        for each product (R12), so earlier partial GRNs and duplicate-product
        PO rows are accounted for consistently with receipt allocation. GRN
        lines for the same product are summed. This only reports differences
        for the caller to confirm with the cashier; partial deliveries are
        valid, so nothing here blocks a receipt (#486, #719).
        """
        received_by_product: dict[int, Decimal] = {}
        for data in items_data:
            product_id = int(data["product_id"])
            qty = Decimal(str(data["qty"]))
            received_by_product[product_id] = received_by_product.get(product_id, Decimal("0")) + qty

        db = Database()
        with db.get_session() as session:
            order = (
                session.query(PurchaseOrder)
                .options(joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.product))
                .filter_by(id=order_id)
                .first()
            )
            if not order:
                return []

            order_items_by_product = PurchaseOrderService.group_order_items_by_product(list(order.items))
            unordered_ids = [pid for pid in received_by_product if pid not in order_items_by_product]
            unordered_products = (
                {p.id: p for p in session.query(Product).filter(Product.id.in_(unordered_ids)).all()}
                if unordered_ids
                else {}
            )

            discrepancies: list[dict[str, Any]] = []
            for product_id, received in received_by_product.items():
                rows = order_items_by_product.get(product_id)
                if not rows:
                    product = unordered_products.get(product_id)
                    if product is None:
                        continue
                    discrepancies.append(
                        PurchaseOrderService._discrepancy("not_on_order", product, Decimal("0"), received)
                    )
                    continue
                outstanding = sum((row.qty_ordered - row.qty_received for row in rows), Decimal("0"))
                if received != outstanding:
                    kind = "over" if received > outstanding else "under"
                    discrepancies.append(
                        PurchaseOrderService._discrepancy(kind, rows[0].product, outstanding, received)
                    )

            for product_id, rows in order_items_by_product.items():
                if product_id in received_by_product:
                    continue
                outstanding = sum((row.qty_ordered - row.qty_received for row in rows), Decimal("0"))
                if outstanding > 0:
                    discrepancies.append(
                        PurchaseOrderService._discrepancy("not_received", rows[0].product, outstanding, Decimal("0"))
                    )
            return discrepancies

    @staticmethod
    def _discrepancy(kind: str, product: Product, outstanding: Decimal, received: Decimal) -> dict[str, Any]:
        """Build one discrepancy entry with what the UI needs to show it."""
        if product.unit is not None:
            decimal_places = min(product.unit.decimal_places or 0, 3)
        else:
            decimal_places = 3 if product.is_weighted else 0
        return {
            "kind": kind,
            "product_id": product.id,
            "product_name": product.get_display_name(),
            "outstanding": outstanding,
            "received": received,
            "decimal_places": decimal_places,
        }
