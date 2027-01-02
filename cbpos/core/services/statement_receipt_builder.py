"""Customer statement receipt builder — generates receipt commands for credit statements."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from cbpos.core.services.base_receipt_builder import BaseReceiptBuilder
from cbpos.core.utils.formatters import format_currency
from cbpos.i18n import translate_in

if TYPE_CHECKING:
    from cbpos.core.models import Customer, CustomerLedgerEntry


class StatementReceiptBuilder(BaseReceiptBuilder):
    """Builds receipt commands for customer credit statements."""

    @classmethod
    def build_from_statement(
        cls,
        statement_data: dict[str, Any],
        config_override: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Build ESC/POS commands directly from a classified ``generate_statement`` snapshot."""
        cls._resolve_receipt_lang(config_override)
        lang = cls._receipt_lang or "en"
        commands: list[dict[str, Any]] = []

        line_chars = cls._append_header_block(commands, config_override)

        # Title
        commands.append({"type": "text", "val": cls._rt("statement"), "align": "center"})
        commands.append({"type": "feed", "lines": 1})

        # Customer Info
        customer = statement_data["customer"]
        commands.append({"type": "text", "val": f"{cls._rt('customer')}: {customer['name']}", "align": "left"})
        if customer.get("phone"):
            commands.append({"type": "text", "val": f"{cls._rt('phone')}: {customer['phone']}", "align": "left"})

        # Period
        period_from = statement_data["period_from"]
        period_to = statement_data["period_to"]
        from_str = period_from.strftime("%Y-%m-%d")
        period_from_dt = period_from if isinstance(period_from, datetime) else datetime.combine(period_from, time.min)
        if isinstance(period_to, datetime):
            if period_to.time() == time.min and period_to > period_from_dt:
                to_date = (period_to - timedelta(days=1)).date()
            else:
                to_date = period_to.date()
        elif isinstance(period_to, date):
            to_date = period_to
        else:
            to_date = period_to
        to_str = to_date.strftime("%Y-%m-%d")

        period_text = translate_in(lang, "statement.period_range", **{"from": from_str, "to": to_str})
        commands.append({"type": "text", "val": f"{cls._rt('period')}: {period_text}", "align": "left"})
        commands.append({"type": "text", "val": "-" * line_chars, "align": "center"})

        # Opening Balance
        opening = statement_data["opening_balance"]
        commands.append(
            {"type": "text", "val": f"{cls._rt('opening_balance')}: {format_currency(opening)}", "align": "left"}
        )
        commands.append({"type": "text", "val": "-" * line_chars, "align": "center"})

        # Classified Rows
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

        # Classified Totals (matching visible CustomerStatementDialog)
        commands.append(
            {
                "type": "text",
                "val": f"{cls._rt('total_sales')}: {format_currency(statement_data['total_sales'])}",
                "align": "right",
            }
        )
        commands.append(
            {
                "type": "text",
                "val": f"{cls._rt('total_payments')}: {format_currency(statement_data['total_payments'])}",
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

        # Closing Balance
        closing = statement_data["closing_balance"]
        commands.append({"type": "feed", "lines": 1})
        commands.append(
            {"type": "text", "val": f"{cls._rt('closing_balance')}: {format_currency(closing)}", "align": "right"}
        )

        # Footer
        commands.append({"type": "feed", "lines": 1})
        commands.append({"type": "text", "val": cls._rt("thank_you"), "align": "center"})
        cls._append_footer_text(commands, line_chars, config_override)
        cls._append_branding(commands)
        cls._append_cut(commands, config_override)

        return commands

    @classmethod
    def build_customer_statement(
        cls,
        customer: "Customer",
        entries: list["CustomerLedgerEntry"],
        period_from: datetime,
        period_to: datetime,
        config_override: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Generates receipt commands for a customer credit statement using the same
        classified rows and totals as the visible statement dialog.

        Args:
            customer: The Customer model instance.
            entries: List of CustomerLedgerEntry objects.
            period_from: Statement start date.
            period_to: Statement end date.
            config_override: Optional dictionary to override ConfigService values.
        """
        from cbpos.core.services.statement_service import StatementService

        opening_fallback = Decimal("0.00")
        if not entries:
            from cbpos.core.services.customer_credit_service import CustomerCreditService

            opening_fallback = CustomerCreditService.balance_at(customer.id, period_from)

        classified = StatementService.classify_ledger_entries(entries, opening_balance=opening_fallback)
        statement_data = {
            "customer": {
                "id": customer.id,
                "name": customer.name,
                "phone": customer.phone,
            },
            "period_from": period_from,
            "period_to": period_to,
            **classified,
        }
        return cls.build_from_statement(statement_data, config_override=config_override)
