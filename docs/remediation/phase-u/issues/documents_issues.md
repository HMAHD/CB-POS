# Documents, History, and Refunds Issues

> **Audit status:** reachability, ownership, permission exposure, and lifecycle seams classified against product code `69fd64a`.
> **Evidence limits:** journeys, visual states, measured performance, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 12 visible/stale classification records and 0 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (1)**
  - `cbpos/ui/views/document_view.py`
- **Modal surfaces (9)**
  - `cbpos/ui/dialogs/buyer_details_dialog.py`
  - `cbpos/ui/dialogs/proforma_dialog.py`
  - `cbpos/ui/dialogs/receipt_options_dialog.py`
  - `cbpos/ui/dialogs/receipt_preview_dialog.py`
  - `cbpos/ui/dialogs/receipt_reprint_dialog.py`
  - `cbpos/ui/dialogs/refund_dialog.py`
  - `cbpos/ui/dialogs/sale_history_dialog.py`
  - `cbpos/ui/dialogs/serial_refund_selection_dialog.py`
  - `cbpos/ui/dialogs/void_reason_dialog.py`
- **Reusable controls (1)**
  - `cbpos/ui/widgets/receipt_preview_widget.py`
- **Unreachable/stale candidates (1)**
  - `cbpos/ui/views/history_view.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization remains pending Tasks 8-10 |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | pending Task 5 |
| Final Phase 10B delta | mandatory before approval |

<!-- task-2-surface-baseline:end -->

## Responsibility-cluster evidence

`DocumentBrowserView` has query/filter/page, master-detail rendering, action-policy, correlated print-job, and mutation-launcher clusters. They share `current_doc` and status-derived action eligibility; the reprint adapter additionally owns a job ID so a global/late result cannot claim success for another document. Representative layout/refund/void/transfer/status, print-lifetime, translation, table and conversion tests are mapped in `../UI_ARCHITECTURE_MAP.md`.

No extraction may weaken domain action guards or print-job correlation. No new finding is recorded from the cluster boundary alone.

## Evidence-backed findings

No finding is recorded from reachability alone. Any stale candidate above remains a re-baseline and disposition input, not a deletion recommendation.
