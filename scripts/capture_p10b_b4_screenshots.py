"""Capture UI screenshots for Phase 10B.4 (#926) & 10B.3 (#937) UI Gate.

Resolutions:
- 1366x768 for main views (DashboardView, PurchaseView)
- Native/minimum usable sizes for modal dialogs (BatchPickerModal, ExpiringBatchesDialog,
  ProductEditor, StockAdjustmentDialog)
Themes: dark, light
Languages: en, si, ta
"""

import os
import sys
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))


def capture_all() -> None:
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_uri = f"sqlite:///{Path(tmp_dir) / 'p10b_b4_screenshots.db'}"

        from PyQt6.QtGui import QFont
        from PyQt6.QtWidgets import QApplication

        from cbpos.config import Config
        from cbpos.core.database import Base, Database
        from cbpos.core.database import Config as DBConfig
        from cbpos.core.models import Product, ProductBatch, Role, Supplier, Unit, User
        from cbpos.core.services.auth_service import AuthService

        Config.DB_URI = db_uri
        DBConfig.DB_URI = db_uri
        db = Database()
        Base.metadata.create_all(db.engine)
        from cbpos.core.services.theme_service import ThemeService
        from cbpos.i18n import set_language
        from cbpos.infrastructure.resource_loader import ResourceLoader
        from cbpos.ui.dialogs.batch_picker import BatchPickerModal
        from cbpos.ui.dialogs.expiring_batches_dialog import ExpiringBatchesDialog
        from cbpos.ui.dialogs.product_editor import ProductEditor
        from cbpos.ui.dialogs.stock_adjustment_dialog import StockAdjustmentDialog
        from cbpos.ui.views.dashboard_view import DashboardView
        from cbpos.ui.views.purchase_view import PurchaseView

        app = QApplication.instance() or QApplication(sys.argv)
        primary_font = ResourceLoader.load_fonts()
        font = QFont(primary_font, 10)
        font.setFamilies(ResourceLoader.get_font_families())
        app.setFont(font)
        ThemeService.set_stylesheet_handler(lambda css: app.setStyleSheet(css))

        with db.get_session() as s:
            role = Role(name="ScreenshotAdmin", access_level=9)
            s.add(role)
            s.flush()
            user = User(username="screenshot_admin", pin_hash="hash", role_id=role.id)
            supplier = Supplier(company_name="Lanka Pharma Distributors", current_payable=Decimal("0.00"))
            pcs = Unit(name="Tablet", abbreviation="tab", decimal_places=0)
            box = Unit(name="Box", abbreviation="box", decimal_places=0)
            s.add_all([user, supplier, pcs, box])
            s.flush()

            prod = Product(
                barcode="MED-AMOX-500",
                name_en="Amoxicillin 500mg",
                name_si="ඇමොක්සිසිලින් 500mg",
                name_ta="அமோக்ஸிசிலின் 500mg",
                price=Decimal("45.00"),
                cost=Decimal("28.00"),
                stock_qty=Decimal("120.000"),
                unit_id=pcs.id,
                purchase_unit_id=box.id,
                purchase_factor=Decimal("10.000"),
                tracks_batches=True,
                is_active=True,
            )
            s.add(prod)
            s.flush()

            today = date.today()
            batches = [
                ProductBatch(
                    product_id=prod.id,
                    batch_no="AMX-EXP-01",
                    expiry_date=today - timedelta(days=5),
                    mrp=Decimal("40.00"),
                    cost=Decimal("25.00"),
                    qty_on_hand=Decimal("10.000"),
                    is_active=True,
                ),
                ProductBatch(
                    product_id=prod.id,
                    batch_no="AMX-SOON-02",
                    expiry_date=today + timedelta(days=12),
                    mrp=Decimal("45.00"),
                    cost=Decimal("28.00"),
                    qty_on_hand=Decimal("40.000"),
                    is_active=True,
                ),
                ProductBatch(
                    product_id=prod.id,
                    batch_no="AMX-NEW-03",
                    expiry_date=today + timedelta(days=180),
                    mrp=Decimal("52.00"),
                    cost=Decimal("32.00"),
                    qty_on_hand=Decimal("70.000"),
                    is_active=True,
                ),
            ]
            s.add_all(batches)
            s.commit()
            prod_id = prod.id
            user_id = user.id

        with db.get_session() as s:
            prod_obj = s.get(Product, prod_id)
            user_obj = s.get(User, user_id)
            s.expunge(prod_obj)
            s.expunge(user_obj)

        AuthService._current_user = user_obj

        out_dir = project_root / "docs" / "remediation" / "screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)

        themes = ["dark", "light"]
        langs = ["en", "si", "ta"]

        with (
            patch("cbpos.core.services.feature_flags.feature_visible", return_value=True),
            patch("cbpos.ui.views.purchase_view.feature_visible", return_value=True),
        ):
            for theme in themes:
                ThemeService.apply_theme(theme.capitalize())
                stylesheet = ThemeService.render_stylesheet(theme)
                app.setStyleSheet(stylesheet)

                for lang in langs:
                    set_language(lang)

                    # 1. BatchPickerModal
                    dlg_picker = BatchPickerModal(prod_obj, allow_expired=True)
                    dlg_picker.resize(840, 440)
                    dlg_picker.show()
                    app.processEvents()
                    dlg_picker.grab().save(str(out_dir / f"p10b_b4_batch_picker_{theme}_{lang}.png"))
                    dlg_picker.close()
                    dlg_picker.deleteLater()

                    # 2. ExpiringBatchesDialog
                    dlg_exp = ExpiringBatchesDialog(initial_tab="30")
                    dlg_exp.resize(1120, 560)
                    dlg_exp.show()
                    app.processEvents()
                    dlg_exp.grab().save(str(out_dir / f"p10b_b4_expiring_batches_{theme}_{lang}.png"))
                    dlg_exp.close()
                    dlg_exp.deleteLater()

                    # 3. ProductEditor (Inventory tab: Batch tracking toggle + unit conversion)
                    dlg_prod = ProductEditor(product=prod_obj)
                    dlg_prod.tabs.setCurrentIndex(1)
                    dlg_prod.resize(780, 680)
                    dlg_prod.show()
                    app.processEvents()
                    dlg_prod.grab().save(str(out_dir / f"p10b_b4_product_editor_{theme}_{lang}.png"))
                    dlg_prod.close()
                    dlg_prod.deleteLater()

                    # 4. StockAdjustmentDialog (Batch selector)
                    dlg_adj = StockAdjustmentDialog(prod_obj, default_reason="EXPIRED")
                    dlg_adj.resize(520, 440)
                    dlg_adj.show()
                    app.processEvents()
                    dlg_adj.grab().save(str(out_dir / f"p10b_b4_stock_adjust_{theme}_{lang}.png"))
                    dlg_adj.close()
                    dlg_adj.deleteLater()

                    # 5. DashboardView (Expiring batches tile at 1366x768)
                    dash = DashboardView()
                    dash.resize(1366, 768)
                    dash.show()
                    dash._on_expiring_batches_tile_ready({"expiring_30": 3, "expired": 1})
                    app.processEvents()
                    dash.grab().save(str(out_dir / f"p10b_b4_dashboard_{theme}_{lang}.png"))
                    dash.close()
                    dash.deleteLater()

                    # 6. PurchaseView (New GRN tab: unit conversion #937 + batch columns #926 at 1366x768)
                    pv = PurchaseView()
                    pv.set_user(user_obj)
                    pv.tabs.setCurrentIndex(1)
                    pv.resize(1366, 768)
                    pv._add_grn_row(prod_obj, Decimal("2.000"), Decimal("320.00"))
                    pv.show()
                    app.processEvents()
                    pv.grab().save(str(out_dir / f"p10b_b4_purchase_grn_{theme}_{lang}.png"))
                    pv.close()
                    pv.deleteLater()

                    app.processEvents()
                    print(f"Captured batch UI gate set: {theme}/{lang}")


if __name__ == "__main__":
    capture_all()
