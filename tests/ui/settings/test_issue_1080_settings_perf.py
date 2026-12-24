"""Regression tests for Issue #1080: SettingsView UI-thread responsiveness and IMKClient stall prevention."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from cbpos.config import Config
from cbpos.core.constants.permissions import Permissions
from cbpos.core.services.document_service import DocumentService
from cbpos.ui.views.settings_pages.document import DocumentPage
from cbpos.ui.views.settings_pages.features import FeaturesPage
from cbpos.ui.views.settings_view import SettingsView
from cbpos.ui.widgets.collapsible_sidebar import CollapsibleSidebar

pytestmark = pytest.mark.usefixtures("qapp", "db_session")


def _make_admin_user() -> SimpleNamespace:
    codes = Permissions.get_groups()["Admin"]
    role = SimpleNamespace(name="Admin", permissions=[SimpleNamespace(code=c) for c in codes])
    return SimpleNamespace(id=1, username="admin", role=role, is_active=True)


def test_issue_1080_settings_view_defers_operational_pages_until_selected():
    """SettingsView() + set_user() must not eagerly instantiate operational views (indices 7..10)."""
    created: list[str] = []

    orig_features = FeaturesPage.__init__

    def spy_features(self, *args, **kwargs):
        created.append("features")
        orig_features(self, *args, **kwargs)

    from cbpos.ui.views.admin_tools_view import AdminToolsView
    from cbpos.ui.views.data_safety_view import DataSafetyView
    from cbpos.ui.views.payment_methods_view import PaymentMethodsView

    orig_pm = PaymentMethodsView.__init__
    orig_ds = DataSafetyView.__init__
    orig_at = AdminToolsView.__init__

    def spy_pm(self, *args, **kwargs):
        created.append("payments")
        orig_pm(self, *args, **kwargs)

    def spy_ds(self, *args, **kwargs):
        created.append("data_safety")
        orig_ds(self, *args, **kwargs)

    def spy_at(self, *args, **kwargs):
        created.append("admin_tools")
        orig_at(self, *args, **kwargs)

    with (
        patch.object(PaymentMethodsView, "__init__", spy_pm),
        patch.object(DataSafetyView, "__init__", spy_ds),
        patch.object(AdminToolsView, "__init__", spy_at),
        patch.object(FeaturesPage, "__init__", spy_features),
    ):
        view = SettingsView()
        try:
            admin = _make_admin_user()
            view.set_user(admin)

            # None of the 4 operational views should be built on initial Settings open
            assert created == []

            # Switching to Features (index 10) instantiates only FeaturesPage and forwards user
            view.switch_page(10)
            assert created == ["features"]
            assert view.features_page._user is admin
            assert view.stack.widget(10).findChild(FeaturesPage) is view.features_page

            # Direct property access still works lazily for callers/tests
            admin_tools = view.admin_tools_view
            assert isinstance(admin_tools, AdminToolsView)
            assert created == ["features", "admin_tools"]
        finally:
            view.deleteLater()


def test_issue_1080_document_page_batches_previews_during_init_and_load():
    """DocumentPage init + load + retranslate must not fire 15-18 redundant SQL preview queries."""
    with patch.object(DocumentService, "preview_number", wraps=DocumentService.preview_number) as spy_preview:
        page = DocumentPage()
        try:
            assert spy_preview.call_count == 0

            page.load(
                {
                    "terminal_id": "TERM-02",
                    "doc_reset_period": "MONTHLY",
                    "doc_format_sale": "INV-{Y}-{seq:05d}",
                    "doc_format_purchase": "GRN-{Y}-{seq:05d}",
                    "doc_format_return": "CN-{Y}-{seq:05d}",
                }
            )
            assert spy_preview.call_count == 3
            assert not page._preview_sale.isHidden()
            assert not page._preview_purchase.isHidden()
            assert not page._preview_return.isHidden()

            spy_preview.reset_mock()
            page.retranslate_ui()
            assert spy_preview.call_count == 3
        finally:
            page.deleteLater()


def test_issue_1080_document_page_validate_runs_before_load():
    """DocumentPage.validate() must still reject invalid formats when called before load() (#1080)."""
    page = DocumentPage()
    try:
        page.input_fmt_sale.setText("INV-{Y}")
        with pytest.raises(ValueError):
            page.validate()
    finally:
        page.deleteLater()


def test_issue_1080_receipt_page_load_stops_debounce_timer():
    """ReceiptPage.load() must leave its debounce timer stopped so previews don't rebuild twice (#1080)."""
    from cbpos.ui.views.settings_pages.receipt import ReceiptPage

    page = ReceiptPage()
    try:
        page.load({"receipt_header": "My Shop", "receipt_footer": "Thank you"})
        assert page._refresh_timer.isActive() is False
    finally:
        page._refresh_timer.stop()
        page.deleteLater()


def test_issue_1080_collapsed_logo_assets_are_pre_sized_and_sidebar_caches_pixmaps():
    """01.png and 02.png must be pre-sized RGBA marks (<=1024px) and CollapsibleSidebar must cache scaled pixmaps."""
    for filename in ("01.png", "02.png"):
        logo_path = Config.BASE_DIR / "cbpos" / "assets" / "logo" / filename
        assert logo_path.exists()
        with Image.open(logo_path) as img:
            assert img.mode == "RGBA"
            assert img.width <= 1024 and img.height <= 1024, (
                f"{filename} is {img.size}, which stalls the Qt UI thread on decode"
            )

    CollapsibleSidebar.clear_logo_cache()
    sidebar = CollapsibleSidebar()
    try:
        sidebar.finalize()
        sidebar.set_collapsed(True)
        collapsed_pix_first = sidebar.lbl_logo.pixmap().cacheKey()
        sidebar.set_collapsed(False)
        expanded_pix_first = sidebar.lbl_logo.pixmap().cacheKey()

        # Repeat collapse/expand reuses cached QPixmaps without re-decoding from disk
        sidebar.set_collapsed(True)
        assert sidebar.lbl_logo.pixmap().cacheKey() == collapsed_pix_first
        sidebar.set_collapsed(False)
        assert sidebar.lbl_logo.pixmap().cacheKey() == expanded_pix_first
    finally:
        sidebar.deleteLater()
