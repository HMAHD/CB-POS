from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Product, Purchase, Role, StockMovement, Supplier, SupplierLedgerEntry, User
from cbpos.core.services.purchase_service import GrnLine, GrnRequest, PurchaseService

_counter = 0


@pytest.fixture
def test_user(db_session):
    global _counter
    _counter += 1
    p_grn = db_session.query(Permission).filter_by(code=Permissions.PURCHASE_CREATE_GRN).first()
    if not p_grn:
        p_grn = Permission(code=Permissions.PURCHASE_CREATE_GRN, description="Create GRN", group="Purchase")
        db_session.add(p_grn)
    role = Role(name=f"PurchTestRole_{_counter}", permissions=[p_grn])
    user = User(username=f"purch_test_user_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


@pytest.fixture
def test_supplier(db_session):
    global _counter
    _counter += 1
    supplier = Supplier(company_name=f"Purch Test Supplier {_counter}", current_payable=Decimal("0.00"))
    db_session.add(supplier)
    db_session.flush()
    return supplier


@pytest.fixture
def test_product(db_session):
    global _counter
    _counter += 1
    product = Product(
        name_en=f"PurchTestProduct_{_counter}",
        barcode=f"PUR{_counter:04d}",
        price=Decimal("100.00"),
        cost=Decimal("500.00"),
        stock_qty=Decimal("100.000"),
    )
    db_session.add(product)
    db_session.flush()
    return product


def test_purchasing_legacy_flow(db_session, test_user, test_supplier, test_product):
    initial_qty = test_product.stock_qty
    initial_cost = test_product.cost

    # 1. Create GRN (Draft)
    purchase = PurchaseService.create_purchase(
        supplier_id=test_supplier.id,
        reference_external="INV-TEST-001",
        user_id=test_user.id,
    )
    assert purchase.document_number is not None

    # 2. Commit GRN
    new_qty = Decimal("100.000")
    new_cost = Decimal("600.00")
    items_data = [{"product_id": test_product.id, "qty": new_qty, "cost": new_cost}]

    PurchaseService.commit_purchase(purchase.id, items_data)

    db_session.refresh(test_product)
    assert test_product.stock_qty == initial_qty + new_qty

    expected_cost = ((initial_qty * initial_cost) + (new_qty * new_cost)) / (initial_qty + new_qty)
    assert abs(test_product.cost - expected_cost) < Decimal("0.01")

    movement = db_session.query(StockMovement).filter_by(document_id=purchase.id).first()
    assert movement is not None
    assert movement.qty_change == new_qty


def test_issue_919_failure_midway_rolls_back_all(db_session, test_user, test_supplier, test_product, monkeypatch):
    initial_qty = test_product.stock_qty
    initial_cost = test_product.cost
    initial_payable = test_supplier.current_payable

    # Commit setup data so rollback inside receive_goods rolls back only the GRN
    db_session.commit()

    # Patch SupplierPayableService.record_purchase_in_session to simulate an error midway
    def _mock_record_error(*args, **kwargs):
        raise RuntimeError("Injected database failure in ledger recording")

    monkeypatch.setattr(
        "cbpos.core.services.purchase_service.SupplierPayableService.record_purchase_in_session",
        _mock_record_error,
    )

    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no="INV-FAIL-001",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("5.000"), unit_cost=Decimal("75.00"))],
        user_id=test_user.id,
    )

    with pytest.raises(RuntimeError, match="Injected database failure"):
        PurchaseService.receive_goods(req)

    db_session.expire_all()
    assert db_session.query(Purchase).count() == 0
    assert db_session.query(StockMovement).count() == 0
    assert db_session.query(SupplierLedgerEntry).count() == 0

    reloaded_product = db_session.get(Product, test_product.id)
    assert reloaded_product.stock_qty == initial_qty
    assert reloaded_product.cost == initial_cost

    reloaded_supplier = db_session.get(Supplier, test_supplier.id)
    assert reloaded_supplier.current_payable == initial_payable


def test_issue_919_receive_goods_invalid_vat(db_session, test_user, test_supplier, test_product):
    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no="INV-BAD-VAT",
        input_vat=Decimal("-15.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("5.000"), unit_cost=Decimal("50.00"))],
        user_id=test_user.id,
    )

    with pytest.raises(ValueError, match="grn_invalid_vat"):
        PurchaseService.receive_goods(req)

    db_session.expire_all()
    assert db_session.query(Purchase).count() == 0


