# Shell and Support Issues

> **Audit status:** top-level Help/About and Sales F1 paths traced against product code `69fd64a`.
> **Evidence limits:** no dark/light or trilingual screenshot pass yet.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 13 visible/stale classification records and 0 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Navigation roots (2)**
  - `cbpos/ui/main_window.py`
  - `cbpos/ui/views/management_view.py`
- **Direct views (1)**
  - `cbpos/ui/views/login_view.py`
- **Embedded surfaces (1)**
  - `cbpos/ui/widgets/sync_status_widget.py`
- **Modal surfaces (6)**
  - `cbpos/ui/dialogs/about_dialog.py`
  - `cbpos/ui/dialogs/admin_pin_dialog.py`
  - `cbpos/ui/dialogs/database_setup_dialog.py`
  - `cbpos/ui/dialogs/manager_override_dialog.py`
  - `cbpos/ui/dialogs/setup_wizard.py`
  - `cbpos/ui/dialogs/text_viewer_dialog.py`
- **State overlays (3)**
  - `cbpos/ui/network_schema_gate.py`
  - `cbpos/ui/startup_splash.py`
  - `cbpos/ui/widgets/side_menu.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization remains pending Tasks 8-10 |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | pending Task 5 |
| Final Phase 10B delta | mandatory before approval |

<!-- task-2-surface-baseline:end -->


## U0-SHELL-001 — Global support is exposed only through the Sales side menu

- **Risk:** R3 — UX ownership and discoverability.
- **State:** provisional; owner disposition required after visual/journey evidence.
- **Evidence:**
  - `SideMenu` always creates the Help & About tile (`cbpos/ui/widgets/side_menu.py:274-278`).
  - `MainWindow` connects only that signal to `AboutDialog` (`cbpos/ui/main_window.py:111`, `322-331`).
  - Management and Settings contain no About/support destination.
  - `AboutDialog` owns documentation, feedback, update, legal, source, version, and branding actions (`cbpos/ui/dialogs/about_dialog.py:41-319`).
- **Concrete scenario:** a user working in Management or Settings needs the user guide, version, legal notice, or problem-report link. They must leave that surface, return to Sales, open its side menu, and choose Help & About. A global support surface is therefore presented as a checkout action rather than application-level information.
- **Important relocation constraint:** Help & About is currently available regardless of role, while the Settings toolbar button is hidden when `PermissionService.can_open_settings(user)` is false (`cbpos/ui/widgets/side_menu.py:478-497`). Moving the only entry point behind the current Settings permission gate would remove support/legal access from cashiers and other restricted users.
- **Do not merge with F1:** Sales owns F1 and opens the Sales shortcut list (`cbpos/ui/views/sales_view.py:598-602`, `2518-2524`). That contextual keyboard path solves a different task and must remain fast and keyboard-accessible.

### Proposed acceptance criteria for the owner-approved map

1. Application support/about remains discoverable by keyboard and mouse from outside the checkout task.
2. Every authenticated role retains access to version, legal, documentation, and feedback information; access does not depend on administrative Settings permissions.
3. Sales F1 continues to open Sales shortcuts without first opening Settings or About.
4. Existing `AboutDialog` actions and safe external-link handling are reused; no second About implementation is created.
5. Dark/light and EN/SI/TA evidence at 1366×768 confirms the chosen placement and text expansion.

## Verified non-findings

- `ShortcutsHelpDialog` is contextual Sales help, not a duplicate `AboutDialog`.
- `HelpIconButton` plus `GuideDialog` is field-level guidance, not another global support implementation.
