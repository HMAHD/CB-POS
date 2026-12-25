"""Capture 46 Dark-theme screenshots for the CB POS v1.5.0 User Guide.

All writes (database, settings, encryption key, backup password, TLS cert/key,
logs, and backups) are strictly isolated inside a temporary directory that is
cleaned up automatically on exit. Real repository data is never modified.

Usage:
    uv run python scripts/capture_user_guide_screenshots.py --lang en
    uv run python scripts/capture_user_guide_screenshots.py --lang si --out /tmp/si_shots
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

VIEWPORT = (1440, 900)


def _build_demo_settings(lang: str, backup_dir: Path) -> dict:
    """Return isolated demo settings for Ceylon Fresh Mart."""
    return {
        "shop_name": "Ceylon Fresh Mart",
        "shop_address": "No. 42 Galle Road, Colombo 03",
        "shop_phone": "+94 11 257 4820",
        "vat_number": "104582916",
        "company_tax_id": "104582916",
        "currency_symbol": "Rs.",
        "date_format": "YYYY-MM-DD",
        "vat_registered": True,
        "sscl_registered": True,
        "sscl_turnover_preset": "RETAIL",
        "item_tax_exemptions": True,
        "tax_vat_rate": 18.0,
        "tax_sscl_rate": 2.5,
        "tax_sscl_turnover_pct": 50.0,
        "printer_type": "NETWORK",
        "printer_path": "192.168.1.50:9100",
        "receipt_printer_name": "Epson TM-T82III",
        "a4_printer_name": "HP LaserJet Pro M404",
        "language": lang,
        "receipt_header": "Welcome to Ceylon Fresh Mart!\nFresh Groceries & Daily Needs",
        "receipt_footer": "Thank you for shopping with us!\nExchange within 7 days with receipt.",
        "receipt_logo_path": "",
        "shop_type": "grocery",
        "show_barcode": True,
        "show_tax_breakdown": True,
        "merge_items": True,
        "default_search_mode": "ALL",
        "quick_pay_enabled": True,
        "require_void_reason": True,
        "max_discount_percent": 15.0,
        "promotion_stack_with_price_lists": False,
        "receipt_copies": 1,
        "paper_width": "80mm",
        "auto_print_receipt": True,
        "auto_cut_paper": True,
        "cut_type": "partial",
        "feed_lines_before_cut": 3,
        "drawer_on_cash_only": True,
        "drawer_pin": 2,
        "scale_barcode_prefix": "20",
        "scale_decimal_places": 3,
        "company_bank_name": "Commercial Bank of Ceylon",
        "company_account_number": "8001234567",
        "company_bank_branch": "Colombo 03",
        "allow_negative_stock": False,
        "auto_generate_barcodes": True,
        "enable_loyalty": True,
        "enable_sounds": True,
        "auto_select_barcode_match": True,
        "instant_barcode_scan": True,
        "theme": "Dark",
        "font_size": 12,
        "favorite_reports": ["daily_sales_summary", "sales_by_product", "inventory_valuation"],
        "doc_format_sale": "INV-{Y}-{seq:05d}",
        "doc_format_purchase": "GRN-{Y}-{seq:05d}",
        "doc_format_return": "CN-{Y}-{seq:05d}",
        "doc_reset_period": "YEARLY",
        "show_receipt_dialog": False,
        "show_cashier_on_receipt": True,
        "show_terminal_on_receipt": True,
        "show_qr_on_receipt": True,
        "receipt_qr_content": "https://ceylonfreshmart.lk",
        "show_warranty_on_receipt": True,
        "warranty_card_mode": "ASK",
        "receipt_font_preset": "clear",
        "db_mode": "standalone",
        "network_db_host": "192.168.1.10",
        "network_db_port": 5432,
        "network_db_name": "cbpos_main",
        "network_db_user": "cbpos_admin",
        "network_db_sslmode": "prefer",
        "db_statement_timeout": 30,
        "session_timeout_minutes": 15,
        "max_login_attempts": 5,
        "lockout_duration_seconds": 300,
        "auto_update_check": True,
        "default_credit_limit": 10000,
        "loyalty_points_ratio": 100,
        "loyalty_point_value": 1.0,
        "loyalty_min_redeem_points": 100,
        "show_loyalty_on_receipt": True,
        "terminal_id": "TERM-01",
        "terminal_mode": "standalone",
        "sync_server_port": 5555,
        "sync_interval_seconds": 3,
        "auto_report_enabled": True,
        "auto_report_time": "22:00",
        "admin_email": "owner@ceylonfreshmart.lk",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": "587",
        "smtp_user": "reports@ceylonfreshmart.lk",
        "auto_backup_on_close": True,
        "backup_retention_count": 7,
        "backup_dir": str(backup_dir),
        "sidebar_collapsed": False,
        "setup_completed": True,
    }


def _configure_isolated_env(work_dir: Path, lang: str) -> None:
    """Redirect all CB POS data paths into an isolated temporary directory."""
    db_path = work_dir / "cbpos.db"
    settings_path = work_dir / "settings.json"
    key_path = work_dir / ".encryption_key"
    backup_pwd_path = work_dir / ".backup_password"
    backup_dir = work_dir / "backups"
    log_dir = work_dir / "logs"

    backup_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    from cbpos.config import Config

    Config.DATA_DIR = work_dir
    Config.DB_URI = f"sqlite:///{db_path}"

    from cbpos.core.services.config_service import ConfigService

    ConfigService.SETTINGS_FILE = str(settings_path)
    ConfigService._KEY_FILE = str(key_path)
    ConfigService._BACKUP_PASSWORD_FILE = str(backup_pwd_path)

    from cbpos.core.services.error_log_service import ErrorLogService

    ErrorLogService.LOG_DIR = log_dir

    import cbpos.infrastructure.sync_tls as sync_tls

    sync_tls.CERT_FILE = str(work_dir / "sync_tls_cert.pem")
    sync_tls.KEY_FILE = str(work_dir / "sync_tls_key.pem")

    demo_settings = _build_demo_settings(lang, backup_dir)
    settings_path.write_text(json.dumps(demo_settings, indent=2), encoding="utf-8")
    ConfigService._settings = dict(demo_settings)
    ConfigService.load()
    ConfigService._settings["sidebar_collapsed"] = False


def pump(app, wait_ms: int = 80, jobs_ms: int = 4000) -> None:
    """Process Qt events, wait for background QThreads, then flush paint events."""
    from PyQt6.QtTest import QTest

    from cbpos.ui.workers import wait_for_background_jobs

    app.processEvents()
    wait_for_background_jobs(jobs_ms)
    for _ in range(4):
        QTest.qWait(max(15, wait_ms // 4))
        app.processEvents()


def save_widget(widget, filename: str, out_dir: Path, app, wait_ms: int = 100) -> None:
    """Render a widget, save as an optimized PNG, and print dimensions/size."""
    from PIL import Image

    pump(app, wait_ms=wait_ms)
    path = out_dir / filename
    pixmap = widget.grab()
    if pixmap.isNull():
        raise RuntimeError(f"Null pixmap for {filename}")
    if not pixmap.save(str(path), "PNG"):
        raise RuntimeError(f"Failed saving {filename}")
    with Image.open(path) as img:
        img.save(path, format="PNG", optimize=True)
    size_kb = path.stat().st_size / 1024
    print(f"[OK] {filename:34s} {pixmap.width()}x{pixmap.height()}  {size_kb:6.1f} KB", flush=True)


def cleanup_widget(widget, app) -> None:
    """Close and defer-delete a widget cleanly."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication

    widget.close()
    widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def ensure_expanded_sidebar(view) -> None:
    """Ensure the ManagementView or SettingsView sidebar renders expanded at 250px."""
    sidebar = getattr(view, "sidebar", None)
    if sidebar is not None:
        sidebar.is_collapsed = False
        sidebar.setFixedWidth(250)
        if hasattr(sidebar, "_apply_visual_state"):
            sidebar._apply_visual_state(False)
        elif hasattr(sidebar, "_load_logo"):
            sidebar._load_logo()
        for btn in getattr(sidebar, "nav_buttons", []):
            if hasattr(btn, "set_collapsed"):
                btn.set_collapsed(False)
        for lbl in getattr(sidebar, "_section_labels", []):
            lbl.setVisible(True)


