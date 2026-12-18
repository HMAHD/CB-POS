"""Shared UI building blocks (design system layer, D16).

Screens compose these instead of building their own tables, headers,
filters and dialogs, so one change here restyles every screen.
"""

from cbpos.ui.components.detail_header import ALLOWED_MEANINGS, DetailHeader, MetricSpec
from cbpos.ui.components.filter_bar import FilterBar
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.widgets.date_range_picker import DateRangePicker, configure_calendar_popup, style_calendar_widget
from cbpos.ui.widgets.page_header import PageHeader

__all__ = [
    "ALLOWED_MEANINGS",
    "DateRangePicker",
    "DetailHeader",
    "FilterBar",
    "FormDialog",
    "MetricSpec",
    "PageHeader",
    "configure_calendar_popup",
    "style_calendar_widget",
]