def test_issue_902_service_rejects_nonpositive_qty_negative_cost(db_session, test_user, test_supplier, test_product):
    purchase = PurchaseService.create_purchase(test_supplier.id, "INV-902-1", test_user.id)

    # Qty = 0 rejected
    with pytest.raises(ValueError):
        PurchaseService.commit_purchase(
            purchase.id, [{"product_id": test_product.id, "qty": Decimal("0"), "cost": Decimal("10.00")}]
        )

    # Qty < 0 rejected
    with pytest.raises(ValueError):
        PurchaseService.commit_purchase(
            purchase.id, [{"product_id": test_product.id, "qty": Decimal("-5.000"), "cost": Decimal("10.00")}]
        )

    # Cost < 0 rejected
    with pytest.raises(ValueError):
        PurchaseService.commit_purchase(
            purchase.id, [{"product_id": test_product.id, "qty": Decimal("5.000"), "cost": Decimal("-10.00")}]
        )


def test_issue_919_receive_goods_success(db_session, test_user, test_supplier, test_product):
    initial_qty = test_product.stock_qty

    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no="INV-OK-001",
        input_vat=Decimal("25.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("10.000"), unit_cost=Decimal("600.00"))],
        user_id=test_user.id,
    )

    purchase = PurchaseService.receive_goods(req)
    assert purchase.status == "COMPLETED"
    assert purchase.document_number.startswith("GRN-")
    assert purchase.total_cost == Decimal("6000.00")
    assert purchase.input_vat == Decimal("25.00")

    db_session.expire_all()
    reloaded_prod = db_session.get(Product, test_product.id)
    assert reloaded_prod.stock_qty == initial_qty + Decimal("10.000")

    movement = db_session.query(StockMovement).filter_by(document_id=purchase.id).first()
    assert movement is not None
    assert movement.qty_change == Decimal("10.000")

    reloaded_sup = db_session.get(Supplier, test_supplier.id)
    assert reloaded_sup.current_payable == Decimal("6000.00")

    ledger = db_session.query(SupplierLedgerEntry).filter_by(reference_id=purchase.id).first()
    assert ledger is not None
    assert ledger.amount == Decimal("6000.00")
    assert ledger.entry_type == "PURCHASE"


def test_issue_895_receive_goods_back_dated(db_session, test_user, test_supplier, test_product):
    past_datetime = datetime.now() - timedelta(days=7)
    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=past_datetime,
        supplier_invoice_no="INV-895-DOMAIN",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("10.000"), unit_cost=Decimal("50.00"))],
        user_id=test_user.id,
    )
    purchase = PurchaseService.receive_goods(req)
    assert purchase.date == past_datetime

    movement = db_session.query(StockMovement).filter_by(document_id=purchase.id).first()
    assert movement is not None
    assert movement.timestamp.date() == datetime.now().date()


def test_issue_895_future_date_rejected(db_session, test_user, test_supplier, test_product):
    future_datetime = datetime.now() + timedelta(days=2)
    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=future_datetime,
        supplier_invoice_no="INV-895-FUTURE",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("10.000"), unit_cost=Decimal("50.00"))],
        user_id=test_user.id,
    )
    with pytest.raises(ValueError, match="grn_future_date"):
        PurchaseService.receive_goods(req)


def test_issue_899_negative_stock_receipt_uses_unit_cost(db_session, test_user, test_supplier, test_product):
    test_product.stock_qty = Decimal("-5.000")
    test_product.cost = Decimal("100.00")
    db_session.flush()

    purchase = PurchaseService.create_purchase(test_supplier.id, "INV-899-1", test_user.id)
    PurchaseService.commit_purchase(
        purchase.id,
        [{"product_id": test_product.id, "qty": Decimal("10.000"), "cost": Decimal("120.00")}],
    )

    db_session.refresh(test_product)
    assert test_product.cost == Decimal("120.00")
    assert test_product.stock_qty == Decimal("5.000")


def test_issue_899_receipt_to_exact_zero_updates_cost(db_session, test_user, test_supplier, test_product):
    test_product.stock_qty = Decimal("-10.000")
    test_product.cost = Decimal("100.00")
    db_session.flush()

    purchase = PurchaseService.create_purchase(test_supplier.id, "INV-899-2", test_user.id)
    PurchaseService.commit_purchase(
        purchase.id,
        [{"product_id": test_product.id, "qty": Decimal("10.000"), "cost": Decimal("120.00")}],
    )

    db_session.refresh(test_product)
    assert test_product.cost == Decimal("120.00")
    assert test_product.stock_qty == Decimal("0.000")


