import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.orm import joinedload

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind, ShiftStatus
from cbpos.core.database import Database
from cbpos.core.models import AuditLog, CashMovement, Sale, SalePayment, Shift, User
from cbpos.core.services.config_service import ConfigService
from cbpos.core.utils.money import round_money

VALID_CASH_MOVEMENT_TYPES = frozenset({"IN", "OUT", "DROP", "PAYOUT"})

# Accepts plain decimals ("1250", "1250.5", "1250.50") or properly grouped
# thousands ("1,250", "12,345.67"). Rejects scientific notation, underscores,
# signs, malformed grouping, non-ASCII digits, and > 2 fractional digits.
_CURRENCY_RE = re.compile(r"^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?$", re.ASCII)


def parse_currency_amount(raw: str) -> Decimal:
    """Parse a strict non-negative currency string into a 2-dp ``Decimal``.

    Raises:
        ValueError: If ``raw`` is empty, malformed, contains scientific notation
            or underscores, has > 2 decimal places, or is negative.
    """
    if not isinstance(raw, str):
        raise ValueError("Invalid currency amount.")
    text = raw.strip()
    if not text or not _CURRENCY_RE.fullmatch(text):
        raise ValueError("Invalid currency amount.")
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError("Invalid currency amount.") from exc
    if not value.is_finite() or value < Decimal("0"):
        raise ValueError("Invalid currency amount.")
    return round_money(value)


class ShiftExpectedCashChangedError(ValueError):
    """Raised when expected cash changed between review and shift-close commit (X02)."""

    def __init__(self, expected_cash: Decimal, actual_expected_cash: Decimal, summary: dict[str, Any]):
        self.expected_cash = expected_cash
        self.actual_expected_cash = actual_expected_cash
        self.summary = summary
        super().__init__(
            f"Expected cash changed from {expected_cash:.2f} to {actual_expected_cash:.2f}; review before closing."
        )


def _coerce_finite_decimal(value: Any, label: str, *, allow_none: bool = False) -> Decimal | None:
    """Validate ``int``/``Decimal`` input and check finiteness before rounding."""
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{label} must be a finite Decimal.")
    if isinstance(value, (bool, float)):
        suffix = " or None." if allow_none else "."
        raise ValueError(f"{label} must be a finite Decimal{suffix}")
    if isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, Decimal):
        dec = value
    else:
        suffix = " or None." if allow_none else "."
        raise ValueError(f"{label} must be a finite Decimal{suffix}")
    if not dec.is_finite():
        raise ValueError(f"{label} must be a finite number.")
    return dec


def _validate_finite_money(value: Any, label: str = "Expected cash", *, allow_none: bool = False) -> Decimal | None:
    """Convert ``int``/``Decimal`` to a finite 2-dp ``Decimal`` (negatives allowed)."""
    dec = _coerce_finite_decimal(value, label, allow_none=allow_none)
    return round_money(dec) if dec is not None else None


def _validate_nonneg_money(value: Any, label: str = "Counted cash", *, allow_none: bool = False) -> Decimal | None:
    """Convert ``int``/``Decimal`` to a finite non-negative 2-dp ``Decimal`` before rounding."""
    dec = _coerce_finite_decimal(value, label, allow_none=allow_none)
    if dec is None:
        return None
    if dec < Decimal("0"):
        raise ValueError(f"{label} cannot be negative.")
    return round_money(dec)


def _normalize_movement_amount(amount: Decimal | str | int) -> Decimal:
    """Validate and round a positive cash-movement amount (C16)."""
    if isinstance(amount, bool) or amount is None or isinstance(amount, float):
        raise ValueError("Cash movement amount must be a positive Decimal.")
    if isinstance(amount, str):
        parsed = parse_currency_amount(amount)
    elif isinstance(amount, Decimal):
        if not amount.is_finite():
            raise ValueError("Cash movement amount must be finite.")
        parsed = round_money(amount)
    elif isinstance(amount, int):
        parsed = round_money(Decimal(amount))
    else:
        raise ValueError("Cash movement amount must be a positive Decimal.")
    if parsed <= Decimal("0.00"):
        raise ValueError("Cash movement amount must be greater than zero.")
    return parsed


