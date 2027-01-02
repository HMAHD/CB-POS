"""Tests for ImportService."""

from decimal import Decimal
from pathlib import Path

import pytest

from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import Permission, Product, Role, User
from cbpos.core.services.import_service import ImportError_, ImportMappingError, ImportService

_counter = 0


@pytest.fixture
def test_user(db_session):
    global _counter
    _counter += 1
    perm = db_session.query(Permission).filter_by(code=Permissions.INVENTORY_EDIT).first()
    if perm is None:
        perm = Permission(code=Permissions.INVENTORY_EDIT, description="Edit inventory")
        db_session.add(perm)
        db_session.flush()
    role = Role(name=f"ImportRole_{_counter}", access_level=9)
    role.permissions.append(perm)
    user = User(username=f"import_user_{_counter}", pin_hash="hash", role=role)
    db_session.add_all([role, user])
    db_session.flush()
    return user


class TestImportServiceColumnMapping:
    def test_issue_865_selling_and_cost_price_map_correctly(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "products.csv"
        csv_file.write_text(
            "Barcode,Name,Selling Price,Cost Price,Stock\n8901001,Bread,120.00,85.00,10\n",
            encoding="utf-8",
        )

        service = ImportService()
        result = service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)
        assert result["success"] == 1

        product = db_session.query(Product).filter_by(barcode="8901001").first()
        assert product is not None
        assert product.name_en == "Bread"
        assert product.price == Decimal("120.00")
        assert product.cost == Decimal("85.00")

    def test_issue_865_name_sinhala_does_not_replace_english(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "products.csv"
        csv_file.write_text(
            "Barcode,Name,Name (Sinhala),Selling Price,Cost Price\n8901002,Milk,කිරි,250.00,200.00\n",
            encoding="utf-8",
        )

        service = ImportService()
        result = service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)
        assert result["success"] == 1

        product = db_session.query(Product).filter_by(barcode="8901002").first()
        assert product is not None
        assert product.name_en == "Milk"
        assert product.name_si == "කිරි"

    def test_issue_865_duplicate_mapping_rejected(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "products.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Selling Price\n8901003,Tea,100.00,100.00\n",
            encoding="utf-8",
        )

        service = ImportService()
        with pytest.raises(ImportMappingError) as exc_info:
            service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)

        assert exc_info.value.code == "duplicate_column"
        assert exc_info.value.field == "price"

    def test_issue_865_explicit_mapping_honoured(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "products.csv"
        csv_file.write_text(
            "ItemCode,ItemDesc,Retail,BuyRate\n8901004,Sugar,180.00,150.00\n",
            encoding="utf-8",
        )

        service = ImportService()
        mapping = {
            "ItemCode": "barcode",
            "ItemDesc": "name_en",
            "Retail": "price",
            "BuyRate": "cost",
        }
        result = service.import_products_from_csv(str(csv_file), mapping=mapping, acting_user_id=test_user.id)
        assert result["success"] == 1

        product = db_session.query(Product).filter_by(barcode="8901004").first()
        assert product is not None
        assert product.barcode == "8901004"
        assert product.name_en == "Sugar"
        assert product.price == Decimal("180.00")
        assert product.cost == Decimal("150.00")


class TestImportServiceEncodingAndPaths:
    def test_issue_900_cp1252_file_imports_all_rows(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "ansi_products.csv"
        # cp1252 encoded file with Café (0xE9 is é in cp1252, invalid in utf-8)
        content_bytes = (
            b"Barcode,Name,Selling Price,Cost Price\n"
            b"9001001,Caf\xe9 Latte,250.00,180.00\n"
            b"9001002,Croissant,150.00,90.00\n"
        )
        csv_file.write_bytes(content_bytes)

        service = ImportService()
        result = service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)

        assert result["success"] == 2
        p1 = db_session.query(Product).filter_by(barcode="9001001").first()
        assert p1 is not None
        assert p1.name_en == "Café Latte"

        p2 = db_session.query(Product).filter_by(barcode="9001002").first()
        assert p2 is not None
        assert p2.name_en == "Croissant"

    def test_issue_900_path_outside_home_imports(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "outside_home.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost\n9002001,Outside Home Product,100.00,50.00\n",
            encoding="utf-8",
        )

        service = ImportService()
        result = service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)
        assert result["success"] == 1

        p = db_session.query(Product).filter_by(barcode="9002001").first()
        assert p is not None
        assert p.name_en == "Outside Home Product"

    def test_issue_900_unreadable_file_raises_not_zero_success(self, db_session, test_user, tmp_path: Path):
        non_existent = tmp_path / "does_not_exist.csv"

        service = ImportService()
        with pytest.raises((ImportError_, FileNotFoundError)):
            service.import_products_from_csv(str(non_existent), acting_user_id=test_user.id)

    def test_issue_900_failure_rolls_back_entire_batch(self, db_session, test_user, monkeypatch, tmp_path: Path):
        csv_file = tmp_path / "atomic.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost\n9003001,Atomic Prod 1,100.00,50.00\n9003002,Atomic Prod 2,200.00,100.00\n",
            encoding="utf-8",
        )

        service = ImportService()
        orig_create = service.inventory_service.create_product
        calls = 0

        def failing_create(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("Simulated failure on 2nd product")
            return orig_create(*args, **kwargs)

        monkeypatch.setattr(service.inventory_service, "create_product", failing_create)

        with pytest.raises(RuntimeError):
            service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)

        # Because of atomic transaction, product 1 should NOT be in DB
        db_session.expire_all()
        p1 = db_session.query(Product).filter_by(barcode="9003001").first()
        assert p1 is None


