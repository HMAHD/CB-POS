"""
Seed script for CB-POS — populates the database with realistic Sri Lankan
retail data for testing and demonstration purposes.

Usage:
    python scripts/seed.py          # Full reset + seed
"""

import random
import sys
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import bcrypt

# Add project root to python path
project_root = Path(__file__).parent.parent
sys.path.append(str(project_root))

import cbpos.core.models  # noqa: E402,F401
from cbpos.core.constants.permissions import Permissions  # noqa: E402
from cbpos.core.constants.status import PaymentMethodKind  # noqa: E402
from cbpos.core.database import Base, Database  # noqa: E402
from cbpos.core.models import (  # noqa: E402
    AuditLog,
    CashMovement,
    Category,
    CompositeItem,
    Customer,
    CustomerLedgerEntry,
    InventoryLog,
    LoyaltyLedgerEntry,
    PaymentMethod,
    Permission,
    PriceList,
    PriceListItem,
    Product,
    Promotion,
    Purchase,
    PurchaseItem,
    Role,
    Sale,
    SaleItem,
    SalePayment,
    Shift,
    StockMovement,
    Supplier,
    Unit,
    User,
    VoidReason,
    Warranty,
    WarrantyClaim,
    WarrantyPolicy,
)
from cbpos.core.services.database_setup_service import DatabaseSetupService  # noqa: E402


def hash_pin(pin: str) -> str:
    return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _reset_schema(target_engine) -> None:
    """Drop and recreate all ORM tables safely, handling SQLite cyclic foreign keys."""
    if target_engine.dialect.name == "sqlite":
        with target_engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            try:
                Base.metadata.drop_all(bind=conn)
                conn.commit()
            finally:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    else:
        Base.metadata.drop_all(target_engine)
    Base.metadata.create_all(target_engine)


def seed_data(engine=None):
    if engine is not None:
        _reset_schema(engine)
        from sqlalchemy.orm import sessionmaker

        _SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
        from contextlib import contextmanager

        @contextmanager
        def _get_session():
            sess = _SessionLocal()
            try:
                yield sess
            finally:
                sess.close()

        session_ctx = _get_session
    else:
        db = Database()
        # Drop all tables to ensure clean slate for new schema
        _reset_schema(db.engine)
        # Stamp alembic_version at head — tables above were created directly
        # from the current models, bypassing migrations, so future
        # `alembic upgrade head` calls must not try to re-create them.
        DatabaseSetupService.stamp_alembic_head()
        session_ctx = db.get_session

    with session_ctx() as session:
        seed_demo_rows(session, "1234")
        session.commit()


