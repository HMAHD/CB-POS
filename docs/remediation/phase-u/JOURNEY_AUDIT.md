# Phase U.0: Keyboard and Mouse Journey Audit

> **Status:** complete at provisional product baseline `69fd64a` with final Phase 10B delta verified at `e6bb35c` (`d6879a4`, PR `#1039`) and `ad021bc` (PR `#1048`) for #1041.
> **Scope:** documentation and evidence only. No product-code repair is included on this branch.
> **Interaction model:** keyboard-first and mouse-friendly. Touch-only behavior is outside Phase U scope.
> **Terminal-state rule:** each required journey is `passed`, `finding`, or `blocked — <specific evidence needed>`. A blocked physical boundary is not treated as application success.

## Method and environment

The audit combined three evidence layers:

1. **Actual entrypoint launch.** `uv run python main.py` opened the real first-run `SetupWizard` on macOS. The first shop-information field had initial focus and all step-one controls were visible. The durable capture is [evidence/setup_wizard_live.jpg](evidence/setup_wizard_live.jpg).
2. **Real-widget interaction at the release viewport.** A disposable seeded SQLite database, real `QApplication`, `MainWindow`, Login, Sales, Management, and Settings surfaces were driven at exactly 1366×768 using `QTest` keyboard and mouse events. The run completed with 50 checkpoints. Structured evidence is in [evidence/journey_audit.json](evidence/journey_audit.json), with the row-major visual record in [evidence/journey_contact_sheet.jpg](evidence/journey_contact_sheet.jpg).
3. **Focused regressions for destructive, asynchronous, and hard-to-repeat states.** Twenty-eight existing UI files covering setup, shifts, Sales, autosave, refund/reprint, customer credit, inventory/import, purchasing, stock count, reports, data safety, Settings, permissions, and warranty passed: **229 passed** in 32.90 seconds.

The live run used English and the dark theme. Task 5 owns the full dark/light and EN/SI/TA visual matrix. Admin and Cashier were exercised live. Manager behavior was supplemented by the current permission map and focused UI tests rather than a separate live login.

### Evidence limits

- QTest delivers events inside Qt. It does not prove physical USB HID scanner delivery, macOS/Windows OS event routing, or Accessibility automation. macOS rejected the attempted external automation with `osascript is not allowed assistive access`.
- No physical receipt printer, cash drawer, barcode scanner, or scale was attached.
- No Windows installer/update environment was present.
- No PostgreSQL server or second machine was present.
- Dialog entry, validation, cancellation, thread hand-off, and safe fallback may still be verified without claiming the absent device or environment succeeded.

## Required journey status

Contact-sheet cells refer to [evidence/journey_contact_sheet.jpg](evidence/journey_contact_sheet.jpg).

| ID | Required journey | Primary roles | Status | Evidence | Finding IDs |
|---|---|---|---|---|---|
| J01 | First-run/setup and login | Admin, Manager, Cashier | finding | Actual `main.py` Setup Wizard capture; cells 1–6; setup-focused tests; fresh official seed exits 1 | U0-SHELL-002 |
| J02 | Shift start and close | Admin, Cashier | passed | Cells 3, 5, 7; start, management, close, and force-close focused tests | — |
| J03 | Scan/search/add/edit cart | Cashier | blocked — physical scanner and OS-level HID delivery evidence needed | Cells 8–11 verify Qt input, exact barcode match, quantity, keyboard, and mouse behavior | — |
| J04 | Normal payment and Quick Pay | Cashier | passed | Cells 12–13; payment and Quick Pay focused tests; no peripheral-success claim | — |
| J05 | Cancellation, held bill, autosave recovery | Cashier | finding | Cells 14–22; full autosave dialog at [evidence/j05_autosave_recovery.png](evidence/j05_autosave_recovery.png) | U0-SALES-002 |
| J06 | History, reprint, refund | Admin, Manager, Cashier | blocked — physical receipt-printer output evidence needed | Cells 23–25; refund and reprint UI/thread tests pass | — |
| J07 | Customer and credit payment | Admin, Manager, Cashier | passed | Cells 26–27; keyboard customer and Credit Book focused tests | — |
| J08 | Inventory, product, category, stock adjustment, import | Admin, Manager | passed | Cells 28–33; adjustment, CSV import, cancellation, and validation tests | — |
| J09 | Supplier, GRN, payables, supplier payment | Admin, Manager | passed | Cells 34–35; all four tabs plus supplier form; GRN integrity and reorder-prefill tests | — |
| J10 | Stock count and reorder | Admin, Manager | passed | Cells 36–37; scan-to-count and draft/history action tests | — |
| J11 | Reports, filters, export, print | Admin, Manager | blocked — physical printer and owner-selected external export destination evidence needed | Cell 38; filter and print/email worker tests pass | — |
| J12 | Backup, restore, maintenance | Admin | passed | Cells 41 and 50; temporary-path backup/restore safety tests | — |
| J13 | Settings, hardware, network, update | Admin | blocked — physical hardware, PostgreSQL/multi-machine, and Windows update evidence needed | Cells 42–44; hardware feedback and network validation tests | — |
| J14 | Users, roles, permissions | Admin | passed | Cells 39 and 48; Cashier exposure gate; screen-access and role-manager tests | — |
| J15 | Warranty lookup, intake, resolve | Admin, Manager, Cashier | passed | Cells 40 and 45; lookup and claim-board focused tests | — |
| J16 | Logout and session expiry | Admin, Manager, Cashier | passed | Cells 46–49; mouse sign-out, Cashier re-entry, production watchdog signal | — |

