"""Service for managing supplier payables: payments, ledger entries, overdue tracking."""

import logging
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlalchemy as sa
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from cbpos.core.constants.permissions import Permissions
from cbpos.core.database import Database
from cbpos.core.models import AuditLog, Role, Supplier, SupplierLedgerEntry, SupplierPayment, User
from cbpos.core.services.permission_service import PermissionService
from cbpos.core.utils.aging import oldest_open_charge
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.money import round_money

logger = logging.getLogger(__name__)


def acquire_sqlite_write_lock(session: Session) -> None:
    """Acquire SQLite RESERVED write lock at transaction start to avoid read->write deadlocks."""
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        return
    conn = session.connection()
    driver_conn = getattr(conn.connection, "driver_connection", None)
    if driver_conn is not None and not driver_conn.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")


class SupplierPayableService:
    """Service for supplier payable tracking, mirroring CustomerCreditService."""

    @staticmethod
    def _require_payment_permission(
        session: Session,
        user_id: int | None,
        approved_by: int | None = None,
    ) -> tuple[User, User | None]:
        """Fail closed unless acting or approving user holds ``purchase.make_payment``."""
        if user_id is None:
            raise PermissionError(f"Permission denied: {Permissions.PURCHASE_MAKE_PAYMENT} required")
        acting_user = session.get(
            User,
            user_id,
            options=[joinedload(User.role).joinedload(Role.permissions)],
        )
        if not acting_user:
            raise PermissionError(f"Permission denied: {Permissions.PURCHASE_MAKE_PAYMENT} required")

        approver: User | None = None
        if approved_by is not None and approved_by != user_id:
            approver = session.get(
                User,
                approved_by,
                options=[joinedload(User.role).joinedload(Role.permissions)],
            )
            if not approver or not PermissionService.user_has_permission(approver, Permissions.PURCHASE_MAKE_PAYMENT):
                raise PermissionError(f"Permission denied: {Permissions.PURCHASE_MAKE_PAYMENT} required")
        elif not PermissionService.user_has_permission(acting_user, Permissions.PURCHASE_MAKE_PAYMENT):
            raise PermissionError(f"Permission denied: {Permissions.PURCHASE_MAKE_PAYMENT} required")

        return acting_user, approver

    @staticmethod
    def apply_payable_delta_in_session(session: Session, supplier_id: int, delta: Decimal) -> Decimal:
        """Atomically increment/decrement ``suppliers.current_payable`` and return the fresh balance."""
        normalized_delta = round_money(Decimal(str(delta)))
        expr = func.coalesce(Supplier.current_payable, Decimal("0.00")) + normalized_delta
        bind = session.get_bind()
        if bind is not None and bind.dialect.name == "sqlite":
            # Avoid IEEE 754 binary float noise (e.g. 0.10 + 0.20 -> 0.30000000000000004) in SQLite.
            expr = func.round(expr, 2)
        result = session.execute(sa.update(Supplier).where(Supplier.id == supplier_id).values(current_payable=expr))
        if result.rowcount == 0:
            raise ValueError(f"Supplier {supplier_id} not found.")
        session.flush()
        fresh_balance = session.execute(
            sa.select(Supplier.current_payable).where(Supplier.id == supplier_id)
        ).scalar_one()
        supplier_obj = session.identity_map.get(session.identity_key(Supplier, supplier_id))
        if supplier_obj is not None:
            session.expire(supplier_obj, ["current_payable"])
        return round_money(Decimal(str(fresh_balance if fresh_balance is not None else "0.00")))

    @staticmethod
    def record_payment(
        supplier_id: int,
        amount: Decimal,
        payment_method: str,
        user_id: int,
        reference: str | None = None,
        note: str | None = None,
        payment_date: date | None = None,
        approved_by: int | None = None,
    ) -> SupplierPayment:
        """Record a payment made to a supplier, permitting controlled overpayments (#920, #969).

        Args:
            supplier_id: The supplier being paid.
            amount: Payment amount (must be > 0; may exceed current_payable, leaving a supplier credit).
            payment_method: Active payment method name (never Credit).
            user_id: User recording the payment.
            reference: Optional cheque number or transfer reference.
            note: Optional note.
            payment_date: Effective payment date (defaults to today; future dates rejected).
            approved_by: Optional manager override user ID holding ``purchase.make_payment``.

        Returns:
            The created SupplierPayment record.

        Raises:
            PermissionError: If acting/approving user lacks ``purchase.make_payment``.
            ValueError: If validation fails.
        """
        try:
            normalized_amount = round_money(Decimal(str(amount)))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise ValueError("Invalid payment amount.") from exc
        if normalized_amount <= Decimal("0.00"):
            raise ValueError("Payment amount must be greater than zero.")

        cleaned_method = (payment_method or "").strip()
        if not cleaned_method:
            raise ValueError("Payment method is required.")

        if payment_date is None:
            resolved_date = date.today()
        elif isinstance(payment_date, datetime):
            resolved_date = payment_date.date()
        else:
            resolved_date = payment_date
        if resolved_date > date.today():
            raise ValueError("Payment date cannot be in the future.")

        cleaned_reference = reference.strip() if isinstance(reference, str) and reference.strip() else None
        cleaned_note = note.strip() if isinstance(note, str) and note.strip() else None

        db = Database()
        with db.get_session() as session:
            acquire_sqlite_write_lock(session)
            _acting_user, approver = SupplierPayableService._require_payment_permission(
                session,
                user_id,
                approved_by=approved_by,
            )
            supplier = session.get(Supplier, supplier_id, with_for_update=True)
            if not supplier:
                raise ValueError("Supplier not found.")

            current_balance = round_money(supplier.current_payable or Decimal("0.00"))
            entry_ts = (
                datetime.now()
                if resolved_date == date.today()
                else datetime.combine(resolved_date, datetime.now().time())
            )

            payment = SupplierPayment(
                supplier_id=supplier_id,
                amount=normalized_amount,
                payment_method=cleaned_method,
                reference=cleaned_reference,
                note=cleaned_note,
                user_id=user_id,
                payment_date=resolved_date,
            )
            session.add(payment)
            session.flush()

            new_balance = SupplierPayableService.apply_payable_delta_in_session(
                session,
                supplier_id,
                -normalized_amount,
            )

            entry = SupplierLedgerEntry(
                supplier_id=supplier_id,
                entry_type="PAYMENT",
                amount=-normalized_amount,
                balance_after=new_balance,
                reference_id=payment.id,
                reference_doc=f"PMT-{payment.id}",
                note=cleaned_note or f"{cleaned_method} payment",
                user_id=user_id,
                timestamp=entry_ts,
            )
            session.add(entry)

            ref_part = f", Ref {cleaned_reference}" if cleaned_reference else ""
            override_part = f", Override by {approver.username}" if approver is not None else ""
            audit = AuditLog(
                user_id=user_id,
                action="SUPPLIER_PAYMENT",
                event_type="PURCHASE",
                details=(
                    f"Recorded {cleaned_method} payment of {normalized_amount:.2f} for "
                    f"{supplier.company_name} (ID {supplier_id}) on {resolved_date.isoformat()}"
                    f"{ref_part}. Balance: {current_balance:.2f} -> {new_balance:.2f}.{override_part}"
                ),
            )
            session.add(audit)

            logger.info(
                "Supplier payment recorded: Supplier %d, Amount %s, Method %s, Date %s, New Payable %s",
                supplier_id,
                normalized_amount,
                cleaned_method,
                resolved_date.isoformat(),
                new_balance,
            )

            session.flush()
            session.expunge(payment)
            return payment

    @staticmethod
    def record_purchase_in_session(
        session: Any,
        supplier_id: int,
        purchase_id: int,
        amount: Decimal,
        doc_number: str,
        balance_after: Decimal,
        user_id: int,
    ) -> None:
        """
        Record a ledger entry for a purchase within an existing session.
        Called from PurchaseService.commit_purchase() to keep everything in one transaction.

        Args:
            session: SQLAlchemy session.
            supplier_id: Supplier ID.
            purchase_id: Purchase document ID.
            amount: Purchase total (positive = increases payable).
            doc_number: GRN document number.
            balance_after: Supplier's payable balance after this entry.
            user_id: User who committed the purchase.
        """
        entry = SupplierLedgerEntry(
            supplier_id=supplier_id,
            entry_type="PURCHASE",
            amount=amount,
            balance_after=balance_after,
            reference_id=purchase_id,
            reference_doc=doc_number,
            note="Purchase received",
            user_id=user_id,
        )
        session.add(entry)

    @staticmethod
    def record_credit_note_in_session(
        session: Any,
        supplier_id: int,
        amount: Decimal,
        claim_id: int,
        claim_number: str,
        user_id: int,
        note: str | None = None,
    ) -> SupplierLedgerEntry:
        """Record a credit note issued by supplier for a claim in an existing session (#828)."""
        if amount <= 0:
            raise ValueError("Credit note amount must be greater than zero.")

        supplier = session.get(Supplier, supplier_id, with_for_update=True)
        if not supplier:
            raise ValueError(f"Supplier {supplier_id} not found.")

        # Decrement payable (credit note reduces shop liability to supplier)
        new_balance = SupplierPayableService.apply_payable_delta_in_session(session, supplier_id, -amount)

        entry = SupplierLedgerEntry(
            supplier_id=supplier_id,
            entry_type="CREDIT_NOTE",
            amount=-amount,
            balance_after=new_balance,
            reference_id=claim_id,
            reference_doc=claim_number,
            note=note or f"Credit note for claim {claim_number}",
            user_id=user_id,
        )
        session.add(entry)
        session.flush()
        return entry

    @staticmethod
    def record_adjustment(
        supplier_id: int,
        amount: Decimal,
        note: str,
        user_id: int,
    ) -> bool:
        """
        Record a balance adjustment (correction).

        Args:
            supplier_id: Supplier to adjust.
            amount: Positive increases payable, negative decreases payable.
            note: Reason for adjustment (required).
            user_id: User making the adjustment.

        Returns:
            True if successful.

        Raises:
            ValueError: If validation fails.
        """
        if not note:
            raise ValueError("Adjustment note is required.")

        db = Database()
        with db.get_session() as session:
            acquire_sqlite_write_lock(session)
            supplier = session.get(Supplier, supplier_id, with_for_update=True)
            if not supplier:
                raise ValueError("Supplier not found.")

            new_balance = SupplierPayableService.apply_payable_delta_in_session(session, supplier_id, amount)

            entry = SupplierLedgerEntry(
                supplier_id=supplier_id,
                entry_type="ADJUSTMENT",
                amount=amount,
                balance_after=new_balance,
                note=note,
                user_id=user_id,
            )
            session.add(entry)

            logger.info(
                "Supplier adjustment: Supplier %d, Amount %s, New Payable %s, Note: %s",
                supplier_id,
                amount,
                new_balance,
                note,
            )
            return True

    @staticmethod
    def get_ledger(
        supplier_id: int,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
    ) -> list[SupplierLedgerEntry]:
        """
        Get chronological ledger entries for a supplier.

        Args:
            supplier_id: Supplier ID.
            date_from: Optional start date filter.
            date_to: Optional end date filter.

        Returns:
            List of SupplierLedgerEntry ordered by timestamp.
        """
        start_dt, end_dt = range_for(date_from, date_to)
        db = Database()
        with db.get_session() as session:
            query = session.query(SupplierLedgerEntry).filter(SupplierLedgerEntry.supplier_id == supplier_id)

            if start_dt:
                query = query.filter(SupplierLedgerEntry.timestamp >= start_dt)
            if end_dt:
                query = query.filter(SupplierLedgerEntry.timestamp < end_dt)

            entries = query.order_by(SupplierLedgerEntry.timestamp.asc()).all()
            for entry in entries:
                session.expunge(entry)
            return entries

    @staticmethod
    def oldest_unpaid_charge_date(supplier_id: int) -> date | None:
        """Find the date of the supplier's oldest unpaid purchase using FIFO allocation (#897)."""
        entries = SupplierPayableService.get_ledger(supplier_id)
        return oldest_open_charge(
            entries,
            charge_types={"PURCHASE", "ADJUSTMENT"},
            credit_types={"PAYMENT", "REFUND", "ADJUSTMENT", "CREDIT_NOTE"},
        )

    @staticmethod
    def get_overdue_suppliers() -> list[dict[str, Any]]:
        """
        Get suppliers with outstanding payable who are overdue based on payment_terms.

        Uses FIFO matching of purchases against credits so new purchases do not reset the aging clock.

        Returns:
            List of dicts with supplier info and overdue days.
        """
        db = Database()
        with db.get_session() as session:
            suppliers = (
                session.query(Supplier)
                .filter(
                    Supplier.current_payable > 0,
                    Supplier.payment_terms > 0,
                    Supplier.is_active.is_(True),
                )
                .all()
            )

            if not suppliers:
                return []

            supplier_ids = [s.id for s in suppliers]

            # Batch fetch all ledger entries for active suppliers to avoid N+1 queries (#897)
            all_entries = (
                session.query(SupplierLedgerEntry)
                .filter(SupplierLedgerEntry.supplier_id.in_(supplier_ids))
                .order_by(SupplierLedgerEntry.timestamp.asc())
                .all()
            )
            entries_by_supplier: dict[int, list[SupplierLedgerEntry]] = defaultdict(list)
            last_payment_map: dict[int, datetime] = {}
            for entry in all_entries:
                entries_by_supplier[entry.supplier_id].append(entry)
                if entry.entry_type == "PAYMENT":
                    last_payment_map[entry.supplier_id] = entry.timestamp

            results = []
            today = date.today()

            for supplier in suppliers:
                entries = entries_by_supplier.get(supplier.id, [])
                oldest_charge_date = oldest_open_charge(
                    entries,
                    charge_types={"PURCHASE", "ADJUSTMENT"},
                    credit_types={"PAYMENT", "REFUND", "ADJUSTMENT", "CREDIT_NOTE"},
                )
                if oldest_charge_date is None:
                    continue

                days_since = (today - oldest_charge_date).days

                if days_since > supplier.payment_terms:
                    results.append(
                        {
                            "id": supplier.id,
                            "company_name": supplier.company_name,
                            "phone": supplier.phone or "",
                            "outstanding": supplier.current_payable,
                            "payment_terms": supplier.payment_terms,
                            "days_overdue": days_since - supplier.payment_terms,
                            "last_payment_date": last_payment_map.get(supplier.id),
                        }
                    )

            results.sort(key=lambda x: x["days_overdue"], reverse=True)
            return results

    @staticmethod
    def get_supplier_summary(supplier_id: int) -> dict[str, Any]:
        """
        Get a summary of a supplier's payable status.

        Returns:
            Dict with current_payable, payment_terms, last_payment_date,
            total_purchases, total_payments.
        """
        db = Database()
        with db.get_session() as session:
            supplier = session.get(Supplier, supplier_id)
            if not supplier:
                return {}

            total_purchases = (
                session.query(func.coalesce(func.sum(SupplierLedgerEntry.amount), 0))
                .filter(
                    SupplierLedgerEntry.supplier_id == supplier_id,
                    SupplierLedgerEntry.entry_type == "PURCHASE",
                )
                .scalar()
            )

            total_payments = (
                session.query(func.coalesce(func.sum(func.abs(SupplierLedgerEntry.amount)), 0))
                .filter(
                    SupplierLedgerEntry.supplier_id == supplier_id,
                    SupplierLedgerEntry.entry_type == "PAYMENT",
                )
                .scalar()
            )

            last_payment = (
                session.query(SupplierLedgerEntry)
                .filter(
                    SupplierLedgerEntry.supplier_id == supplier_id,
                    SupplierLedgerEntry.entry_type == "PAYMENT",
                )
                .order_by(SupplierLedgerEntry.timestamp.desc())
                .first()
            )

            overdue_days = 0
            terms = supplier.payment_terms or 0
            if (supplier.current_payable or Decimal("0.00")) > Decimal("0.00") and terms > 0:
                entries = (
                    session.query(SupplierLedgerEntry)
                    .filter(SupplierLedgerEntry.supplier_id == supplier_id)
                    .order_by(SupplierLedgerEntry.timestamp.asc())
                    .all()
                )
                oldest = oldest_open_charge(
                    entries,
                    charge_types={"PURCHASE", "ADJUSTMENT"},
                    credit_types={"PAYMENT", "REFUND", "ADJUSTMENT", "CREDIT_NOTE"},
                )
                if oldest is not None:
                    overdue_days = max(0, (date.today() - oldest).days - terms)

            return {
                "current_payable": supplier.current_payable,
                "payment_terms": supplier.payment_terms,
                "last_payment_date": last_payment.timestamp if last_payment else None,
                "total_purchases": Decimal(str(total_purchases)),
                "total_payments": Decimal(str(total_payments)),
                "overdue_days": overdue_days,
            }
