import re
from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from cbpos.core.constants.status import DocumentStatus, PaymentMethodKind
from cbpos.core.database import Database
from cbpos.core.models import AuditLog, Sale
from cbpos.core.reports.base_report import (
    CATEGORY_AUDIT,
    CATEGORY_SALES,
    DATE,
    INT,
    MONEY,
    TEXT,
    BaseReport,
    report_columns,
)
from cbpos.core.reports.sale_filters import date_bounds, refund_documents, voided
from cbpos.core.reports.summary_helpers import _to_decimal, currency_str, kpi_card, percent_str, sum_decimal_col
from cbpos.core.services.payment_service import classify_method_name
from cbpos.core.utils.money import round_money
from cbpos.i18n import _t

_PAYMENT_KIND_LABELS: dict[str, str] = {
    PaymentMethodKind.CASH: "Cash",
    PaymentMethodKind.CARD: "Card",
    PaymentMethodKind.CREDIT: "Credit",
    PaymentMethodKind.QR: "QR Code",
    PaymentMethodKind.TRANSFER: "Bank Transfer",
    PaymentMethodKind.CHEQUE: "Cheque",
    PaymentMethodKind.OTHER: "Other",
}
if hasattr(PaymentMethodKind, "REFUND_LEGACY"):
    _PAYMENT_KIND_LABELS[PaymentMethodKind.REFUND_LEGACY] = "Refund"


def _doc_token_pattern(doc_no: str) -> re.Pattern[str]:
    """Build a boundary-aware regex matching ``doc_no`` as a whole token (Y25)."""
    return re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(doc_no) + r"(?![A-Za-z0-9_-])")


def _refund_document_scope(sale: Sale) -> str:
    """Compute a refund document's own scope relative to its original sale (Y24)."""
    orig = sale.refund_of_sale
    if orig is None:
        return _t("reports.scope_part")
    orig_items = [it for it in (orig.items or []) if (it.qty or Decimal("0")) > 0]
    rf_items = list(sale.items or [])
    if orig_items and rf_items and any(it.refund_of_item_id is not None for it in rf_items):
        returned_by_orig: dict[int, Decimal] = {}
        for it in rf_items:
            if it.refund_of_item_id is not None:
                returned_by_orig[it.refund_of_item_id] = returned_by_orig.get(it.refund_of_item_id, Decimal("0")) + abs(
                    it.qty or Decimal("0")
                )
        is_full = all(returned_by_orig.get(oit.id, Decimal("0")) >= (oit.qty or Decimal("0")) for oit in orig_items)
        return _t("reports.scope_full") if is_full else _t("reports.scope_part")

    orig_total = abs(orig.total_amount or Decimal("0"))
    if orig_total > Decimal("0") and abs(sale.total_amount or Decimal("0")) >= orig_total:
        return _t("reports.scope_full")
    return _t("reports.scope_part")


