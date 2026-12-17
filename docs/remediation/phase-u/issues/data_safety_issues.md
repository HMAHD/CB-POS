# Data Safety Issues

> **Audit status:** reachability, ownership, permission exposure, and lifecycle seams classified against product code `69fd64a`.
> **Evidence limits:** journeys, visual states, measured performance, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 8 visible/stale classification records and 2 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (1)**
  - `cbpos/ui/views/data_safety_view.py`
- **Embedded surfaces (4)**
  - `cbpos/ui/views/data_safety/backup_tab.py`
  - `cbpos/ui/views/data_safety/export_tab.py`
  - `cbpos/ui/views/data_safety/maintenance_tab.py`
  - `cbpos/ui/views/data_safety/restore_tab.py`
- **Modal surfaces (1)**
  - `cbpos/ui/dialogs/backup_password_dialog.py`
- **State overlays (1)**
  - `cbpos/ui/views/data_safety/network_notice.py`
- **Nonvisual helpers (2)**
  - `cbpos/ui/views/data_safety/__init__.py`
  - `cbpos/ui/views/data_safety/export_types.py`
- **Unreachable/stale candidates (1)**
  - `cbpos/ui/dialogs/data_export_dialog.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | pending Task 5 |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded) |

<!-- task-2-surface-baseline:end -->

## Evidence-backed findings

No finding is recorded from reachability alone. Any stale candidate above remains a re-baseline and disposition input, not a deletion recommendation.