## Journey matrix

| ID | Start state | Keyboard path and focus | Mouse path | State coverage | Completion, re-entry, or recovery | Durable evidence |
|---|---|---|---|---|---|---|
| J01 | No database for entrypoint capture; seeded login database for role flows | Setup opened with Shop Name focused. Login opened with PIN focused. Invalid PIN remained on Login; Cashier and Admin PIN entry continued through mandatory shift handling. | Visible keypad clear/digits and login action were exercised during the walkthrough. | Initial, focus, invalid credentials, validation, success, first-shift branch. | Login re-entry succeeded, but demo initialization fails before first-run completion. | Setup capture; cells 1–6; U0-SHELL-002. |
| J02 | Cashier and Admin had no active `TERM-01` shift | PIN Return opened the non-dismissable blind-count Start Shift flow; Start Shift was accepted. | Shift tile opened the management dialog and its seeded summary/actions. | Mandatory state, keyboard focus, cancellation-resistant start, seeded summary, close/force-close regressions. | Both roles reached Sales only after shift start; focused close tests passed. | Cells 3, 5, 7. |
| J03 | Empty Sales cart with barcode/search focused | Exact barcode plus Return opened Quantity; default quantity was accepted; F4 edited the selected line. | Visible Qty action opened the same line editor and was cancelled. | Empty cart, exact-match branch, focused input, validation surface, cancellation, success. | One visible cart line appeared and remained editable. | Cells 8–11. |
| J04 | One seeded item in cart | F5 opened normal payment and cancellation preserved the cart. F12 completed a cash Quick Pay. | Payment methods and tender controls were visible and operable. | Validation surface, cancellation, success, post-sale empty state, peripheral warning. | Sale success cleared cart/customer state. Receipt/drawer success was not claimed. | Cells 12–13. |
| J05 | One fresh item after Quick Pay | The production autosave debounce persisted the item. Simulated abrupt in-memory loss opened Recovery; keyboard Continue restored it. F6 held and F7 recalled it. Delete from normal search focus did nothing. | Visible Void opened confirmation; cancel preserved the cart. | Destructive confirmation, cancellation, persistence, success, re-entry, recovery, shortcut failure. | Autosave consumed the recovery row; hold cleared; recall restored. | Cells 14–22; U0-SALES-002. |
| J06 | Seeded sales history | Side-menu entry points preserved the normal search focus on return. | History, Reprint, and Refund dialogs opened and cancelled without mutation. | Search/results, empty preview, validation controls, cancellation, asynchronous print boundary. | Re-entry returned to Sales. Actual paper output remains blocked. | Cells 23–25. |
| J07 | Seeded customers with balances | Keyboard activated Management then Credit Book. Existing tests cover customer-search arrow/Enter flow. | Receive Payment opened customer, amount, method, reference, validation, and cancel controls. | Search, selection, balance display, validation, cancellation, permission exposure. | Cancel preserved customer and ledger state. | Cells 26–27. |
| J08 | Seeded catalogue | Management navigation reached Inventory. | Product editor, category hierarchy, stock adjustment for a stock-bearing product, CSV workflow, and platform picker all opened and cancelled. | Loading, search/pagination, service/stock distinction, validation, cancellation, file boundary. | No mutation occurred; focused import/adjustment tests passed. | Cells 28–33. |
| J09 | Seeded suppliers, GRNs, and payables | Keyboard opened Purchasing and traversed Suppliers, New GRN, History, and Payables tabs. | Supplier Add opened and cancelled. | Tab activation, seeded/empty states, supplier validation, GRN integrity, cancellation. | Focused GRN and reorder-prefill regressions passed. | Cells 34–35. |
| J10 | Seeded stock and reorder thresholds | Keyboard opened Reorder. | Stock Count opened current count, variance, lifecycle actions, and history. | Empty/count states, scan-to-count, draft, history, resume/discard, reorder decision state. | Focused count/history tests passed without changing the live audit database. | Cells 36–37. |
| J11 | Registered report catalogue | Report navigation opened the catalogue/filter/results split. | Visible filter, export, print, and email controls were inspected. | Initial/empty results, filter validation, loading/thread ownership, print/email boundary. | Focused worker tests passed; physical print and external destination remain blocked. | Cell 38. |
| J12 | Seeded standalone database with no shop backup password | Settings keyboard navigation reached Data Safety. | Backup/restore/maintenance controls rendered; close-time auto-backup warned instead of writing an unreadable archive. | List loading, validation, refusal, temporary-path backup/restore, close-time recovery safety. | Temporary-path safety tests passed; live close warning was dismissed cleanly. | Cells 41 and 50. |
| J13 | Admin Settings access | Keyboard activated Hardware, Network, and Admin Tools pages. | Controls for printer, paper, drawer, scale, database mode, pairing, sync, diagnostics, and update were inspected. | Validation and safe UI feedback covered; environment-dependent success remains blocked. | No hardware/network/update success claim. | Cells 42–44. |
| J14 | Admin Users surface, then Cashier session | Keyboard opened Users/Roles; focused tests cover role and screen-access rules. | Cashier side-menu exposure was inspected after re-login. | Role list, permission exposure, denied/hidden navigation, re-entry. | Cashier did not gain Admin-only destinations. | Cells 39 and 48. |
| J15 | Seeded policies, warranties, and claims | F9 opened Warranty Lookup from Sales. | Warranty board and lookup/search/intake entry rendered. | Seeded, empty-detail, search, intake, resolve/RMA controls, cancellation. | Focused lookup and claim lifecycle tests passed. | Cells 40 and 45. |
| J16 | Admin then Cashier authenticated sessions | Production watchdog `session_expired` signal returned the app to Login with PIN focus. | Side-menu Sign Out returned to Login; Cashier login succeeded afterward. | Open-cart preservation seam, logout, re-entry, role reset, timeout recovery. | Both explicit logout and expiry ended at Login. | Cells 46–49. |

