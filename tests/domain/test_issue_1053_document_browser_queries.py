"""Regression tests for #1053: bounded polymorphic SQL queries in DocumentBrowserService."""

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import event

from cbpos.core.models import Customer, Proforma, Purchase, PurchaseOrder, Role, Sale, Supplier, User
from cbpos.core.services.document_browser_service import DocumentBrowserService


def _seed_mixed_documents(db_session) -> dict[str, str]:
    role = Role(name="Cashier_1053")
    user = User(username="doc_cashier", pin_hash="hash_1053", role=role, is_active=True)
    cust_a = Customer(name="Nimal Perera", phone="0771053001")
    cust_b = Customer(name="Kamala Silva", phone="0771053002")
    sup = Supplier(company_name="Serendib Wholesale", phone="0111053000", is_active=True)
    db_session.add_all([role, user, cust_a, cust_b, sup])
    db_session.flush()

    base = datetime(2026, 6, 1, 9, 0, 0)
    docs = []
    # 20 Sales (half linked to cust_a, half walk-in), 20 Purchases, 15 Proformas, 5 PurchaseOrders
    for idx in range(60):
        dt = base + timedelta(minutes=idx)
        kind = idx % 4
        if idx < 55 and kind == 0:
            cust_id = cust_a.id if (idx % 8 == 0) else None
            docs.append(
                Sale(
                    document_number=f"INV-1053-{idx:03d}",
                    date=dt,
                    user_id=user.id,
                    status="COMPLETED" if idx % 6 else "VOID",
                    customer_id=cust_id,
                    total_amount=Decimal("100.00") + idx,
                    payment_method="CASH",
                )
            )
        elif idx < 55 and kind == 1:
            docs.append(
                Purchase(
                    document_number=f"GRN-1053-{idx:03d}",
                    date=dt,
                    user_id=user.id,
                    status="COMPLETED",
                    supplier_id=sup.id,
                    total_cost=Decimal("500.00") + idx,
                )
            )
        elif idx < 55:
            cust_id = cust_b.id if (idx % 3 == 0) else None
            docs.append(
                Proforma(
                    document_number=f"PRF-1053-{idx:03d}",
                    date=dt,
                    user_id=user.id,
                    status="COMPLETED",
                    customer_id=cust_id,
                    total_amount=Decimal("250.00") + idx,
                )
            )
        else:
            docs.append(
                PurchaseOrder(
                    document_number=f"PO-1053-{idx:03d}",
                    date=dt,
                    user_id=user.id,
                    status="DRAFT",
                    supplier_id=sup.id,
                )
            )
    db_session.add_all(docs)
    db_session.commit()
    return {"username": user.username, "cust_a": cust_a.name, "cust_b": cust_b.name, "sup": sup.company_name}


def _count_queries(engine, fn):
    statements: list[str] = []

    def _listener(conn, cursor, statement, parameters, context, executemany):
        if "SAVEPOINT" not in statement.upper():
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", _listener)
    return result, statements


def test_issue_1053_search_documents_query_count_is_bounded_and_preserves_fields(db_session):
    names = _seed_mixed_documents(db_session)
    engine = db_session.get_bind()

    one_res, one_sql = _count_queries(engine, lambda: DocumentBrowserService.search_documents(per_page=1))
    fifty_res, fifty_sql = _count_queries(engine, lambda: DocumentBrowserService.search_documents(per_page=50))

    assert len(one_sql) <= 2
    assert len(fifty_sql) <= 2
    assert len(fifty_sql) == len(one_sql)

    assert one_res["total"] == 60
    assert fifty_res["total"] == 60
    assert len(one_res["documents"]) == 1
    assert len(fifty_res["documents"]) == 50

    # Verify descending date order and non-mapped subtype handling
    dates = [r["date"] for r in fifty_res["documents"]]
    assert dates == sorted(dates, reverse=True)
    po_rows = [r for r in fifty_res["documents"] if r["type"] == "PURCHASE_ORDER"]
    assert len(po_rows) == 5
    assert all(r["entity_name"] == "" and r["total_amount"] is None for r in po_rows)

    # Verify exact Sale, Purchase, and Proforma field preservation
    sale_res = DocumentBrowserService.search_documents(doc_type="SALE", per_page=50)
    assert sale_res["total"] > 0
    assert all(r["type"] == "SALE" and r["username"] == names["username"] for r in sale_res["documents"])
    assert any(r["entity_name"] == names["cust_a"] for r in sale_res["documents"])
    assert any(r["entity_name"] == "" for r in sale_res["documents"])
    assert all(isinstance(r["total_amount"], Decimal) for r in sale_res["documents"])

    purch_res = DocumentBrowserService.search_documents(doc_type="PURCHASE", per_page=50)
    assert purch_res["total"] > 0
    assert all(
        r["entity_name"] == names["sup"] and r["total_amount"] >= Decimal("500.00") for r in purch_res["documents"]
    )

    proforma_res = DocumentBrowserService.search_documents(doc_type="PROFORMA", per_page=50)
    assert proforma_res["total"] > 0
    assert any(r["entity_name"] == names["cust_b"] for r in proforma_res["documents"])

    # Verify status, search_term, and pagination filters
    void_res = DocumentBrowserService.search_documents(status="VOID", per_page=50)
    assert void_res["total"] > 0
    assert all(r["status"] == "VOID" for r in void_res["documents"])

    term_res = DocumentBrowserService.search_documents(search_term="GRN-1053-005")
    assert term_res["total"] == 1
    assert term_res["documents"][0]["document_number"] == "GRN-1053-005"

    page2 = DocumentBrowserService.search_documents(page=2, per_page=25)
    assert page2["page"] == 2
    assert len(page2["documents"]) == 25
    assert page2["total"] == 60
