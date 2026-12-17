# Settings Issues

> **Audit status:** Settings shell, System update entry point, Hardware/Admin Tools paths, and dark/light EN/SI/TA primary-state matrix traced against `69fd64a` with final Phase 10B delta verified against `e6bb35c` (`ad021bc`, PR `#1048`).
> **Evidence limits:** no physical printer, drawer, scanner, Windows execution, or PostgreSQL/multi-machine run was performed.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 17 visible/stale classification records and 1 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Navigation roots (1)**
  - `cbpos/ui/views/settings_view.py`
- **Direct views (10)**
  - `cbpos/ui/views/admin_tools_view.py`
  - `cbpos/ui/views/payment_methods_view.py`
  - `cbpos/ui/views/settings_pages/document.py`
  - `cbpos/ui/views/settings_pages/features.py`
  - `cbpos/ui/views/settings_pages/hardware.py`
  - `cbpos/ui/views/settings_pages/network.py`
  - `cbpos/ui/views/settings_pages/receipt.py`
  - `cbpos/ui/views/settings_pages/sales_tax.py`
  - `cbpos/ui/views/settings_pages/shop_info.py`
  - `cbpos/ui/views/settings_pages/system.py`
- **Modal surfaces (5)**
  - `cbpos/ui/dialogs/guide_dialog.py`
  - `cbpos/ui/dialogs/log_detail_dialog.py`
  - `cbpos/ui/dialogs/payment_method_dialog.py`
  - `cbpos/ui/dialogs/sync_pairing_dialog.py`
  - `cbpos/ui/dialogs/update_dialog.py`
- **Reusable controls (1)**
  - `cbpos/ui/views/settings_pages/base.py`
- **Workers/adapters (1)**
  - `cbpos/ui/views/settings_pages/__init__.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | complete for deterministic primary-state matrix; 4 receipt-preview cells record `U0-SETTINGS-003` |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded; `U0-SETTINGS-001` merged in PR `#1048`) |

<!-- task-2-surface-baseline:end -->

## Responsibility-cluster evidence

- `AdminToolsView` has database/catalog, log-browser, hardware-diagnostic, and shared update-controller clusters. They are tab-level presentation seams, but each worker attempt must keep one button/status/terminal-result owner; this is the root seam for `U0-SETTINGS-001`.
- `NetworkPage` has settings-form, database-setup, terminal-pairing, sync-test, and terminal-registry clusters. Schema/create/stamp/upgrade/migration ordering belongs behind the existing service/controller boundary; its synchronous setup orchestration is the root seam for `U0-SETTINGS-002`.
- The two findings are not merged: one is a worker-attempt lifecycle defect in Admin Tools, while the other is absent asynchronous orchestration for Network setup. Multiple update and hardware entry points continue to share existing deep implementations rather than forming additional defects.
- Representative tests and the complete state/dependency/do-not-split contracts are in `../UI_ARCHITECTURE_MAP.md`.

## U0-SETTINGS-001 — A diagnostic timeout allows a second hardware test while the first still runs

- **Risk:** R2 — important correctness and recovery defect *(merged on `main` via PR `#1048` at `ad021bc`; `#1043` stays `OPEN` with `ready-for-human` for hardware verification)*.
- **State:** fixed on `main` by PR `#1048` (`ad021bc4a13fddf8a3cfe27c38440f6833b9632`, `tests/ui/shell/test_worker_rerun.py` green at `e6bb35c`); `#1043` keeps `ready-for-human` until physical printer/cash-drawer verification on Windows.
- **Affected paths:** Admin Tools test printer and test cash drawer.
- **Evidence:**
  - Each click creates and starts a new unparented `PrinterTestWorker` or `DrawerTestWorker` and stores only the newest worker reference (`cbpos/ui/views/admin_tools_view.py:936-947`, `964-975`).
  - After 15 seconds, the timeout handler re-enables the corresponding action when that worker is still running; it does not stop or wait for the worker (`cbpos/ui/views/admin_tools_view.py:949-956`, `977-984`).
  - The worker can still be blocked in `HardwareTestService`, which owns the driver open/test/disconnect sequence (`cbpos/core/services/hardware_test_service.py:60-119`).
  - With 10 ms service doubles and no hardware contact, the actual `PrinterTestWorker` lifecycle measured 14.432 ms median / 16.109 ms p95 and `DrawerTestWorker` measured 13.931 ms / 23.491 ms (`../PERFORMANCE_BASELINE.md`). These rows validate worker completion tracking only; they do not exercise the 15-second timeout or a driver.
- **Concrete scenario:** a printer connection remains blocked beyond 15 seconds. Admin Tools reports a timeout and re-enables Test Printer. The user clicks again. A second worker starts against the same printer while the first operation and its eventual result are still live. The drawer path has the same behavior.
- **Wrong behavior:** overlapping device operations are permitted, the single worker reference no longer describes all active work, and a late result can overwrite the status of the newer attempt.

### Smallest repair acceptance criteria

1. One printer test and one drawer test can have at most one in-flight operation per Admin Tools view.
2. A presentation timeout cannot make the action start another worker while the original worker is running.
3. If cancellation is introduced, the implementation waits for safe worker termination before replacement; otherwise the action stays disabled until the terminal signal.
4. A late result is associated with its originating attempt and cannot replace a newer attempt's status.
5. A focused Qt test uses a controllable long-running fake worker: advance through the 15-second timeout, click again, and prove only one worker was started. Cover printer and drawer paths.
6. No claim of physical-hardware success is made without owner-supplied evidence.