class TestImportServiceValidation:
    def test_issue_901_negative_price_row_failed_not_created(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "negative_price.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Stock\n"
            "9010001,Negative Price Item,-50.00,20.00,10\n"
            "9010002,Zero Price Item,0.00,20.00,10\n"
            "9010003,Negative Cost Item,50.00,-10.00,10\n"
            "9010004,Negative Stock Item,50.00,20.00,-5\n"
            "9010005,Valid Item,50.00,20.00,10\n",
            encoding="utf-8",
        )

        service = ImportService()
        result = service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)

        assert result["success"] == 1
        assert result["failed"] == 4
        assert len(result["errors"]) >= 4

        # Verify only valid product was created
        assert db_session.query(Product).filter_by(barcode="9010001").first() is None
        assert db_session.query(Product).filter_by(barcode="9010002").first() is None
        assert db_session.query(Product).filter_by(barcode="9010003").first() is None
        assert db_session.query(Product).filter_by(barcode="9010004").first() is None
        assert db_session.query(Product).filter_by(barcode="9010005").first() is not None

    def test_issue_901_import_opening_stock_writes_movement(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "opening_stock.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Stock\n9010010,Stock Item,150.00,80.00,25.500\n",
            encoding="utf-8",
        )

        service = ImportService()
        result = service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)

        assert result["success"] == 1
        product = db_session.query(Product).filter_by(barcode="9010010").first()
        assert product is not None
        assert product.stock_qty == Decimal("25.500")

        # Must have created an OPENING StockMovement
        from cbpos.core.constants.status import MovementType
        from cbpos.core.models import StockMovement

        movement = db_session.query(StockMovement).filter_by(product_id=product.id, type=MovementType.OPENING).first()
        assert movement is not None
        assert movement.qty_change == Decimal("25.500")