## Cross-journey state coverage

| Required state | Evidence |
|---|---|
| Initial/focus order | Login PIN, Setup Shop Name, Sales barcode/search, and modal default controls are recorded in the JSON and cells 1, 3, 8, 12, and 15. |
| Validation/error | Invalid PIN (cell 2), setup seed failure (U0-SHELL-002), payment/import/refund controls, and missing backup password (cell 50). |
| Loading/empty | Quick Pay cart reset (cell 13), stock/reorder/report empty states (cells 36–38), plus focused worker and empty-state tests. |
| Permission-denied/exposure | Cashier side-menu gate (cell 48) plus `test_screen_access_by_permission.py`. Service-boundary mutation authorization is recorded in `RETROSPECTIVE_INTEGRITY_AUDIT.md`. |
| Cancellation | Payment, Void, History/Reprint/Refund, product/category/adjustment/import, supplier, warranty, and native file-picker cancellation paths. |
| Success | Login/shift start, cart add/edit, Quick Pay, autosave restore, hold/recall, logout, and watchdog expiry. |
| Re-entry/reload | Cashier re-login, Management/Settings activation, Credit Book, held-bill recall, and autosave restore. |
| Recovery | Power-cut autosave recovery (cells 15–16) and backup-password fail-closed warning (cell 50). |

## Findings from this task

### U0-SHELL-002: First-run demo initialization and documented reseeding fail

