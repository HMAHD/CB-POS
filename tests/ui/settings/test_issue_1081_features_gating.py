"""UI regression tests for Issue #1081: transparent FeatureName QSS, live SideMenu/Management gating, and Payments badge."""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QApplication, QLabel

from cbpos.core.constants.features import Features
from cbpos.core.constants.permissions import Permissions
from cbpos.core.models import PaymentMethod, PaymentMethodKind
from cbpos.i18n import _t
from cbpos.ui.views.management_view import ManagementView
from cbpos.ui.views.payment_methods_view import _MethodCard
from cbpos.ui.views.settings_pages.features import FeaturesPage
from cbpos.ui.widgets.side_menu import SideMenu
from tests.helpers.qss import rendered_qss

pytestmark = pytest.mark.usefixtures("qapp", "db_session")


def _make_user(codes: list[str]) -> SimpleNamespace:
    role = SimpleNamespace(name="Custom", permissions=[SimpleNamespace(code=c) for c in codes])
    return SimpleNamespace(id=1, username="tester", role=role, is_active=True)


def test_issue_1081_feature_name_transparent_qss_in_both_themes():
    """QLabel#FeatureName must set background-color: transparent and font-size in both themes, with no Python font mutation."""
    for qss_name in ("dark.qss", "light.qss"):
        text = rendered_qss(qss_name)
        blocks = re.findall(r"QLabel#FeatureName\s*\{([^}]*)\}", text)
        assert blocks, f"Missing QLabel#FeatureName rule in {qss_name}"
        block = blocks[0]
        assert re.search(r"background(?:-color)?\s*:\s*transparent", block), (
            f"QLabel#FeatureName in {qss_name} must be transparent"
        )
        assert re.search(r"font-size\s*:", block), f"QLabel#FeatureName in {qss_name} must specify font-size"

    page = FeaturesPage()
    try:
        base_pt = QApplication.instance().font().pointSize()
        for lbl_name, _lbl_desc in page._card_labels.values():
            assert lbl_name.font().pointSize() == base_pt
    finally:
        page.deleteLater()


def test_issue_1081_side_menu_and_management_refresh_feature_visibility_live(monkeypatch):
    """SideMenu gates Receive Payment on CREDIT_BOOK + permission and both menus refresh live on toggle (#1081)."""
    flags = {Features.CREDIT_BOOK: False, Features.WARRANTY: False}
    monkeypatch.setattr("cbpos.core.services.feature_flags.feature_visible", lambda name: flags.get(name, False))
    monkeypatch.setattr(
        "cbpos.core.services.warranty_service.WarrantyService.is_enabled",
        lambda session=None: flags.get(Features.WARRANTY, False),
    )

    menu = SideMenu()
    try:
        # Guest hides both
        menu.set_user(None)
        assert menu.btn_warranty.isHidden() is True
        assert menu.btn_receive_payment.isHidden() is True

        # Permitted user with CREDIT_BOOK OFF -> hidden
        permitted = _make_user(
            [Permissions.MANAGEMENT_VIEW, Permissions.CREDIT_RECEIVE_PAYMENT, Permissions.WARRANTY_VIEW]
        )
        menu.set_user(permitted)
        assert menu.btn_receive_payment.isHidden() is True
        assert menu.btn_warranty.isHidden() is True

        # Unpermitted user with CREDIT_BOOK ON -> still hidden
        unpermitted = _make_user([Permissions.SALES_VIEW])
        flags[Features.CREDIT_BOOK] = True
        menu.set_user(unpermitted)
        assert menu.btn_receive_payment.isHidden() is True

        # Permitted user flips flags ON and refreshes live
        flags[Features.CREDIT_BOOK] = False
        menu.set_user(permitted)
        assert menu.btn_receive_payment.isHidden() is True
        flags[Features.CREDIT_BOOK] = True
        flags[Features.WARRANTY] = True
        menu.refresh_feature_visibility()
        assert menu.btn_receive_payment.isHidden() is False
        assert menu.btn_warranty.isHidden() is False
    finally:
        menu.deleteLater()

    # ManagementView.showEvent must recompute feature-gated sidebar tabs without re-calling set_user()
    flags[Features.WARRANTY] = False
    mgmt = ManagementView()
    try:
        user = _make_user([Permissions.MANAGEMENT_VIEW, Permissions.WARRANTY_VIEW, Permissions.SALES_VIEW])
        mgmt.set_user(user)
        assert mgmt.btn_warranty.isHidden() is True

        flags[Features.WARRANTY] = True
        mgmt.show()
        QApplication.processEvents()
        assert mgmt.btn_warranty.isHidden() is False
    finally:
        mgmt.close()
        mgmt.deleteLater()


def test_issue_1081_payment_methods_shows_disabled_in_features_badge(monkeypatch):
    """Cheque and Credit cards display a warning badge & hint when their feature toggle is OFF (#1081)."""
    flags = {Features.CHEQUES: False, Features.CREDIT_BOOK: False}

    def _method(name: str, kind: str, is_cash: bool = False):
        m = MagicMock(spec=PaymentMethod)
        m.id = 1
        m.name = name
        m.kind = kind
        m.is_cash = is_cash
        m.is_active = True
        m.open_drawer = False
        m.shortcut = None
        return m

    with patch("cbpos.ui.views.payment_methods_view.feature_visible", side_effect=lambda f: flags.get(f, False)):
        for name, kind in (("Cheque", PaymentMethodKind.CHEQUE), ("Credit", PaymentMethodKind.CREDIT)):
            card = _MethodCard(_method(name, kind), MagicMock())
            badge = card.findChild(QLabel, "PMFeatureDisabledBadge")
            hint = card.findChild(QLabel, "PMFeatureDisabledHint")
            assert badge is not None
            assert badge.text() == _t("payment_methods.feature_disabled_badge")
            assert badge.toolTip() == _t("payment_methods.feature_disabled_hint")
            assert hint is not None
            card.deleteLater()

        cash_card = _MethodCard(_method("Cash", PaymentMethodKind.CASH, is_cash=True), MagicMock())
        assert cash_card.findChild(QLabel, "PMFeatureDisabledBadge") is None
        assert cash_card.findChild(QLabel, "PMFeatureDisabledHint") is None
        cash_card.deleteLater()

        flags[Features.CHEQUES] = True
        cheque_on = _MethodCard(_method("Cheque", PaymentMethodKind.CHEQUE), MagicMock())
        assert cheque_on.findChild(QLabel, "PMFeatureDisabledBadge") is None
        cheque_on.deleteLater()
