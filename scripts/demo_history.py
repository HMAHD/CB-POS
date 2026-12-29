"""Related demo records, written inside the caller's first-run transaction."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from cbpos.core import models as m


def seed_accounts(session, admin, customers, suppliers, now):
    for customer in customers:
        if customer.is_company:
            session.add(
                m.CustomerContact(
                    customer_id=customer.id,
                    name=customer.name,
                    role="Purchasing",
                    phone=customer.phone,
                    email=customer.email,
                )
            )
        if customer.current_debt:
            amount = (customer.current_debt / 4).quantize(Decimal("0.01"))
            payment = m.CustomerPayment(
                customer_id=customer.id, amount=amount, payment_method="Cash", user_id=admin.id, timestamp=now
            )
            session.add(payment)
            session.flush()
            customer.current_debt -= amount
            session.add(
                m.CustomerLedgerEntry(
                    customer_id=customer.id,
                    entry_type="PAYMENT",
                    amount=-amount,
                    balance_after=customer.current_debt,
                    reference_id=payment.id,
                    reference_doc=f"PMT-{payment.id}",
                    user_id=admin.id,
                    timestamp=now,
                )
            )

    for supplier in suppliers:
        if supplier.current_payable:
            session.add(
                m.SupplierLedgerEntry(
                    supplier_id=supplier.id,
                    entry_type="OPENING",
                    amount=supplier.current_payable,
                    balance_after=supplier.current_payable,
                    user_id=admin.id,
                    timestamp=now - timedelta(days=45),
                )
            )
        purchases = session.query(m.Purchase).filter_by(supplier_id=supplier.id).order_by(m.Purchase.date).all()
        for receipt in purchases:
            supplier.current_payable += receipt.total_cost
            session.add(
                m.SupplierLedgerEntry(
                    supplier_id=supplier.id,
                    entry_type="PURCHASE",
                    amount=receipt.total_cost,
                    balance_after=supplier.current_payable,
                    reference_id=receipt.id,
                    reference_doc=receipt.document_number,
                    user_id=admin.id,
                    timestamp=receipt.date,
                )
            )
        if purchases:
            amount = (purchases[-1].total_cost / 2).quantize(Decimal("0.01"))
            payment = m.SupplierPayment(
                supplier_id=supplier.id,
                amount=amount,
                payment_method="Bank Transfer",
                user_id=admin.id,
                payment_date=now.date(),
                timestamp=now,
            )
            session.add(payment)
            session.flush()
            supplier.current_payable -= amount
            session.add(
                m.SupplierLedgerEntry(
                    supplier_id=supplier.id,
                    entry_type="PAYMENT",
                    amount=-amount,
                    balance_after=supplier.current_payable,
                    reference_id=payment.id,
                    reference_doc=f"PMT-{payment.id}",
                    user_id=admin.id,
                    timestamp=now,
                )
            )


def seed_documents(session, admin, customers, products, now):
    session.add(m.LocalIdentity(db_instance_id=str(uuid4())))
    companies = [c for c in customers if c.is_company]
    for index, customer in enumerate(companies, 1):
        date = now - timedelta(days=index)
        lines = [
            m.ProformaItem(
                product_id=p.id, product_name=p.name_en, quantity=index, unit_price=p.price, line_total=p.price * index
            )
            for p in products[: index + 1]
        ]
        session.add(
            m.Proforma(
                document_number=f"QUO-{date.year}-{index:05d}",
                date=date,
                user_id=admin.id,
                status="QUOTE",
                customer_id=customer.id,
                expiry_date=date.date() + timedelta(days=30),
                total_amount=sum(line.line_total for line in lines),
                items=lines,
            )
        )
    by_supplier = defaultdict(list)
    for p in products:
        if p.default_supplier_id and not p.is_service and not p.is_weighted:
            by_supplier[p.default_supplier_id].append(p)
    for index, (supplier_id, stock) in enumerate(by_supplier.items(), 1):
        date = now - timedelta(days=index)
        lines = [m.PurchaseOrderItem(product_id=p.id, qty_ordered=12, expected_cost=p.cost) for p in stock[:3]]
        session.add(
            m.PurchaseOrder(
                document_number=f"PO-{date.year}-{index:05d}",
                date=date,
                user_id=admin.id,
                supplier_id=supplier_id,
                status="ORDERED",
                items=lines,
            )
        )
    for claim in session.query(m.WarrantyClaim):
        session.add(
            m.WarrantyClaimEvent(claim_id=claim.id, to_status="INTAKE", user_id=admin.id, event_time=claim.intake_date)
        )
        if claim.resolved_at:
            session.add(
                m.WarrantyClaimEvent(
                    claim_id=claim.id,
                    from_status="INTAKE",
                    to_status=claim.claim_status,
                    user_id=admin.id,
                    event_time=claim.resolved_at,
                )
            )


def seed_movements(session, admin, products, now):
    """Rebuild running quantities from opening stock and dated documents."""
    changes = defaultdict(list)
    for sale in session.query(m.Sale).filter_by(status="COMPLETED"):
        for line in sale.items:
            changes[line.product_id].append((sale.date, sale, -line.qty, "SALE"))
    for receipt in session.query(m.Purchase):
        for line in receipt.items:
            changes[line.product_id].append((receipt.date, receipt, line.qty_received, "PURCHASE"))
    opened = now - timedelta(days=90)
    for product in products:
        if product.is_service or product.is_composite:
            continue
        events = sorted(changes[product.id], key=lambda row: row[0])
        # Preserve catalog quantities wherever possible without a negative historical balance.
        balance = product.stock_qty
        for _, _, delta, _ in reversed(events):
            balance = max(Decimal(0), balance - delta)
        session.add(
            m.StockMovement(
                product_id=product.id,
                user_id=admin.id,
                timestamp=opened,
                qty_change=balance,
                balance_after=balance,
                type="OPENING",
            )
        )
        for date, document, delta, kind in events:
            balance += delta
            session.add(
                m.StockMovement(
                    product_id=product.id,
                    user_id=document.user_id,
                    timestamp=date,
                    qty_change=delta,
                    balance_after=balance,
                    type=kind,
                    document_id=document.id,
                )
            )
        product.stock_qty = balance