## U0-SETTINGS-002 — Network setup performs blocking database and authentication work on the UI thread

- **Risk:** R2 — important responsiveness and recovery defect.
- **State:** confirmed by caller trace; 50 ms safe-double models produced 65.717–68.931 ms median Qt heartbeat gaps across the five operations. Real PostgreSQL/migration/PIN latency and focused repair regressions remain required.
- **Affected paths:** Network connection test, schema inspection, SQLite→PostgreSQL copy, Start Empty, and Make Main PC & Update.
- **Evidence:**
  - Button clicks call `_test_connection()`, `_on_copy_data_clicked()`, `_on_start_empty_clicked()`, and `_on_make_main_update_clicked()` directly (`cbpos/ui/views/settings_pages/network.py:240-282`).
  - `_test_connection()` calls blocking `Database.test_connection()` synchronously after one `QApplication.processEvents()` (`network.py:893-939`); the database adapter opens a real connection and runs `SELECT 1` (`cbpos/core/database.py:94-140`).
  - The success path immediately performs remote schema inspection through `SchemaMigrationService` and SQLAlchemy (`network.py:941-1023`).
  - Copy Data calls the complete table-by-table migration synchronously while only showing an indeterminate `QProgressDialog` (`network.py:1139-1214`; `cbpos/core/services/migration_service.py:97-236`).
  - Start Empty runs PIN authentication, SQLAlchemy `create_all`, Alembic stamping, and owner writes synchronously (`network.py:1031-1070`). Make Main PC likewise authenticates and runs the locked Alembic upgrade synchronously (`network.py:1072-1108`).
  - The same page already uses `SyncTestWorker` for its sync-server test (`network.py:1363-1383`), proving an established asynchronous adapter exists for blocking checks.
  - Five deliberate 50 ms safe doubles at the traced Network seams measured 65.717–68.931 ms median Qt heartbeat gaps (`../PERFORMANCE_BASELINE.md`; `../evidence/performance_baseline.json`). These are event-loop shape models, not PostgreSQL, migration, or bcrypt latency measurements.
- **Concrete scenario:** the PostgreSQL host is slow or unreachable, or a shop database contains many rows. The user clicks Test Connection or Copy Data. The main Qt event loop enters the network/database operation; painting, keyboard input, cancellation, and other window events stop until the call returns. The displayed progress dialog cannot remain responsive because the migration itself runs on that same thread.
- **Wrong behavior:** a settings workflow can make the entire POS appear hung during an unbounded connection attempt, schema operation, bcrypt PIN check, or full data copy.

### Smallest repair acceptance criteria

1. Network connection, schema inspection, data copy, schema creation/stamping/upgrading, and PIN verification execute outside the Qt UI thread.
2. UI code gathers inputs and handles signals only; SQLAlchemy/Alembic orchestration moves behind a service/controller seam rather than another view helper.
3. Only one setup operation can run at a time. Relevant controls remain disabled until one terminal success/failure/cancel result is handled.
4. Workers never read or mutate widgets and return detached result data without credentials.
5. Focused Qt regressions replace each blocking adapter with a controllable wait, prove a UI-thread timer still fires, and assert the adapter ran outside `threading.main_thread()`.
6. PostgreSQL and Windows behavior remain explicitly unverified until their required environments run.

## U0-SETTINGS-003 — Sinhala and Tamil receipt-preview rows overlap

- **Risk:** R2 — important localized receipt-configuration defect.
- **State:** confirmed in four dark/light Sinhala/Tamil primary-state captures; English preview rows remain readable.
- **Affected path:** Settings → Receipts preview at 1366×768.
- **Evidence:**
  - `ReceiptPreviewWidget._render_command()` rasterizes localized text and inserts each image into a centered `<div>` with `line-height:0` and automatic image height (`cbpos/ui/widgets/receipt_preview_widget.py:226-237`).
  - Successive Sinhala and Tamil item-description and amount rows overprint one another in both themes, while the English HTML path remains readable.
  - The affected manifest cells are `settings_receipts/{dark,light}/{si,ta}` in `../evidence/screenshot_manifest.json`.
  - A GitHub issue-title/body search found adjacent preview-width and renderer work (#325 and #326) but no exact issue for localized preview-row overlap.
- **Wrong behavior:** shop owners cannot read or validate localized receipt content in the configuration preview.

### Smallest repair acceptance criteria

1. Every rasterized localized row reserves its full vertical extent before the next row is laid out; no text or amount line overlaps another.
2. English, Sinhala, and Tamil previews remain readable in both themes at the release viewport and for existing receipt width/font presets.
3. The preview continues to use the real `ReceiptBuilder` output and does not introduce a second receipt-layout implementation.
4. A focused preview regression renders representative consecutive Sinhala and Tamil rows and proves non-overlapping block geometry; final glyph and sentence flow remain a human visual-review gate.

## Repeated update and hardware entry-point disposition

This trace did **not** find duplicate deep implementations:

- startup, About, System Settings, and Admin Tools update checks all use `check_for_updates_async()` and `UpdateService`;
- Settings Hardware and Admin Tools printer/drawer tests both use `PrinterTestWorker` / `DrawerTestWorker`, `HardwareTestService`, and the shared feedback mapper;
- Settings Hardware intentionally tests unsaved on-screen values, while Admin Tools intentionally tests saved configuration and adds scanner timing diagnostics.

The owner-approved map may remove redundant destinations, but it should reuse these existing seams rather than create replacement services.
