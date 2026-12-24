"""UI regression tests for Issue #1083: transparent SidebarLogo/AboutLogo and framed PaymentMethodsView pane."""

from __future__ import annotations

import re

import pytest
from PyQt6.QtWidgets import QFrame, QScrollArea

from cbpos.ui.views.payment_methods_view import PaymentMethodsView
from tests.helpers.qss import rendered_qss

pytestmark = pytest.mark.usefixtures("qapp", "db_session")


def test_issue_1083_logos_transparent_and_payments_pane_framed():
    """SidebarLogo/AboutLogo must be transparent with no literal white text, and Payments wraps content in #SettingsPaneFrame."""
    for qss_name in ("dark.qss", "light.qss"):
        text = rendered_qss(qss_name)

        sidebar_blocks = re.findall(r"QLabel#SidebarLogo\s*\{([^}]*)\}", text)
        assert sidebar_blocks, f"Missing QLabel#SidebarLogo rule in {qss_name}"
        assert re.search(r"background(?:-color)?\s*:\s*transparent", sidebar_blocks[0])
        assert re.search(r"color\s*:\s*white\b", sidebar_blocks[0]) is None

        about_blocks = re.findall(r"QLabel#AboutLogo\s*\{([^}]*)\}", text)
        assert about_blocks, f"Missing QLabel#AboutLogo rule in {qss_name}"
        assert re.search(r"background(?:-color)?\s*:\s*transparent", about_blocks[0])

        pane_blocks = re.findall(r"QFrame#SettingsPaneFrame\s*\{([^}]*)\}", text)
        assert pane_blocks, f"Missing QFrame#SettingsPaneFrame rule in {qss_name}"
        assert re.search(r"\bborder\s*:", pane_blocks[0])
        assert re.search(r"background-color\s*:", pane_blocks[0])

        list_blocks = re.findall(r"QWidget#PMCardListContainer\s*\{([^}]*)\}", text)
        assert list_blocks, f"Missing QWidget#PMCardListContainer rule in {qss_name}"
        assert re.search(r"background(?:-color)?\s*:\s*transparent", list_blocks[0])

        assert "#PMCardScroll" not in text, f"Stale #PMCardScroll selector left in {qss_name}"

    view = PaymentMethodsView()
    try:
        pane = view.findChild(QFrame, "SettingsPaneFrame")
        assert pane is not None
        assert pane.isAncestorOf(view.btn_add)
        assert pane.isAncestorOf(view._list_container)
        assert pane.isAncestorOf(view._hint)
        assert view._title.parentWidget() is view
        assert not pane.isAncestorOf(view._title)
        assert view.findChild(QScrollArea, "PMCardScroll") is None
    finally:
        view.deleteLater()
