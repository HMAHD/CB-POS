"""
#316: a third of Management's screens (Users, Stock Take, Purchasing)
showed nothing identifying the screen beyond the sidebar's own
highlighted nav button; the rest used three different ad-hoc title
conventions. PageHeader is the one shared, compact icon+title widget
every Management screen now places at the top of its own layout.
"""

import pytest

from cbpos.ui.widgets.page_header import PageHeader

pytestmark = pytest.mark.usefixtures("qapp")


class TestPageHeader:
    def test_sets_title_text_at_construction(self, qapp):
        header = PageHeader(icon_name="fa5s.tachometer-alt", title="Dashboard")
        assert header._title_label.text() == "Dashboard"

    def test_set_title_updates_the_label(self, qapp):
        header = PageHeader()
        header.set_title("Inventory")
        assert header._title_label.text() == "Inventory"

    def test_set_icon_renders_a_pixmap(self, qapp):
        header = PageHeader()
        header.set_icon("fa5s.boxes")
        assert not header._icon_label.pixmap().isNull()

    def test_no_icon_leaves_the_icon_label_empty(self, qapp):
        header = PageHeader(title="Reports")
        assert header._icon_label.pixmap() is None or header._icon_label.pixmap().isNull()

    def test_subtitle_hidden_by_default_and_toggles_visibility(self, qapp):
        header = PageHeader(title="Payables")
        assert header._subtitle_label.objectName() == "PageHeaderSubtitle"
        assert header._subtitle_label.isHidden()

        header.set_subtitle("Track overdue supplier balances")
        assert not header._subtitle_label.isHidden()
        assert header._subtitle_label.text() == "Track overdue supplier balances"

        header.set_subtitle("")
        assert header._subtitle_label.isHidden()

    def test_actions_kwarg_and_add_clear_actions(self, qapp):
        from PyQt6.QtWidgets import QPushButton

        btn_export = QPushButton("Export")
        btn_add = QPushButton("New")
        header = PageHeader(title="Payables", subtitle="Suppliers", actions=[btn_export])
        assert not header._subtitle_label.isHidden()
        assert header.action_count() == 1
        assert btn_export.parentWidget() is header

        header.add_action(btn_add)
        assert header.action_count() == 2
        assert btn_add.parentWidget() is header

        header.clear_actions()
        qapp.processEvents()
        assert header.action_count() == 0
