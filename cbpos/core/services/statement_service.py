"""
Service for generating customer account statements.
"""

import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func

from cbpos.core.database import Database
from cbpos.core.models import Customer, CustomerLedgerEntry
from cbpos.core.services.base_receipt_builder import BaseReceiptBuilder
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.customer_credit_service import CustomerCreditService
from cbpos.core.utils.date_ranges import range_for
from cbpos.core.utils.formatters import format_currency
from cbpos.i18n import translate_in

logger = logging.getLogger(__name__)


class StatementService:
    """Generates structured statement data for display, thermal print, or PDF export."""

    @staticmethod
    def get_first_entry_date(customer_id: int) -> date | None:
        """Return the calendar date of the customer's earliest ledger entry, or None."""
        db = Database()
        with db.get_session() as session:
            first_ts = (
                session.query(func.min(CustomerLedgerEntry.timestamp))
                .filter(CustomerLedgerEntry.customer_id == customer_id)
                .scalar()
            )
            if first_ts is None:
                return None
            return first_ts.date() if isinstance(first_ts, datetime) else first_ts

    @staticmethod
    def classify_ledger_entries(
        entries: list[CustomerLedgerEntry],
        *,
        opening_balance: Decimal = Decimal("0"),
    ) -> dict[str, Any]:
        """Classify ledger entries once so screen and printed statements always agree."""
        total_debit = Decimal("0")
        total_credit = Decimal("0")
        total_sales = Decimal("0")
        total_payments = Decimal("0")
        net_adjustments = Decimal("0")

        if entries:
            effective_opening = entries[0].balance_after - entries[0].amount
            closing_balance = entries[-1].balance_after
        else:
            effective_opening = opening_balance
            closing_balance = opening_balance

        rows: list[dict[str, Any]] = []
        for entry in entries:
            if entry.amount > 0:
                total_debit += entry.amount
            else:
                total_credit += abs(entry.amount)

            if entry.entry_type in ("SALE", "OPENING"):
                total_sales += entry.amount
            elif entry.entry_type == "PAYMENT":
                total_payments += abs(entry.amount)
            else:
                # ADJUSTMENT, VOID, REFUND, etc.
                net_adjustments += entry.amount

            rows.append(
                {
                    "date": entry.timestamp,
                    "type": entry.entry_type,
                    "description": entry.reference_doc or entry.note or entry.entry_type,
                    "amount": entry.amount,
                    "debit": entry.amount if entry.amount > 0 else Decimal("0"),
                    "credit": abs(entry.amount) if entry.amount < 0 else Decimal("0"),
                    "balance": entry.balance_after,
                }
            )

        return {
            "opening_balance": effective_opening,
            "closing_balance": closing_balance,
            "total_debit": total_debit,
            "total_credit": total_credit,
            "total_sales": total_sales,
            "total_payments": total_payments,
            "net_adjustments": net_adjustments,
            "entries": rows,
        }

    @staticmethod
    def generate_statement(
        customer_id: int,
        date_from: datetime | date,
        date_to: datetime | date,
    ) -> dict[str, Any]:
        """
        Generate statement data for a customer within a date range.

        Args:
            customer_id: Customer ID.
            date_from: Start date.
            date_to: End date.

        Returns:
            Dictionary with customer info, entries, totals.
        """
        start_dt, end_dt = range_for(date_from, date_to)

        db = Database()
        with db.get_session() as session:
            customer = session.get(Customer, customer_id)
            if not customer:
                raise ValueError(f"Customer ID {customer_id} not found.")

            customer_data = {
                "id": customer.id,
                "name": customer.name,
                "phone": customer.phone,
                "current_debt": customer.current_debt,
                "credit_limit": customer.credit_limit,
            }
            session.expunge(customer)

        entries = CustomerCreditService.get_ledger(
            customer_id,
            date_from=start_dt,
            date_to=end_dt,
        )

        opening_fallback = Decimal("0")
        if not entries:
            # No transactions in period — find the last known balance before start date
            opening_fallback = StatementService._get_balance_before(db, customer_id, start_dt or datetime.min)

        classified = StatementService.classify_ledger_entries(entries, opening_balance=opening_fallback)

        return {
            "customer": customer_data,
            "period_from": start_dt if start_dt is not None else date_from,
            "period_to": end_dt if end_dt is not None else date_to,
            **classified,
            "shop_name": ConfigService.get("shop_name") or "CB POS",
        }

    @staticmethod
    def build_thermal_commands(
        statement_data: dict[str, Any],
        config_override: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Build ESC/POS commands directly from a classified ``generate_statement`` snapshot."""
        BaseReceiptBuilder._resolve_receipt_lang(config_override)
        lang = BaseReceiptBuilder._receipt_lang or "en"
        commands: list[dict[str, Any]] = []
        line_chars = BaseReceiptBuilder._append_header_block(commands, config_override)

        commands.append({"type": "text", "val": BaseReceiptBuilder._rt("statement"), "align": "center"})
        commands.append({"type": "feed", "lines": 1})

        customer = statement_data["customer"]
        commands.append(
            {"type": "text", "val": f"{BaseReceiptBuilder._rt('customer')}: {customer['name']}", "align": "left"}
        )
        if customer.get("phone"):
            commands.append(
                {"type": "text", "val": f"{BaseReceiptBuilder._rt('phone')}: {customer['phone']}", "align": "left"}
            )

        period_from = statement_data["period_from"]
        period_to = statement_data["period_to"]
        from_str = period_from.strftime("%Y-%m-%d")
        period_from_dt = period_from if isinstance(period_from, datetime) else datetime.combine(period_from, time.min)
        if isinstance(period_to, datetime):
            if period_to.time() == time.min and period_to > period_from_dt:
                to_date = (period_to - timedelta(days=1)).date()
            else:
                to_date = period_to.date()
        else:
            to_date = period_to
        to_str = to_date.strftime("%Y-%m-%d")
        period_text = translate_in(lang, "statement.period_range", **{"from": from_str, "to": to_str})
        commands.append({"type": "text", "val": f"{BaseReceiptBuilder._rt('period')}: {period_text}", "align": "left"})
        commands.append({"type": "text", "val": "-" * line_chars, "align": "center"})

        opening = statement_data["opening_balance"]
        commands.append(
            {
                "type": "text",
                "val": f"{BaseReceiptBuilder._rt('opening_balance')}: {format_currency(opening)}",
                "align": "left",
            }
        )
        commands.append({"type": "text", "val": "-" * line_chars, "align": "center"})

        for row in statement_data["entries"]:
            date_str = row["date"].strftime("%m/%d") if row.get("date") else ""
            doc = row.get("description") or row.get("type") or ""
            amount = row.get("amount")
            if amount is None:
                debit = row.get("debit", Decimal("0"))
                credit = row.get("credit", Decimal("0"))
                amount = debit if debit > 0 else -credit
            amount_text = f"+{amount:.2f}" if amount > 0 else f"{amount:.2f}"
            commands.append({"type": "text", "val": f"{date_str} {doc:<20} {amount_text}", "align": "left"})

        commands.append({"type": "text", "val": "-" * line_chars, "align": "center"})
        commands.append(
            {
                "type": "text",
                "val": f"{BaseReceiptBuilder._rt('total_sales')}: {format_currency(statement_data['total_sales'])}",
                "align": "right",
            }
        )
        commands.append(
            {
                "type": "text",
                "val": f"{BaseReceiptBuilder._rt('total_payments')}: {format_currency(statement_data['total_payments'])}",
                "align": "right",
            }
        )
        commands.append(
            {
                "type": "text",
                "val": translate_in(
                    lang,
                    "customer_statement.adjustments",
                    value=format_currency(statement_data["net_adjustments"]),
                ),
                "align": "right",
            }
        )

        commands.append({"type": "feed", "lines": 1})
        commands.append(
            {
                "type": "text",
                "val": f"{BaseReceiptBuilder._rt('closing_balance')}: {format_currency(statement_data['closing_balance'])}",
                "align": "right",
            }
        )

        commands.append({"type": "feed", "lines": 1})
        commands.append({"type": "text", "val": BaseReceiptBuilder._rt("thank_you"), "align": "center"})
        BaseReceiptBuilder._append_footer_text(commands, line_chars, config_override)
        BaseReceiptBuilder._append_branding(commands)
        BaseReceiptBuilder._append_cut(commands, config_override)
        return commands

    @staticmethod
    def _get_balance_before(db: Database, customer_id: int, date: datetime, session: Any = None) -> Decimal:
        """Get the last known balance before a given date."""
        return CustomerCreditService.balance_at(customer_id, date, session=session)