def seed_database(db) -> dict:
    """Seed realistic Sri Lankan retail demo data for Ceylon Fresh Mart."""
    from cbpos.core.constants.features import Features
    from cbpos.core.constants.permissions import Permissions
    from cbpos.core.constants.status import PaymentMethodKind
    from cbpos.core.database import Base
    from cbpos.core.models import (
        AuditLog,
        CashMovement,
        Category,
        Customer,
        CustomerLedgerEntry,
        CustomerPayment,
        FeatureFlag,
        LoyaltyLedgerEntry,
        PaymentMethod,
        Permission,
        PriceList,
        PriceListItem,
        Product,
        ProductBatch,
        Proforma,
        ProformaItem,
        Promotion,
        Purchase,
        PurchaseItem,
        PurchaseOrder,
        PurchaseOrderItem,
        Role,
        Sale,
        SaleItem,
        SalePayment,
        Shift,
        StockCount,
        StockCountItem,
        StockMovement,
        Supplier,
        SupplierLedgerEntry,
        SupplierPayment,
        Unit,
        User,
        VoidReason,
        Warranty,
        WarrantyClaim,
        WarrantyClaimEvent,
        WarrantyPolicy,
    )
    from cbpos.core.services.auth_service import AuthService

    Base.metadata.create_all(db.engine)
    now = datetime.now()
    today = date.today()
    ctx: dict = {}

    with db.get_session() as s:
        # 1. Permissions & Roles
        all_codes = Permissions.get_all()
        perm_map: dict[str, Permission] = {}
        for grp_name, codes in Permissions.get_groups().items():
            for code in codes:
                if code not in perm_map:
                    p = Permission(code=code, description=code.replace(".", " ").title(), group=grp_name)
                    s.add(p)
                    perm_map[code] = p
        for code in all_codes:
            if code not in perm_map:
                p = Permission(code=code, description=code.replace(".", " ").title(), group="General")
                s.add(p)
                perm_map[code] = p
        s.flush()

        admin_role = Role(name="Admin", access_level=10)
        admin_role.permissions = list(perm_map.values())

        manager_codes = [
            Permissions.SALES_VIEW,
            Permissions.SALES_ADD_ITEM,
            Permissions.SALES_DISCOUNT,
            Permissions.SALES_REFUND,
            Permissions.SALES_REPRINT,
            Permissions.INVENTORY_VIEW,
            Permissions.INVENTORY_EDIT,
            Permissions.INVENTORY_STOCK_ADJUST,
            Permissions.REPORTS_VIEW_SALES,
            Permissions.REPORTS_EXPORT,
            Permissions.DOCUMENTS_VIEW,
            Permissions.CREDIT_RECEIVE_PAYMENT,
            Permissions.PURCHASE_VIEW,
            Permissions.PURCHASE_CREATE_PO,
            Permissions.PURCHASE_CREATE_GRN,
            Permissions.STOCK_TAKE_VIEW,
            Permissions.STOCK_TAKE_CREATE,
            Permissions.MANAGEMENT_VIEW,
            Permissions.WARRANTY_VIEW,
            Permissions.WARRANTY_CLAIM_CREATE,
            Permissions.WARRANTY_CLAIM_RESOLVE,
        ]
        manager_role = Role(name="Manager", access_level=5)
        manager_role.permissions = [perm_map[c] for c in manager_codes if c in perm_map]

        cashier_codes = [
            Permissions.SALES_VIEW,
            Permissions.SALES_ADD_ITEM,
            Permissions.SALES_REPRINT,
            Permissions.CASH_OPEN_DRAWER,
            Permissions.WARRANTY_VIEW,
        ]
        cashier_role = Role(name="Cashier", access_level=1)
        cashier_role.permissions = [perm_map[c] for c in cashier_codes if c in perm_map]

        s.add_all([admin_role, manager_role, cashier_role])
        s.flush()

        # 2. Users
        pin_hash = AuthService.hash_pin("1234")
        u_admin = User(username="admin", pin_hash=pin_hash, role_id=admin_role.id, is_active=True)
        u_nimal = User(username="nimal.perera", pin_hash=pin_hash, role_id=manager_role.id, is_active=True)
        u_kasuni = User(username="kasuni.silva", pin_hash=pin_hash, role_id=cashier_role.id, is_active=True)
        u_ruwan = User(username="ruwan.fernando", pin_hash=pin_hash, role_id=cashier_role.id, is_active=True)
        s.add_all([u_admin, u_nimal, u_kasuni, u_ruwan])
        s.flush()

        # 3. Feature Flags — enable ALL features
        for fname in Features.ALL:
            s.add(FeatureFlag(name=fname, enabled=True, updated_by=u_admin.id))

        # 4. Payment Methods
        s.add_all(
            [
                PaymentMethod(name="Cash", kind=PaymentMethodKind.CASH, is_cash=True, open_drawer=True, shortcut="F1"),
                PaymentMethod(
                    name="Card", kind=PaymentMethodKind.CARD, is_cash=False, open_drawer=False, shortcut="F2"
                ),
                PaymentMethod(
                    name="LankaQR", kind=PaymentMethodKind.OTHER, is_cash=False, open_drawer=False, shortcut="F3"
                ),
                PaymentMethod(
                    name="Bank Transfer",
                    kind=PaymentMethodKind.TRANSFER,
                    is_cash=False,
                    open_drawer=False,
                    shortcut="F4",
                ),
                PaymentMethod(
                    name="Credit", kind=PaymentMethodKind.CREDIT, is_cash=False, open_drawer=False, shortcut="F5"
                ),
            ]
        )

        # 5. Void Reasons
        s.add_all(
            [
                VoidReason(code="WRONG_ITEM", description="Wrong item scanned"),
                VoidReason(code="CUST_MIND", description="Customer changed mind"),
                VoidReason(code="PRICE_ERR", description="Price mismatch"),
                VoidReason(code="DUP_ENTRY", description="Duplicate receipt entry"),
            ]
        )

        # 6. Units
        u_pcs = Unit(name="Piece", abbreviation="pcs", decimal_places=0)
        u_kg = Unit(name="Kilogram", abbreviation="kg", decimal_places=3)
        u_l = Unit(name="Liter", abbreviation="L", decimal_places=2)
        u_pkt = Unit(name="Packet", abbreviation="pkt", decimal_places=0)
        u_box = Unit(name="Box", abbreviation="box", decimal_places=0)
        u_ctn = Unit(name="Carton", abbreviation="ctn", decimal_places=0)
        s.add_all([u_pcs, u_kg, u_l, u_pkt, u_box, u_ctn])
        s.flush()

        # 7. Warranty Policies
        wp_shop_1y = WarrantyPolicy(
            name="1-Year Shop Warranty",
            warranty_type="SHOP",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name="Ceylon Fresh Mart",
            terms_text="Covers manufacturing defects under normal household use. Original receipt required.",
            exclusions_text="Physical damage, liquid ingress, power surge, or unauthorized repair.",
            supplier_cover_months=6,
            is_active=True,
        )
        wp_mfg_2y = WarrantyPolicy(
            name="2-Year Manufacturer Warranty",
            warranty_type="MANUFACTURER",
            duration=2,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name="Authorized Service Center",
            terms_text="Official manufacturer warranty valid island-wide at authorized service centers.",
            exclusions_text="Consumables, accidental drops, and commercial misuse.",
            supplier_cover_months=24,
            is_active=True,
        )
        wp_app_6m = WarrantyPolicy(
            name="6-Month Appliance Cover",
            warranty_type="SHOP",
            duration=6,
            duration_unit="MONTHS",
            remedy="REPLACE_ONLY",
            provider_name="Ceylon Fresh Mart",
            terms_text="Direct replacement for verified electrical failure within 6 months.",
            exclusions_text="Broken glass, scorched cables, or missing accessories.",
            supplier_cover_months=6,
            is_active=True,
        )
        wp_ext_1y = WarrantyPolicy(
            name="1-Year Extended Care Plan",
            warranty_type="EXTENDED",
            duration=1,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name="Ceylon Fresh Mart Care",
            terms_text="Starts immediately after the base manufacturer warranty expires.",
            exclusions_text="Cosmetic wear and damage from improper voltage.",
            supplier_cover_months=0,
            extended_starts="AFTER_BASE",
            is_active=True,
        )
        s.add_all([wp_shop_1y, wp_mfg_2y, wp_app_6m, wp_ext_1y])
        s.flush()

        # 8. Categories
        cat_grocery = Category(name="Groceries & Rice", color="#22C55E", tax_exempt=True, sscl_exempt=False)
        cat_dairy = Category(name="Dairy & Chilled", color="#38BDF8")
        cat_bev = Category(name="Beverages & Tea", color="#F59E0B")
        cat_bakery = Category(name="Bakery & Snacks", color="#FB923C")
        cat_house = Category(name="Household & Care", color="#A855F7")
        cat_elec = Category(name="Electronics & Appliances", color="#3B82F6", default_warranty_policy_id=wp_mfg_2y.id)
        cat_spices = Category(name="Spices & Condiments", color="#EF4444")
        cat_health = Category(name="Pharmacy & Wellness", color="#14B8A6")
        s.add_all([cat_grocery, cat_dairy, cat_bev, cat_bakery, cat_house, cat_elec, cat_spices, cat_health])
        s.flush()

        # 9. Suppliers
        sup_agro = Supplier(
            company_name="Lanka Agro Foods (Pvt) Ltd",
            contact_person="Sanjeewa Rodrigo",
            phone="+94 11 268 4410",
            email="orders@lankaagro.lk",
            address="No. 18 Peliyagoda Food City Rd, Wattala",
            tax_number="VAT-20934811",
            current_payable=Decimal("84500.00"),
            payment_terms=30,
        )
        sup_dairy = Supplier(
            company_name="Highland Dairy Distributors",
            contact_person="Chamari Jayasinghe",
            phone="+94 81 223 7890",
            email="dispatch@highlanddist.lk",
            address="No. 55 Peradeniya Rd, Kandy",
            tax_number="VAT-31209844",
            current_payable=Decimal("32800.00"),
            payment_terms=14,
        )
        sup_tea = Supplier(
            company_name="Ceylon Tea Estates Co.",
            contact_person="Roshan De Silva",
            phone="+94 11 244 9200",
            email="wholesale@ceylonteaestates.lk",
            address="No. 102 Union Place, Colombo 02",
            tax_number="VAT-44510293",
            current_payable=Decimal("0.00"),
            payment_terms=30,
        )
        sup_elec = Supplier(
            company_name="Metro Electronics Lanka",
            contact_person="Dilshan Wijesinghe",
            phone="+94 11 285 6600",
            email="rma@metroelec.lk",
            address="No. 74 Nawala Rd, Nugegoda",
            tax_number="VAT-55182904",
            current_payable=Decimal("146000.00"),
            payment_terms=45,
        )
        sup_house = Supplier(
            company_name="Orient Household Supplies",
            contact_person="Pradeep Kumara",
            phone="+94 11 291 3340",
            email="sales@orienthouse.lk",
            address="No. 14 Kiribathgoda Rd, Kelaniya",
            tax_number="VAT-66019283",
            current_payable=Decimal("19250.00"),
            payment_terms=21,
        )
        s.add_all([sup_agro, sup_dairy, sup_tea, sup_elec, sup_house])
        s.flush()

        # 10. Products (22 realistic Sri Lankan retail items)
        def mk_prod(
            barcode: str,
            name_en: str,
            price: str,
            cost: str,
            stock: str,
            cat: Category,
            unit: Unit,
            sup: Supplier,
            reorder: str = "10.000",
            pref: str = "30.000",
            **kwargs,
        ) -> Product:
            p = Product(
                barcode=barcode,
                name_en=name_en,
                price=Decimal(price),
                cost=Decimal(cost),
                stock_qty=Decimal(stock),
                category_id=cat.id,
                unit_id=unit.id,
                default_supplier_id=sup.id,
                reorder_point=Decimal(reorder),
                preferred_qty=Decimal(pref),
                is_active=True,
                **kwargs,
            )
            p.suppliers.append(sup)
            s.add(p)
            return p

        p_rice = mk_prod(
            "4792011001011",
            "Keeri Samba Rice 5kg",
            "1450.00",
            "1240.00",
            "48.000",
            cat_grocery,
            u_pkt,
            sup_agro,
            "15.000",
            "60.000",
            purchase_unit_id=u_ctn.id,
            purchase_factor=Decimal("5.000"),
        )
        p_dhal = mk_prod(
            "4792011001028",
            "Red Split Dhal 1kg",
            "340.00",
            "275.00",
            "6.000",
            cat_grocery,
            u_kg,
            sup_agro,
            "20.000",
            "80.000",
        )
        p_sugar = mk_prod(
            "4792011001035",
            "White Sugar 1kg",
            "290.00",
            "240.00",
            "8.000",
            cat_grocery,
            u_kg,
            sup_agro,
            "25.000",
            "100.000",
        )
        p_oil = mk_prod(
            "4792011001042",
            "Pure Coconut Oil 750ml",
            "680.00",
            "550.00",
            "32.000",
            cat_grocery,
            u_pcs,
            sup_agro,
            "10.000",
            "40.000",
        )
        mk_prod(
            "4792011001059",
            "Harischandra Kurakkan Flour 400g",
            "390.00",
            "310.00",
            "24.000",
            cat_grocery,
            u_pkt,
            sup_agro,
        )
        p_anchor = mk_prod(
            "4792022002018",
            "Anchor Full Cream Milk 400g",
            "1140.00",
            "980.00",
            "38.000",
            cat_dairy,
            u_pkt,
            sup_dairy,
            "12.000",
            "48.000",
            tracks_batches=True,
        )
        p_fmilk = mk_prod(
            "4792022002025",
            "Highland Fresh Milk 1L",
            "480.00",
            "395.00",
            "18.000",
            cat_dairy,
            u_l,
            sup_dairy,
            "10.000",
            "40.000",
            tracks_batches=True,
        )
        p_astra = mk_prod(
            "4792022002032",
            "Astra Margarine 250g",
            "520.00",
            "430.00",
            "22.000",
            cat_dairy,
            u_pcs,
            sup_dairy,
            tracks_batches=True,
        )
        p_tea = mk_prod(
            "4792033003015",
            "Dilmah Premium Ceylon Tea 200g",
            "890.00",
            "710.00",
            "42.000",
            cat_bev,
            u_box,
            sup_tea,
            "12.000",
            "50.000",
            purchase_unit_id=u_ctn.id,
            purchase_factor=Decimal("12.000"),
        )
        p_soda = mk_prod(
            "4792033003022",
            "Elephant House Cream Soda 1.5L",
            "420.00",
            "335.00",
            "64.000",
            cat_bev,
            u_pcs,
            sup_tea,
            "18.000",
            "72.000",
        )
        p_marie = mk_prod(
            "4792044004012", "Maliban Gold Marie 80g", "120.00", "92.00", "85.000", cat_bakery, u_pkt, sup_agro
        )
        p_cracker = mk_prod(
            "4792044004029",
            "Munchee Super Cream Cracker 190g",
            "240.00",
            "188.00",
            "52.000",
            cat_bakery,
            u_pkt,
            sup_agro,
        )
        p_soap = mk_prod(
            "4792055005019",
            "Sunlight Lemon Soap 110g",
            "145.00",
            "112.00",
            "96.000",
            cat_house,
            u_pcs,
            sup_house,
            "24.000",
            "120.000",
        )
        mk_prod(
            "4792077007013",
            "Wijaya Roasted Chili Powder 100g",
            "260.00",
            "195.00",
            "4.000",
            cat_spices,
            u_pkt,
            sup_agro,
            "15.000",
            "50.000",
        )
        mk_prod(
            "2000010000001",
            "Red Onions (Local)",
            "580.00",
            "430.00",
            "14.500",
            cat_grocery,
            u_kg,
            sup_agro,
            "10.000",
            "40.000",
            is_weighted=True,
            price_changes_often=True,
        )
        mk_prod(
            "2000020000002",
            "Green Chilies (Fresh)",
            "720.00",
            "540.00",
            "7.250",
            cat_spices,
            u_kg,
            sup_agro,
            "5.000",
            "20.000",
            is_weighted=True,
            price_changes_often=True,
        )
        mk_prod(
            "2000030000003",
            "Nuwara Eliya Potatoes",
            "420.00",
            "310.00",
            "28.000",
            cat_grocery,
            u_kg,
            sup_agro,
            "15.000",
            "60.000",
            is_weighted=True,
            price_changes_often=True,
        )
        mk_prod(
            "2000040000004",
            "Fresh Coconut (Large)",
            "165.00",
            "125.00",
            "54.000",
            cat_grocery,
            u_pcs,
            sup_agro,
            "20.000",
            "100.000",
            price_changes_often=True,
        )
        p_kettle = mk_prod(
            "4792066006016",
            "Singer Electric Kettle 1.7L",
            "6950.00",
            "5400.00",
            "11.000",
            cat_elec,
            u_pcs,
            sup_elec,
            "3.000",
            "12.000",
            warranty_policy_id=wp_mfg_2y.id,
            warranty_override="CUSTOM",
            serial_mode="REQUIRED",
        )
        p_cooker = mk_prod(
            "4792066006023",
            "Abans Rice Cooker 1.8L",
            "12450.00",
            "9800.00",
            "7.000",
            cat_elec,
            u_pcs,
            sup_elec,
            "2.000",
            "10.000",
            warranty_policy_id=wp_mfg_2y.id,
            warranty_override="CUSTOM",
            serial_mode="REQUIRED",
        )
        p_bulb = mk_prod(
            "4792066006030",
            "Philips LED Bulb 12W Cool White",
            "850.00",
            "620.00",
            "34.000",
            cat_elec,
            u_pcs,
            sup_elec,
            "10.000",
            "40.000",
            warranty_policy_id=wp_app_6m.id,
            warranty_override="CUSTOM",
        )
        p_para = mk_prod(
            "4792088008010",
            "Paracetamol 500mg Strip (10s)",
            "120.00",
            "78.00",
            "45.000",
            cat_health,
            u_pkt,
            sup_house,
            "15.000",
            "60.000",
            tracks_batches=True,
        )
        s.flush()

        # 11. Product Batches (expired, expiring soon, fresh)
        s.add_all(
            [
                ProductBatch(
                    product_id=p_fmilk.id,
                    batch_no="HFM-2601-A",
                    expiry_date=today - timedelta(days=3),
                    mrp=Decimal("460.00"),
                    cost=Decimal("380.00"),
                    qty_on_hand=Decimal("4.000"),
                ),
                ProductBatch(
                    product_id=p_fmilk.id,
                    batch_no="HFM-2602-B",
                    expiry_date=today + timedelta(days=8),
                    mrp=Decimal("480.00"),
                    cost=Decimal("395.00"),
                    qty_on_hand=Decimal("14.000"),
                ),
                ProductBatch(
                    product_id=p_anchor.id,
                    batch_no="ANC-0426-X",
                    expiry_date=today + timedelta(days=19),
                    mrp=Decimal("1140.00"),
                    cost=Decimal("980.00"),
                    qty_on_hand=Decimal("12.000"),
                ),
                ProductBatch(
                    product_id=p_anchor.id,
                    batch_no="ANC-0626-Y",
                    expiry_date=today + timedelta(days=165),
                    mrp=Decimal("1180.00"),
                    cost=Decimal("1010.00"),
                    qty_on_hand=Decimal("26.000"),
                ),
                ProductBatch(
                    product_id=p_astra.id,
                    batch_no="AST-2604-C",
                    expiry_date=today + timedelta(days=26),
                    mrp=Decimal("520.00"),
                    cost=Decimal("430.00"),
                    qty_on_hand=Decimal("9.000"),
                ),
                ProductBatch(
                    product_id=p_para.id,
                    batch_no="PCM-9910",
                    expiry_date=today + timedelta(days=12),
                    mrp=Decimal("120.00"),
                    cost=Decimal("78.00"),
                    qty_on_hand=Decimal("15.000"),
                ),
                ProductBatch(
                    product_id=p_para.id,
                    batch_no="PCM-9988",
                    expiry_date=today + timedelta(days=290),
                    mrp=Decimal("120.00"),
                    cost=Decimal("78.00"),
                    qty_on_hand=Decimal("30.000"),
                ),
            ]
        )

        # 12. Price Lists
        pl_wholesale = PriceList(
            name="Wholesale Partners",
            is_active=True,
            start_date=now - timedelta(days=30),
            end_date=now + timedelta(days=335),
        )
        pl_vip = PriceList(name="VIP Loyalty Members", is_active=True, start_date=now - timedelta(days=15))
        s.add_all([pl_wholesale, pl_vip])
        s.flush()
        s.add_all(
            [
                PriceListItem(price_list_id=pl_wholesale.id, product_id=p_rice.id, price=Decimal("1360.00")),
                PriceListItem(price_list_id=pl_wholesale.id, product_id=p_tea.id, price=Decimal("810.00")),
                PriceListItem(price_list_id=pl_wholesale.id, product_id=p_anchor.id, price=Decimal("1080.00")),
                PriceListItem(price_list_id=pl_wholesale.id, product_id=p_oil.id, price=Decimal("630.00")),
                PriceListItem(price_list_id=pl_vip.id, product_id=p_tea.id, price=Decimal("845.00")),
                PriceListItem(price_list_id=pl_vip.id, product_id=p_kettle.id, price=Decimal("6550.00")),
                PriceListItem(price_list_id=pl_vip.id, product_id=p_cooker.id, price=Decimal("11800.00")),
            ]
        )

        # 13. Promotions
        s.add_all(
            [
                Promotion(
                    name="Weekend Ceylon Tea Offer",
                    start_time=now - timedelta(days=5),
                    end_time=now + timedelta(days=25),
                    days_of_week="4,5,6",
                    daily_start=time(9, 0),
                    daily_end=time(21, 0),
                    type="PERCENTAGE",
                    value=Decimal("10.00"),
                    is_active=True,
                    category_id=cat_bev.id,
                ),
                Promotion(
                    name="Bakery Afternoon BOGO",
                    start_time=now - timedelta(days=2),
                    end_time=now + timedelta(days=14),
                    days_of_week="0,1,2,3,4",
                    daily_start=time(14, 0),
                    daily_end=time(18, 0),
                    type="BOGO",
                    value=Decimal("1.00"),
                    is_active=True,
                    category_id=cat_bakery.id,
                ),
                Promotion(
                    name="Colombo Storewide Savings",
                    start_time=now + timedelta(days=1),
                    end_time=now + timedelta(days=30),
                    type="FIXED_AMOUNT",
                    value=Decimal("250.00"),
                    is_active=True,
                    category_id=None,
                ),
            ]
        )

        # 14. Customers
        c_kamala = Customer(
            name="Kamala Perera",
            phone="0771234567",
            email="kamala.p@gmail.com",
            address="12 Dharmapala Mw, Colombo 07",
            credit_limit=Decimal("15000.00"),
            current_debt=Decimal("4850.00"),
            payment_terms=14,
            loyalty_points=320,
            loyalty_card_code="CFM-1001",
            price_list_id=pl_vip.id,
        )
        c_suresh = Customer(
            name="Suresh Fernando",
            phone="0712345678",
            email="suresh.f@yahoo.com",
            address="88 Galle Rd, Mount Lavinia",
            credit_limit=Decimal("25000.00"),
            current_debt=Decimal("12400.00"),
            payment_terms=30,
            loyalty_points=890,
            loyalty_card_code="CFM-1002",
            price_list_id=pl_vip.id,
        )
        c_tharindu = Customer(
            name="Tharindu Jayawardena",
            company_name="Jayawardena Caterers",
            is_company=True,
            phone="0763456789",
            email="accounts@jayacaterers.lk",
            address="24 Havelock Rd, Colombo 05",
            vat_number="10884422-7000",
            tax_id="TIN-10884422",
            credit_limit=Decimal("75000.00"),
            current_debt=Decimal("28500.00"),
            payment_terms=30,
            loyalty_points=1450,
            loyalty_card_code="CFM-1003",
            price_list_id=pl_wholesale.id,
        )
        c_fathima = Customer(
            name="Fathima Rizwan",
            phone="0774567890",
            email="fathima.r@gmail.com",
            address="6 Marine Drive, Wellawatte",
            credit_limit=Decimal("10000.00"),
            current_debt=Decimal("0.00"),
            payment_terms=14,
            loyalty_points=410,
            loyalty_card_code="CFM-1004",
        )
        c_mahesh = Customer(
            name="Mahesh Bandara",
            phone="0715678901",
            address="31 Nawala Rd, Rajagiriya",
            credit_limit=Decimal("10000.00"),
            current_debt=Decimal("2150.00"),
            payment_terms=7,
            loyalty_points=150,
            loyalty_card_code="CFM-1005",
        )
        c_nethmi = Customer(
            name="Nethmi Silva",
            phone="0706789012",
            address="45 Kotte Rd, Ethul Kotte",
            credit_limit=Decimal("5000.00"),
            current_debt=Decimal("0.00"),
            payment_terms=7,
            loyalty_points=620,
            loyalty_card_code="CFM-1006",
        )
        s.add_all([c_kamala, c_suresh, c_tharindu, c_fathima, c_mahesh, c_nethmi])
        s.flush()

        # Customer Ledger & Payments
        s.add_all(
            [
                CustomerLedgerEntry(
                    customer_id=c_kamala.id,
                    entry_type="SALE",
                    amount=Decimal("6850.00"),
                    balance_after=Decimal("6850.00"),
                    reference_doc="INV-2026-00101",
                    note="Monthly groceries",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=6),
                ),
                CustomerLedgerEntry(
                    customer_id=c_kamala.id,
                    entry_type="PAYMENT",
                    amount=Decimal("-2000.00"),
                    balance_after=Decimal("4850.00"),
                    reference_doc="PAY-001",
                    note="Partial cash settlement",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=2),
                ),
                CustomerPayment(
                    customer_id=c_kamala.id,
                    amount=Decimal("2000.00"),
                    payment_method="Cash",
                    reference="REC-104",
                    note="Partial cash settlement",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=2),
                ),
                CustomerLedgerEntry(
                    customer_id=c_suresh.id,
                    entry_type="SALE",
                    amount=Decimal("12400.00"),
                    balance_after=Decimal("12400.00"),
                    reference_doc="INV-2026-00104",
                    note="Credit invoice",
                    user_id=u_nimal.id,
                    timestamp=now - timedelta(days=4),
                ),
                CustomerLedgerEntry(
                    customer_id=c_tharindu.id,
                    entry_type="SALE",
                    amount=Decimal("38500.00"),
                    balance_after=Decimal("38500.00"),
                    reference_doc="INV-2026-00102",
                    note="Catering bulk order",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=5),
                ),
                CustomerLedgerEntry(
                    customer_id=c_tharindu.id,
                    entry_type="PAYMENT",
                    amount=Decimal("-10000.00"),
                    balance_after=Decimal("28500.00"),
                    reference_doc="PAY-002",
                    note="Bank transfer deposit",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=1),
                ),
                CustomerPayment(
                    customer_id=c_tharindu.id,
                    amount=Decimal("10000.00"),
                    payment_method="Bank Transfer",
                    reference="COM-88412",
                    note="Bank transfer deposit",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=1),
                ),
                CustomerLedgerEntry(
                    customer_id=c_mahesh.id,
                    entry_type="SALE",
                    amount=Decimal("2150.00"),
                    balance_after=Decimal("2150.00"),
                    reference_doc="INV-2026-00109",
                    note="Household supplies",
                    user_id=u_kasuni.id,
                    timestamp=now - timedelta(days=1),
                ),
                LoyaltyLedgerEntry(
                    customer_id=c_kamala.id,
                    entry_type="EARN",
                    points=320,
                    balance_after=320,
                    note="Accumulated loyalty points",
                    timestamp=now - timedelta(days=2),
                ),
                LoyaltyLedgerEntry(
                    customer_id=c_suresh.id,
                    entry_type="EARN",
                    points=890,
                    balance_after=890,
                    note="Accumulated loyalty points",
                    timestamp=now - timedelta(days=4),
                ),
                LoyaltyLedgerEntry(
                    customer_id=c_tharindu.id,
                    entry_type="EARN",
                    points=1450,
                    balance_after=1450,
                    note="Accumulated loyalty points",
                    timestamp=now - timedelta(days=1),
                ),
            ]
        )

        # 15. Open Shift + Cash Movements
        open_shift = Shift(
            user_id=u_admin.id,
            start_time=now.replace(hour=8, minute=15, second=0, microsecond=0),
            starting_cash=Decimal("10000.00"),
            status="OPEN",
            terminal_id="TERM-01",
            notes="Morning opening float verified",
        )
        s.add(open_shift)
        s.flush()
        s.add_all(
            [
                CashMovement(
                    shift_id=open_shift.id,
                    user_id=u_admin.id,
                    type="IN",
                    amount=Decimal("5000.00"),
                    reason="Extra small-change float (Rs.100 & Rs.50 notes)",
                    timestamp=now - timedelta(hours=3),
                ),
                CashMovement(
                    shift_id=open_shift.id,
                    user_id=u_admin.id,
                    type="OUT",
                    amount=Decimal("650.00"),
                    reason="Ice bags for chilled display",
                    timestamp=now - timedelta(hours=2),
                ),
                CashMovement(
                    shift_id=open_shift.id,
                    user_id=u_admin.id,
                    type="DROP",
                    amount=Decimal("15000.00"),
                    reason="Mid-day safe drop",
                    timestamp=now - timedelta(hours=1),
                ),
            ]
        )

        # 16. Sales (past days + today)
        def mk_sale(
            doc_no: str,
            when: datetime,
            user: User,
            cust: Customer | None,
            method: str,
            items: list[tuple[Product, str]],
            tendered: Decimal | None = None,
            shift_id: int | None = None,
        ) -> tuple[Sale, list[SaleItem]]:
            total = Decimal("0.00")
            sale_items = []
            for prod, qty_str in items:
                qty = Decimal(qty_str)
                sub = (prod.price * qty).quantize(Decimal("0.01"))
                total += sub
                sale_items.append((prod, qty, sub))
            vat = (total * Decimal("18") / Decimal("118")).quantize(Decimal("0.01"))
            sscl = (total * Decimal("1.25") / Decimal("100")).quantize(Decimal("0.01"))
            net = (total - vat - sscl).quantize(Decimal("0.01"))
            sale = Sale(
                document_number=doc_no,
                date=when,
                user_id=user.id,
                status="COMPLETED",
                terminal_id="TERM-01",
                customer_id=cust.id if cust else None,
                total_amount=total,
                tax_vat=vat,
                tax_sscl=sscl,
                net_revenue=net,
                vat_rate=Decimal("18.00"),
                sscl_rate=Decimal("2.50"),
                sscl_turnover_pct=Decimal("50.00"),
                vat_registered=True,
                sscl_registered=True,
                taxable_amount=total,
                vat_exempt_amount=Decimal("0.00"),
                sscl_base=(total * Decimal("0.50")).quantize(Decimal("0.01")),
                payment_method=method,
                shift_id=shift_id,
                loyalty_points_earned=int(total // 100) if cust else 0,
            )
            s.add(sale)
            s.flush()
            created_items = []
            for prod, qty, sub in sale_items:
                si = SaleItem(
                    sale_id=sale.id,
                    product_id=prod.id,
                    qty=qty,
                    unit_price=prod.price,
                    original_price=prod.price,
                    subtotal=sub,
                    unit_cost=prod.cost,
                )
                s.add(si)
                s.flush()
                created_items.append(si)
                s.add(
                    StockMovement(
                        product_id=prod.id,
                        user_id=user.id,
                        timestamp=when,
                        qty_change=-qty,
                        balance_after=prod.stock_qty,
                        document_id=sale.id,
                        type="SALE",
                        terminal_id="TERM-01",
                    )
                )
            s.add(
                SalePayment(
                    sale_id=sale.id,
                    payment_method=method,
                    amount=total,
                    tendered_amount=tendered,
                )
            )
            return sale, created_items

        t1 = max(now.replace(hour=9, minute=12), now - timedelta(hours=4))
        t2 = max(now.replace(hour=10, minute=35), now - timedelta(hours=3))
        t3 = max(now.replace(hour=11, minute=48), now - timedelta(hours=2))
        t4 = now - timedelta(minutes=50)
        t5 = now - timedelta(minutes=25)
        t6 = now - timedelta(minutes=10)

        for idx, (months_ago, cust, method, items) in enumerate(
            [
                (150, c_kamala, "Cash", [(p_rice, "12"), (p_anchor, "8"), (p_tea, "10"), (p_oil, "6")]),
                (120, c_tharindu, "Bank Transfer", [(p_rice, "18"), (p_cooker, "2"), (p_tea, "12"), (p_soda, "10")]),
                (90, c_suresh, "Card", [(p_kettle, "3"), (p_cooker, "2"), (p_anchor, "10"), (p_rice, "10")]),
                (60, c_tharindu, "Bank Transfer", [(p_rice, "22"), (p_oil, "14"), (p_tea, "16"), (p_dhal, "15")]),
                (35, c_fathima, "Card", [(p_cooker, "3"), (p_kettle, "2"), (p_bulb, "12"), (p_anchor, "10")]),
                (5, c_nethmi, "LankaQR", [(p_rice, "3"), (p_tea, "2"), (p_soda, "4")]),
                (4, c_mahesh, "Card", [(p_anchor, "2"), (p_oil, "2"), (p_cracker, "5")]),
            ],
            start=90,
        ):
            mk_sale(f"INV-2026-000{idx}", now - timedelta(days=months_ago), u_admin, cust, method, items)

        s_kettle, si_kettle = mk_sale(
            "INV-2026-00108", now - timedelta(days=3), u_admin, c_suresh, "Card", [(p_kettle, "1"), (p_tea, "2")]
        )
        s_cooker, si_cooker = mk_sale(
            "INV-2026-00109",
            now - timedelta(days=2),
            u_nimal,
            c_kamala,
            "Cash",
            [(p_cooker, "1"), (p_rice, "1")],
            tendered=Decimal("15000.00"),
        )
        mk_sale(
            "INV-2026-00110",
            now - timedelta(days=1),
            u_kasuni,
            c_tharindu,
            "Bank Transfer",
            [(p_rice, "10"), (p_oil, "6"), (p_tea, "4")],
        )
        mk_sale(
            "INV-2026-00111",
            now - timedelta(days=1),
            u_ruwan,
            c_fathima,
            "LankaQR",
            [(p_anchor, "2"), (p_soda, "2"), (p_marie, "4")],
        )
        mk_sale(
            "INV-2026-00112",
            t1,
            u_admin,
            c_kamala,
            "Cash",
            [(p_rice, "2"), (p_anchor, "1"), (p_tea, "1")],
            tendered=Decimal("5000.00"),
            shift_id=open_shift.id,
        )
        mk_sale(
            "INV-2026-00113",
            t2,
            u_admin,
            None,
            "Cash",
            [(p_fmilk, "2"), (p_marie, "3"), (p_soap, "4")],
            tendered=Decimal("2000.00"),
            shift_id=open_shift.id,
        )
        mk_sale(
            "INV-2026-00114",
            t3,
            u_kasuni,
            c_fathima,
            "Card",
            [(p_bulb, "3"), (p_oil, "2"), (p_soda, "2")],
            shift_id=open_shift.id,
        )
        mk_sale(
            "INV-2026-00115",
            t4,
            u_nimal,
            c_suresh,
            "LankaQR",
            [(p_cooker, "1"), (p_cracker, "3")],
            shift_id=open_shift.id,
        )
        mk_sale(
            "INV-2026-00116",
            t5,
            u_admin,
            c_mahesh,
            "Credit",
            [(p_rice, "1"), (p_dhal, "2"), (p_sugar, "2")],
            shift_id=open_shift.id,
        )
        s_refund_target, _ = mk_sale(
            "INV-2026-00117",
            t6,
            u_admin,
            c_nethmi,
            "Cash",
            [(p_tea, "2"), (p_anchor, "1"), (p_soda, "3"), (p_marie, "2")],
            tendered=Decimal("5000.00"),
            shift_id=open_shift.id,
        )

        # 17. Proforma Quotes
        prof1 = Proforma(
            document_number="QT-2026-00018",
            date=now - timedelta(days=1),
            user_id=u_admin.id,
            status="DRAFT",
            terminal_id="TERM-01",
            customer_id=c_tharindu.id,
            total_amount=Decimal("24900.00"),
            tax_vat=Decimal("3798.31"),
            tax_sscl=Decimal("311.25"),
            validity_days=14,
            expiry_date=today + timedelta(days=13),
            notes="Event pantry quotation — delivery to Havelock Rd",
        )
        s.add(prof1)
        s.flush()
        s.add_all(
            [
                ProformaItem(
                    proforma_id=prof1.id,
                    product_id=p_rice.id,
                    product_name=p_rice.name_en,
                    quantity=Decimal("10.000"),
                    unit_price=Decimal("1450.00"),
                    line_total=Decimal("14500.00"),
                ),
                ProformaItem(
                    proforma_id=prof1.id,
                    product_id=p_tea.id,
                    product_name=p_tea.name_en,
                    quantity=Decimal("6.000"),
                    unit_price=Decimal("890.00"),
                    line_total=Decimal("5340.00"),
                ),
                ProformaItem(
                    proforma_id=prof1.id,
                    product_id=p_soda.id,
                    product_name=p_soda.name_en,
                    quantity=Decimal("12.000"),
                    unit_price=Decimal("420.00"),
                    line_total=Decimal("5040.00"),
                ),
            ]
        )

        # 18. Purchase Orders, GRNs & Supplier Payments
        po1 = PurchaseOrder(
            document_number="PO-2026-00024",
            date=now - timedelta(days=3),
            user_id=u_admin.id,
            status="OPEN",
            terminal_id="TERM-01",
            supplier_id=sup_agro.id,
            notes="Weekly staple replenishment",
        )
        po2 = PurchaseOrder(
            document_number="PO-2026-00025",
            date=now - timedelta(days=1),
            user_id=u_nimal.id,
            status="PARTIAL",
            terminal_id="TERM-01",
            supplier_id=sup_elec.id,
            notes="Small appliance restock",
        )
        s.add_all([po1, po2])
        s.flush()
        po1_i1 = PurchaseOrderItem(
            purchase_order_id=po1.id,
            product_id=p_dhal.id,
            qty_ordered=Decimal("60.000"),
            qty_received=Decimal("0.000"),
            expected_cost=Decimal("275.00"),
        )
        po1_i2 = PurchaseOrderItem(
            purchase_order_id=po1.id,
            product_id=p_sugar.id,
            qty_ordered=Decimal("80.000"),
            qty_received=Decimal("0.000"),
            expected_cost=Decimal("240.00"),
        )
        po2_i1 = PurchaseOrderItem(
            purchase_order_id=po2.id,
            product_id=p_kettle.id,
            qty_ordered=Decimal("10.000"),
            qty_received=Decimal("6.000"),
            expected_cost=Decimal("5400.00"),
        )
        po2_i2 = PurchaseOrderItem(
            purchase_order_id=po2.id,
            product_id=p_cooker.id,
            qty_ordered=Decimal("8.000"),
            qty_received=Decimal("4.000"),
            expected_cost=Decimal("9800.00"),
        )
        s.add_all([po1_i1, po1_i2, po2_i1, po2_i2])
        s.flush()

        grn1 = Purchase(
            document_number="GRN-2026-00031",
            date=now - timedelta(days=2),
            user_id=u_admin.id,
            status="COMPLETED",
            terminal_id="TERM-01",
            supplier_id=sup_elec.id,
            total_cost=Decimal("71600.00"),
            input_vat=Decimal("10922.03"),
            purchase_order_id=po2.id,
            reference_external="MEL-INV-8821",
        )
        s.add(grn1)
        s.flush()
        s.add_all(
            [
                PurchaseItem(
                    purchase_id=grn1.id,
                    product_id=p_kettle.id,
                    qty_received=Decimal("6.000"),
                    unit_cost=Decimal("5400.00"),
                    purchase_order_item_id=po2_i1.id,
                ),
                PurchaseItem(
                    purchase_id=grn1.id,
                    product_id=p_cooker.id,
                    qty_received=Decimal("4.000"),
                    unit_cost=Decimal("9800.00"),
                    purchase_order_item_id=po2_i2.id,
                ),
                SupplierLedgerEntry(
                    supplier_id=sup_elec.id,
                    entry_type="PURCHASE",
                    amount=Decimal("71600.00"),
                    balance_after=Decimal("171600.00"),
                    reference_id=grn1.id,
                    reference_doc="GRN-2026-00031",
                    note="MEL-INV-8821",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=2),
                ),
                SupplierPayment(
                    supplier_id=sup_elec.id,
                    amount=Decimal("25600.00"),
                    payment_method="Bank Transfer",
                    reference="HNB-99210",
                    note="Partial invoice settlement",
                    user_id=u_admin.id,
                    payment_date=today - timedelta(days=1),
                    timestamp=now - timedelta(days=1),
                ),
                SupplierLedgerEntry(
                    supplier_id=sup_elec.id,
                    entry_type="PAYMENT",
                    amount=Decimal("-25600.00"),
                    balance_after=Decimal("146000.00"),
                    reference_doc="HNB-99210",
                    note="Partial invoice settlement",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=1),
                ),
                SupplierLedgerEntry(
                    supplier_id=sup_agro.id,
                    entry_type="PURCHASE",
                    amount=Decimal("84500.00"),
                    balance_after=Decimal("84500.00"),
                    reference_doc="GRN-2026-00028",
                    note="Dry goods batch",
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=5),
                ),
                SupplierLedgerEntry(
                    supplier_id=sup_dairy.id,
                    entry_type="PURCHASE",
                    amount=Decimal("32800.00"),
                    balance_after=Decimal("32800.00"),
                    reference_doc="GRN-2026-00029",
                    note="Chilled dairy",
                    user_id=u_nimal.id,
                    timestamp=now - timedelta(days=4),
                ),
                SupplierLedgerEntry(
                    supplier_id=sup_house.id,
                    entry_type="PURCHASE",
                    amount=Decimal("19250.00"),
                    balance_after=Decimal("19250.00"),
                    reference_doc="GRN-2026-00030",
                    note="Soaps & care",
                    user_id=u_nimal.id,
                    timestamp=now - timedelta(days=3),
                ),
            ]
        )

        # 19. Stock Count
        sc = StockCount(
            document_number="SC-2026-00005",
            date=now - timedelta(days=1),
            user_id=u_admin.id,
            status="COMPLETED",
            terminal_id="TERM-01",
            note="Weekly grocery aisle cycle count",
            total_variance_value=Decimal("-620.00"),
        )
        s.add(sc)
        s.flush()
        s.add_all(
            [
                StockCountItem(
                    stock_count_id=sc.id,
                    product_id=p_rice.id,
                    expected_qty=Decimal("48.000"),
                    counted_qty=Decimal("48.000"),
                    variance_qty=Decimal("0.000"),
                    variance_value=Decimal("0.00"),
                ),
                StockCountItem(
                    stock_count_id=sc.id,
                    product_id=p_dhal.id,
                    expected_qty=Decimal("8.000"),
                    counted_qty=Decimal("6.000"),
                    variance_qty=Decimal("-2.000"),
                    variance_value=Decimal("-550.00"),
                ),
                StockCountItem(
                    stock_count_id=sc.id,
                    product_id=p_sugar.id,
                    expected_qty=Decimal("8.000"),
                    counted_qty=Decimal("8.000"),
                    variance_qty=Decimal("0.000"),
                    variance_value=Decimal("0.00"),
                ),
                StockCountItem(
                    stock_count_id=sc.id,
                    product_id=p_tea.id,
                    expected_qty=Decimal("42.000"),
                    counted_qty=Decimal("42.000"),
                    variance_qty=Decimal("0.000"),
                    variance_value=Decimal("0.00"),
                ),
            ]
        )

        # 20. Stock Adjustment Movements
        s.add_all(
            [
                StockMovement(
                    product_id=p_fmilk.id,
                    user_id=u_admin.id,
                    timestamp=now - timedelta(days=1),
                    qty_change=Decimal("-2.000"),
                    balance_after=Decimal("18.000"),
                    type="ADJUSTMENT",
                    terminal_id="TERM-01",
                ),
                StockMovement(
                    product_id=p_dhal.id,
                    user_id=u_nimal.id,
                    timestamp=now - timedelta(days=1),
                    qty_change=Decimal("-2.000"),
                    balance_after=Decimal("6.000"),
                    type="ADJUSTMENT",
                    terminal_id="TERM-01",
                ),
                StockMovement(
                    product_id=p_anchor.id,
                    user_id=u_admin.id,
                    timestamp=now - timedelta(hours=3),
                    qty_change=Decimal("20.000"),
                    balance_after=Decimal("38.000"),
                    type="PURCHASE",
                    terminal_id="TERM-01",
                ),
            ]
        )

        # 21. Warranties & Claims
        w1 = Warranty(
            code="WRN-2026-00041",
            unit_index=1,
            sale_id=s_kettle.id,
            sale_item_id=si_kettle[0].id,
            product_id=p_kettle.id,
            customer_id=c_suresh.id,
            policy_id=wp_mfg_2y.id,
            customer_name_snapshot=c_suresh.name,
            customer_phone_snapshot=c_suresh.phone,
            serial_number="SN-SGR-88412",
            warranty_type="MANUFACTURER",
            duration=2,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name="Singer Service Center",
            terms_text=wp_mfg_2y.terms_text,
            exclusions_text=wp_mfg_2y.exclusions_text,
            start_date=today - timedelta(days=3),
            end_date=today + timedelta(days=727),
            status="ACTIVE",
            terminal_id="TERM-01",
        )
        w2 = Warranty(
            code="WRN-2026-00042",
            unit_index=1,
            sale_id=s_cooker.id,
            sale_item_id=si_cooker[0].id,
            product_id=p_cooker.id,
            customer_id=c_kamala.id,
            policy_id=wp_mfg_2y.id,
            customer_name_snapshot=c_kamala.name,
            customer_phone_snapshot=c_kamala.phone,
            serial_number="SN-ABN-55209",
            warranty_type="MANUFACTURER",
            duration=2,
            duration_unit="YEARS",
            remedy="REPAIR_OR_REPLACE",
            provider_name="Abans Service Center",
            terms_text=wp_mfg_2y.terms_text,
            exclusions_text=wp_mfg_2y.exclusions_text,
            start_date=today - timedelta(days=2),
            end_date=today + timedelta(days=728),
            status="ACTIVE",
            terminal_id="TERM-01",
        )
        s.add_all([w1, w2])
        s.flush()

        cl1 = WarrantyClaim(
            document_number="WC-2026-00009",
            date=now - timedelta(days=2),
            user_id=u_admin.id,
            status="COMPLETED",
            terminal_id="TERM-01",
            warranty_id=w1.id,
            product_id=p_kettle.id,
            customer_id=c_suresh.id,
            customer_name_snapshot=c_suresh.name,
            customer_phone_snapshot=c_suresh.phone,
            item_serial="SN-SGR-88412",
            claim_status="SUPPLIER_DISPATCHED",
            intake_date=now - timedelta(days=2),
            expected_ready_date=today + timedelta(days=5),
            defect_description="Auto shut-off switch fails to trigger when water boils.",
            item_condition="Clean exterior, minor base scratches",
            accessories_received="Kettle base, warranty card, receipt copy",
            is_covered=True,
            supplier_id=sup_elec.id,
            supplier_rma_ref="RMA-MEL-2041",
            sent_to_supplier_at=now - timedelta(days=1),
        )
        cl2 = WarrantyClaim(
            document_number="WC-2026-00010",
            date=now - timedelta(hours=5),
            user_id=u_nimal.id,
            status="COMPLETED",
            terminal_id="TERM-01",
            warranty_id=w2.id,
            product_id=p_cooker.id,
            customer_id=c_kamala.id,
            customer_name_snapshot=c_kamala.name,
            customer_phone_snapshot=c_kamala.phone,
            item_serial="SN-ABN-55209",
            claim_status="IN_INSPECTION",
            intake_date=now - timedelta(hours=5),
            expected_ready_date=today + timedelta(days=3),
            defect_description="Keep-warm indicator flickers intermittently.",
            item_condition="Good condition, original inner pot included",
            accessories_received="Power cord, inner pot, steamer tray",
            is_covered=True,
        )
        s.add_all([cl1, cl2])
        s.flush()
        s.add_all(
            [
                WarrantyClaimEvent(
                    claim_id=cl1.id,
                    from_status=None,
                    to_status="INTAKE",
                    user_id=u_admin.id,
                    event_time=now - timedelta(days=2),
                    notes="Claim logged at counter",
                ),
                WarrantyClaimEvent(
                    claim_id=cl1.id,
                    from_status="INTAKE",
                    to_status="SUPPLIER_DISPATCHED",
                    user_id=u_admin.id,
                    event_time=now - timedelta(days=1),
                    notes="Sent via Metro courier, ref RMA-MEL-2041",
                ),
                WarrantyClaimEvent(
                    claim_id=cl2.id,
                    from_status=None,
                    to_status="INTAKE",
                    user_id=u_nimal.id,
                    event_time=now - timedelta(hours=5),
                    notes="Received for bench check",
                ),
                WarrantyClaimEvent(
                    claim_id=cl2.id,
                    from_status="INTAKE",
                    to_status="IN_INSPECTION",
                    user_id=u_nimal.id,
                    event_time=now - timedelta(hours=3),
                    notes="Testing thermostat continuity",
                ),
            ]
        )

        # 22. Audit Log
        s.add_all(
            [
                AuditLog(
                    user_id=u_admin.id,
                    action="LOGIN_SUCCESS",
                    event_type="AUTH",
                    terminal_id="TERM-01",
                    details="Admin signed in on TERM-01",
                    timestamp=now - timedelta(hours=4),
                ),
                AuditLog(
                    user_id=u_admin.id,
                    action="SHIFT_OPEN",
                    event_type="SHIFT",
                    terminal_id="TERM-01",
                    details="Opening float Rs. 10,000.00",
                    timestamp=now - timedelta(hours=4),
                ),
                AuditLog(
                    user_id=u_admin.id,
                    action="SETTINGS_UPDATE",
                    event_type="SETTINGS",
                    terminal_id="TERM-01",
                    details="Updated VAT/SSCL tax profile",
                    timestamp=now - timedelta(hours=3),
                ),
                AuditLog(
                    user_id=u_nimal.id,
                    action="STOCK_ADJUST",
                    event_type="INVENTORY",
                    terminal_id="TERM-01",
                    details="Expired batch write-off: Highland Fresh Milk 1L (-2)",
                    timestamp=now - timedelta(hours=2),
                ),
                AuditLog(
                    user_id=u_admin.id,
                    action="PAYMENT_RECEIVED",
                    event_type="PAYMENT",
                    terminal_id="TERM-01",
                    details="Customer payment Rs. 10,000.00 from Tharindu Jayawardena",
                    timestamp=now - timedelta(hours=1),
                ),
            ]
        )

        s.commit()
        ctx["admin_id"] = u_admin.id
        ctx["shift_id"] = open_shift.id
        ctx["customer_debt_id"] = c_tharindu.id
        ctx["customer_pos_id"] = c_kamala.id
        ctx["refund_sale_id"] = s_refund_target.id
        ctx["kettle_id"] = p_kettle.id
        ctx["tea_id"] = p_tea.id
        ctx["rice_id"] = p_rice.id
        ctx["anchor_id"] = p_anchor.id
        ctx["soda_id"] = p_soda.id
        ctx["warranty_query"] = "SN-SGR-88412"

    return ctx


