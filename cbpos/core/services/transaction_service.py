import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, lazyload, selectinload

from cbpos.core.constants.status import DocumentStatus, MovementType, PaymentMethodType, ShiftStatus
from cbpos.core.database import Database
from cbpos.core.interfaces.transaction_peripherals import (
    NullPeripherals,
    SaleCompleted,
    TransactionPeripherals,
)
from cbpos.core.models import (
    AuditLog,
    CompositeItem,
    Customer,
    PaymentMethod,
    Product,
    ProductBatch,
    Sale,
    SaleItem,
    SaleItemComponent,
    SalePayment,
    Shift,
    StockMovement,
    User,
    VoidReason,
)
from cbpos.core.services.auth_service import AuthService
from cbpos.core.services.batch_service import BatchService
from cbpos.core.services.cart_service import CartService
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.customer_credit_service import CustomerCreditService
from cbpos.core.services.document_service import DocumentService
from cbpos.core.services.loyalty_service import LoyaltyService
from cbpos.core.services.receipt_builder import ReceiptBuilder
from cbpos.core.services.refund_breakdown import ZERO_MONEY, RefundBreakdown, refund_cash_back
from cbpos.core.services.stock_service import StockService
from cbpos.core.utils.money import round_money, round_qty

logger = logging.getLogger(__name__)

# Product defines lazy="joined" on category, unit, and purchase_unit.
# PostgreSQL rejects FOR UPDATE on the nullable side of an outer join, so
# every Product row-lock query must override those joins with lazyload.
_PRODUCT_LOCK_OPTIONS = (
    lazyload(Product.category),
    lazyload(Product.unit),
    lazyload(Product.purchase_unit),
)


class CreditLimitExceededError(ValueError):
    """Raised when a credit sale exceeds the customer's credit limit (D62)."""

    def __init__(
        self,
        customer_id: int,
        customer_name: str,
        current_debt: Decimal,
        credit_limit: Decimal,
        credit_total: Decimal,
    ) -> None:
        self.customer_id = customer_id
        self.customer_name = customer_name
        self.current_debt = Decimal(str(current_debt))
        self.credit_limit = Decimal(str(credit_limit))
        self.credit_total = Decimal(str(credit_total))
        self.new_balance = self.current_debt + self.credit_total
        super().__init__(f"Credit limit exceeded for {customer_name}.")