def test_issue_899_receive_goods_negative_stock(db_session, test_user, test_supplier, test_product):
    test_product.stock_qty = Decimal("-4.000")
    test_product.cost = Decimal("80.00")
    db_session.flush()

    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no="INV-899-4",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("10.000"), unit_cost=Decimal("150.00"))],
        user_id=test_user.id,
    )
    PurchaseService.receive_goods(req)

    db_session.refresh(test_product)
    assert test_product.cost == Decimal("150.00")
    assert test_product.stock_qty == Decimal("6.000")


def test_issue_899_normal_weighted_average(db_session, test_user, test_supplier, test_product):
    test_product.stock_qty = Decimal("10.000")
    test_product.cost = Decimal("100.00")
    db_session.flush()

    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no="INV-899-3",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("10.000"), unit_cost=Decimal("120.00"))],
        user_id=test_user.id,
    )
    PurchaseService.receive_goods(req)

    db_session.refresh(test_product)
    assert test_product.cost == Decimal("110.00")
    assert test_product.stock_qty == Decimal("20.000")


# --- #1108 Receipt identity, duplicate prevention, idempotent replay, split delivery ---


def test_same_invoice_cannot_silently_post_twice(db_session, test_user, test_supplier, test_product):
    from cbpos.core.services.purchase_service import DuplicateSupplierInvoice

    now = datetime.now()

    def submit():
        return PurchaseService.receive_goods(
            GrnRequest(
                test_supplier.id,
                now,
                "D-100",
                Decimal("0"),
                [GrnLine(test_product.id, Decimal("10"), Decimal("40"))],
                test_user.id,
            )
        )

    initial_qty = test_product.stock_qty
    first = submit()
    with pytest.raises(DuplicateSupplierInvoice) as exc_info:
        submit()
    assert [m.id for m in exc_info.value.matches] == [first.id]

    db_session.expire_all()
    count = db_session.query(Purchase).filter_by(supplier_id=test_supplier.id, reference_external="D-100").count()
    reloaded_product = db_session.get(Product, test_product.id)
    reloaded_supplier = db_session.get(Supplier, test_supplier.id)
    assert count == 1
    assert reloaded_product.stock_qty == initial_qty + Decimal("10")
    assert reloaded_supplier.current_payable == Decimal("400.00")


def test_invoice_key_preserves_punctuation_and_leading_zeros():
    from cbpos.core.services.purchase_service import invoice_key

    assert invoice_key(" D-100 ") == "d-100"
    assert invoice_key("d-100") == "d-100"
    assert invoice_key("  00-AB/01  ") == "00-ab/01"
    assert invoice_key("00AB01") == "00ab01"
    assert invoice_key("00-ab/01") != invoice_key("00ab01")
    assert invoice_key("   ") == ""
    assert invoice_key(None) == ""


def test_receive_goods_rejects_blank_supplier_invoice(db_session, test_user, test_supplier, test_product):
    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=datetime.now(),
        supplier_invoice_no="   ",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("2"), unit_cost=Decimal("50.00"))],
        user_id=test_user.id,
    )
    with pytest.raises(ValueError, match="grn_invoice_required"):
        PurchaseService.receive_goods(req)
    assert db_session.query(Purchase).count() == 0


def test_receive_goods_same_invoice_different_supplier_allowed(db_session, test_user, test_product):
    sup_a = Supplier(company_name="Split Sup A", current_payable=Decimal("0.00"))
    sup_b = Supplier(company_name="Split Sup B", current_payable=Decimal("0.00"))
    db_session.add_all([sup_a, sup_b])
    db_session.flush()
    now = datetime.now()

    p1 = PurchaseService.receive_goods(
        GrnRequest(
            sup_a.id,
            now,
            "INV-SHARED",
            Decimal("0"),
            [GrnLine(test_product.id, Decimal("3"), Decimal("10"))],
            test_user.id,
        )
    )
    p2 = PurchaseService.receive_goods(
        GrnRequest(
            sup_b.id,
            now,
            " inv-shared ",
            Decimal("0"),
            [GrnLine(test_product.id, Decimal("4"), Decimal("10"))],
            test_user.id,
        )
    )
    assert p1.delivery_ordinal == 1
    assert p2.delivery_ordinal == 1
    assert p1.invoice_key == p2.invoice_key == "inv-shared"


