"""
#541: each report's category was its *translated* name, used as the
registry key once at startup and sorted alphabetically -- so the sidebar
order differed per language, stayed in the startup language after a
switch, and was never rebuilt when VAT was turned on or off.

Categories are now stable IDs in a fixed business order (Sales first),
translated only when the sidebar is drawn.
"""

import pytest
from PyQt6.QtWidgets import QLabel, QPushButton

from cbpos.core.constants.features import Features
from cbpos.core.models import FeatureFlag
from cbpos.core.reports import register_all_reports
from cbpos.core.reports.registry import ReportRegistry
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.feature_flags import FeatureFlags
from cbpos.i18n import get_language, set_language, translate_in
from cbpos.ui.views.reports.report_viewer import ReportViewer

FIXED_ORDER = ["sales", "inventory", "financial", "audit", "warranty"]


@pytest.fixture(autouse=True)
def _enable_gated_features(db_session):
    """Enable warranty and credit_book so category order/visibility tests see all 5 categories."""
    for feat in (Features.WARRANTY, Features.CREDIT_BOOK):
        row = db_session.query(FeatureFlag).filter_by(name=feat).first()
        if row is None:
            db_session.add(FeatureFlag(name=feat, enabled=True))
        else:
            row.enabled = True
    db_session.commit()
    FeatureFlags.invalidate_cache()
    yield
    FeatureFlags.invalidate_cache()


@pytest.fixture
def language():
    """Switch language inside a test and restore the original afterwards."""
    original = get_language()
    yield set_language
    set_language(original)


@pytest.mark.parametrize("lang", ["en", "si", "ta"])
def test_category_order_is_the_same_in_every_language(language, lang):
    language(lang)
    register_all_reports()

    assert ReportRegistry().get_all_categories() == FIXED_ORDER


def _category_labels(viewer) -> list[str]:
    return [label.text() for label in viewer.findChildren(QLabel, "ReportCategoryLabel")]


@pytest.mark.usefixtures("qapp", "db_session")
def test_sidebar_shows_category_names_in_business_order(language):
    language("en")
    register_all_reports()

    viewer = ReportViewer()

    assert _category_labels(viewer) == ["Sales", "Inventory", "Financial", "Audit", "Warranty"]


def _nav_items(viewer) -> list[QPushButton]:
    return viewer.findChildren(QPushButton, "ReportNavItem")


@pytest.mark.usefixtures("qapp", "db_session")
def test_switching_language_updates_category_names(language):
    language("en")
    register_all_reports()
    viewer = ReportViewer()

    language("si")

    assert _category_labels(viewer) == ["විකුණුම්", "තොග", "මූල්‍ය", "විගණනය", "වගකීම් සහතික"]


@pytest.mark.usefixtures("qapp", "db_session")
def test_switching_language_updates_report_names(language):
    language("en")
    register_all_reports()
    viewer = ReportViewer()

    language("ta")

    names = {btn.property("report_id"): btn.text() for btn in _nav_items(viewer)}
    assert names["daily_sales_summary"] == translate_in("ta", "reports.daily_sales_summary")


@pytest.mark.usefixtures("qapp", "db_session")
def test_selected_report_stays_selected_after_language_switch(language):
    language("en")
    register_all_reports()
    viewer = ReportViewer()
    next(b for b in _nav_items(viewer) if b.property("report_id") == "low_stock").click()

    language("si")

    checked = [b.property("report_id") for b in _nav_items(viewer) if b.isChecked()]
    assert checked == ["low_stock"]


VAT_REPORTS = {"tax_liability", "tax_filing_summary"}


@pytest.fixture
def vat_registered(monkeypatch):
    """Set the 'VAT registered' business setting for the rest of the test."""
    ConfigService.get("vat_registered")  # make sure settings are loaded

    def _set(on: bool) -> None:
        monkeypatch.setitem(ConfigService._settings, "vat_registered", on)

    return _set


def _report_ids(viewer) -> set[str]:
    return {btn.property("report_id") for btn in _nav_items(viewer)}


def _reopen(viewer) -> None:
    """Leave the Reports screen and come back, as after a trip to Settings."""
    viewer.hide()
    viewer.show()


@pytest.mark.usefixtures("qapp", "db_session")
def test_turning_vat_on_shows_vat_reports_when_reports_reopen(vat_registered):
    register_all_reports()
    vat_registered(False)
    viewer = ReportViewer()
    viewer.show()

    vat_registered(True)
    _reopen(viewer)

    assert _report_ids(viewer) >= VAT_REPORTS


@pytest.mark.usefixtures("qapp", "db_session")
def test_turning_vat_off_hides_vat_reports_when_reports_reopen(vat_registered):
    register_all_reports()
    vat_registered(True)
    viewer = ReportViewer()
    viewer.show()

    vat_registered(False)
    _reopen(viewer)

    assert not VAT_REPORTS & _report_ids(viewer)


@pytest.mark.usefixtures("qapp", "db_session")
def test_turning_vat_off_closes_an_open_vat_report(vat_registered):
    register_all_reports()
    vat_registered(True)
    viewer = ReportViewer()
    viewer.show()
    next(b for b in _nav_items(viewer) if b.property("report_id") == "tax_liability").click()

    vat_registered(False)
    _reopen(viewer)

    assert not viewer.filter_bar.isVisible()