def seed_demo_rows(session, admin_pin: str) -> None:
    """Insert sample data into the caller's transaction without resetting tables."""
    from scripts.demo_history import seed_accounts, seed_documents, seed_movements

    rng = random.Random(150)
    with session.no_autoflush:
        # =============================================================
        # 1. PERMISSIONS
        # =============================================================
        print("Seeding Permissions...")
        perm_map = {}
        groups = Permissions.get_groups()

        for group, codes in groups.items():
            for code in codes:
                perm = Permission(code=code, description=code.replace(".", " ").title(), group=group)
                session.add(perm)
                perm_map[code] = perm
        session.flush()

        # =============================================================
        # 2. ROLES
        # =============================================================
        print("Seeding Roles...")
        admin_role = Role(name="Admin", access_level=9)
        for perm in perm_map.values():
            admin_role.permissions.append(perm)

        manager_role = Role(name="Manager", access_level=5)
        manager_groups = [
            "Sales",
            "Inventory",
            "Reports",
            "Documents",
            "Credit",
            "Purchase",
            "Stock Take",
            "Cash",
            "Loyalty",
            "Screens",
            "Warranty",
        ]
        for grp in manager_groups:
            for code in groups.get(grp, []):
                manager_role.permissions.append(perm_map[code])

        cashier_role = Role(name="Cashier", access_level=1)
        cashier_role.permissions.append(perm_map[Permissions.SALES_VIEW])
        cashier_role.permissions.append(perm_map[Permissions.SALES_ADD_ITEM])
        cashier_role.permissions.append(perm_map[Permissions.DOCUMENTS_VIEW])
        cashier_role.permissions.append(perm_map[Permissions.CREDIT_RECEIVE_PAYMENT])
        cashier_role.permissions.append(perm_map[Permissions.CASH_OPEN_DRAWER])
        cashier_role.permissions.append(perm_map[Permissions.SALES_REPRINT])
        cashier_role.permissions.append(perm_map[Permissions.WARRANTY_VIEW])

        session.add_all([admin_role, manager_role, cashier_role])
        session.flush()

        # =============================================================
        # 3. USERS
        # =============================================================
        print("Seeding Users...")

        def staff_hash(pin: str) -> str:
            # Preserve unique identities if the selected admin PIN matches a demo account.
            return hash_pin("1234" if pin == admin_pin else pin)

        admin = User(username="admin", pin_hash=hash_pin(admin_pin), role_id=admin_role.id)
        manager = User(username="manager", pin_hash=staff_hash("5678"), role_id=manager_role.id)
        cashier = User(username="cashier", pin_hash=staff_hash("0000"), role_id=cashier_role.id)
        cashier2 = User(username="nimal", pin_hash=staff_hash("1111"), role_id=cashier_role.id)
        session.add_all([admin, manager, cashier, cashier2])
        session.flush()

        users = [admin, manager, cashier, cashier2]

        # =============================================================
        # 3.1 FEATURE FLAGS (#942)
        # =============================================================
        print("Seeding Feature Flags...")
        from cbpos.core.constants.features import IMPLEMENTED_FEATURES, PRESET_MATRIX, ShopTypes
        from cbpos.core.models.feature_flag import FeatureFlag

        # For the demo database, seed grocery preset flags and enable all implemented features
        # so demo warranties, credit book entries, cheques and serial tracking are active (#942).
        merged_flags = dict(PRESET_MATRIX.get(ShopTypes.GROCERY, {}))
        for flag_name in IMPLEMENTED_FEATURES:
            merged_flags[flag_name] = True
        for flag_name, enabled in merged_flags.items():
            session.add(FeatureFlag(name=flag_name, enabled=enabled, updated_by=admin.id))
        session.flush()

        # =============================================================
        # 4. VOID REASONS
        # =============================================================
        print("Seeding Void Reasons...")
        void_reasons = [
            VoidReason(code="MISTAKE", description="Cashier Mistake"),
            VoidReason(code="RETURN", description="Customer Return"),
            VoidReason(code="DAMAGED", description="Damaged Goods"),
            VoidReason(code="CHANGED_MIND", description="Customer Changed Mind"),
            VoidReason(code="ACCIDENTAL", description="Accidental Entry"),
            VoidReason(code="MANAGER", description="Manager Override"),
        ]
        session.add_all(void_reasons)
        session.flush()

        # =============================================================
        # 5. PRICE LISTS
        # =============================================================
        print("Seeding Price Lists...")
        price_lists = [
            PriceList(name="Standard", is_active=True),
            PriceList(name="Wholesale", is_active=True),
            PriceList(name="Happy Hour", is_active=True),
        ]
        session.add_all(price_lists)
        session.flush()
        pl_standard, pl_wholesale, pl_happy = price_lists

        # =============================================================
        # 6. UNITS OF MEASUREMENT
        # =============================================================
        print("Seeding Units of Measurement...")
        units = [
            Unit(name="Piece", abbreviation="pcs", decimal_places=0),
            Unit(name="Kilogram", abbreviation="kg", decimal_places=3),
            Unit(name="Gram", abbreviation="g", decimal_places=0),
            Unit(name="Liter", abbreviation="L", decimal_places=3),
            Unit(name="Meter", abbreviation="m", decimal_places=2),
            Unit(name="Pack", abbreviation="pk", decimal_places=0),
            Unit(name="Box", abbreviation="box", decimal_places=0),
            Unit(name="Dozen", abbreviation="dz", decimal_places=0),
        ]
        session.add_all(units)
        session.flush()
        unit_map = {u.name: u for u in units}

        # =============================================================
        # 6B. WARRANTY POLICIES (#821)
        # =============================================================
        print("Seeding Warranty Policies...")
        pol_7d = WarrantyPolicy(
            name="7 days shop replacement",
            name_si="දින 7ක කඩේ ආදේශනය",
            name_ta="7 நாட்கள் கடை மாற்று உத்தரவாதம்",
            warranty_type="SHOP",
            duration=7,
            duration_unit="DAYS",
            remedy="REPLACE_ONLY",
            provider_name=None,
            terms_text="Item must be returned with complete original packaging, accessories and proof of purchase within 7 days. Physical damage or liquid ingress voids coverage.",
            terms_text_si="මුල් ඇසුරුම, අමතර කොටස් සහ මිලදී ගැනීමේ සාක්ෂි සහිතව දින 7ක් ඇතුළත භාණ්ඩය ආපසු ලබා දිය යුතුය. භෞතික හානි හෝ දියර කාන්දු වීම් ආවරණය නොවේ.",
            terms_text_ta="பொருள் 7 நாட்களுக்குள் முழுமையான அசல் பேக்கேஜிங், பாகங்கள் மற்றும் கொள்முதல் சான்றுடன் திரும்பப் பெறப்பட வேண்டும். உடல் சேதம் அல்லது திரவ உட்செலுத்துதல் உத்தரவாதத்தை ரத்து செய்கிறது.",
            exclusions_text="Physical damage, liquid damage, customer misuse, unauthorized repair attempts.",
            exclusions_text_si="භෞතික හානි, දියර කාන්දු වීම, පාරිභෝගික අනිසි භාවිතය, අනවසර අලුත්වැඩියා උත්සාහයන්.",
            exclusions_text_ta="உடல் சேதம், திரவ சேதம், வாடிக்கையாளர் தவறான பயன்பாடு, அங்கீகரிக்கப்படாத பழுது முயற்சிகள்.",
            supplier_cover_months=0,
            is_active=True,
            is_template=False,
        )
        pol_6m = WarrantyPolicy(
            name="6 months shop warranty",
            name_si="මාස 6ක කඩේ වගකීම",
            name_ta="6 மாத கடை உத்தரவாதம்",
            warranty_type="SHOP",
            duration=6,
            duration_unit="MONTHS",
            remedy="REPAIR_OR_REPLACE",
            provider_name=None,
            terms_text="Free repair service provided for manufacturing defects within 6 months. Replacement provided if repair is not feasible within 14 working days.",
            terms_text_si="මාස 6ක් ඇතුළත නිෂ්පාදන දෝෂ සඳහා නොමිලේ අලුත්වැඩියා සේවාව සැපයේ. වැඩ කරන දින 14ක් ඇතුළත අලුත්වැඩියා කළ නොහැකි නම් ආදේශනයක් ලබා දේ.",
            terms_text_ta="6 மாதங்களுக்குள் உற்பத்தி குறைபாடுகளுக்கு இலவச பழுதுபார்க்கும் சேவை வழங்கப்படும். 14 வேலை நாட்களுக்குள் பழுதுபார்க்க முடியாவிட்டால் மாற்று வழங்கப்படும்.",
            exclusions_text="Normal wear and tear, cosmetic damage, accidental drops, power surges, pest infestation.",
            exclusions_text_si="සාමාන්‍ය ගෙවීම් සහ කැඩීම්, මතුපිට හානි, අහඹු වැටීම්, විදුලි සැර වැඩිවීම්, පළිබෝධ හානි.",
            exclusions_text_ta="இயல்பான தேய்மானம், ஒப்பனை சேதம், தற்செயலான வீழ்ச்சி, மின் ஏற்ற இறக்கங்கள், பூச்சி தொல்லை.",
            supplier_cover_months=6,
            is_active=True,
            is_template=False,
        )
        pol_1y_shop = WarrantyPolicy(
            name="1 year shop warranty",
            name_si="වසර 1ක කඩේ වගකීම",
            name_ta="1 வருட கடை உத்தரவாதம்",
            warranty_type="SHOP",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name=None,
            terms_text="Comprehensive 1-year shop warranty covering parts and labor for manufacturing defects. Free repair or like-for-like replacement at shop discretion.",
            terms_text_si="නිෂ්පාදන දෝෂ සඳහා කොටස් සහ ශ්‍රමය ආවරණය වන සම්පූර්ණ වසර 1ක කඩේ වගකීම. කඩයේ තීරණය මත නොමිලේ අලුත්වැඩියාව හෝ සමාන ආදේශනයක්.",
            terms_text_ta="உற்பத்தி குறைபாடுகளுக்கான உதிரிபாகங்கள் மற்றும் உழைப்பை உள்ளடக்கிய விரிவான 1 வருட கடை உத்தரவாதம். கடையின் விருப்பப்படி இலவச பழுதுபார்ப்பு அல்லது சமமான மாற்று.",
            exclusions_text="Unauthorized modification, root/jailbreak, burnt components from lightning/surge, water damage.",
            exclusions_text_si="අනවසර වෙනස්කම් කිරීම්, රූට්/ජේල්බ්‍රේක්, අකුණු/විදුලි සැරෙන් දැවී ගිය කොටස්, ජල හානි.",
            exclusions_text_ta="அங்கீகரிக்கப்படாத மாற்றம், ரூட்/ஜெயில்பிரேக், மின்னல்/மின் ஏற்றத்தால் எரிந்த பாகங்கள், நீர் சேதம்.",
            supplier_cover_months=12,
            is_active=True,
            is_template=False,
        )
        pol_1y_mfg = WarrantyPolicy(
            name="1 year manufacturer warranty",
            name_si="වසර 1ක නිෂ්පාදක වගකීම",
            name_ta="1 வருட உற்பத்தியாளர் உத்தரவாதம்",
            warranty_type="MANUFACTURER",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name="Authorized Service Center",
            terms_text="Claims must be routed to the manufacturer authorized service center with original invoice. Shop acts as forwarding agent where requested.",
            terms_text_si="හිමිකම් පෑම් මුල් ඉන්වොයිසිය සමඟ නිෂ්පාදකයාගේ බලයලත් සේවා මධ්‍යස්ථානය වෙත යොමු කළ යුතුය. ඉල්ලීමක් ඇති විට කඩය යොමු කිරීමේ නියෝජිතයෙකු ලෙස ක්‍රියා කරයි.",
            terms_text_ta="அசல் இன்வாய்ஸுடன் உற்பத்தியாளர் அங்கீகரிக்கப்பட்ட சேவை மையத்திற்கு கோரிக்கைகள் அனுப்பப்பட வேண்டும். கோரப்பட்டால் கடை முன்னனுப்புதல் முகவராக செயல்படும்.",
            exclusions_text="Manufacturer exclusions apply. Void if serial label removed, defaced or altered.",
            exclusions_text_si="නිෂ්පාදකයාගේ බැහැර කිරීම් අදාළ වේ. අනුක්‍රමික අංක ලේබලය ඉවත් කර, විකෘති කර හෝ වෙනස් කර ඇත්නම් අවලංගු වේ.",
            exclusions_text_ta="உற்பத்தியாளர் விலக்குகள் பொருந்தும். வரிசை எண் லேபிள் அகற்றப்பட்டால், அழிக்கப்பட்டால் அல்லது மாற்றப்பட்டால் செல்லாது.",
            supplier_cover_months=12,
            is_active=True,
            is_template=False,
        )
        pol_ext_1y = WarrantyPolicy(
            name="1 year extended warranty",
            name_si="වසර 1ක දීර්ඝ කළ වගකීම",
            name_ta="1 வருட நீட்டிக்கப்பட்ட உத்தரவாதம்",
            warranty_type="EXTENDED",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            extended_starts="AFTER_BASE",
            provider_name=None,
            terms_text="Extends warranty coverage by 1 additional year following expiration of the base warranty. Covers parts and labor for manufacturing defects.",
            terms_text_si="මූලික වගකීම් කාලය අවසන් වූ පසු තවත් වසර 1ක් සඳහා ආවරණය දීර්ඝ කරයි. නිෂ්පාදන දෝෂ සඳහා කොටස් සහ ශ්‍රමය ආවරණය කෙරේ.",
            terms_text_ta="அடிப்படை உத்தரவாதம் காலாவதியான பிறகு மேலும் 1 வருடத்திற்கு உத்தரவாத கவரேஜை நீட்டிக்கிறது. உற்பத்தி குறைபாடுகளுக்கான பாகங்கள் மற்றும் உழைப்பை உள்ளடக்கியது.",
            exclusions_text="Physical damage, liquid ingress, unauthorized modification, power surges.",
            exclusions_text_si="භෞතික හානි, දියර කාන්දු වීම, අනවසර වෙනස්කම් කිරීම්, විදුලි සැර වැඩිවීම්.",
            exclusions_text_ta="உடல் சேதம், திரவ ஊடுருவல், அங்கீகரிக்கப்படாத மாற்றம், மின் ஏற்ற இறக்கங்கள்.",
            supplier_cover_months=0,
            is_active=True,
            is_template=False,
        )
        session.add_all([pol_7d, pol_6m, pol_1y_shop, pol_1y_mfg, pol_ext_1y])
        session.flush()

        # =============================================================
        # 7. CATEGORIES (hierarchical — parent + sub-categories)
        # =============================================================
        print("Seeding Categories...")
        # Parent categories
        cat_food = Category(name="Food & Grocery", color="#FF9800")
        cat_beverage = Category(name="Beverages", color="#00BCEB")
        cat_household = Category(name="Household", color="#9C27B0")
        cat_personal = Category(name="Personal Care", color="#E91E63")
        cat_dairy = Category(name="Dairy & Chilled", color="#4CAF50")
        cat_snacks = Category(name="Snacks & Confectionery", color="#FFD700")
        cat_pharmacy = Category(name="Pharmacy", color="#F44336", tax_exempt=True)
        cat_produce = Category(name="Fresh Produce", color="#39FF14")
        cat_stationery = Category(name="Stationery", color="#607D8B")
        cat_electronics = Category(name="Electronics", color="#2196F3", default_warranty_policy_id=pol_1y_shop.id)

        session.add_all(
            [
                cat_food,
                cat_beverage,
                cat_household,
                cat_personal,
                cat_dairy,
                cat_snacks,
                cat_pharmacy,
                cat_produce,
                cat_stationery,
                cat_electronics,
            ]
        )
        session.flush()

        # Sub-categories
        sub_rice = Category(name="Rice & Flour", color="#FFC107", parent_id=cat_food.id)
        sub_spices = Category(name="Spices & Condiments", color="#FF5722", parent_id=cat_food.id)
        sub_canned = Category(name="Canned & Packaged", color="#795548", parent_id=cat_food.id)
        sub_oil = Category(name="Cooking Oil", color="#CDDC39", parent_id=cat_food.id)
        sub_soft = Category(name="Soft Drinks", color="#03A9F4", parent_id=cat_beverage.id)
        sub_tea = Category(name="Tea & Coffee", color="#8D6E63", parent_id=cat_beverage.id)
        sub_cleaning = Category(name="Cleaning", color="#AB47BC", parent_id=cat_household.id)
        sub_laundry = Category(name="Laundry", color="#CE93D8", parent_id=cat_household.id)
        sub_veg = Category(name="Vegetables", color="#66BB6A", parent_id=cat_produce.id)
        sub_fruit = Category(name="Fruits", color="#AED581", parent_id=cat_produce.id)

        session.add_all(
            [
                sub_rice,
                sub_spices,
                sub_canned,
                sub_oil,
                sub_soft,
                sub_tea,
                sub_cleaning,
                sub_laundry,
                sub_veg,
                sub_fruit,
            ]
        )
        session.flush()

        # =============================================================
        # 8. SUPPLIERS
        # =============================================================
        print("Seeding Suppliers...")
        suppliers = [
            Supplier(
                company_name="Munchee (Pvt) Ltd",
                contact_person="Kamal Perera",
                phone="0112223333",
                email="orders@munchee.lk",
                address="No. 25, Dambulla Rd, Kurunegala",
                tax_number="TAX-123456789",
                current_payable=Decimal("45000.00"),
                payment_terms=30,
            ),
            Supplier(
                company_name="Ceylon Biscuits Limited (CBL)",
                contact_person="Nimal Jayawardena",
                phone="0114445555",
                email="sales@cbl.lk",
                address="No. 10, Minuwangoda Rd, Ja-Ela",
                tax_number="TAX-987654321",
                current_payable=Decimal("28500.00"),
                payment_terms=30,
            ),
            Supplier(
                company_name="Unilever Sri Lanka",
                contact_person="Priya Fernando",
                phone="0112445566",
                email="orders@unilever.lk",
                address="No. 258, Grandpass Rd, Colombo 14",
                tax_number="TAX-UNI-001",
                current_payable=Decimal("62000.00"),
                payment_terms=45,
            ),
            Supplier(
                company_name="Lanka Soy (Pvt) Ltd",
                contact_person="Suresh Bandara",
                phone="0372223344",
                email="sales@lankasoy.lk",
                address="Nelumpathvila, Anuradhapura",
                tax_number="TAX-LSOY-001",
                current_payable=Decimal("0.00"),
                payment_terms=14,
            ),
            Supplier(
                company_name="CIC Agri Business",
                contact_person="Dilan Wijesinghe",
                phone="0112008800",
                email="agri@cic.lk",
                address="No. 199, Kew Rd, Colombo 02",
                tax_number="TAX-CIC-001",
                current_payable=Decimal("15000.00"),
                payment_terms=30,
            ),
            Supplier(
                company_name="Dambulla Economic Centre",
                contact_person="Mahinda Gunawardena",
                phone="0662284567",
                address="Dambulla Manning Market",
                current_payable=Decimal("8500.00"),
                payment_terms=7,
            ),
            Supplier(
                company_name="Hemas Holdings PLC",
                contact_person="Ranjith de Silva",
                phone="0112691691",
                email="trade@hemas.lk",
                address="No. 75, Braybrooke Pl, Colombo 02",
                tax_number="TAX-HEMAS-001",
                current_payable=Decimal("0.00"),
                payment_terms=30,
            ),
            Supplier(
                company_name="Prima Ceylon (Pvt) Ltd",
                contact_person="Asanka Jayasuriya",
                phone="0112300300",
                email="supply@prima.lk",
                address="No. 52, Beira Lake Rd, Colombo 01",
                tax_number="TAX-PRIMA-001",
                current_payable=Decimal("22000.00"),
                payment_terms=30,
            ),
            Supplier(
                company_name="Softlogic Retail (Pvt) Ltd",
                contact_person="Chathura Silva",
                phone="0115556677",
                email="electronics@softlogic.lk",
                address="No. 14, De Fonseka Place, Colombo 04",
                tax_number="TAX-SOFT-001",
                current_payable=Decimal("120000.00"),
                payment_terms=30,
            ),
        ]
        session.add_all(suppliers)
        session.flush()
        sup_map = {s.company_name: s for s in suppliers}

        # =============================================================
        # 9. PRODUCTS — 80+ realistic Sri Lankan retail products
        # =============================================================
        print("Seeding Products...")

        products_data = [
            # ---- Rice & Flour ----
            {
                "barcode": "4796001550018",
                "name_en": "Nipuna Rice Flour 1kg",
                "name_si": "නිපුණ හාල් පිටි",
                "name_ta": "நிபுனா அரிசி மா",
                "price": "320.00",
                "cost": "270.00",
                "stock": 150,
                "reorder": 30,
                "preferred": 200,
                "cat": sub_rice,
                "supplier": "Prima Ceylon (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4796001550025",
                "name_en": "Araliya Nadu Rice 5kg",
                "name_si": "අරලිය නාඩු සහල්",
                "name_ta": "அரளியா நாடு அரிசி",
                "price": "1850.00",
                "cost": "1650.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": sub_rice,
                "supplier": "Prima Ceylon (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4796001550032",
                "name_en": "Araliya White Raw Rice 5kg",
                "name_si": "අරලිය සුදු කැකුළු",
                "name_ta": "அரளியா வெள்ளை அரிசி",
                "price": "1750.00",
                "cost": "1550.00",
                "stock": 60,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_rice,
                "supplier": "Prima Ceylon (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4796001550049",
                "name_en": "Prima Wheat Flour 1kg",
                "name_si": "ප්‍රිමා පිටි",
                "name_ta": "பிரிமா கோதுமை மா",
                "price": "250.00",
                "cost": "210.00",
                "stock": 120,
                "reorder": 30,
                "preferred": 150,
                "cat": sub_rice,
                "supplier": "Prima Ceylon (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4796001550056",
                "name_en": "MDK String Hoppers Flour 1kg",
                "name_si": "MDK ඉඳිආප්ප පිටි",
                "name_ta": "MDK இடியாப்ப மா",
                "price": "380.00",
                "cost": "320.00",
                "stock": 90,
                "reorder": 25,
                "preferred": 120,
                "cat": sub_rice,
                "supplier": "Prima Ceylon (Pvt) Ltd",
                "unit": "Pack",
            },
            # ---- Spices & Condiments ----
            {
                "barcode": "4796003260011",
                "name_en": "MA's Chilli Powder 250g",
                "name_si": "MA's මිරිස් කුඩු",
                "name_ta": "MA's மிளகாய் தூள்",
                "price": "420.00",
                "cost": "350.00",
                "stock": 100,
                "reorder": 25,
                "preferred": 120,
                "cat": sub_spices,
                "supplier": "CIC Agri Business",
                "unit": "Pack",
            },
            {
                "barcode": "4796003260028",
                "name_en": "MA's Turmeric Powder 100g",
                "name_si": "MA's කහ කුඩු",
                "name_ta": "MA's மஞ்சள் தூள்",
                "price": "180.00",
                "cost": "145.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": sub_spices,
                "supplier": "CIC Agri Business",
                "unit": "Pack",
            },
            {
                "barcode": "4796003260035",
                "name_en": "MA's Curry Powder 250g",
                "name_si": "MA's කුළු බඩු",
                "name_ta": "MA's கறி தூள்",
                "price": "520.00",
                "cost": "430.00",
                "stock": 70,
                "reorder": 20,
                "preferred": 100,
                "cat": sub_spices,
                "supplier": "CIC Agri Business",
                "unit": "Pack",
            },
            {
                "barcode": "4796003260042",
                "name_en": "Knorr Chicken Cube 10g x6",
                "name_si": "Knorr චිකන් කියුබ්",
                "name_ta": "Knorr சிக்கன் க்யூப்",
                "price": "260.00",
                "cost": "210.00",
                "stock": 150,
                "reorder": 40,
                "preferred": 200,
                "cat": sub_spices,
                "supplier": "Unilever Sri Lanka",
                "unit": "Pack",
            },
            {
                "barcode": "4796003260059",
                "name_en": "Maggi Coconut Milk Powder 300g",
                "name_si": "මැගී පොල් කිරි පිටි",
                "name_ta": "மேகி தேங்காய்ப்பால் தூள்",
                "price": "480.00",
                "cost": "400.00",
                "stock": 65,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_spices,
                "unit": "Pack",
            },
            # ---- Canned & Packaged ----
            {
                "barcode": "4796005100011",
                "name_en": "Raigam Soya Meat Curry 90g",
                "name_si": "රයිගම් සෝයා මීට්",
                "name_ta": "ரெய்கம் சோயா மீட்",
                "price": "150.00",
                "cost": "120.00",
                "stock": 200,
                "reorder": 50,
                "preferred": 250,
                "cat": sub_canned,
                "supplier": "Lanka Soy (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4796005100028",
                "name_en": "Samaposha Cereal 500g",
                "name_si": "සමපෝෂා",
                "name_ta": "சமபோஷா",
                "price": "1250.00",
                "cost": "1100.00",
                "stock": 45,
                "reorder": 10,
                "preferred": 50,
                "cat": sub_canned,
                "supplier": "Lanka Soy (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4796005100035",
                "name_en": "Dhal (Red Lentils) 500g",
                "name_si": "පරිප්පු",
                "name_ta": "பருப்பு",
                "price": "350.00",
                "cost": "290.00",
                "stock": 120,
                "reorder": 30,
                "preferred": 150,
                "cat": sub_canned,
                "supplier": "CIC Agri Business",
                "unit": "Pack",
            },
            {
                "barcode": "4796005100042",
                "name_en": "Maldive Fish Chips 100g",
                "name_si": "උම්බලකඩ",
                "name_ta": "மாலத்தீவு மீன்",
                "price": "680.00",
                "cost": "580.00",
                "stock": 40,
                "reorder": 10,
                "preferred": 50,
                "cat": sub_canned,
                "unit": "Pack",
            },
            {
                "barcode": "4796005100059",
                "name_en": "Anchor Canned Fish 425g",
                "name_si": "ඇන්කර් මාළු ටින්",
                "name_ta": "ஆங்கர் மீன் டின்",
                "price": "750.00",
                "cost": "650.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": sub_canned,
                "unit": "Piece",
            },
            # ---- Cooking Oil ----
            {
                "barcode": "4796007100017",
                "name_en": "Fortune Coconut Oil 750ml",
                "name_si": "ෆෝචූන් පොල් තෙල්",
                "name_ta": "பார்ச்சூன் தேங்காய் எண்ணெய்",
                "price": "890.00",
                "cost": "780.00",
                "stock": 70,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_oil,
                "unit": "Piece",
            },
            {
                "barcode": "4796007100024",
                "name_en": "Turkey Vegetable Oil 1L",
                "name_si": "ටර්කි එළවළු තෙල්",
                "name_ta": "டர்கி தாவர எண்ணெய்",
                "price": "780.00",
                "cost": "680.00",
                "stock": 55,
                "reorder": 15,
                "preferred": 70,
                "cat": sub_oil,
                "unit": "Piece",
            },
            # ---- Snacks & Biscuits ----
            {
                "barcode": "4792049000108",
                "name_en": "Munchee Super Cream Cracker 490g",
                "name_ta": "மஞ்சி சூப்பர் கிரீம் கிராக்கர் 490g",
                "name_si": "මන්චි සුපර් ක්‍රීම් ක්‍රැකර්",
                "price": "650.00",
                "cost": "500.00",
                "stock": 120,
                "reorder": 30,
                "preferred": 150,
                "cat": cat_snacks,
                "supplier": "Munchee (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4792049000115",
                "name_en": "Munchee Lemon Puff 200g",
                "name_ta": "மஞ்சி லெமன் பஃப் 200g",
                "name_si": "මන්චි ලෙමන් පෆ්",
                "price": "350.00",
                "cost": "280.00",
                "stock": 100,
                "reorder": 25,
                "preferred": 120,
                "cat": cat_snacks,
                "supplier": "Munchee (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4792049000122",
                "name_en": "Munchee Chocolate Biscuit 200g",
                "name_ta": "மஞ்சி சாக்லேட் பிஸ்கட் 200g",
                "name_si": "මන්චි චොකලට් බිස්කට්",
                "price": "380.00",
                "cost": "300.00",
                "stock": 90,
                "reorder": 20,
                "preferred": 100,
                "cat": cat_snacks,
                "supplier": "Munchee (Pvt) Ltd",
                "unit": "Pack",
            },
            {
                "barcode": "4792049000139",
                "name_en": "CBL Marie Biscuit 400g",
                "name_ta": "சிபிஎல் மேரி பிஸ்கட் 400g",
                "name_si": "CBL මේරි බිස්කට්",
                "price": "290.00",
                "cost": "230.00",
                "stock": 110,
                "reorder": 25,
                "preferred": 130,
                "cat": cat_snacks,
                "supplier": "Ceylon Biscuits Limited (CBL)",
                "unit": "Pack",
            },
            {
                "barcode": "4792049000146",
                "name_en": "Maliban Gold Marie 330g",
                "name_ta": "மலிபன் கோல்ட் மேரி 330g",
                "name_si": "මාලිබන් ගෝල්ඩ් මේරි",
                "price": "310.00",
                "cost": "250.00",
                "stock": 95,
                "reorder": 25,
                "preferred": 120,
                "cat": cat_snacks,
                "supplier": "Ceylon Biscuits Limited (CBL)",
                "unit": "Pack",
            },
            {
                "barcode": "4792049000153",
                "name_en": "Maliban Cream Wafer Chocolate 225g",
                "name_ta": "மலிபன் சாக்லேட் கிரீம் வேஃபர் 225g",
                "name_si": "මාලිබන් ක්‍රීම් වේෆර්",
                "price": "320.00",
                "cost": "260.00",
                "stock": 75,
                "reorder": 20,
                "preferred": 100,
                "cat": cat_snacks,
                "supplier": "Ceylon Biscuits Limited (CBL)",
                "unit": "Pack",
            },
            {
                "barcode": "4792049000160",
                "name_en": "KitKat 2 Finger 17g",
                "name_si": "කිට්කැට් දෙකේ පැකට්ටුව 17g",
                "name_ta": "கிட்காட் இரட்டைச் சாக்லேட் 17g",
                "price": "120.00",
                "cost": "95.00",
                "stock": 300,
                "reorder": 50,
                "preferred": 400,
                "cat": cat_snacks,
                "unit": "Piece",
            },
            {
                "barcode": "4792049000177",
                "name_en": "Tipi Tip Chilli Chips 55g",
                "name_ta": "டிபி டிப் மிளகாய் சிப்ஸ் 55g",
                "name_si": "ටිපි ටිප්",
                "price": "100.00",
                "cost": "78.00",
                "stock": 250,
                "reorder": 60,
                "preferred": 300,
                "cat": cat_snacks,
                "supplier": "Munchee (Pvt) Ltd",
                "unit": "Pack",
            },
            # ---- Beverages — Soft Drinks ----
            {
                "barcode": "5449000131805",
                "name_en": "Coca-Cola 1.5L",
                "name_si": "කොකා කෝලා 1.5L",
                "name_ta": "கோகா கோலா 1.5L",
                "price": "490.00",
                "cost": "420.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": sub_soft,
                "unit": "Piece",
            },
            {
                "barcode": "5449000131812",
                "name_en": "Coca-Cola 400ml",
                "name_si": "කොකා කෝලා 400ml",
                "name_ta": "கோகா கோலா 400ml",
                "price": "180.00",
                "cost": "150.00",
                "stock": 200,
                "reorder": 50,
                "preferred": 250,
                "cat": sub_soft,
                "unit": "Piece",
            },
            {
                "barcode": "5449000131829",
                "name_en": "Sprite 1.5L",
                "name_si": "ස්ප්‍රයිට් 1.5L",
                "name_ta": "ஸ்பிரைட் 1.5L",
                "price": "490.00",
                "cost": "420.00",
                "stock": 60,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_soft,
                "unit": "Piece",
            },
            {
                "barcode": "5449000131836",
                "name_en": "Elephant House Cream Soda 400ml",
                "name_ta": "எலிஃபன்ட் ஹவுஸ் கிரீம் சோடா 400ml",
                "name_si": "එලිපන්ට් හවුස් ක්‍රීම් සෝඩා",
                "price": "150.00",
                "cost": "120.00",
                "stock": 180,
                "reorder": 40,
                "preferred": 200,
                "cat": sub_soft,
                "unit": "Piece",
            },
            {
                "barcode": "5449000131843",
                "name_en": "Elephant House Ginger Beer 400ml",
                "name_ta": "எலிஃபன்ட் ஹவுஸ் ஜிஞ்சர் பியர் 400ml",
                "name_si": "එලිපන්ට් හවුස් ජින්ජර් බියර්",
                "price": "150.00",
                "cost": "120.00",
                "stock": 160,
                "reorder": 40,
                "preferred": 200,
                "cat": sub_soft,
                "unit": "Piece",
            },
            {
                "barcode": "5449000131850",
                "name_en": "Elephant House Necto 200ml",
                "name_ta": "எலிஃபன்ட் ஹவுஸ் நெக்டோ 200ml",
                "name_si": "නෙක්ටෝ",
                "price": "80.00",
                "cost": "60.00",
                "stock": 250,
                "reorder": 50,
                "preferred": 300,
                "cat": sub_soft,
                "unit": "Piece",
            },
            # ---- Beverages — Tea & Coffee ----
            {
                "barcode": "4796002000011",
                "name_en": "Dilmah Ceylon Tea 50 bags",
                "name_si": "ඩිල්මා තේ",
                "name_ta": "டில்மா தேயிலை",
                "price": "580.00",
                "cost": "480.00",
                "stock": 90,
                "reorder": 20,
                "preferred": 100,
                "cat": sub_tea,
                "unit": "Box",
            },
            {
                "barcode": "4796002000028",
                "name_en": "Zesta Premium Tea 200g",
                "name_ta": "செஸ்டா பிரீமியம் தேயிலை 200g",
                "name_si": "සෙස්ටා තේ",
                "price": "650.00",
                "cost": "540.00",
                "stock": 70,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_tea,
                "unit": "Pack",
            },
            {
                "barcode": "4796002000035",
                "name_en": "Nescafe Classic 100g",
                "name_si": "නෙස්කැෆේ ක්ලැසික් 100g",
                "name_ta": "நெஸ்கஃபே கிளாசிக் 100g",
                "price": "1350.00",
                "cost": "1150.00",
                "stock": 40,
                "reorder": 10,
                "preferred": 50,
                "cat": sub_tea,
                "unit": "Piece",
            },
            {
                "barcode": "4796002000042",
                "name_en": "Ratthi Milk Powder 400g",
                "name_si": "රත්ති කිරි පිටි",
                "name_ta": "ரத்தி பால் தூள்",
                "price": "850.00",
                "cost": "720.00",
                "stock": 65,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_tea,
                "unit": "Pack",
            },
            {
                "barcode": "4796002000059",
                "name_en": "Highland Full Cream Milk 1L",
                "name_si": "හයිලන්ඩ් කිරි",
                "name_ta": "ஹைலாந்து பால்",
                "price": "520.00",
                "cost": "450.00",
                "stock": 50,
                "reorder": 10,
                "preferred": 50,
                "cat": cat_dairy,
                "unit": "Piece",
            },
            # ---- Dairy & Chilled ----
            {
                "barcode": "4796009000011",
                "name_en": "Highland Curd 400g",
                "name_si": "හයිලන්ඩ් මීකිරි",
                "name_ta": "ஹைலாந்து தயிர்",
                "price": "250.00",
                "cost": "200.00",
                "stock": 30,
                "reorder": 10,
                "preferred": 40,
                "cat": cat_dairy,
                "unit": "Piece",
            },
            {
                "barcode": "4796009000028",
                "name_en": "Anchor Butter 227g",
                "name_ta": "ஆங்கர் வெண்ணெய் 227g",
                "name_si": "ඇන්කර් බටර්",
                "price": "980.00",
                "cost": "850.00",
                "stock": 25,
                "reorder": 8,
                "preferred": 30,
                "cat": cat_dairy,
                "unit": "Piece",
            },
            {
                "barcode": "4796009000035",
                "name_en": "Kotmale Yoghurt Strawberry 80g",
                "name_ta": "கொத்மலை ஸ்ட்ராபெரி யோகட் 80g",
                "name_si": "කොත්මලේ යෝගට්",
                "price": "85.00",
                "cost": "65.00",
                "stock": 60,
                "reorder": 20,
                "preferred": 80,
                "cat": cat_dairy,
                "unit": "Piece",
            },
            {
                "barcode": "4796009000042",
                "name_en": "Pelwatte Margarine 250g",
                "name_ta": "பெல்வத்த மார்ஜரின் 250g",
                "name_si": "පැල්වත්ත මාගරින්",
                "price": "450.00",
                "cost": "380.00",
                "stock": 40,
                "reorder": 10,
                "preferred": 50,
                "cat": cat_dairy,
                "unit": "Piece",
            },
            # ---- Household — Cleaning ----
            {
                "barcode": "4796011000015",
                "name_en": "Sunlight Dishwash Liquid 500ml",
                "name_ta": "சன்லைட் பாத்திரம் கழுவும் திரவம் 500ml",
                "name_si": "සන්ලයිට් බඳුන් සෝදන",
                "price": "520.00",
                "cost": "430.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": sub_cleaning,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796011000022",
                "name_en": "Vim Scouring Powder 500g",
                "name_ta": "விம் தேய்ப்புத் தூள் 500g",
                "name_si": "විම් පිරිසිදු කුඩු",
                "price": "280.00",
                "cost": "230.00",
                "stock": 60,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_cleaning,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796011000039",
                "name_en": "Harpic Toilet Cleaner 500ml",
                "name_si": "හාපික් වැසිකිළි පිරිසිදුකාරක 500ml",
                "name_ta": "ஹார்பிக் கழிப்பறை சுத்திகரிப்பான் 500ml",
                "price": "680.00",
                "cost": "570.00",
                "stock": 45,
                "reorder": 10,
                "preferred": 60,
                "cat": sub_cleaning,
                "unit": "Piece",
            },
            {
                "barcode": "4796011000046",
                "name_en": "Dettol Antiseptic Liquid 250ml",
                "name_si": "ඩෙටෝල් විෂබීජ නාශක දියර 250ml",
                "name_ta": "டெட்டோல் கிருமிநாசினி 250ml",
                "price": "850.00",
                "cost": "720.00",
                "stock": 35,
                "reorder": 10,
                "preferred": 40,
                "cat": sub_cleaning,
                "unit": "Piece",
            },
            # ---- Household — Laundry ----
            {
                "barcode": "4796012000012",
                "name_en": "Sunlight Washing Powder 1kg",
                "name_ta": "சன்லைட் சலவைத் தூள் 1kg",
                "name_si": "සන්ලයිට් සෝදන කුඩු",
                "price": "480.00",
                "cost": "400.00",
                "stock": 100,
                "reorder": 25,
                "preferred": 120,
                "cat": sub_laundry,
                "supplier": "Unilever Sri Lanka",
                "unit": "Pack",
            },
            {
                "barcode": "4796012000029",
                "name_en": "Surf Excel Washing Powder 1kg",
                "name_ta": "சர்ஃப் எக்செல் சலவைத் தூள் 1kg",
                "name_si": "සර්ෆ් එක්සෙල්",
                "price": "620.00",
                "cost": "520.00",
                "stock": 70,
                "reorder": 20,
                "preferred": 90,
                "cat": sub_laundry,
                "supplier": "Unilever Sri Lanka",
                "unit": "Pack",
            },
            {
                "barcode": "4796012000036",
                "name_en": "Sunlight Bar Soap 115g",
                "name_ta": "சன்லைட் சலவைச் சவர்க்காரம் 115g",
                "name_si": "සන්ලයිට් සබන්",
                "price": "110.00",
                "cost": "90.00",
                "stock": 200,
                "reorder": 50,
                "preferred": 250,
                "cat": sub_laundry,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796012000043",
                "name_en": "Comfort Fabric Softener 200ml",
                "name_ta": "கம்ஃபர்ட் துணி மென்மையாக்கி 200ml",
                "name_si": "කම්ෆට්",
                "price": "350.00",
                "cost": "290.00",
                "stock": 55,
                "reorder": 15,
                "preferred": 70,
                "cat": sub_laundry,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            # ---- Personal Care ----
            {
                "barcode": "4796013000019",
                "name_en": "Signal Toothpaste 120g",
                "name_ta": "சிக்னல் பற்பசை 120g",
                "name_si": "සිග්නල් දන්ත පේස්ට්",
                "price": "380.00",
                "cost": "310.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": cat_personal,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796013000026",
                "name_en": "Closeup Toothpaste 120g",
                "name_si": "ක්ලෝස්අප් දන්තාලේප 120g",
                "name_ta": "குளோசப் பற்பசை 120g",
                "price": "350.00",
                "cost": "290.00",
                "stock": 65,
                "reorder": 15,
                "preferred": 80,
                "cat": cat_personal,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796013000033",
                "name_en": "Lifebuoy Soap 100g",
                "name_ta": "லைஃப்பாய் சவர்க்காரம் 100g",
                "name_si": "ලයිෆ්බෝයි සබන්",
                "price": "160.00",
                "cost": "130.00",
                "stock": 150,
                "reorder": 40,
                "preferred": 200,
                "cat": cat_personal,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796013000040",
                "name_en": "Lux Beauty Soap 100g",
                "name_ta": "லக்ஸ் அழகுச் சவர்க்காரம் 100g",
                "name_si": "ලක්ස් සබන්",
                "price": "195.00",
                "cost": "160.00",
                "stock": 120,
                "reorder": 30,
                "preferred": 150,
                "cat": cat_personal,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796013000057",
                "name_en": "Sunsilk Shampoo 80ml",
                "name_ta": "சன்சில்க் ஷாம்பு 80ml",
                "name_si": "සන්සිල්ක් ශැම්පූ",
                "price": "280.00",
                "cost": "230.00",
                "stock": 70,
                "reorder": 20,
                "preferred": 90,
                "cat": cat_personal,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            {
                "barcode": "4796013000064",
                "name_en": "Vaseline Petroleum Jelly 100ml",
                "name_si": "වැස්ලින් පෙට්‍රෝලියම් ජෙලි 100ml",
                "name_ta": "வாசலின் பெட்ரோலியம் ஜெல்லி 100ml",
                "price": "450.00",
                "cost": "380.00",
                "stock": 40,
                "reorder": 10,
                "preferred": 50,
                "cat": cat_personal,
                "supplier": "Unilever Sri Lanka",
                "unit": "Piece",
            },
            # ---- Pharmacy (Tax Exempt) ----
            {
                "barcode": "4796015000013",
                "name_en": "Paracetamol 500mg x10",
                "name_si": "පැරසිටමෝල්",
                "name_ta": "பாராசிட்டமால்",
                "price": "50.00",
                "cost": "30.00",
                "stock": 300,
                "reorder": 50,
                "preferred": 400,
                "cat": cat_pharmacy,
                "supplier": "Hemas Holdings PLC",
                "unit": "Pack",
            },
            {
                "barcode": "4796015000020",
                "name_en": "Vitamin C 500mg x30",
                "name_ta": "விட்டமின் சி 500mg x 30",
                "name_si": "විටමින් C",
                "price": "450.00",
                "cost": "350.00",
                "stock": 60,
                "reorder": 15,
                "preferred": 80,
                "cat": cat_pharmacy,
                "supplier": "Hemas Holdings PLC",
                "unit": "Pack",
            },
            {
                "barcode": "4796015000037",
                "name_en": "Siddhalepa Balm 5g",
                "name_ta": "சித்தாலேப தைலம் 5g",
                "name_si": "සිද්ධාලේප",
                "price": "180.00",
                "cost": "140.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": cat_pharmacy,
                "unit": "Piece",
            },
            {
                "barcode": "4796015000044",
                "name_en": "Band-Aid Strips 10pcs",
                "name_si": "බෑන්ඩ් ඒඩ් තුවාල පටි 10",
                "name_ta": "பேண்ட் எய்ட் காயப் பட்டைகள் 10",
                "price": "220.00",
                "cost": "170.00",
                "stock": 50,
                "reorder": 15,
                "preferred": 60,
                "cat": cat_pharmacy,
                "supplier": "Hemas Holdings PLC",
                "unit": "Pack",
            },
            # ---- Fresh Produce — Vegetables (Weighted) ----
            {
                "barcode": "2000100",
                "name_en": "Red Onion (Per KG)",
                "name_si": "රතු ලූනු",
                "name_ta": "சிவப்பு வெங்காயம்",
                "price": "380.00",
                "cost": "320.00",
                "stock": "50.500",
                "reorder": 10,
                "preferred": 100,
                "cat": sub_veg,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            {
                "barcode": "2000200",
                "name_en": "Potato (Per KG)",
                "name_si": "අල",
                "name_ta": "உருளைக்கிழங்கு",
                "price": "350.00",
                "cost": "280.00",
                "stock": "40.000",
                "reorder": 10,
                "preferred": 80,
                "cat": sub_veg,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            {
                "barcode": "2000300",
                "name_en": "Tomato (Per KG)",
                "name_si": "තක්කාලි",
                "name_ta": "தக்காளி",
                "price": "450.00",
                "cost": "350.00",
                "stock": "25.500",
                "reorder": 8,
                "preferred": 50,
                "cat": sub_veg,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            {
                "barcode": "2000400",
                "name_en": "Green Chilli (Per KG)",
                "name_si": "අමු මිරිස්",
                "name_ta": "பச்சை மிளகாய்",
                "price": "680.00",
                "cost": "550.00",
                "stock": "15.000",
                "reorder": 5,
                "preferred": 30,
                "cat": sub_veg,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            {
                "barcode": "2000500",
                "name_en": "Carrot (Per KG)",
                "name_si": "කැරට්",
                "name_ta": "கேரட்",
                "price": "420.00",
                "cost": "340.00",
                "stock": "18.500",
                "reorder": 5,
                "preferred": 40,
                "cat": sub_veg,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            {
                "barcode": "2000600",
                "name_en": "Beans (Per KG)",
                "name_si": "බෝංචි",
                "name_ta": "பீன்ஸ்",
                "price": "520.00",
                "cost": "420.00",
                "stock": "12.000",
                "reorder": 5,
                "preferred": 30,
                "cat": sub_veg,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            # ---- Fresh Produce — Fruits (Weighted) ----
            {
                "barcode": "2001100",
                "name_en": "Banana - Ambul (Per KG)",
                "name_si": "ඇඹුල් කෙසෙල්",
                "name_ta": "வாழை",
                "price": "320.00",
                "cost": "250.00",
                "stock": "30.000",
                "reorder": 10,
                "preferred": 50,
                "cat": sub_fruit,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            {
                "barcode": "2001200",
                "name_en": "Papaya (Per KG)",
                "name_si": "පැපොල්",
                "name_ta": "பப்பாளி",
                "price": "280.00",
                "cost": "200.00",
                "stock": "15.000",
                "reorder": 5,
                "preferred": 30,
                "cat": sub_fruit,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            {
                "barcode": "2001300",
                "name_en": "Mango (Per KG)",
                "name_si": "අඹ",
                "name_ta": "மாம்பழம்",
                "price": "650.00",
                "cost": "500.00",
                "stock": "20.000",
                "reorder": 5,
                "preferred": 40,
                "cat": sub_fruit,
                "supplier": "Dambulla Economic Centre",
                "unit": "Kilogram",
                "weighted": True,
            },
            # ---- Essentials / General ----
            {
                "barcode": "4796018000016",
                "name_en": "White Sugar 1kg",
                "name_si": "සුදු සීනි",
                "name_ta": "வெள்ளை சர்க்கரை",
                "price": "350.00",
                "cost": "300.00",
                "stock": 100,
                "reorder": 20,
                "preferred": 120,
                "cat": cat_food,
                "unit": "Pack",
            },
            {
                "barcode": "4796018000023",
                "name_en": "Salt 500g",
                "name_si": "ලුණු",
                "name_ta": "உப்பு",
                "price": "80.00",
                "cost": "55.00",
                "stock": 150,
                "reorder": 40,
                "preferred": 200,
                "cat": cat_food,
                "unit": "Pack",
            },
            {
                "barcode": "4796018000030",
                "name_en": "Dried Chilli 100g",
                "name_si": "වියළි මිරිස්",
                "name_ta": "காய்ந்த மிளகாய்",
                "price": "280.00",
                "cost": "230.00",
                "stock": 60,
                "reorder": 15,
                "preferred": 80,
                "cat": sub_spices,
                "unit": "Pack",
            },
            {
                "barcode": "4796018000047",
                "name_en": "Tamarind 200g",
                "name_si": "සියඹලා",
                "name_ta": "புளி",
                "price": "180.00",
                "cost": "140.00",
                "stock": 50,
                "reorder": 15,
                "preferred": 60,
                "cat": sub_spices,
                "unit": "Pack",
            },
            # ---- Stationery ----
            {
                "barcode": "4796020000010",
                "name_en": "Atlas A4 Book 200 Pages",
                "name_ta": "அட்லஸ் A4 புத்தகம் 200 பக்கங்கள்",
                "name_si": "ඇට්ලස් පොත",
                "price": "320.00",
                "cost": "260.00",
                "stock": 100,
                "reorder": 20,
                "preferred": 120,
                "cat": cat_stationery,
                "unit": "Piece",
            },
            {
                "barcode": "4796020000027",
                "name_en": "Atlas A5 Exercise Book 80 Pages",
                "name_ta": "அட்லஸ் A5 பயிற்சிப் புத்தகம் 80 பக்கங்கள்",
                "name_si": "ඇට්ලස් කුඩා පොත",
                "price": "120.00",
                "cost": "95.00",
                "stock": 200,
                "reorder": 50,
                "preferred": 250,
                "cat": cat_stationery,
                "unit": "Piece",
            },
            {
                "barcode": "4796020000034",
                "name_en": "Cello Pen Blue",
                "name_si": "සෙලෝ නිල් පෑන",
                "name_ta": "செல்லோ நீலப் பேனா",
                "price": "35.00",
                "cost": "22.00",
                "stock": 300,
                "reorder": 50,
                "preferred": 400,
                "cat": cat_stationery,
                "unit": "Piece",
            },
            {
                "barcode": "4796020000041",
                "name_en": "Eraser White",
                "name_si": "සුදු මකනය",
                "name_ta": "வெள்ளை அழிப்பான்",
                "price": "25.00",
                "cost": "15.00",
                "stock": 200,
                "reorder": 50,
                "preferred": 300,
                "cat": cat_stationery,
                "unit": "Piece",
            },
            # ---- Electronics ----
            {
                "barcode": "4796022000014",
                "name_en": "Eveready Battery AA 2-Pack",
                "name_si": "එවරෙඩි AA බැටරි 2",
                "name_ta": "எவரெடி AA மின்கலங்கள் 2",
                "price": "280.00",
                "cost": "220.00",
                "stock": 80,
                "reorder": 20,
                "preferred": 100,
                "cat": cat_electronics,
                "unit": "Pack",
                "warranty_override": "NONE",
            },
            {
                "barcode": "4796022000021",
                "name_en": "Wipro LED Bulb 9W",
                "name_si": "විප්‍රෝ LED බල්බය 9W",
                "name_ta": "விப்ரோ LED மின்விளக்கு 9W",
                "price": "350.00",
                "cost": "270.00",
                "stock": 40,
                "reorder": 10,
                "preferred": 50,
                "cat": cat_electronics,
                "unit": "Piece",
            },
            {
                "barcode": "8806091234567",
                "name_en": "Samsung Galaxy A15 128GB",
                "name_si": "සැම්සුන්ග් ගැලැක්සි A15 128GB",
                "name_ta": "சாம்சங் கேலக்ஸி A15 128GB",
                "price": "58000.00",
                "cost": "48000.00",
                "stock": 15,
                "reorder": 3,
                "preferred": 20,
                "cat": cat_electronics,
                "unit": "Piece",
                "warranty_policy_id": pol_1y_shop.id,
                "warranty_override": "OVERRIDE",
                "supplier": "Softlogic Retail (Pvt) Ltd",
            },
            {
                "barcode": "WPLAN-1Y",
                "name_en": "1 Year Extended Warranty Plan",
                "name_si": "වසර 1ක දීර්ඝ කළ වගකීම් සැලැස්ම",
                "name_ta": "1 வருட நீட்டிக்கப்பட்ட உத்தரவாத திட்டம்",
                "price": "4500.00",
                "cost": "0.00",
                "stock": 0,
                "cat": cat_electronics,
                "service": True,
                "is_warranty_plan": True,
                "plan_policy_id": pol_ext_1y.id,
                "plan_category_id": cat_electronics.id,
                "warranty_override": "NONE",
            },
            # ---- Service Items ----
            {
                "barcode": "SVC001",
                "name_en": "Delivery Charge",
                "name_si": "බෙදාහැරීමේ ගාස්තුව",
                "name_ta": "டெலிவரி கட்டணம்",
                "price": "350.00",
                "cost": "0.00",
                "stock": 0,
                "cat": cat_food,
                "service": True,
            },
            {
                "barcode": "SVC002",
                "name_en": "Carry Bag - Large",
                "name_ta": "பெரிய கைப்பை",
                "name_si": "කවරය - විශාල",
                "price": "20.00",
                "cost": "12.00",
                "stock": 500,
                "reorder": 100,
                "preferred": 600,
                "cat": cat_household,
                "unit": "Piece",
            },
        ]

        product_objs = []
        for pd in products_data:
            p = Product(
                barcode=pd["barcode"],
                name_en=pd["name_en"],
                name_si=pd.get("name_si"),
                name_ta=pd.get("name_ta"),
                price=Decimal(pd["price"]),
                cost=Decimal(pd["cost"]),
                stock_qty=Decimal(str(pd["stock"])),
                is_weighted=pd.get("weighted", False),
                is_service=pd.get("service", False),
                reorder_point=Decimal(str(pd.get("reorder", 0))),
                preferred_qty=Decimal(str(pd.get("preferred", 0))),
                category=pd.get("cat"),
                unit=unit_map.get(pd.get("unit")) if pd.get("unit") else None,
                warranty_override=pd.get("warranty_override", "INHERIT"),
                warranty_policy_id=pd.get("warranty_policy_id"),
                serial_mode=pd.get("serial_mode", "OFF"),
                is_warranty_plan=pd.get("is_warranty_plan", False),
                plan_policy_id=pd.get("plan_policy_id"),
                plan_category_id=pd.get("plan_category_id"),
            )
            # Link to supplier
            sup_name = pd.get("supplier")
            if sup_name and sup_name in sup_map:
                p.default_supplier_id = sup_map[sup_name].id
            product_objs.append(p)

        session.add_all(product_objs)
        session.flush()

        # Link products to suppliers (many-to-many)
        for p, pd in zip(product_objs, products_data, strict=False):
            sup_name = pd.get("supplier")
            if sup_name and sup_name in sup_map:
                p.suppliers.append(sup_map[sup_name])
        session.flush()

        # Build product lookup by barcode
        prod_map = {p.barcode: p for p in product_objs}

        # =============================================================
        # Dedicated perishable items with traceable opening lots.
        from cbpos.core.models import ProductBatch

        dairy_names = (
            ("Fresh Curd 500g", "නැවුම් මුදවපු කිරි 500g", "புதிய தயிர் 500g"),
            ("Plain Yoghurt 80g", "සාමාන්‍ය යෝගට් 80g", "சாதாரண யோகட் 80g"),
            ("Pasteurized Milk 1L", "පාස්චරීකෘත කිරි 1L", "பதப்படுத்திய பால் 1L"),
        )
        for index, (name, sinhala, tamil) in enumerate(dairy_names, 1):
            dairy = Product(
                barcode=f"DEMO-DAIRY-{index}",
                name_en=name,
                name_si=sinhala,
                name_ta=tamil,
                price=Decimal(150 * index),
                cost=Decimal(110 * index),
                category=cat_dairy,
                tracks_batches=True,
                stock_qty=30,
            )
            prod_map[dairy.barcode] = dairy
            session.add(dairy)
            session.flush()
            for lot, days in enumerate((3, 21), 1):
                batch = ProductBatch(
                    product_id=dairy.id,
                    batch_no=f"D{index}-{lot}",
                    qty_on_hand=15,
                    expiry_date=datetime.now().date() + timedelta(days=days),
                    mrp=dairy.price,
                    cost=dairy.cost,
                )
                session.add(batch)
                session.flush()
                session.add(
                    StockMovement(
                        product_id=dairy.id,
                        batch_id=batch.id,
                        user_id=admin.id,
                        timestamp=batch.received_at,
                        type="OPENING",
                        qty_change=15,
                        balance_after=lot * 15,
                    )
                )

        # 10. COMPOSITE ITEMS
        # =============================================================
        print("Seeding Composite Items...")
        hamper = Product(
            barcode="HAMPER001",
            name_en="New Year Hamper",
            name_ta="புத்தாண்டுப் பரிசுக் கூடை",
            name_si="අලුත් අවුරුදු තිළිණය",
            price=Decimal("1500.00"),
            cost=Decimal("1090.00"),
            stock_qty=Decimal("0.000"),
            category=cat_snacks,
            is_composite=True,
        )
        session.add(hamper)
        session.flush()

        biscuit = prod_map["4792049000108"]  # Munchee Cream Cracker
        soap = prod_map["4796012000036"]  # Sunlight Bar Soap
        comps = [
            CompositeItem(parent_product_id=hamper.id, child_product_id=biscuit.id, qty=Decimal("2.000")),
            CompositeItem(parent_product_id=hamper.id, child_product_id=soap.id, qty=Decimal("1.000")),
        ]
        session.add_all(comps)
        session.flush()

        product_objs.append(hamper)
        prod_map[hamper.barcode] = hamper

        # =============================================================
        # 11. CUSTOMERS (15 realistic Sri Lankan customers)
        # =============================================================
        print("Seeding Customers...")
        customers = [
            Customer(
                name="Kasun Perera",
                phone="0771234567",
                address="No. 45, Galle Rd, Panadura",
                credit_limit=Decimal("10000.00"),
                current_debt=Decimal("2500.00"),
                loyalty_points=150,
            ),
            Customer(
                name="Nimali Fernando",
                phone="0712345678",
                email="nimali.f@gmail.com",
                address="No. 12, Station Rd, Gampaha",
                credit_limit=Decimal("5000.00"),
                current_debt=Decimal("0.00"),
                loyalty_points=80,
            ),
            Customer(
                name="Saman Kumara",
                phone="0761234567",
                address="No. 78, Main St, Kandy",
                credit_limit=Decimal("15000.00"),
                current_debt=Decimal("7200.00"),
                loyalty_points=320,
                price_list_id=pl_wholesale.id,
            ),
            Customer(
                name="Malini Jayawardena",
                phone="0701234567",
                address="No. 3, Temple Rd, Matara",
                credit_limit=Decimal("8000.00"),
                loyalty_points=45,
            ),
            Customer(
                name="Ruwan Silva",
                phone="0781234567",
                email="ruwan.silva@yahoo.com",
                address="No. 56, Kandy Rd, Kadawatha",
                credit_limit=Decimal("20000.00"),
                current_debt=Decimal("12500.00"),
                loyalty_points=520,
                price_list_id=pl_wholesale.id,
            ),
            Customer(
                name="Chaminda Bandara",
                phone="0751234567",
                address="No. 22, Lake Rd, Kurunegala",
                credit_limit=Decimal("5000.00"),
                current_debt=Decimal("4800.00"),
                loyalty_points=15,
            ),
            Customer(
                name="Dilini Rathnayake",
                phone="0721234567",
                email="dilini.r@outlook.com",
                credit_limit=Decimal("3000.00"),
                loyalty_points=200,
            ),
            # B2B Company Customers
            Customer(
                name="Sampath Herath",
                company_name="Herath Grocery Mart",
                is_company=True,
                phone="0112567890",
                email="info@herathmart.lk",
                address="No. 150, Colombo Rd, Negombo",
                vat_number="VAT-HGM-2024-001",
                tax_id="TIN-123456789",
                credit_limit=Decimal("100000.00"),
                current_debt=Decimal("35000.00"),
                payment_terms=30,
                price_list_id=pl_wholesale.id,
            ),
            Customer(
                name="Lakshman Wijesinghe",
                company_name="LW Supermarket",
                is_company=True,
                phone="0332267890",
                email="orders@lwsuper.lk",
                address="No. 88, Main St, Chilaw",
                vat_number="VAT-LWSM-2024-002",
                tax_id="TIN-987654321",
                credit_limit=Decimal("150000.00"),
                current_debt=Decimal("62000.00"),
                payment_terms=45,
                price_list_id=pl_wholesale.id,
            ),
            Customer(
                name="Priyantha Mendis",
                company_name="Mendis Restaurant",
                is_company=True,
                phone="0412234567",
                address="No. 5, Beach Rd, Galle",
                credit_limit=Decimal("50000.00"),
                current_debt=Decimal("18000.00"),
                payment_terms=14,
                price_list_id=pl_wholesale.id,
            ),
            Customer(
                name="Anjali Gunawardena",
                phone="0741234567",
                address="No. 67, Hill St, Nuwara Eliya",
                credit_limit=Decimal("5000.00"),
                loyalty_points=90,
            ),
            Customer(
                name="Thilina Karunaratne",
                phone="0691234567",
                credit_limit=Decimal("3000.00"),
                current_debt=Decimal("1200.00"),
            ),
            Customer(
                name="Sachini Weerasinghe",
                phone="0681234567",
                email="sachini.w@gmail.com",
                address="No. 34, Flower Rd, Colombo 07",
                loyalty_points=450,
            ),
            Customer(
                name="Jagath Kumara",
                phone="0651234567",
                address="No. 91, Gampola Rd, Peradeniya",
                credit_limit=Decimal("8000.00"),
                current_debt=Decimal("3500.00"),
            ),
            Customer(
                name="Walk-in Customer",
                phone="0000000000",
                credit_limit=Decimal("0.00"),
            ),
        ]
        session.add_all(customers)
        session.flush()

        # Seed initial opening ledger entries for customers with outstanding debt (#284)
        admin_user = session.query(User).filter_by(username="admin").first()
        admin_id = admin_user.id if admin_user else 1
        ledger_entries = []
        for cust in customers:
            if cust.current_debt and cust.current_debt > Decimal("0.00"):
                ledger_entries.append(
                    CustomerLedgerEntry(
                        customer_id=cust.id,
                        entry_type="OPENING",
                        amount=cust.current_debt,
                        balance_after=cust.current_debt,
                        reference_doc="INIT-BAL",
                        note="Opening Balance",
                        user_id=admin_id,
                        timestamp=datetime.now() - timedelta(days=45),
                    )
                )
        if ledger_entries:
            session.add_all(ledger_entries)
            session.flush()

        # Seed initial opening loyalty ledger entries for customers with loyalty points
        loyalty_entries = []
        for cust in customers:
            if cust.loyalty_points and cust.loyalty_points > 0:
                loyalty_entries.append(
                    LoyaltyLedgerEntry(
                        customer_id=cust.id,
                        entry_type="OPENING",
                        points=cust.loyalty_points,
                        balance_after=cust.loyalty_points,
                        note="Opening Points",
                        timestamp=datetime.now() - timedelta(days=45),
                    )
                )
        if loyalty_entries:
            session.add_all(loyalty_entries)
            session.flush()

        # =============================================================
        # 12. PRICE LIST ITEMS (wholesale prices for popular products)
        # =============================================================
        print("Seeding Price List Items...")
        wholesale_discounts = [
            ("4796001550025", "1700.00"),  # Araliya Nadu Rice
            ("4796001550032", "1600.00"),  # Araliya White Rice
            ("4796005100028", "1150.00"),  # Samaposha
            ("4796005100035", "310.00"),  # Dhal
            ("4792049000108", "580.00"),  # Munchee Cream Cracker
            ("4792049000139", "260.00"),  # CBL Marie
            ("4796012000012", "430.00"),  # Sunlight Powder
            ("4796012000029", "560.00"),  # Surf Excel
            ("4796013000019", "340.00"),  # Signal
            ("4796002000042", "770.00"),  # Ratthi
            ("4796018000016", "320.00"),  # Sugar
        ]
        for product in prod_map.values():
            session.add(PriceListItem(price_list_id=pl_standard.id, product_id=product.id, price=product.price))
            if product.category_id == sub_soft.id:
                session.add(
                    PriceListItem(
                        price_list_id=pl_happy.id,
                        product_id=product.id,
                        price=(product.price * Decimal("0.90")).quantize(Decimal("0.01")),
                    )
                )
        for barcode, price in wholesale_discounts:
            if barcode in prod_map:
                session.add(
                    PriceListItem(
                        price_list_id=pl_wholesale.id,
                        product_id=prod_map[barcode].id,
                        price=Decimal(price),
                    )
                )
        session.flush()

        # =============================================================
        # 13. PROMOTIONS
        # =============================================================
        print("Seeding Promotions...")
        now = datetime.now()
        promotions = [
            Promotion(
                name="Weekend 5% Off All Snacks",
                category_id=cat_snacks.id,
                start_time=now - timedelta(days=3),
                end_time=now + timedelta(days=30),
                days_of_week="5,6",  # Sat, Sun
                type="PERCENTAGE",
                value=Decimal("5.00"),
                is_active=True,
            ),
            Promotion(
                name="Evening Happy Hour - 10% Off Soft Drinks",
                category_id=sub_soft.id,
                daily_start=time(17),
                daily_end=time(20),
                start_time=now - timedelta(days=7),
                end_time=now + timedelta(days=60),
                type="PERCENTAGE",
                value=Decimal("10.00"),
                is_active=True,
            ),
            Promotion(
                name="Rs.50 Off Laundry Products",
                category_id=sub_laundry.id,
                start_time=now - timedelta(days=1),
                end_time=now + timedelta(days=14),
                type="FIXED_AMOUNT",
                value=Decimal("50.00"),
                is_active=True,
            ),
        ]
        session.add_all(promotions)
        session.flush()

        # =============================================================
        # 14. PAYMENT METHODS
        # =============================================================
        print("Seeding Payment Methods...")
        payment_methods = [
            PaymentMethod(name="Cash", kind=PaymentMethodKind.CASH, is_cash=True, open_drawer=True),
            PaymentMethod(name="Card", kind=PaymentMethodKind.CARD, is_cash=False, open_drawer=False, shortcut="F11"),
            PaymentMethod(name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, open_drawer=False),
            PaymentMethod(name="QR/Mobile", kind=PaymentMethodKind.QR, is_cash=False, open_drawer=False),
            PaymentMethod(name="Cheque", kind=PaymentMethodKind.CHEQUE, is_cash=False, open_drawer=False),
            PaymentMethod(name="Bank Transfer", kind=PaymentMethodKind.TRANSFER, is_cash=False, open_drawer=False),
        ]
        session.add_all(payment_methods)
        session.flush()

        # =============================================================
        # 15. HISTORICAL SALES (31 days, including today)
        # =============================================================
        print("Seeding Sales History...")
        sale_products = [p for p in product_objs if not p.is_composite and not p.is_service]
        sale_counter = 0

        for days_ago in range(30, -1, -1):
            num_sales = rng.randint(3, 5)
            for _ in range(num_sales):
                sale_counter += 1
                day = now - timedelta(days=days_ago)
                sale_date = min(now, day.replace(hour=8 + 3 * _, minute=rng.randrange(60), second=0, microsecond=0))
                sale_user = rng.choice([cashier, cashier2, manager])
                sale_customer = rng.choice([*customers[:7], None, None, None])  # 30% chance walk-in

                # Pick 1-6 random items
                num_items = rng.randint(1, 6)
                chosen = rng.sample(sale_products, min(num_items, len(sale_products)))

                items = []
                total = Decimal("0.00")
                for prod in chosen:
                    qty = Decimal(str(rng.randint(1, 5)))
                    if prod.is_weighted:
                        qty = Decimal(str(round(rng.uniform(0.25, 3.0), 3)))
                    subtotal = (prod.price * qty).quantize(Decimal("0.01"))
                    total += subtotal
                    items.append(
                        SaleItem(
                            product_id=prod.id,
                            qty=qty,
                            unit_price=prod.price,
                            unit_cost=prod.cost,
                            original_price=prod.price,
                            subtotal=subtotal,
                        )
                    )

                # Tax calculation (backward from MRP)
                vat_base = total / Decimal("1.18")
                tax_vat = (total - vat_base).quantize(Decimal("0.01"))
                tax_sscl = ((total * Decimal("0.5")) * Decimal("0.025")).quantize(Decimal("0.01"))
                net_revenue = (total - tax_vat - tax_sscl).quantize(Decimal("0.01"))

                # Payment method
                method = rng.choices(
                    ["Cash", "Card", "Credit", "QR/Mobile"],
                    weights=[60, 20, 10, 10],
                )[0]

                if method == "Credit":
                    sale_customer = next(
                        (c for c in customers if c.is_company and c.current_debt + total <= c.credit_limit), None
                    )
                    if sale_customer is None:
                        method = "Cash"
                doc_number = f"INV-{sale_date.year}-{sale_counter:05d}"
                sale = Sale(
                    document_number=doc_number,
                    date=sale_date,
                    user_id=sale_user.id,
                    status="COMPLETED",
                    customer_id=sale_customer.id if sale_customer else None,
                    total_amount=total,
                    tax_vat=tax_vat,
                    tax_sscl=tax_sscl,
                    net_revenue=net_revenue,
                    payment_method=method,
                    items=items,
                    payments=[SalePayment(payment_method=method, amount=total)],
                )
                session.add(sale)
                if method == "Credit":
                    session.flush()
                    sale_customer.current_debt += total
                    session.add(
                        CustomerLedgerEntry(
                            customer_id=sale_customer.id,
                            entry_type="SALE",
                            amount=total,
                            balance_after=sale_customer.current_debt,
                            reference_id=sale.id,
                            reference_doc=doc_number,
                            user_id=sale_user.id,
                            timestamp=sale_date,
                        )
                    )

        session.flush()

        # Add one voided sale
        sale_counter += 1
        void_date = datetime.now() - timedelta(days=2, hours=14)
        void_sale = Sale(
            document_number=f"INV-{void_date.year}-{sale_counter:05d}",
            date=void_date,
            user_id=manager.id,
            status="VOID",
            void_reason_id=void_reasons[0].id,  # Cashier Mistake
            total_amount=Decimal("1250.00"),
            tax_vat=Decimal("190.68"),
            tax_sscl=Decimal("15.63"),
            net_revenue=Decimal("1043.69"),
            payment_method="Cash",
            items=[
                SaleItem(
                    product_id=prod_map["4796005100028"].id,  # Samaposha
                    qty=Decimal("1.000"),
                    unit_price=Decimal("1250.00"),
                    original_price=Decimal("1250.00"),
                    subtotal=Decimal("1250.00"),
                ),
            ],
            payments=[SalePayment(payment_method="Cash", amount=Decimal("1250.00"))],
        )
        session.add(void_sale)
        session.flush()

        # =============================================================
        # 15B. WARRANTY SALES & CLAIMS (#829, #830)
        # =============================================================
        print("Seeding Warranty Sales & Claims...")
        phone_prod = prod_map["8806091234567"]
        plan_prod = prod_map["WPLAN-1Y"]
        w_cust1 = customers[0]
        w_cust2 = customers[1]

        # Sale 1: Phone + Extended Warranty Plan (Base + Extended linked)
        sale_counter += 1
        sale1_date = datetime.now() - timedelta(days=45, hours=10)
        sale1_item_phone = SaleItem(
            product_id=phone_prod.id,
            qty=Decimal("1.000"),
            unit_price=phone_prod.price,
            original_price=phone_prod.price,
            subtotal=phone_prod.price,
        )
        sale1_item_plan = SaleItem(
            product_id=plan_prod.id,
            qty=Decimal("1.000"),
            unit_price=plan_prod.price,
            original_price=plan_prod.price,
            subtotal=plan_prod.price,
        )
        sale1_total = phone_prod.price + plan_prod.price
        vat_base1 = sale1_total / Decimal("1.18")
        tax_vat1 = (sale1_total - vat_base1).quantize(Decimal("0.01"))
        tax_sscl1 = ((sale1_total * Decimal("0.5")) * Decimal("0.025")).quantize(Decimal("0.01"))
        net_rev1 = (sale1_total - tax_vat1 - tax_sscl1).quantize(Decimal("0.01"))

        sale1 = Sale(
            document_number=f"INV-{sale1_date.year}-{sale_counter:05d}",
            date=sale1_date,
            user_id=cashier.id,
            status="COMPLETED",
            customer_id=w_cust1.id,
            total_amount=sale1_total,
            tax_vat=tax_vat1,
            tax_sscl=tax_sscl1,
            net_revenue=net_rev1,
            payment_method="Card",
            items=[sale1_item_phone, sale1_item_plan],
            payments=[SalePayment(payment_method="Card", amount=sale1_total)],
        )
        session.add(sale1)
        session.flush()
        sale1_item_plan.covered_item_id = sale1_item_phone.id
        session.flush()

        base_w1 = Warranty(
            code=f"WRN-{now.year}-00001",
            unit_index=1,
            sale_id=sale1.id,
            sale_item_id=sale1_item_phone.id,
            product_id=phone_prod.id,
            customer_id=w_cust1.id,
            policy_id=pol_1y_shop.id,
            customer_name_snapshot=w_cust1.name,
            customer_phone_snapshot=w_cust1.phone,
            serial_number="SN-SAM-A15-001",
            warranty_type="SHOP",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name=None,
            terms_text=pol_1y_shop.terms_text,
            exclusions_text=pol_1y_shop.exclusions_text,
            start_date=sale1_date.date(),
            end_date=sale1_date.date() + timedelta(days=365),
            status="ACTIVE",
        )
        session.add(base_w1)
        session.flush()

        ext_w1 = Warranty(
            code=f"WRN-{now.year}-00002",
            unit_index=1,
            sale_id=sale1.id,
            sale_item_id=sale1_item_phone.id,
            plan_sale_item_id=sale1_item_plan.id,
            covers_warranty_id=base_w1.id,
            product_id=phone_prod.id,
            customer_id=w_cust1.id,
            policy_id=pol_ext_1y.id,
            customer_name_snapshot=w_cust1.name,
            customer_phone_snapshot=w_cust1.phone,
            serial_number="SN-SAM-A15-001",
            warranty_type="EXTENDED",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name=None,
            terms_text=pol_ext_1y.terms_text,
            exclusions_text=pol_ext_1y.exclusions_text,
            start_date=base_w1.end_date + timedelta(days=1),
            end_date=base_w1.end_date + timedelta(days=366),
            status="ACTIVE",
        )
        session.add(ext_w1)

        # Sale 2: Phone with base warranty (with an open claim)
        sale_counter += 1
        sale2_date = datetime.now() - timedelta(days=10, hours=14)
        sale2_item = SaleItem(
            product_id=phone_prod.id,
            qty=Decimal("1.000"),
            unit_price=phone_prod.price,
            original_price=phone_prod.price,
            subtotal=phone_prod.price,
        )
        sale2_total = phone_prod.price
        vat_base2 = sale2_total / Decimal("1.18")
        tax_vat2 = (sale2_total - vat_base2).quantize(Decimal("0.01"))
        tax_sscl2 = ((sale2_total * Decimal("0.5")) * Decimal("0.025")).quantize(Decimal("0.01"))
        net_rev2 = (sale2_total - tax_vat2 - tax_sscl2).quantize(Decimal("0.01"))

        sale2 = Sale(
            document_number=f"INV-{sale2_date.year}-{sale_counter:05d}",
            date=sale2_date,
            user_id=cashier.id,
            status="COMPLETED",
            customer_id=w_cust1.id,
            total_amount=sale2_total,
            tax_vat=tax_vat2,
            tax_sscl=tax_sscl2,
            net_revenue=net_rev2,
            payment_method="Cash",
            items=[sale2_item],
            payments=[SalePayment(payment_method="Cash", amount=sale2_total)],
        )
        session.add(sale2)
        session.flush()

        base_w2 = Warranty(
            code=f"WRN-{now.year}-00003",
            unit_index=1,
            sale_id=sale2.id,
            sale_item_id=sale2_item.id,
            product_id=phone_prod.id,
            customer_id=w_cust1.id,
            policy_id=pol_1y_shop.id,
            customer_name_snapshot=w_cust1.name,
            customer_phone_snapshot=w_cust1.phone,
            serial_number="SN-SAM-A15-002",
            warranty_type="SHOP",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name=None,
            terms_text=pol_1y_shop.terms_text,
            exclusions_text=pol_1y_shop.exclusions_text,
            start_date=sale2_date.date(),
            end_date=sale2_date.date() + timedelta(days=365),
            status="ACTIVE",
        )
        session.add(base_w2)

        # Sale 3: Phone with base warranty (with a resolved claim)
        sale_counter += 1
        sale3_date = datetime.now() - timedelta(days=60, hours=11)
        sale3_item = SaleItem(
            product_id=phone_prod.id,
            qty=Decimal("1.000"),
            unit_price=phone_prod.price,
            original_price=phone_prod.price,
            subtotal=phone_prod.price,
        )
        sale3_total = phone_prod.price
        vat_base3 = sale3_total / Decimal("1.18")
        tax_vat3 = (sale3_total - vat_base3).quantize(Decimal("0.01"))
        tax_sscl3 = ((sale3_total * Decimal("0.5")) * Decimal("0.025")).quantize(Decimal("0.01"))
        net_rev3 = (sale3_total - tax_vat3 - tax_sscl3).quantize(Decimal("0.01"))

        sale3 = Sale(
            document_number=f"INV-{sale3_date.year}-{sale_counter:05d}",
            date=sale3_date,
            user_id=manager.id,
            status="COMPLETED",
            customer_id=w_cust2.id,
            total_amount=sale3_total,
            tax_vat=tax_vat3,
            tax_sscl=tax_sscl3,
            net_revenue=net_rev3,
            payment_method="Cash",
            items=[sale3_item],
            payments=[SalePayment(payment_method="Cash", amount=sale3_total)],
        )
        session.add(sale3)
        session.flush()

        base_w3 = Warranty(
            code=f"WRN-{now.year}-00004",
            unit_index=1,
            sale_id=sale3.id,
            sale_item_id=sale3_item.id,
            product_id=phone_prod.id,
            customer_id=w_cust2.id,
            policy_id=pol_1y_shop.id,
            customer_name_snapshot=w_cust2.name,
            customer_phone_snapshot=w_cust2.phone,
            serial_number="SN-SAM-A15-003",
            warranty_type="SHOP",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name=None,
            terms_text=pol_1y_shop.terms_text,
            exclusions_text=pol_1y_shop.exclusions_text,
            start_date=sale3_date.date(),
            end_date=sale3_date.date() + timedelta(days=365),
            status="REPLACED",
        )
        session.add(base_w3)
        session.flush()

        # Two Claims:
        # Claim 1: Open claim in INTAKE on base_w2
        claim1 = WarrantyClaim(
            document_number=f"CLM-{now.year}-00001",
            date=datetime.now() - timedelta(days=3, hours=4),
            user_id=cashier.id,
            status="COMPLETED",
            warranty_id=base_w2.id,
            product_id=phone_prod.id,
            customer_id=w_cust1.id,
            customer_name_snapshot=w_cust1.name,
            customer_phone_snapshot=w_cust1.phone,
            item_serial="SN-SAM-A15-002",
            claim_status="INTAKE",
            intake_date=datetime.now() - timedelta(days=3, hours=4),
            expected_ready_date=(datetime.now() + timedelta(days=4)).date(),
            defect_description="Touchscreen unresponsive on lower third after update",
            item_condition="Minor bezel scratches, display glass undamaged",
            accessories_received="Original retail packaging and USB cable",
            is_covered=True,
        )
        session.add(claim1)

        # Claim 2: Resolved claim with replacement on base_w3
        softlogic_sup = sup_map.get("Softlogic Retail (Pvt) Ltd")
        claim2 = WarrantyClaim(
            document_number=f"CLM-{now.year}-00002",
            date=datetime.now() - timedelta(days=20, hours=6),
            user_id=manager.id,
            status="COMPLETED",
            warranty_id=base_w3.id,
            product_id=phone_prod.id,
            customer_id=w_cust2.id,
            customer_name_snapshot=w_cust2.name,
            customer_phone_snapshot=w_cust2.phone,
            item_serial="SN-SAM-A15-003",
            claim_status="RESOLVED",
            intake_date=datetime.now() - timedelta(days=20, hours=6),
            expected_ready_date=(datetime.now() - timedelta(days=12)).date(),
            defect_description="Power IC failure; device does not power on or take charge",
            item_condition="Pristine condition",
            accessories_received="Full set with box",
            is_covered=True,
            resolution="REPLACED_SAME",
            resolution_notes="Authorized replacement unit issued under shop warranty",
            replacement_serial="SN-SAM-A15-003-REP",
            replacement_cost_snapshot=phone_prod.cost,
            repair_cost=Decimal("0.00"),
            charge_customer=Decimal("0.00"),
            resolved_by_user_id=manager.id,
            resolved_at=datetime.now() - timedelta(days=14, hours=2),
            collected_by_name=w_cust2.name,
            collected_at=datetime.now() - timedelta(days=12, hours=3),
            defective_unit_status="RETURNED_FROM_SUPPLIER",
            supplier_id=softlogic_sup.id if softlogic_sup else None,
            supplier_rma_ref=f"RMA-SL-{now.year}-881",
            sent_to_supplier_at=datetime.now() - timedelta(days=18, hours=2),
            returned_from_supplier_at=datetime.now() - timedelta(days=14, hours=4),
            supplier_outcome="CREDIT_NOTE",
            supplier_credit_amount=phone_prod.cost,
        )
        session.add(claim2)
        session.flush()

        # =============================================================
        # 16. PURCHASE ORDERS (5 recent purchases)
        # =============================================================
        print("Seeding Purchase Orders...")
        purchases_data = [
            {
                "supplier": "Munchee (Pvt) Ltd",
                "days_ago": 10,
                "items": [
                    ("4792049000108", 50, "480.00"),  # Cream Cracker x50
                    ("4792049000115", 40, "265.00"),  # Lemon Puff x40
                    ("4792049000122", 30, "285.00"),  # Chocolate Biscuit x30
                    ("4792049000177", 100, "70.00"),  # Tipi Tip x100
                ],
            },
            {
                "supplier": "Unilever Sri Lanka",
                "days_ago": 7,
                "items": [
                    ("4796011000015", 40, "410.00"),  # Sunlight Dishwash
                    ("4796012000012", 50, "380.00"),  # Sunlight Powder
                    ("4796012000036", 100, "82.00"),  # Sunlight Soap
                    ("4796013000019", 30, "295.00"),  # Signal
                    ("4796013000033", 60, "120.00"),  # Lifebuoy
                    ("4796013000040", 50, "150.00"),  # Lux
                ],
            },
            {
                "supplier": "Prima Ceylon (Pvt) Ltd",
                "days_ago": 5,
                "items": [
                    ("4796001550018", 80, "255.00"),  # Rice Flour
                    ("4796001550025", 40, "1580.00"),  # Nadu Rice 5kg
                    ("4796001550049", 60, "195.00"),  # Wheat Flour
                ],
            },
            {
                "supplier": "Dambulla Economic Centre",
                "days_ago": 2,
                "items": [
                    ("2000100", 30, "290.00"),  # Red Onion 30kg
                    ("2000200", 25, "250.00"),  # Potato 25kg
                    ("2000300", 15, "310.00"),  # Tomato 15kg
                    ("2000400", 8, "490.00"),  # Green Chilli 8kg
                ],
            },
            {
                "supplier": "Hemas Holdings PLC",
                "days_ago": 3,
                "items": [
                    ("4796015000013", 200, "25.00"),  # Paracetamol
                    ("4796015000020", 30, "320.00"),  # Vitamin C
                    ("4796015000044", 25, "155.00"),  # Band-Aid
                ],
            },
        ]

        for po_idx, po_data in enumerate(purchases_data, 1):
            sup = sup_map[po_data["supplier"]]
            po_date = datetime.now() - timedelta(days=po_data["days_ago"])

            po_items = []
            po_total = Decimal("0.00")
            for barcode, qty, unit_cost in po_data["items"]:
                if barcode in prod_map:
                    cost = Decimal(unit_cost)
                    po_total += cost * Decimal(str(qty))
                    po_items.append(
                        PurchaseItem(
                            product_id=prod_map[barcode].id,
                            qty_received=Decimal(str(qty)),
                            unit_cost=cost,
                        )
                    )

            purchase = Purchase(
                document_number=f"GRN-{po_date.year}-{po_idx:05d}",
                date=po_date,
                user_id=admin.id,
                status="COMPLETED",
                supplier_id=sup.id,
                total_cost=po_total,
                items=po_items,
            )
            session.add(purchase)
        session.flush()

        # =============================================================
        # 17. Payables, contacts, orders, quotes and stock history
        seed_accounts(session, admin, customers, suppliers, now)
        seed_documents(session, admin, customers, product_objs, now)
        seed_movements(session, admin, product_objs, now)
        session.flush()

        # 18. SHIFTS (recent shift history)
        # =============================================================
        print("Seeding Shifts...")
        shifts = []
        for days_ago in range(7, 0, -1):
            shift_start = datetime.now() - timedelta(days=days_ago, hours=16)
            shift_end = datetime.now() - timedelta(days=days_ago, hours=6)
            shift_user = rng.choice([cashier, cashier2])

            start_cash = Decimal("5000.00")
            # Simulate some variance
            expected = start_cash + Decimal(str(rng.randint(8000, 25000)))
            actual = expected + Decimal(str(rng.randint(-200, 100)))

            shift = Shift(
                user_id=shift_user.id,
                start_time=shift_start,
                end_time=shift_end,
                starting_cash=start_cash,
                expected_cash=expected,
                actual_cash=actual,
                status="CLOSED",
            )
            session.add(shift)
            shifts.append(shift)
        session.flush()

        # Current open shift
        open_shift = Shift(
            user_id=cashier.id,
            start_time=datetime.now() - timedelta(hours=3),
            starting_cash=Decimal("5000.00"),
            status="OPEN",
        )
        session.add(open_shift)
        session.flush()
        shifts.append(open_shift)

        # =============================================================
        # 19. CASH MOVEMENTS
        # =============================================================
        print("Seeding Cash Movements...")
        for shift in shifts[:5]:
            session.add(
                CashMovement(
                    shift_id=shift.id,
                    user_id=shift.user_id,
                    type="DROP",
                    amount=Decimal(str(rng.randint(3000, 8000))),
                    reason="Safe drop — excess cash in drawer",
                    timestamp=shift.start_time + timedelta(hours=4),
                )
            )
        # Petty cash payout
        session.add(
            CashMovement(
                shift_id=shifts[2].id,
                user_id=manager.id,
                type="OUT",
                amount=Decimal("1500.00"),
                reason="Petty cash — tea and refreshments for staff",
                timestamp=shifts[2].start_time + timedelta(hours=2),
            )
        )
        session.flush()

        # =============================================================
        # 20. AUDIT LOGS
        # =============================================================
        print("Seeding Audit Logs...")
        audit_actions = []
        for days_ago in range(7, 0, -1):
            t = datetime.now() - timedelta(days=days_ago, hours=16)
            u = rng.choice(users)
            audit_actions.append(
                AuditLog(
                    user_id=u.id,
                    action=f"User {u.username} logged in",
                    event_type="LOGIN",
                    timestamp=t,
                )
            )
            audit_actions.append(
                AuditLog(
                    user_id=u.id,
                    action=f"User {u.username} logged out",
                    event_type="LOGOUT",
                    timestamp=t + timedelta(hours=rng.randint(4, 10)),
                )
            )

        # Some specific events
        audit_actions.append(
            AuditLog(
                user_id=admin.id,
                action=f"Voided sale {void_sale.document_number} — Cashier Mistake",
                event_type="TRANSACTION",
                details="Void reason: MISTAKE, Amount: Rs. 1,250.00",
                timestamp=datetime.now() - timedelta(days=2, hours=14),
            )
        )
        audit_actions.append(
            AuditLog(
                user_id=admin.id,
                action="Price override: Munchee Cream Cracker 650.00 → 600.00",
                event_type="TRANSACTION",
                details="Customer: Saman Kumara, Reason: Bulk purchase discount",
                timestamp=datetime.now() - timedelta(days=3, hours=11),
            )
        )
        audit_actions.append(
            AuditLog(
                user_id=manager.id,
                action="Stock adjustment: Red Onion -2.500 kg (damaged)",
                event_type="TRANSACTION",
                details="Reason: Damaged goods — spoiled due to storage",
                timestamp=datetime.now() - timedelta(days=1, hours=9),
            )
        )

        session.add_all(audit_actions)
        session.flush()

        # =============================================================
        # 21. INVENTORY LOGS (stock adjustments)
        # =============================================================
        print("Seeding Inventory Logs...")
        inv_logs = [
            InventoryLog(
                product_id=prod_map["2000100"].id,
                qty_change=Decimal("-2.500"),
                new_qty=prod_map["2000100"].stock_qty,
                reason="Damaged — spoiled produce",
                user_id=manager.id,
                timestamp=datetime.now() - timedelta(days=1, hours=9),
            ),
            InventoryLog(
                product_id=prod_map["4792049000160"].id,
                qty_change=Decimal("-5.000"),
                new_qty=Decimal("295.000"),
                reason="Expired stock removed",
                user_id=admin.id,
                timestamp=datetime.now() - timedelta(days=4, hours=10),
            ),
            InventoryLog(
                product_id=prod_map["4796009000035"].id,
                qty_change=Decimal("-3.000"),
                new_qty=Decimal("57.000"),
                reason="Damaged — packaging torn",
                user_id=manager.id,
                timestamp=datetime.now() - timedelta(days=5, hours=15),
            ),
            InventoryLog(
                product_id=prod_map["4796018000016"].id,
                qty_change=Decimal("20.000"),
                new_qty=Decimal("120.000"),
                reason="Stock count correction — physical count higher",
                user_id=admin.id,
                timestamp=datetime.now() - timedelta(days=6, hours=8),
            ),
        ]
        session.add_all(inv_logs)
        session.flush()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--throwaway":
        import tempfile

        from sqlalchemy import create_engine

        with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
            test_engine = create_engine(f"sqlite:///{tmp.name}")
            seed_data(engine=test_engine)
            print(f"Throwaway DB seed succeeded: {tmp.name}")
    else:
        seed_data()
