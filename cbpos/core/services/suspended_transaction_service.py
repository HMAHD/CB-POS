import json
import logging
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from cbpos.core.database import Database
from cbpos.core.models import Product, SuspendedTransaction
from cbpos.core.services.pricing_service import PricingService
from cbpos.core.services.product_service import ProductService
from cbpos.core.utils.formatters import format_currency
from cbpos.i18n import _t

logger = logging.getLogger(__name__)


@dataclass
class RecallResult:
    """Result of recalling a suspended bill, including success status and notices."""

    ok: bool
    notices: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return self.ok


def _swap_cart_state(target_cart, source_cart) -> None:
    """Atomically replace target_cart's in-memory state with source_cart's built state."""
    target_cart.items = source_cart.items
    target_cart._customer = source_cart._customer
    target_cart.cart_discount_type = source_cart.cart_discount_type
    target_cart.cart_discount_value = source_cart.cart_discount_value
    target_cart.loyalty_points_redeemed = source_cart.loyalty_points_redeemed


def serialize_cart_v2(cart_service) -> tuple[str, int | None]:
    """Serialize cart items and discounts to v2 JSON payload and return (json_string, customer_id)."""
    lines_data = []
    for item in cart_service.items:
        lines_data.append(
            {
                "product_id": item["product"].id,
                "barcode": item["product"].barcode,
                "qty": str(item["qty"]),
                "unit_price": str(item["unit_price"]),
                "original_price": str(item["original_price"]),
                "is_manual_price": bool(item.get("is_manual_price", False)),
                "override_approved_by": item.get("override_approved_by"),
                "discount_type": item.get("discount_type", "NONE"),
                "discount_value": str(item.get("discount_value", Decimal("0.00"))),
                "notes": item.get("note") or item.get("notes") or "",
                "serials": item.get("serials", []),
                "line_id": item.get("line_id"),
                "covered_line_id": item.get("covered_line_id"),
                "batch_id": item.get("batch_id"),
                "batch_mrp": str(item["batch_mrp"]) if item.get("batch_mrp") is not None else None,
                "applied_rule": item.get("applied_rule"),
            }
        )

    cart_data = {
        "discount_type": cart_service.cart_discount_type,
        "discount_value": str(cart_service.cart_discount_value),
        "loyalty_points_redeemed": int(getattr(cart_service, "loyalty_points_redeemed", 0) or 0),
    }

    totals = cart_service.get_totals()
    payload = {
        "v": 2,
        "cart": cart_data,
        "lines": lines_data,
        "totals": {
            "subtotal": str(totals.get("subtotal", Decimal("0.00"))),
            "final_total": str(totals.get("final_total", Decimal("0.00"))),
        },
    }
    customer = cart_service.get_customer()
    return json.dumps(payload), (customer.id if customer else None)


