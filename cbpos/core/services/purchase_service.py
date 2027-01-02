import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, joinedload

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import Database
from cbpos.core.models import (
    AuditLog,
    Product,
    ProductBatch,
    Purchase,
    PurchaseItem,
    PurchaseOrder,
    Role,
    Supplier,
    User,
)
from cbpos.core.services.document_service import DocumentService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.purchase_order_service import PurchaseOrderService
from cbpos.core.services.stock_service import StockService
from cbpos.core.services.supplier_payable_service import SupplierPayableService, acquire_sqlite_write_lock
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.money import round_money, round_quantity


class _Unset:
    __slots__ = ()

    def __repr__(self) -> str:
        return "<UNSET>"

    def __bool__(self) -> bool:
        return False


_UNSET = _Unset()


@dataclass
class GrnLine:
    """One product line received in a GRN."""

    product_id: int
    qty: Decimal
    unit_cost: Decimal
    mode: str = "AUTO"
    purchase_unit_id: Any = _UNSET
    purchase_factor: Any = _UNSET
    expected_unit_conversion_on: Any = _UNSET
    expected_base_unit_id: Any = _UNSET
    batch_no: str | None = None
    expiry_date: Any = None
    mrp: Decimal | None = None
    batch_id: int | None = None


@dataclass
class ValidatedGrnLine:
    """Pre-validated and normalized GRN line ready for application (#937, #926)."""

    product: Product
    product_id: int
    base_qty: Decimal
    base_unit_cost: Decimal
    supplier_line_total: Decimal
    purchase_qty: Decimal
    purchase_unit_cost: Decimal
    purchase_factor: Decimal
    purchase_unit_id: int | None
    p_unit_name: str | None
    b_unit_name: str | None
    raw_qty: Decimal
    raw_cost: Decimal
    batch_no: str | None = None
    expiry_date: Any = None
    mrp: Decimal | None = None
    batch_id: int | None = None


def invoice_key(reference: str | None) -> str:
    """Normalize a supplier invoice reference for duplicate matching (#1108).

    Trims surrounding whitespace and casefolds while preserving punctuation
    and leading zeros so distinct vendor invoice numbers never collapse.
    """
    if not isinstance(reference, str):
        return ""
    return reference.strip().casefold()