def test_receive_goods_idempotent_replay_and_payload_conflict(db_session, test_user, test_supplier, test_product):
    now = datetime.now()
    initial_qty = test_product.stock_qty
    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=now,
        supplier_invoice_no="INV-IDEMP",
        input_vat=Decimal("5.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("6"), unit_cost=Decimal("50.00"))],
        user_id=test_user.id,
        submission_id="sub-abc-123",
    )
    first = PurchaseService.receive_goods(req)
    replay = PurchaseService.receive_goods(req)
    assert replay.id == first.id

    db_session.expire_all()
    assert db_session.query(Purchase).filter_by(submission_id="sub-abc-123").count() == 1
    assert db_session.query(StockMovement).filter_by(document_id=first.id).count() == 1
    assert db_session.get(Product, test_product.id).stock_qty == initial_qty + Decimal("6")
    assert db_session.get(Supplier, test_supplier.id).current_payable == Decimal("300.00")

    altered = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=now,
        supplier_invoice_no="INV-IDEMP",
        input_vat=Decimal("5.00"),
        lines=[GrnLine(product_id=test_product.id, qty=Decimal("9"), unit_cost=Decimal("50.00"))],
        user_id=test_user.id,
        submission_id="sub-abc-123",
    )
    with pytest.raises(ValueError, match="submission_id_conflict"):
        PurchaseService.receive_goods(altered)


def test_receive_goods_split_delivery_and_stale_review(db_session, test_user, test_supplier, test_product):
    from cbpos.core.models import AuditLog
    from cbpos.core.services.purchase_service import DuplicateSupplierInvoice

    now = datetime.now()
    initial_qty = test_product.stock_qty

    first = PurchaseService.receive_goods(
        GrnRequest(
            test_supplier.id,
            now,
            " D-200 ",
            Decimal("0"),
            [GrnLine(test_product.id, Decimal("4"), Decimal("25.00"))],
            test_user.id,
        )
    )
    assert first.delivery_ordinal == 1

    # Blank reason rejected even with matching reviewed_purchase_ids
    with pytest.raises(ValueError, match="split_reason_required"):
        PurchaseService.receive_goods(
            GrnRequest(
                test_supplier.id,
                now,
                "d-200",
                Decimal("0"),
                [GrnLine(test_product.id, Decimal("6"), Decimal("25.00"))],
                test_user.id,
                reviewed_purchase_ids=(first.id,),
                split_reason="   ",
                approved_by_user_id=test_user.id,
            )
        )

    # Approved split with exact match set succeeds and records AuditLog
    second = PurchaseService.receive_goods(
        GrnRequest(
            test_supplier.id,
            now,
            "d-200",
            Decimal("0"),
            [GrnLine(test_product.id, Decimal("6"), Decimal("25.00"))],
            test_user.id,
            reviewed_purchase_ids=(first.id,),
            split_reason="Second truck",
            approved_by_user_id=test_user.id,
        )
    )
    assert second.delivery_ordinal == 2
    assert second.invoice_key == "d-200"

    db_session.expire_all()
    assert db_session.get(Product, test_product.id).stock_qty == initial_qty + Decimal("10")
    assert db_session.get(Supplier, test_supplier.id).current_payable == Decimal("250.00")

    split_log = (
        db_session.query(AuditLog).filter_by(action="SPLIT_PURCHASE_DELIVERY").order_by(AuditLog.id.desc()).first()
    )
    assert split_log is not None
    assert "Second truck" in split_log.details
    assert str(first.id) in split_log.details
    assert str(test_user.id) in split_log.details

    # Stale reviewed set (only first.id, missing second.id) raises fresh DuplicateSupplierInvoice
    with pytest.raises(DuplicateSupplierInvoice) as exc_info:
        PurchaseService.receive_goods(
            GrnRequest(
                test_supplier.id,
                now,
                "D-200",
                Decimal("0"),
                [GrnLine(test_product.id, Decimal("2"), Decimal("25.00"))],
                test_user.id,
                reviewed_purchase_ids=(first.id,),
                split_reason="Late truck",
                approved_by_user_id=test_user.id,
            )
        )
    assert [m.id for m in exc_info.value.matches] == [first.id, second.id]


