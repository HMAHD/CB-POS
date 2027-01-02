"""Regression tests for AU13 (#1127) DocumentBrowserView proforma conversion.

Covers: G04, T10, T14, C06.
"""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QMessageBox

from cbpos.core.constants.status import DocumentStatus
from cbpos.ui.views import document_view
from cbpos.ui.views.document_view import DocumentBrowserView

pytestmark = pytest.mark.usefixtures("qapp")


def _fake_user(user_id: int):
    u = MagicMock()
    u.id = user_id
    u.__dict__["id"] = user_id
    return u


def test_issue_1127_t14_failed_staging_does_not_emit_conversion(db_session, monkeypatch):
    view = DocumentBrowserView(load_on_init=False)
    view.current_doc = {
        "id": 10,
        "type": "proforma",
        "document_number": "PRO-0010",
        "status": DocumentStatus.QUOTE,
    }
    emitted: list[dict] = []
    view.convert_to_sale_requested.connect(emitted.append)

    monkeypatch.setattr(
        "cbpos.core.utils.permission_helper.check_permission_with_override",
        lambda perm, parent: _fake_user(42),
    )
    monkeypatch.setattr(document_view.ProformaService, "convert_to_sale", lambda *a, **k: None)
    monkeypatch.setattr(document_view.QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(document_view.QMessageBox, "critical", lambda *a, **k: None)

    view.convert_proforma()
    assert emitted == []


def test_issue_1127_g04_convert_passes_authorized_actor_and_handles_price_diff(db_session, monkeypatch):
    view = DocumentBrowserView(load_on_init=False)
    view.current_doc = {
        "id": 11,
        "type": "proforma",
        "document_number": "PRO-0011",
        "status": DocumentStatus.QUOTE,
    }
    emitted: list[dict] = []
    view.convert_to_sale_requested.connect(emitted.append)

    captured_kwargs: dict = {}

    def _fake_convert(proforma_id, acting_user_id=None, **kwargs):
        captured_kwargs["acting_user_id"] = acting_user_id
        return {
            "proforma_id": proforma_id,
            "document_number": "PRO-0011",
            "customer_id": None,
            "authorized_by_user_id": acting_user_id,
            "acting_user_id": acting_user_id,
            "preserve_quoted_terms": True,
            "price_differences": [
                {
                    "product_id": 1,
                    "product_name": "Rice",
                    "quoted_unit_price": Decimal("100.00"),
                    "current_unit_price": Decimal("120.00"),
                    "price_difference": Decimal("20.00"),
                }
            ],
            "items": [],
        }

    monkeypatch.setattr(
        "cbpos.core.utils.permission_helper.check_permission_with_override",
        lambda perm, parent: _fake_user(77),
    )
    monkeypatch.setattr(document_view.ProformaService, "convert_to_sale", _fake_convert)

    # Cancel on price difference warning -> must NOT emit
    captured_msg: list[str] = []

    def _capture_cancel(parent, title, text, buttons, default_btn):
        captured_msg.append(text)
        return QMessageBox.StandardButton.Cancel

    with patch.object(document_view.QMessageBox, "question", side_effect=_capture_cancel):
        view.convert_proforma()
    assert captured_kwargs["acting_user_id"] == 77
    assert emitted == []
    assert "current live prices" in captured_msg[0].lower()
    assert "keep the quoted terms" not in captured_msg[0].lower()

    # Yes -> confirm loading at current live prices (T14 deferred)
    with patch.object(document_view.QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        view.convert_proforma()
    assert len(emitted) == 1
    assert emitted[0]["preserve_quoted_terms"] is False
    assert emitted[0]["authorized_by_user_id"] == 77


def test_issue_1127_convert_failure_distinguishes_expired_and_non_quote(db_session, monkeypatch):
    view = DocumentBrowserView(load_on_init=False)
    monkeypatch.setattr(
        "cbpos.core.utils.permission_helper.check_permission_with_override",
        lambda perm, parent: _fake_user(55),
    )
    monkeypatch.setattr(document_view.ProformaService, "convert_to_sale", lambda *a, **k: None)

    shown: list[str] = []
    monkeypatch.setattr(document_view.QMessageBox, "critical", lambda parent, title, msg: shown.append(msg))

    # Expired quote
    view.current_doc = {
        "id": 12,
        "type": "proforma",
        "document_number": "PRO-EXP",
        "status": DocumentStatus.QUOTE,
        "expiry_date": date.today() - timedelta(days=1),
    }
    view.convert_proforma()
    assert "expired" in shown[-1].lower()

    # Non-QUOTE status
    view.current_doc = {
        "id": 13,
        "type": "proforma",
        "document_number": "PRO-VOID",
        "status": DocumentStatus.VOID,
        "expiry_date": date.today() + timedelta(days=5),
    }
    view.convert_proforma()
    assert "active quotations" in shown[-1].lower()


def test_issue_1127_convert_escapes_doc_number_in_html(db_session, monkeypatch):
    view = DocumentBrowserView(load_on_init=False)
    view.current_doc = {
        "id": 14,
        "type": "proforma",
        "document_number": "PRO-<script>",
        "status": DocumentStatus.QUOTE,
    }
    monkeypatch.setattr(
        "cbpos.core.utils.permission_helper.check_permission_with_override",
        lambda perm, parent: _fake_user(55),
    )
    monkeypatch.setattr(
        document_view.ProformaService,
        "convert_to_sale",
        lambda proforma_id, acting_user_id=None: {
            "proforma_id": proforma_id,
            "document_number": "PRO-<script>",
            "price_differences": [],
            "items": [],
        },
    )
    captured: list[str] = []
    monkeypatch.setattr(
        document_view.QMessageBox,
        "question",
        lambda parent, title, text, *a: (captured.append(text), QMessageBox.StandardButton.No)[1],
    )
    view.convert_proforma()
    assert "&lt;script&gt;" in captured[0]
    assert "<script>" not in captured[0]


def test_issue_1127_c06_document_view_disables_convert_when_expired(db_session):
    view = DocumentBrowserView(load_on_init=False)

    view.update_action_buttons(
        {
            "id": 1,
            "type": "proforma",
            "status": DocumentStatus.QUOTE,
            "expiry_date": date.today() - timedelta(days=1),
        }
    )
    assert view.convert_btn.isEnabled() is False

    view.update_action_buttons(
        {
            "id": 1,
            "type": "proforma",
            "status": DocumentStatus.QUOTE,
            "expiry_date": date.today(),
        }
    )
    assert view.convert_btn.isEnabled() is True


def test_issue_1127_t10_void_passes_authorized_actor(db_session, monkeypatch):
    view = DocumentBrowserView(load_on_init=False)
    view.current_doc = {
        "id": 22,
        "type": "proforma",
        "document_number": "PRO-0022",
        "status": DocumentStatus.QUOTE,
    }
    monkeypatch.setattr(
        "cbpos.core.utils.permission_helper.check_permission_with_override",
        lambda perm, parent: _fake_user(99),
    )
    fake_dlg = MagicMock()
    fake_dlg.exec.return_value = 1  # Accepted
    fake_dlg.reason_id = 3
    monkeypatch.setattr(document_view, "VoidReasonDialog", lambda *a, **k: fake_dlg)
    monkeypatch.setattr(document_view.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(view, "load_documents", lambda: None)

    captured: dict = {}

    def _fake_void(proforma_id, reason_id=None, acting_user_id=None):
        captured["acting_user_id"] = acting_user_id
        return True

    monkeypatch.setattr(document_view.ProformaService, "void_proforma", _fake_void)
    view.void_document()
    assert captured["acting_user_id"] == 99
