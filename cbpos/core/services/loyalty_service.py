"""
LoyaltyService: domain rules for earning, reversing, and tracking loyalty points.
"""

import json
import logging
from decimal import Decimal
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from cbpos.core.database import Database
from cbpos.core.models import AuditLog, Customer, LoyaltyLedgerEntry, Sale
from cbpos.core.services.config_service import ConfigService
from cbpos.core.utils.money import round_money

logger = logging.getLogger(__name__)


class LoyaltyService:
    """Service managing loyalty points earning, ledger recording, and reversals."""

    @staticmethod
    def calculate_points_earned(final_bill: Decimal, ratio: int | None = None) -> int:
        """Calculate whole loyalty points earned on a final bill amount.

        Points = floor(final_bill / ratio), earned only when loyalty is enabled.

        Args:
            final_bill: Final bill amount after all discounts and redemptions.
            ratio: Rupees spent per point earned (defaults to loyalty_points_ratio setting).

        Returns:
            Whole number of points earned (0 if disabled or amount is insufficient).
        """
        if not ConfigService.get("enable_loyalty"):
            return 0

        effective_ratio = int(ConfigService.get("loyalty_points_ratio") or 100) if ratio is None else int(ratio)
        if effective_ratio <= 0:
            return 0

        bill = Decimal(str(final_bill or 0))
        if bill <= Decimal("0"):
            return 0

        return int(bill // effective_ratio)

    @staticmethod
    def calculate_redeem_value(points: int, point_value: Decimal | None = None) -> Decimal:
        """Calculate the rupee value of a given number of redeemed loyalty points.

        Args:
            points: Number of loyalty points being redeemed.
            point_value: Optional rupee value per point (defaults to loyalty_point_value setting or 1.00).

        Returns:
            Decimal rupee value.
        """
        if points <= 0:
            return Decimal("0.00")
        if point_value is None:
            val_cfg = ConfigService.get("loyalty_point_value")
            point_val = Decimal(str(val_cfg or "1.00"))
        else:
            point_val = Decimal(str(point_value))
        return round_money(Decimal(points) * point_val)

    @staticmethod
    def min_redeem_points() -> int:
        """Return the minimum number of loyalty points required to redeem."""
        val = ConfigService.get("loyalty_min_redeem_points")
        if val is None:
            val = ConfigService.get("loyalty_minimum_redeem")
        try:
            return int(float(val or 0))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def can_redeem_points(
        customer: Customer | int | None,
        points: int,
        bill_total: Decimal,
        session: Session | None = None,
    ) -> tuple[bool, str]:
        """Validate whether a customer can redeem points against a bill.

        Args:
            customer: Customer instance or customer_id, or None.
            points: Whole number of points to redeem.
            bill_total: Current bill total before loyalty redemption.
            session: Optional DB session to load customer if customer is an ID.

        Returns:
            tuple[bool, str]: (True, "") if eligible, or (False, reason_code) if not.
            Reason codes: "loyalty_disabled", "no_customer", "customer_not_found",
            "invalid_points", "insufficient_points", "below_minimum", "exceeds_bill".
        """
        if not ConfigService.get("enable_loyalty"):
            return False, "loyalty_disabled"

        if not isinstance(points, int) or points <= 0:
            return False, "invalid_points"

        if customer is None:
            return False, "no_customer"

        cust_obj = None
        if isinstance(customer, Customer):
            cust_obj = customer
        elif isinstance(customer, int):
            if session:
                cust_obj = session.get(Customer, customer)
            else:
                with Database().get_session() as sess:
                    cust_obj = sess.get(Customer, customer)
            if not cust_obj:
                return False, "customer_not_found"

        available_points = cust_obj.loyalty_points or 0
        if points > available_points:
            return False, "insufficient_points"

        min_redeem = LoyaltyService.min_redeem_points()
        if min_redeem > 0 and points < min_redeem:
            return False, "below_minimum"

        redeem_value = LoyaltyService.calculate_redeem_value(points)
        bill = Decimal(str(bill_total or 0))
        if redeem_value > bill:
            return False, "exceeds_bill"

        return True, ""

    @staticmethod
    def validate_redemption(
        arg1: Any,
        arg2: Any = None,
        bill_total: Decimal = Decimal("999999.00"),
        session: Session | None = None,
    ) -> None:
        """Validate loyalty redemption; raises ValueError if not eligible.

        Accepts either:
            validate_redemption(points: int)
            validate_redemption(customer, points: int, bill_total: Decimal = ...)
        """
        if isinstance(arg1, int) and (arg2 is None or isinstance(arg2, Customer)):
            points = arg1
            customer = arg2
        else:
            customer = arg1
            points = int(arg2 or 0)

        min_redeem = LoyaltyService.min_redeem_points()
        if min_redeem > 0 and points < min_redeem:
            raise ValueError("Loyalty redemption failed: below_minimum")

        can_redeem, reason = LoyaltyService.can_redeem_points(customer, points, bill_total, session=session)
        if not can_redeem:
            raise ValueError(f"Loyalty redemption failed: {reason}")

    @staticmethod
    def record_sale_points(session: Session, sale: Sale) -> LoyaltyLedgerEntry | None:
        """Award points on a completed sale within the caller's session/transaction.

        Args:
            session: Active SQLAlchemy session.
            sale: The completed sale document.

        Returns:
            The created LoyaltyLedgerEntry or None if no points were earned.
        """
        if not sale.customer_id:
            return None

        if not ConfigService.get("enable_loyalty"):
            return None

        final_bill = Decimal(str(sale.total_amount or 0))
        points = LoyaltyService.calculate_points_earned(final_bill)

        customer = session.get(Customer, sale.customer_id, with_for_update=True)
        if not customer:
            logger.warning("record_sale_points: Customer %d not found", sale.customer_id)
            return None

        sale.loyalty_points_earned = points

        if points > 0:
            customer.loyalty_points = (customer.loyalty_points or 0) + points

            entry = LoyaltyLedgerEntry(
                customer_id=customer.id,
                entry_type="EARN",
                points=points,
                balance_after=customer.loyalty_points,
                reference_id=sale.id,
                note=f"Earned on sale {sale.document_number}",
            )
            session.add(entry)
            sale.loyalty_points_balance = customer.loyalty_points
            return entry
        else:
            sale.loyalty_points_balance = customer.loyalty_points or 0
            return None

    @staticmethod
    def get_sale_loyalty_figures(sale: Sale) -> dict[str, int] | None:
        """Return {'earned': int, 'redeemed': int, 'balance': int} for a sale.

        Returns None if no customer was attached or loyalty was disabled.
        """
        if not getattr(sale, "customer_id", None) and not getattr(sale, "customer", None):
            return None

        # 1. Sale has its own recorded balance snapshot
        if getattr(sale, "loyalty_points_balance", None) is not None:
            return {
                "earned": getattr(sale, "loyalty_points_earned", 0) or 0,
                "redeemed": getattr(sale, "loyalty_points_redeemed", 0) or 0,
                "balance": sale.loyalty_points_balance,
            }

        # 2. Attached customer has loyalty_points loaded (fallback for detached/legacy sales)
        customer = getattr(sale, "customer", None)
        if customer is not None and hasattr(customer, "loyalty_points"):
            try:
                return {
                    "earned": getattr(sale, "loyalty_points_earned", 0) or 0,
                    "redeemed": getattr(sale, "loyalty_points_redeemed", 0) or 0,
                    "balance": customer.loyalty_points or 0,
                }
            except Exception:
                pass

        return None

    @staticmethod
    def reverse_sale_points(
        session: Session, sale: Sale, reason: str = "VOID", points: int | None = None
    ) -> LoyaltyLedgerEntry | None:
        """Reverse points earned on a sale within the caller's session/transaction.

        Capped at the points the sale originally earned. Never reverses twice, and
        never leaves the customer's balance below zero silently (clamps to 0 and logs warning).

        Args:
            session: Active SQLAlchemy session.
            sale: The sale being voided or refunded.
            reason: "VOID" or "REFUND".
            points: Optional explicit number of points to reverse (for partial refunds #812).

        Returns:
            The created LoyaltyLedgerEntry or None if no points were reversed.
        """
        if not sale.customer_id:
            return None

        session.flush()

        if points is not None:
            points_to_reverse = max(0, int(points))
        else:
            earned = (
                session.query(func.coalesce(func.sum(LoyaltyLedgerEntry.points), 0))
                .filter(
                    LoyaltyLedgerEntry.customer_id == sale.customer_id,
                    LoyaltyLedgerEntry.reference_id == sale.id,
                    LoyaltyLedgerEntry.entry_type == "EARN",
                )
                .scalar()
            )

            already_reversed = -(
                session.query(func.coalesce(func.sum(LoyaltyLedgerEntry.points), 0))
                .filter(
                    LoyaltyLedgerEntry.customer_id == sale.customer_id,
                    LoyaltyLedgerEntry.reference_id == sale.id,
                    LoyaltyLedgerEntry.entry_type == "REVERSAL",
                    LoyaltyLedgerEntry.points < 0,
                )
                .scalar()
            )

            points_to_reverse = max(0, int(earned) - int(already_reversed))
        if points_to_reverse <= 0:
            return None

        customer = session.get(Customer, sale.customer_id, with_for_update=True)
        if not customer:
            logger.warning("reverse_sale_points: Customer %d not found", sale.customer_id)
            return None

        current_points = customer.loyalty_points or 0
        removed = min(points_to_reverse, current_points)

        if points_to_reverse > current_points:
            logger.warning(
                "Loyalty reversal: customer %d points would drop below zero (%d - %d = %d); removed %d",
                customer.id,
                current_points,
                points_to_reverse,
                current_points - points_to_reverse,
                removed,
            )
            note = f"{reason.title()} of {sale.document_number} (requested {points_to_reverse}, removed {removed}; {points_to_reverse - removed} already spent)"
        else:
            note = f"{reason.title()} of {sale.document_number}"

        customer.loyalty_points = current_points - removed

        entry = LoyaltyLedgerEntry(
            customer_id=customer.id,
            entry_type="REVERSAL",
            points=-removed,
            balance_after=customer.loyalty_points,
            reference_id=sale.id,
            note=note,
        )
        session.add(entry)
        return entry

    @staticmethod
    def record_redemption(session: Session, sale: Sale, points: int) -> LoyaltyLedgerEntry | None:
        """Record loyalty points redemption against a sale within the caller's transaction.

        Args:
            session: Active SQLAlchemy session.
            sale: The sale on which points are redeemed.
            points: Number of points being redeemed.

        Returns:
            The created LoyaltyLedgerEntry or None if points <= 0 or customer not found.

        Raises:
            ValueError: If customer balance is insufficient.
        """
        if points <= 0 or not sale.customer_id:
            return None

        customer = session.get(Customer, sale.customer_id, with_for_update=True)
        if not customer:
            logger.warning("record_redemption: Customer %d not found", sale.customer_id)
            return None

        current_points = customer.loyalty_points or 0
        if points > current_points:
            raise ValueError("insufficient_points")

        customer.loyalty_points = current_points - points

        entry = LoyaltyLedgerEntry(
            customer_id=customer.id,
            entry_type="REDEEM",
            points=-points,
            balance_after=customer.loyalty_points,
            reference_id=sale.id,
            note=f"Redeemed on sale {sale.document_number}",
        )
        session.add(entry)
        return entry

    @staticmethod
    def return_redeemed_points(
        session: Session, sale: Sale, reason: str = "VOID", points: int | None = None
    ) -> LoyaltyLedgerEntry | None:
        """Return redeemed points back to the customer upon void or refund.

        Capped at the points redeemed on the sale, and ensures points are returned
        at most once per sale.

        Args:
            session: Active SQLAlchemy session.
            sale: The sale being voided or refunded.
            reason: "VOID" or "REFUND".
            points: Optional explicit number of points to return (for partial refunds #812).

        Returns:
            The created LoyaltyLedgerEntry or None if no points returned.
        """
        if not sale.customer_id or not sale.loyalty_points_redeemed or sale.loyalty_points_redeemed <= 0:
            return None

        session.flush()

        if points is not None:
            points_to_return = max(0, int(points))
        else:
            redeemed = int(sale.loyalty_points_redeemed)

            already_returned = (
                session.query(func.coalesce(func.sum(LoyaltyLedgerEntry.points), 0))
                .filter(
                    LoyaltyLedgerEntry.customer_id == sale.customer_id,
                    LoyaltyLedgerEntry.reference_id == sale.id,
                    LoyaltyLedgerEntry.entry_type == "REVERSAL",
                    LoyaltyLedgerEntry.points > 0,
                )
                .scalar()
            )

            points_to_return = max(0, redeemed - int(already_returned))
        if points_to_return <= 0:
            return None

        customer = session.get(Customer, sale.customer_id, with_for_update=True)
        if not customer:
            logger.warning("return_redeemed_points: Customer %d not found", sale.customer_id)
            return None

        customer.loyalty_points = (customer.loyalty_points or 0) + points_to_return

        entry = LoyaltyLedgerEntry(
            customer_id=customer.id,
            entry_type="REVERSAL",
            points=points_to_return,
            balance_after=customer.loyalty_points,
            reference_id=sale.id,
            note=f"{reason.title()} redemption return for {sale.document_number}",
        )
        session.add(entry)
        return entry

    @staticmethod
    def adjust_points(
        customer_id: int,
        points_delta: int | None = None,
        reason: str = "",
        user_id: int = None,
        session: Session | None = None,
        *,
        expected_points: int | None = None,
        target_points: int | None = None,
    ) -> LoyaltyLedgerEntry:
        """Manually adjust a customer's loyalty points balance with an audited reason.

        Args:
            customer_id: ID of the customer.
            points_delta: Positive (add) or negative (remove) points change (ignored
                when ``target_points`` is supplied).
            reason: Required explanation for the manual adjustment.
            user_id: ID of the user performing the adjustment.
            session: Optional existing SQLAlchemy session. If None, manages its own transaction.
            expected_points: Optional balance originally reviewed; raises ValueError if
                the locked row changed before saving.
            target_points: Optional target balance (``>= 0``) to set against the locked row.

        Returns:
            The created LoyaltyLedgerEntry.

        Raises:
            ValueError: If reason is missing, delta is zero/invalid, balance changed
                concurrently, or balance drops below zero.
        """
        if not reason or not reason.strip():
            raise ValueError("Adjustment reason is required.")

        if target_points is not None:
            if not isinstance(target_points, int) or isinstance(target_points, bool) or target_points < 0:
                raise ValueError("Target points must be a non-negative integer.")
        elif not isinstance(points_delta, int) or isinstance(points_delta, bool) or points_delta == 0:
            raise ValueError("Points adjustment must be a non-zero integer.")

        def _do_adjust(sess: Session) -> LoyaltyLedgerEntry:
            customer = sess.get(Customer, customer_id, with_for_update=True)
            if not customer:
                raise ValueError(f"Customer {customer_id} not found.")

            old_points = customer.loyalty_points or 0
            if expected_points is not None and old_points != expected_points:
                raise ValueError(
                    f"Loyalty points balance changed before saving (expected {expected_points}, current {old_points})."
                )

            if target_points is not None:
                effective_delta = target_points - old_points
                if effective_delta == 0:
                    raise ValueError("Points adjustment must be a non-zero integer.")
                new_points = target_points
            else:
                effective_delta = points_delta
                new_points = old_points + effective_delta
                if new_points < 0:
                    raise ValueError("Points adjustment cannot take customer balance below zero.")

            customer.loyalty_points = new_points

            entry = LoyaltyLedgerEntry(
                customer_id=customer.id,
                entry_type="ADJUSTMENT",
                points=effective_delta,
                balance_after=new_points,
                reference_id=None,
                note=reason.strip(),
                synced=False,
            )
            sess.add(entry)

            effective_user_id = user_id
            if effective_user_id is None:
                from cbpos.core.services.auth_service import AuthService

                current_user = AuthService.get_current_user()
                if current_user:
                    effective_user_id = current_user.id

            if effective_user_id is not None:
                audit_details = json.dumps(
                    {
                        "customer": customer.name,
                        "old": old_points,
                        "new": new_points,
                        "points_delta": effective_delta,
                        "reason": reason.strip(),
                    }
                )
                audit = AuditLog(
                    user_id=effective_user_id,
                    action="LOYALTY_ADJUSTMENT",
                    event_type="LOYALTY",
                    details=audit_details,
                )
                sess.add(audit)
            return entry

        if session is not None:
            return _do_adjust(session)

        with Database().get_session() as sess:
            entry = _do_adjust(sess)
            sess.commit()
            return entry

    @staticmethod
    def get_points_history(customer_id: int) -> list[LoyaltyLedgerEntry]:
        """Fetch all loyalty ledger entries for a customer in reverse chronological order.

        Args:
            customer_id: ID of the customer.

        Returns:
            List of LoyaltyLedgerEntry ordered by timestamp descending, id descending.
        """
        with Database().get_session() as session:
            return (
                session.query(LoyaltyLedgerEntry)
                .filter_by(customer_id=customer_id)
                .order_by(LoyaltyLedgerEntry.timestamp.desc(), LoyaltyLedgerEntry.id.desc())
                .all()
            )

    @staticmethod
    def backfill_missing_loyalty_entries(session: Session | None = None) -> int:
        """Find any customer with loyalty_points > 0 and no loyalty ledger entries, and insert an OPENING entry.

        Runs idempotently on startup or migration. Returns the count of backfilled entries.
        """

        def _do_backfill(sess: Session) -> int:
            from datetime import datetime, timedelta

            customers_with_points = sess.query(Customer).filter(Customer.loyalty_points > 0).all()
            count = 0
            default_timestamp = datetime.now() - timedelta(days=30)
            for cust in customers_with_points:
                existing_count = (
                    sess.query(LoyaltyLedgerEntry).filter(LoyaltyLedgerEntry.customer_id == cust.id).count()
                )
                if existing_count == 0:
                    entry = LoyaltyLedgerEntry(
                        customer_id=cust.id,
                        entry_type="OPENING",
                        points=cust.loyalty_points,
                        balance_after=cust.loyalty_points,
                        note="Opening Points",
                        timestamp=cust.last_modified or default_timestamp,
                    )
                    sess.add(entry)
                    count += 1
            if count > 0:
                sess.flush()
                logger.info("Backfilled %d missing customer opening loyalty entries.", count)
            return count

        if session is not None:
            return _do_backfill(session)

        with Database().get_session() as sess:
            res = _do_backfill(sess)
            sess.commit()
            return res