class SuspendedTransactionService:
    """
    Service for managing suspended (held) transactions.
    Handles serialization, storage, and recall of held bills.
    """

    @staticmethod
    def hold_bill(cart_service, note: str = None) -> int | None:
        """Serialize cart items and save to SuspendedTransaction (v2 format).

        Preserves line discounts, price overrides, notes, cart discounts,
        and customer.

        Returns the suspended transaction ID on success, None on failure.
        """
        db = Database()
        try:
            with db.get_session() as session:
                json_data, customer_id = serialize_cart_v2(cart_service)
                suspended = SuspendedTransaction(
                    data=json_data,
                    note=note,
                    customer_id=customer_id,
                    is_autosave=False,
                )
                session.add(suspended)
                session.flush()
                return suspended.id
        except Exception as e:
            logger.error("Hold Bill Failed: %s", e)
            return None

    @staticmethod
    def hold_bill_and_consume_autosave(
        cart_service,
        terminal_id: str,
        note: str | None = None,
        *,
        preserve_existing_id: int | None = None,
        preserve_existing_revision: int | None = None,
    ) -> int | None:
        """Suspend the current cart as an ordinary held bill and atomically tombstone
        the terminal's power-cut autosave in the exact same transaction.

        If preserve_existing_id (and optional preserve_existing_revision) matches an
        active autosave row on this terminal, that deferred draft is preserved as a
        separate held bill before tombstoning.
        """
        from cbpos.core.services.cart_autosave_service import CartAutosaveService

        db = Database()
        try:
            with db.get_session() as session:
                if preserve_existing_id is not None:
                    CartAutosaveService._preserve_deferred_autosave_in_session(
                        session,
                        terminal_id,
                        preserve_existing_id,
                        preserve_existing_revision=preserve_existing_revision,
                    )

                json_data, customer_id = serialize_cart_v2(cart_service)
                suspended = SuspendedTransaction(
                    data=json_data,
                    note=note,
                    customer_id=customer_id,
                    is_autosave=False,
                )
                session.add(suspended)
                session.flush()

                # Atomically tombstone any active autosave on this terminal
                CartAutosaveService.delete_autosave_in_session(session, terminal_id)

                session.commit()
                return suspended.id
        except Exception as e:
            logger.error("Hold bill and consume autosave failed: %s", e)
            return None

    @staticmethod
    def get_held_bills() -> list:
        """Return a list of all suspended transactions (excluding autosaves)."""
        db = Database()
        with db.get_session() as session:
            suspended = (
                session.query(SuspendedTransaction)
                .filter(SuspendedTransaction.is_autosave.is_(False))
                .order_by(SuspendedTransaction.timestamp.desc())
                .all()
            )
            # Detach objects
            for s in suspended:
                session.expunge(s)
            return suspended

    @staticmethod
    def recall_bill(suspended_id: int, cart_service) -> RecallResult:
        """Restore cart (and its attached customer, if any) from
        SuspendedTransaction and delete the record.

        Builds a temporary cart and swaps caller state only after DB commit
        succeeds so replay or commit failures never mutate the caller's cart.
        """
        from cbpos.core.services.cart_service import CartService

        db = Database()
        temp_cart = CartService()
        notices: list[str] = []
        try:
            with db.get_session() as session:
                suspended = session.get(SuspendedTransaction, suspended_id, with_for_update=True)
                if not suspended:
                    return RecallResult(ok=False)

                payload = json.loads(suspended.data)
                customer_id = suspended.customer_id

                customer = None
                if customer_id:
                    from cbpos.core.services.customer_service import CustomerService

                    customer = CustomerService().get_customer(customer_id)
                    temp_cart.set_customer(customer)

                if isinstance(payload, dict) and payload.get("v") == 2:
                    # v2 format
                    lines = payload.get("lines", [])
                    restored_line_ids: set[str] = set()
                    for line in lines:
                        product_id = line.get("product_id")
                        barcode = line.get("barcode")
                        product = None
                        if product_id:
                            product = session.get(Product, product_id)
                        if (not product or not product.is_active) and barcode:
                            product = ProductService.get_by_barcode(barcode)

                        if not product or not product.is_active:
                            name = (product.name_en if product else None) or barcode or f"Item #{product_id}"
                            notices.append(_t("orders.recall_item_missing", name=name))
                            continue

                        line_id = line.get("line_id")
                        covered_line_id = line.get("covered_line_id")
                        if covered_line_id and covered_line_id not in restored_line_ids:
                            notices.append(
                                _t(
                                    "orders.recall_plan_missing_covered_item",
                                    default=f"Extended warranty plan for missing item was removed: {product.name_en}",
                                    plan=product.name_en,
                                )
                            )
                            continue

                        qty = Decimal(str(line.get("qty", "1.000"))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                        batch_id = line.get("batch_id")
                        raw_bmrp = line.get("batch_mrp")
                        batch_mrp = Decimal(str(raw_bmrp)) if raw_bmrp is not None else None
                        line_idx = temp_cart.add_item(
                            product,
                            qty,
                            covered_line_id=covered_line_id,
                            line_id=line_id,
                            batch_id=batch_id,
                            batch_mrp=batch_mrp,
                            allow_expired=False,
                        )
                        if line_id:
                            restored_line_ids.add(line_id)
                        if line.get("applied_rule") is not None:
                            temp_cart.items[line_idx]["applied_rule"] = line["applied_rule"]
                        if line.get("serials") is not None:
                            temp_cart.items[line_idx]["serials"] = list(line.get("serials"))

                        held_orig = Decimal(str(line.get("original_price", product.price)))
                        held_unit = Decimal(str(line.get("unit_price", product.price)))

                        # Check if product's current base price changed
                        current_pricing = PricingService.calculate_price(product, customer, batch_mrp=batch_mrp)
                        current_orig = current_pricing["original_price"]
                        if current_orig != held_orig:
                            notices.append(
                                _t(
                                    "orders.recall_price_changed",
                                    name=product.name_en,
                                    new=format_currency(current_orig),
                                    old=format_currency(held_orig),
                                )
                            )

                        if line.get("is_manual_price"):
                            temp_cart.restore_line_override(
                                line_idx, held_unit, approved_by=line.get("override_approved_by")
                            )
                        elif held_unit != temp_cart.items[line_idx]["unit_price"]:
                            temp_cart.items[line_idx]["unit_price"] = held_unit
                            temp_cart.items[line_idx]["original_price"] = held_orig
                            temp_cart._recalculate_line(temp_cart.items[line_idx])

                        # Restore discount
                        disc_type = line.get("discount_type", "NONE")
                        disc_val = Decimal(str(line.get("discount_value", "0.00")))
                        if disc_type != "NONE" and disc_val > Decimal("0.00"):
                            temp_cart.restore_line_discount(line_idx, disc_type, disc_val)

                        # Restore note
                        note = line.get("notes") or line.get("note")
                        if note:
                            temp_cart.set_line_note(line_idx, note)

                    # Restore cart discount
                    cart_info = payload.get("cart", {})
                    cart_disc_type = cart_info.get("discount_type", "NONE")
                    cart_disc_val = Decimal(str(cart_info.get("discount_value", "0.00")))
                    if cart_disc_type != "NONE" and cart_disc_val > Decimal("0.00"):
                        temp_cart.restore_cart_discount(cart_disc_type, cart_disc_val)
                    loyalty_pts = int(cart_info.get("loyalty_points_redeemed", 0) or 0)
                    if loyalty_pts > 0 and hasattr(temp_cart, "set_loyalty_redemption"):
                        temp_cart.set_loyalty_redemption(loyalty_pts)

                else:
                    # Legacy v1 format (list of dicts)
                    items_data = payload if isinstance(payload, list) else []
                    for item in items_data:
                        product = ProductService.get_by_barcode(item["barcode"])
                        if product and product.is_active:
                            temp_cart.add_item(
                                product,
                                Decimal(str(item["qty"])).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
                            )
                        elif product and not product.is_active:
                            notices.append(_t("orders.recall_item_missing", name=product.name_en))
                        else:
                            notices.append(_t("orders.recall_item_missing", name=item.get("barcode", "Unknown")))

                session.delete(suspended)
                session.commit()

            _swap_cart_state(cart_service, temp_cart)
            return RecallResult(ok=True, notices=notices)
        except Exception as e:
            logger.error("Recall Bill Failed: %s", e)
            return RecallResult(ok=False)

    @staticmethod
    def get_held_bill_count() -> int:
        """Return the number of currently held bills (excluding autosaves)."""
        db = Database()
        with db.get_session() as session:
            return session.query(SuspendedTransaction).filter(SuspendedTransaction.is_autosave.is_(False)).count()

    @staticmethod
    def get_latest_suspended() -> SuspendedTransaction:
        """Return the most recent suspended transaction, detached from session (excluding autosaves)."""
        db = Database()
        with db.get_session() as session:
            suspended = (
                session.query(SuspendedTransaction)
                .filter(SuspendedTransaction.is_autosave.is_(False))
                .order_by(SuspendedTransaction.timestamp.desc())
                .first()
            )
            if suspended:
                session.expunge(suspended)
            return suspended
