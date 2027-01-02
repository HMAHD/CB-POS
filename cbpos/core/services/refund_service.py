"""
Refund Service — deep module for partial and full item-level refunds (#812).

Handles:
- Line-level refundable queries and quantity validations
- Proportional bill discount and loyalty redemption allocation
- Proportional VAT/SSCL calculations with remainder rule on final refunds
- Tender allocation across original payment kinds (OTHER -> CASH)
- Manager tender override to CASH or CUSTOMER_CREDIT with auditing
- Stock RETURN movements (skipping service items)
- Atomic ledger adjustments and loyalty reversals
- Derived refund states ("NONE", "PARTIAL", "FULL") for sale history lists
"""

import logging
import math
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, joinedload, lazyload, selectinload

from cbpos.core.constants.permissions import Permissions
from cbpos.core.constants.status import (
    DocumentStatus,
    MovementType,
    PaymentMethodKind,
    PaymentMethodType,
    ShiftStatus,
)
from cbpos.core.database import Database
from cbpos.core.interfaces.transaction_peripherals import RefundCompleted, TransactionPeripherals
from cbpos.core.models import (
    AuditLog,
    LoyaltyLedgerEntry,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    Shift,
    User,
)
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.customer_credit_service import CustomerCreditService
from cbpos.core.services.loyalty_service import LoyaltyService
from cbpos.core.services.payment_service import classify_method_name
from cbpos.core.services.tax_service import TaxService
from cbpos.core.services.transaction_service import TransactionService
from cbpos.core.utils.formatters import format_currency
from cbpos.core.utils.money import round_money, round_qty

logger = logging.getLogger(__name__)


@dataclass
class RefundLineRequest:
    """Request to refund a specific quantity of a sold line item."""

    sale_item_id: int
    qty: Decimal
    reason: str | None = None
    selected_serials: list[str | None] | None = None

    def __post_init__(self):
        if not isinstance(self.qty, Decimal):
            self.qty = Decimal(str(self.qty))
        if self.selected_serials is not None:
            self.selected_serials = ["" if s is None else str(s).strip().upper() for s in self.selected_serials]


@dataclass
class RefundableLine:
    """Available remaining line item details for refund selection."""

    sale_item_id: int
    product_id: int
    product_name: str
    sold_qty: Decimal
    refunded_qty: Decimal
    remaining_qty: Decimal
    line_refund_value_per_unit: Decimal
    subtotal: Decimal
    is_service: bool = False
    is_weighed: bool = False
    covered_item_id: int | None = None
    is_warranty_plan: bool = False


@dataclass
class TenderRefundItem:
    """Amount allocated to a specific tender method upon refund."""

    payment_method: str
    kind: str
    amount: Decimal
    note: str | None = None


@dataclass
class RefundPreviewLine:
    """Preview of an individual line's calculated refund value."""

    sale_item_id: int
    product_name: str
    qty: Decimal
    refund_value: Decimal
    reason: str | None = None


@dataclass
class RefundPreview:
    """Computed preview of totals, tax breakdown, and tender allocation."""

    lines: list[RefundPreviewLine]
    total_refund_amount: Decimal
    refund_vat: Decimal
    refund_sscl: Decimal
    refund_net: Decimal
    tenders: list[TenderRefundItem]
    is_full_refund: bool
    taxable_amount: Decimal = Decimal("0.00")
    vat_exempt_amount: Decimal = Decimal("0.00")
    sscl_base: Decimal = Decimal("0.00")
    prev_refund_totals: Decimal = Decimal("0.00")


@dataclass
class RefundResult:
    """Result of an executed refund transaction."""

    refund_sale_id: int
    refund_document_number: str
    total_refund_amount: Decimal
    refund_sale: Sale
    tenders: list[TenderRefundItem]
    voucher: list[dict] | None = None


@contextmanager
def _session_scope(session: Session | None = None):
    if session is not None:
        yield session
    else:
        db = Database()
        with db.get_session() as s:
            yield s


