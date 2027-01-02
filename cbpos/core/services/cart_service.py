import logging
import types
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select

from cbpos.core.models import Customer, Product
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.logging_service import LoggingService
from cbpos.core.services.pricing_service import PricingService
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t

logger = logging.getLogger(__name__)


class CartService:
    """
    Service to manage the current sale's shopping cart.
    Holds state in memory.
    """

    def __init__(self):
        """Start an empty cart with no customer and no cart-level discount."""
        self.items: list[dict[str, Any]] = []
        self._customer: Customer | None = None
        self.customer_sync_uid: str | None = None
        self.cart_discount_type = "NONE"
        self.cart_discount_value = Decimal("0.00")
        self.loyalty_points_redeemed = 0

    def set_customer(self, customer: Customer | None):
        """Set the customer for the current cart and recalculate prices."""
        self._customer = customer
        if customer is None:
            self.customer_sync_uid = None
            self.loyalty_points_redeemed = 0
        else:
            raw_uid = getattr(customer, "sync_uid", None)
            self.customer_sync_uid = str(raw_uid).strip() if isinstance(raw_uid, str) and raw_uid.strip() else None
        self._recalculate_all_prices()

    def get_customer(self) -> Customer | None:
        """Return the customer currently attached to the cart, if any."""
        return self._customer

    def add_item(
        self,
        product: Product,
        qty: Decimal = Decimal("1.000"),
        serials: list[str | None] | None = None,
        covered_line_id: str | None = None,
        line_id: str | None = None,
        batch_id: int | None = None,
        batch_mrp: Decimal | None = None,
        allow_expired: bool = False,
        merge: bool = True,
    ) -> int:
        """Add a product to the cart and return the target line index.

        When ``merge`` is True and an existing line matches ``(product_id,
        covered_line_id, batch_id)``, update quantity and append serial slots.
        Pass ``merge=False`` when loading distinct quotation lines.
        """
        if qty <= Decimal("0"):
            raise ValueError("Quantity must be positive")

        if covered_line_id is not None:
            covered_item = next((it for it in self.items if it.get("line_id") == covered_line_id), None)
            if not covered_item:
                raise ValueError(
                    _t(
                        "cart.extended_plan_requires_covered_item",
                        default="Extended warranty requires a covered item in the cart",
                    )
                )
            existing_plan_qty = sum(it["qty"] for it in self.items if it.get("covered_line_id") == covered_line_id)
            if existing_plan_qty + qty > covered_item["qty"]:
                raise ValueError(
                    _t(
                        "cart.plan_qty_exceeds_covered",
                        default="Plan quantity cannot exceed covered item quantity",
                    )
                )

        int_qty = int(qty) if (qty > 0 and qty % Decimal("1") == Decimal("0")) else 0
        new_slots = list(serials) if serials is not None else [None] * int_qty

        # Check if product already in cart with matching covered_line_id and batch_id
        if merge:
            for idx, item in enumerate(self.items):
                if (
                    item["product"].id == product.id
                    and item.get("covered_line_id") == covered_line_id
                    and item.get("batch_id") == batch_id
                ):
                    old_serials = list(item.get("serials", []))
                    item["serials"] = old_serials + new_slots
                    self.update_quantity(idx, item["qty"] + qty)
                    return idx

        # Calculate price using Pricing Engine (passing optional batch_mrp)
        if batch_mrp is not None:
            pricing = PricingService.calculate_price(product, self._customer, batch_mrp=batch_mrp)
        else:
            pricing = PricingService.calculate_price(product, self._customer)

        flags = self._resolve_effective_flags(product)
        new_item = {
            "line_id": line_id or str(uuid.uuid4()),
            "covered_line_id": covered_line_id,
            "product": product,
            "qty": qty,
            "unit_price": pricing["final_price"],
            "original_price": pricing["original_price"],
            "applied_rule": pricing["applied_rule"],
            "discount_type": "NONE",
            "discount_value": Decimal("0.00"),
            "is_manual_price": False,
            "total": Decimal("0.00"),
            "subtotal": Decimal("0.00"),  # Gross line total
            # Captured now, not at totals time: by then nothing guarantees
            # the detached product can still reach its category (#701, #797).
            "tax_exempt": flags["vat_exempt"],
            "vat_exempt": flags["vat_exempt"],
            "sscl_exempt": flags["sscl_exempt"],
            "note": None,
            "override_approved_by": None,
            "serials": new_slots,
            "batch_id": batch_id,
            "batch_mrp": batch_mrp,
            "allow_expired": allow_expired,
        }
        self._recalculate_line(new_item)
        self.items.append(new_item)
        return len(self.items) - 1

    def update_quantity(self, index: int, qty: Decimal) -> str | None:
        """Change a line's quantity, keeping any existing discount applied.

        Quantity reduction is permission-gated (SALES_VOID) and audited in SalesView (#893).
        """
        if not (0 <= index < len(self.items)):
            return None

        item = self.items[index]
        old_qty = item["qty"]
        new_qty = Decimal(str(qty))
        if new_qty <= Decimal("0"):
            raise ValueError("Quantity must be positive")

        cov_id = item.get("covered_line_id")
        if cov_id:
            covered_item = next((it for it in self.items if it.get("line_id") == cov_id), None)
            if covered_item:
                other_plan_qty = sum(
                    it["qty"] for i, it in enumerate(self.items) if i != index and it.get("covered_line_id") == cov_id
                )
                if other_plan_qty + new_qty > covered_item["qty"]:
                    raise ValueError(
                        _t(
                            "cart.plan_qty_exceeds_covered",
                            default="Plan quantity cannot exceed covered item quantity",
                        )
                    )

        item["qty"] = new_qty
        notice = None

        line_id = item.get("line_id")
        if line_id:
            linked_plans = [it for it in self.items if it.get("covered_line_id") == line_id]
            total_plan_qty = sum(it["qty"] for it in linked_plans)
            if new_qty < total_plan_qty:
                excess = total_plan_qty - new_qty
                for p_item in reversed(linked_plans):
                    if excess <= Decimal("0"):
                        break
                    if p_item["qty"] <= excess:
                        excess -= p_item["qty"]
                        p_item["qty"] = Decimal("0")
                    else:
                        p_item["qty"] -= excess
                        excess = Decimal("0")
                    self._recalculate_line(p_item)

                self.items = [it for it in self.items if it["qty"] > Decimal("0")]
                notice = _t(
                    "cart.plan_qty_adjusted_for_covered",
                    default="Extended warranty plan quantities adjusted to match covered item",
                )

        # Adjust serial slots to match integer quantity
        new_int_qty = int(new_qty) if (new_qty > 0 and new_qty % Decimal("1") == Decimal("0")) else 0
        cur_serials = list(item.get("serials", []))
        if new_int_qty > len(cur_serials):
            cur_serials.extend([None] * (new_int_qty - len(cur_serials)))
            item["serials"] = cur_serials
        elif new_int_qty < len(cur_serials):
            item["serials"] = cur_serials[:new_int_qty]

        if item.get("discount_type") == "FIXED" and old_qty > Decimal("0"):
            old_discount = item["discount_value"]
            scaled_discount = round_money(old_discount * new_qty / old_qty)
            gross_line = new_qty * item["unit_price"]

            try:
                self._validate_discount_cap("FIXED", scaled_discount, reference_amount=gross_line)
                item["discount_value"] = scaled_discount
            except ValueError:
                item["discount_type"] = "NONE"
                item["discount_value"] = Decimal("0.00")
                product_name = getattr(item.get("product"), "name_en", "")
                notice = _t("cart.discount_removed_qty", name=product_name)

        self._recalculate_line(item)
        return notice

    def would_discard_serials(self, index: int, new_qty: Decimal) -> list[str]:
        """Return non-empty serials that would be truncated if line index is reduced to new_qty."""
        if not (0 <= index < len(self.items)):
            return []
        item = self.items[index]
        cur_serials = item.get("serials", [])
        target_len = int(new_qty) if (new_qty > 0 and new_qty % Decimal("1") == Decimal("0")) else 0
        if target_len < len(cur_serials):
            return [str(s).strip().upper() for s in cur_serials[target_len:] if s and str(s).strip()]
        return []

    def get_all_cart_serials(self, exclude_index: int | None = None) -> set[str]:
        """Return set of all non-empty serials across all lines in the cart, optionally excluding one line."""
        serials: set[str] = set()
        for idx, item in enumerate(self.items):
            if exclude_index is not None and idx == exclude_index:
                continue
            for s in item.get("serials", []):
                if s and str(s).strip():
                    serials.add(str(s).strip().upper())
        return serials

    def set_item_serials(self, index: int, serials: list[str | None]) -> None:
        """Set normalized serial numbers on a cart line with cart-wide uniqueness validation."""
        if not (0 <= index < len(self.items)):
            raise IndexError("Cart item index out of range")

        item = self.items[index]
        normalized: list[str | None] = []
        line_seen: set[str] = set()
        external_serials = self.get_all_cart_serials(exclude_index=index)

        for s in serials:
            if s is None or not str(s).strip():
                normalized.append(None)
            else:
                clean = str(s).strip().upper()
                if clean in line_seen or clean in external_serials:
                    raise ValueError(f"Duplicate serial number '{clean}' in cart")
                line_seen.add(clean)
                normalized.append(clean)

        expected_len = (
            int(item["qty"]) if (item["qty"] > 0 and item["qty"] % Decimal("1") == Decimal("0")) else len(serials)
        )
        if len(normalized) < expected_len:
            normalized.extend([None] * (expected_len - len(normalized)))
        elif len(normalized) > expected_len:
            normalized = normalized[:expected_len]

        item["serials"] = normalized

    def remove_item(self, index: int) -> list[dict[str, Any]]:
        """Remove an item by its index in the list, along with any linked plan items.

        Returns the removed item dicts (primary item followed by any linked plans).
        """
        if not (0 <= index < len(self.items)):
            return []
        item = self.items.pop(index)
        removed = [item]
        line_id = item.get("line_id")
        if line_id:
            remaining = []
            for it in self.items:
                if it.get("covered_line_id") == line_id:
                    removed.append(it)
                else:
                    remaining.append(it)
            self.items = remaining
        return removed

    def clear(self):
        """Empty the cart."""
        self.items = []
        self._customer = None
        self.customer_sync_uid = None
        self.cart_discount_type = "NONE"
        self.cart_discount_value = Decimal("0.00")
        self.loyalty_points_redeemed = 0

    def set_loyalty_redemption(self, points: int):
        """Set loyalty points to redeem as a rupee discount on checkout (ADR-0002)."""
        self.loyalty_points_redeemed = max(0, int(points or 0))

    def apply_line_discount(
        self,
        index: int,
        type: str,
        value: Decimal,
        user: Any = None,
        *,
        override_approved: bool = False,
    ):
        """Apply discount to a specific line item.

        `user` is the manager/cashier who authorized this discount
        (from check_permission_with_override) -- when given, the override
        is written to AuditLog the same way every other permission-gated
        action in the app already is (refund, void, permission change).
        """
        if 0 <= index < len(self.items):
            item = self.items[index]
            gross_line = round_money(item["qty"] * item["unit_price"])
            if override_approved:
                self._require_discount_override_permission(user)
            else:
                self._validate_discount_cap(type, value, reference_amount=gross_line)
            item["discount_type"] = type
            item["discount_value"] = Decimal(str(value))
            self._recalculate_line(item)

            if user is not None:
                suffix = " (override)" if override_approved else ""
                LoggingService.log_action(
                    user_id=user.id,
                    action="LINE_DISCOUNT",
                    event_type="TRANSACTION",
                    details=f"Applied {type} discount ({value}) to '{item['product'].name_en}'{suffix}",
                )

    def apply_cart_discount(
        self,
        type: str,
        value: Decimal,
        user: Any = None,
        *,
        override_approved: bool = False,
    ):
        """Apply discount to the entire cart."""
        subtotal = sum((item["total"] for item in self.items), Decimal("0.00"))
        if override_approved:
            self._require_discount_override_permission(user)
        else:
            self._validate_discount_cap(type, value, reference_amount=subtotal)
        self.cart_discount_type = type
        self.cart_discount_value = Decimal(str(value))
        if user is not None:
            suffix = " (override)" if override_approved else ""
            LoggingService.log_action(
                user_id=user.id,
                action="BILL_DISCOUNT",
                event_type="TRANSACTION",
                details=f"Applied bill discount {type} {value}{suffix}",
            )

    def remove_cart_discount(self):
        """Remove any bill-level discount from the cart."""
        self.cart_discount_type = "NONE"
        self.cart_discount_value = Decimal("0.00")

    def override_price(self, index: int, new_price: Decimal, user: Any) -> bool:
        """
        Override the price of a specific line item.

        Requires permission check (handled by caller or decorator). Also
        blocked outright if the product has `price_change_allowed=False`
        (e.g. a regulated/fixed-price item) -- that's a per-product lock
        beneath the permission check, not something an authorized user can
        override (#490).

        Returns:
            True if the price was changed, False if blocked because this
            product doesn't allow price changes.
        """
        if new_price < Decimal("0"):
            raise ValueError("Price cannot be negative")

        if 0 <= index < len(self.items):
            item = self.items[index]

            if not item["product"].price_change_allowed:
                return False

            original_price = item["unit_price"]
            item["unit_price"] = Decimal(str(new_price))
            item["is_manual_price"] = True
            item["override_approved_by"] = getattr(user, "id", user) if user else None
            # Reset discount if price is manually overridden?
            # Strategy: Keep discount, apply on new price.
            self._recalculate_line(item)

            LoggingService.log_action(
                user_id=user.id,
                action="PRICE_OVERRIDE",
                event_type="TRANSACTION",
                details=(f"Overrode price of '{item['product'].name_en}' from {original_price} to {new_price}"),
            )
            return True
        return False

    def restore_line_override(self, index: int, new_price: Decimal, approved_by: Any = None) -> bool:
        """Restore a previously approved price override without re-prompting or logging as a new override."""
        if 0 <= index < len(self.items):
            item = self.items[index]
            item["unit_price"] = Decimal(str(new_price))
            item["is_manual_price"] = True
            item["override_approved_by"] = approved_by
            self._recalculate_line(item)
            return True
        return False

    def restore_line_discount(self, index: int, type: str, value: Decimal):
        """Restore an already approved line discount without re-validating the cap."""
        if 0 <= index < len(self.items):
            item = self.items[index]
            item["discount_type"] = type
            item["discount_value"] = Decimal(str(value))
            self._recalculate_line(item)

    def restore_cart_discount(self, type: str, value: Decimal):
        """Restore an already approved cart discount without re-validating the cap."""
        self.cart_discount_type = type
        self.cart_discount_value = Decimal(str(value))

    def set_line_note(self, index: int, note: str | None):
        """Set or clear a note for a specific line item."""
        if 0 <= index < len(self.items):
            self.items[index]["note"] = (note or "").strip() or None

    @staticmethod
    def _require_discount_override_permission(user: Any) -> None:
        """Verify that a discount-cap override was authorized by an active permitted user."""
        from cbpos.core.constants.permissions import Permissions
        from cbpos.core.services.permission_service import PermissionService

        if user is None or not getattr(user, "is_active", False):
            raise ValueError("permission_denied")
        if not PermissionService.user_has_permission(user, Permissions.SALES_CHANGE_PRICE):
            raise ValueError("permission_denied")

    def _validate_discount_cap(
        self, discount_type: str, discount_value: Decimal, reference_amount: Decimal = None
    ) -> None:
        """Validate discount does not exceed the configured max_discount_percent.

        A FIXED discount is checked against the same cap by converting it to
        its equivalent percentage of reference_amount -- otherwise the cap
        only ever gated PERCENTAGE discounts, letting anyone with discount
        permission zero out a line via a large enough fixed amount.
        """
        try:
            from cbpos.core.services.config_service import ConfigService

            max_pct = Decimal(str(ConfigService.get("max_discount_percent") or 0))
        except Exception as e:
            logger.error("Could not read 'max_discount_percent' from config; failing closed. Error: %s", e)
            raise ValueError("Could not validate discount cap. Manager override required.") from e

        if max_pct <= 0:
            return  # No cap configured (0 = unlimited)

        val = Decimal(str(discount_value))
        if discount_type == "PERCENTAGE" and val > max_pct:
            raise ValueError(f"Discount cannot exceed {max_pct}%. Manager override required.")

        if discount_type == "FIXED":
            ref = Decimal(str(reference_amount)) if reference_amount is not None else Decimal("0")
            if ref <= 0:
                if val > 0:
                    raise ValueError(f"Discount cannot exceed {max_pct}%. Manager override required.")
                return
            effective_pct = (val / ref) * Decimal("100")
            if effective_pct > max_pct:
                raise ValueError(f"Discount cannot exceed {max_pct}%. Manager override required.")

    def _recalculate_line(self, item: dict[str, Any]):
        """Recalculate the total for a single line item."""
        # 1. Gross Line Total (rounded before discount subtraction so subtotal - discount == total)
        gross_line = round_money(item["qty"] * item["unit_price"])

        # 2. Line Discount (rounded before subtracting)
        discount_amount = Decimal("0.00")
        if item["discount_type"] == "PERCENTAGE":
            discount_amount = round_money(gross_line * (item["discount_value"] / Decimal("100")))
        elif item["discount_type"] == "FIXED":
            discount_amount = round_money(item["discount_value"])

        # Cap discount at gross line value (no negative totals)
        discount_amount = min(discount_amount, gross_line)

        # 3. Net Line Total
        net_line = round_money(gross_line - discount_amount)

        item["subtotal"] = gross_line
        item["total"] = net_line

    def _recalculate_all_prices(self):
        """Recalculate prices for all items in one batch query (e.g., when customer changes)."""
        non_manual_items = [item for item in self.items if not item["is_manual_price"]]
        if non_manual_items:
            batch_inputs = [(item["product"], item.get("batch_mrp")) for item in non_manual_items]
            pricing_results = PricingService.calculate_prices_batch(batch_inputs, self._customer)
            for item, pricing in zip(non_manual_items, pricing_results, strict=True):
                item["unit_price"] = pricing["final_price"]
                item["original_price"] = pricing["original_price"]
                item["applied_rule"] = pricing["applied_rule"]

        for item in self.items:
            self._recalculate_line(item)

    @staticmethod
    def _resolve_effective_flags(product: Any) -> dict[str, bool]:
        """Return effective exemption flags (vat_exempt, sscl_exempt) for product's category (#701, #797)."""
        from cbpos.core.database import Database
        from cbpos.core.services.category_service import CategoryService

        if product is None:
            return {"vat_exempt": False, "sscl_exempt": False}

        category_id = None
        state = sa_inspect(product, raiseerr=False)
        if state is None:
            category = getattr(product, "category", None)
            if category is not None:
                cat_id = getattr(category, "id", None)
                if isinstance(cat_id, int):
                    category_id = cat_id
                elif hasattr(category, "tax_exempt") and isinstance(category.tax_exempt, bool):
                    return {
                        "vat_exempt": bool(category.tax_exempt),
                        "sscl_exempt": bool(getattr(category, "sscl_exempt", False)),
                    }
            if category_id is None:
                p_cat_id = getattr(product, "category_id", None)
                if isinstance(p_cat_id, int):
                    category_id = p_cat_id
        else:
            category_id = state.dict.get("category_id")
            if category_id is None and "category" not in state.unloaded:
                cat = state.dict.get("category")
                if cat is not None:
                    category_id = getattr(cat, "id", None)
            if category_id is None and state.identity:
                with Database().get_session() as s:
                    category_id = s.scalar(select(Product.category_id).where(Product.id == state.identity[0]))

        if not isinstance(category_id, int):
            return {"vat_exempt": False, "sscl_exempt": False}

        return CategoryService.effective_flags(category_id)

    def get_totals(self, loyalty_points: int | None = None, has_customer: bool | None = None) -> dict[str, Any]:
        """Return the cart totals."""
        from cbpos.core.services.tax_service import TaxService

        # 1. Sum Net Lines
        subtotal = sum((item["total"] for item in self.items), Decimal("0.00"))

        # 2. Apply Cart Discount (rounded before subtraction so subtotal - discount == final_total)
        cart_discount_amt = Decimal("0.00")
        if self.cart_discount_type == "PERCENTAGE":
            cart_discount_amt = round_money(subtotal * (self.cart_discount_value / Decimal("100")))
        elif self.cart_discount_type == "FIXED":
            cart_discount_amt = round_money(self.cart_discount_value)

        # Cap discount
        cart_discount_amt = min(cart_discount_amt, subtotal)
        after_cart_discount = round_money(subtotal - cart_discount_amt)

        # 2b. Apply Loyalty Redemption Discount (ADR-0002)
        # Loyalty redemption only applies when a customer is attached
        customer_present = (self._customer is not None) if has_customer is None else has_customer
        points_to_redeem = self.loyalty_points_redeemed if loyalty_points is None else max(0, int(loyalty_points or 0))
        loyalty_discount_amt = Decimal("0.00")
        if customer_present and points_to_redeem > 0:
            from cbpos.core.services.loyalty_service import LoyaltyService

            redeem_val = round_money(LoyaltyService.calculate_redeem_value(points_to_redeem))
            loyalty_discount_amt = min(redeem_val, after_cart_discount)
        else:
            points_to_redeem = 0

        final_total = round_money(after_cart_discount - loyalty_discount_amt)

        # 3. Build tax lines with per-line exemptions and distributed discounts (#797, #831)
        from cbpos.core.services.tax_service import TaxLine

        tax_exemptions_enabled = bool(ConfigService.get("item_tax_exemptions"))
        total_discount_amt = cart_discount_amt + loyalty_discount_amt
        raw_amounts = [item["total"] for item in self.items]
        line_discounted_amounts = TaxService.distribute_bill_discount(raw_amounts, total_discount_amt)

        tax_lines = [
            TaxLine(
                amount=amt,
                vat_exempt=bool(item.get("vat_exempt", item.get("tax_exempt", False)))
                if tax_exemptions_enabled
                else False,
                sscl_exempt=bool(item.get("sscl_exempt", False)) if tax_exemptions_enabled else False,
            )
            for item, amt in zip(self.items, line_discounted_amounts, strict=True)
        ]

        # Calculate tax breakdown from the final (post-discount) amount
        tax_info = TaxService.calculate_taxes(
            total_mrp=round_money(final_total),
            lines=tax_lines,
        )

        vat = tax_info.get("vat", Decimal("0.00"))
        sscl = tax_info.get("sscl", Decimal("0.00"))

        return {
            "subtotal": round_money(subtotal),
            "cart_discount": round_money(cart_discount_amt),
            "cart_discount_type": self.cart_discount_type,
            "cart_discount_value": self.cart_discount_value,
            "loyalty_discount": round_money(loyalty_discount_amt),
            "loyalty_points_redeemed": points_to_redeem,
            "final_total": round_money(final_total),
            "taxable_amount": tax_info.get("taxable_amount", Decimal("0.00")),
            "tax_vat": vat,
            "tax_sscl": sscl,
            "tax": vat + sscl,
            "net_revenue": tax_info.get("net", Decimal("0.00")),
            "exempt_amount": tax_info.get("exempt_amount", Decimal("0.00")),
            "sscl_base": tax_info.get("sscl_base", Decimal("0.00")),
            "count": len(self.items),
            "item_count": sum(item["qty"] for item in self.items),
        }

    def snapshot_for_checkout(self) -> "CartService":
        """Build a detached CartService snapshot for off-UI-thread checkout (#1058)."""
        snapshot = CartService()
        snapshot.cart_discount_type = self.cart_discount_type
        snapshot.cart_discount_value = self.cart_discount_value
        snapshot.loyalty_points_redeemed = self.loyalty_points_redeemed

        snapshot.customer_sync_uid = self.customer_sync_uid
        if self._customer is not None:
            snapshot._customer = types.SimpleNamespace(
                id=getattr(self._customer, "id", None),
                sync_uid=self.customer_sync_uid,
                name=getattr(self._customer, "name", ""),
                price_list_id=getattr(self._customer, "price_list_id", None),
                customer_type=getattr(self._customer, "customer_type", None),
            )

        for item in self.items:
            prod = item["product"]
            detached_prod = types.SimpleNamespace(
                id=getattr(prod, "id", None),
                name_en=getattr(prod, "name_en", ""),
                name_si=getattr(prod, "name_si", ""),
                name_ta=getattr(prod, "name_ta", ""),
                barcode=getattr(prod, "barcode", ""),
                cost=getattr(prod, "cost", None),
                price=getattr(prod, "price", Decimal("0.00")),
                stock_qty=getattr(prod, "stock_qty", Decimal("0.000")),
                tracks_batches=bool(getattr(prod, "tracks_batches", False))
                if not callable(getattr(prod, "tracks_batches", None))
                else False,
                serial_mode=getattr(prod, "serial_mode", "OFF"),
                is_service=bool(getattr(prod, "is_service", False)),
                is_warranty_plan=bool(getattr(prod, "is_warranty_plan", False)),
                category_id=getattr(prod, "category_id", None),
                vat_exempt=bool(getattr(prod, "vat_exempt", False)),
                sscl_exempt=bool(getattr(prod, "sscl_exempt", False)),
            )
            copied_item = dict(item)
            copied_item["product"] = detached_prod
            copied_item["serials"] = list(item.get("serials", []))
            snapshot.items.append(copied_item)

        return snapshot
