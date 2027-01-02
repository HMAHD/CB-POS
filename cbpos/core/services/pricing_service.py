"""Checkout pricing calculation service.

Evaluates base product retail prices against active customer price lists and
promotions (with date ranges, daily recurring time windows, and weekday rules),
supporting both best-price evaluation and price-list stacking modes (#636).
"""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import or_

from cbpos.core.database import Database
from cbpos.core.models import Customer, PriceList, PriceListItem, Product, Promotion
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.price_list_service import live_price_list_condition
from cbpos.core.utils.money import round_money


class PricingService:
    """Calculates checkout selling prices considering price lists and promotions.

    Evaluates customer-specific price lists, date-bound promotions, daily recurring
    time windows (including overnight windows), and category scopes. Supports both
    best-price (cheapest) selection and stacking based on store configuration.
    """

    @staticmethod
    def _evaluate_price(
        product: Product,
        *,
        now: datetime,
        batch_mrp: Decimal | None,
        stack_enabled: bool,
        price_list_entry: tuple[Decimal, str] | None,
        promotions: Sequence[Promotion],
    ) -> dict[str, Any]:
        """Pure in-memory evaluation shared by single and batched pricing calls."""
        original_price = batch_mrp if batch_mrp is not None else product.price
        final_price = original_price
        default_rule = "Standard Price" if batch_mrp is None else f"Batch MRP ({batch_mrp})"
        applied_rule = default_rule

        price_list_price: Decimal | None = None
        price_list_name: str | None = None
        if price_list_entry is not None:
            price_list_price, price_list_name = price_list_entry

        current_day = str(now.weekday())  # 0=Mon, 6=Sun
        current_time = now.time()

        # Determine base price for promotions
        promo_base_price = price_list_price if (stack_enabled and price_list_price is not None) else original_price

        best_promo_price: Decimal | None = None
        best_promo_name: str | None = None
        product_category_id = getattr(product, "category_id", None)

        for promo in promotions:
            # A category-scoped promotion only applies to products in that category
            if promo.category_id is not None and promo.category_id != product_category_id:
                continue

            # Check days of week if specified
            if promo.days_of_week and current_day not in promo.days_of_week:
                continue

            # Check daily time window if specified
            if promo.daily_start is not None and promo.daily_end is not None:
                if promo.daily_start <= promo.daily_end:
                    # Standard intra-day window (e.g. 14:00 - 18:00)
                    if not (promo.daily_start <= current_time <= promo.daily_end):
                        continue
                else:
                    # Overnight window (e.g. 22:00 - 04:00)
                    if not (current_time >= promo.daily_start or current_time <= promo.daily_end):
                        continue

            # Calculate potential new price
            temp_price = promo_base_price
            if promo.type == "PERCENTAGE":
                discount = (promo_base_price * promo.value) / Decimal("100")
                temp_price = round_money(promo_base_price - discount)
            elif promo.type == "FIXED_AMOUNT":
                temp_price = round_money(promo_base_price - Decimal(str(promo.value)))

            # Ensure we don't go negative
            if temp_price < 0:
                temp_price = Decimal("0.00")

            # Apply if better than current best promo price
            if best_promo_price is None or temp_price < best_promo_price:
                best_promo_price = temp_price
                best_promo_name = promo.name

        # Combine Price List and Promotion according to mode
        if stack_enabled:
            if price_list_price is not None and best_promo_price is not None:
                final_price = best_promo_price
                applied_rule = f"Price List: {price_list_name} + Promo: {best_promo_name}"
            elif price_list_price is not None:
                final_price = price_list_price
                applied_rule = f"Price List: {price_list_name}"
            elif best_promo_price is not None:
                final_price = best_promo_price
                applied_rule = f"Promo: {best_promo_name}"
            else:
                final_price = original_price
                applied_rule = default_rule
        else:
            # Best-of (cheapest) mode:
            candidates: list[tuple[Decimal, str]] = []
            if price_list_price is not None:
                candidates.append((price_list_price, f"Price List: {price_list_name}"))
            if best_promo_price is not None and best_promo_price < original_price:
                candidates.append((best_promo_price, f"Promo: {best_promo_name}"))
            candidates.append((original_price, default_rule))

            candidates.sort(key=lambda c: c[0])
            final_price, applied_rule = candidates[0]

        return {
            "final_price": round_money(final_price),
            "original_price": round_money(original_price),
            "applied_rule": applied_rule,
        }

    @staticmethod
    def calculate_price(
        product: Product,
        customer: Customer | None = None,
        now: datetime | None = None,
        batch_mrp: Decimal | None = None,
    ) -> dict[str, Any]:
        """Calculate the final selling price for a product.

        Evaluates active price lists for the customer, compares against active
        promotions matching the current time and category scope, and applies either
        stacking or best-price rules according to `promotion_stack_with_price_lists`.

        Args:
            product: The product entity being purchased.
            customer: Optional customer entity with an associated price list.
            now: Point in time for evaluating date ranges and daily windows (defaults to datetime.now()).
            batch_mrp: Optional per-batch MRP override establishing line base price (#926).

        Returns:
            dict[str, Any]: Dictionary containing:
                - `final_price` (Decimal): The calculated selling price (never below 0.00).
                - `original_price` (Decimal): The base product retail price.
                - `applied_rule` (str): Descriptive label of the rule(s) applied (e.g. "Standard Price",
                  "Price List: Wholesale", "Promo: Happy Hour", or combined stacking label).
        """
        if now is None:
            now = datetime.now()

        stack_enabled = bool(ConfigService.get("promotion_stack_with_price_lists"))

        db = Database()
        with db.get_session() as session:
            # 1. Check Price List (project price + name in one query — avoids lazy parent load)
            price_list_entry: tuple[Decimal, str] | None = None
            if customer and customer.price_list_id:
                row = (
                    session.query(PriceListItem.price, PriceList.name)
                    .join(PriceListItem.price_list)
                    .filter(
                        PriceListItem.product_id == product.id,
                        PriceListItem.price_list_id == customer.price_list_id,
                        live_price_list_condition(now),
                    )
                    .first()
                )
                if row is not None:
                    price_list_entry = (row[0], row[1])

            # 2. Check Promotions (filter global or matching category in SQL before loading)
            product_category_id = getattr(product, "category_id", None)
            category_filter = (
                Promotion.category_id.is_(None)
                if product_category_id is None
                else or_(Promotion.category_id.is_(None), Promotion.category_id == product_category_id)
            )
            promotions = (
                session.query(Promotion)
                .filter(
                    Promotion.is_active.is_(True),
                    Promotion.start_time <= now,
                    Promotion.end_time >= now,
                    category_filter,
                )
                .all()
            )

            return PricingService._evaluate_price(
                product,
                now=now,
                batch_mrp=batch_mrp,
                stack_enabled=stack_enabled,
                price_list_entry=price_list_entry,
                promotions=promotions,
            )

    @staticmethod
    def calculate_prices_batch(
        items: Sequence[tuple[Product, Decimal | None]],
        customer: Customer | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Calculate selling prices for multiple (product, batch_mrp) items in one DB session.

        Issues at most one price-list query and one promotion query regardless of cart size.
        """
        if not items:
            return []
        if now is None:
            now = datetime.now()

        stack_enabled = bool(ConfigService.get("promotion_stack_with_price_lists"))
        product_ids = {getattr(product, "id", None) for product, _ in items if getattr(product, "id", None) is not None}
        category_ids = {
            getattr(product, "category_id", None)
            for product, _ in items
            if getattr(product, "category_id", None) is not None
        }

        db = Database()
        with db.get_session() as session:
            price_list_map: dict[int, tuple[Decimal, str]] = {}
            if customer and customer.price_list_id and product_ids:
                rows = (
                    session.query(PriceListItem.product_id, PriceListItem.price, PriceList.name)
                    .join(PriceListItem.price_list)
                    .filter(
                        PriceListItem.product_id.in_(product_ids),
                        PriceListItem.price_list_id == customer.price_list_id,
                        live_price_list_condition(now),
                    )
                    .all()
                )
                price_list_map = {pid: (price, name) for pid, price, name in rows}

            category_filter = (
                Promotion.category_id.is_(None)
                if not category_ids
                else or_(Promotion.category_id.is_(None), Promotion.category_id.in_(category_ids))
            )
            promotions = (
                session.query(Promotion)
                .filter(
                    Promotion.is_active.is_(True),
                    Promotion.start_time <= now,
                    Promotion.end_time >= now,
                    category_filter,
                )
                .all()
            )

            return [
                PricingService._evaluate_price(
                    product,
                    now=now,
                    batch_mrp=batch_mrp,
                    stack_enabled=stack_enabled,
                    price_list_entry=price_list_map.get(getattr(product, "id", None)),
                    promotions=promotions,
                )
                for product, batch_mrp in items
            ]
