import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from cbpos.core.services.config_service import ConfigService
from cbpos.core.utils.money import round_money

logger = logging.getLogger(__name__)

SSCL_PRESETS: dict[str, Decimal] = {
    "RETAIL": Decimal("50.0"),
    "MANUFACTURER": Decimal("85.0"),
    "DISTRIBUTOR": Decimal("25.0"),
}


@dataclass(frozen=True)
class TaxLine:
    """Represents a sale line's post-discount amount and taxability flags (#831)."""

    amount: Decimal
    vat_exempt: bool = False
    sscl_exempt: bool = False


class TaxService:
    """
    Service to handle Sri Lankan Tax Logic (Backward Calculation).
    Rates are fetched from ConfigService.
    """

    @staticmethod
    def is_vat_active() -> bool:
        """Single source of truth: is VAT enabled for this business?"""
        return bool(ConfigService.get("vat_registered"))

    @staticmethod
    def is_sscl_active() -> bool:
        """Single source of truth: is SSCL enabled for this business? (#831)"""
        config = ConfigService.get_all()
        val = config.get("sscl_registered")
        if val is None:
            return bool(config.get("vat_registered", False))
        return bool(val)

    @staticmethod
    def resolve_historical_vat_rate(sale: Any) -> Decimal:
        """Resolve the VAT rate for a sale (stored snapshot with fallback for unmigrated rows) (#811).

        Args:
            sale: Sale instance or duck-typed object with vat_rate and document_number.

        Returns:
            Decimal: The effective VAT rate percentage (e.g. Decimal("18.00")).
        """
        vat_rate = getattr(sale, "vat_rate", None)
        if vat_rate is not None:
            return Decimal(str(vat_rate))

        doc_num = getattr(sale, "document_number", None) or getattr(sale, "id", "unknown")
        logger.warning(
            "Document %s missing stored vat_rate, falling back to current setting",
            doc_num,
        )
        current = ConfigService.get("tax_vat_rate")
        if current is None:
            current = 18.0
        return Decimal(str(current))

    @staticmethod
    def format_rate(rate: Any) -> str:
        """Format a tax rate percentage cleanly: 18 -> "18", 18.5 -> "18.5", 0 -> "0"."""
        if rate is None:
            return ""
        try:
            d = Decimal(str(rate))
            if d == d.to_integral():
                return f"{int(d)}"
            s = f"{d:f}".rstrip("0").rstrip(".")
            return s if s else "0"
        except (InvalidOperation, TypeError, ValueError):
            return str(rate)

    @staticmethod
    def _get_rates():
        """
        Helper to fetch and convert rates from config.
        Returns Decimals: VAT (0.18), SSCL (0.025), Turnover% (0.5)
        """
        config = ConfigService.get_all()

        # Fetch values (defaults if missing)
        vat_pct = config.get("tax_vat_rate", 18.0)
        sscl_pct = config.get("tax_sscl_rate", 2.5)

        preset = str(config.get("sscl_turnover_preset", "RETAIL")).upper()
        if preset in SSCL_PRESETS:
            turnover_pct = SSCL_PRESETS[preset]
        else:
            turnover_pct = config.get("tax_sscl_turnover_pct", 50.0)

        # Convert to Decimal safely
        # Rate = Percentage / 100
        vat_rate = Decimal(str(vat_pct)) / Decimal("100")
        sscl_rate = Decimal(str(sscl_pct)) / Decimal("100")
        turnover_rate = Decimal(str(turnover_pct)) / Decimal("100")

        return vat_rate, sscl_rate, turnover_rate

    @staticmethod
    def _scale_weights_to_ints(weights: list[Decimal]) -> list[int]:
        """Scale nonnegative Decimals to exact arbitrary-precision integers."""
        dec_weights = [max(Decimal("0"), Decimal(str(w))) for w in weights]
        if not dec_weights:
            return []
        max_dp = max((max(0, -w.as_tuple().exponent) for w in dec_weights), default=0)
        scale = Decimal(10) ** max_dp
        return [int(w * scale) for w in dec_weights]

    @staticmethod
    def allocate_proportional(total_to_allocate: Decimal, weights: list[Decimal]) -> list[Decimal]:
        """Allocate ``total_to_allocate`` in exact integer cents by largest remainder.

        Args:
            total_to_allocate: Nonnegative amount to split.
            weights: Nonnegative weights (same length as result).

        Returns:
            list[Decimal]: Nonnegative cent amounts summing to ``round_money(total_to_allocate)``
                when at least one weight is positive (else zeros).
        """
        n = len(weights)
        if n == 0:
            return []
        target_cents = max(0, int(round_money(total_to_allocate) * 100))
        if target_cents == 0:
            return [Decimal("0.00")] * n

        int_weights = TaxService._scale_weights_to_ints(weights)
        total_weight = sum(int_weights)
        if total_weight <= 0:
            return [Decimal("0.00")] * n

        allocated = [(target_cents * w) // total_weight for w in int_weights]
        remainders = [(target_cents * w) % total_weight for w in int_weights]
        leftover = target_cents - sum(allocated)
        if leftover > 0:
            order = sorted(
                (i for i in range(n) if int_weights[i] > 0),
                key=lambda i: (-remainders[i], -int_weights[i], i),
            )
            for i in order[:leftover]:
                allocated[i] += 1

        return [Decimal(c) / Decimal("100") for c in allocated]

    @staticmethod
    def allocate_cents(
        capacities: list[Decimal],
        total_to_allocate: Decimal,
        weights: list[Decimal] | None = None,
    ) -> list[Decimal]:
        """Allocate ``total_to_allocate`` in integer cents within each slot's capacity.

        Uses water-filling with exact integer largest-remainder tie-breaking
        (larger weight first, then earliest index). Every returned amount is in
        ``[0.00, max(0.00, round_money(cap))]`` and the sum equals
        ``min(max(0.00, round_money(total_to_allocate)), sum(caps))`` exactly.
        """
        n = len(capacities)
        if n == 0:
            return []

        cap_cents = [max(0, int(round_money(c) * 100)) for c in capacities]
        total_cap = sum(cap_cents)
        target_cents = max(0, int(round_money(total_to_allocate) * 100))
        if target_cents == 0 or total_cap == 0:
            return [Decimal("0.00")] * n
        if target_cents >= total_cap:
            return [Decimal(c) / Decimal("100") for c in cap_cents]

        raw_weights = list(capacities) if weights is None else list(weights)
        int_weights = TaxService._scale_weights_to_ints(raw_weights)
        if sum(int_weights[i] for i in range(n) if cap_cents[i] > 0) <= 0:
            int_weights = list(cap_cents)

        allocated = [0] * n
        active = [i for i in range(n) if cap_cents[i] > 0 and int_weights[i] > 0]
        rem_target = target_cents

        while rem_target > 0 and active:
            total_weight = sum(int_weights[i] for i in active)
            if total_weight <= 0:
                break

            saturated: list[int] = []
            floors: dict[int, int] = {}
            fracs: dict[int, int] = {}
            for i in active:
                num = rem_target * int_weights[i]
                f_val = num // total_weight
                floors[i] = f_val
                fracs[i] = num % total_weight
                if allocated[i] + f_val >= cap_cents[i]:
                    saturated.append(i)

            if saturated:
                for i in saturated:
                    room = cap_cents[i] - allocated[i]
                    allocated[i] = cap_cents[i]
                    rem_target -= room
                sat_set = set(saturated)
                active = [i for i in active if i not in sat_set]
                continue

            for i in active:
                allocated[i] += floors[i]
                rem_target -= floors[i]

            if rem_target > 0:
                order = sorted(active, key=lambda i: (-fracs[i], -int_weights[i], i))
                for i in order[:rem_target]:
                    allocated[i] += 1
                rem_target = 0

        # If weighted slots saturated before allocating total, fill remaining capacity slots
        if rem_target > 0:
            for i in range(n):
                if rem_target <= 0:
                    break
                room = cap_cents[i] - allocated[i]
                if room > 0:
                    take = min(room, rem_target)
                    allocated[i] += take
                    rem_target -= take

        return [Decimal(c) / Decimal("100") for c in allocated]

    @staticmethod
    def distribute_bill_discount(
        line_amounts: list[Decimal],
        total_discount: Decimal,
    ) -> list[Decimal]:
        """Distribute bill-level discount proportionally across lines (#831, R19).

        Allocates integer discount cents by largest remainder respecting each
        line's capacity so every returned net line is nonnegative and sums
        exactly to ``sum(round_money(a)) - round_money(total_discount)``
        (or all zeros if discount >= subtotal).
        """
        if not line_amounts:
            return []
        rounded_amounts = [round_money(a) for a in line_amounts]
        caps = [max(Decimal("0.00"), a) for a in rounded_amounts]
        subtotal = sum(caps, Decimal("0.00"))
        disc_rounded = round_money(total_discount)
        if subtotal <= Decimal("0.00") or disc_rounded <= Decimal("0.00"):
            return rounded_amounts
        if disc_rounded >= subtotal:
            return [Decimal("0.00") for _ in line_amounts]

        discounts = TaxService.allocate_cents(caps, disc_rounded, weights=caps)
        return [cap - disc for cap, disc in zip(caps, discounts, strict=True)]

    @staticmethod
    def calculate_taxes(
        total_mrp: Decimal | None = None,
        taxable_amount: Decimal | None = None,
        lines: list[TaxLine] | None = None,
    ) -> dict[str, Decimal]:
        """
        Calculate tax breakdown from the MRP (Tax Inclusive Price).

        Formula (#810, #797, #831):
        1. VAT: for lines not vat_exempt, vat = round_money(taxable_mrp * r / (1 + r))
           if vat_registered, else 0.
        2. SSCL: for lines not sscl_exempt:
           - if vat_registered and not vat_exempt: base = line.amount / (1 + r)
           - otherwise (vat_exempt or not vat_registered): base = line.amount
           sscl = round_money(sscl_base * turnover_rate * sscl_rate) if sscl_registered, else 0.
        3. Net Revenue = Total - VAT - SSCL (what the shop keeps).

        Args:
            total_mrp (Decimal, optional): Total transaction amount.
            taxable_amount (Decimal, optional): Legacy parameter for taxable portion.
            lines (list[TaxLine], optional): Individual line items with amounts and flags.

        Returns:
            dict: {'vat': Decimal, 'sscl': Decimal, 'net': Decimal,
                   'taxable_amount': Decimal, 'exempt_amount': Decimal,
                   'sscl_base': Decimal}
        """
        config = ConfigService.get_all()
        vat_registered = bool(config.get("vat_registered", False))
        sscl_registered_val = config.get("sscl_registered")
        sscl_registered = bool(vat_registered if sscl_registered_val is None else sscl_registered_val)

        # Build lines if not provided (legacy call support)
        if lines is None:
            mrp_val = total_mrp if total_mrp is not None else Decimal("0.00")
            if taxable_amount is not None:
                tax_base = taxable_amount
                exempt_base = mrp_val - taxable_amount
                lines = [
                    TaxLine(amount=tax_base, vat_exempt=False, sscl_exempt=False),
                    TaxLine(amount=exempt_base, vat_exempt=True, sscl_exempt=True),
                ]
            else:
                lines = [TaxLine(amount=mrp_val, vat_exempt=False, sscl_exempt=False)]
        else:
            total_mrp = sum((line.amount for line in lines), Decimal("0.00"))

        total_mrp_rounded = round_money(total_mrp)
        vat_rate, sscl_rate, turnover_rate = TaxService._get_rates()

        # 1. VAT calculation
        taxable_mrp = sum((line.amount for line in lines if not line.vat_exempt), Decimal("0.00"))
        exempt_mrp = sum((line.amount for line in lines if line.vat_exempt), Decimal("0.00"))

        if vat_registered and taxable_mrp != Decimal("0.00"):
            vat_amount = round_money(taxable_mrp * vat_rate / (Decimal("1") + vat_rate))
            taxable_amount_val = round_money(taxable_mrp)
            exempt_amount_val = round_money(exempt_mrp)
        else:
            vat_amount = Decimal("0.00")
            taxable_amount_val = round_money(taxable_mrp) if vat_registered else Decimal("0.00")
            exempt_amount_val = round_money(exempt_mrp) if vat_registered else Decimal("0.00")

        # 2. SSCL calculation
        if sscl_registered:
            sscl_bases = []
            for line in lines:
                if line.sscl_exempt:
                    continue
                if vat_registered and not line.vat_exempt:
                    sscl_bases.append(line.amount / (Decimal("1") + vat_rate))
                else:
                    sscl_bases.append(line.amount)
            total_sscl_base = sum(sscl_bases, Decimal("0.00"))
            sscl_amount = round_money(total_sscl_base * turnover_rate * sscl_rate)
            sscl_base_val = round_money(total_sscl_base)
        else:
            sscl_amount = Decimal("0.00")
            sscl_base_val = Decimal("0.00")

        # 3. Net Revenue (what the shop keeps)
        net_revenue = total_mrp_rounded - vat_amount - sscl_amount

        return {
            "vat": vat_amount,
            "sscl": sscl_amount,
            "net": net_revenue,
            "taxable_amount": taxable_amount_val,
            "exempt_amount": exempt_amount_val,
            "sscl_base": sscl_base_val,
        }
