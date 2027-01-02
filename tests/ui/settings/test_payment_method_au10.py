"""UI regression tests for AU10 (#1124) — PaymentMethodsView (X06)."""

from unittest.mock import patch

import pytest

from cbpos.core.constants.status import PaymentMethodKind
from cbpos.core.models import PaymentMethod
from cbpos.ui.dialogs.payment_method_dialog import PaymentMethodDialog
from cbpos.ui.views.payment_methods_view import PaymentMethodsView

pytestmark = pytest.mark.usefixtures("qapp")


def test_x06_edit_builtin_method_disables_cash_checkbox_and_kind(db_session):
    card = db_session.query(PaymentMethod).filter_by(name="Card").first()
    if not card:
        card = PaymentMethod(name="Card", kind=PaymentMethodKind.CARD, is_cash=False, is_active=True)
        db_session.add(card)
        db_session.commit()
    else:
        card.kind = PaymentMethodKind.CARD
        card.is_cash = False
        db_session.commit()

    view = PaymentMethodsView()
    seen_state = {}

    def _inspect_exec(dlg: PaymentMethodDialog):
        seen_state["cmb_enabled"] = dlg.cmb_kind.isEnabled()
        seen_state["chk_cash_enabled"] = dlg.chk_cash.isEnabled()
        return 0  # cancel

    try:
        with patch.object(PaymentMethodDialog, "exec", _inspect_exec):
            view._edit_method(card, has_history=True)
        assert seen_state["cmb_enabled"] is False
        assert seen_state["chk_cash_enabled"] is False
    finally:
        view.deleteLater()