class VoidRefundReport(BaseReport):
    """All voided and refunded transactions with reasons and user."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "void_refund"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.void_refund")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_AUDIT

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range filter, defaulting to today."""
        return [
            {
                "name": "date_range",
                "type": "date_range",
                "label": _t("reports.filter_date_range"),
                "default_start": date.today(),
                "default_end": date.today(),
            }
        ]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so amounts right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Date": DATE,
                    "Document #": TEXT,
                    "Type": TEXT,
                    "Scope": TEXT,
                    "Original Receipt": TEXT,
                    "Amount": MONEY,
                    "User": TEXT,
                    "Approver": TEXT,
                    "Reason": TEXT,
                }
            ),
            "total_columns": [],
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Voided Value, Refunded Value, Total Exceptions."""
        if df is None or df.empty:
            return [
                kpi_card("voided_value", "reports.summary_voided_value", currency_str(0), "fa5s.ban", "DANGER"),
                kpi_card("refunded_value", "reports.summary_refunded_value", currency_str(0), "fa5s.undo", "WARNING"),
                kpi_card(
                    "total_exceptions", "reports.summary_total_exceptions", "0", "fa5s.exclamation-triangle", "ACCENT"
                ),
            ]
        void_label = _t("reports.type_void")
        refund_label = _t("reports.type_refund")
        voided_val = Decimal("0.00")
        refunded_val = Decimal("0.00")
        for _, row in df.iterrows():
            r_type = str(row.get("Type") or "")
            amt = _to_decimal(row.get("Amount"))
            if r_type in (void_label, "Void"):
                voided_val += abs(amt)
            elif r_type in (refund_label, "Refund"):
                refunded_val += abs(amt)
        return [
            kpi_card("voided_value", "reports.summary_voided_value", currency_str(voided_val), "fa5s.ban", "DANGER"),
            kpi_card(
                "refunded_value", "reports.summary_refunded_value", currency_str(refunded_val), "fa5s.undo", "WARNING"
            ),
            kpi_card(
                "total_exceptions",
                "reports.summary_total_exceptions",
                f"{len(df):,}",
                "fa5s.exclamation-triangle",
                "ACCENT",
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """List voided and completed refund documents within the date range, newest first.

        Includes original receipt, acting cashier, manager approver from AuditLog,
        translated type/scope, and negative amounts for refunds (#843).
        """
        date_range = filters.get("date_range", {})
        start_dt, end_dt = date_bounds(date_range)

        with Database().get_session() as session:
            query = (
                session.query(Sale)
                .options(
                    joinedload(Sale.user),
                    joinedload(Sale.refund_of_sale).joinedload(Sale.items),
                    joinedload(Sale.void_reason),
                    joinedload(Sale.items),
                )
                .filter(
                    or_(voided(), refund_documents()),
                )
            )

            if start_dt:
                query = query.filter(Sale.date >= start_dt)
            if end_dt:
                query = query.filter(Sale.date < end_dt)

            sales = query.order_by(Sale.date.desc()).all()

            if not sales:
                return pd.DataFrame(
                    columns=[
                        "Date",
                        "Document #",
                        "Type",
                        "Scope",
                        "Original Receipt",
                        "Amount",
                        "User",
                        "Approver",
                        "Reason",
                    ]
                )

            doc_numbers = list(dict.fromkeys(s.document_number for s in sales if s.document_number))
            token_patterns = {doc_no: _doc_token_pattern(doc_no) for doc_no in doc_numbers}
            doc_audits: dict[str, list[AuditLog]] = {}
            if doc_numbers:
                # Query in chunks of 100 to avoid SQLite expression tree limits
                chunk_size = 100
                audit_entries: list[AuditLog] = []
                for i in range(0, len(doc_numbers), chunk_size):
                    chunk = doc_numbers[i : i + chunk_size]
                    audit_entries.extend(
                        session.query(AuditLog)
                        .options(joinedload(AuditLog.user))
                        .filter(
                            AuditLog.action.in_(["VOID_SALE", "REFUND", "REFUND_TENDER_OVERRIDE", "OVERRIDE_AUTH"]),
                            or_(*[AuditLog.details.like(f"%{doc_no}%") for doc_no in chunk]),
                        )
                        .order_by(AuditLog.id.asc())
                        .all()
                    )

                for audit in audit_entries:
                    details = audit.details or ""
                    for doc_no, pat in token_patterns.items():
                        if pat.search(details):
                            doc_audits.setdefault(doc_no, []).append(audit)

            data = []
            for sale in sales:
                is_void = sale.status == DocumentStatus.VOID
                doc_no = sale.document_number or ""
                matching_audits = doc_audits.get(doc_no, [])

                # 1. Type
                doc_type = _t("reports.type_void") if is_void else _t("reports.type_refund")

                # 2. Scope (per-document scope, independent of later refunds: Y24)
                scope = "-" if is_void else _refund_document_scope(sale)

                # 3. Original receipt
                orig_receipt = (
                    sale.refund_of_sale.document_number
                    if (sale.refund_of_sale and sale.refund_of_sale.document_number)
                    else "-"
                )

                # 4. Amount (negative for refunds)
                amount = sale.total_amount or Decimal(0)
                if not is_void:
                    amount = -abs(amount)

                # 5. Acting user
                user_name = sale.user.username if sale.user else ""

                # 6. Approver
                approver = None
                primary_actions = ["VOID_SALE"] if is_void else ["REFUND"]
                for audit in matching_audits:
                    if audit.action in primary_actions and audit.user and audit.user.username:
                        approver = audit.user.username
                        break
                if not approver:
                    for audit in matching_audits:
                        if audit.user and audit.user.username:
                            approver = audit.user.username
                            break
                if not approver:
                    approver = user_name

                # 7. Reason
                reason = ""
                if is_void:
                    if sale.void_reason and sale.void_reason.description:
                        reason = sale.void_reason.description
                else:
                    item_reasons = [it.refund_reason for it in sale.items if it.refund_reason]
                    if item_reasons:
                        reason = ", ".join(dict.fromkeys(item_reasons))

                if not reason:
                    for audit in matching_audits:
                        details = audit.details or ""
                        if "Reason:" in details:
                            match = re.search(r"Reason:\s*([^.]+)", details)
                            if match:
                                reason = match.group(1).strip()
                                break
                            else:
                                reason = details.split("Reason:", 1)[1].strip()
                                break

                data.append(
                    {
                        "Date": sale.date.strftime("%Y-%m-%d %H:%M") if sale.date else "",
                        "Document #": doc_no,
                        "Type": doc_type,
                        "Scope": scope,
                        "Original Receipt": orig_receipt,
                        "Amount": amount,
                        "User": user_name,
                        "Approver": approver,
                        "Reason": reason,
                    }
                )

            return pd.DataFrame(data)


class PaymentMethodSummaryReport(BaseReport):
    """Breakdown of sales by payment method for a given period."""

    @property
    def id(self) -> str:
        """Report identifier."""
        return "payment_method_summary"

    @property
    def name(self) -> str:
        """Display name."""
        return _t("reports.payment_method_summary")

    @property
    def category(self) -> str:
        """Report category."""
        return CATEGORY_SALES

    def get_filter_definitions(self) -> list[dict[str, Any]]:
        """Date range filter, defaulting to today."""
        return [
            {
                "name": "date_range",
                "type": "date_range",
                "label": _t("reports.filter_date_range"),
                "default_start": date.today(),
                "default_end": date.today(),
            }
        ]

    def get_render_hints(self) -> dict[str, Any]:
        """Declare column types so counts and money right-align with separators."""
        return {
            "columns": report_columns(
                {
                    "Payment Method": TEXT,
                    "Transactions": INT,
                    "Total Amount": MONEY,
                }
            )
        }

    def get_summary(self, df: pd.DataFrame) -> list[dict[str, Any]]:
        """KPI summary cards: Total Collected, Cash Share %, Non-Cash Share %."""
        if df is None or df.empty:
            return [
                kpi_card(
                    "total_collected", "reports.summary_total_sales", currency_str(0), "fa5s.money-bill-wave", "SUCCESS"
                ),
                kpi_card("cash_share", "reports.summary_cash_share", "0.00%", "fa5s.coins", "ACCENT"),
                kpi_card("non_cash_share", "reports.summary_non_cash_share", "0.00%", "fa5s.credit-card", "WARNING"),
            ]
        total = sum_decimal_col(df, "Total Amount")
        if "cash_total" in df.attrs:
            cash = round_money(df.attrs["cash_total"])
        else:
            cash_label = _PAYMENT_KIND_LABELS[PaymentMethodKind.CASH]
            cash = Decimal("0.00")
            for _, row in df.iterrows():
                if str(row.get("Payment Method") or "") == cash_label:
                    cash += _to_decimal(row.get("Total Amount"))
        if total > 0:
            cash_pct = round_money((cash / total) * Decimal("100"))
            non_cash_pct = Decimal("100.00") - cash_pct
        else:
            cash_pct = Decimal("0.00")
            non_cash_pct = Decimal("0.00")
        return [
            kpi_card(
                "total_collected", "reports.summary_total_sales", currency_str(total), "fa5s.money-bill-wave", "SUCCESS"
            ),
            kpi_card("cash_share", "reports.summary_cash_share", percent_str(cash_pct), "fa5s.coins", "ACCENT"),
            kpi_card(
                "non_cash_share",
                "reports.summary_non_cash_share",
                percent_str(non_cash_pct),
                "fa5s.credit-card",
                "WARNING",
            ),
        ]

    def generate(self, filters: dict[str, Any]) -> pd.DataFrame:
        """Sum distinct sale count and total amount per posted method kind (Y22, Y23).

        Legacy rows missing ``method_kind`` fall back to ``classify_method_name(payment_method)``.
        """
        from cbpos.core.models import SalePayment

        date_range = filters.get("date_range", {})
        start_dt, end_dt = date_bounds(date_range)

        with Database().get_session() as session:
            stmt = (
                select(
                    SalePayment.method_kind,
                    SalePayment.payment_method,
                    SalePayment.sale_id,
                    SalePayment.amount,
                )
                .join(Sale, SalePayment.sale_id == Sale.id)
                .where(Sale.status == DocumentStatus.COMPLETED)
            )

            if start_dt:
                stmt = stmt.where(Sale.date >= start_dt)
            if end_dt:
                stmt = stmt.where(Sale.date < end_dt)

            rows = session.execute(stmt).all()

            sale_ids_by_kind: dict[str, set[int]] = {}
            totals_by_kind: dict[str, Decimal] = {}
            for row in rows:
                raw_kind = (row.method_kind or "").strip().upper()
                kind = raw_kind if raw_kind in _PAYMENT_KIND_LABELS else classify_method_name(row.payment_method)
                sale_ids_by_kind.setdefault(kind, set()).add(row.sale_id)
                totals_by_kind[kind] = totals_by_kind.get(kind, Decimal("0.00")) + round_money(
                    row.amount or Decimal("0.00")
                )

            sorted_kinds = sorted(totals_by_kind.items(), key=lambda entry: entry[1], reverse=True)
            data = [
                {
                    "Payment Method": _PAYMENT_KIND_LABELS.get(kind, str(kind)),
                    "Transactions": len(sale_ids_by_kind.get(kind, set())),
                    "Total Amount": total,
                }
                for kind, total in sorted_kinds
            ]

            df = pd.DataFrame(data, columns=["Payment Method", "Transactions", "Total Amount"])
            df.attrs["cash_total"] = totals_by_kind.get(PaymentMethodKind.CASH, Decimal("0.00"))
            return df