def test_commit_purchase_guards_duplicate_and_blank_invoice(db_session, test_user, test_supplier, test_product):
    from cbpos.core.services.purchase_service import DuplicateSupplierInvoice

    blank = PurchaseService.create_purchase(test_supplier.id, "   ", test_user.id)
    with pytest.raises(ValueError, match="grn_invoice_required"):
        PurchaseService.commit_purchase(
            blank.id, [{"product_id": test_product.id, "qty": Decimal("2"), "cost": Decimal("10.00")}]
        )

    p1 = PurchaseService.create_purchase(test_supplier.id, "LEG-01", test_user.id)
    p1 = PurchaseService.commit_purchase(
        p1.id, [{"product_id": test_product.id, "qty": Decimal("2"), "cost": Decimal("10.00")}]
    )
    assert p1.delivery_ordinal == 1
    assert p1.invoice_key == "leg-01"

    p2 = PurchaseService.create_purchase(test_supplier.id, " leg-01 ", test_user.id)
    with pytest.raises(DuplicateSupplierInvoice) as exc_info:
        PurchaseService.commit_purchase(
            p2.id, [{"product_id": test_product.id, "qty": Decimal("3"), "cost": Decimal("10.00")}]
        )
    assert [m.id for m in exc_info.value.matches] == [p1.id]

    db_session.expire_all()
    assert db_session.get(Purchase, p2.id).status == "DRAFT"


# --- AU06: R11 (PO ownership/status) & R12 (duplicate-product PO rows) ---


def test_r11_receive_goods_rejects_wrong_supplier_and_received_po(db_session, test_user, test_product):
    from cbpos.core.models import PurchaseOrder, PurchaseOrderItem

    sup_a = Supplier(company_name="PO Owner Sup", current_payable=Decimal("0.00"))
    sup_b = Supplier(company_name="PO Other Sup", current_payable=Decimal("0.00"))
    db_session.add_all([sup_a, sup_b])
    db_session.flush()

    po = PurchaseOrder(
        document_number="PO-R11-001",
        type="purchase_order",
        date=datetime.now(),
        user_id=test_user.id,
        status="ORDERED",
        supplier_id=sup_a.id,
    )
    db_session.add(po)
    db_session.flush()
    db_session.add(
        PurchaseOrderItem(
            purchase_order_id=po.id,
            product_id=test_product.id,
            qty_ordered=Decimal("5.000"),
            qty_received=Decimal("0.000"),
            expected_cost=Decimal("50.00"),
        )
    )
    db_session.flush()

    with pytest.raises(ValueError, match="po_supplier_mismatch"):
        PurchaseService.receive_goods(
            GrnRequest(
                supplier_id=sup_b.id,
                date_received=datetime.now(),
                supplier_invoice_no="INV-R11-WRONG",
                input_vat=Decimal("0.00"),
                lines=[GrnLine(product_id=test_product.id, qty=Decimal("5"), unit_cost=Decimal("50.00"))],
                user_id=test_user.id,
                purchase_order_id=po.id,
            )
        )

    # Receive full PO as owner
    PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=sup_a.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-R11-OK",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product_id=test_product.id, qty=Decimal("5"), unit_cost=Decimal("50.00"))],
            user_id=test_user.id,
            purchase_order_id=po.id,
        )
    )
    db_session.expire_all()
    assert db_session.get(PurchaseOrder, po.id).status == "RECEIVED"

    # Trying to receive again against already-RECEIVED PO must fail closed
    with pytest.raises(ValueError, match="received purchase order"):
        PurchaseService.receive_goods(
            GrnRequest(
                supplier_id=sup_a.id,
                date_received=datetime.now(),
                supplier_invoice_no="INV-R11-CLOSED",
                input_vat=Decimal("0.00"),
                lines=[GrnLine(product_id=test_product.id, qty=Decimal("1"), unit_cost=Decimal("50.00"))],
                user_id=test_user.id,
                purchase_order_id=po.id,
            )
        )


