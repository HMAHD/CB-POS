# Warranty Issues

> **Audit status:** reachability, ownership, permission exposure, and lifecycle seams classified against product code `69fd64a`.
> **Evidence limits:** journeys, visual states, measured performance, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 8 visible/stale classification records and 0 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (1)**
  - `cbpos/ui/views/warranty_policies_view.py`
- **Modal surfaces (7)**
  - `cbpos/ui/dialogs/warranty_claim_intake_dialog.py`
  - `cbpos/ui/dialogs/warranty_claim_resolve_dialog.py`
  - `cbpos/ui/dialogs/warranty_correction_dialog.py`
  - `cbpos/ui/dialogs/warranty_lookup_dialog.py`
  - `cbpos/ui/dialogs/warranty_policy_dialog.py`
  - `cbpos/ui/dialogs/warranty_supplier_dialogs.py`
  - `cbpos/ui/views/warranty_claims_board_view.py`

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

`WarrantyClaimsBoardView` has query/list, selected-claim detail/action policy, lifecycle transition, supplier-RMA, artifact/print, and modal-wrapper clusters. They share a detached selected claim whose legal actions must be revalidated by `WarrantyClaimService`; UI action visibility is never the permission or transition authority. Board/dialog tests and domain claim-transition, RMA, report/reminder and sync suites are mapped in `../UI_ARCHITECTURE_MAP.md`.

No duplicate lifecycle finding is created from the multiple action buttons; Tasks 4 and 8-10 still verify journey recovery, permission/audit enforcement and historical truth.

## Evidence-backed findings

No finding is recorded from reachability alone. Any stale candidate above remains a re-baseline and disposition input, not a deletion recommendation.
