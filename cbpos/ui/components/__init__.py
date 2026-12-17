"""Shared UI building blocks (design system layer, D16).

Screens compose these instead of building their own tables, headers,
filters and dialogs, so one change here restyles every screen.
"""

from cbpos.ui.components.detail_header import ALLOWED_MEANINGS, DetailHeader, MetricSpec
from cbpos.ui.components.form_dialog import FormDialog
from cbpos.ui.widgets.page_header import PageHeader

__all__ = ["ALLOWED_MEANINGS", "DetailHeader", "FormDialog", "MetricSpec", "PageHeader"]
