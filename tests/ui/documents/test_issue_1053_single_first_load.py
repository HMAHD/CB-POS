"""Regression tests for #1053: DocumentBrowserView loads once on first Management entry."""

from unittest.mock import patch

import pytest

from cbpos.core.services.document_browser_service import DocumentBrowserService
from cbpos.ui.views.document_view import DocumentBrowserView
from cbpos.ui.views.management_view import ManagementView

pytestmark = pytest.mark.usefixtures("qapp", "db_session")

DOCUMENTS_TAB = 5
INVENTORY_TAB = 1


def test_issue_1053_management_first_entry_loads_documents_once():
    calls: list[dict] = []
    orig = DocumentBrowserService.search_documents

    def counted_search(**kwargs):
        calls.append(kwargs)
        return orig(**kwargs)

    with patch.object(DocumentBrowserService, "search_documents", side_effect=counted_search):
        mgmt = ManagementView()
        try:
            assert calls == []

            # First entry into Documents executes a single list load (not init + on_activated)
            mgmt.switch_tab(DOCUMENTS_TAB)
            assert len(calls) == 1

            # Re-selecting Documents while active is a no-op (#1052 + #1053)
            mgmt.switch_tab(DOCUMENTS_TAB)
            assert len(calls) == 1

            # Navigating away and back reloads once to keep stale data fresh
            mgmt.switch_tab(INVENTORY_TAB)
            mgmt.switch_tab(DOCUMENTS_TAB)
            assert len(calls) == 2
        finally:
            mgmt.deleteLater()


def test_issue_1053_standalone_document_view_loads_once_on_init():
    calls: list[dict] = []
    orig = DocumentBrowserService.search_documents

    def counted_search(**kwargs):
        calls.append(kwargs)
        return orig(**kwargs)

    with patch.object(DocumentBrowserService, "search_documents", side_effect=counted_search):
        view = DocumentBrowserView()
        try:
            assert len(calls) == 1
        finally:
            view.deleteLater()