def _shift_sale_clause(shift: Shift):
    """Match sales stamped to ``shift`` or legacy unstamped sales on the same user/terminal/window."""
    legacy_conditions = [
        Sale.shift_id.is_(None),
        Sale.user_id == shift.user_id,
        Sale.terminal_id == shift.terminal_id,
        Sale.date >= shift.start_time,
    ]
    if shift.end_time:
        legacy_conditions.append(Sale.date <= shift.end_time)
    return or_(
        Sale.shift_id == shift.id,
        and_(*legacy_conditions),
    )


def _assemble_summary(
    shift: Shift,
    sales_by_method: dict[str, Decimal],
    by_kind: dict[str, Decimal],
    moves_by_type: dict[str, Decimal],
    txn_count: int,
    total_vat: Decimal,
    total_sscl: Decimal,
    void_count: int,
    void_value: Decimal,
) -> dict[str, Any]:
    """Assemble the canonical shift summary dict from aggregated components."""
    total_cash_sales = by_kind.get(PaymentMethodKind.CASH, Decimal(0))
    total_card_sales = by_kind.get(PaymentMethodKind.CARD, Decimal(0))
    total_credit_sales = by_kind.get(PaymentMethodKind.CREDIT, Decimal(0))
    total_qr_mobile = by_kind.get(PaymentMethodKind.QR, Decimal(0))
    total_cheque = by_kind.get(PaymentMethodKind.CHEQUE, Decimal(0))
    total_transfer = by_kind.get(PaymentMethodKind.TRANSFER, Decimal(0))
    total_sales = sum(sales_by_method.values(), Decimal(0))

    total_drops = moves_by_type.get("DROP", Decimal(0))
    total_payouts = moves_by_type.get("PAYOUT", Decimal(0)) + moves_by_type.get("OUT", Decimal(0))
    total_ins = moves_by_type.get("IN", Decimal(0))

    starting_cash = shift.starting_cash or Decimal(0)
    expected_cash = starting_cash + total_cash_sales + total_ins - total_drops - total_payouts

    return {
        "shift_id": shift.id,
        "terminal_id": shift.terminal_id,
        "user_name": shift.user.username if shift.user else str(shift.user_id),
        "start_time": shift.start_time,
        "end_time": shift.end_time,
        "starting_cash": starting_cash,
        "sales_by_method": sales_by_method,
        "total_sales": total_sales,
        "cash_sales": total_cash_sales,
        "card_sales": total_card_sales,
        "credit_sales": total_credit_sales,
        "qr_mobile_sales": total_qr_mobile,
        "cheque_sales": total_cheque,
        "transfer_sales": total_transfer,
        "cash_in": total_ins,
        "cash_out": total_payouts + total_drops,
        "expected_cash": expected_cash,
        "void_count": void_count,
        "void_value": void_value,
        "txn_count": txn_count,
        "total_vat": total_vat,
        "total_sscl": total_sscl,
    }