def load_detached(db, model, pk: int):
    """Fetch a single row by primary key and detach it from the session."""
    with db.get_session() as s:
        obj = s.get(model, pk)
        if obj is not None:
            s.expunge(obj)
        return obj


def capture_all(out_dir: Path, lang: str) -> None:
    """Seed the isolated demo DB and capture all 46 user guide screenshots."""
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QApplication, QMessageBox
    from sqlalchemy.orm import joinedload

    from cbpos.core.database import Database
    from cbpos.core.models import Customer, Product, Promotion, Sale, SaleItem, User
    from cbpos.core.reports import register_all_reports
    from cbpos.core.services.auth_service import AuthService
    from cbpos.core.services.export_service import ExportService
    from cbpos.core.services.import_service import ImportService
    from cbpos.core.services.theme_service import ThemeService
    from cbpos.i18n import set_language
    from cbpos.infrastructure.resource_loader import ResourceLoader
    from cbpos.ui.dialogs.about_dialog import AboutDialog
    from cbpos.ui.dialogs.category_manager import CategoryManagerDialog
    from cbpos.ui.dialogs.csv_import_dialog import CsvImportDialog
    from cbpos.ui.dialogs.email_report_dialog import EmailReportDialog
    from cbpos.ui.dialogs.expiring_batches_dialog import ExpiringBatchesDialog
    from cbpos.ui.dialogs.label_print_dialog import LabelPrintDialog
    from cbpos.ui.dialogs.payment_dialog import PaymentDialog
    from cbpos.ui.dialogs.price_board_dialog import PriceBoardDialog
    from cbpos.ui.dialogs.product_editor import ProductEditor
    from cbpos.ui.dialogs.promotion_dialog import PromotionDialog
    from cbpos.ui.dialogs.receive_payment_dialog import ReceivePaymentDialog
    from cbpos.ui.dialogs.refund_dialog import RefundDialog
    from cbpos.ui.dialogs.sale_history_dialog import SaleHistoryDialog
    from cbpos.ui.dialogs.setup_wizard import SetupWizard
    from cbpos.ui.dialogs.shift_closing_dialog import ShiftClosingDialog
    from cbpos.ui.dialogs.shift_management_dialog import ShiftManagementDialog
    from cbpos.ui.dialogs.unit_manager import UnitManagerDialog
    from cbpos.ui.dialogs.warranty_lookup_dialog import WarrantyLookupDialog
    from cbpos.ui.views.login_view import LoginView
    from cbpos.ui.views.management_view import ManagementView
    from cbpos.ui.views.sales_view import SalesView
    from cbpos.ui.views.settings_view import SettingsView
    from cbpos.ui.views.warranty_claims_board_view import WarrantyClaimsBoardDialog
    from cbpos.ui.widgets.date_range_picker import PRESET_LAST_7_DAYS, DateRangePicker
    from cbpos.ui.workers import wait_for_background_jobs

    db = Database()
    ctx = seed_database(db)
    register_all_reports()

    app = QApplication.instance() or QApplication(sys.argv)
    primary_font = ResourceLoader.load_fonts()
    font = QFont(primary_font, 10)
    font.setFamilies(ResourceLoader.get_font_families())
    app.setFont(font)
    ThemeService.set_stylesheet_handler(app.setStyleSheet)
    ThemeService.apply_theme("Dark")
    set_language(lang)

    with db.get_session() as s:
        admin_user = s.get(User, ctx["admin_id"])
        _ = [p.code for p in admin_user.role.permissions]
        s.expunge(admin_user)
    AuthService._current_user = admin_user

    cust_pos = load_detached(db, Customer, ctx["customer_pos_id"])
    kettle = load_detached(db, Product, ctx["kettle_id"])
    tea = load_detached(db, Product, ctx["tea_id"])
    rice = load_detached(db, Product, ctx["rice_id"])
    anchor = load_detached(db, Product, ctx["anchor_id"])
    soda = load_detached(db, Product, ctx["soda_id"])

    with db.get_session() as s:
        refund_sale = (
            s.query(Sale)
            .options(
                joinedload(Sale.items).joinedload(SaleItem.product),
                joinedload(Sale.payments),
                joinedload(Sale.customer),
            )
            .filter(Sale.id == ctx["refund_sale_id"])
            .first()
        )
        s.expunge_all()

    with db.get_session() as s:
        promo_obj = s.query(Promotion).first()
        s.expunge(promo_obj)

    def _silent_info(*args, **kwargs):
        print(f"  [info-popup suppressed] {args[1:3]}", flush=True)
        return QMessageBox.StandardButton.Ok

    def _silent_warn(*args, **kwargs):
        print(f"  [warn-popup suppressed] {args[1:3]}", flush=True)
        return QMessageBox.StandardButton.Ok

    QMessageBox.information = staticmethod(_silent_info)
    QMessageBox.warning = staticmethod(_silent_warn)
    QMessageBox.critical = staticmethod(_silent_warn)

    # ── 01 Login ─────────────────────────────────────────────────────────────
    login = LoginView()
    login.resize(*VIEWPORT)
    login.show()
    save_widget(login, "01_login.png", out_dir, app, 120)
    cleanup_widget(login, app)

    # ── 02 Setup Wizard ──────────────────────────────────────────────────────
    wiz = SetupWizard(ask_admin_pin=True)
    wiz.resize(780, 620)
    wiz.show()
    save_widget(wiz, "02_setup_wizard.png", out_dir, app, 100)
    cleanup_widget(wiz, app)

    # ── 04 POS Checkout ──────────────────────────────────────────────────────
    sv = SalesView()
    sv.printer_notice.hide()
    sv.resize(*VIEWPORT)
    sv.show()
    pump(app, 100)
    sv.cart_service.clear()
    sv.cart_service.add_item(rice, Decimal("2.000"))
    sv.cart_service.add_item(tea, Decimal("1.000"))
    sv.cart_service.add_item(anchor, Decimal("1.000"))
    sv.cart_service.add_item(soda, Decimal("3.000"))
    sv.set_customer(cust_pos)
    sv.update_cart_display()
    cart_total = sv.cart_service.get_totals()["final_total"]
    save_widget(sv, "04_pos_checkout.png", out_dir, app, 120)

    # ── 05 Payment Dialog ────────────────────────────────────────────────────
    pay_dlg = PaymentDialog(total_amount=cart_total, parent=sv, customer=cust_pos)
    pay_dlg.resize(920, 640)
    pay_dlg.show()
    save_widget(pay_dlg, "05_pos_payment.png", out_dir, app, 100)
    cleanup_widget(pay_dlg, app)
    cleanup_widget(sv, app)

    # ── 06 Shift Management ──────────────────────────────────────────────────
    sm_dlg = ShiftManagementDialog(shift_id=ctx["shift_id"], user_id=admin_user.id)
    sm_dlg.resize(820, 580)
    sm_dlg.show()
    save_widget(sm_dlg, "06_pos_shift_mgmt.png", out_dir, app, 120)
    cleanup_widget(sm_dlg, app)

    # ── 07 Shift Closing ─────────────────────────────────────────────────────
    sc_dlg = ShiftClosingDialog(shift_id=ctx["shift_id"])
    sc_dlg.resize(620, 600)
    sc_dlg.show()
    save_widget(sc_dlg, "07_pos_shift_close.png", out_dir, app, 120)
    cleanup_widget(sc_dlg, app)

    # ── 08 Refund Dialog ─────────────────────────────────────────────────────
    ref_dlg = RefundDialog(sale=refund_sale)
    ref_dlg.resize(1200, 680)
    ref_dlg.show()
    save_widget(ref_dlg, "08_pos_refund.png", out_dir, app, 120)
    cleanup_widget(ref_dlg, app)

    # ── 09 Sale History Dialog ───────────────────────────────────────────────
    sh_dlg = SaleHistoryDialog()
    sh_dlg.resize(1120, 680)
    sh_dlg.show()
    save_widget(sh_dlg, "09_pos_sale_history.png", out_dir, app, 180)
    cleanup_widget(sh_dlg, app)

    # ── ManagementView (expanded 250px sidebar, 1440x900) ────────────────────
    mv = ManagementView()
    mv.set_user(admin_user)
    ensure_expanded_sidebar(mv)
    mv.resize(*VIEWPORT)
    mv.show()
    pump(app, 120)

    # 03 Dashboard
    mv.switch_tab(0)
    ensure_expanded_sidebar(mv)
    pump(app, 250, 5000)
    mv.dashboard_view._on_expiring_batches_tile_ready({"expiring_30": 4, "expired": 1})
    mv.dashboard_view._on_warranty_tile_ready({"open_claims": 2, "overdue_claims": 0})
    save_widget(mv, "03_dashboard.png", out_dir, app, 200)

    # 10 Inventory
    mv.switch_tab(1)
    ensure_expanded_sidebar(mv)
    pump(app, 200, 4000)
    save_widget(mv, "10_inventory.png", out_dir, app, 150)

    # 11 Product Editor (General) & 12 (Warranty)
    pe = ProductEditor(product=kettle)
    pe.resize(840, 720)
    pe.tabs.setCurrentIndex(0)
    pe.show()
    save_widget(pe, "11_product_editor_general.png", out_dir, app, 120)
    if hasattr(pe, "tab_warranty"):
        pe.tabs.setCurrentWidget(pe.tab_warranty)
    else:
        for i in range(pe.tabs.count()):
            if "warranty" in pe.tabs.tabText(i).lower():
                pe.tabs.setCurrentIndex(i)
                break
    save_widget(pe, "12_product_editor_warranty.png", out_dir, app, 120)
    cleanup_widget(pe, app)

    # 13 Category Manager
    cm = CategoryManagerDialog()
    cm.resize(860, 580)
    cm.show()
    save_widget(cm, "13_category_manager.png", out_dir, app, 100)
    cleanup_widget(cm, app)

    # 14 Unit Manager
    um = UnitManagerDialog()
    um.resize(780, 540)
    um.show()
    save_widget(um, "14_unit_manager.png", out_dir, app, 100)
    cleanup_widget(um, app)

    # 15 CSV Import Dialog
    csv_dlg = CsvImportDialog(import_service=ImportService(), acting_user_id=admin_user.id)
    csv_dlg.resize(880, 660)
    csv_dlg.show()
    save_widget(csv_dlg, "15_csv_import.png", out_dir, app, 100)
    cleanup_widget(csv_dlg, app)

    # 16 Label Print Dialog
    lp_dlg = LabelPrintDialog(preselected_product_ids=[tea.id, rice.id, anchor.id])
    lp_dlg.resize(1020, 660)
    lp_dlg.show()
    save_widget(lp_dlg, "16_label_print.png", out_dir, app, 180)
    cleanup_widget(lp_dlg, app)

    # 17 Stock Control, 18 Stock Take, 19 Reorder
    mv.switch_tab(9)
    ensure_expanded_sidebar(mv)
    scv = mv.stock_control_view
    scv.tabs.setCurrentIndex(0)
    scv.reorder_view.load_reorder_items()
    pump(app, 180, 4000)
    save_widget(mv, "19_reorder.png", out_dir, app, 150)

    scv.tabs.setCurrentIndex(1)
    scv.stock_take_view.load_products()
    pump(app, 180, 4000)
    save_widget(mv, "18_stock_take.png", out_dir, app, 150)

    scv.tabs.setCurrentIndex(2)
    pump(app, 180, 4000)
    save_widget(mv, "17_stock_control.png", out_dir, app, 150)

    # 20 Expiring Batches Dialog
    eb_dlg = ExpiringBatchesDialog(initial_tab="30")
    eb_dlg.resize(1120, 580)
    eb_dlg.show()
    save_widget(eb_dlg, "20_expiring_batches.png", out_dir, app, 120)
    cleanup_widget(eb_dlg, app)

    # 21-24 Purchasing
    mv.switch_tab(2)
    ensure_expanded_sidebar(mv)
    pv = mv.purchase_view
    pv.tabs.setCurrentIndex(0)
    pump(app, 180, 4000)
    save_widget(mv, "21_purchasing_suppliers.png", out_dir, app, 150)

    pv.tabs.setCurrentIndex(1)
    pump(app, 180, 4000)
    save_widget(mv, "22_purchasing_orders.png", out_dir, app, 150)

    pv.tabs.setCurrentIndex(2)
    pv._add_grn_row(rice, Decimal("5.000"), Decimal("1240.00"))
    pv._add_grn_row(tea, Decimal("2.000"), Decimal("710.00"))
    pump(app, 180, 4000)
    save_widget(mv, "23_purchasing_grn.png", out_dir, app, 150)

    pv.tabs.setCurrentIndex(3)
    pump(app, 180, 4000)
    save_widget(mv, "24_purchasing_payables.png", out_dir, app, 150)

    # 25 Customers & Credit Book
    mv.switch_tab(3)
    ensure_expanded_sidebar(mv)
    mv.credit_book_view.load_customers()
    pump(app, 180, 4000)
    save_widget(mv, "25_customers_credit.png", out_dir, app, 150)

    # 26 Receive Payment Dialog
    rp_dlg = ReceivePaymentDialog(customer_id=ctx["customer_debt_id"], authorized_user=admin_user)
    rp_dlg.resize(620, 560)
    rp_dlg.show()
    save_widget(rp_dlg, "26_receive_payment.png", out_dir, app, 120)
    cleanup_widget(rp_dlg, app)

    # 27 Price Lists
    mv.switch_tab(7)
    ensure_expanded_sidebar(mv)
    pump(app, 180, 4000)
    save_widget(mv, "27_pricelists.png", out_dir, app, 150)

    # 28 Price Board Dialog
    pb_dlg = PriceBoardDialog(acting_user_id=admin_user.id)
    pb_dlg.resize(960, 620)
    pb_dlg.show()
    save_widget(pb_dlg, "28_price_board.png", out_dir, app, 120)
    cleanup_widget(pb_dlg, app)

    # 29 Promotions
    mv.switch_tab(8)
    ensure_expanded_sidebar(mv)
    mv.promotion_view.load_promotions()
    pump(app, 180, 4000)
    save_widget(mv, "29_promotions.png", out_dir, app, 150)

    # 30 Promotion Dialog
    promo_dlg = PromotionDialog(promotion=promo_obj)
    promo_dlg.resize(680, 620)
    promo_dlg.show()
    save_widget(promo_dlg, "30_promotion_dialog.png", out_dir, app, 100)
    cleanup_widget(promo_dlg, app)

    # 31 Warranty Policies
    mv.switch_tab(10)
    ensure_expanded_sidebar(mv)
    mv.warranty_view.load_data()
    pump(app, 180, 4000)
    save_widget(mv, "31_warranty_policies.png", out_dir, app, 150)

    # 32 Warranty Claims Board
    wc_dlg = WarrantyClaimsBoardDialog()
    wc_dlg.resize(*VIEWPORT)
    wc_dlg.show()
    pump(app, 180, 4000)
    save_widget(wc_dlg, "32_warranty_claims.png", out_dir, app, 150)
    cleanup_widget(wc_dlg, app)

    # 33 Warranty Lookup Dialog
    wl_dlg = WarrantyLookupDialog(initial_query=ctx["warranty_query"])
    wl_dlg.resize(980, 620)
    wl_dlg.show()
    pump(app, 180, 4000)
    wl_dlg._do_search()
    save_widget(wl_dlg, "33_warranty_lookup.png", out_dir, app, 120)
    cleanup_widget(wl_dlg, app)

    # 34 Documents
    mv.switch_tab(5)
    ensure_expanded_sidebar(mv)
    mv.document_view.load_documents()
    pump(app, 180, 4000)
    save_widget(mv, "34_documents.png", out_dir, app, 150)

    # 35 Reports Hub & 36 Reports Detail
    mv.switch_tab(4)
    ensure_expanded_sidebar(mv)
    rv = mv.reports_view
    pump(app, 180, 4000)
    save_widget(mv, "35_reports_hub.png", out_dir, app, 150)

    rv._on_nav_clicked("daily_sales_summary")
    pump(app, 200, 5000)
    for picker in rv.filter_widget.findChildren(DateRangePicker):
        picker.set_preset(PRESET_LAST_7_DAYS)
    rv.run_report()
    pump(app, 300, 6000)
    save_widget(mv, "36_reports_detail.png", out_dir, app, 200)

    # 37 Email Report Dialog
    exp_ctx = rv._build_export_context()
    em_dlg = EmailReportDialog(exp_ctx, ExportService())
    em_dlg.resize(680, 560)
    em_dlg.show()
    save_widget(em_dlg, "37_email_report.png", out_dir, app, 120)
    cleanup_widget(em_dlg, app)

    # 38 Users & Roles
    mv.switch_tab(6)
    ensure_expanded_sidebar(mv)
    pump(app, 180, 4000)
    save_widget(mv, "38_users_roles.png", out_dir, app, 150)

    cleanup_widget(mv, app)

    # ── SettingsView (expanded 250px sidebar, 1440x900) ──────────────────────
    stv = SettingsView()
    stv.set_user(admin_user)
    stv.load_settings()
    ensure_expanded_sidebar(stv)
    stv.resize(*VIEWPORT)
    stv.show()
    pump(app, 150)

    stv.switch_page(1)
    ensure_expanded_sidebar(stv)
    save_widget(stv, "39_settings_shop_tax.png", out_dir, app, 150)

    stv.switch_page(4)
    ensure_expanded_sidebar(stv)
    stv.pages[4]._refresh_preview()
    save_widget(stv, "40_settings_receipt.png", out_dir, app, 200)

    stv.switch_page(3)
    ensure_expanded_sidebar(stv)
    save_widget(stv, "41_settings_hardware.png", out_dir, app, 150)

    stv.switch_page(6)
    ensure_expanded_sidebar(stv)
    save_widget(stv, "42_settings_network.png", out_dir, app, 150)

    stv.switch_page(8)
    ensure_expanded_sidebar(stv)
    pump(app, 200, 4000)
    save_widget(stv, "43_settings_data_safety.png", out_dir, app, 150)

    stv.switch_page(10)
    ensure_expanded_sidebar(stv)
    pump(app, 200, 4000)
    save_widget(stv, "44_settings_features.png", out_dir, app, 150)

    stv.switch_page(9)
    ensure_expanded_sidebar(stv)
    pump(app, 200, 4000)
    save_widget(stv, "45_settings_admin_tools.png", out_dir, app, 150)

    cleanup_widget(stv, app)

    # ── 46 About Dialog ──────────────────────────────────────────────────────
    ab_dlg = AboutDialog()
    ab_dlg.resize(620, 520)
    ab_dlg.show()
    save_widget(ab_dlg, "46_about_dialog.png", out_dir, app, 120)
    cleanup_widget(ab_dlg, app)

    wait_for_background_jobs(5000)
    print(f"\nALL 46 SCREENSHOTS CAPTURED ({lang}) -> {out_dir}", flush=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Capture CB POS v1.5.0 User Guide screenshots.")
    parser.add_argument(
        "--lang",
        choices=("en", "si", "ta"),
        default="en",
        help="UI language to capture (default: en).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output screenshot directory (default: docs/user_guide/_build/screenshots/<lang>).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = args.out
    if out_dir is None:
        out_dir = REPO_ROOT / "docs" / "user_guide" / "_build" / "screenshots" / args.lang
    elif not out_dir.is_absolute():
        out_dir = (REPO_ROOT / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=f"cbpos_user_guide_{args.lang}_") as tmp_dir:
        _configure_isolated_env(Path(tmp_dir), args.lang)
        capture_all(out_dir=out_dir, lang=args.lang)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
