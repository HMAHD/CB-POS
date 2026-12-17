# Customers and Credit Issues

> **Audit status:** reachability, ownership, permission exposure, and lifecycle seams classified against product code `69fd64a`.
> **Evidence limits:** journeys, visual states, measured performance, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 8 visible/stale classification records and 0 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (1)**
  - `cbpos/ui/views/credit_book_view.py`
- **Modal surfaces (7)**
  - `cbpos/ui/dialogs/adjust_balance_dialog.py`
  - `cbpos/ui/dialogs/adjust_points_dialog.py`
  - `cbpos/ui/dialogs/customer_editor.py`
  - `cbpos/ui/dialogs/customer_quick_add.py`
  - `cbpos/ui/dialogs/customer_selection_dialog.py`
  - `cbpos/ui/dialogs/customer_statement_dialog.py`
  - `cbpos/ui/dialogs/receive_payment_dialog.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | pending Task 5 |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded; legacy service permission guard R3 noted) |

<!-- task-2-surface-baseline:end -->

## Responsibility-cluster evidence

`CreditBookView` has customer-list, selected-customer header/actions, date-range ledger/reconciliation, and mutation/dialog-launcher clusters. They share `selected_customer` and the distinction between full customer balance and visible-range totals; any later extraction must keep credit mutations and authoritative balances in `CustomerCreditService`. Representative context-menu/open, loyalty, date-range/hint, empty-state, translation and formatting tests are mapped in `../UI_ARCHITECTURE_MAP.md`.

No repeated root-cause defect is asserted from this boundary alone; ledger/permission integrity is recorded in `../RETROSPECTIVE_INTEGRITY_AUDIT.md`.

## Evidence-backed findings

No finding is recorded from reachability alone. Any stale candidate above remains a re-baseline and disposition input, not a deletion recommendation.