def test_r12_duplicate_product_po_rows_allocated_deterministically(db_session, test_user, test_supplier, test_product):
    from cbpos.core.models import PurchaseOrder, PurchaseOrderItem
    from cbpos.core.services.purchase_order_service import PurchaseOrderService

    po = PurchaseOrder(
        document_number="PO-R12-001",
        type="purchase_order",
        date=datetime.now(),
        user_id=test_user.id,
        status="ORDERED",
        supplier_id=test_supplier.id,
    )
    db_session.add(po)
    db_session.flush()
    row1 = PurchaseOrderItem(
        purchase_order_id=po.id,
        product_id=test_product.id,
        qty_ordered=Decimal("2.000"),
        qty_received=Decimal("0.000"),
        expected_cost=Decimal("50.00"),
    )
    row2 = PurchaseOrderItem(
        purchase_order_id=po.id,
        product_id=test_product.id,
        qty_ordered=Decimal("3.000"),
        qty_received=Decimal("0.000"),
        expected_cost=Decimal("50.00"),
    )
    db_session.add_all([row1, row2])
    db_session.flush()

    # Discrepancy preview must see combined outstanding 2 + 3 = 5 (no discrepancy!)
    discrepancies = PurchaseOrderService.check_receipt_discrepancies(
        po.id,
        [{"product_id": test_product.id, "qty": Decimal("5.000")}],
    )
    assert discrepancies == []

    # Partial receipt of 3 fills row1 completely (2) and puts 1 on row2
    PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=test_supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-R12-PART1",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product_id=test_product.id, qty=Decimal("3.000"), unit_cost=Decimal("50.00"))],
            user_id=test_user.id,
            purchase_order_id=po.id,
        )
    )
    db_session.expire_all()
    assert db_session.get(PurchaseOrderItem, row1.id).qty_received == Decimal("2.000")
    assert db_session.get(PurchaseOrderItem, row2.id).qty_received == Decimal("1.000")
    assert db_session.get(PurchaseOrder, po.id).status == "PARTIALLY_RECEIVED"

    # Remaining 2 fills row2 -> PO fully RECEIVED
    discrepancies_rem = PurchaseOrderService.check_receipt_discrepancies(
        po.id,
        [{"product_id": test_product.id, "qty": Decimal("2.000")}],
    )
    assert discrepancies_rem == []

    PurchaseService.receive_goods(
        GrnRequest(
            supplier_id=test_supplier.id,
            date_received=datetime.now(),
            supplier_invoice_no="INV-R12-PART2",
            input_vat=Decimal("0.00"),
            lines=[GrnLine(product_id=test_product.id, qty=Decimal("2.000"), unit_cost=Decimal("50.00"))],
            user_id=test_user.id,
            purchase_order_id=po.id,
        )
    )
    db_session.expire_all()
    assert db_session.get(PurchaseOrderItem, row1.id).qty_received == Decimal("2.000")
    assert db_session.get(PurchaseOrderItem, row2.id).qty_received == Decimal("3.000")
    assert db_session.get(PurchaseOrder, po.id).status == "RECEIVED"


def test_receive_goods_idempotent_replay_with_batch_id(db_session, test_user, test_supplier):
    from cbpos.core.models import ProductBatch

    product = Product(
        name_en="BatchReplayItem",
        barcode="BREP-001",
        price=Decimal("100.00"),
        cost=Decimal("60.00"),
        stock_qty=Decimal("0.000"),
        tracks_batches=True,
    )
    db_session.add(product)
    db_session.flush()
    batch = ProductBatch(
        product_id=product.id,
        batch_no="B-001",
        expiry_date=None,
        mrp=Decimal("100.00"),
        cost=Decimal("60.00"),
        qty_on_hand=Decimal("0.000"),
        is_active=True,
    )
    db_session.add(batch)
    db_session.flush()

    now = datetime.now()
    req = GrnRequest(
        supplier_id=test_supplier.id,
        date_received=now,
        supplier_invoice_no="INV-BATCH-REPLAY",
        input_vat=Decimal("0.00"),
        lines=[GrnLine(product_id=product.id, qty=Decimal("5.000"), unit_cost=Decimal("60.00"), batch_id=batch.id)],
        user_id=test_user.id,
        submission_id="sub-batch-replay-1",
    )
    first = PurchaseService.receive_goods(req)
    replay = PurchaseService.receive_goods(req)
    assert replay.id == first.id

    db_session.expire_all()
    assert db_session.get(Product, product.id).stock_qty == Decimal("5.000")
    assert db_session.get(ProductBatch, batch.id).qty_on_hand == Decimal("5.000")


def test_sqlite_atomic_payable_delta_avoids_float_noise(db_session, test_supplier):
    from cbpos.core.services.supplier_payable_service import SupplierPayableService

    test_supplier.current_payable = Decimal("0.00")
    db_session.flush()
    b1 = SupplierPayableService.apply_payable_delta_in_session(db_session, test_supplier.id, Decimal("0.10"))
    b2 = SupplierPayableService.apply_payable_delta_in_session(db_session, test_supplier.id, Decimal("0.20"))
    assert b1 == Decimal("0.10")
    assert b2 == Decimal("0.30")
    assert str(b2) == "0.30"