class ShiftService:
    """Manages per-terminal cashier shifts: opening, cash movements, and cash-up reconciliation."""

    def __init__(self):
        """Bind this service instance to the database singleton."""
        self.db = Database()

    def start_shift(self, user_id: int, float_amount: Decimal, terminal_id: str | None = None) -> Shift:
        """Open a new shift for the user on the current (or specified) terminal with the given starting cash float.

        Raises:
            ValueError: If the user already has an open shift on this terminal.
        """
        with self.db.get_session() as session:
            terminal = terminal_id or ConfigService.get("terminal_id") or "TERM-01"

            # Check if user already has an open shift on this terminal
            existing_shift = session.scalars(
                select(Shift).where(
                    Shift.user_id == user_id,
                    Shift.terminal_id == terminal,
                    Shift.status == ShiftStatus.OPEN,
                )
            ).first()

            if existing_shift:
                raise ValueError("User already has an open shift on this terminal.")

            shift = Shift(
                user_id=user_id,
                starting_cash=float_amount,
                start_time=datetime.now(),
                status=ShiftStatus.OPEN,
                terminal_id=terminal,
            )
            session.add(shift)
            session.commit()
            session.refresh(shift)
            return shift

    def get_open_shift(self, user_id: int, terminal_id: str | None = None) -> Shift | None:
        """Return the user's currently open shift on this terminal, or None if none is open."""
        with self.db.get_session() as session:
            terminal = terminal_id or ConfigService.get("terminal_id") or "TERM-01"
            return session.scalars(
                select(Shift).where(
                    Shift.user_id == user_id,
                    Shift.terminal_id == terminal,
                    Shift.status == ShiftStatus.OPEN,
                )
            ).first()

    def get_current_shift(self, user_id: int, terminal_id: str | None = None) -> Shift | None:
        """Return the user's currently open shift on this terminal (alias for get_open_shift)."""
        return self.get_open_shift(user_id, terminal_id)

    def get_open_shifts(self, terminal_id: str | None = None) -> list[Shift]:
        """Return all currently open shifts, optionally filtered by terminal."""
        with self.db.get_session() as session:
            stmt = select(Shift).where(Shift.status == ShiftStatus.OPEN)
            if terminal_id:
                stmt = stmt.where(Shift.terminal_id == terminal_id)
            return list(session.scalars(stmt).all())

    def is_shift_stale(self, shift: Shift, current_terminal_id: str | None = None, max_age_hours: int = 24) -> bool:
        """Check whether an open shift is stale (> 24 hours old or on another terminal)."""
        if shift.status != ShiftStatus.OPEN:
            return False
        if shift.start_time and (datetime.now() - shift.start_time).total_seconds() > max_age_hours * 3600:
            return True
        return bool(current_terminal_id is not None and shift.terminal_id and shift.terminal_id != current_terminal_id)

    def get_stale_shifts(self, current_terminal_id: str | None = None, max_age_hours: int = 24) -> list[Shift]:
        """Return all open shifts that are stale."""
        with self.db.get_session() as session:
            shifts = (
                session.scalars(
                    select(Shift)
                    .options(joinedload(Shift.user))
                    .where(Shift.status == ShiftStatus.OPEN)
                    .execution_options(populate_existing=True)
                )
                .unique()
                .all()
            )
            return [s for s in shifts if self.is_shift_stale(s, current_terminal_id, max_age_hours)]

    def record_cash_movement(
        self, shift_id: int, type: str, amount: Decimal, reason: str, user_id: int
    ) -> CashMovement:
        """Record a manual cash movement (drop, payout, in, or out) against an open shift.

        Raises:
            ValueError: If movement type, amount, or reason is invalid, or the shift
                does not exist or is not open.
        """
        if not isinstance(type, str):
            raise ValueError("Invalid cash movement type.")
        movement_type = type.strip().upper()
        if movement_type not in VALID_CASH_MOVEMENT_TYPES:
            raise ValueError(f"Unrecognized cash movement type: {type!r}.")

        validated_amount = _normalize_movement_amount(amount)

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A non-empty reason is required for cash movements.")
        cleaned_reason = reason.strip()

        with self.db.get_session() as session:
            # Lock the Shift row (no outer join) to serialize with close_shift / force_close_shift.
            shift = session.get(Shift, shift_id, with_for_update=True, populate_existing=True)
            if not shift or shift.status != ShiftStatus.OPEN:
                raise ValueError("Shift is not open or does not exist.")

            movement = CashMovement(
                shift_id=shift_id,
                user_id=user_id,
                type=movement_type,
                amount=validated_amount,
                reason=cleaned_reason,
                timestamp=datetime.now(),
            )
            session.add(movement)
            session.commit()
            session.refresh(movement)
            return movement

    def _build_shift_summary(self, session, shift: Shift) -> dict[str, Any]:
        """Compute a single shift summary within an existing DB session (OPT-13/14/15)."""
        from cbpos.core.services.payment_service import classify_method_name

        shift_clause = _shift_sale_clause(shift)

        # OPT-13: derive both sales_by_method and kind totals from one finer-grained grouping.
        kind_stmt = (
            select(
                SalePayment.method_kind,
                SalePayment.payment_method,
                func.sum(SalePayment.amount).label("total"),
            )
            .join(Sale)
            .where(
                shift_clause,
                Sale.status == DocumentStatus.COMPLETED,
            )
            .group_by(SalePayment.method_kind, SalePayment.payment_method)
        )
        sales_by_method: dict[str, Decimal] = {}
        by_kind: dict[str, Decimal] = defaultdict(Decimal)
        for kind_val, name, raw_total in session.execute(kind_stmt).all():
            total = Decimal(raw_total or 0)
            sales_by_method[name] = sales_by_method.get(name, Decimal(0)) + total
            if (kind_val == PaymentMethodKind.OTHER or not kind_val) and name:
                by_kind[classify_method_name(name)] += total
            else:
                by_kind[kind_val] += total

        # OPT-14: group cash movements by type in SQL, preserving end_time cutoff and both payout codes.
        moves_stmt = (
            select(CashMovement.type, func.sum(CashMovement.amount))
            .where(CashMovement.shift_id == shift.id)
            .group_by(CashMovement.type)
        )
        if shift.end_time:
            moves_stmt = moves_stmt.where(CashMovement.timestamp <= shift.end_time)
        moves_by_type = {m_type: Decimal(total or 0) for m_type, total in session.execute(moves_stmt).all()}

        # OPT-15: combine completed transaction count and VAT/SSCL sums in one aggregate.
        completed_stmt = select(
            func.count(Sale.id),
            func.sum(Sale.tax_vat),
            func.sum(Sale.tax_sscl),
        ).where(
            shift_clause,
            Sale.status == DocumentStatus.COMPLETED,
        )
        txn_count, total_vat, total_sscl = session.execute(completed_stmt).one()

        # Voids stay separate.
        void_stmt = select(func.count(Sale.id), func.sum(Sale.total_amount)).where(
            shift_clause,
            Sale.status == DocumentStatus.VOID,
        )
        void_count, void_value = session.execute(void_stmt).one()

        return _assemble_summary(
            shift=shift,
            sales_by_method=sales_by_method,
            by_kind=by_kind,
            moves_by_type=moves_by_type,
            txn_count=txn_count or 0,
            total_vat=Decimal(total_vat or 0),
            total_sscl=Decimal(total_sscl or 0),
            void_count=void_count or 0,
            void_value=Decimal(void_value or 0),
        )

    def get_shift_summary(self, shift_id: int) -> dict[str, Any]:
        """Build a full reconciliation summary for a shift: sales by payment method, cash
        movements, expected drawer cash, void stats, transaction count, and VAT/SSCL totals.

        Expected cash is starting float + cash sales + cash-ins - drops - payouts. Can be
        called on an open or closed shift (an open shift covers up to "now").

        Raises:
            ValueError: If the shift does not exist.
        """
        with self.db.get_session() as session:
            shift = session.get(Shift, shift_id, options=[joinedload(Shift.user)], populate_existing=True)
            if not shift:
                raise ValueError("Shift does not exist.")
            return self._build_shift_summary(session, shift)

    def get_shift_summaries(self, shift_ids: list[int]) -> dict[int, dict[str, Any]]:
        """Batch-compute summaries for multiple shifts in constant query count (OPT-33).

        Preserves stamped ``shift_id`` matching, legacy unstamped ``(user_id, terminal_id,
        date)`` matching, ``end_time`` movement cutoffs, and both payout codes.
        """
        unique_ids = list(dict.fromkeys(shift_ids))
        if not unique_ids:
            return {}

        from cbpos.core.services.payment_service import classify_method_name

        with self.db.get_session() as session:
            shifts = (
                session.scalars(
                    select(Shift)
                    .options(joinedload(Shift.user))
                    .where(Shift.id.in_(unique_ids))
                    .execution_options(populate_existing=True)
                )
                .unique()
                .all()
            )
            if not shifts:
                return {}

            shift_map = {s.id: s for s in shifts}
            ids = list(shift_map.keys())

            sales_by_method_map: dict[int, dict[str, Decimal]] = {sid: {} for sid in ids}
            by_kind_map: dict[int, dict[str, Decimal]] = {sid: defaultdict(Decimal) for sid in ids}
            moves_map: dict[int, dict[str, Decimal]] = {sid: {} for sid in ids}
            txn_count_map: dict[int, int] = dict.fromkeys(ids, 0)
            vat_map: dict[int, Decimal] = {sid: Decimal(0) for sid in ids}
            sscl_map: dict[int, Decimal] = {sid: Decimal(0) for sid in ids}
            void_count_map: dict[int, int] = dict.fromkeys(ids, 0)
            void_value_map: dict[int, Decimal] = {sid: Decimal(0) for sid in ids}

            # 1. Stamped completed payments grouped by (shift_id, method_kind, payment_method)
            stamped_pay_stmt = (
                select(
                    Sale.shift_id,
                    SalePayment.method_kind,
                    SalePayment.payment_method,
                    func.sum(SalePayment.amount),
                )
                .join(Sale)
                .where(
                    Sale.shift_id.in_(ids),
                    Sale.status == DocumentStatus.COMPLETED,
                )
                .group_by(Sale.shift_id, SalePayment.method_kind, SalePayment.payment_method)
            )
            for sid, kind_val, name, raw_total in session.execute(stamped_pay_stmt).all():
                total = Decimal(raw_total or 0)
                sbm = sales_by_method_map[sid]
                sbm[name] = sbm.get(name, Decimal(0)) + total
                if (kind_val == PaymentMethodKind.OTHER or not kind_val) and name:
                    by_kind_map[sid][classify_method_name(name)] += total
                else:
                    by_kind_map[sid][kind_val] += total

            # 2. Cash movements grouped by (shift_id, type) with per-shift end_time cutoff
            moves_stmt = (
                select(CashMovement.shift_id, CashMovement.type, func.sum(CashMovement.amount))
                .join(Shift, Shift.id == CashMovement.shift_id)
                .where(
                    CashMovement.shift_id.in_(ids),
                    or_(Shift.end_time.is_(None), CashMovement.timestamp <= Shift.end_time),
                )
                .group_by(CashMovement.shift_id, CashMovement.type)
            )
            for sid, m_type, raw_total in session.execute(moves_stmt).all():
                moves_map[sid][m_type] = Decimal(raw_total or 0)

            # 3. Stamped completed count + VAT/SSCL sums grouped by shift_id
            stamped_comp_stmt = (
                select(Sale.shift_id, func.count(Sale.id), func.sum(Sale.tax_vat), func.sum(Sale.tax_sscl))
                .where(Sale.shift_id.in_(ids), Sale.status == DocumentStatus.COMPLETED)
                .group_by(Sale.shift_id)
            )
            for sid, cnt, vat, sscl in session.execute(stamped_comp_stmt).all():
                txn_count_map[sid] += cnt or 0
                vat_map[sid] += Decimal(vat or 0)
                sscl_map[sid] += Decimal(sscl or 0)

            # 4. Stamped voids grouped by shift_id
            stamped_void_stmt = (
                select(Sale.shift_id, func.count(Sale.id), func.sum(Sale.total_amount))
                .where(Sale.shift_id.in_(ids), Sale.status == DocumentStatus.VOID)
                .group_by(Sale.shift_id)
            )
            for sid, cnt, val in session.execute(stamped_void_stmt).all():
                void_count_map[sid] += cnt or 0
                void_value_map[sid] += Decimal(val or 0)

            # 5. Legacy unstamped sales (shift_id IS NULL) matched by (user_id, terminal_id, date window)
            shifts_by_pair: dict[tuple[int, str | None], list[Shift]] = defaultdict(list)
            min_start: datetime | None = None
            for s in shifts:
                shifts_by_pair[(s.user_id, s.terminal_id)].append(s)
                if s.start_time and (min_start is None or s.start_time < min_start):
                    min_start = s.start_time

            pair_keys = [k for k in shifts_by_pair if k[1] is not None]
            null_term_users = [k[0] for k in shifts_by_pair if k[1] is None]
            pair_clauses = []
            if pair_keys:
                pair_clauses.append(tuple_(Sale.user_id, Sale.terminal_id).in_(pair_keys))
            if null_term_users:
                pair_clauses.append(and_(Sale.user_id.in_(null_term_users), Sale.terminal_id.is_(None)))
            if pair_clauses and min_start is not None:
                legacy_filter = and_(
                    Sale.shift_id.is_(None),
                    or_(*pair_clauses),
                    Sale.date >= min_start,
                    Sale.status.in_([DocumentStatus.COMPLETED, DocumentStatus.VOID]),
                )

                # Legacy payment rows
                legacy_pay_stmt = (
                    select(
                        Sale.user_id,
                        Sale.terminal_id,
                        Sale.date,
                        SalePayment.method_kind,
                        SalePayment.payment_method,
                        SalePayment.amount,
                    )
                    .join(Sale)
                    .where(legacy_filter, Sale.status == DocumentStatus.COMPLETED)
                )
                for uid, tid, sdate, kind_val, name, raw_amt in session.execute(legacy_pay_stmt).all():
                    amt = Decimal(raw_amt or 0)
                    for s in shifts_by_pair.get((uid, tid), ()):
                        if sdate >= s.start_time and (not s.end_time or sdate <= s.end_time):
                            sbm = sales_by_method_map[s.id]
                            sbm[name] = sbm.get(name, Decimal(0)) + amt
                            if (kind_val == PaymentMethodKind.OTHER or not kind_val) and name:
                                by_kind_map[s.id][classify_method_name(name)] += amt
                            else:
                                by_kind_map[s.id][kind_val] += amt

                # Legacy sale header rows (completed count/tax + voids)
                legacy_sale_stmt = select(
                    Sale.user_id,
                    Sale.terminal_id,
                    Sale.date,
                    Sale.status,
                    Sale.total_amount,
                    Sale.tax_vat,
                    Sale.tax_sscl,
                ).where(legacy_filter)
                for uid, tid, sdate, status, total_amt, vat, sscl in session.execute(legacy_sale_stmt).all():
                    for s in shifts_by_pair.get((uid, tid), ()):
                        if sdate >= s.start_time and (not s.end_time or sdate <= s.end_time):
                            if status == DocumentStatus.COMPLETED:
                                txn_count_map[s.id] += 1
                                vat_map[s.id] += Decimal(vat or 0)
                                sscl_map[s.id] += Decimal(sscl or 0)
                            else:
                                void_count_map[s.id] += 1
                                void_value_map[s.id] += Decimal(total_amt or 0)

            return {
                sid: _assemble_summary(
                    shift=shift_map[sid],
                    sales_by_method=sales_by_method_map[sid],
                    by_kind=by_kind_map[sid],
                    moves_by_type=moves_map[sid],
                    txn_count=txn_count_map[sid],
                    total_vat=vat_map[sid],
                    total_sscl=sscl_map[sid],
                    void_count=void_count_map[sid],
                    void_value=void_value_map[sid],
                )
                for sid in ids
            }

    def close_shift(
        self,
        shift_id: int,
        counted_cash: Decimal,
        notes: str = None,
        reason_category: str = None,
        expected_cash: Decimal | None = None,
    ) -> dict[str, Any]:
        """Close an open shift, comparing physically counted cash against the expected total.

        If ``expected_cash`` is supplied (the value shown during review), it is compared
        against the live expected cash computed under lock; if they differ, the shift
        remains OPEN and ``ShiftExpectedCashChangedError`` is raised (X02).

        Raises:
            ValueError: If the shift does not exist, is already closed, or counted cash is invalid.
            ShiftExpectedCashChangedError: If expected cash changed since review.
        """
        counted = _validate_nonneg_money(counted_cash, "Counted cash")
        # expected_cash can legitimately be negative when payouts/drops exceed float + cash sales.
        reviewed_expected = (
            _validate_finite_money(expected_cash, "Expected cash") if expected_cash is not None else None
        )

        clean_notes = notes.strip() if isinstance(notes, str) else notes

        with self.db.get_session() as session:
            # Lock ONLY Shift (no outer-joined relationship) for PostgreSQL FOR UPDATE safety.
            shift = session.get(Shift, shift_id, with_for_update=True, populate_existing=True)
            if not shift or shift.status != ShiftStatus.OPEN:
                raise ValueError("Shift is not open or does not exist.")

            summary = self._build_shift_summary(session, shift)
            actual_expected = round_money(summary["expected_cash"])

            if reviewed_expected is not None and reviewed_expected != actual_expected:
                raise ShiftExpectedCashChangedError(reviewed_expected, actual_expected, summary)

            variance = round_money(counted - actual_expected)

            # Update Shift
            shift.end_time = datetime.now()
            shift.actual_cash = counted
            shift.expected_cash = actual_expected
            shift.status = ShiftStatus.CLOSED
            shift.reason_category = reason_category
            shift.notes = clean_notes

            session.commit()

            # Return full summary with closing details
            summary["end_time"] = shift.end_time
            summary["actual_cash"] = counted
            summary["expected_cash"] = actual_expected
            summary["variance"] = variance
            summary["notes"] = clean_notes

            return summary

    def force_close_shift(
        self,
        shift_id: int,
        counted_cash: Decimal | None,
        reason: str,
        closed_by_user_id: int,
    ) -> Shift:
        """Force-close a stale or orphaned shift (requires shift.force_close permission).

        Records SHIFT_FORCE_CLOSED in the audit log. Preserves ``counted_cash=None`` as SQL
        NULL so unknown counts are never coerced to zero (X01).
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A non-empty reason is required to force-close a shift.")
        cleaned_reason = reason.strip()

        normalized_counted = _validate_nonneg_money(counted_cash, "Counted cash", allow_none=True)

        with self.db.get_session() as session:
            from cbpos.core.models import Role
            from cbpos.core.services.permission_service import PermissionService

            closed_by = session.get(
                User,
                closed_by_user_id,
                options=[joinedload(User.role).joinedload(Role.permissions)],
            )
            has_permission = bool(
                closed_by
                and getattr(closed_by, "is_active", False)
                and PermissionService.user_has_permission(closed_by, Permissions.SHIFT_FORCE_CLOSE)
            )
            if not has_permission:
                raise ValueError(f"Permission denied: {Permissions.SHIFT_FORCE_CLOSE} required to force-close shifts.")

            # Lock ONLY Shift (no outer-joined relationship) for PostgreSQL FOR UPDATE safety.
            shift = session.get(Shift, shift_id, with_for_update=True, populate_existing=True)
            if not shift or shift.status != ShiftStatus.OPEN:
                raise ValueError("Shift is not open or does not exist.")

            summary = self._build_shift_summary(session, shift)
            expected_cash = round_money(summary["expected_cash"])

            shift.end_time = datetime.now()
            shift.expected_cash = expected_cash
            shift.actual_cash = normalized_counted
            shift.status = ShiftStatus.CLOSED
            reason_note = f"[Force-closed: {cleaned_reason}]"
            shift.notes = f"{shift.notes} {reason_note}".strip() if shift.notes else reason_note

            audit = AuditLog(
                user_id=closed_by_user_id,
                action="Shift Force Closed",
                event_type="SHIFT_FORCE_CLOSED",
                terminal_id=ConfigService.get("terminal_id") or "TERM-01",
                details=f"Shift #{shift.id} (terminal {shift.terminal_id}, cashier {shift.user_id}) force-closed: counted={normalized_counted}, reason={cleaned_reason}",
                timestamp=datetime.now(),
            )
            session.add(audit)
            session.commit()
            session.refresh(shift)
            return shift