- **Risk:** R1 release blocker. A new non-technical owner who selects demo data cannot complete that setup path.
- **Fresh database reproduction:** `PYTHONPATH=. uv run python scripts/seed.py` exits 1 at `scripts/seed.py:176` with `UNIQUE constraint failed: feature_flags.name`.
- **Populated demo reproduction:** running the same documented reset command against its own populated demo exits 1 at `scripts/seed.py:84` with `FOREIGN KEY constraint failed` while executing `DROP TABLE warranties`.
- **Root seam:** `DatabaseSetupService.create_demo_database()` delegates directly to `seed_data()`. The seed first adds grocery preset `FeatureFlag` objects, then calls `session.get()` before those pending rows have been flushed, so overlapping implemented flags are added again. Its reset path also calls `Base.metadata.drop_all()` while SQLite foreign keys are enabled and seeded warranty references exist.
- **Existing issue search:** no exact open or closed issue matched either failure. Closed #833 concerns destructive setup detection and does not cover these two seed failures.
- **Canonical detail and repair acceptance:** [issues/shell_support_issues.md](issues/shell_support_issues.md#u0-shell-002--first-run-demo-initialization-and-documented-reseeding-fail).

### U0-SALES-002: Advertised Delete-to-Void does not fire from normal cashier focus

- **Risk:** R2 keyboard-flow correctness.
- **Reproduction:** with one selected cart line and normal focus in barcode/search, pressing Delete opened no confirmation and left the cart unchanged. Clicking the visible Void action immediately opened the confirmation and cancellation preserved the cart.
- **Root seam:** `SalesView.setup_shortcuts()` registers a window `QShortcut(Delete)` to `void_bill()`, but the focused `QLineEdit` consumes Delete as an edit key before that shortcut activates.
- **Existing issue search:** no exact issue matched. Closed #218 is related to cart context-menu keyboard access, but its accepted implementation deliberately leaves Delete owned by whole-bill Void and therefore does not cover the focused-search failure.
- **Full-resolution evidence:** [evidence/j05_delete_shortcut_focus.png](evidence/j05_delete_shortcut_focus.png).
- **Canonical detail and repair acceptance:** [issues/sales_issues.md](issues/sales_issues.md#u0-sales-002--advertised-delete-to-void-does-not-fire-from-normal-cashier-focus).

## Verification commands

```text
QT_QPA_PLATFORM=offscreen PYTHONPATH=. uv run python \
  .superpowers/sdd/2026-11-23-phase-u-u0-discovery/task-4-qtest-live.py
# PASS: 50 live checkpoints recorded at 1366x768

QT_QPA_PLATFORM=offscreen uv run python -m pytest -q -n auto <28 focused UI files>
# 229 passed, 43 warnings in 32.90s
```

The warnings were 42 Alembic path-separator deprecations and one Python SQLite datetime-adapter deprecation. They did not change the focused test result and are not converted into UI findings here.

## Final-SHA Delta (`69fd64a` -> `e6bb35c`)

- **J01 (`U0-SHELL-002`):** Confirmed still reproducible on `main` `e6bb35c`. The root fix (`scripts/seed.py` feature-flag merge + SQLite FK reset guard) and regression tests (`tests/domain/test_database_setup_service.py`) are isolated on branch `fix/phase-u-demo-seed-reset` (`77257f3`, open PR `#1049`, awaiting owner merge approval).
- **Admin Tools hardware diagnostics (`U0-SETTINGS-001`):** Fixed in PR `#1048` (`ad021bc`). Timeout no longer re-enables overlapping printer/drawer workers while the originating `QThread` is live; verified on `e6bb35c` by `tests/ui/shell/test_worker_rerun.py`. Physical printer/drawer hardware verification remains open on `#1043` (`ready-for-human`).
- **Batch & Expiry UI journeys (`#926`, PR `#1039` `d6879a4`):** Added POS conflicting-MRP / expired-batch picker modal (`BatchPickerModal`), manager override dialog warning (`ManagerOverrideDialog`), GRN batch/expiry entry (`PurchaseView`), batch stock adjustments (`StockAdjustmentDialog`), per-batch stock takes (`StockTakeView`), product batch tracking toggle (`ProductEditor`), and Dashboard expiring-batches tile & modal (`ExpiringBatchesDialog` / `_ExpiringBatchesWorker`). Exercised by `tests/ui/test_batch_ui.py` at `e6bb35c`.
- **Unchanged journeys:** J02–J16 (`U0-SALES-002` Delete-to-Void blocked from focused barcode/search input) and service/DB mutation authorization boundaries (recorded in `RETROSPECTIVE_INTEGRITY_AUDIT.md`) remain unchanged on `e6bb35c`. Physical scanner/printer/drawer/scale, Windows OS delivery, and PostgreSQL deployment remain unverified.
