"""Promotion management service.

Handles lifecycle, scheduling, rule validation, overlap detection, and audit logging
for time-boxed discounts (percentage and fixed-amount promotions) across products and
categories (#634, #636, #642).
"""

from datetime import datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from cbpos.core.constants.audit import PRICING_EVENT
from cbpos.core.database import Database
from cbpos.core.models import Category, Product, Promotion
from cbpos.core.services.logging_service import LoggingService, diff_changes, snapshot_changes
from cbpos.core.utils.terminal_guard import require_catalog_writable
from cbpos.i18n import _t

# Types pricing_service.calculate_price() actually applies. BOGO has no branch
# there, so it can't be created (#635); legacy BOGO rows stay editable.
SUPPORTED_TYPES = ("PERCENTAGE", "FIXED_AMOUNT")


def _daily_intervals(s: time, e: time) -> list[tuple[time, time]]:
    """Split a daily time window into 1 or 2 intra-day intervals."""
    if s <= e:
        return [(s, e)]
    return [(s, time.max), (time.min, e)]


def _daily_windows_overlap(s1: time, e1: time, s2: time, e2: time) -> bool:
    """True if two daily windows intersect for at least 1 minute."""
    for a_start, a_end in _daily_intervals(s1, e1):
        for b_start, b_end in _daily_intervals(s2, e2):
            if a_start < b_end and b_start < a_end:
                return True
    return False


def _matches_daily_window(current_time: time, daily_start: time | None, daily_end: time | None) -> bool:
    """True when ``current_time`` falls inside an optional intra-day or overnight daily window."""
    if daily_start is None or daily_end is None:
        return True
    if daily_start <= daily_end:
        return daily_start <= current_time <= daily_end
    return current_time >= daily_start or current_time <= daily_end


def _parse_days(days_of_week: str | None) -> set[int] | None:
    """Parse comma-separated weekday indices (0=Mon..6=Sun), or None for all days."""
    if not days_of_week:
        return None
    result: set[int] = set()
    for part in days_of_week.split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


def is_promotion_applicable(promotion: Promotion, now: datetime) -> bool:
    """Shared schedule evaluation: true only when enabled, supported, and applicable at ``now``."""
    if not promotion.is_active:
        return False
    if promotion.type not in SUPPORTED_TYPES:
        return False
    if now < promotion.start_time or now >= promotion.end_time:
        return False
    days = _parse_days(promotion.days_of_week)
    if days is not None and now.weekday() not in days:
        return False
    return _matches_daily_window(now.time(), promotion.daily_start, promotion.daily_end)


def _has_overlapping_occurrence(
    start: datetime,
    end: datetime,
    days1: str | None,
    days2: str | None,
    ds1: time | None,
    de1: time | None,
    ds2: time | None,
    de2: time | None,
) -> bool:
    """True if there is at least one calendar moment inside [start, end) matching both schedules."""
    if end <= start:
        return False
    set1 = _parse_days(days1)
    set2 = _parse_days(days2)
    common_days = (
        set(range(7))
        if (set1 is None and set2 is None)
        else (set1 if set2 is None else (set2 if set1 is None else (set1 & set2)))
    )
    if not common_days:
        return False
    if ds1 is not None and de1 is not None and ds2 is not None and de2 is not None:
        if not _daily_windows_overlap(ds1, de1, ds2, de2):
            return False

    # Build intersected intra-day intervals for a generic day matching both rules
    iv1 = _daily_intervals(ds1, de1) if (ds1 is not None and de1 is not None) else [(time.min, time.max)]
    iv2 = _daily_intervals(ds2, de2) if (ds2 is not None and de2 is not None) else [(time.min, time.max)]
    common_intervals: list[tuple[time, time]] = []
    for a_s, a_e in iv1:
        for b_s, b_e in iv2:
            lo = max(a_s, b_s)
            hi = min(a_e, b_e)
            if lo < hi:
                common_intervals.append((lo, hi))
    if not common_intervals:
        return False

    # Check up to 8 consecutive days starting at start.date(); weekly patterns repeat after 7 days.
    first_day = start.date()
    last_day = (end - timedelta(microseconds=1)).date()
    max_days = min(8, (last_day - first_day).days + 1)
    for offset in range(max_days):
        day = first_day + timedelta(days=offset)
        if day.weekday() not in common_days:
            continue
        for lo, hi in common_intervals:
            occ_start = datetime.combine(day, lo)
            occ_end = datetime.combine(day, hi)
            if max(occ_start, start) < min(occ_end, end):
                return True
    return False