class TransactionService:
    """
    Service to handle the persistence of sales transactions.
    Ensures Atomicity (All or Nothing).

    For sale queries, see SaleQueryService.
    For suspended/held bills, see SuspendedTransactionService.

    Hardware (receipt, invoice, cash drawer, refund voucher) is reached only through the
    installed ``TransactionPeripherals`` adapter -- see ``use_peripherals``.
    """

    _peripherals: TransactionPeripherals = NullPeripherals()

    @staticmethod
    def use_peripherals(peripherals: TransactionPeripherals) -> TransactionPeripherals:
        """Install the hardware adapter every committed transaction is reported to.

        Called once at app startup (``main()``) with the production adapter;
        until then the headless ``NullPeripherals`` default does nothing.

        Args:
            peripherals: The adapter to install.

        Returns:
            TransactionPeripherals: The adapter it replaces (so a test can put it back).
        """
        previous = TransactionService._peripherals
        TransactionService._peripherals = peripherals
        return previous

    @staticmethod
    def process_sale(
        cart_service: CartService,
        payments: list,
        customer_id: int = None,
        peripherals: TransactionPeripherals | None = None,
        loyalty_points_redeemed: int = 0,
        tax_invoice_details: dict | None = None,
        proforma_id: int | None = None,
        credit_limit_override_by: int | None = None,
        customer_sync_uid: str | None = None,
    ) -> Sale | None:
        """
        Process the sale with multiple payments.

        Args:
            cart_service: The cart containing items.
            payments: List of dicts [{'method': 'CASH', 'amount': 500}, ...]
            customer_id: Optional Customer ID for credit sales.
            peripherals: Hardware adapter for this sale only; defaults to the
                installed one (``use_peripherals``).
            loyalty_points_redeemed: Optional loyalty points redeemed as discount.
            tax_invoice_details: Optional buyer details for VAT tax invoice issuance.
            proforma_id: Optional proforma ID to mark CONVERTED atomically in the same transaction.
            credit_limit_override_by: Optional manager user ID authorizing credit limit override (D62).
            customer_sync_uid: Optional durable Customer.sync_uid for identity-safe checkout (R01).

        Returns:
            Sale object on success, None on failure.

        Raises:
            ValueError: If validation fails or insufficient stock.
        """
        try:
            return TransactionService._execute_sale(
                cart_service,
                payments,
                customer_id,
                peripherals or TransactionService._peripherals,
                loyalty_points_redeemed=loyalty_points_redeemed,
                tax_invoice_details=tax_invoice_details,
                proforma_id=proforma_id,
                credit_limit_override_by=credit_limit_override_by,
                customer_sync_uid=customer_sync_uid,
            )
        except ValueError:
            raise
        except Exception as e:
            logger.exception("Failed to process sale: %s", e)
            raise

    @staticmethod
    def _fetch_composite_map(session: Session, product_ids: list) -> dict:
        """Pre-fetch composite items for a list of product IDs.

        Returns a dict mapping parent_product_id to list of CompositeItem objects.
        """
        composites = session.query(CompositeItem).filter(CompositeItem.parent_product_id.in_(product_ids)).all()
        composite_map: dict[int, list] = {}
        for comp in composites:
            composite_map.setdefault(comp.parent_product_id, []).append(comp)
        return composite_map

    @staticmethod
    def _check_stock(
        session: Session, cart_items: list[dict[str, Any]], composite_map: dict[int, list[CompositeItem]]
    ) -> None:
        """Make sure every cart line can be taken from stock, unless negative stock is allowed.

        Locks the products involved (parents and components) for the rest of
        the transaction, then checks each line in memory: a composite against
        each component's bill-of-materials qty, any other product against its
        own stock.

        Args:
            session: The open session the sale is being written in.
            cart_items: ``CartService.items`` -- dicts with ``product`` and ``qty``.
            composite_map: ``_fetch_composite_map`` result for the cart's products.

        Raises:
            ValueError: If a product or component is missing, or stock is short.
        """
        parent_ids = [item["product"].id for item in cart_items]
        child_ids = [c.child_product_id for comps in composite_map.values() for c in comps]

        # Fetch ALL involved Products (Parents + Children) in deterministic ascending order
        # BEFORE checking allow_negative_stock so Product -> ProductBatch lock ordering matches PurchaseService.
        sorted_pids = sorted(set(parent_ids) | set(child_ids))
        all_products = (
            session.query(Product)
            .options(*_PRODUCT_LOCK_OPTIONS)
            .filter(Product.id.in_(sorted_pids))
            .order_by(Product.id.asc())
            .with_for_update()  # Lock rows for stock check in ascending order
            .all()
        )
        product_map = {p.id: p for p in all_products}

        if ConfigService.get("allow_negative_stock"):
            return

        # Aggregate total demand per product_id across duplicate cart lines and
        # shared composite components so allow_negative_stock=False cannot be bypassed.
        demand: dict[int, Decimal] = {}
        demand_label: dict[int, str] = {}
        for item in cart_items:
            product_id = item["product"].id
            qty_needed = item["qty"]

            product = product_map.get(product_id)
            if not product:
                raise ValueError(f"Product {product_id} missing from database.")

            comps = composite_map.get(product_id, [])
            if not comps:
                if not getattr(product, "is_service", False):
                    demand[product_id] = demand.get(product_id, Decimal("0")) + qty_needed
                    demand_label.setdefault(product_id, f"'{product.name_en}'")
                continue

            for comp in comps:
                child_product = product_map.get(comp.child_product_id)
                if not child_product:
                    raise ValueError(f"Component product {comp.child_product_id} missing.")

                if getattr(child_product, "is_service", False):
                    continue

                required_qty = comp.qty * qty_needed
                demand[comp.child_product_id] = demand.get(comp.child_product_id, Decimal("0")) + required_qty
                demand_label.setdefault(
                    comp.child_product_id, f"component '{child_product.name_en}' (in {product.name_en})"
                )

        for pid, total_required in demand.items():
            prod = product_map[pid]
            if prod.stock_qty < total_required:
                raise ValueError(
                    f"Insufficient stock for {demand_label[pid]}. "
                    f"Available: {prod.stock_qty}, Required: {total_required}"
                )

    @staticmethod
    def _resolve_customer(
        session: Session,
        customer_id: int | None,
        expected_sync_uid: str | None = None,
        *,
        for_update: bool = False,
    ) -> Customer | None:
        """Resolve the target customer row, preferring durable ``sync_uid`` over numeric ``id`` (R01).

        When ``expected_sync_uid`` is supplied, resolution fails closed with
        ``ValueError("stale_customer_selection")`` unless exactly one row matches;
        it never falls back to whatever row now sits at ``customer_id``.
        """
        if expected_sync_uid is not None:
            stmt = select(Customer).where(Customer.sync_uid == expected_sync_uid)
            if for_update:
                stmt = stmt.with_for_update()
            matches = session.execute(stmt).scalars().all()
            if len(matches) != 1:
                raise ValueError("stale_customer_selection")
            return matches[0]
        if customer_id:
            return session.get(Customer, customer_id, with_for_update=for_update)
        return None

    @staticmethod
    def _charge_credit(
        session: Session,
        payments: list[dict[str, Any]],
        customer_id: int | None,
        kinds: dict[str, str] | None = None,
        credit_limit_override_by: int | None = None,
        expected_sync_uid: str | None = None,
        locked_customer: Customer | None = None,
    ) -> tuple[Decimal, Decimal] | None:
        """Apply CREDIT payments to the customer's balance, returning ``(total_credit, balance_after)``.

        Locks the customer row once and checks the credit limit against current debt plus
        the accumulated credit payments. Accumulates all CREDIT lines (#887).
        The ledger row needs the sale's id, so it is written afterwards by
        ``_record_credit_charge``.

        Args:
            session: The open session the sale is being written in.
            payments: Normalized ``[{"method", "amount", ...}, ...]`` as prepared by ``_normalise_payments``.
            customer_id: The sale's customer, if any.
            kinds: Optional mapping of method name to PaymentMethodKind.

        Returns:
            ``(total_credit, balance_after)`` of all CREDIT payments, or None if
            nothing was paid on credit.

        Raises:
            ValueError: If there is no customer, it doesn't exist, or the
                total credit charge would go over the credit limit.
        """
        from cbpos.core.constants.status import PaymentMethodKind, PaymentMethodType
        from cbpos.core.services.payment_service import classify_method_name

        def is_credit(p: dict[str, Any]) -> bool:
            method_name = p.get("method") or ""
            if kinds and method_name in kinds:
                return kinds[method_name] == PaymentMethodKind.CREDIT
            if p.get("method_kind") == PaymentMethodKind.CREDIT:
                return True
            return (
                classify_method_name(method_name) == PaymentMethodKind.CREDIT
                or method_name.upper() == PaymentMethodType.CREDIT.upper()
            )

        credit_total = sum(p["amount"] for p in payments if is_credit(p))
        if credit_total <= Decimal("0.00"):
            return None

        if expected_sync_uid is not None:
            customer = (
                locked_customer
                if locked_customer is not None
                else TransactionService._resolve_customer(
                    session,
                    customer_id=customer_id,
                    expected_sync_uid=expected_sync_uid,
                    for_update=True,
                )
            )
        else:
            if not customer_id and locked_customer is None:
                raise ValueError("Customer required for Credit sale.")
            customer = (
                locked_customer
                if locked_customer is not None
                else session.get(Customer, customer_id, with_for_update=True)
            )
            if not customer:
                raise ValueError("Invalid Customer.")

        if not customer.is_active:
            raise ValueError("customer_inactive")

        if customer.current_debt + credit_total > customer.credit_limit:
            if credit_limit_override_by is None:
                raise CreditLimitExceededError(
                    customer_id=customer.id,
                    customer_name=customer.name,
                    current_debt=customer.current_debt,
                    credit_limit=customer.credit_limit,
                    credit_total=credit_total,
                )
            from cbpos.core.constants.permissions import Permissions
            from cbpos.core.models import Role
            from cbpos.core.services.permission_service import PermissionService

            approver = session.get(
                User,
                credit_limit_override_by,
                options=[joinedload(User.role).joinedload(Role.permissions)],
            )
            if (
                not approver
                or not approver.is_active
                or not PermissionService.user_has_permission(approver, Permissions.CREDIT_ADJUST_BALANCE)
            ):
                raise ValueError("permission_denied")

        customer.current_debt += credit_total
        return (credit_total, customer.current_debt)

    @staticmethod
    def _record_credit_charge(session: Session, sale: Sale, charge: tuple[Decimal, Decimal] | None) -> None:
        """Write the customer ledger row for a ``_charge_credit`` charge, once ``sale`` has its id and number.

        Args:
            session: The open session the sale is being written in.
            sale: The flushed sale (id, document_number, customer and cashier set).
            charge: ``_charge_credit``'s ``(amount, balance_after)``, or None.
        """
        if not sale.customer_id or charge is None:
            return

        amount, balance_after = charge
        CustomerCreditService.record_credit_sale_in_session(
            session=session,
            customer_id=sale.customer_id,
            sale_id=sale.id,
            amount=amount,
            doc_number=sale.document_number,
            balance_after=balance_after,
            user_id=sale.user_id,
        )

    @staticmethod
    def _move_stock(
        session: Session,
        composite_map: dict[int, list[CompositeItem]],
        product_id: int,
        qty_change: Decimal,
        movement_type: str,
        document_id: int,
        user_id: int,
        batch_id: int | None = None,
        *,
        sale_item: SaleItem | None = None,
        allow_expired: bool = False,
    ) -> None:
        """Record one line's stock movement, exploding a composite into its components.

        A composite (bundle) holds no stock of its own: each component moves by
        its bill-of-materials qty times ``qty_change``. For ``SALE`` deductions,
        batch-tracked components are allocated via FEFO (R08) and exact per-lot
        allocations are persisted in ``sale_item_components`` when ``sale_item``
        is supplied (R09).

        Args:
            session: The open session the document is being written in.
            composite_map: ``_fetch_composite_map`` result for the document's products.
            product_id: The line's product.
            qty_change: Signed change for one line (negative takes stock out).
            movement_type: StockMovement type -- "SALE", "VOID" or "RETURN".
            document_id: The sale/refund/voided document the movement belongs to.
            user_id: User the movement is recorded against.
            batch_id: Optional batch ID for batch-tracked products (#926).
            sale_item: Optional parent ``SaleItem`` to attach persisted component allocations.
            allow_expired: Allow FEFO allocation from expired child lots (manager override).
        """
        components = composite_map.get(product_id, [])
        if not components:
            if batch_id is None:
                batch_id = BatchService.resolve_fallback_batch_id(product_id, session)

            StockService.record_movement(
                product_id=product_id,
                qty_change=qty_change,
                movement_type=movement_type,
                document_id=document_id,
                user_id=user_id,
                session=session,
                batch_id=batch_id,
            )
            return

        is_sale_deduction = movement_type == MovementType.SALE and qty_change < Decimal("0")
        allow_neg = bool(ConfigService.get("allow_negative_stock")) if is_sale_deduction else False
        if is_sale_deduction and sale_item is not None and sale_item.id is None:
            session.flush()

        for comp in sorted(components, key=lambda c: (c.child_product_id, c.id is None, c.id or 0)):
            child_prod = session.get(
                Product,
                comp.child_product_id,
                with_for_update=is_sale_deduction,
                options=list(_PRODUCT_LOCK_OPTIONS) if is_sale_deduction else None,
            )
            if not child_prod:
                raise ValueError(f"Component product {comp.child_product_id} missing.")
            if getattr(child_prod, "is_service", False):
                continue

            if is_sale_deduction:
                qty_per_unit = round_qty(comp.qty)
                total_child_qty = round_qty(abs(comp.qty * qty_change))
                if qty_per_unit <= Decimal("0.000") or total_child_qty <= Decimal("0.000"):
                    raise ValueError(f"Invalid component quantity for product {comp.child_product_id}.")

                if getattr(child_prod, "tracks_batches", False):
                    child_allocs = BatchService.allocate_fefo_stock(
                        comp.child_product_id,
                        total_child_qty,
                        allow_negative_stock=allow_neg,
                        allow_expired=allow_expired,
                        session=session,
                    )
                    for alloc_batch, alloc_qty in child_allocs:
                        alloc_qty_dec = round_qty(alloc_qty)
                        if alloc_qty_dec <= Decimal("0.000"):
                            continue
                        StockService.record_movement(
                            product_id=comp.child_product_id,
                            qty_change=-alloc_qty_dec,
                            movement_type=movement_type,
                            document_id=document_id,
                            user_id=user_id,
                            session=session,
                            batch_id=alloc_batch.id,
                        )
                        if sale_item is not None:
                            session.add(
                                SaleItemComponent(
                                    sale_item=sale_item,
                                    sale_item_id=sale_item.id,
                                    child_product_id=comp.child_product_id,
                                    batch_id=alloc_batch.id,
                                    qty_per_unit=qty_per_unit,
                                    qty_deducted=alloc_qty_dec,
                                    qty_returned=Decimal("0.000"),
                                )
                            )
                else:
                    StockService.record_movement(
                        product_id=comp.child_product_id,
                        qty_change=-total_child_qty,
                        movement_type=movement_type,
                        document_id=document_id,
                        user_id=user_id,
                        session=session,
                        batch_id=None,
                    )
                    if sale_item is not None:
                        session.add(
                            SaleItemComponent(
                                sale_item=sale_item,
                                sale_item_id=sale_item.id,
                                child_product_id=comp.child_product_id,
                                batch_id=None,
                                qty_per_unit=qty_per_unit,
                                qty_deducted=total_child_qty,
                                qty_returned=Decimal("0.000"),
                            )
                        )
                continue

            child_batch_id = None
            if getattr(child_prod, "tracks_batches", False):
                child_batch_id = BatchService.resolve_fallback_batch_id(comp.child_product_id, session)

            StockService.record_movement(
                product_id=comp.child_product_id,
                qty_change=comp.qty * qty_change,
                movement_type=movement_type,
                document_id=document_id,
                user_id=user_id,
                session=session,
                batch_id=child_batch_id,
            )

    @staticmethod
    def _fetch_sale_movements(session: Session, sale_id: int) -> list[StockMovement]:
        """Return recorded SALE StockMovement rows for a sale document, deterministically ordered (D18)."""
        return (
            session.query(StockMovement)
            .filter(
                StockMovement.document_id == sale_id,
                StockMovement.type == MovementType.SALE,
            )
            .order_by(StockMovement.id.asc())
            .all()
        )

    @staticmethod
    def _is_persisted_real_sale(sale: Sale) -> bool:
        """Return True for sales created through TransactionService (which always snapshots tax config)."""
        return sale.vat_registered is not None and sale.vat_rate is not None

    @staticmethod
    def _restore_single_stock(
        session: Session,
        product_id: int,
        qty_change: Decimal,
        movement_type: str,
        document_id: int,
        user_id: int,
        batch_id: int | None = None,
    ) -> None:
        """Restore stock for a previously recorded SALE movement even if product is now a service (D18)."""
        product = session.get(Product, product_id, with_for_update=True, options=list(_PRODUCT_LOCK_OPTIONS))
        if not product:
            raise ValueError(f"Product {product_id} not found")

        if not product.is_service:
            if batch_id is None:
                batch_id = BatchService.resolve_fallback_batch_id(product_id, session)
            StockService.record_movement(
                product_id=product_id,
                qty_change=qty_change,
                movement_type=movement_type,
                document_id=document_id,
                user_id=user_id,
                session=session,
                batch_id=batch_id,
            )
            return

        if batch_id is not None:
            batch = session.get(ProductBatch, batch_id, with_for_update=True)
            if batch and batch.product_id == product_id:
                batch.qty_on_hand += qty_change
                if qty_change > 0 and not batch.is_active:
                    batch.is_active = True

        product.stock_qty += qty_change
        session.add(
            StockMovement(
                product_id=product_id,
                user_id=user_id,
                qty_change=qty_change,
                balance_after=product.stock_qty,
                document_id=document_id,
                type=movement_type,
                terminal_id=ConfigService.get("terminal_id") or "TERM-01",
                batch_id=batch_id,
            )
        )
        session.flush()

    @staticmethod
    def _restore_item_components(
        session: Session,
        sale_item: SaleItem,
        movement_type: str,
        document_id: int,
        user_id: int,
        *,
        restore_all: bool = False,
    ) -> dict[tuple[int, int | None], Decimal]:
        """Restore stock from persisted ``SaleItemComponent`` rows (R08, R09).

        Never consults the live ``CompositeItem`` recipe. Uses cumulative
        rounding per child product so the final refund restores the exact
        remainder (``qty_deducted - qty_returned``) with zero rounding residue.

        Returns:
            Mapping of ``(child_product_id, batch_id) -> restored_qty``.
        """
        restored_by_pair: dict[tuple[int, int | None], Decimal] = {}
        comps = sorted(sale_item.components, key=lambda c: (c.id is None, c.id or 0))
        if not comps:
            return restored_by_pair

        grouped: dict[int, list[SaleItemComponent]] = {}
        for comp in comps:
            grouped.setdefault(comp.child_product_id, []).append(comp)

        line_qty = round_qty(sale_item.qty)
        refunded_qty = round_qty(sale_item.refunded_qty or Decimal("0.000"))
        is_final = restore_all or (line_qty > Decimal("0.000") and refunded_qty >= line_qty)

        for child_pid in sorted(grouped):
            child_comps = grouped[child_pid]
            total_deducted = sum((round_qty(c.qty_deducted) for c in child_comps), Decimal("0.000"))
            already_returned = sum((round_qty(c.qty_returned) for c in child_comps), Decimal("0.000"))
            total_remaining = round_qty(total_deducted - already_returned)
            if total_remaining <= Decimal("0.000"):
                continue

            if is_final:
                target_qty = total_remaining
            elif line_qty > Decimal("0.000"):
                cum_target = round_qty(total_deducted * refunded_qty / line_qty)
                target_qty = min(total_remaining, max(Decimal("0.000"), round_qty(cum_target - already_returned)))
            else:
                target_qty = Decimal("0.000")

            remaining = target_qty
            for comp in child_comps:
                if remaining <= Decimal("0.000"):
                    break
                avail = round_qty(comp.qty_deducted - comp.qty_returned)
                if avail <= Decimal("0.000"):
                    continue
                take = min(remaining, avail)
                if take <= Decimal("0.000"):
                    continue
                TransactionService._restore_single_stock(
                    session,
                    child_pid,
                    take,
                    movement_type,
                    document_id,
                    user_id,
                    batch_id=comp.batch_id,
                )
                comp.qty_returned = round_qty(comp.qty_returned + take)
                pair = (child_pid, comp.batch_id)
                restored_by_pair[pair] = round_qty(restored_by_pair.get(pair, Decimal("0.000")) + take)
                remaining = round_qty(remaining - take)

        return restored_by_pair

    @staticmethod
    def _restore_stock_for_sale(
        session: Session,
        composite_map: dict[int, list[CompositeItem]],
        product_id: int,
        qty_change: Decimal,
        movement_type: str,
        document_id: int,
        user_id: int,
        sale_movements: list[StockMovement],
        is_real_sale: bool,
        batch_id: int | None = None,
        *,
        sale_item: SaleItem | None = None,
    ) -> None:
        """Restore stock using persisted component allocations (R09) or legacy StockMovements (D18)."""
        if sale_item is not None and sale_item.components:
            TransactionService._restore_item_components(
                session,
                sale_item,
                movement_type,
                document_id,
                user_id,
            )
            return

        if not sale_movements:
            if is_real_sale:
                # Real sale had zero SALE stock movements (service-only sale): never invent stock
                return
            TransactionService._move_stock(
                session,
                composite_map,
                product_id,
                qty_change,
                movement_type,
                document_id,
                user_id,
                batch_id=batch_id,
            )
            return

        sold_by_pair: dict[tuple[int, int | None], Decimal] = {}
        sold_batches_by_pid: dict[int, list[tuple[int | None, Decimal]]] = {}
        for mv in sale_movements:
            pair = (mv.product_id, mv.batch_id)
            qty_abs = abs(mv.qty_change)
            sold_by_pair[pair] = sold_by_pair.get(pair, Decimal("0.000")) + qty_abs
        for (pid, bid), qty_abs in sold_by_pair.items():
            sold_batches_by_pid.setdefault(pid, []).append((bid, qty_abs))

        def _restore_from_recorded(target_pid: int, target_qty: Decimal, preferred_batch_id: int | None) -> None:
            if (target_pid, preferred_batch_id) in sold_by_pair:
                TransactionService._restore_single_stock(
                    session,
                    target_pid,
                    target_qty,
                    movement_type,
                    document_id,
                    user_id,
                    batch_id=preferred_batch_id,
                )
                return
            recorded_batches = sold_batches_by_pid.get(target_pid, [])
            if not recorded_batches:
                return
            if len(recorded_batches) == 1:
                TransactionService._restore_single_stock(
                    session,
                    target_pid,
                    target_qty,
                    movement_type,
                    document_id,
                    user_id,
                    batch_id=recorded_batches[0][0],
                )
                return
            remaining = target_qty
            for idx_b, (rec_bid, rec_qty) in enumerate(recorded_batches):
                if remaining <= Decimal("0.000"):
                    break
                take = remaining if idx_b == len(recorded_batches) - 1 else min(remaining, rec_qty)
                TransactionService._restore_single_stock(
                    session,
                    target_pid,
                    take,
                    movement_type,
                    document_id,
                    user_id,
                    batch_id=rec_bid,
                )
                remaining -= take

        if product_id in sold_batches_by_pid:
            _restore_from_recorded(product_id, qty_change, batch_id)
            return

        for comp in composite_map.get(product_id, []):
            if comp.child_product_id in sold_batches_by_pid:
                _restore_from_recorded(comp.child_product_id, comp.qty * qty_change, None)

    @staticmethod
    def _insert_numbered(session: Session, sale: Sale, doc_type: str) -> None:
        """Give ``sale`` the next ``doc_type`` number and flush it, in ``session``'s transaction.

        The number is read and inserted in the same transaction as the rest
        of the sale, so a failed sale leaves no gap and reserves nothing.

        Standalone (SQLite) has a single writer -- one app instance, and the
        sync server only writes terminal-prefixed numbers -- so a plain flush
        is enough. A SAVEPOINT must not be used there: pysqlite only opens
        its transaction at the first INSERT, so the SAVEPOINT becomes the
        outermost transaction and releasing it commits the sale header even
        if the rest of the sale later rolls back.

        Network mode (PostgreSQL) shares one database between tills: another
        till can commit the same number between our read and our insert.
        The unique ``document_number`` index rejects ours; only the SAVEPOINT
        around the insert is rolled back and a fresh number is tried, keeping
        the stock/credit work already done in this transaction.

        Args:
            session: The open session the sale is being written in.
            sale: The new, not yet added Sale.
            doc_type: "SALE" or "RETURN".

        Raises:
            IntegrityError: If no free number is found after a few tries.
        """
        if Database()._db_mode != "network":
            sale.document_number = DocumentService.generate_number(doc_type, session=session)
            session.add(sale)
            session.flush()
            return

        session.flush()  # keep earlier pending changes out of the savepoint
        max_attempts = 5
        for attempt in range(1, max_attempts + 1):
            sale.document_number = DocumentService.generate_number(doc_type, session=session)
            try:
                with session.begin_nested():
                    session.add(sale)  # flushed when the savepoint closes
                return
            except IntegrityError:
                if attempt == max_attempts:
                    raise
                logger.warning("%s number %s already taken, retrying", doc_type, sale.document_number)

    @staticmethod
    def _new_sale(
        totals: dict[str, Any],
        payments: list[dict[str, Any]],
        cashier_id: int,
        customer_id: int | None,
        shift_id: int | None = None,
    ) -> Sale:
        """Build the (not yet added) sale header from the cart totals.

        Tax values come straight from the cart totals (single source of
        truth). The exempt amount rides along on ``sale._exempt_amount`` for
        the receipt builder -- transient, not persisted.

        Args:
            totals: ``CartService.get_totals()``.
            payments: ``[{"method", "amount"}, ...]`` -- one method is shown as is, several as "SPLIT".
            cashier_id: The signed-in cashier.
            customer_id: The sale's customer, if any.
            shift_id: The cashier's current open shift on this terminal (#884).

        Returns:
            Sale: The new header, without a document number.
        """
        from cbpos.core.services.tax_service import TaxService

        vat_registered = TaxService.is_vat_active()
        sscl_registered = TaxService.is_sscl_active()
        vat_rate_dec, sscl_rate_dec, turnover_rate_dec = TaxService._get_rates()
        vat_rate_val = vat_rate_dec * Decimal("100")
        sscl_rate_val = sscl_rate_dec * Decimal("100")
        sscl_turnover_pct_val = turnover_rate_dec * Decimal("100")

        taxable_amt = totals.get("taxable_amount")
        if taxable_amt is None:
            taxable_amt = totals["final_total"] if vat_registered else Decimal("0.00")
        exempt_amt = totals.get("exempt_amount", Decimal("0.00"))
        sscl_base_val = totals.get("sscl_base", Decimal("0.00"))

        sale = Sale(
            date=datetime.now(),
            total_amount=totals["final_total"],
            tax_vat=totals["tax_vat"],
            tax_sscl=totals["tax_sscl"],
            net_revenue=totals["net_revenue"],
            vat_rate=vat_rate_val,
            sscl_rate=sscl_rate_val,
            sscl_turnover_pct=sscl_turnover_pct_val,
            vat_registered=vat_registered,
            sscl_registered=sscl_registered,
            taxable_amount=round_money(taxable_amt),
            vat_exempt_amount=round_money(exempt_amt),
            sscl_base=round_money(sscl_base_val),
            additional_discount_type=totals.get("cart_discount_type", "NONE"),
            additional_discount_value=totals.get("cart_discount_value", Decimal("0.00")),
            payment_method=(
                payments[0]["method"]
                if len(payments) == 1
                else (
                    "LOYALTY"
                    if not payments and totals.get("loyalty_points_redeemed", 0) > 0
                    else ("FREE" if not payments else "SPLIT")
                )
            ),
            loyalty_points_redeemed=totals.get("loyalty_points_redeemed", 0),
            loyalty_points_value=totals.get("loyalty_discount", Decimal("0.00")),
            user_id=cashier_id,
            customer_id=customer_id,
            terminal_id=ConfigService.get("terminal_id") or "TERM-01",
            origin_terminal_id=ConfigService.get("terminal_id") or "TERM-01",
            shift_id=shift_id,
        )
        sale._exempt_amount = sale.vat_exempt_amount
        return sale

    @staticmethod
    def _write_sale_lines(
        session: Session, sale: Sale, cart_items: list[dict[str, Any]], composite_map: dict[int, list[CompositeItem]]
    ) -> list[SaleItem]:
        """Add a SaleItem per cart line and take its stock out (components for a composite).

        Handles batch tracking, FEFO splitting, and per-batch deduction (#926).

        Args:
            session: The open session the sale is being written in.
            sale: The flushed sale (id and cashier set).
            cart_items: ``CartService.items``.
            composite_map: ``_fetch_composite_map`` result for the cart's products.

        Returns:
            list[SaleItem]: The created sale items.
        """
        from cbpos.core.services.batch_service import BatchService
        from cbpos.core.services.tax_service import TaxService

        tax_exemptions_enabled = bool(ConfigService.get("item_tax_exemptions"))
        written_items: list[SaleItem] = []
        line_map: dict[str, list[SaleItem]] = {}
        for item in cart_items:
            product = item["product"]
            qty = item["qty"]

            cost = getattr(product, "cost", None)
            unit_cost = round_money(cost) if cost is not None else Decimal("0.00")
            vat_exempt = (
                bool(item.get("vat_exempt", item.get("tax_exempt", False))) if tax_exemptions_enabled else False
            )
            sscl_exempt = bool(item.get("sscl_exempt", False)) if tax_exemptions_enabled else False
            explicit_batch_id = item.get("batch_id")
            allow_expired = item.get("allow_expired", False)
            serials = item.get("serials", [])
            cov_line_id = item.get("covered_line_id")

            if explicit_batch_id is not None:
                # Explicit batch chosen by cashier (via BatchPicker)
                batch = BatchService.validate_batch_allocation(
                    product.id, explicit_batch_id, qty, allow_expired=allow_expired, session=session
                )
                sale_item = SaleItem(
                    sale=sale,
                    sale_id=sale.id,
                    product_id=product.id,
                    qty=qty,
                    unit_price=item["unit_price"],
                    original_price=item["original_price"],
                    discount_type=item.get("discount_type", "NONE"),
                    discount_value=item.get("discount_value", Decimal("0.00")),
                    is_manual_price=item.get("is_manual_price", False),
                    subtotal=item["total"],
                    vat_exempt=vat_exempt,
                    sscl_exempt=sscl_exempt,
                    unit_cost=unit_cost,
                    notes=item.get("note") or None,
                    batch_id=batch.id,
                )
                sale_item.warranties = []
                sale_item._cart_serials = serials
                sale_item._covered_line_id = cov_line_id
                line_id = item.get("line_id")
                if line_id:
                    line_map.setdefault(line_id, []).append(sale_item)
                session.add(sale_item)
                written_items.append(sale_item)
                TransactionService._move_stock(
                    session,
                    composite_map,
                    product.id,
                    -qty,
                    "SALE",
                    sale.id,
                    sale.user_id,
                    batch_id=batch.id,
                    sale_item=sale_item,
                    allow_expired=bool(allow_expired),
                )
            elif getattr(product, "tracks_batches", False):
                # Automated FEFO allocation
                allow_neg = bool(ConfigService.get("allow_negative_stock"))
                allocations = BatchService.allocate_fefo_stock(
                    product.id,
                    qty,
                    allow_negative_stock=allow_neg,
                    allow_expired=bool(item.get("allow_expired", False)),
                    session=session,
                )
                if len(allocations) <= 1:
                    alloc_batch_id = allocations[0][0].id if allocations else None
                    sale_item = SaleItem(
                        sale=sale,
                        sale_id=sale.id,
                        product_id=product.id,
                        qty=qty,
                        unit_price=item["unit_price"],
                        original_price=item["original_price"],
                        discount_type=item.get("discount_type", "NONE"),
                        discount_value=item.get("discount_value", Decimal("0.00")),
                        is_manual_price=item.get("is_manual_price", False),
                        subtotal=item["total"],
                        vat_exempt=vat_exempt,
                        sscl_exempt=sscl_exempt,
                        unit_cost=unit_cost,
                        notes=item.get("note") or None,
                        batch_id=alloc_batch_id,
                    )
                    sale_item.warranties = []
                    sale_item._cart_serials = serials
                    sale_item._covered_line_id = cov_line_id
                    line_id = item.get("line_id")
                    if line_id:
                        line_map.setdefault(line_id, []).append(sale_item)
                    session.add(sale_item)
                    written_items.append(sale_item)
                    TransactionService._move_stock(
                        session,
                        composite_map,
                        product.id,
                        -qty,
                        "SALE",
                        sale.id,
                        sale.user_id,
                        batch_id=alloc_batch_id,
                        sale_item=sale_item,
                        allow_expired=bool(allow_expired),
                    )
                else:
                    # Line split across batches (D28: exact cent allocation, never negative discounts)
                    orig_subtotal = round_money(item["total"])
                    disc_type = item.get("discount_type", "NONE")
                    disc_val = item.get("discount_value", Decimal("0.00"))
                    alloc_qtys = [alloc_q for _, alloc_q in allocations]
                    if disc_type == "FIXED":
                        gross_total = round_money(item.get("subtotal", qty * item["unit_price"]))
                        split_gross = TaxService.allocate_proportional(gross_total, alloc_qtys)
                        effective_disc = min(round_money(disc_val), sum(split_gross, Decimal("0.00")))
                        split_disc_vals = TaxService.allocate_cents(split_gross, effective_disc, weights=split_gross)
                        split_subtotals = [g - d for g, d in zip(split_gross, split_disc_vals, strict=True)]
                    else:
                        split_subtotals = TaxService.allocate_proportional(orig_subtotal, alloc_qtys)
                        split_disc_vals = [disc_val] * len(allocations)
                    serial_offset = 0

                    for idx_alloc, (alloc_b, alloc_q) in enumerate(allocations):
                        line_subtotal = split_subtotals[idx_alloc]
                        line_disc_val = split_disc_vals[idx_alloc]

                        split_item = SaleItem(
                            sale=sale,
                            sale_id=sale.id,
                            product_id=product.id,
                            qty=alloc_q,
                            unit_price=item["unit_price"],
                            original_price=item["original_price"],
                            discount_type=disc_type,
                            discount_value=line_disc_val,
                            is_manual_price=item.get("is_manual_price", False),
                            subtotal=line_subtotal,
                            vat_exempt=vat_exempt,
                            sscl_exempt=sscl_exempt,
                            unit_cost=unit_cost,
                            notes=item.get("note") or None,
                            batch_id=alloc_b.id,
                        )
                        split_item.warranties = []
                        int_q = int(alloc_q)
                        split_item._cart_serials = serials[serial_offset : serial_offset + int_q] if serials else []
                        serial_offset += int_q
                        split_item._covered_line_id = cov_line_id
                        session.add(split_item)
                        written_items.append(split_item)
                        TransactionService._move_stock(
                            session,
                            composite_map,
                            product.id,
                            -alloc_q,
                            "SALE",
                            sale.id,
                            sale.user_id,
                            batch_id=alloc_b.id,
                            sale_item=split_item,
                            allow_expired=bool(allow_expired),
                        )
                    line_id = item.get("line_id")
                    if line_id and written_items:
                        line_map.setdefault(line_id, []).extend(written_items[-len(allocations) :])
            else:
                sale_item = SaleItem(
                    sale=sale,
                    sale_id=sale.id,
                    product_id=product.id,
                    qty=qty,
                    unit_price=item["unit_price"],
                    original_price=item["original_price"],
                    discount_type=item.get("discount_type", "NONE"),
                    discount_value=item.get("discount_value", Decimal("0.00")),
                    is_manual_price=item.get("is_manual_price", False),
                    subtotal=item["total"],
                    vat_exempt=vat_exempt,
                    sscl_exempt=sscl_exempt,
                    unit_cost=unit_cost,
                    notes=item.get("note") or None,
                    batch_id=None,
                )
                sale_item.warranties = []
                sale_item._cart_serials = serials
                sale_item._covered_line_id = cov_line_id
                line_id = item.get("line_id")
                if line_id:
                    line_map.setdefault(line_id, []).append(sale_item)
                session.add(sale_item)
                written_items.append(sale_item)
                TransactionService._move_stock(
                    session,
                    composite_map,
                    product.id,
                    -qty,
                    "SALE",
                    sale.id,
                    sale.user_id,
                    batch_id=None,
                    sale_item=sale_item,
                    allow_expired=bool(allow_expired),
                )

        # Wire covered_item relationships (including all FEFO-split SaleItems)
        for sale_item in written_items:
            cov_id = getattr(sale_item, "_covered_line_id", None)
            if cov_id and cov_id in line_map:
                covered_list = line_map[cov_id]
                sale_item.covered_item = covered_list[0]
                sale_item._covered_items = covered_list

        return written_items

    @staticmethod
    def _load_receipt_relations(sale: Sale) -> None:
        """Load what the receipt needs while the session is still open (prevents DetachedInstanceError).

        Customer, cashier (also for a later print from ReceiptOptionsDialog,
        #681) and each line's product. The customer is loaded even for a
        walk-in sale: reading an unloaded ``sale.customer`` on the detached
        sale raises even when ``customer_id`` is None (#733). Payments are
        loaded where the sale event is built.

        Args:
            sale: The sale, still attached to its session.
        """
        _ = sale.customer
        _ = sale.user
        _ = sale.warranties
        for item in sale.items:
            _ = item.product
            _ = item.warranties
            _ = item.batch

    @staticmethod
    def _normalise_payments(
        payments: list[dict[str, Any]],
        due: Decimal,
        kinds: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Normalise payments against total due.

        - Rejects underpayment (ValueError("underpaid")).
        - Rejects overtender on non-CASH methods (ValueError("non_cash_overpay")).
        - Deducts excess from CASH payments (last to first) down to 0, recording
          tendered_amount on any CASH row whose applied amount was reduced.
        - Preserves Invariant 1: sum(p["amount"]) == due.
        """
        from cbpos.core.constants.status import PaymentMethodKind
        from cbpos.core.services.payment_service import classify_method_name

        due_dec = Decimal(str(due))
        if not payments:
            if due_dec == Decimal("0"):
                return []
            raise ValueError(f"underpaid: Insufficient payment. Paid: 0, Due: {due_dec}")

        normalized = [
            {
                **p,
                "amount": Decimal(str(p["amount"])),
                "tendered_amount": (
                    Decimal(str(p["tendered_amount"])) if p.get("tendered_amount") is not None else None
                ),
            }
            for p in payments
        ]

        def get_kind(item: dict[str, Any]) -> str:
            if kinds and item.get("method") in kinds:
                return kinds[item["method"]]
            return classify_method_name(item.get("method"))

        total_paid = sum(p["amount"] for p in normalized)
        if total_paid < due_dec:
            raise ValueError(f"underpaid: Insufficient payment. Paid: {total_paid}, Due: {due_dec}")

        non_cash_total = sum(p["amount"] for p in normalized if get_kind(p) != PaymentMethodKind.CASH)
        if non_cash_total > due_dec:
            raise ValueError("non_cash_overpay")

        excess = total_paid - due_dec
        if excess > Decimal("0"):
            for p in reversed(normalized):
                if excess <= Decimal("0"):
                    break
                if get_kind(p) == PaymentMethodKind.CASH:
                    orig_amount = p["amount"]
                    deduction = min(orig_amount, excess)
                    p["amount"] = orig_amount - deduction
                    p["tendered_amount"] = orig_amount
                    excess -= deduction

            if excess > Decimal("0"):
                raise ValueError("non_cash_overpay")

        applied_total = sum(p["amount"] for p in normalized)
        assert applied_total == due_dec, f"Invariant 1 violated: sum(applied) {applied_total} != due {due_dec}"

        return normalized

    @staticmethod
    def _execute_sale(
        cart_service: CartService,
        payments: list,
        customer_id: int | None,
        peripherals: TransactionPeripherals,
        loyalty_points_redeemed: int = 0,
        tax_invoice_details: dict | None = None,
        proforma_id: int | None = None,
        credit_limit_override_by: int | None = None,
        customer_sync_uid: str | None = None,
    ) -> Sale:
        """Write the sale in one transaction; see ``process_sale`` for the interface.

        Steps, in order: payment check, stock check, credit charge, sale
        header (numbered), credit ledger row, payments, lines + stock out,
        then load what the receipt needs. Any ValueError rolls everything back.
        """
        if not cart_service.items:
            raise ValueError("empty_cart")

        expected_sync_uid: str | None = None
        if isinstance(customer_sync_uid, str) and customer_sync_uid.strip():
            expected_sync_uid = customer_sync_uid.strip()
        elif customer_sync_uid is None:
            cart_uid = getattr(cart_service, "customer_sync_uid", None)
            if cart_uid is None:
                cart_cust = cart_service.get_customer()
                cart_uid = getattr(cart_cust, "sync_uid", None) if cart_cust is not None else None
            if isinstance(cart_uid, str) and cart_uid.strip():
                expected_sync_uid = cart_uid.strip()

        db = Database()
        with db.get_session() as session:
            resolved_customer_id = customer_id
            if expected_sync_uid is not None:
                pre_customer = TransactionService._resolve_customer(
                    session,
                    customer_id=customer_id,
                    expected_sync_uid=expected_sync_uid,
                    for_update=False,
                )
                resolved_customer_id = pre_customer.id

            # 0. Loyalty redemption validation & application (ADR-0002)
            if loyalty_points_redeemed > 0:
                raw_totals = cart_service.get_totals()
                pre_loyalty_total = raw_totals["subtotal"] - raw_totals["cart_discount"]
                can_redeem, reason = LoyaltyService.can_redeem_points(
                    resolved_customer_id, loyalty_points_redeemed, pre_loyalty_total, session=session
                )
                if not can_redeem:
                    raise ValueError(f"Loyalty redemption failed: {reason}")

            # 1. Validate payment, stock and cashier
            has_cust = bool(resolved_customer_id or cart_service.get_customer())
            totals = cart_service.get_totals(loyalty_points=loyalty_points_redeemed, has_customer=has_cust)
            total_amount = totals["final_total"]

            # Resolve payment method kinds and validate payment methods exist
            existing_methods = {m.name.casefold(): m for m in session.query(PaymentMethod).all()}
            resolved_methods = {}
            for p in payments:
                key = (p.get("method") or "").strip().casefold()
                m_obj = existing_methods.get(key)
                if not m_obj:
                    raise ValueError(f"unknown_payment_method: '{p.get('method')}'")
                resolved_methods[p["method"]] = m_obj

            kinds = {p["method"]: resolved_methods[p["method"]].kind for p in payments}
            payments = TransactionService._normalise_payments(payments, total_amount, kinds)

            # Pre-fetch composite items for all cart products (avoids N+1 queries later)
            cart_items = cart_service.items
            composite_map = TransactionService._fetch_composite_map(
                session, [item["product"].id for item in cart_items]
            )
            TransactionService._check_stock(session, cart_items, composite_map)

            # Batched warranty policy resolution, whole-unit and serial validation (#822, #823)
            from cbpos.core.services.warranty_service import WarrantyService

            policy_map: dict[int, Any] = {}
            if WarrantyService.is_enabled(session=session):
                cart_pids = [item["product"].id for item in cart_items]
                policy_map = WarrantyService.resolve_policies_for_products(session, cart_pids)
                all_entered_serials: set[str] = set()

                for item in cart_items:
                    prod = item["product"]
                    p_id = prod.id
                    has_policy = policy_map.get(p_id) is not None
                    s_mode = getattr(prod, "serial_mode", "OFF") or "OFF"
                    qty = item["qty"]

                    if has_policy or s_mode in ("OPTIONAL", "REQUIRED"):
                        if qty <= Decimal("0") or qty % Decimal("1") != Decimal("0"):
                            from cbpos.i18n import _t

                            raise ValueError(
                                _t("errors.warranty_whole_units", default="Warranty items must be sold in whole units")
                            )

                    if s_mode == "REQUIRED":
                        int_qty = int(qty)
                        serials = item.get("serials", [])
                        if len(serials) < int_qty or any(not s or not str(s).strip() for s in serials[:int_qty]):
                            from cbpos.i18n import _t

                            raise ValueError(
                                _t(
                                    "errors.serial_required",
                                    name=getattr(prod, "name_en", ""),
                                    default=f"Serial/IMEI number is required for '{getattr(prod, 'name_en', '')}'",
                                )
                            )

                    # Validate cart-wide uniqueness of entered serials
                    for s in item.get("serials", []):
                        if s and str(s).strip():
                            clean_s = str(s).strip().upper()
                            if clean_s in all_entered_serials:
                                from cbpos.i18n import _t

                                raise ValueError(
                                    _t(
                                        "errors.duplicate_serial_in_cart",
                                        serial=clean_s,
                                        default=f"Duplicate serial number '{clean_s}' in cart",
                                    )
                                )
                            all_entered_serials.add(clean_s)

            current_user = AuthService.get_current_user()
            if not current_user:
                raise ValueError("No user logged in.")
            cashier_id = current_user.id

            # 2. Lock customer (by sync_uid when known) and charge credit
            locked_customer = TransactionService._resolve_customer(
                session,
                customer_id=resolved_customer_id,
                expected_sync_uid=expected_sync_uid,
                for_update=True,
            )
            if expected_sync_uid is not None and locked_customer is not None:
                resolved_customer_id = locked_customer.id
            credit_charge = TransactionService._charge_credit(
                session,
                payments,
                resolved_customer_id,
                kinds=kinds,
                credit_limit_override_by=credit_limit_override_by,
                expected_sync_uid=expected_sync_uid,
                locked_customer=locked_customer,
            )

            # Look up and lock open shift for this cashier on this terminal (#884, #1124)
            terminal_id = ConfigService.get("terminal_id") or "TERM-01"
            open_shift = session.scalars(
                select(Shift.id)
                .where(
                    Shift.user_id == cashier_id,
                    Shift.terminal_id == terminal_id,
                    Shift.status == ShiftStatus.OPEN,
                )
                .with_for_update()
            ).first()

            # 3. Write the numbered sale header, then its credit ledger row
            sale = TransactionService._new_sale(totals, payments, cashier_id, resolved_customer_id, shift_id=open_shift)
            TransactionService._insert_numbered(session, sale, "SALE")
            TransactionService._record_credit_charge(session, sale, credit_charge)
            if credit_charge is not None and credit_limit_override_by is not None:
                cust_row = session.get(Customer, resolved_customer_id)
                if cust_row and cust_row.current_debt > cust_row.credit_limit:
                    session.add(
                        AuditLog(
                            user_id=credit_limit_override_by,
                            action="CREDIT_LIMIT_OVERRIDE",
                            event_type="TRANSACTION",
                            details=(
                                f"Approved credit limit override on {sale.document_number} "
                                f"for {cust_row.name} (new balance: {cust_row.current_debt}, "
                                f"limit: {cust_row.credit_limit})"
                            ),
                        )
                    )

            # 4. Payments, then lines + stock out
            for p in payments:
                m_obj = resolved_methods[p["method"]]
                session.add(
                    SalePayment(
                        sale_id=sale.id,
                        payment_method=p["method"],
                        method_kind=m_obj.kind,
                        amount=p["amount"],
                        tendered_amount=p.get("tendered_amount"),
                    )
                )
            written_items = TransactionService._write_sale_lines(session, sale, cart_items, composite_map)
            session.flush()

            # 4a. Register per-unit warranties for covered lines (#822, #823, #829)
            if WarrantyService.is_enabled(session=session):
                plan_sale_items = [
                    si for si in written_items if (getattr(si.product, "is_warranty_plan", False) is True)
                ]
                items_with_policies_and_serials = [
                    (si, policy_map[si.product_id], getattr(si, "_cart_serials", []))
                    for si in written_items
                    if policy_map.get(si.product_id) is not None
                ]
                if items_with_policies_and_serials or plan_sale_items:
                    WarrantyService.register_for_sale_in_session(
                        session,
                        sale,
                        items_with_policies_and_serials,
                        plan_sale_items=plan_sale_items,
                    )

            # 4b. Loyalty redemption deduction (ADR-0002)
            if sale.loyalty_points_redeemed > 0:
                LoyaltyService.record_redemption(session, sale, sale.loyalty_points_redeemed)

            # 4c. Loyalty points earned on final bill (#747)
            LoyaltyService.record_sale_points(session, sale)

            # 4d. Optional atomic TaxInvoice issuance at checkout (#814)
            tax_invoice_serial: str | None = None
            if tax_invoice_details:
                from cbpos.core.services.tax_invoice_service import TaxInvoiceService

                ti = TaxInvoiceService._create_tax_invoice_in_session(
                    session=session,
                    sale=sale,
                    buyer_details=tax_invoice_details,
                    user_id=cashier_id,
                )
                if ti is not None:
                    tax_invoice_serial = ti.serial_number

            # 4d2. Optional atomic proforma conversion (#1100 P0 #8)
            proforma_converted = False
            if proforma_id:
                from cbpos.core.services.proforma_service import ProformaService

                proforma_converted = ProformaService.mark_converted_in_session(session, proforma_id, sale.id)

            # 4e. Atomically purge autosaved cart for this terminal (#932)
            from cbpos.core.services.cart_autosave_service import CartAutosaveService

            CartAutosaveService.delete_autosave_in_session(session, terminal_id)

            # 5. Eager-load relationships before session closes (prevents DetachedInstanceError)
            TransactionService._load_receipt_relations(sale)
            sale._proforma_converted = proforma_converted
            sale._tax_invoice_serial = tax_invoice_serial

            # 6. The event carries the loaded, soon-detached sale (payments & kinds loaded here too)
            completed = SaleCompleted(
                sale,
                tuple(p.payment_method for p in sale.payments),
                tuple(p.method_kind for p in sale.payments),
            )

        # 7. Hardware -- only once the context manager has committed. The sale
        # is saved whatever the printer does, so a hardware error is only logged.
        try:
            peripherals.sale_completed(completed)
        except Exception as e:
            logger.error("Receipt/drawer for %s failed: %s", sale.document_number, e)
        return sale

    @staticmethod
    def get_void_reasons() -> list[dict]:
        """List the selectable void reason codes.

        Returns:
            list[dict]: ``{"id", "code", "description"}`` per VoidReason row, ordered by id.
        """
        db = Database()
        with db.get_session() as session:
            rows = session.query(VoidReason).order_by(VoidReason.id).all()
            return [{"id": r.id, "code": r.code, "description": r.description} for r in rows]

    @staticmethod
    def void_sale(sale_id: int, user_id: int, reason: str, reason_id: int | None = None) -> bool:
        """Mark sale as VOID and reverse stock deduction.

        Security: Caller must ensure user has permission.
        Uses StockService for proper audit trail and handles composites.

        Args:
            sale_id: ID of the sale to void.
            user_id: User performing the void.
            reason: Human-readable reason, written to the audit log.
            reason_id: Optional VoidReason id, stored on the document.

        Returns:
            bool: True if the sale was voided.
        """
        db = Database()
        try:
            with db.get_session() as session:
                sale = session.get(
                    Sale,
                    sale_id,
                    with_for_update=True,
                    options=[selectinload(Sale.items).selectinload(SaleItem.components)],
                )
                if not sale:
                    return False

                if sale.status == "VOID":
                    return False  # Already voided

                # Cannot void a refund document (#848)
                if sale.payment_method == "REFUND" or sale.refund_of_sale_id is not None:
                    raise ValueError("cannot_void_refund")

                # Cannot void a sale that has already been refunded (#847, #914)
                already_refunded = session.query(Sale.id).filter(Sale.refund_of_sale_id == sale_id).first() is not None
                if already_refunded:
                    raise ValueError("sale_has_refund")

                # Cannot void a sale that has an issued Tax Invoice (VAT Act No. 14 of 2002 s.25)
                from cbpos.core.models.tax_invoice import TaxInvoice

                has_tax_invoice = session.query(TaxInvoice.id).filter_by(sale_id=sale.id).first() is not None
                if has_tax_invoice:
                    raise ValueError("cannot_void_tax_invoice_sale")

                sale.status = "VOID"
                if reason_id:
                    sale.void_reason_id = reason_id

                # Restore persisted bundle component allocations first (R08, R09),
                # then any remaining recorded SALE StockMovement rows (D18).
                sale_movements = TransactionService._fetch_sale_movements(session, sale.id)
                restored_by_pair: dict[tuple[int, int | None], Decimal] = {}
                restored_item_ids: set[int] = set()
                for item in sorted(sale.items, key=lambda it: (it.id is None, it.id or 0)):
                    if item.qty > Decimal("0.000") and item.components:
                        item_restored = TransactionService._restore_item_components(
                            session,
                            item,
                            "VOID",
                            sale.id,
                            user_id,
                            restore_all=True,
                        )
                        restored_item_ids.add(item.id)
                        for pair, qty_restored in item_restored.items():
                            restored_by_pair[pair] = round_qty(
                                restored_by_pair.get(pair, Decimal("0.000")) + qty_restored
                            )

                if sale_movements:
                    for mv in sale_movements:
                        pair = (mv.product_id, mv.batch_id)
                        mv_qty = round_qty(abs(mv.qty_change))
                        credit_left = restored_by_pair.get(pair, Decimal("0.000"))
                        if credit_left > Decimal("0.000"):
                            consumed = min(credit_left, mv_qty)
                            restored_by_pair[pair] = round_qty(credit_left - consumed)
                            mv_qty = round_qty(mv_qty - consumed)
                        if mv_qty > Decimal("0.000"):
                            TransactionService._restore_single_stock(
                                session,
                                mv.product_id,
                                mv_qty,
                                "VOID",
                                sale.id,
                                user_id,
                                batch_id=mv.batch_id,
                            )
                elif not TransactionService._is_persisted_real_sale(sale):
                    # Legacy/synthetic sale created without StockMovement rows
                    unrestored_items = [item for item in sale.items if item.id not in restored_item_ids]
                    if unrestored_items:
                        product_ids = [item.product_id for item in unrestored_items]
                        composite_map = TransactionService._fetch_composite_map(session, product_ids)
                        for item in unrestored_items:
                            TransactionService._move_stock(
                                session,
                                composite_map,
                                item.product_id,
                                item.qty,
                                "VOID",
                                sale.id,
                                user_id,
                                batch_id=item.batch_id,
                            )

                # Give back any credit this sale put on the customer's book,
                # in this same transaction (#715).
                CustomerCreditService.reverse_credit_sale_in_session(
                    session, sale, "VOID", user_id, reference_doc=sale.document_number
                )

                # Give back any loyalty points earned on this sale (#747)
                LoyaltyService.reverse_sale_points(session, sale, reason="VOID")
                # Return any loyalty points redeemed on this sale (#755)
                LoyaltyService.return_redeemed_points(session, sale, reason="VOID")

                # Void any active warranties associated with this sale (#822)
                from cbpos.core.services.warranty_service import WarrantyService

                WarrantyService.void_sale_warranties_in_session(session, sale.id, user_id)

                logger.info("VOID Sale %s by User %s: %s", sale.document_number, user_id, reason)

                log = AuditLog(
                    user_id=user_id,
                    action="VOID_SALE",
                    event_type="TRANSACTION",
                    details=f"Voided sale {sale.document_number}. Reason: {reason}",
                )
                session.add(log)
            return True
        except ValueError:
            raise
        except Exception as e:
            logger.error("Void Sale Failed: %s", e)
            return False

    @staticmethod
    def _build_refund_receipt(
        session: Session, original_sale: Sale, refund_sale: Sale, credit_reversed: Decimal = Decimal("0.00")
    ) -> list[dict] | None:
        """Build the refund voucher with `ReceiptBuilder` (None if it can't be built).

        A receipt problem must never undo a refund, so errors are logged.
        ``credit_reversed`` is the part taken off the customer's credit rather
        than handed back (#715); the voucher shows the split when it's non-zero.
        """
        try:
            authorizer = session.get(User, refund_sale.user_id)
            return ReceiptBuilder.build_refund_receipt(
                refund_sale,
                refund_amount=abs(refund_sale.total_amount),
                authorized_by=authorizer.username if authorizer else "",
                refund_timestamp=refund_sale.date,
                credit_reversed=credit_reversed,
                original_document_number=original_sale.document_number or str(original_sale.id),
            )
        except Exception as e:
            logger.error("Could not build refund receipt for %s: %s", refund_sale.document_number, e)
            return None

    @staticmethod
    def refund_breakdown(sale_id: int) -> RefundBreakdown | None:
        """Split a full refund of a sale into money handed back and credit given back (#715).

        A refund of a credit sale takes the credit part off the customer's
        debt (``CustomerCreditService.reverse_credit_sale_in_session``), so
        only the rest is handed back -- the refund screens show both parts so
        a credit sale isn't paid back twice. Uses the same rule and cap as the
        reversal itself (``CustomerCreditService.credit_to_reverse``).

        Args:
            sale_id: ID of the original sale.

        Returns:
            The split, or None if the sale doesn't exist. A sale that is
            voided, already refunded, or itself a refund is not refundable and
            reports 0.00 for both parts.
        """
        db = Database()
        with db.get_session() as session:
            sale = session.get(Sale, sale_id)
            if not sale:
                return None

            customer = session.get(Customer, sale.customer_id) if sale.customer_id else None
            customer_name = customer.name if customer else ""
            total = round_money(sale.total_amount or 0)
            already_refunded = session.query(Sale.id).filter(Sale.refund_of_sale_id == sale_id).first() is not None
            refundable = (
                sale.status != DocumentStatus.VOID
                and sale.payment_method != PaymentMethodType.REFUND
                and not already_refunded
            )
            if not refundable:
                return RefundBreakdown(total, ZERO_MONEY, ZERO_MONEY, customer_name)

            credit = CustomerCreditService.credit_to_reverse(session, sale)
            return RefundBreakdown(
                total=total,
                cash_back=refund_cash_back(total, credit),
                credit_reversed=credit,
                customer_name=customer_name,
            )

    @staticmethod
    def process_refund(
        original_sale_id: int,
        refund_reason: str,
        user_id: int,
        *,
        peripherals: TransactionPeripherals | None = None,
    ) -> bool:
        """
        Process a full refund for a previous sale.
        Creates a negative transaction and restores stock via StockService
        for proper audit trail.

        The refund voucher reaches the hardware through the peripherals port,
        only once the refund has committed (#734).

        Args:
            original_sale_id: ID of the original sale to refund
            refund_reason: Reason for the refund
            user_id: Current user ID processing the refund
            peripherals: Hardware adapter for this refund only; defaults to the
                installed one (``use_peripherals``).

        Returns:
            bool: True if the refund was committed (whatever the printer does).
        """
        from cbpos.core.services.refund_service import RefundLineRequest, RefundService

        try:
            refundable = RefundService.refundable_lines(original_sale_id)
            requests = [
                RefundLineRequest(sale_item_id=line.sale_item_id, qty=line.remaining_qty, reason=refund_reason)
                for line in refundable
                if line.remaining_qty > Decimal("0.000")
            ]
            if not requests:
                db = Database()
                with db.get_session() as session:
                    sale = session.get(Sale, original_sale_id)
                    if not sale:
                        raise ValueError(f"Sale ID {original_sale_id} not found.")
                    if sale.status == DocumentStatus.VOID:
                        raise ValueError("Cannot refund a voided sale.")
                    if sale.payment_method == "REFUND" or sale.refund_of_sale_id is not None:
                        raise ValueError("Cannot refund a refund transaction.")
                    if sale.items:
                        raise ValueError("Sale already refunded")
                    already_refunded = (
                        session.query(Sale.id).filter(Sale.refund_of_sale_id == original_sale_id).first() is not None
                    )
                    if already_refunded:
                        raise ValueError("Sale already refunded")

            RefundService.refund(
                original_sale_id,
                requests,
                refund_reason,
                user_id,
                peripherals=peripherals,
            )
            return True
        except ValueError:
            raise
        except Exception as e:
            logger.error("Refund Failed: %s", e)
            return False

    @staticmethod
    def lock_order(sale_id: int) -> bool:
        """
        Lock an order to prevent further edits.
        Useful for pre-payments or finalized but unpaid orders.
        """
        db = Database()
        try:
            with db.get_session() as session:
                sale = session.get(Sale, sale_id)
                if not sale:
                    return False

                sale.status = "LOCKED"
            return True
        except Exception as e:
            logger.error("Lock Order Failed: %s", e)
            return False

    @staticmethod
    def transfer_order(sale_id: int, target_user_id: int) -> bool:
        """
        Transfer ownership of an order to another user.
        """
        from cbpos.core.models import User

        db = Database()
        try:
            with db.get_session() as session:
                sale = session.get(Sale, sale_id)
                target_user = session.get(User, target_user_id)

                if not sale or not target_user:
                    return False

                old_user_id = sale.user_id
                sale.user_id = target_user_id

                # Audit Log
                log = AuditLog(
                    user_id=old_user_id,
                    action="TRANSFER_ORDER",
                    event_type="TRANSACTION",
                    details=f"Order {sale.document_number} transferred to {target_user.username}",
                )
                session.add(log)
            return True
        except Exception as e:
            logger.error("Transfer Order Failed: %s", e)
            return False


# Backward compatibility — callers can still import from here
from cbpos.core.services.sale_query_service import SaleQueryService  # noqa: F401, E402
from cbpos.core.services.suspended_transaction_service import SuspendedTransactionService  # noqa: F401, E402
