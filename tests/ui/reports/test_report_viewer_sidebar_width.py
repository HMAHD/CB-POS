"""Reports full-width detail layout (replaces the old bounded splitter sidebar check, #286)."""

import pytest
from PyQt6.QtWidgets import QApplication, QPushButton

from cbpos.core.reports import register_all_reports
from cbpos.ui.views.reports.report_viewer import ReportViewer

pytestmark = pytest.mark.usefixtures("qapp")


class TestReportDetailUsesFullWidth:
    @pytest.mark.parametrize(("width", "height"), [(1366, 768), (1920, 1080)])
    def test_open_report_uses_full_viewer_width_with_no_sidebar(self, db_session, width, height):
        register_all_reports()
        viewer = ReportViewer()
        viewer.resize(width, height)
        viewer.show()
        QApplication.processEvents()
        try:
            btn = next(
                b
                for b in viewer.findChildren(QPushButton, "ReportNavItem")
                if b.property("report_id") == "daily_sales_summary"
            )
            btn.click()
            QApplication.processEvents()

            assert not hasattr(viewer, "splitter")
            assert viewer.main_stack.currentWidget() is viewer.detail_page
            assert viewer.detail_page.width() >= viewer.width() - 4
        finally:
            viewer.close()
            viewer.deleteLater()