class TestImportServiceAuditFixes:
    def test_u03_csv_mismatched_field_count_rejected_before_mapping(self, db_session, test_user, tmp_path: Path):
        # Unquoted comma in price creates 5 fields against 4 headers (900 must never be silently dropped)
        bad_extra = tmp_path / "extra_field.csv"
        bad_extra.write_text(
            "Barcode,Name,Price,Cost\n123,Foo,1,250,900\n",
            encoding="utf-8",
        )
        service = ImportService()
        with pytest.raises(ImportError_) as exc_extra:
            service.import_products_from_csv(str(bad_extra), acting_user_id=test_user.id)
        assert "1" in str(exc_extra.value)
        assert "4" in str(exc_extra.value)
        assert "5" in str(exc_extra.value)
        assert db_session.query(Product).filter_by(barcode="123").first() is None

        # Too few fields also rejected before mapping
        bad_short = tmp_path / "short_row.csv"
        bad_short.write_text(
            "Barcode,Name,Price,Cost\n124,Bar,100\n",
            encoding="utf-8",
        )
        with pytest.raises(ImportError_) as exc_short:
            service.import_products_from_csv(str(bad_short), acting_user_id=test_user.id)
        assert "4" in str(exc_short.value)
        assert "3" in str(exc_short.value)
        assert db_session.query(Product).filter_by(barcode="124").first() is None

        # Quoted thousands separator still works cleanly
        quoted = tmp_path / "quoted_thousands.csv"
        quoted.write_text(
            'Barcode,Name,Price,Cost\n125,"Foo","1,250.00",900\n',
            encoding="utf-8",
        )
        result = service.import_products_from_csv(str(quoted), acting_user_id=test_user.id)
        assert result["success"] == 1
        assert result["failed"] == 0
        p = db_session.query(Product).filter_by(barcode="125").first()
        assert p is not None
        assert p.price == Decimal("1250.00")
        assert p.cost == Decimal("900.00")

    def test_u03_symmetric_trailing_empty_comma_allowed(self, db_session, test_user, tmp_path: Path):
        trailing = tmp_path / "trailing_comma.csv"
        trailing.write_text("Barcode,Name,Price,Cost,\n123,Foo,100,50,\n", encoding="utf-8")
        result = ImportService().import_products_from_csv(str(trailing), acting_user_id=test_user.id)
        assert result["success"] == 1
        assert result["failed"] == 0
        p = db_session.query(Product).filter_by(barcode="123").first()
        assert p is not None and p.price == Decimal("100.00") and p.cost == Decimal("50.00")

        # Asymmetric extra trailing comma on data row without matching header comma is still rejected
        asym = tmp_path / "asym_trailing.csv"
        asym.write_text("Barcode,Name,Price,Cost\n124,Bar,100,50,\n", encoding="utf-8")
        with pytest.raises(ImportError_):
            ImportService().import_products_from_csv(str(asym), acting_user_id=test_user.id)

    def test_u04_xlsx_numeric_floats_not_rejected_with_comma_separator(self, db_session, test_user, tmp_path: Path):
        import openpyxl

        xlsx_file = tmp_path / "numeric_floats.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Products"
        ws.append(["Barcode", "Name", "Price", "Cost"])
        ws.append(["XLSX-01", "Excel Float Item", 12.5, 8.25])
        wb.save(xlsx_file)

        result = ImportService().import_products_from_csv(
            str(xlsx_file), acting_user_id=test_user.id, decimal_separator=","
        )
        assert result["success"] == 1
        assert result["failed"] == 0
        p = db_session.query(Product).filter_by(barcode="XLSX-01").first()
        assert p is not None
        assert p.price == Decimal("12.50")
        assert p.cost == Decimal("8.25")

    def test_u04_ambiguous_decimal_comma_blocked_before_write(self, db_session, test_user, tmp_path: Path):
        csv_file = tmp_path / "ambiguous_numbers.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost\n"
            'U04-1,Comma Decimal,"12,50",5.00\n'
            'U04-2,Short Comma,"1,5",1.00\n'
            'U04-3,Bad Grouping,"1234,567",100.00\n'
            'U04-4,Valid Thousands,"Rs. 1,250.50","1,000.00"\n',
            encoding="utf-8",
        )
        service = ImportService()
        result = service.import_products_from_csv(str(csv_file), acting_user_id=test_user.id)

        assert result["failed"] == 3
        assert result["success"] == 1
        assert db_session.query(Product).filter_by(barcode="U04-1").first() is None
        assert db_session.query(Product).filter_by(barcode="U04-2").first() is None
        assert db_session.query(Product).filter_by(barcode="U04-3").first() is None
        p_ok = db_session.query(Product).filter_by(barcode="U04-4").first()
        assert p_ok is not None
        assert p_ok.price == Decimal("1250.50")
        assert p_ok.cost == Decimal("1000.00")

        # Explicit comma-decimal format parses European decimals and rejects ambiguous dots
        eu_csv = tmp_path / "eu_numbers.csv"
        eu_csv.write_text(
            'Barcode,Name,Price,Cost\nU04-5,EU Valid,"12,50","1.000,25"\nU04-6,EU Ambiguous,"12.50","10,00"\n',
            encoding="utf-8",
        )
        eu_result = service.import_products_from_csv(str(eu_csv), acting_user_id=test_user.id, decimal_separator=",")
        assert eu_result["success"] == 1
        assert eu_result["failed"] == 1
        p_eu = db_session.query(Product).filter_by(barcode="U04-5").first()
        assert p_eu is not None
        assert p_eu.price == Decimal("12.50")
        assert p_eu.cost == Decimal("1000.25")
        assert db_session.query(Product).filter_by(barcode="U04-6").first() is None

    def test_u07_daily_price_board_header_shared_and_roundtrips_true_and_false(
        self, db_session, test_user, monkeypatch, tmp_path: Path
    ):
        from cbpos.core.constants.features import Features
        from cbpos.core.services.data_export_service import DataExportService
        from cbpos.core.services.feature_flags import FeatureFlags
        from cbpos.core.services.import_service import PRODUCT_EXPORT_HEADERS

        monkeypatch.setattr(FeatureFlags, "is_on", lambda flag: flag == Features.PRICE_BOARD)

        p_true = Product(
            barcode="U07-TRUE",
            name_en="Daily Fish",
            price=Decimal("800.00"),
            cost=Decimal("600.00"),
            price_changes_often=True,
            is_active=True,
        )
        p_false = Product(
            barcode="U07-FALSE",
            name_en="Soap Bar",
            price=Decimal("150.00"),
            cost=Decimal("110.00"),
            price_changes_often=False,
            is_active=True,
        )
        db_session.add_all([p_true, p_false])
        db_session.flush()

        df = DataExportService.get_products_dataframe()
        header = PRODUCT_EXPORT_HEADERS["price_changes_often"]
        assert header in df.columns
        mapping = ImportService.detect_mapping(list(df.columns))
        assert mapping[header] == "price_changes_often"

        csv_file = tmp_path / "price_board_export.csv"
        df[df["Barcode"].isin(["U07-TRUE", "U07-FALSE"])].to_csv(csv_file, index=False, encoding="utf-8-sig")

        db_session.delete(p_true)
        db_session.delete(p_false)
        db_session.commit()

        result = ImportService().import_products_from_csv(str(csv_file), acting_user_id=test_user.id)
        assert result["success"] == 2
        assert result["failed"] == 0

        re_true = db_session.query(Product).filter_by(barcode="U07-TRUE").first()
        re_false = db_session.query(Product).filter_by(barcode="U07-FALSE").first()
        assert re_true is not None and re_true.price_changes_often is True
        assert re_false is not None and re_false.price_changes_often is False

    def test_t18_product_flags_export_import_roundtrip(self, db_session, test_user, tmp_path: Path):
        from cbpos.core.services.data_export_service import DataExportService

        p1 = Product(
            barcode="T18-1",
            name_en="Delivery Service",
            price=Decimal("500.00"),
            cost=Decimal("0.00"),
            is_service=True,
            is_age_restricted=False,
            price_change_allowed=True,
            is_active=True,
        )
        p2 = Product(
            barcode="T18-2",
            name_en="Restricted Item",
            price=Decimal("1200.00"),
            cost=Decimal("900.00"),
            is_service=False,
            is_age_restricted=True,
            price_change_allowed=False,
            is_active=True,
        )
        db_session.add_all([p1, p2])
        db_session.flush()

        df = DataExportService.get_products_dataframe()
        csv_file = tmp_path / "flags_roundtrip.csv"
        df[df["Barcode"].isin(["T18-1", "T18-2"])].to_csv(csv_file, index=False, encoding="utf-8-sig")

        db_session.delete(p1)
        db_session.delete(p2)
        db_session.commit()

        result = ImportService().import_products_from_csv(str(csv_file), acting_user_id=test_user.id)
        assert result["success"] == 2
        assert result["failed"] == 0

        re1 = db_session.query(Product).filter_by(barcode="T18-1").first()
        re2 = db_session.query(Product).filter_by(barcode="T18-2").first()
        assert re1 is not None
        assert re1.is_service is True
        assert re1.is_age_restricted is False
        assert re1.price_change_allowed is True

        assert re2 is not None
        assert re2.is_service is False
        assert re2.is_age_restricted is True
        assert re2.price_change_allowed is False

    def test_t19_contradictory_batch_details_without_track_batches_rejected(
        self, db_session, test_user, tmp_path: Path
    ):
        from cbpos.core.models import ProductBatch

        csv_file = tmp_path / "batch_contradiction.csv"
        csv_file.write_text(
            "Barcode,Name,Price,Cost,Opening Stock,Track Batches,Batch No,Expiry Date\n"
            "T19-1,Blank Flag Batch,200.00,150.00,10,,LOT-A,2027-12-31\n"
            "T19-2,No Flag Batch,200.00,150.00,5,No,LOT-B,2027-12-31\n"
            "T19-3,No Flag Expiry Only,200.00,150.00,5,No,,2027-12-31\n"
            "T19-4,Valid Batch Item,200.00,150.00,8,Yes,LOT-OK,2027-12-31\n",
            encoding="utf-8",
        )
        result = ImportService().import_products_from_csv(str(csv_file), acting_user_id=test_user.id)

        assert result["failed"] == 3
        assert result["success"] == 1
        assert db_session.query(Product).filter_by(barcode="T19-1").first() is None
        assert db_session.query(Product).filter_by(barcode="T19-2").first() is None
        assert db_session.query(Product).filter_by(barcode="T19-3").first() is None

        p_ok = db_session.query(Product).filter_by(barcode="T19-4").first()
        assert p_ok is not None
        assert p_ok.tracks_batches is True
        batch = db_session.query(ProductBatch).filter_by(product_id=p_ok.id).first()
        assert batch is not None
        assert batch.batch_no == "LOT-OK"