@dataclass(frozen=True)
class DuplicateReceiptMatch:
    """Summary of an existing completed receipt matching (supplier_id, invoice_key)."""

    id: int
    document_number: str
    reference_external: str | None
    date: datetime | None
    total_cost: Decimal
    status: str
    delivery_ordinal: int | None
    items: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize this match summary for UI worker signals."""
        return {
            "id": self.id,
            "document_number": self.document_number,
            "reference_external": self.reference_external,
            "date": self.date.isoformat() if self.date is not None else None,
            "total_cost": str(round_money(self.total_cost)),
            "status": self.status,
            "delivery_ordinal": self.delivery_ordinal,
            "items": [dict(item) for item in self.items],
        }


class DuplicateSupplierInvoice(ValueError):
    """Raised when a supplier invoice already has one or more completed receipts (#1108)."""

    def __init__(
        self,
        supplier_id: int,
        reference: str,
        key: str,
        matches: list[DuplicateReceiptMatch] | tuple[DuplicateReceiptMatch, ...],
    ) -> None:
        self.supplier_id = supplier_id
        self.reference = reference
        self.invoice_key = key
        self.matches: tuple[DuplicateReceiptMatch, ...] = tuple(matches)
        docs = ", ".join(m.document_number for m in self.matches) or "existing receipt"
        super().__init__(
            f"duplicate_supplier_invoice: Supplier {supplier_id} already has completed receipt(s) "
            f"for '{reference}' ({docs})"
        )

    @property
    def match_ids(self) -> tuple[int, ...]:
        """Ordered IDs of matching completed receipts."""
        return tuple(m.id for m in self.matches)

    def to_payload(self) -> dict[str, Any]:
        """Serialize conflict details for UI worker signals."""
        return {
            "code": "duplicate_supplier_invoice",
            "supplier_id": self.supplier_id,
            "reference": self.reference,
            "invoice_key": self.invoice_key,
            "match_ids": list(self.match_ids),
            "matches": [m.to_dict() for m in self.matches],
        }


def _is_sqlite_locked(exc: OperationalError) -> bool:
    msg = str(exc.orig if exc.orig is not None else exc).lower()
    return "database is locked" in msg or "database table is locked" in msg


def _clean_optional_str(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _build_match_summary(purchase: Purchase) -> DuplicateReceiptMatch:
    items_summary: list[dict[str, Any]] = []
    for item in sorted(purchase.items or [], key=lambda r: r.id or 0):
        product_name = item.product.name_en if item.product else f"Product #{item.product_id}"
        if item.purchase_qty is not None and (item.purchase_unit_id is not None or item.purchase_unit_name):
            qty_val = round_quantity(item.purchase_qty)
            unit_name = item.purchase_unit_name or (item.purchase_unit.name if item.purchase_unit else "")
        else:
            qty_val = round_quantity(item.qty_received)
            unit_name = item.base_unit_name or (item.product.unit.name if item.product and item.product.unit else "")
        items_summary.append(
            {
                "product_name": product_name,
                "qty": str(qty_val),
                "unit": unit_name,
                "line_total": str(round_money(item.line_total)),
            }
        )
    return DuplicateReceiptMatch(
        id=purchase.id,
        document_number=purchase.document_number,
        reference_external=purchase.reference_external,
        date=purchase.date,
        total_cost=round_money(purchase.total_cost or Decimal("0.00")),
        status=purchase.status,
        delivery_ordinal=purchase.delivery_ordinal,
        items=tuple(items_summary),
    )


def _load_duplicate_purchases(session: Session, supplier_id: int, key: str) -> list[Purchase]:
    if not supplier_id or not key:
        return []
    return (
        session.query(Purchase)
        .options(
            joinedload(Purchase.items).joinedload(PurchaseItem.product).joinedload(Product.unit),
            joinedload(Purchase.items).joinedload(PurchaseItem.purchase_unit),
        )
        .filter(
            Purchase.supplier_id == supplier_id,
            Purchase.invoice_key == key,
            Purchase.status == DocumentStatus.COMPLETED,
        )
        .order_by(Purchase.id.asc())
        .all()
    )


def _load_purchase_by_submission_id(session: Session, submission_id: str) -> Purchase | None:
    return (
        session.query(Purchase)
        .options(
            joinedload(Purchase.items).joinedload(PurchaseItem.product).joinedload(Product.unit),
            joinedload(Purchase.items).joinedload(PurchaseItem.purchase_unit),
            joinedload(Purchase.items).joinedload(PurchaseItem.batch),
            joinedload(Purchase.supplier),
            joinedload(Purchase.user),
        )
        .filter(Purchase.submission_id == submission_id)
        .first()
    )


def _line_core_signature_from_existing(item: PurchaseItem) -> tuple[Any, ...]:
    return (
        item.product_id,
        round_quantity(item.qty_received),
        round_money(item.unit_cost),
        round_quantity(item.purchase_qty) if item.purchase_qty is not None else None,
        round_money(item.purchase_unit_cost) if item.purchase_unit_cost is not None else None,
    )


def _line_core_signature_from_validated(vline: "ValidatedGrnLine") -> tuple[Any, ...]:
    return (
        vline.product_id,
        vline.base_qty,
        vline.base_unit_cost,
        vline.purchase_qty,
        vline.purchase_unit_cost,
    )


def _line_batch_matches(item: PurchaseItem, vline: "ValidatedGrnLine") -> bool:
    tracks_batches = bool(getattr(vline.product, "tracks_batches", False))
    if not tracks_batches:
        return True
    if vline.batch_id is not None:
        if item.batch_id != vline.batch_id:
            return False
        if item.batch is not None:
            if vline.batch_no is not None and item.batch.batch_no != vline.batch_no:
                return False
            if vline.expiry_date is not None and item.batch.expiry_date != vline.expiry_date:
                return False
            if vline.mrp is not None:
                existing_mrp = round_money(item.batch.mrp) if item.batch.mrp is not None else None
                if existing_mrp != vline.mrp:
                    return False
        return True
    if item.batch is None:
        return vline.batch_no is None and vline.expiry_date is None and vline.mrp is None
    existing_mrp = round_money(item.batch.mrp) if item.batch.mrp is not None else None
    return (item.batch.batch_no, item.batch.expiry_date, existing_mrp) == (
        vline.batch_no,
        vline.expiry_date,
        vline.mrp,
    )


def _verify_submission_matches(
    existing: Purchase,
    request: "GrnRequest",
    key: str,
    validated_lines: list["ValidatedGrnLine"],
) -> None:
    """Fail closed if a reused submission_id carries different immutable receipt fields."""
    existing_date = existing.date.date() if existing.date is not None else None
    request_date = request.date_received.date() if request.date_received is not None else None
    existing_items = sorted(existing.items or [], key=lambda r: r.id or 0)
    lines_match = len(existing_items) == len(validated_lines) and all(
        _line_core_signature_from_existing(item) == _line_core_signature_from_validated(vline)
        and _line_batch_matches(item, vline)
        for item, vline in zip(existing_items, validated_lines, strict=True)
    )
    if (
        existing.supplier_id != request.supplier_id
        or existing.invoice_key != key
        or existing.purchase_order_id != request.purchase_order_id
        or round_money(existing.input_vat or Decimal("0.00")) != round_money(request.input_vat)
        or existing_date != request_date
        or not lines_match
    ):
        raise ValueError("submission_id_conflict: submission_id was already used with different receipt contents")


def _validate_purchase_order_for_receipt(
    session: Session,
    purchase_order_id: int | None,
    supplier_id: int,
) -> tuple[PurchaseOrder | None, dict[int, list[Any]]]:
    """Validate PO exists, belongs to supplier, and is open for receipt (R11, R12)."""
    if not purchase_order_id:
        return None, {}
    order = (
        session.query(PurchaseOrder)
        .options(joinedload(PurchaseOrder.items))
        .filter(PurchaseOrder.id == purchase_order_id)
        .first()
    )
    if order is None:
        raise ValueError(f"Purchase order {purchase_order_id} not found")
    if order.supplier_id != supplier_id:
        raise ValueError("po_supplier_mismatch: Purchase order belongs to a different supplier")
    if order.status not in (
        PurchaseOrderService.STATUS_ORDERED,
        PurchaseOrderService.STATUS_PARTIALLY_RECEIVED,
    ):
        raise ValueError(f"Cannot receive goods against a {order.status.lower()} purchase order")
    return order, PurchaseOrderService.group_order_items_by_product(list(order.items))


def _validate_grn_actors(
    session: Session,
    operator_user_id: int | None,
    approver_user_id: int | None = None,
) -> tuple[User, User]:
    """Re-read and validate active operator and active GRN-authorized approver inside the posting transaction."""
    if operator_user_id is None:
        raise PermissionError(f"Permission denied: {Permissions.PURCHASE_CREATE_GRN} required")

    load_opts = [joinedload(User.role).joinedload(Role.permissions)]
    operator = session.get(User, operator_user_id, options=load_opts, populate_existing=True)
    if operator is None or operator.is_active is not True:
        raise PermissionError(f"Permission denied: {Permissions.PURCHASE_CREATE_GRN} required")

    if approver_user_id is None or approver_user_id == operator_user_id:
        approver = operator
    else:
        approver = session.get(User, approver_user_id, options=load_opts, populate_existing=True)
        if approver is None or approver.is_active is not True:
            raise PermissionError(f"Permission denied: {Permissions.PURCHASE_CREATE_GRN} required")

    if not PermissionService.user_has_permission(approver, Permissions.PURCHASE_CREATE_GRN):
        raise PermissionError(f"Permission denied: {Permissions.PURCHASE_CREATE_GRN} required")
    return operator, approver


def _resolve_ordinal_and_split_approval(
    session: Session,
    *,
    supplier_id: int,
    reference: str,
    key: str,
    operator_user_id: int | None,
    reviewed_purchase_ids: tuple[int, ...] | list[int] | None,
    split_reason: str | None,
    approved_by_user_id: int | None,
    fallback_approver_id: int | None,
) -> tuple[int, dict[str, Any] | None]:
    """Check existing completed receipts and validate explicit split approval if duplicates exist."""
    matches = _load_duplicate_purchases(session, supplier_id, key)
    if not matches:
        return 1, None

    match_summaries = [_build_match_summary(m) for m in matches]
    current_ids = tuple(m.id for m in matches)
    if reviewed_purchase_ids is None:
        raise DuplicateSupplierInvoice(supplier_id, reference, key, match_summaries)

    reviewed_tuple = tuple(int(pid) for pid in reviewed_purchase_ids)
    if reviewed_tuple != current_ids:
        raise DuplicateSupplierInvoice(supplier_id, reference, key, match_summaries)

    clean_reason = _clean_optional_str(split_reason)
    if not clean_reason:
        raise ValueError("split_reason_required: A reason is required to record another delivery for this invoice")

    approver_id = (
        approved_by_user_id
        if approved_by_user_id is not None
        else (fallback_approver_id if fallback_approver_id is not None else operator_user_id)
    )
    operator, approver = _validate_grn_actors(session, operator_user_id, approver_id)

    next_ordinal = max((m.delivery_ordinal or 0) for m in matches) + 1
    split_meta = {
        "operator_user_id": operator.id,
        "approver_user_id": approver.id,
        "split_reason": clean_reason,
        "supplier_id": supplier_id,
        "invoice_key": key,
        "delivery_ordinal": next_ordinal,
        "linked_purchase_ids": list(current_ids),
    }
    return next_ordinal, split_meta


@dataclass
class GrnRequest:
    """Payload for committing a GRN in a single atomic transaction."""

    supplier_id: int
    date_received: datetime
    supplier_invoice_no: str
    input_vat: Decimal
    lines: list[GrnLine]
    user_id: int
    purchase_order_id: int | None = None
    approved_by: int | None = None
    expected_unit_conversion_on: Any = _UNSET
    submission_id: str | None = None
    reviewed_purchase_ids: tuple[int, ...] | list[int] | None = None
    split_reason: str | None = None
    approved_by_user_id: int | None = None


class PurchaseService:
    """
    Service for managing purchases and stock reception (GRN).
    """

    @staticmethod
    def _validate_and_normalize_line(
        product: Product,
        raw_qty: Decimal,
        raw_cost: Decimal,
        mode: str,
        expected_base_unit_id: Any,
        purchase_unit_id: Any,
        purchase_factor: Any,
        expected_unit_conversion_on: Any,
        is_unit_conv_on: bool,
        batch_no: str | None = None,
        expiry_date: Any = None,
        mrp: Decimal | None = None,
        batch_id: int | None = None,
    ) -> ValidatedGrnLine:
        """Validate configuration snapshots, batch information, and normalize quantities/costs (#937, #926)."""
        if raw_qty <= Decimal("0"):
            raise ValueError(f"grn_invalid_qty: {raw_qty}")
        if raw_cost < Decimal("0.00"):
            raise ValueError(f"grn_invalid_cost: {raw_cost}")

        parsed_batch_no = (batch_no or "").strip() or None
        parsed_expiry_date = expiry_date
        parsed_mrp = round_money(Decimal(str(mrp))) if mrp is not None else None

        if getattr(product, "tracks_batches", False):
            if batch_id is None:
                if parsed_batch_no is None and (parsed_expiry_date is None or str(parsed_expiry_date).strip() == ""):
                    raise ValueError(f"Product {product.name_en} requires a batch number or expiry date.")
                if isinstance(parsed_expiry_date, str) and parsed_expiry_date.strip():
                    from cbpos.core.services.batch_service import BatchService

                    parsed_expiry_date = BatchService.parse_mmyy_to_month_end(parsed_expiry_date)

        if expected_unit_conversion_on is not _UNSET and expected_unit_conversion_on is not None:
            if expected_unit_conversion_on != is_unit_conv_on:
                raise ValueError("stale_conversion_configuration: feature toggle changed during GRN entry")

        authoritative_factor = (
            product.purchase_factor
            if (
                isinstance(getattr(product, "purchase_factor", None), (Decimal, int, float))
                and product.purchase_factor > 0
            )
            else Decimal("1.000")
        )
        has_product_conversion = bool(isinstance(product.purchase_unit_id, int) and authoritative_factor > Decimal("0"))

        if expected_base_unit_id is not _UNSET and expected_base_unit_id != product.unit_id:
            raise ValueError(f"stale_conversion_configuration: product {product.id} base unit changed")

        if mode == "PURCHASE":
            if not is_unit_conv_on:
                raise ValueError("stale_conversion_configuration: purchase unit mode requested but feature is disabled")
            if purchase_unit_id is not _UNSET and purchase_unit_id != product.purchase_unit_id:
                raise ValueError(f"stale_conversion_configuration: product {product.id} purchase unit changed")
            if not product.purchase_unit_id:
                raise ValueError(
                    f"stale_conversion_configuration: product {product.id} has no purchase unit configured"
                )
            if (
                purchase_factor is not _UNSET
                and purchase_factor is not None
                and purchase_factor != authoritative_factor
            ):
                raise ValueError(f"stale_conversion_configuration: product {product.id} factor changed")
            use_conversion = True
        elif mode == "BASE":
            if is_unit_conv_on:
                if purchase_unit_id is not _UNSET and purchase_unit_id != product.purchase_unit_id:
                    raise ValueError(f"stale_conversion_configuration: product {product.id} purchase unit changed")
                if (
                    purchase_factor is not _UNSET
                    and purchase_factor is not None
                    and purchase_factor != authoritative_factor
                ):
                    raise ValueError(f"stale_conversion_configuration: product {product.id} factor changed")
            use_conversion = False
        else:  # AUTO
            if purchase_unit_id is not _UNSET and purchase_unit_id is not None and not is_unit_conv_on:
                raise ValueError(
                    "stale_conversion_configuration: line configured with purchase unit but feature is disabled"
                )
            if is_unit_conv_on:
                if purchase_unit_id is not _UNSET and purchase_unit_id != product.purchase_unit_id:
                    raise ValueError(f"stale_conversion_configuration: product {product.id} purchase unit changed")
                if (
                    product.purchase_unit_id is not None
                    and purchase_factor is not _UNSET
                    and purchase_factor is not None
                    and purchase_factor != authoritative_factor
                ):
                    raise ValueError(f"stale_conversion_configuration: product {product.id} factor changed")
            use_conversion = is_unit_conv_on and has_product_conversion

        if use_conversion:
            purchase_qty = raw_qty
            purchase_unit_cost = raw_cost
            purchase_factor_val = authoritative_factor
            purchase_unit_id_val = product.purchase_unit_id

            base_qty = round_quantity(purchase_qty * purchase_factor_val)
            base_unit_cost = round_money(purchase_unit_cost / purchase_factor_val)
            supplier_line_total = round_money(purchase_qty * purchase_unit_cost)
            p_unit_name = product.purchase_unit.name if product.purchase_unit else None
        else:
            purchase_qty = None
            purchase_unit_cost = None
            purchase_factor_val = Decimal("1.000")
            purchase_unit_id_val = None

            base_qty = round_quantity(raw_qty)
            base_unit_cost = round_money(raw_cost)
            supplier_line_total = round_money(raw_qty * raw_cost)
            p_unit_name = None

        if base_qty <= Decimal("0"):
            raise ValueError(f"grn_invalid_qty: {raw_qty} results in zero base quantity")

        b_unit_name = product.unit.name if product.unit else None

        return ValidatedGrnLine(
            product=product,
            product_id=product.id,
            base_qty=base_qty,
            base_unit_cost=base_unit_cost,
            supplier_line_total=supplier_line_total,
            purchase_qty=purchase_qty,
            purchase_unit_cost=purchase_unit_cost,
            purchase_factor=purchase_factor_val,
            purchase_unit_id=purchase_unit_id_val,
            p_unit_name=p_unit_name,
            b_unit_name=b_unit_name,
            raw_qty=raw_qty,
            raw_cost=raw_cost,
            batch_no=parsed_batch_no,
            expiry_date=parsed_expiry_date,
            mrp=parsed_mrp,
            batch_id=batch_id,
        )

    @staticmethod
    def find_duplicate_invoices(supplier_id: int, reference: str) -> list[DuplicateReceiptMatch]:
        """Return completed receipts for ``(supplier_id, invoice_key(reference))`` ordered by id ASC."""
        key = invoice_key(reference)
        if not supplier_id or not key:
            return []
        db = Database()
        with db.get_session() as session:
            return [_build_match_summary(p) for p in _load_duplicate_purchases(session, supplier_id, key)]

    @staticmethod
    def receive_goods(request: GrnRequest) -> Purchase:
        """Receive goods (GRN) in a single atomic transaction.

        Validates all inputs, checks permissions and duplicate supplier invoices,
        supports idempotent replay via ``submission_id``, allocates the document
        number and ``delivery_ordinal`` inside the session, updates stock/AVCO,
        atomically increments supplier payable, and writes audit log row(s).

        On any error, rolls back everything so no partial state or orphan
        document remains.
        """
        if not request.lines:
            raise ValueError("grn_no_items")
        if request.input_vat < Decimal("0.00"):
            raise ValueError("grn_invalid_vat")
        if request.date_received.date() > datetime.now().date():
            raise ValueError("grn_future_date")

        for line in request.lines:
            if line.qty <= Decimal("0"):
                raise ValueError(f"grn_invalid_qty: {line.qty}")
            if line.unit_cost < Decimal("0.00"):
                raise ValueError(f"grn_invalid_cost: {line.unit_cost}")

        clean_sub_id = _clean_optional_str(request.submission_id)
        key = invoice_key(request.supplier_invoice_no)
        ref_display = request.supplier_invoice_no.strip() if isinstance(request.supplier_invoice_no, str) else ""

        def _validate_lines(session: Session) -> list[ValidatedGrnLine]:
            is_unit_conv_on = FeatureFlags.is_on(Features.UNIT_CONVERSION)
            if request.expected_unit_conversion_on is not _UNSET and request.expected_unit_conversion_on is not None:
                if request.expected_unit_conversion_on != is_unit_conv_on:
                    raise ValueError("stale_conversion_configuration: feature toggle changed during GRN entry")

            for line in request.lines:
                if not line.product_id or not session.get(Product, line.product_id):
                    raise ValueError(f"Product {line.product_id} not found")

            validated: list[ValidatedGrnLine] = []
            for line in request.lines:
                product = session.get(Product, line.product_id)
                vline = PurchaseService._validate_and_normalize_line(
                    product=product,
                    raw_qty=line.qty,
                    raw_cost=line.unit_cost,
                    mode=getattr(line, "mode", "AUTO"),
                    expected_base_unit_id=getattr(line, "expected_base_unit_id", _UNSET),
                    purchase_unit_id=getattr(line, "purchase_unit_id", _UNSET),
                    purchase_factor=getattr(line, "purchase_factor", _UNSET),
                    expected_unit_conversion_on=getattr(line, "expected_unit_conversion_on", _UNSET),
                    is_unit_conv_on=is_unit_conv_on,
                    batch_no=getattr(line, "batch_no", None),
                    expiry_date=getattr(line, "expiry_date", None),
                    mrp=getattr(line, "mrp", None),
                    batch_id=getattr(line, "batch_id", None),
                )
                validated.append(vline)
            return validated

        db = Database()
        try:
            with db.get_session() as session:
                acquire_sqlite_write_lock(session)

                operator, approver = _validate_grn_actors(session, request.user_id, request.approved_by)

                if not key:
                    raise ValueError("grn_invoice_required: Supplier invoice reference is required")

                supplier = session.get(Supplier, request.supplier_id, with_for_update=True)
                if not supplier:
                    raise ValueError(f"Supplier {request.supplier_id} not found")

                # Validate lines once so both replay verification and posting share exact normalized values.
                validated_lines = _validate_lines(session)

                if clean_sub_id is not None:
                    existing_sub = _load_purchase_by_submission_id(session, clean_sub_id)
                    if existing_sub is not None:
                        _verify_submission_matches(existing_sub, request, key, validated_lines)
                        session.expunge_all()
                        return existing_sub

                order, order_items_by_product = _validate_purchase_order_for_receipt(
                    session, request.purchase_order_id, request.supplier_id
                )

                next_ordinal, split_meta = _resolve_ordinal_and_split_approval(
                    session,
                    supplier_id=request.supplier_id,
                    reference=ref_display,
                    key=key,
                    operator_user_id=request.user_id,
                    reviewed_purchase_ids=request.reviewed_purchase_ids,
                    split_reason=request.split_reason,
                    approved_by_user_id=request.approved_by_user_id,
                    fallback_approver_id=request.approved_by,
                )

                # Generate number inside caller session so rollback avoids gap in numbering
                doc_number = DocumentService.generate_number("PURCHASE", session=session)

                purchase = Purchase(
                    document_number=doc_number,
                    type="purchase",
                    date=request.date_received,
                    user_id=request.user_id,
                    status=DocumentStatus.COMPLETED,
                    reference_external=request.supplier_invoice_no,
                    supplier_id=request.supplier_id,
                    total_cost=Decimal("0.00"),
                    input_vat=request.input_vat,
                    purchase_order_id=request.purchase_order_id,
                    invoice_key=key,
                    delivery_ordinal=next_ordinal,
                    submission_id=clean_sub_id,
                )
                session.add(purchase)
                session.flush()

                total_purchase_cost = Decimal("0.00")

                for vline in validated_lines:
                    order_rows = order_items_by_product.get(vline.product_id, [])
                    primary_order_item = PurchaseOrderService.allocate_qty_to_order_items(order_rows, vline.base_qty)

                    line_batch_id = vline.batch_id
                    if vline.product.tracks_batches and line_batch_id is None:
                        # Lock parent Product first to preserve Product -> ProductBatch hierarchy
                        session.query(Product).filter(Product.id == vline.product_id).with_for_update().first()
                        existing_batch = (
                            session.query(ProductBatch)
                            .filter(
                                ProductBatch.product_id == vline.product_id,
                                ProductBatch.batch_no == vline.batch_no,
                                ProductBatch.expiry_date == vline.expiry_date,
                                ProductBatch.mrp == vline.mrp,
                            )
                            .with_for_update()
                            .first()
                        )
                        if existing_batch is not None:
                            existing_batch.received_at = datetime.now()
                            line_batch_id = existing_batch.id
                        else:
                            new_batch = ProductBatch(
                                product_id=vline.product_id,
                                batch_no=vline.batch_no,
                                expiry_date=vline.expiry_date,
                                mrp=vline.mrp,
                                cost=vline.base_unit_cost,
                                qty_on_hand=Decimal("0.000"),
                                is_active=True,
                            )
                            session.add(new_batch)
                            session.flush()
                            line_batch_id = new_batch.id

                    purchase_item = PurchaseItem(
                        purchase_id=purchase.id,
                        product_id=vline.product_id,
                        qty_received=vline.base_qty,
                        unit_cost=vline.base_unit_cost,
                        purchase_order_item_id=primary_order_item.id if primary_order_item else None,
                        purchase_unit_id=vline.purchase_unit_id,
                        purchase_factor=vline.purchase_factor,
                        purchase_qty=vline.purchase_qty,
                        purchase_unit_cost=vline.purchase_unit_cost,
                        purchase_unit_name=vline.p_unit_name,
                        base_unit_name=vline.b_unit_name,
                        batch_id=line_batch_id,
                    )
                    session.add(purchase_item)

                    total_purchase_cost += vline.supplier_line_total

                    # Record stock movement and compute AVCO
                    old_qty = vline.product.stock_qty
                    old_cost = vline.product.cost if vline.product.cost is not None else Decimal("0.00")

                    StockService.record_movement(
                        product_id=vline.product_id,
                        qty_change=vline.base_qty,
                        movement_type="PURCHASE",
                        user_id=request.user_id,
                        document_id=purchase.id,
                        session=session,
                        batch_id=line_batch_id,
                    )

                    # Invariant 2: if old_qty <= 0, new_cost = base_unit_cost; else weighted average
                    if old_qty <= Decimal("0"):
                        new_cost = vline.base_unit_cost
                    else:
                        new_cost = round_money(
                            (old_qty * old_cost + vline.base_qty * vline.base_unit_cost) / (old_qty + vline.base_qty)
                        )
                    vline.product.cost = new_cost

                purchase.total_cost = total_purchase_cost

                if order:
                    order.status = (
                        PurchaseOrderService.STATUS_RECEIVED
                        if all(item.qty_received >= item.qty_ordered for item in order.items)
                        else PurchaseOrderService.STATUS_PARTIALLY_RECEIVED
                    )

                # Update supplier payable atomically and write matching ledger entry (T03)
                new_balance = SupplierPayableService.apply_payable_delta_in_session(
                    session,
                    supplier.id,
                    total_purchase_cost,
                )
                SupplierPayableService.record_purchase_in_session(
                    session,
                    supplier.id,
                    purchase.id,
                    total_purchase_cost,
                    purchase.document_number,
                    new_balance,
                    purchase.user_id,
                )

                # Audit log(s)
                if split_meta is not None:
                    split_meta["purchase_id"] = purchase.id
                    split_meta["document_number"] = purchase.document_number
                    session.add(
                        AuditLog(
                            user_id=purchase.user_id,
                            action="SPLIT_PURCHASE_DELIVERY",
                            event_type="PURCHASE",
                            details=json.dumps(split_meta, sort_keys=True),
                        )
                    )

                effective_approver_id = split_meta["approver_user_id"] if split_meta is not None else approver.id
                log = AuditLog(
                    user_id=purchase.user_id,
                    action="COMMIT_PURCHASE",
                    event_type="PURCHASE",
                    details=(
                        f"Committed GRN {purchase.document_number} "
                        f"({len(request.lines)} item(s), total cost {total_purchase_cost:.2f}, "
                        f"operator_user_id={operator.id}, approver_user_id={effective_approver_id})."
                    ),
                )
                session.add(log)

                session.commit()
                session.refresh(purchase)
                return purchase
        except OperationalError as exc:
            if _is_sqlite_locked(exc):
                exc.retryable = True  # type: ignore[attr-defined]
                exc.submission_id = clean_sub_id  # type: ignore[attr-defined]
            raise
        except IntegrityError as exc:
            msg = str(exc.orig if exc.orig is not None else exc).lower()
            if clean_sub_id is not None and ("uq_purchases_submission_id" in msg or "submission_id" in msg):
                with db.get_session() as refetch_session:
                    winner = _load_purchase_by_submission_id(refetch_session, clean_sub_id)
                    if winner is not None:
                        validated_lines = _validate_lines(refetch_session)
                        _verify_submission_matches(winner, request, key, validated_lines)
                        refetch_session.expunge_all()
                        return winner
            if "uq_purchases_supplier_invoice_ordinal" in msg or (
                "supplier_id" in msg and "invoice_key" in msg and "delivery_ordinal" in msg
            ):
                with db.get_session() as refetch_session:
                    matches = [
                        _build_match_summary(p)
                        for p in _load_duplicate_purchases(refetch_session, request.supplier_id, key)
                    ]
                raise DuplicateSupplierInvoice(request.supplier_id, ref_display, key, matches) from exc
            raise

    @staticmethod
    def create_purchase(
        supplier_id: int,
        reference_external: str,  # Vendor Invoice #
        user_id: int,
        date_received: datetime | None = None,
        purchase_order_id: int | None = None,
    ) -> Purchase:
        """
        Create a new purchase (GRN) header in DRAFT status.

        Args:
            purchase_order_id: the Purchase Order this GRN is receiving
                against, if any (#486). A single order may be received via
                multiple separate GRNs over time.
        """
        if date_received is None:
            date_received = datetime.now()

        # Generate internal GRN number
        document_number = DocumentService.generate_number("PURCHASE")

        db = Database()
        with db.get_session() as session:
            purchase = Purchase(
                document_number=document_number,
                type="purchase",  # Polymorphic identity
                date=date_received,
                user_id=user_id,
                status="DRAFT",
                reference_external=reference_external,
                supplier_id=supplier_id,
                total_cost=Decimal("0.00"),
                purchase_order_id=purchase_order_id,
            )
            session.add(purchase)
            session.commit()
            session.refresh(purchase)
            return purchase

    @staticmethod
    def commit_purchase(
        purchase_id: int,
        items_data: list[dict[str, Any]],
        input_vat: Decimal = Decimal("0.00"),
        expected_unit_conversion_on: Any = _UNSET,
        *,
        reviewed_purchase_ids: tuple[int, ...] | list[int] | None = None,
        split_reason: str | None = None,
        approved_by_user_id: int | None = None,
    ) -> Purchase:
        """
        Commit a purchase:
        1. Create PurchaseItems.
        2. Update stock quantity.
        3. Update product cost price (Weighted Average).
        4. Log StockMovement.
        5. Mark purchase as COMPLETED.

        items_data format: [{'product_id': int, 'qty': Decimal, 'cost': Decimal}]

        Args:
            input_vat: VAT amount shown on the supplier's invoice for this
                GRN, entered manually (not computed). Deductible against
                Output VAT in TaxLiabilityReport.
            expected_unit_conversion_on: Expected UNIT_CONVERSION feature state.
                Fails closed with stale_conversion_configuration if mismatched.
        """
        db = Database()
        supplier_id_ref: int | None = None
        key_ref = ""
        ref_display = ""
        try:
            with db.get_session() as session:
                acquire_sqlite_write_lock(session)

                purchase = session.get(Purchase, purchase_id)
                if not purchase:
                    raise ValueError("Purchase not found")
                if purchase.status == DocumentStatus.COMPLETED:
                    raise ValueError("Purchase already committed")

                operator, acting_user = _validate_grn_actors(session, purchase.user_id, approved_by_user_id)

                supplier_id_ref = purchase.supplier_id
                ref_display = (
                    purchase.reference_external.strip() if isinstance(purchase.reference_external, str) else ""
                )
                key_ref = invoice_key(purchase.reference_external)
                if not key_ref:
                    raise ValueError("grn_invoice_required: Supplier invoice reference is required")

                # Lock supplier before PO/duplicate checks to match receive_goods lock ordering.
                supplier = session.get(Supplier, purchase.supplier_id, with_for_update=True)

                order, order_items_by_product = _validate_purchase_order_for_receipt(
                    session, purchase.purchase_order_id, purchase.supplier_id
                )

                next_ordinal, split_meta = _resolve_ordinal_and_split_approval(
                    session,
                    supplier_id=purchase.supplier_id,
                    reference=ref_display,
                    key=key_ref,
                    operator_user_id=purchase.user_id,
                    reviewed_purchase_ids=reviewed_purchase_ids,
                    split_reason=split_reason,
                    approved_by_user_id=approved_by_user_id,
                    fallback_approver_id=None,
                )

                total_purchase_cost = Decimal("0.00")
                is_unit_conv_on = FeatureFlags.is_on(Features.UNIT_CONVERSION)
                if expected_unit_conversion_on is not _UNSET and expected_unit_conversion_on is not None:
                    if expected_unit_conversion_on != is_unit_conv_on:
                        raise ValueError(
                            "stale_conversion_configuration: feature toggle changed during purchase commit"
                        )

                # Phase 1: Validate all products exist before checking configuration
                for item_data in items_data:
                    product_id = item_data.get("product_id")
                    if not product_id or not session.get(Product, product_id):
                        raise ValueError(f"Product {product_id} not found")

                # Phase 2: Validate all items and configuration before mutating state
                validated_items: list[ValidatedGrnLine] = []
                for item_data in items_data:
                    product_id = item_data.get("product_id")
                    product = session.get(Product, product_id)

                    raw_qty = Decimal(str(item_data.get("qty", item_data.get("quantity", "0"))))
                    raw_cost = Decimal(str(item_data.get("cost", item_data.get("unit_cost", "0"))))
                    mode = item_data.get("mode", "AUTO")
                    if "expected_base_unit_id" in item_data:
                        expected_base_unit_id = item_data["expected_base_unit_id"]
                    elif "base_unit_id" in item_data:
                        expected_base_unit_id = item_data["base_unit_id"]
                    else:
                        expected_base_unit_id = _UNSET

                    if "purchase_unit_id" in item_data:
                        purchase_unit_id = item_data["purchase_unit_id"]
                    elif "expected_purchase_unit_id" in item_data:
                        purchase_unit_id = item_data["expected_purchase_unit_id"]
                    else:
                        purchase_unit_id = _UNSET

                    if "purchase_factor" in item_data and item_data["purchase_factor"] is not None:
                        purchase_factor = Decimal(str(item_data["purchase_factor"]))
                    elif "expected_purchase_factor" in item_data and item_data["expected_purchase_factor"] is not None:
                        purchase_factor = Decimal(str(item_data["expected_purchase_factor"]))
                    elif "purchase_factor" in item_data or "expected_purchase_factor" in item_data:
                        purchase_factor = None
                    else:
                        purchase_factor = _UNSET

                    if "expected_unit_conversion_on" in item_data:
                        expected_conv_on = item_data["expected_unit_conversion_on"]
                    else:
                        expected_conv_on = _UNSET

                    vline = PurchaseService._validate_and_normalize_line(
                        product=product,
                        raw_qty=raw_qty,
                        raw_cost=raw_cost,
                        mode=mode,
                        expected_base_unit_id=expected_base_unit_id,
                        purchase_unit_id=purchase_unit_id,
                        purchase_factor=purchase_factor,
                        expected_unit_conversion_on=expected_conv_on,
                        is_unit_conv_on=is_unit_conv_on,
                        batch_no=item_data.get("batch_no"),
                        expiry_date=item_data.get("expiry_date"),
                        mrp=item_data.get("mrp"),
                        batch_id=item_data.get("batch_id"),
                    )
                    validated_items.append(vline)

                # Reserve identity inside posting transaction before mutating stock/payable
                purchase.invoice_key = key_ref
                purchase.delivery_ordinal = next_ordinal
                session.flush()

                for vline in validated_items:
                    order_rows = order_items_by_product.get(vline.product_id, [])
                    primary_order_item = PurchaseOrderService.allocate_qty_to_order_items(order_rows, vline.base_qty)

                    line_batch_id = vline.batch_id
                    if vline.product.tracks_batches and line_batch_id is None:
                        # Lock parent Product first to preserve Product -> ProductBatch hierarchy
                        session.query(Product).filter(Product.id == vline.product_id).with_for_update().first()
                        existing_batch = (
                            session.query(ProductBatch)
                            .filter(
                                ProductBatch.product_id == vline.product_id,
                                ProductBatch.batch_no == vline.batch_no,
                                ProductBatch.expiry_date == vline.expiry_date,
                                ProductBatch.mrp == vline.mrp,
                            )
                            .with_for_update()
                            .first()
                        )
                        if existing_batch is not None:
                            existing_batch.received_at = datetime.now()
                            line_batch_id = existing_batch.id
                        else:
                            new_batch = ProductBatch(
                                product_id=vline.product_id,
                                batch_no=vline.batch_no,
                                expiry_date=vline.expiry_date,
                                mrp=vline.mrp,
                                cost=vline.base_unit_cost,
                                qty_on_hand=Decimal("0.000"),
                                is_active=True,
                            )
                            session.add(new_batch)
                            session.flush()
                            line_batch_id = new_batch.id

                    # Create Purchase Item
                    purchase_item = PurchaseItem(
                        purchase_id=purchase.id,
                        product_id=vline.product_id,
                        qty_received=vline.base_qty,
                        unit_cost=vline.base_unit_cost,
                        purchase_order_item_id=primary_order_item.id if primary_order_item else None,
                        purchase_unit_id=vline.purchase_unit_id,
                        purchase_factor=vline.purchase_factor,
                        purchase_qty=vline.purchase_qty,
                        purchase_unit_cost=vline.purchase_unit_cost,
                        purchase_unit_name=vline.p_unit_name,
                        base_unit_name=vline.b_unit_name,
                        batch_id=line_batch_id,
                    )
                    session.add(purchase_item)

                    total_purchase_cost += vline.supplier_line_total

                    old_qty = vline.product.stock_qty
                    old_cost = vline.product.cost if vline.product.cost is not None else Decimal("0.00")

                    # 1. Update Stock & Log Movement via StockService
                    StockService.record_movement(
                        product_id=vline.product_id,
                        qty_change=vline.base_qty,
                        movement_type="PURCHASE",
                        user_id=purchase.user_id,
                        document_id=purchase.id,
                        session=session,
                        batch_id=line_batch_id,
                    )

                    # 2. Calculate Weighted Average Cost (Invariant 2, #899)
                    if old_qty <= Decimal("0"):
                        vline.product.cost = vline.base_unit_cost
                    else:
                        vline.product.cost = round_money(
                            (old_qty * old_cost + vline.base_qty * vline.base_unit_cost) / (old_qty + vline.base_qty)
                        )

                # Finalize Purchase
                purchase.total_cost = total_purchase_cost
                purchase.input_vat = input_vat
                purchase.status = DocumentStatus.COMPLETED

                if order:
                    order.status = (
                        PurchaseOrderService.STATUS_RECEIVED
                        if all(item.qty_received >= item.qty_ordered for item in order.items)
                        else PurchaseOrderService.STATUS_PARTIALLY_RECEIVED
                    )

                # Update supplier payable atomically (T03); supplier was locked before duplicate check.
                if supplier:
                    new_balance = SupplierPayableService.apply_payable_delta_in_session(
                        session,
                        supplier.id,
                        total_purchase_cost,
                    )
                    SupplierPayableService.record_purchase_in_session(
                        session,
                        supplier.id,
                        purchase.id,
                        total_purchase_cost,
                        purchase.document_number,
                        new_balance,
                        purchase.user_id,
                    )

                if split_meta is not None:
                    split_meta["purchase_id"] = purchase.id
                    split_meta["document_number"] = purchase.document_number
                    session.add(
                        AuditLog(
                            user_id=purchase.user_id,
                            action="SPLIT_PURCHASE_DELIVERY",
                            event_type="PURCHASE",
                            details=json.dumps(split_meta, sort_keys=True),
                        )
                    )

                effective_approver_id = split_meta["approver_user_id"] if split_meta is not None else acting_user.id
                log = AuditLog(
                    user_id=purchase.user_id,
                    action="COMMIT_PURCHASE",
                    event_type="PURCHASE",
                    details=(
                        f"Committed GRN {purchase.document_number} "
                        f"({len(items_data)} item(s), total cost {total_purchase_cost:.2f}, "
                        f"operator_user_id={operator.id}, approver_user_id={effective_approver_id})."
                    ),
                )
                session.add(log)

                session.commit()
                session.refresh(purchase)
                return purchase
        except OperationalError as exc:
            if _is_sqlite_locked(exc):
                exc.retryable = True  # type: ignore[attr-defined]
            raise
        except IntegrityError as exc:
            msg = str(exc.orig if exc.orig is not None else exc).lower()
            if (
                supplier_id_ref is not None
                and key_ref
                and (
                    "uq_purchases_supplier_invoice_ordinal" in msg
                    or ("supplier_id" in msg and "invoice_key" in msg and "delivery_ordinal" in msg)
                )
            ):
                with db.get_session() as refetch_session:
                    matches = [
                        _build_match_summary(p)
                        for p in _load_duplicate_purchases(refetch_session, supplier_id_ref, key_ref)
                    ]
                raise DuplicateSupplierInvoice(supplier_id_ref, ref_display, key_ref, matches) from exc
            raise

    @staticmethod
    def get_all_purchases(
        status: str | None = None,
        supplier_id: int | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 500,
    ) -> list[Purchase]:
        """
        Get filtered list of purchases with eager-loaded relationships.

        Args:
            status: Filter by document status (COMPLETED, DRAFT, VOID).
            supplier_id: Filter by supplier.
            date_from: Filter from date.
            date_to: Filter to date.
            limit: Max results.

        Returns:
            List of Purchase objects ordered by date descending.
        """
        db = Database()
        with db.get_session() as session:
            query = session.query(Purchase).options(
                joinedload(Purchase.supplier),
                joinedload(Purchase.items),
                joinedload(Purchase.user),
            )

            if status:
                query = query.filter(Purchase.status == status)
            if supplier_id:
                query = query.filter(Purchase.supplier_id == supplier_id)
            start_dt, end_dt = range_for(date_from, date_to)
            if start_dt:
                query = query.filter(Purchase.date >= start_dt)
            if end_dt:
                query = query.filter(Purchase.date < end_dt)

            purchases = query.order_by(Purchase.date.desc()).limit(limit).all()
            for p in purchases:
                session.expunge(p)
            return purchases

    @staticmethod
    def get_purchase_count() -> int:
        """Get total count of purchases."""
        db = Database()
        with db.get_session() as session:
            return session.query(func.count(Purchase.id)).scalar() or 0

    @staticmethod
    def get_purchase(purchase_id: int) -> Purchase | None:
        """Fetch a single purchase by id with items (and their products), supplier, and user eager-loaded."""
        db = Database()
        with db.get_session() as session:
            purchase = (
                session.query(Purchase)
                .options(
                    joinedload(Purchase.items).joinedload(PurchaseItem.product).joinedload(Product.unit),
                    joinedload(Purchase.items).joinedload(PurchaseItem.purchase_unit),
                    joinedload(Purchase.supplier),
                    joinedload(Purchase.user),
                )
                .filter(Purchase.id == purchase_id)
                .first()
            )
            if purchase:
                session.expunge_all()
            return purchase