def _days_overlap(days1: str | None, days2: str | None) -> bool:
    """True if two days-of-week specifications have at least one common active day."""
    if not days1 or not days2:
        return True
    set1 = set(days1.split(","))
    set2 = set(days2.split(","))
    return bool(set1 & set2)


def _categories_overlap(cat1: int | None, cat2: int | None) -> bool:
    """True if scopes overlap (store-wide overlaps everything, or categories match)."""
    if cat1 is None or cat2 is None:
        return True
    return cat1 == cat2


def _promotion_fields(session: Session, promotion: Promotion) -> dict:
    """The audited fields of a promotion; the category is kept by name so the log stays readable."""
    category = session.get(Category, promotion.category_id) if promotion.category_id is not None else None
    return {
        "name": promotion.name,
        "type": promotion.type,
        "value": promotion.value,
        "start_time": promotion.start_time,
        "end_time": promotion.end_time,
        "days_of_week": promotion.days_of_week,
        "daily_start": promotion.daily_start,
        "daily_end": promotion.daily_end,
        "category": category.name if category else None,
        "is_active": promotion.is_active,
    }


class PromotionService:
    """Manages time-boxed promotions (e.g. happy-hour or category discounts).

    Every create, update, on/off switch and delete is written to the Activity Log in the same
    transaction (#642).
    """

    def __init__(self):
        """Bind this service instance to the database singleton."""
        self.db = Database()

    @staticmethod
    def _validate_time_range(start_time: datetime, end_time: datetime) -> None:
        if end_time <= start_time:
            raise ValueError("End time must be after the start time.")

    @staticmethod
    def _check_rules(
        session: Session,
        type: str,
        value: Decimal,
        days_of_week: str | None,
        category_id: int | None,
        daily_start: time | None = None,
        daily_end: time | None = None,
    ) -> None:
        """Reject values/schedules that would give goods away at checkout (#634).

        Args:
            session: Open session used to look up the top price in scope.
            type: Promotion type.
            value: Percentage or fixed amount.
            days_of_week: Comma-separated weekday indices, or None for every day.
            category_id: Category scope, or None for store-wide.
            daily_start: Optional daily window start time.
            daily_end: Optional daily window end time.

        Raises:
            ValueError: With a translated message describing the broken rule.
        """
        if type == "PERCENTAGE" and not (0 < value <= 100):
            raise ValueError(_t("promotion.percentage_out_of_range"))
        if type == "FIXED_AMOUNT":
            if value <= 0:
                raise ValueError(_t("promotion.amount_must_be_positive"))
            stmt = select(func.max(Product.price)).where(Product.is_active.is_(True))
            if category_id is not None:
                stmt = stmt.where(Product.category_id == category_id)
            top_price = session.scalar(stmt)
            if top_price is not None and value >= top_price:
                raise ValueError(_t("promotion.amount_exceeds_prices", price=f"{top_price:,.2f}"))
        if days_of_week is not None and not days_of_week.strip():
            raise ValueError(_t("promotion.days_required"))
        if (daily_start is None) != (daily_end is None):
            raise ValueError(_t("promotion.both_daily_times_required"))
        if daily_start is not None and daily_end is not None and daily_start == daily_end:
            raise ValueError(_t("promotion.daily_times_same"))

    def validate_promotion(
        self,
        type: str,
        value: Decimal,
        days_of_week: str | None = None,
        category_id: int | None = None,
        daily_start: time | None = None,
        daily_end: time | None = None,
    ) -> None:
        """Check a promotion's type, value, days and daily time window without saving it.

        Raises:
            ValueError: With a translated message describing the broken rule.
        """
        with self.db.get_session() as session:
            self._check_rules(session, type, value, days_of_week, category_id, daily_start, daily_end)

    def create_promotion(
        self,
        name: str,
        type: str,
        value: Decimal,
        start_time: datetime,
        end_time: datetime,
        days_of_week: str | None = None,
        category_id: int | None = None,
        daily_start: time | None = None,
        daily_end: time | None = None,
    ) -> Promotion:
        """Create a new active promotion, scoped to a category if given, else store-wide.

        Raises:
            ValueError: If end_time is not after start_time, the type is unsupported
                (e.g. BOGO), or the value/days break a rule in ``_check_rules``.
        """
        require_catalog_writable()
        name = name.strip()
        if not name:
            raise ValueError(_t("promotion.name_required"))
        self._validate_time_range(start_time, end_time)
        if type not in SUPPORTED_TYPES:
            raise ValueError(_t("promotion.type_not_supported"))
        with self.db.get_session() as session:
            self._check_rules(session, type, value, days_of_week, category_id, daily_start, daily_end)
            promotion = Promotion(
                name=name,
                type=type,
                value=value,
                start_time=start_time,
                end_time=end_time,
                days_of_week=days_of_week,
                category_id=category_id,
                daily_start=daily_start,
                daily_end=daily_end,
                is_active=True,
            )
            session.add(promotion)
            with session.no_autoflush:
                created = _promotion_fields(session, promotion)
            del created["is_active"]  # promotions always start switched on
            LoggingService.add_change(
                session, "PROMOTION_CREATE", PRICING_EVENT, name, snapshot_changes(created), value_type=type
            )
            session.commit()
            session.refresh(promotion)
            session.expunge(promotion)
            return promotion

    def update_promotion(
        self,
        promotion_id: int,
        name: str | None = None,
        type: str | None = None,
        value: Decimal | None = None,
        start_time: object = ...,
        end_time: object = ...,
        days_of_week: object = ...,
        is_active: bool | None = None,
        category_id: object = ...,
        daily_start: object = ...,
        daily_end: object = ...,
    ) -> Promotion:
        """Update a promotion's fields.

        Args:
            promotion_id: ID of the promotion to update.
            name: New name (if provided).
            type: New promotion type (if provided).
            value: New value (if provided).
            start_time: New start time. Omit (``...``) to leave unchanged.
            end_time: New end time. Omit (``...``) to leave unchanged.
            days_of_week: New days-of-week string, or None to clear. Omit (``...``) to leave unchanged.
            is_active: New active flag (if provided) -- a manual on/off switch,
                independent of whether the promotion's dates currently apply.
            category_id: New category scope, or None for store-wide. Omit (``...``) to leave unchanged.
            daily_start: New daily start time, or None to clear. Omit (``...``) to leave unchanged.
            daily_end: New daily end time, or None to clear. Omit (``...``) to leave unchanged.

        Returns:
            The updated Promotion.

        Raises:
            ValueError: If the promotion isn't found, the name is empty,
                the resulting date range has the end at or before the start,
                the type is switched to an unsupported one, or a changed
                type/value/days/scope/daily window breaks a rule in ``_check_rules``.
        """
        require_catalog_writable()
        with self.db.get_session() as session:
            promotion = session.get(Promotion, promotion_id)
            if not promotion:
                raise ValueError(f"Promotion with ID {promotion_id} not found.")
            before = _promotion_fields(session, promotion)

            if name is not None:
                name = name.strip()
                if not name:
                    raise ValueError(_t("promotion.name_required"))
                promotion.name = name

            if type is not None:
                if type not in SUPPORTED_TYPES and type != promotion.type:
                    raise ValueError(_t("promotion.type_not_supported"))
                promotion.type = type

            if value is not None:
                promotion.value = value

            if start_time is not ...:
                promotion.start_time = start_time
            if end_time is not ...:
                promotion.end_time = end_time

            self._validate_time_range(promotion.start_time, promotion.end_time)

            if days_of_week is not ...:
                promotion.days_of_week = days_of_week

            if is_active is not None:
                promotion.is_active = is_active

            if category_id is not ...:
                promotion.category_id = category_id

            if daily_start is not ...:
                promotion.daily_start = daily_start
            if daily_end is not ...:
                promotion.daily_end = daily_end

            # Only re-check when a rule field changed, so a legacy bad promotion can still be switched off.
            if (
                type is not None
                or value is not None
                or days_of_week is not ...
                or category_id is not ...
                or daily_start is not ...
                or daily_end is not ...
            ):
                with session.no_autoflush:
                    self._check_rules(
                        session,
                        promotion.type,
                        promotion.value,
                        promotion.days_of_week,
                        promotion.category_id,
                        promotion.daily_start,
                        promotion.daily_end,
                    )

            with session.no_autoflush:
                changes = diff_changes(before, _promotion_fields(session, promotion))
            action = "PROMOTION_TOGGLE" if changes.keys() == {"is_active"} else "PROMOTION_UPDATE"
            LoggingService.add_change(
                session, action, PRICING_EVENT, before["name"], changes, value_type=promotion.type
            )

            session.commit()
            session.refresh(promotion)
            session.expunge(promotion)
            return promotion

    def delete_promotion(self, promotion_id: int) -> None:
        """Delete a promotion.

        Args:
            promotion_id: ID of the promotion to delete.

        Raises:
            ValueError: If the promotion isn't found.
        """
        require_catalog_writable()
        with self.db.get_session() as session:
            promotion = session.get(Promotion, promotion_id)
            if not promotion:
                raise ValueError(f"Promotion with ID {promotion_id} not found.")
            gone = _promotion_fields(session, promotion)
            del gone["is_active"]
            LoggingService.add_change(
                session,
                "PROMOTION_DELETE",
                PRICING_EVENT,
                promotion.name,
                snapshot_changes(gone, deleted=True),
                value_type=promotion.type,
            )
            session.delete(promotion)
            session.commit()

    def get_active_promotions(self) -> list[Promotion]:
        """Return promotions that are active and whose half-open [start, end) window covers now."""
        now = datetime.now()
        with self.db.get_session() as session:
            stmt = select(Promotion).where(
                Promotion.is_active.is_(True),
                Promotion.type.in_(SUPPORTED_TYPES),
                Promotion.start_time <= now,
                Promotion.end_time > now,
            )
            promos = list(session.scalars(stmt).all())
            for promo in promos:
                session.expunge(promo)
            return promos

    def get_all_promotions(self) -> list[Promotion]:
        """Return every promotion, with its category eager-loaded, newest start first."""
        with self.db.get_session() as session:
            stmt = select(Promotion).options(joinedload(Promotion.category)).order_by(Promotion.start_time.desc())
            promos = list(session.scalars(stmt).all())
            for promo in promos:
                session.expunge(promo)
            return promos

    def find_overlapping(
        self,
        start_time: datetime,
        end_time: datetime,
        days_of_week: str | None = None,
        daily_start: time | None = None,
        daily_end: time | None = None,
        category_id: int | None = None,
        exclude_id: int | None = None,
    ) -> list[Promotion]:
        """Find active promotions that overlap in date range, days of week, daily time window, and category scope.

        Used to warn store managers before creating or updating promotions that might compete.
        """
        with self.db.get_session() as session:
            stmt = select(Promotion).where(
                Promotion.is_active.is_(True),
                Promotion.type.in_(SUPPORTED_TYPES),
                Promotion.start_time < end_time,
                Promotion.end_time > start_time,
            )
            if exclude_id is not None:
                stmt = stmt.where(Promotion.id != exclude_id)

            candidates = list(session.scalars(stmt).all())
            overlapping: list[Promotion] = []
            for p in candidates:
                if not _categories_overlap(category_id, p.category_id):
                    continue
                common_start = max(start_time, p.start_time)
                common_end = min(end_time, p.end_time)
                if not _has_overlapping_occurrence(
                    common_start,
                    common_end,
                    days_of_week,
                    p.days_of_week,
                    daily_start,
                    daily_end,
                    p.daily_start,
                    p.daily_end,
                ):
                    continue
                session.expunge(p)
                overlapping.append(p)
            return overlapping
