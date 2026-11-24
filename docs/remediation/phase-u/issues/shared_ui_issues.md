# Shared UI Issues

> **Audit status:** reachability, ownership, permission exposure, and lifecycle seams classified against product code `69fd64a`.
> **Evidence limits:** journeys, visual states, measured performance, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 21 visible/stale classification records and 2 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **State overlays (4)**
  - `cbpos/ui/widgets/empty_state_widget.py`
  - `cbpos/ui/widgets/loading_overlay.py`
  - `cbpos/ui/widgets/modal_dimmer.py`
  - `cbpos/ui/widgets/read_only_banner.py`
- **Reusable controls (15)**
  - `cbpos/ui/widgets/collapsible_sidebar.py`
  - `cbpos/ui/widgets/custom_widgets.py`
  - `cbpos/ui/widgets/date_range_picker.py`
  - `cbpos/ui/widgets/decimal_line_edit.py`
  - `cbpos/ui/widgets/denomination_widget.py`
  - `cbpos/ui/widgets/dialog_footer.py`
  - `cbpos/ui/widgets/elided_label.py`
  - `cbpos/ui/widgets/flow_layout.py`
  - `cbpos/ui/widgets/form_card.py`
  - `cbpos/ui/widgets/help_icon_button.py`
  - `cbpos/ui/widgets/info_card.py`
  - `cbpos/ui/widgets/pagination_widget.py`
  - `cbpos/ui/widgets/status_pill_delegate.py`
  - `cbpos/ui/widgets/table_helpers.py`
  - `cbpos/ui/widgets/wheel_guard.py`
- **Workers/adapters (1)**
  - `cbpos/ui/workers.py`
- **Nonvisual helpers (1)**
  - `cbpos/ui/widgets/__init__.py`
- **Unreachable/stale candidates (2)**
  - `cbpos/ui/utils/table_helpers.py`
  - `cbpos/ui/widgets/page_header.py`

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

`cbpos/ui/workers.py` contains one process-lifetime registry and bounded import, backup/maintenance, hardware, report/export, sync/catalog, security/artifact/warranty and autosave adapters. The feature families are natural ownership seams, but the registry’s strong-reference, finish cleanup and bounded exit handoff are one shared safety contract. Workers must receive detached request data, never widgets or UI-thread SQLAlchemy sessions; callers retain request IDs/generations and stale-result policy. Representative outlive-view/exit, report, scheduler, autosave and hardware tests are mapped in `../UI_ARCHITECTURE_MAP.md`.

No “large worker file” finding is recorded. Task 6 measures lifetimes; Task 10 reviews cancellation, timeouts and destroy-time behavior.

## Evidence-backed findings

No finding is recorded from reachability alone. Any stale candidate above remains a re-baseline and disposition input, not a deletion recommendation.
