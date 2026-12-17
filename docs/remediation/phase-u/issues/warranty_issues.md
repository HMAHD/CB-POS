# Warranty Issues

> **Audit status:** reachability, ownership, permission exposure, lifecycle seams, keyboard/mouse journeys, and dark/light EN/SI/TA primary states classified against product code `69fd64a`.
> **Evidence limits:** measured performance and service-level mutation permission checks remain pending.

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
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | complete for deterministic primary-state matrix; all 6 cells record `U0-WARRANTY-001` |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded) |

<!-- task-2-surface-baseline:end -->

## Responsibility-cluster evidence

`WarrantyClaimsBoardView` has query/list, selected-claim detail/action policy, lifecycle transition, supplier-RMA, artifact/print, and modal-wrapper clusters. They share a detached selected claim whose legal actions must be revalidated by `WarrantyClaimService`; UI action visibility is never the permission or transition authority. Board/dialog tests and domain claim-transition, RMA, report/reminder and sync suites are mapped in `../UI_ARCHITECTURE_MAP.md`.

No duplicate lifecycle finding is created from the multiple action buttons; Tasks 4 and 8-10 still verify journey recovery, permission/audit enforcement and historical truth.

## Evidence-backed findings

## U0-WARRANTY-001 — Warranty Policies exposes the raw `common.actions` key

- **Risk:** R3 — visible localization completeness defect.
- **State:** confirmed in all six dark/light and EN/SI/TA primary-state captures.
- **Affected path:** Management → Warranty Policies table header.
- **Evidence:**
  - `WarrantyPoliciesView.retranslate_ui()` requests `_t("common.actions")` for the action column (`cbpos/ui/views/warranty_policies_view.py:132-163`).
  - No `common.actions` key exists in `cbpos/i18n/en.json`, `si.json`, or `ta.json`, so the translator returns the literal key.
  - All six `management_warranty` rows in `../evidence/screenshot_manifest.json` carry the finding.
  - A GitHub issue-title/body search found adjacent raw-code and Warranty work (#582, #585, #825, and #828) but no exact issue for this missing key.
- **Wrong behavior:** a user-facing table header exposes an internal translation identifier in every supported language and theme.

### Smallest repair acceptance criteria

1. The action-column heading uses a natural, context-appropriate translation in English, Sinhala, and Tamil.
2. All three locale files contain the same key and no supported language falls back to the raw identifier.
3. Existing action permissions and enabled/disabled behavior remain unchanged; the synthetic no-session button state is not evidence of a permission defect.
4. An i18n/Qt regression renders the header in all three languages and proves that no `common.actions` literal reaches the widget.
