import logging
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import exists, or_, select, update
from sqlalchemy.orm import joinedload

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus
from cbpos.core.database import Database
from cbpos.core.models import AuditLog, Customer, Document, Product, Proforma, ProformaItem, Role, User
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.document_service import DocumentService
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.services.tax_service import TaxService
from cbpos.core.utils.money import round_money

logger = logging.getLogger(__name__)


class ProformaService:
    """Service for managing proforma invoices / quotations."""

    @staticmethod
    def _validate_validity_days(validity_days: Any) -> int:
        """Validate that validity_days is an integer between 1 and 365 inclusive."""
        if isinstance(validity_days, bool) or not isinstance(validity_days, int) or not (1 <= validity_days <= 365):
            raise ValueError("validity_days must be an integer between 1 and 365")
        return validity_days

    @staticmethod
    def get_quantity_decimals(product: Product | None) -> int:
        """Return allowed decimal places for a product's quantity (0..3)."""
        if product is None:
            return 3
        unit = getattr(product, "unit", None)
        if unit is not None and getattr(unit, "decimal_places", None) is not None:
            return max(0, min(int(unit.decimal_places), 3))
        return 3 if getattr(product, "is_weighted", False) else 0

    @staticmethod
    def validate_quantity_precision(quantity: Any, product: Product | None) -> Decimal:
        """Validate that quantity is positive, finite, and fits product/unit precision."""
        try:
            qty = Decimal(str(quantity))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ValueError("Quantity must be a valid decimal number") from exc
        if not qty.is_finite() or qty <= 0:
            raise ValueError("Quantity must be greater than zero")
        decimals = ProformaService.get_quantity_decimals(product)
        quantum = Decimal(1).scaleb(-decimals)
        if qty != qty.quantize(quantum, rounding=ROUND_HALF_UP):
            if decimals == 0:
                raise ValueError("Whole-piece product quantity must be a whole number (0 decimal places)")
            raise ValueError(f"Quantity precision exceeds unit limit of {decimals} decimal places")
        return qty.quantize(quantum, rounding=ROUND_HALF_UP)

    @staticmethod
    def calculate_line_total(
        quantity: Decimal | str | int,
        unit_price: Decimal | str | int,
        discount_type: str = "NONE",
        discount_value: Decimal | str | int = Decimal("0.00"),
    ) -> dict[str, Decimal]:
        """Calculate rounded line totals using the same ROUND_HALF_UP policy as CartService."""
        qty = Decimal(str(quantity))
        price = round_money(unit_price)
        gross_line = round_money(qty * price)

        disc_type = (discount_type or "NONE").upper()
        if disc_type not in ("NONE", "PERCENTAGE", "FIXED"):
            raise ValueError(f"Invalid discount_type: {disc_type}")
        disc_val = Decimal(str(discount_value or 0))
        discount_amount = Decimal("0.00")
        if disc_type == "PERCENTAGE":
            if disc_val < 0 or disc_val > 100:
                raise ValueError("Percentage discount must be between 0 and 100")
            discount_amount = round_money(gross_line * (disc_val / Decimal("100")))
        elif disc_type == "FIXED":
            if disc_val < 0:
                raise ValueError("Fixed discount cannot be negative")
            discount_amount = round_money(disc_val)

        discount_amount = min(discount_amount, gross_line)
        net_line = round_money(gross_line - discount_amount)
        return {
            "gross_line": gross_line,
            "discount_amount": discount_amount,
            "line_total": net_line,
        }

    @staticmethod
    def get_active_customer_choices() -> list[tuple[int, str]]:
        """Return lightweight (id, name) choices for active customers without loading contacts."""
        db = Database()
        with db.get_session() as session:
            stmt = (
                select(Customer.id, Customer.name)
                .where(Customer.is_active.is_(True))
                .order_by(Customer.name, Customer.id)
            )
            return [(row[0], row[1]) for row in session.execute(stmt).all()]

    @staticmethod
    def compare_quote_prices(proforma_id: int) -> list[dict[str, Any]]:
        """Compare quoted unit prices against current live product prices."""
        db = Database()
        with db.get_session() as session:
            proforma = (
                session.query(Proforma)
                .options(joinedload(Proforma.items).joinedload(ProformaItem.product))
                .filter_by(id=proforma_id)
                .first()
            )
            if not proforma:
                return []
            return ProformaService._build_price_differences(proforma)

    @staticmethod
    def _build_price_differences(proforma: Proforma) -> list[dict[str, Any]]:
        """Build price-difference records from a loaded Proforma."""
        diffs: list[dict[str, Any]] = []
        for item in proforma.items:
            if item.product is None:
                continue
            quoted_price = round_money(item.unit_price)
            current_price = round_money(item.product.price)
            if current_price != quoted_price:
                diffs.append(
                    {
                        "product_id": item.product_id,
                        "product_name": item.product_name,
                        "quoted_unit_price": quoted_price,
                        "current_unit_price": current_price,
                        "price_difference": round_money(current_price - quoted_price),
                    }
                )
        return diffs

    @staticmethod
    def create_proforma(
        items: list[dict[str, Any]],
        customer_id: int | None = None,
        validity_days: int = 30,
        notes: str | None = None,
        acting_user_id: int | None = None,
    ) -> Proforma | None:
        """
        Create a new proforma/quotation.

        Args:
            items: List of dicts with keys: product_id, quantity, unit_price,
                   discount_type, discount_value, line_total, product_name
            customer_id: Optional customer ID.
            validity_days: Days until expiry (default 30).
            notes: Optional notes.
            acting_user_id: Optional ID of user creating the proforma.

        Returns:
            Created Proforma or None on failure.
        """
        valid_days = ProformaService._validate_validity_days(validity_days)

        effective_user_id = acting_user_id
        if effective_user_id is None:
            curr = AuthService.get_current_user()
            if curr:
                effective_user_id = curr.id

        if not effective_user_id:
            logger.error("No user logged in for proforma creation")
            return None

        db = Database()
        with db.get_session() as session:
            user = session.get(User, effective_user_id, options=[joinedload(User.role).joinedload(Role.permissions)])
            if not user or not PermissionService.user_has_permission(user, Permissions.DOCUMENTS_CREATE_PROFORMA):
                raise PermissionError("Permission denied: documents.create_proforma required")

            try:
                product_ids = {item["product_id"] for item in items if item.get("product_id") is not None}
                products_by_id: dict[int, Product] = {}
                if product_ids:
                    loaded_products = (
                        session.query(Product)
                        .options(joinedload(Product.unit))
                        .filter(Product.id.in_(product_ids))
                        .all()
                    )
                    products_by_id = {p.id: p for p in loaded_products}

                normalized_items: list[dict[str, Any]] = []
                total = Decimal("0.00")
                for item_data in items:
                    product = products_by_id.get(item_data.get("product_id"))
                    qty = ProformaService.validate_quantity_precision(item_data["quantity"], product)
                    unit_price = round_money(item_data["unit_price"])
                    disc_type = (item_data.get("discount_type") or "NONE").upper()
                    raw_disc_val = Decimal(str(item_data.get("discount_value", 0) or 0))
                    disc_val = round_money(raw_disc_val) if disc_type == "FIXED" else raw_disc_val
                    calc = ProformaService.calculate_line_total(
                        quantity=qty,
                        unit_price=unit_price,
                        discount_type=disc_type,
                        discount_value=disc_val,
                    )
                    normalized_items.append(
                        {
                            "product_id": item_data["product_id"],
                            "product_name": item_data["product_name"],
                            "quantity": qty,
                            "unit_price": unit_price,
                            "discount_type": disc_type,
                            "discount_value": disc_val,
                            "line_total": calc["line_total"],
                        }
                    )
                    total += calc["line_total"]

                total = round_money(total)
                doc_number = DocumentService.generate_number("PROFORMA")
                now = datetime.now()
                expiry = now.date() + timedelta(days=valid_days)

                # Sri Lankan backward tax calc from MRP (via TaxService)
                taxes = TaxService.calculate_taxes(total)
                tax_vat = taxes["vat"]
                tax_sscl = taxes["sscl"]

                proforma = Proforma(
                    document_number=doc_number,
                    type="proforma",
                    date=now,
                    user_id=effective_user_id,
                    status=DocumentStatus.QUOTE,
                    customer_id=customer_id,
                    total_amount=total,
                    tax_vat=round_money(tax_vat),
                    tax_sscl=round_money(tax_sscl),
                    validity_days=valid_days,
                    expiry_date=expiry,
                    notes=notes,
                )
                session.add(proforma)
                session.flush()

                for item_data in normalized_items:
                    proforma_item = ProformaItem(
                        proforma_id=proforma.id,
                        product_id=item_data["product_id"],
                        product_name=item_data["product_name"],
                        quantity=item_data["quantity"],
                        unit_price=item_data["unit_price"],
                        discount_type=item_data["discount_type"],
                        discount_value=item_data["discount_value"],
                        line_total=item_data["line_total"],
                    )
                    session.add(proforma_item)

                session.commit()
                logger.info("Proforma %s created successfully", doc_number)
                return proforma

            except (PermissionError, ValueError):
                session.rollback()
                raise
            except Exception as e:
                logger.error("Failed to create proforma: %s", e)
                session.rollback()
                return None

    @staticmethod
    def get_proformas(
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        customer_id: int | None = None,
        status: str | None = None,
    ) -> list[Proforma]:
        """Get proformas with optional filters."""
        db = Database()
        with db.get_session() as session:
            query = session.query(Proforma).options(
                joinedload(Proforma.customer),
                joinedload(Proforma.user),
            )

            if date_from:
                query = query.filter(Proforma.date >= date_from)
            if date_to:
                query = query.filter(Proforma.date <= date_to)
            if customer_id:
                query = query.filter(Proforma.customer_id == customer_id)
            if status:
                query = query.filter(Proforma.status == status)

            return query.order_by(Proforma.date.desc()).all()

    @staticmethod
    def get_proforma_details(proforma_id: int) -> Proforma | None:
        """Get a proforma with eager-loaded items."""
        db = Database()
        with db.get_session() as session:
            return (
                session.query(Proforma)
                .options(
                    joinedload(Proforma.items).joinedload(ProformaItem.product),
                    joinedload(Proforma.customer),
                    joinedload(Proforma.user),
                )
                .filter_by(id=proforma_id)
                .first()
            )

    @staticmethod
    def convert_to_sale(
        proforma_id: int,
        acting_user_id: int | None = None,
        *,
        today: date | None = None,
    ) -> dict[str, Any] | None:
        """
        Prepare proforma data for conversion to a sale.

        Returns a dict with items, customer_id, price differences, and actor metadata
        that can be used to populate the SalesView cart. Does NOT mark as converted yet -
        that happens after the sale is completed.
        """
        effective_user_id = acting_user_id
        if effective_user_id is None:
            curr = AuthService.get_current_user()
            if curr:
                effective_user_id = curr.id

        if not effective_user_id:
            raise PermissionError("Permission denied: authenticated user required")

        effective_today = today or date.today()

        db = Database()
        with db.get_session() as session:
            user = session.get(User, effective_user_id, options=[joinedload(User.role).joinedload(Role.permissions)])
            if not user or not PermissionService.user_has_permission(user, Permissions.DOCUMENTS_CONVERT_PROFORMA):
                raise PermissionError("Permission denied: documents.convert_proforma required")

            proforma = (
                session.query(Proforma)
                .options(
                    joinedload(Proforma.items).joinedload(ProformaItem.product),
                )
                .filter_by(id=proforma_id)
                .first()
            )

            if not proforma:
                logger.error("Proforma %s not found", proforma_id)
                return None

            if proforma.status != DocumentStatus.QUOTE:
                logger.error("Proforma %s is not in QUOTE status (is %s)", proforma_id, proforma.status)
                return None

            if proforma.expiry_date is not None and proforma.expiry_date < effective_today:
                logger.error(
                    "Proforma %s expired on %s (today %s)",
                    proforma_id,
                    proforma.expiry_date,
                    effective_today,
                )
                return None

            price_differences = ProformaService._build_price_differences(proforma)
            cart_items = []
            for item in proforma.items:
                quoted_price = round_money(item.unit_price)
                current_price = round_money(item.product.price) if item.product is not None else quoted_price
                calc = ProformaService.calculate_line_total(
                    quantity=item.quantity,
                    unit_price=quoted_price,
                    discount_type=item.discount_type or "NONE",
                    discount_value=item.discount_value or Decimal("0.00"),
                )
                cart_items.append(
                    {
                        "product": item.product,
                        "product_id": item.product_id,
                        "product_name": item.product_name,
                        "quantity": item.quantity,
                        "unit_price": quoted_price,
                        "quoted_unit_price": quoted_price,
                        "current_unit_price": current_price,
                        "price_difference": round_money(current_price - quoted_price),
                        "discount_type": item.discount_type or "NONE",
                        "discount_value": round_money(item.discount_value or Decimal("0.00")),
                        "discount_amount": calc["discount_amount"],
                        "line_total": calc["line_total"],
                    }
                )

            return {
                "proforma_id": proforma.id,
                "document_number": proforma.document_number,
                "customer_id": proforma.customer_id,
                "created_by_user_id": proforma.user_id,
                "authorized_by_user_id": effective_user_id,
                "acting_user_id": effective_user_id,
                "preserve_quoted_terms": True,
                "price_differences": price_differences,
                "items": cart_items,
            }

    @staticmethod
    def mark_converted_in_session(
        session,
        proforma_id: int,
        sale_id: int,
        *,
        today: date | None = None,
    ) -> bool:
        """Atomically mark a valid QUOTE proforma as CONVERTED inside an existing session."""
        effective_today = today or date.today()
        valid_proforma = exists().where(
            Proforma.id == Document.id,
            or_(Proforma.expiry_date.is_(None), Proforma.expiry_date >= effective_today),
        )
        claim_stmt = (
            update(Document)
            .where(
                Document.id == proforma_id,
                Document.type == "proforma",
                Document.status == DocumentStatus.QUOTE,
                valid_proforma,
            )
            .values(status=DocumentStatus.CONVERTED)
            .execution_options(synchronize_session=False)
        )
        result = session.execute(claim_stmt)
        if result.rowcount != 1:
            logger.warning(
                "Refusing to convert proforma %s (not QUOTE, missing, or expired as of %s) for sale %s",
                proforma_id,
                effective_today,
                sale_id,
            )
            return False

        link_stmt = (
            update(Proforma)
            .where(Proforma.id == proforma_id)
            .values(converted_sale_id=sale_id)
            .execution_options(synchronize_session=False)
        )
        session.execute(link_stmt)
        loaded = session.identity_map.get(session.identity_key(Proforma, proforma_id))
        if loaded is not None:
            session.expire(loaded, ["status", "converted_sale_id"])
        logger.info("Proforma %s marked as CONVERTED (sale %s)", proforma_id, sale_id)
        return True

    @staticmethod
    def mark_converted(proforma_id: int, sale_id: int) -> bool:
        """Mark a proforma as CONVERTED after successful sale."""
        db = Database()
        with db.get_session() as session:
            try:
                converted = ProformaService.mark_converted_in_session(session, proforma_id, sale_id)
                if converted:
                    session.commit()
                return converted
            except Exception as e:
                logger.error("Failed to mark proforma converted: %s", e)
                session.rollback()
                return False

    @staticmethod
    def void_proforma(
        proforma_id: int,
        reason_id: int | None = None,
        acting_user_id: int | None = None,
    ) -> bool:
        """Void a proforma/quotation."""
        effective_user_id = acting_user_id
        if effective_user_id is None:
            curr = AuthService.get_current_user()
            if curr:
                effective_user_id = curr.id

        if not effective_user_id:
            raise PermissionError("Permission denied: authenticated user required")

        db = Database()
        with db.get_session() as session:
            user = session.get(User, effective_user_id, options=[joinedload(User.role).joinedload(Role.permissions)])
            if not user or not PermissionService.user_has_permission(user, Permissions.DOCUMENTS_VOID):
                raise PermissionError("Permission denied: documents.void required")

            try:
                proforma = session.query(Proforma).filter_by(id=proforma_id).first()
                if not proforma:
                    return False
                if proforma.status in (DocumentStatus.VOID, DocumentStatus.CONVERTED):
                    return False

                proforma.status = DocumentStatus.VOID
                if reason_id:
                    proforma.void_reason_id = reason_id
                session.add(
                    AuditLog(
                        user_id=effective_user_id,
                        action="VOID_PROFORMA",
                        event_type="TRANSACTION",
                        details=f"Voided proforma {proforma.document_number} (id={proforma.id}, reason_id={reason_id})",
                    )
                )
                session.commit()
                logger.info("Proforma %s voided", proforma_id)
                return True
            except Exception as e:
                logger.error("Failed to void proforma: %s", e)
                session.rollback()
                return False

    @staticmethod
    def expire_overdue() -> int:
        """Mark past-expiry proformas as EXPIRED. Returns count of expired."""
        db = Database()
        with db.get_session() as session:
            try:
                today = date.today()
                overdue = (
                    session.query(Proforma)
                    .filter(
                        Proforma.status == DocumentStatus.QUOTE,
                        Proforma.expiry_date < today,
                    )
                    .all()
                )

                count = 0
                for proforma in overdue:
                    proforma.status = DocumentStatus.EXPIRED
                    count += 1

                if count > 0:
                    session.commit()
                    logger.info("Expired %d overdue proformas", count)

                return count
            except Exception as e:
                logger.error("Failed to expire overdue proformas: %s", e)
                session.rollback()
                return 0
