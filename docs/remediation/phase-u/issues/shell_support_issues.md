# Shell and Support Issues

> **Audit status:** top-level Help/About, first-run, login/logout, visual matrix, and local construction baseline traced against `69fd64a` with final Phase 10B delta verified against `e6bb35c` (`d6879a4`, PR `#1039`; `ad021bc`, PR `#1048`).
> **Evidence limits:** Windows installed/frozen startup, cold imports, and antivirus/filesystem effects remain unverified. Pending owner merge of CI-green PR `#1049` (`fix/phase-u-demo-seed-reset`, `77257f3`).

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
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | measured locally: `MainWindow` 2495.992 ms median; eager Settings 1077.372 ms; `U0-SHELL-003` recorded |
| Loading, empty, validation, error, denied, cancel, success, re-entry | Task 4 journey audit complete for represented shell states; environment boundaries remain blocked |
| Dark/light and EN/SI/TA at 1366×768 | Task 5 primary-state matrix complete |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded; `U0-SHELL-002` fixed in CI-green PR `#1049`) |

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

## U0-SHELL-002 — First-run demo initialization and documented reseeding fail

- **Risk:** R1 — release-blocking first-run failure *(fixed in CI-green PR `#1049`, awaiting owner merge approval)*.
- **State:** confirmed twice against disposable SQLite databases at `69fd64a` and still reproducible on `e6bb35c`. Root-cause fix and failing-first regression tests (`tests/domain/test_database_setup_service.py`) are isolated on branch `fix/phase-u-demo-seed-reset` (`77257f3`, **PR `#1049`**, all 3 CI jobs green: `Code Quality & Linting`, `PostgreSQL Tests`, `Unit Tests`); awaiting owner merge approval before Phase U implementation starts.
- **Affected paths:** first-run **Load Demo Data**, `DatabaseSetupService.create_demo_database()`, and the documented development reset command `uv run python scripts/seed.py`.
- **Evidence:**
  - `DatabaseSetupService.create_demo_database()` imports and calls `seed_data()` directly (`cbpos/core/services/database_setup_service.py:367-394`).
  - On a fresh database, the official command exits 1 at `scripts/seed.py:176` with `UNIQUE constraint failed: feature_flags.name`.
  - `seed_data()` adds every grocery preset flag as a pending `FeatureFlag`, then calls `session.get(FeatureFlag, flag_name)` before flushing. Overlapping names in `IMPLEMENTED_FEATURES` are therefore added a second time (`scripts/seed.py:165-176`).
  - On the resulting populated demo database, the official reset command exits 1 at `scripts/seed.py:84` with `FOREIGN KEY constraint failed` while executing `DROP TABLE warranties`.
  - SQLite foreign-key enforcement is enabled for every standalone connection (`cbpos/core/database.py:52-60`), while `seed_data()` starts reset with unrestricted `Base.metadata.drop_all()` (`scripts/seed.py:82-90`).
  - The actual `main.py` first-run entrypoint rendered Setup Wizard step one correctly; the durable screenshot is `../evidence/setup_wizard_live.jpg`. The failure occurs in the data-initialization seam, not in initial rendering.
- **Concrete scenario:** a new owner installs CB POS, completes the three setup pages, and chooses demo data to learn the product. Demo creation reaches the shared seed function and fails on duplicate feature flags, so first-run cannot complete through that advertised choice. A developer following the documented reset command against an existing demo database instead receives a foreign-key failure and can be left with a partially dropped schema.
- **Wrong behavior:** one advertised first-run mode is unusable, and the documented recovery/reset path is not repeatable.
- **Existing issue search:** no exact open or closed issue covers either failure. Closed #833 is related to setup safety but covers erroneous “setup needed” detection and destructive wiping, not these seed defects.

### Smallest repair acceptance criteria

1. `DatabaseSetupService.create_demo_database()` completes from a genuinely empty standalone database, applies the chosen admin PIN, stamps Alembic head, and produces exactly one row per feature flag.
2. `uv run python scripts/seed.py` completes from no database and from a database created by the previous successful seed.
3. Reset either completes atomically or fails before dropping any table; it never leaves a partially removed schema.
4. Feature presets and `IMPLEMENTED_FEATURES` are merged by name before persistence rather than relying on reads of pending ORM rows.
5. The populated reset handles the complete current foreign-key graph without weakening normal runtime foreign-key enforcement.
6. A focused regression runs both fresh-create and repeat-reset against temporary SQLite files and verifies users, features, warranties, claims, Alembic head, and the configured admin PIN.
7. Setup Wizard presents a translated actionable error and keeps the user in a recoverable state if database creation still fails for an external reason.

## U0-SHELL-003 — Startup eagerly constructs Management and every Settings page before Login

- **Risk:** R2 — important startup responsiveness defect.
- **State:** confirmed with one warmup plus 10 local offscreen/SQLite construction samples at `69fd64a`; Windows frozen startup remains required.
- **Affected path:** `MainWindow` construction before the Login view is presented.
- **Evidence:**
  - `MainWindow.init_views()` eagerly constructs Login, Sales, Management, and Settings, then selects Login (`cbpos/ui/main_window.py:92-136`).
  - `SettingsView.init_ui()` eagerly constructs seven configuration pages and four operational views (`cbpos/ui/views/settings_view.py:140-174`).
  - `MainWindow` construction measured 2495.992 ms median / 2596.517 ms p95 with 9 SQL statements. Settings alone measured 1077.372 ms / 1243.869 ms with 6 statements (`../PERFORMANCE_BASELINE.md`; `../evidence/performance_baseline.json`).
  - Management's internal children are already lazy because closed #227 repaired that narrower defect. Closed #722 adds truthful splash progress but does not remove eager top-level construction. No exact issue covers lazy top-level Management/Settings ownership.
- **Concrete scenario:** the application has finished schema/setup gates and needs to present Login, but it constructs every administrative Settings page that the unauthenticated user cannot yet reach. On the measured local machine, this keeps startup inside `MainWindow()` for about 2.5 seconds before Login can be presented.
- **Wrong behavior:** startup latency and failure surface include feature trees that are neither visible nor authorized yet.

### Smallest repair acceptance criteria

1. Login can render without constructing Management or Settings; each top-level tree is created once on its first authorized transition.
2. Sales is available immediately after successful login without duplicate construction or lost signal wiring.
3. Lazy creation preserves session watchdog, scanner routing, navigation history, permission propagation, theme/language callbacks, and Settings save signals.
4. A construction failure presents a translated recoverable state and cannot leave the stack pointing at a missing widget.
5. Focused Qt regressions count factories and prove Login construction does not instantiate Management/Settings, while first navigation creates exactly one instance.
6. Repeat measurements use the same runner; Windows installed/frozen startup remains a human gate before closing the repair.

## Verified non-findings

- `ShortcutsHelpDialog` is contextual Sales help, not a duplicate `AboutDialog`.
- `HelpIconButton` plus `GuideDialog` is field-level guidance, not another global support implementation.
