# Dashboard and Reports Issues

> **Audit status:** reachability, ownership, permission exposure, lifecycle seams, keyboard/mouse journeys, and dark/light EN/SI/TA primary states classified against `69fd64a` with final Phase 10B delta verified against `e6bb35c` (`d6879a4`, PR `#1039`).
> **Evidence limits:** PostgreSQL/multi-machine latency remains unverified.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 6 visible/stale classification records and 1 nonvisual support record at final Phase 10B `e6bb35c` (`+1` modal `cbpos/ui/dialogs/expiring_batches_dialog.py` and `_ExpiringBatchesWorker` added on `DashboardView` by `#926` since `69fd64a`). The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (2)**
  - `cbpos/ui/views/dashboard_view.py`
  - `cbpos/ui/views/reports/report_viewer.py`
- **Modal surfaces (1)**
  - `cbpos/ui/dialogs/expiring_batches_dialog.py`
- **Embedded surfaces (1)**
  - `cbpos/ui/views/reports/filter_widget.py`
- **Reusable controls (1)**
  - `cbpos/ui/widgets/charts.py`
- **Workers/adapters (1)**
  - `cbpos/ui/views/reports/pandas_model.py`
- **Unreachable/stale candidates (1)**
  - `cbpos/ui/dialogs/valuation_dialog.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | complete for deterministic primary-state matrix; 2 Tamil cells record `U0-REPORTS-001` |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded; `+1` `#926` `ExpiringBatchesDialog` + `_ExpiringBatchesWorker`) |

<!-- task-2-surface-baseline:end -->

## Evidence-backed findings

## U0-REPORTS-001 — Long Tamil report names are hard-clipped in the selector

- **Risk:** R2 — important localized report-discoverability defect.
- **State:** confirmed in both Tamil primary-state captures; the sampled English and Sinhala selectors remain materially readable.
- **Affected path:** Management → Reports selector at 1366×768 in Tamil.
- **Evidence:**
  - `ReportViewer.init_ui()` bounds the selector sidebar to 260–340 px, while `_create_nav_button()`, `_rebuild_sidebar()`, and `_populate_sidebar()` provide no adaptive treatment for long translated report names (`cbpos/ui/views/reports/report_viewer.py`).
  - Several Tamil names terminate at the selector's right edge in both themes rather than wrapping or otherwise remaining fully discoverable.
  - The affected manifest cells are `management_reports/{dark,light}/ta` in `../evidence/screenshot_manifest.json`.
  - A GitHub issue-title/body search found adjacent report translation/layout work (#286, #584, and #649) but no exact issue for report-picker label clipping.
- **Wrong behavior:** Tamil users cannot read the complete names of multiple reports before choosing one.

### Smallest repair acceptance criteria

1. Every report name is fully discoverable in English, Sinhala, and Tamil at 1366×768 without hard clipping.
2. The selector remains bounded enough to leave the report workspace usable; the repair may wrap labels or use another existing accessible disclosure pattern, but must not rely on an unexplained trailing ellipsis.
3. Keyboard navigation, selected-state visibility, and category grouping remain unchanged.
4. A focused Qt regression exercises all translated report names within the release viewport; final natural text flow remains a human visual-review gate.