class RefundService:
    """Deep module managing the refund and return life cycle."""

    @staticmethod
    def refundable_lines(sale_id: int, session: Session | None = None) -> list[RefundableLine]:
        """Return all refundable line items for a sale."""
        if session is not None:
            return RefundService._get_refundable_lines(session, sale_id)
        db = Database()
        with db.get_session() as s:
            return RefundService._get_refundable_lines(s, sale_id)

    @staticmethod
    def _allocate_sale_item_net_values(sale: Sale, orig_items: list[SaleItem]) -> dict[int, Decimal]:
        """Deterministically allocate sale net total cents across original lines once (D11)."""
        if not orig_items:
            return {}
        # Sort by SaleItem.id so PostgreSQL MVCC tuple order never alters tie-breaks
        sorted_items = sorted(orig_items, key=lambda it: (it.id is None, it.id or 0))
        subtotals = [it.subtotal for it in sorted_items]
        total_orig_subtotals = sum(subtotals, Decimal("0.00"))
        if total_orig_subtotals <= Decimal("0.00"):
            return {it.id: Decimal("0.00") for it in sorted_items}
        if sale.total_amount <= total_orig_subtotals:
            net_values = TaxService.distribute_bill_discount(subtotals, total_orig_subtotals - sale.total_amount)
        else:
            net_values = TaxService.allocate_proportional(sale.total_amount, subtotals)
        return {it.id: net_values[i] for i, it in enumerate(sorted_items)}

    @staticmethod
    def get_active_serials_by_sale_item(
        sale_item_ids: list[int], session: Session | None = None
    ) -> dict[int, list[str]]:
        """Bulk-fetch active warranty serial numbers grouped by sale_item_id (OPT-48)."""
        unique_ids = [int(i) for i in dict.fromkeys(sale_item_ids) if i is not None]
        if not unique_ids:
            return {}

        from cbpos.core.models import Warranty

        def _fetch(s: Session) -> dict[int, list[str]]:
            stmt = (
                select(Warranty.sale_item_id, Warranty.plan_sale_item_id, Warranty.serial_number)
                .where(
                    Warranty.sale_item_id.in_(unique_ids),
                    Warranty.status == "ACTIVE",
                )
                .order_by(Warranty.sale_item_id.asc(), Warranty.unit_index.asc())
            )
            base_rows: dict[int, list[str]] = {}
            standalone_rows: dict[int, list[str]] = {}
            for sale_item_id, plan_sale_item_id, serial in s.execute(stmt).all():
                clean = str(serial).strip().upper() if serial and str(serial).strip() else ""
                if plan_sale_item_id is None:
                    base_rows.setdefault(sale_item_id, []).append(clean)
                else:
                    standalone_rows.setdefault(sale_item_id, []).append(clean)

            grouped: dict[int, list[str]] = {}
            for sale_item_id in unique_ids:
                slots = base_rows.get(sale_item_id) or standalone_rows.get(sale_item_id) or []
                if any(slots):
                    grouped[sale_item_id] = slots
            return grouped

        if session is not None:
            return _fetch(session)
        db = Database()
        with db.get_session() as s:
            return _fetch(s)

    @staticmethod
    def _get_refundable_lines(session: Session, sale_id: int) -> list[RefundableLine]:
        sale = session.get(Sale, sale_id, options=[joinedload(Sale.items).joinedload(SaleItem.product)])
        if not sale or sale.status == DocumentStatus.VOID or sale.payment_method == "REFUND" or sale.refund_of_sale_id:
            return []

        # Check if sale has legacy full refund where items had refunded_qty == 0
        has_legacy_refund = session.query(Sale.id).filter(Sale.refund_of_sale_id == sale.id).first() is not None

        # Deterministic integer-cent net allocation per original line (D11)
        orig_items = sorted((it for it in sale.items if it.qty > 0), key=lambda it: (it.id is None, it.id or 0))
        total_refunded_qty = sum((it.refunded_qty or Decimal("0.000")) for it in orig_items)
        is_legacy_full_refund = has_legacy_refund and total_refunded_qty == Decimal("0.000")
        line_net_map = RefundService._allocate_sale_item_net_values(sale, orig_items)

        lines: list[RefundableLine] = []
        for item in orig_items:
            product = item.product
            product_name = (
                product.get_display_name()
                if product and hasattr(product, "get_display_name")
                else (product.name_en if product else f"Item #{item.id}")
            )
            is_service = bool(product.is_service) if product else False
            is_weighed = bool(getattr(product, "is_weighted", False)) if product else False
            is_plan = bool(getattr(product, "is_warranty_plan", False)) if product else False

            line_net = line_net_map.get(item.id, Decimal("0.00"))
            unit_refund = (line_net / item.qty) if item.qty > Decimal("0") else Decimal("0.00")
            item_ref_qty = item.refunded_qty or Decimal("0.000")
            if is_legacy_full_refund:
                item_ref_qty = item.qty
            rem_qty = max(Decimal("0.000"), item.qty - item_ref_qty)

            lines.append(
                RefundableLine(
                    sale_item_id=item.id,
                    product_id=item.product_id,
                    product_name=product_name,
                    sold_qty=round_qty(item.qty),
                    refunded_qty=round_qty(item_ref_qty),
                    remaining_qty=round_qty(rem_qty),
                    line_refund_value_per_unit=unit_refund,
                    subtotal=item.subtotal,
                    is_service=is_service,
                    is_weighed=is_weighed,
                    covered_item_id=item.covered_item_id,
                    is_warranty_plan=is_plan,
                )
            )
        return lines

    @staticmethod
    def preview(
        sale_id: int,
        lines: list[RefundLineRequest],
        tender_override: str | None = None,
        override_reason: str | None = None,
        session: Session | None = None,
    ) -> RefundPreview:
        """Preview refund calculations (amounts, taxes, and tender allocation) without saving."""
        if session is not None:
            return RefundService._compute_preview(session, sale_id, lines, tender_override, override_reason)
        db = Database()
        with db.get_session() as s:
            return RefundService._compute_preview(s, sale_id, lines, tender_override, override_reason)

    @staticmethod
    def _compute_preview(
        session: Session,
        sale_id: int,
        lines: list[RefundLineRequest],
        tender_override: str | None = None,
        override_reason: str | None = None,
    ) -> RefundPreview:
        sale = session.get(
            Sale,
            sale_id,
            options=[
                joinedload(Sale.items).joinedload(SaleItem.product),
                joinedload(Sale.items).lazyload(SaleItem.warranties),
                joinedload(Sale.payments),
                lazyload(Sale.warranties),
            ],
            populate_existing=True,
        )
        if not sale:
            raise ValueError("sale_not_found")
        if sale.status == DocumentStatus.VOID:
            raise ValueError("sale_void")
        if sale.payment_method == "REFUND" or sale.refund_of_sale_id is not None:
            raise ValueError("is_refund_document")
        if not lines:
            if not sale.items:
                prev_refunds = session.query(Sale).filter(Sale.refund_of_sale_id == sale.id).all()
                if prev_refunds:
                    raise ValueError("qty_exceeds_remaining")
                total_val = sale.total_amount
                tenders = RefundService._allocate_tenders(sale, total_val, tender_override, override_reason)
                return RefundPreview(
                    lines=[],
                    total_refund_amount=total_val,
                    refund_vat=sale.tax_vat or Decimal("0.00"),
                    refund_sscl=sale.tax_sscl or Decimal("0.00"),
                    refund_net=sale.net_revenue
                    or (total_val - (sale.tax_vat or Decimal("0.00")) - (sale.tax_sscl or Decimal("0.00"))),
                    tenders=tenders,
                    is_full_refund=True,
                    taxable_amount=sale.taxable_amount or Decimal("0.00"),
                    vat_exempt_amount=sale.vat_exempt_amount or Decimal("0.00"),
                    sscl_base=sale.sscl_base or Decimal("0.00"),
                )
            raise ValueError("no_lines")

        # Previous refunds of this sale — single query with payments & items (OPT-11, D11-D13, R18)
        prev_refunds = (
            session.query(Sale)
            .filter(Sale.refund_of_sale_id == sale.id)
            .options(
                joinedload(Sale.payments),
                joinedload(Sale.items).lazyload(SaleItem.warranties),
                lazyload(Sale.warranties),
            )
            .all()
        )
        # Deduplicate ORM rows when collection joinedloads multiply rows
        prev_refunds = list({r.id: r for r in prev_refunds}.values())
        prev_totals = sum((abs(r.total_amount) for r in prev_refunds), Decimal("0.00"))
        orig_items = sorted((it for it in sale.items if it.qty > 0), key=lambda it: (it.id is None, it.id or 0))
        total_refunded_qty = sum((it.refunded_qty or Decimal("0.000")) for it in orig_items)
        is_legacy_full_refund = bool(prev_refunds) and total_refunded_qty == Decimal("0.000")
        if is_legacy_full_refund:
            raise ValueError("qty_exceeds_remaining")

        items_map = {it.id: it for it in orig_items}
        line_net_map = RefundService._allocate_sale_item_net_values(sale, orig_items)
        prev_line_refunded: dict[int, Decimal] = {}
        for prev in prev_refunds:
            for prev_item in prev.items or []:
                if prev_item.refund_of_item_id is not None:
                    prev_line_refunded[prev_item.refund_of_item_id] = prev_line_refunded.get(
                        prev_item.refund_of_item_id, Decimal("0.00")
                    ) + abs(prev_item.subtotal or Decimal("0.00"))

        req_qtys: dict[int, Decimal] = {}
        for req in lines:
            if req.qty <= Decimal("0"):
                raise ValueError("qty_not_positive")
            if req.sale_item_id not in items_map:
                raise ValueError(f"item_not_found: {req.sale_item_id}")
            orig = items_map[req.sale_item_id]
            current_refunded = orig.refunded_qty or Decimal("0.000")
            remaining = orig.qty - current_refunded
            if req.qty > remaining:
                raise ValueError("qty_exceeds_remaining")
            req_qtys[req.sale_item_id] = req_qtys.get(req.sale_item_id, Decimal("0.000")) + req.qty
            if req_qtys[req.sale_item_id] > remaining:
                raise ValueError("qty_exceeds_remaining")

        # Determine if this refund completes all remaining quantities on the entire sale
        is_final_refund = all(
            (req_qtys.get(it.id, Decimal("0.000")) + (it.refunded_qty or Decimal("0.000"))) >= it.qty
            for it in orig_items
        )

        # Calculate line refund values cumulatively within each line's allocated net value (D11)
        preview_lines: list[RefundPreviewLine] = []
        raw_values: list[Decimal] = []
        running_qty_by_item: dict[int, Decimal] = {it.id: (it.refunded_qty or Decimal("0.000")) for it in orig_items}
        running_val_by_item: dict[int, Decimal] = dict(prev_line_refunded)

        for req in lines:
            orig = items_map[req.sale_item_id]
            line_net_total = line_net_map.get(orig.id, Decimal("0.00"))
            already_val = running_val_by_item.get(orig.id, Decimal("0.00"))
            new_qty = running_qty_by_item[orig.id] + req.qty
            remaining_line_val = max(Decimal("0.00"), line_net_total - already_val)

            if orig.qty <= Decimal("0") or remaining_line_val <= Decimal("0.00"):
                line_val = Decimal("0.00")
            elif new_qty >= orig.qty:
                line_val = remaining_line_val
            else:
                cum_target = round_money(line_net_total * new_qty / orig.qty)
                line_val = max(Decimal("0.00"), min(cum_target - already_val, remaining_line_val))

            running_qty_by_item[orig.id] = new_qty
            running_val_by_item[orig.id] = already_val + line_val
            raw_values.append(line_val)

        # Bound total refund strictly by remaining unrefunded sale money (D11, G05)
        remaining_sale_money = max(Decimal("0.00"), sale.total_amount - prev_totals)
        if is_final_refund:
            total_value = remaining_sale_money
            delta = total_value - sum(raw_values, Decimal("0.00"))
            if raw_values and delta != Decimal("0.00"):
                if delta > Decimal("0.00"):
                    raw_values[-1] += delta
                else:
                    to_trim = -delta
                    for idx in range(len(raw_values) - 1, -1, -1):
                        if to_trim <= Decimal("0.00"):
                            break
                        cut = min(raw_values[idx], to_trim)
                        raw_values[idx] -= cut
                        to_trim -= cut
        else:
            raw_total = sum(raw_values, Decimal("0.00"))
            if raw_total > remaining_sale_money:
                to_trim = raw_total - remaining_sale_money
                for idx in range(len(raw_values) - 1, -1, -1):
                    if to_trim <= Decimal("0.00"):
                        break
                    cut = min(raw_values[idx], to_trim)
                    raw_values[idx] -= cut
                    to_trim -= cut
                total_value = remaining_sale_money
            else:
                total_value = raw_total

        for i, req in enumerate(lines):
            orig = items_map[req.sale_item_id]
            prod = orig.product
            prod_name = (
                prod.get_display_name()
                if prod and hasattr(prod, "get_display_name")
                else (prod.name_en if prod else f"Item #{orig.id}")
            )
            preview_lines.append(
                RefundPreviewLine(
                    sale_item_id=req.sale_item_id,
                    product_name=prod_name,
                    qty=round_qty(req.qty),
                    refund_value=raw_values[i],
                    reason=req.reason,
                )
            )

        # Taxes: line-level facts or historical fallback, plus remainder rule on final refund (D24, #797)
        taxable_amt = Decimal("0.00")
        exempt_amt = Decimal("0.00")
        sscl_base_amt = Decimal("0.00")

        if sale.total_amount > Decimal("0.00") and total_value > Decimal("0.00"):
            has_line_facts = all(
                items_map[req.sale_item_id].vat_exempt is not None
                and items_map[req.sale_item_id].sscl_exempt is not None
                for req in lines
            )

            if has_line_facts:
                vat_r = (sale.vat_rate if sale.vat_rate is not None else Decimal("18.00")) / Decimal("100")
                sscl_r = (sale.sscl_rate if sale.sscl_rate is not None else Decimal("2.50")) / Decimal("100")
                sscl_t = (sale.sscl_turnover_pct if sale.sscl_turnover_pct is not None else Decimal("50.00")) / Decimal(
                    "100"
                )
                is_vat_reg = (
                    sale.vat_registered if sale.vat_registered is not None else (sale.tax_vat and sale.tax_vat > 0)
                )
                is_sscl_reg = sale.sscl_registered if sale.sscl_registered is not None else is_vat_reg

                vat_acc = Decimal("0.00")
                sscl_acc = Decimal("0.00")
                for i, req in enumerate(lines):
                    orig = items_map[req.sale_item_id]
                    line_val = raw_values[i]
                    if orig.vat_exempt:
                        exempt_amt += line_val
                    else:
                        taxable_amt += line_val
                        if is_vat_reg:
                            vat_acc += round_money(line_val * vat_r / (Decimal("1") + vat_r))

                    if not orig.sscl_exempt and is_sscl_reg:
                        if is_vat_reg and not orig.vat_exempt:
                            base = line_val / (Decimal("1") + vat_r)
                        else:
                            base = line_val
                        sscl_base_amt += base
                        sscl_acc += round_money(base * sscl_t * sscl_r)

                prev_vat = sum((abs(r.tax_vat or Decimal("0.00")) for r in prev_refunds), Decimal("0.00"))
                prev_sscl = sum((abs(r.tax_sscl or Decimal("0.00")) for r in prev_refunds), Decimal("0.00"))
                rem_vat = max(Decimal("0.00"), (sale.tax_vat or Decimal("0.00")) - prev_vat)
                rem_sscl = max(Decimal("0.00"), (sale.tax_sscl or Decimal("0.00")) - prev_sscl)
                if is_final_refund:
                    refund_vat = rem_vat
                    refund_sscl = rem_sscl
                else:
                    refund_vat = min(vat_acc, rem_vat)
                    refund_sscl = min(sscl_acc, rem_sscl)
                refund_net = total_value - refund_vat - refund_sscl
            else:
                # Historical fallback: value-proportional
                prev_vat = sum((abs(r.tax_vat or Decimal("0.00")) for r in prev_refunds), Decimal("0.00"))
                prev_sscl = sum((abs(r.tax_sscl or Decimal("0.00")) for r in prev_refunds), Decimal("0.00"))
                rem_vat = max(Decimal("0.00"), (sale.tax_vat or Decimal("0.00")) - prev_vat)
                rem_sscl = max(Decimal("0.00"), (sale.tax_sscl or Decimal("0.00")) - prev_sscl)
                if is_final_refund:
                    refund_vat = rem_vat
                    refund_sscl = rem_sscl
                    refund_net = total_value - refund_vat - refund_sscl
                else:
                    refund_vat = min(
                        round_money((sale.tax_vat or Decimal("0.00")) * total_value / sale.total_amount),
                        rem_vat,
                    )
                    refund_sscl = min(
                        round_money((sale.tax_sscl or Decimal("0.00")) * total_value / sale.total_amount),
                        rem_sscl,
                    )
                    refund_net = total_value - refund_vat - refund_sscl

                if sale.taxable_amount is not None:
                    if is_final_refund:
                        prev_taxable = sum(
                            (abs(r.taxable_amount or Decimal("0.00")) for r in prev_refunds), Decimal("0.00")
                        )
                        prev_exempt = sum(
                            (abs(r.vat_exempt_amount or Decimal("0.00")) for r in prev_refunds), Decimal("0.00")
                        )
                        prev_sscl_base = sum(
                            (abs(r.sscl_base or Decimal("0.00")) for r in prev_refunds), Decimal("0.00")
                        )
                        taxable_amt = max(Decimal("0.00"), sale.taxable_amount - prev_taxable)
                        exempt_amt = max(Decimal("0.00"), (sale.vat_exempt_amount or Decimal("0.00")) - prev_exempt)
                        sscl_base_amt = max(Decimal("0.00"), (sale.sscl_base or Decimal("0.00")) - prev_sscl_base)
                    else:
                        taxable_amt = round_money(sale.taxable_amount * total_value / sale.total_amount)
                        exempt_amt = round_money(
                            (sale.vat_exempt_amount or Decimal("0.00")) * total_value / sale.total_amount
                        )
                        sscl_base_amt = round_money(
                            (sale.sscl_base or Decimal("0.00")) * total_value / sale.total_amount
                        )
                else:
                    taxable_amt = total_value if (sale.tax_vat and sale.tax_vat > 0) else Decimal("0.00")
        else:
            refund_vat = Decimal("0.00")
            refund_sscl = Decimal("0.00")
            refund_net = Decimal("0.00")

        # Guard: cannot refund taxes that were not charged on the original sale
        if (sale.tax_vat or Decimal("0.00")) == Decimal("0.00"):
            refund_vat = Decimal("0.00")
        if (sale.tax_sscl or Decimal("0.00")) == Decimal("0.00"):
            refund_sscl = Decimal("0.00")
        refund_net = total_value - refund_vat - refund_sscl

        # Tender allocation (cumulative per original payment method identity: D12, D13, R18)
        tenders = RefundService._allocate_tenders(
            sale, total_value, tender_override, override_reason, prev_refunds=prev_refunds
        )

        return RefundPreview(
            lines=preview_lines,
            total_refund_amount=total_value,
            refund_vat=refund_vat,
            refund_sscl=refund_sscl,
            refund_net=refund_net,
            tenders=tenders,
            is_full_refund=is_final_refund,
            taxable_amount=round_money(taxable_amt),
            vat_exempt_amount=round_money(exempt_amt),
            sscl_base=round_money(sscl_base_amt),
            prev_refund_totals=prev_totals,
        )

    @staticmethod
    def _allocate_tenders(
        sale: Sale,
        total_value: Decimal,
        tender_override: str | None = None,
        override_reason: str | None = None,
        prev_refunds: list[Sale] | None = None,
    ) -> list[TenderRefundItem]:
        """Allocate refund amount across original payment methods within remaining capacity (D12, D13, R18)."""
        total_value = round_money(total_value)
        if total_value <= Decimal("0.00"):
            return []

        if tender_override:
            override_kind = tender_override.strip().upper()
            if override_kind in ("CREDIT", "CUSTOMER_CREDIT"):
                if not sale.customer_id:
                    raise ValueError("credit_override_needs_customer")
                if not override_reason or not str(override_reason).strip():
                    raise ValueError("override_needs_reason")
                return [
                    TenderRefundItem(
                        payment_method="Credit",
                        kind=PaymentMethodKind.CREDIT,
                        amount=total_value,
                        note="Customer credit reduced",
                    )
                ]
            elif override_kind == "CASH":
                if not override_reason or not str(override_reason).strip():
                    raise ValueError("override_needs_reason")
                return [
                    TenderRefundItem(
                        payment_method="Cash",
                        kind=PaymentMethodKind.CASH,
                        amount=total_value,
                        note="Cash handed back from drawer",
                    )
                ]
            else:
                raise ValueError(f"invalid_tender_override: {tender_override}")

        # Group original payments by (payment_method, kind) to preserve distinct method identity (D13)
        payments = sale.payments
        if not payments:
            kind = classify_method_name(sale.payment_method)
            orig_tenders = [(sale.payment_method, kind, sale.total_amount)]
        else:
            orig_tenders = [(p.payment_method, p.method_kind, p.amount) for p in payments]

        def _normalize_key(method_name: str, kind: str) -> tuple[str, str]:
            if kind == PaymentMethodKind.OTHER or kind == "OTHER":
                return (PaymentMethodType.CASH.casefold(), str(PaymentMethodKind.CASH))
            return (str(method_name or "").strip().casefold(), str(kind))

        def _canonical_display(method_name: str, kind: str) -> str:
            if kind == PaymentMethodKind.OTHER or kind == "OTHER":
                return PaymentMethodType.CASH
            return method_name

        orig_totals: dict[tuple[str, str], Decimal] = {}
        display_names: dict[tuple[str, str], str] = {}
        for method_name, kind, amt in orig_tenders:
            key = _normalize_key(method_name, kind)
            orig_totals[key] = orig_totals.get(key, Decimal("0.00")) + round_money(amt)
            if key not in display_names:
                display_names[key] = _canonical_display(method_name, kind)

        # Deterministic sort prevents PostgreSQL MVCC tuple order from shifting cent tie-breaks
        keys_list = sorted(orig_totals.keys(), key=lambda k: (k[1], k[0]))
        already_by_key: dict[tuple[str, str], Decimal] = {}
        for prev in prev_refunds or []:
            for p in prev.payments or []:
                p_key = _normalize_key(p.payment_method, p.method_kind)
                p_amt = abs(round_money(p.amount))
                if p_amt <= Decimal("0.00"):
                    continue
                if p_key in orig_totals:
                    already_by_key[p_key] = already_by_key.get(p_key, Decimal("0.00")) + p_amt
                    continue
                # Reconcile prior tender overrides (e.g. "Cash"/"Credit") against matching kind
                same_kind_keys = [k for k in keys_list if k[1] == p_key[1]]
                if len(same_kind_keys) == 1:
                    target_k = same_kind_keys[0]
                    already_by_key[target_k] = already_by_key.get(target_k, Decimal("0.00")) + p_amt
                elif len(same_kind_keys) > 1:
                    rem_for_kind = [
                        max(Decimal("0.00"), orig_totals[k] - already_by_key.get(k, Decimal("0.00")))
                        for k in same_kind_keys
                    ]
                    orig_for_kind = [max(Decimal("0.00"), orig_totals[k]) for k in same_kind_keys]
                    if sum(rem_for_kind, Decimal("0.00")) >= p_amt:
                        spread = TaxService.allocate_cents(rem_for_kind, p_amt, weights=rem_for_kind)
                    else:
                        spread = list(rem_for_kind)
                        leftover = p_amt - sum(spread, Decimal("0.00"))
                        extra = TaxService.allocate_proportional(leftover, orig_for_kind)
                        if sum(extra, Decimal("0.00")) < leftover and extra:
                            extra[0] += leftover - sum(extra, Decimal("0.00"))
                        spread = [a + e for a, e in zip(spread, extra, strict=True)]
                    for k, part in zip(same_kind_keys, spread, strict=True):
                        already_by_key[k] = already_by_key.get(k, Decimal("0.00")) + part

        orig_amounts = [max(Decimal("0.00"), orig_totals[k]) for k in keys_list]
        remaining_caps = [
            max(Decimal("0.00"), orig_totals[k] - already_by_key.get(k, Decimal("0.00"))) for k in keys_list
        ]

        total_rem_cap = sum(remaining_caps, Decimal("0.00"))
        if total_value <= total_rem_cap:
            alloc_amounts = TaxService.allocate_cents(remaining_caps, total_value, weights=remaining_caps)
        else:
            alloc_amounts = list(remaining_caps)
            excess = total_value - total_rem_cap
            extra_alloc = TaxService.allocate_proportional(excess, orig_amounts)
            if sum(extra_alloc, Decimal("0.00")) < excess and extra_alloc:
                extra_alloc[0] += excess - sum(extra_alloc, Decimal("0.00"))
            alloc_amounts = [a + e for a, e in zip(alloc_amounts, extra_alloc, strict=True)]

        tenders: list[TenderRefundItem] = []
        for key, share_amt in zip(keys_list, alloc_amounts, strict=True):
            _, k = key
            if share_amt > Decimal("0.00"):
                note = None
                if k == PaymentMethodKind.CASH:
                    note = "Cash handed back from drawer"
                elif k in (PaymentMethodKind.CARD, "CARD"):
                    note = f"Reverse {format_currency(share_amt)} on card machine"
                elif k in (PaymentMethodKind.QR, "QR"):
                    note = f"Reverse {format_currency(share_amt)} on QR terminal"
                elif k in (PaymentMethodKind.CREDIT, "CREDIT"):
                    note = "Customer credit reduced"
                tenders.append(
                    TenderRefundItem(
                        payment_method=display_names[key],
                        kind=k,
                        amount=share_amt,
                        note=note,
                    )
                )
        return tenders

    @staticmethod
    def refund(
        sale_id: int,
        lines: list[RefundLineRequest],
        reason: str,
        user_id: int,
        *,
        tender_override: str | None = None,
        override_reason: str | None = None,
        override_approver_id: int | None = None,
        peripherals: TransactionPeripherals | None = None,
        selected_serials: dict[int, list[str | None]] | None = None,
        claim_id: int | None = None,
        expected_total: Decimal | None = None,
        expected_tenders: list[tuple[str, str, Decimal]] | None = None,
        session: Session | None = None,
    ) -> RefundResult:
        """Execute a refund transaction atomically."""
        caller_session = session is not None
        with _session_scope(session) as session:
            # 1. Fail-closed permission checks (#1100 P0 #6 & #7)
            user = session.get(User, user_id, options=[joinedload(User.role).joinedload(Role.permissions)])
            if not user or not user.is_active or not user.role:
                raise ValueError("permission_denied")
            user_perm_codes = {p.code for p in (user.role.permissions or [])}
            if user.role.name != "Admin" and Permissions.SALES_REFUND not in user_perm_codes:
                raise ValueError("permission_denied")

            override_actor_id = user_id
            if tender_override:
                override_actor_id = override_approver_id if override_approver_id is not None else user_id
                approver = (
                    user
                    if override_actor_id == user_id
                    else session.get(
                        User, override_actor_id, options=[joinedload(User.role).joinedload(Role.permissions)]
                    )
                )
                if not approver or not approver.is_active or not approver.role:
                    raise ValueError("permission_denied")
                approver_perm_codes = {p.code for p in (approver.role.permissions or [])}
                if (
                    approver.role.name != "Admin"
                    and Permissions.SALES_REFUND_OVERRIDE_TENDER not in approver_perm_codes
                ):
                    raise ValueError("permission_denied")

            # 2. Lock original sale (with_for_update)
            sale = session.get(
                Sale,
                sale_id,
                with_for_update=True,
                options=[
                    selectinload(Sale.items).selectinload(SaleItem.product),
                    selectinload(Sale.items).selectinload(SaleItem.components),
                    selectinload(Sale.payments),
                ],
            )
            if not sale:
                raise ValueError("sale_not_found")
            if sale.status == DocumentStatus.VOID:
                raise ValueError("sale_void")
            if sale.payment_method == "REFUND" or sale.refund_of_sale_id is not None:
                raise ValueError("is_refund_document")

            # 3. Calculate preview allocations under lock and verify caller expectations (D10)
            preview = RefundService._compute_preview(
                session, sale_id, lines, tender_override=tender_override, override_reason=override_reason
            )
            if expected_total is not None and preview.total_refund_amount != round_money(expected_total):
                raise ValueError("refund_preview_changed")
            if expected_tenders is not None:
                actual_sig = [(t.payment_method, str(t.kind), t.amount) for t in preview.tenders]
                expected_sig = [(m, str(k), round_money(a)) for m, k, a in expected_tenders]
                if actual_sig != expected_sig:
                    raise ValueError("refund_preview_changed")

            # 4. Open shift identification
            terminal_id = ConfigService.get("terminal_id") or "TERM-01"
            open_shift = session.scalars(
                select(Shift.id).where(
                    Shift.user_id == user_id,
                    Shift.terminal_id == terminal_id,
                    Shift.status == ShiftStatus.OPEN,
                )
            ).first()

            # 5. Create refund Sale
            refund_sale = Sale(
                date=datetime.now(),
                total_amount=-preview.total_refund_amount,
                tax_vat=-preview.refund_vat,
                tax_sscl=-preview.refund_sscl,
                net_revenue=-preview.refund_net,
                vat_rate=sale.vat_rate,
                sscl_rate=sale.sscl_rate,
                sscl_turnover_pct=sale.sscl_turnover_pct,
                vat_registered=sale.vat_registered,
                sscl_registered=sale.sscl_registered,
                taxable_amount=-preview.taxable_amount,
                vat_exempt_amount=-preview.vat_exempt_amount,
                sscl_base=-preview.sscl_base,
                payment_method="REFUND",
                status=DocumentStatus.COMPLETED,
                user_id=user_id,
                customer_id=sale.customer_id,
                refund_of_sale_id=sale.id,
                refund_tender_override=tender_override.upper() if tender_override else None,
                terminal_id=terminal_id,
                origin_terminal_id=terminal_id,
                shift_id=open_shift,
            )
            TransactionService._insert_numbered(session, refund_sale, "RETURN")
            refund_receipt_no = refund_sale.document_number

            # 6. Create refund SaleItem rows, update original refunded_qty, and reverse stock (D18)
            orig_items_map = {it.id: it for it in sale.items if it.qty > 0}
            legacy_product_ids = [
                orig_items_map[req.sale_item_id].product_id
                for req in lines
                if not orig_items_map[req.sale_item_id].components
            ]
            composite_map = (
                TransactionService._fetch_composite_map(session, legacy_product_ids) if legacy_product_ids else {}
            )
            sale_movements = TransactionService._fetch_sale_movements(session, sale.id)
            is_real_sale = TransactionService._is_persisted_real_sale(sale)

            for i, req in enumerate(lines):
                orig_item = orig_items_map[req.sale_item_id]
                line_val = preview.lines[i].refund_value
                refund_item = SaleItem(
                    sale_id=refund_sale.id,
                    product_id=orig_item.product_id,
                    qty=-req.qty,
                    unit_price=orig_item.unit_price,
                    original_price=orig_item.original_price or orig_item.unit_price,
                    subtotal=-line_val,
                    refund_of_item_id=orig_item.id,
                    refund_reason=req.reason or reason,
                    vat_exempt=orig_item.vat_exempt,
                    sscl_exempt=orig_item.sscl_exempt,
                    unit_cost=orig_item.unit_cost,
                    batch_id=orig_item.batch_id,
                )
                session.add(refund_item)
                orig_item.refunded_qty = (orig_item.refunded_qty or Decimal("0.000")) + req.qty

                # Reverse stock from persisted bundle components (R09) or legacy StockMovements (D18)
                TransactionService._restore_stock_for_sale(
                    session,
                    composite_map,
                    orig_item.product_id,
                    req.qty,
                    MovementType.RETURN,
                    refund_sale.id,
                    user_id,
                    sale_movements=sale_movements,
                    is_real_sale=is_real_sale,
                    batch_id=orig_item.batch_id,
                    sale_item=orig_item,
                )

            # 7. Customer credit reversal if CREDIT tender(s) allocated
            credit_amount = sum(
                (t.amount for t in preview.tenders if t.kind == PaymentMethodKind.CREDIT),
                Decimal("0.00"),
            )
            credit_reversed = Decimal("0.00")
            if credit_amount > Decimal("0.00") and sale.customer_id:
                credit_entry = CustomerCreditService.reverse_credit_sale_in_session(
                    session,
                    sale,
                    "REFUND",
                    user_id,
                    reference_doc=refund_receipt_no,
                    amount=credit_amount,
                )
                if credit_entry:
                    credit_reversed = -credit_entry.amount

            # 8. Loyalty adjustments (cumulative target less prior reversals: T25)
            prev_totals = preview.prev_refund_totals
            cumulative_refunded = min(sale.total_amount, prev_totals + preview.total_refund_amount)
            if sale.customer_id:
                earned_ledger = (
                    session.query(func.coalesce(func.sum(LoyaltyLedgerEntry.points), 0))
                    .filter(
                        LoyaltyLedgerEntry.customer_id == sale.customer_id,
                        LoyaltyLedgerEntry.reference_id == sale.id,
                        LoyaltyLedgerEntry.entry_type == "EARN",
                    )
                    .scalar()
                )
                earned_pts = int(earned_ledger) if earned_ledger else int(sale.loyalty_points_earned or 0)
                already_rev_pts = -(
                    session.query(func.coalesce(func.sum(LoyaltyLedgerEntry.points), 0))
                    .filter(
                        LoyaltyLedgerEntry.customer_id == sale.customer_id,
                        LoyaltyLedgerEntry.reference_id == sale.id,
                        LoyaltyLedgerEntry.entry_type == "REVERSAL",
                        LoyaltyLedgerEntry.points < 0,
                    )
                    .scalar()
                )

                if preview.is_full_refund:
                    target_rev = int(earned_pts)
                elif sale.total_amount > Decimal("0.00"):
                    target_rev = math.floor(Decimal(earned_pts) * cumulative_refunded / sale.total_amount)
                else:
                    target_rev = 0
                pts_to_reverse = max(0, target_rev - int(already_rev_pts))

                if pts_to_reverse > 0:
                    LoyaltyService.reverse_sale_points(session, sale, reason="REFUND", points=pts_to_reverse)

                if sale.loyalty_points_redeemed:
                    redeemed_pts = int(sale.loyalty_points_redeemed)
                    already_ret_pts = (
                        session.query(func.coalesce(func.sum(LoyaltyLedgerEntry.points), 0))
                        .filter(
                            LoyaltyLedgerEntry.customer_id == sale.customer_id,
                            LoyaltyLedgerEntry.reference_id == sale.id,
                            LoyaltyLedgerEntry.entry_type == "REVERSAL",
                            LoyaltyLedgerEntry.points > 0,
                        )
                        .scalar()
                    )
                    if preview.is_full_refund:
                        target_ret = redeemed_pts
                    elif sale.total_amount > Decimal("0.00"):
                        target_ret = math.floor(Decimal(redeemed_pts) * cumulative_refunded / sale.total_amount)
                    else:
                        target_ret = 0
                    pts_to_return = max(0, target_ret - int(already_ret_pts))

                    if pts_to_return > 0:
                        LoyaltyService.return_redeemed_points(session, sale, reason="REFUND", points=pts_to_return)

            # 9. SalePayment rows on refund sale (no phantom row on zero-value returns: G05)
            if preview.tenders:
                for t in preview.tenders:
                    sp = SalePayment(
                        sale_id=refund_sale.id,
                        payment_method=t.payment_method,
                        method_kind=t.kind,
                        amount=-t.amount,
                    )
                    session.add(sp)
            elif preview.total_refund_amount > Decimal("0.00"):
                sp = SalePayment(
                    sale_id=refund_sale.id,
                    payment_method="REFUND",
                    method_kind=PaymentMethodKind.REFUND_LEGACY,
                    amount=-preview.total_refund_amount,
                )
                session.add(sp)

            # 9b. Per-unit warranty cancellation (#822, #823)
            from cbpos.core.services.warranty_service import WarrantyService

            merged_selected_serials = dict(selected_serials or {})
            for req in lines:
                if req.selected_serials is not None:
                    merged_selected_serials[req.sale_item_id] = req.selected_serials

            WarrantyService.cancel_units_for_refund_in_session(
                session=session,
                refund_sale=refund_sale,
                refund_lines=[(req.sale_item_id, req.qty) for req in lines],
                actor_id=user_id,
                selected_serials=merged_selected_serials or None,
                claim_id=claim_id,
            )

            # 10. Audit log entries (D08: derive reason from selected lines if blank)
            line_reasons = list(
                dict.fromkeys((req.reason or "").strip() for req in lines if req.reason and req.reason.strip())
            )
            audit_reason = reason.strip() if reason and reason.strip() else ", ".join(line_reasons)
            session.add(
                AuditLog(
                    user_id=user_id,
                    action="REFUND",
                    event_type="TRANSACTION",
                    details=(
                        f"Refunded sale {sale.document_number} as {refund_receipt_no}. "
                        f"Total: {preview.total_refund_amount}. Reason: {audit_reason}"
                    ),
                )
            )
            if tender_override:
                requested_by_suffix = f" (requested by user #{user_id})" if override_actor_id != user_id else ""
                session.add(
                    AuditLog(
                        user_id=override_actor_id,
                        action="REFUND_TENDER_OVERRIDE",
                        event_type="TRANSACTION",
                        details=(
                            f"Refund {refund_receipt_no} tender overridden to {tender_override}. "
                            f"Reason: {override_reason}{requested_by_suffix}"
                        ),
                    )
                )

            # 10b. Issue statutory Tax Credit Note if original sale had a Tax Invoice (VAT Act s.25)
            from cbpos.core.services.tax_invoice_service import TaxInvoiceService

            TaxInvoiceService.create_credit_note_in_session(
                session=session,
                orig_sale_id=sale.id,
                refund_sale_id=refund_sale.id,
                net_amount=preview.refund_net,
                vat_amount=preview.refund_vat,
                total_amount=preview.total_refund_amount,
                user_id=user_id,
                reason=audit_reason,
            )

            # 11. Build voucher receipt before commit while relations loaded
            session.flush()
            refund_sale = (
                session.get(
                    Sale,
                    refund_sale.id,
                    options=[joinedload(Sale.items).joinedload(SaleItem.product)],
                    populate_existing=True,
                )
                or refund_sale
            )
            voucher = TransactionService._build_refund_receipt(session, sale, refund_sale, credit_reversed)
            completed = RefundCompleted(refund_sale, voucher)
            refund_id = refund_sale.id

        # 12. Hardware notification after successful commit (skip if caller owns transaction)
        if not caller_session:
            try:
                (peripherals or TransactionService._peripherals).refund_completed(completed)
            except Exception as e:
                logger.error("Refund voucher for %s failed: %s", refund_receipt_no, e)

        return RefundResult(
            refund_sale_id=refund_id,
            refund_document_number=refund_receipt_no,
            total_refund_amount=preview.total_refund_amount,
            refund_sale=refund_sale,
            tenders=preview.tenders,
            voucher=voucher,
        )

    @staticmethod
    def refund_state(sale_id: int, session: Session | None = None) -> Literal["NONE", "PARTIAL", "FULL"]:
        """Return the refund state for a single sale ("NONE", "PARTIAL", or "FULL")."""
        states = RefundService.refund_states([sale_id], session=session)
        return states.get(sale_id, "NONE")  # type: ignore

    @staticmethod
    def refund_states(sale_ids: list[int], session: Session | None = None) -> dict[int, str]:
        """Return derived refund states for multiple sales in a single batched SQL query."""
        if not sale_ids:
            return {}

        if session is not None:
            return RefundService._fetch_refund_states(session, sale_ids)
        db = Database()
        with db.get_session() as s:
            return RefundService._fetch_refund_states(s, sale_ids)

    @staticmethod
    def _fetch_refund_states(session: Session, sale_ids: list[int]) -> dict[int, str]:
        # Subquery 1: summarize SaleItem quantities
        item_summary = (
            select(
                SaleItem.sale_id.label("sale_id"),
                func.count(SaleItem.id).label("item_count"),
                func.sum(case((SaleItem.refunded_qty >= SaleItem.qty, 1), else_=0)).label("fully_refunded_count"),
                func.sum(SaleItem.refunded_qty).label("total_refunded_qty"),
            )
            .where(SaleItem.sale_id.in_(sale_ids), SaleItem.qty > 0)
            .group_by(SaleItem.sale_id)
            .subquery()
        )

        # Subquery 2: count refund documents referencing this sale
        refund_docs = (
            select(
                Sale.refund_of_sale_id.label("refund_of_sale_id"),
                func.count(Sale.id).label("refund_count"),
            )
            .where(Sale.refund_of_sale_id.in_(sale_ids))
            .group_by(Sale.refund_of_sale_id)
            .subquery()
        )

        stmt = (
            select(
                Sale.id,
                func.coalesce(item_summary.c.item_count, 0).label("item_count"),
                func.coalesce(item_summary.c.fully_refunded_count, 0).label("fully_refunded_count"),
                func.coalesce(item_summary.c.total_refunded_qty, 0).label("total_refunded_qty"),
                func.coalesce(refund_docs.c.refund_count, 0).label("refund_count"),
            )
            .select_from(Sale)
            .outerjoin(item_summary, item_summary.c.sale_id == Sale.id)
            .outerjoin(refund_docs, refund_docs.c.refund_of_sale_id == Sale.id)
            .where(Sale.id.in_(sale_ids))
        )

        rows = session.execute(stmt).all()
        results: dict[int, str] = dict.fromkeys(sale_ids, "NONE")

        for row in rows:
            if row.item_count > 0:
                if row.fully_refunded_count == row.item_count:
                    results[row.id] = "FULL"
                elif row.total_refunded_qty > Decimal("0.000"):
                    results[row.id] = "PARTIAL"
                elif row.refund_count > 0:
                    results[row.id] = "FULL"
                else:
                    results[row.id] = "NONE"
            else:
                if row.refund_count > 0:
                    results[row.id] = "FULL"
                else:
                    results[row.id] = "NONE"

        return results
