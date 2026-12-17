# Phase U.0 — UI Architecture and Ownership Map

> **Status:** final Phase 10B delta complete for #1041 against final `main` `e6bb35c` (product merge `d6879a4`, PR `#1039`; hardware timeout fix `ad021bc`, PR `#1048`; provisional baseline `69fd64a`).
> **Scope:** all 167 UI modules (delta `+2` modals, `+1` dashboard worker, `9` modified UI files), navigation roots, dialog callers, reusable/state surfaces, workers/adapters, language/theme callback ownership, and stale-candidate rechecks.

## Verified top-level flow

```text
main.py
└── MainWindow (owns the application QStackedWidget)
    ├── LoginView ──login_success──> SalesView
    ├── SalesView
    │   ├── SideMenu ──> ManagementView
    │   ├── SideMenu ──> SettingsView
    │   ├── SideMenu ──> ManagementView / Documents
    │   ├── SideMenu ──> AboutDialog
    │   └── F1 ──> ShortcutsHelpDialog
    ├── ManagementView
    │   └── lazy, permission-filtered feature stack
    └── SettingsView
        └── eager, permission-filtered settings/tool stack
```

`MainWindow` constructs all four top-level views once and owns their lifetime (`cbpos/ui/main_window.py:92-136`). Login propagates the user to Sales, Management, and Settings before showing Sales (`cbpos/ui/main_window.py:165-192`). The Sales side menu emits navigation intent; `MainWindow` performs the actual top-level switch (`cbpos/ui/main_window.py:99-134`, `302-341`).

## Shell ownership and lifecycle

| Surface | Constructed / owned by | Permission exposure | Refresh / activation behavior |
|---|---|---|---|
| `LoginView` | Eagerly by `MainWindow` | No logged-in user yet | Top-level stack entry |
| `SalesView` | Eagerly by `MainWindow`; owns `SideMenu` | Reached after successful login | Long-lived for the application session; owns POS shortcuts and modal workflow entry points |
| `SideMenu` | `SalesView`; signals consumed by `MainWindow` | Management and Settings buttons use `PermissionService.can_open_*`; warranty also follows its feature flag | User/permission state is refreshed at login/logout; active highlighting clears when hidden |
| `ManagementView` | Eagerly by `MainWindow` | Side-menu entry appears if at least one management tab is allowed; individual tabs use `MANAGEMENT_TAB_PERMISSIONS` | Child views are lazy. `switch_tab()` and `showEvent()` call the shared `activate()` seam |
| `SettingsView` | Eagerly by `MainWindow` | Side-menu entry appears if at least one settings page is allowed; individual pages use `SETTINGS_PAGE_PERMISSIONS` | All pages are eager. Config pages load once during construction and after explicit discard; no Settings-wide `activate()` dispatch exists |
| Modal dialogs | Their initiating view/dialog | The caller owns the permission gate unless the called service also enforces one | Normally constructed per use and destroyed after `exec()` returns |

The visibility maps are centralized in `cbpos/core/constants/permissions.py` and evaluated by `PermissionService.management_tabs()` / `settings_pages()` (`cbpos/core/services/permission_service.py:89-122`). Service-boundary mutation enforcement is audited separately in `RETROSPECTIVE_INTEGRITY_AUDIT.md`.

### Management destinations

`ManagementView` creates a child only on first visit, stores it in `_view_widgets`, sets the current user where required, and then dispatches `activate()` (`cbpos/ui/views/management_view.py:236-328`).

| Index | Destination | Construction | Navigation gate |
|---:|---|---|---|
| 0 | Dashboard | lazy | `dashboard` permission map |
| 1 | Inventory | lazy | `inventory` permission map |
| 2 | Purchasing | lazy | `purchasing` permission map |
| 3 | Credit Book | lazy; feature-filtered | `credit_book` permission map |
| 4 | Reports | lazy | `reports` permission map |
| 5 | Documents | lazy; also directly reachable from Sales menu | `documents` permission map |
| 6 | Users | lazy | `users` permission map |
| 7 | Price Lists | lazy | `pricelists` permission map |
| 8 | Promotions | lazy | `promotions` permission map |
| 9 | Stock Take | lazy | `stock_take` permission map |
| 10 | Reorder | lazy; can route to Purchasing | `reorder` permission map |
| 11 | Warranty Policies | lazy; feature-filtered | `warranty` permission map |

`ManagementView.showEvent()` reactivates the current child when the user returns from another top-level surface (`cbpos/ui/views/management_view.py:417-429`).

### Settings destinations

`SettingsView` constructs seven config pages and four operational pages during application startup (`cbpos/ui/views/settings_view.py:91-188`). The config pages participate in one Settings-wide load/validate/save transaction; the operational pages save independently.

| Index | Destination | Ownership / lifecycle | Navigation gate |
|---:|---|---|---|
| 0 | Shop Information | eager config page | `shop_info` |
| 1 | Sales & Tax | eager config page | `sales_tax` |
| 2 | Documents | eager config page | `documents` |
| 3 | Hardware | eager config page | `hardware` |
| 4 | Receipts | eager config page | `receipt` |
| 5 | System | eager config page; owns one update-check entry point | `system` |
| 6 | Network | eager config page | `network` |
| 7 | Payment Methods | eager operational view in a scroll area | `payment_methods` |
| 8 | Data Safety | eager operational view in a scroll area | `data_safety` |
| 9 | Admin Tools | eager operational view in a scroll area; owns update and diagnostic entry points | `admin_tools` |
| 10 | Features | eager operational page in a scroll area | `features` |

Settings keeps edits across page switches and saves all seven config pages together (`cbpos/ui/views/settings_view.py:338-350`, `470-574`). Leaving through the Settings header's POS or Logout actions checks for unsaved changes. A successful save emits `close_requested`, and `MainWindow` returns to the last non-Settings top-level surface.

## Sales responsibility cluster

The largest view is not treated as defective because it has 2,639 lines (up from 2,530 lines after `#926` `BatchPickerModal` and expired-batch override integration). Method/caller tracing shows that it currently coordinates ten distinct areas: screen/layout lifecycle; barcode/scale/search input; cart rendering; autosave/recovery; customer state; checkout and post-sale completion; held bills/session exit/multi-order state; cart mutations/discounts/serials/batches; operational dialog launchers; and printer/cash-drawer feedback. The detailed line-to-seam map is in `issues/sales_issues.md`.

Most business rules already sit behind core services, so arbitrary file splitting would only add shallow pass-through modules. One execution defect remains confirmed: normal payment and Quick Pay call the database-writing `TransactionService.process_sale()` synchronously from Qt handlers (`U0-SALES-001`, R2).

## Purchasing responsibility cluster

`PurchaseView` contains four independently navigable jobs: supplier management, GRN composition/receipt, GRN history, and supplier payables, plus cross-cutting feature-state and activation reload logic. The line-to-seam map is in `issues/purchasing_issues.md`; this evidence supports screen-level ownership decisions later, not an automatic four-file split.

All four jobs currently call database-backed services synchronously from activation, input, or click handlers. The highest-risk mutation is `PurchaseService.receive_goods()` during GRN commit; payables search also reloads all suppliers for every filter invocation. This root cause is recorded as R2 `U0-PURCHASE-001`. `PurchaseService.receive_goods()` should remain the atomic domain seam even if UI orchestration moves to a worker/controller.

## Help, About, and contextual guidance

### Entry points and ownership

| Entry point | Current owner | Destination | Scope |
|---|---|---|---|
| Sales side-menu “Help & About” | `SideMenu` signal, handled by `MainWindow` | `AboutDialog` | Branding, version, user guide, feedback, update check, legal notices, source link |
| F1 | `SalesView` | `ShortcutsHelpDialog` | Sales keyboard shortcuts only |
| Field info icon | Individual settings page through `HelpIconButton` | Tooltip or `GuideDialog` | Contextual help for the field currently being edited |

The global About/support dialog is instantiated by `MainWindow`, but its only visible trigger is the Sales side menu (`cbpos/ui/widgets/side_menu.py:274-278`, `cbpos/ui/main_window.py:111`, `322-331`). No About/support destination exists in the Management or Settings navigation. A user already in either surface must return to Sales and open its side menu to reach documentation, feedback, legal information, or version details. This confirms the owner’s placement concern; disposition remains an owner decision after the full journey/visual audit.

F1 is a separate, useful contextual path declared by `SalesView` and opens only the Sales shortcut list (`cbpos/ui/views/sales_view.py:598-602`, `2518-2524`). Moving the global About/support destination must not remove or repurpose this Sales help path. `HelpIconButton` and `GuideDialog` are local guidance seams and are not duplicates of About or F1.

## Update checking

### Verified entry points

| Entry point | Mode | UI owner |
|---|---|---|
| Deferred startup check (`main.py:627-639`) | silent, after 3 seconds when enabled | application startup |
| About → Check for updates | manual, reports all outcomes | `AboutDialog` |
| Settings → System → Updates | manual, reports all outcomes | `SystemPage` |
| Settings → Admin Tools header | manual, reports all outcomes | `AdminToolsView` |

All four entry points share the same implementation seam:

```text
caller
└── check_for_updates_async()          cbpos/ui/dialogs/update_dialog.py
    └── _CheckThread
        └── UpdateService.check_for_update()
            └── remote manifest request + version decision
```

`check_for_updates_async()` owns process-wide in-flight deduplication, button state, translated outcome dialogs, and the `_CheckThread` lifecycle (`cbpos/ui/dialogs/update_dialog.py:261-339`). `UpdateService` owns the blocking network request and version rules (`cbpos/core/services/update_service.py:50-100`). Installer download is likewise run in `_DownloadThread`, not on the UI thread.

**Disposition of the duplication concern:** four entry points and three manual buttons are confirmed, but duplicate network/version/error implementations are not. They are thin adapters over one shared asynchronous controller and one service. U.0 should decide which manual destinations are useful; it should not create another update module.

Windows installer launch has only code/test evidence in this pass. No Windows installation was performed.

## Hardware diagnostics

### Verified entry points

| Entry point | Purpose | Target values |
|---|---|---|
| Sales no-printer notice | Routes to Settings → Hardware | configuration/recovery path |
| Settings → Hardware | Configure printers, drawer, paper, and scale; test printer/drawer | current on-screen values, including unsaved edits |
| Settings → Admin Tools → Hardware | Inspect saved printer details; test printer/drawer; test scanner keystroke timing | saved printer settings |

The receipt-printer and drawer paths share these seams:

```text
HardwarePage / AdminToolsView
└── PrinterTestWorker / DrawerTestWorker    cbpos/ui/workers.py
    └── HardwareTestService                 cbpos/core/services/hardware_test_service.py
        └── ESCPOSDriver

result
└── hardware_test_feedback.py               shared translation + status styling
```

`HardwareTestService` owns target resolution, driver connection, test commands, error classification, disconnect, and detached result data (`cbpos/core/services/hardware_test_service.py:38-168`). The workers keep device I/O off the UI thread (`cbpos/ui/workers.py:296-360`). Both UI surfaces use the shared feedback mapper. Settings passes its unsaved on-screen target; Admin Tools intentionally passes no override and reports/tests saved configuration.

**Disposition of the duplication concern:** two diagnostic surfaces are confirmed, but printer/drawer probing rules and result mapping are already shared. Admin Tools also contains scanner timing diagnostics, which Settings Hardware does not. Consolidation, if approved, should remove redundant entry points or UI orchestration rather than replace the service/worker seams.

**PR `#1048` (`ad021bc`) resolved the Admin Tools timeout lifecycle defect (`U0-SETTINGS-001`):** after its 15-second presentation timeout, Admin Tools keeps the printer/drawer action disabled until the still-running `QThread` emits its terminal signal and correlates attempts by token, preventing overlapping device operations against the same hardware. Physical printer, drawer, scanner, and Windows behavior remain unverified (`#1043` stays open with `ready-for-human`).

## Network setup seam

The static direct-database flag in the inventory is a confirmed architecture defect, not merely an import anomaly. `NetworkPage` directly coordinates remote connection checks, schema inspection, SQLAlchemy table creation, Alembic stamping/upgrades, full SQLite→PostgreSQL migration, and PIN authentication (`cbpos/ui/views/settings_pages/network.py:893-1214`). These methods are connected directly to button clicks and run synchronously on the Qt UI thread.

The page already uses `SyncTestWorker` for its sync-server check (`network.py:1363-1383`), but the heavier PostgreSQL setup operations have no worker/controller seam. `QApplication.processEvents()` before a blocking call and an indeterminate progress dialog do not keep the event loop responsive during the call. This root cause is recorded as R2 `U0-SETTINGS-002` in `issues/settings_issues.md`.

The eventual repair should keep connection/schema/migration rules in the existing core services, introduce one asynchronous setup controller/worker interface, and leave `NetworkPage` responsible only for input, progress, and result presentation. No replacement database implementation is needed.

## Oversized responsibility-cluster map

The inventory has ten files at or above 1,000 lines. The tables below classify responsibilities because of concrete entry points, state coupling, service/worker boundaries, and tests—not because a line threshold proves a defect. “Natural seams” are evidence for later design; they are not automatic extraction instructions.

<!-- task-3-cluster:cbpos/ui/dialogs/product_editor.py:start -->
### Product Editor (`cbpos/ui/dialogs/product_editor.py`)

| Contract facet | Evidence |
|---|---|
| Entry point / clusters | `InventoryView.open_add_dialog()` and `open_edit_dialog()` construct one modal. It coordinates general identity, inventory/pricing/unit/serial/batch settings, bundle composition, image selection, warranty policy/preview, the aggregate save, and explicit stock/cost adjustment actions (`product_editor.py` grew from 1,287 to 1,333 lines for `#926`). |
| Owned state | One refreshed `product`, optimistic `loaded_version`, image path, category/supplier collections, and cross-tab widgets. Item type, weighted state, feature flags, and selected policies enable or constrain fields in other tabs. |
| Service / worker dependencies | `InventoryService` owns create/update/concurrency, stock and cost; category, supplier, unit, warranty, auth/permission, config, and feature services supply choices and gates. No worker seam exists; constructor loaders and save run synchronously. |
| Representative test surfaces | `test_auto_generate_barcodes.py`, `test_product_editor_price_fields.py`, `test_product_editor_inventory_responsive.py`, `test_warranty_ui.py`, `test_feature_gating_ui.py`, `test_unit_conversion_ui.py`, plus inventory-service concurrency/cost domain tests. |
| Shared mutable state | The same product/version and item-type choices feed inventory, composition, conversion, serial, and warranty validation before one save. A post-save stock/cost adjustment targets that same persisted identity. |
| Natural seams | Choice/data loading; each tab’s presentation and local validation; image handling; warranty preview; the aggregate form-to-command mapper. These can be tested independently without inventing new domain services. |
| Do not split | Keep one optimistic product mutation and domain validation path in `InventoryService`; do not let tab presenters commit partial product state, duplicate feature rules, or separate item-type constraints from the aggregate save. |

<!-- task-3-cluster:cbpos/ui/dialogs/product_editor.py:end -->

<!-- task-3-cluster:cbpos/ui/views/admin_tools_view.py:start -->
### Admin Tools (`cbpos/ui/views/admin_tools_view.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Eager Settings destination with four orchestration groups: update check/header; database info, integrity, catalog reload and path actions; error-log filter/page/detail/export/clear; printer/drawer/scanner diagnostics (`admin_tools_view.py` 1,122 lines after PR `#1048`). |
| Owned state | Current log result/page selection, database/status labels, scanner keystroke buffer/timing, and printer/drawer/integrity/catalog worker references plus per-attempt timeout/token state. `showEvent()` refreshes database, logs, and saved printer configuration. |
| Service / worker dependencies | `ConfigService`, `ErrorLogService`, `MaintenanceService`, `HardwareTestService`; shared integrity/catalog/printer/drawer workers; shared update controller and hardware feedback mapper. |
| Representative test surfaces | `test_admin_tools_integrity_check_button.py`, `test_admin_tools_reload_catalog.py`, `test_admin_tools_improvements.py`, `test_admin_tools_hardware_config_hint.py`, `test_hardware_test_feedback.py`, `test_worker_rerun.py`, and trilingual/table-format tests. |
| Shared mutable state | Tab-local state is mostly independent, but worker references, buttons, status labels, and timeout callbacks jointly define each operation’s single in-flight lifecycle. Refresh-on-show reads saved—not unsaved Hardware-page—configuration. |
| Natural seams | Database diagnostics, log browser, and hardware diagnostics are separate tab presenters; update checking already delegates to the shared controller. |
| Do not split | Preserve one terminal-result owner per worker attempt (enforced by PR `#1048` fix for `U0-SETTINGS-001`); do not duplicate hardware probing/feedback or update logic. |

<!-- task-3-cluster:cbpos/ui/views/admin_tools_view.py:end -->

<!-- task-3-cluster:cbpos/ui/views/credit_book_view.py:start -->
### Credit Book (`cbpos/ui/views/credit_book_view.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Lazy Management destination. It owns customer list/search/context navigation; selected-customer header/actions; date presets and ledger reload; range/closing-balance explanation; payment, statement, balance/points adjustment, and customer edit/add dialogs (`credit_book_view.py:67-93`, `99-842`, `846-1187`). |
| Owned state | `selected_customer`, list/detail stack position, `_showing_all_dates`, active date range/preset, current rows, and displayed opening/closing balance context. |
| Service / worker dependencies | `CustomerService`, `CustomerCreditService`, config and formatting helpers; dialogs delegate payment/credit/loyalty/customer mutations. No long-running worker seam is currently owned here. |
| Representative test surfaces | Context-menu/open-shortcut, loyalty display/adjustment, ledger All/range-hint, empty-state, formatting/alignment, translation, and UI-attribute tests under `tests/ui/customers/` and `tests/ui/shell/`. |
| Shared mutable state | The selected customer drives header, actions, date filter, ledger and statement. Visible-range totals must remain distinguishable from the customer’s full balance. |
| Natural seams | Customer list presenter; selected-customer/ledger presenter; mutation/dialog launchers. The date-range model is a shared contract between ledger query, hint and summary. |
| Do not split | Do not let a visual subview invent balances or ledger semantics; retain service-owned credit mutations and keep full-balance versus filtered-range reconciliation explicit. |

<!-- task-3-cluster:cbpos/ui/views/credit_book_view.py:end -->

<!-- task-3-cluster:cbpos/ui/views/document_view.py:start -->
### Document Browser (`cbpos/ui/views/document_view.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Lazy Management destination and direct Sales-menu route. It owns filters/pagination; list selection and master-detail rendering; status/action eligibility; correlated asynchronous reprint feedback; refund, proforma conversion, void and transfer workflows (`document_view.py:93-111`, `113-885`, `887-1215`). |
| Owned state | `current_doc`, page/total count, detail-panel selection, and the current reprint job ID plus document labels used to associate one global print result with its initiating action. |
| Service / worker dependencies | `DocumentBrowserService`, sale/refund/proforma/transaction/user/tax/config services; `PrintWorker` and receipt builders/reprint service; permission override helpers and dialogs. |
| Representative test surfaces | Document layout/refund/void/transfer, derived-status guards, correlated print-job lifetime, no-printer/timing, proforma naming, unit-conversion row coherence, translation/status-pill and table-format tests. |
| Shared mutable state | The selected detached document snapshot determines detail content and which actions are legal. Reprint state must remain correlated even if selection changes while a job is in flight. |
| Natural seams | Query/filter/page model; detail renderer; action-policy presenter; print-job adapter; individual mutation launchers. |
| Do not split | Keep status-derived action guards consistent with the displayed snapshot and domain service checks; retain print job correlation and never let a stale/global result claim success for another document. |

<!-- task-3-cluster:cbpos/ui/views/document_view.py:end -->

<!-- task-3-cluster:cbpos/ui/views/purchase_view.py:start -->
### Purchasing (`cbpos/ui/views/purchase_view.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Lazy Management destination with supplier management, GRN composition/PO prefill/receipt (including `#926` batch/expiry columns), GRN history, supplier payables, and feature/activation orchestration (`purchase_view.py` grew from 2,038 to 2,270 lines; detailed line map in `issues/purchasing_issues.md`). |
| Owned state | Current user; supplier/history/payable models and selections; editable GRN rows, supplier/reference/date, linked PO, totals and unit-conversion column schema; active payable supplier/date range. |
| Service / worker dependencies | Supplier, product, inventory, purchase-order, purchase, and supplier-payable services plus permission override and dialogs. Database-backed loads and `PurchaseService.receive_goods()` currently have no worker boundary (`U0-PURCHASE-001`). |
| Representative test surfaces | Supplier CRUD/read-only, GRN integrity/discrepancy/product search/history, payable range/negative balances, reorder→GRN prefill, unit conversion, permission override and empty-state tests. |
| Shared mutable state | One GRN grid combines unit-conversion snapshots, PO discrepancy, supplier/date/reference and authoritative totals. Feature-mode rebuilds must preserve or explicitly discard user-entered rows. |
| Natural seams | Supplier list/editor; GRN command builder/presenter; history browser; payable list/ledger; feature-schema adapter. |
| Do not split | `PurchaseService.receive_goods()` remains the atomic stock/AVCO/payable/document transaction; workers receive immutable `GrnRequest` data, and UI presenters must not recreate conversion, discrepancy or payable rules. |

<!-- task-3-cluster:cbpos/ui/views/purchase_view.py:end -->

<!-- task-3-cluster:cbpos/ui/views/sales_view.py:start -->
### Sales (`cbpos/ui/views/sales_view.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Eager primary POS view owning screen/layout lifecycle; barcode/scale/search; cart rendering and mutation; autosave/recovery; customer state; checkout/finalization; held bills/session/multi-order state; operational dialogs (including `#926` `BatchPickerModal` and expired-batch override); print/cash-drawer feedback (`sales_view.py` grew from 2,530 to 2,639 lines; detailed line map in `issues/sales_issues.md`). |
| Owned state | User/session, `CartService` cart and selected customer, search mode/input, autosave generation/timers/worker/retry state, current order, undo state, and in-flight checkout/dialog/feedback coordination. |
| Service / worker dependencies | Cart, autosave, customer, product, payment, transaction, tax, shift, suspended-bill, receipt/print/peripheral, serial/warranty and feature/config services; autocomplete/autosave workers and global print signals. |
| Representative test surfaces | Checkout/Quick Pay/error tests; autosave/recovery/concurrency/lifecycle; barcode/scale/search/focus; cart mutation/permission/serial/discount; customer-state, printer/drawer, price-board, shift, layout, trilingual and theme tests. |
| Shared mutable state | Cart, customer, autosave generation and order identity cross nearly every cluster. Checkout success must invalidate the exact autosave generation only after the atomic sale succeeds; cancellation/failure must preserve recoverable state. |
| Natural seams | Input adapter; cart presenter; autosave controller; checkout command/result controller; session/order controller; operational action launchers. Existing services already own most business rules. |
| Do not split | Preserve one cart/customer/order truth, autosave CAS ordering, and `TransactionService.process_sale()` atomicity. Any async checkout must pass immutable data and return detached results without moving receipt/peripheral ordering into the worker (`U0-SALES-001`). |

<!-- task-3-cluster:cbpos/ui/views/sales_view.py:end -->

<!-- task-3-cluster:cbpos/ui/views/settings_pages/network.py:start -->
### Network Settings (`cbpos/ui/views/settings_pages/network.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Eager Settings config page with form load/validate/save; standalone/network DB-mode guidance and switching; connection/schema/create/upgrade/migration workflows; main/terminal sync mode, pairing, connection test and terminal registry management (`network.py:42-1576`). |
| Owned state | Settings form values and mode-dependent cards; pending DB-mode confirmation/config summary; sync-test worker/button state; paired-main and registered-terminal presentation. Credentials remain input/config data, not evidence output. |
| Service / worker dependencies | Config/auth/database setup, schema migration, data migration, sync-terminal and theme services; SQLAlchemy/Alembic adapters; `SyncTestWorker` for only the sync-server check. |
| Representative test surfaces | LAN-sync/runtime i18n, mode icon, terminal ID validation/normalization, settings package/reset/form alignment, pairing cards and contextual help tests. Blocking PostgreSQL setup paths lack focused worker/liveness tests. |
| Shared mutable state | DB mode, PostgreSQL config and schema-owner decisions feed validation, summary, migration and final restart/switch behavior. Terminal mode, identity, pairing and registry actions share current sync configuration. |
| Natural seams | Settings form adapter; database setup command/controller; terminal pairing controller; terminal registry presenter; local guidance. Core services already own schema/migration rules. |
| Do not split | Keep schema inspection/create/stamp/upgrade/migration ordering behind one service/controller boundary, never expose/log credentials, and allow only one operation with one terminal result. Moving blocking work off-thread must not duplicate database logic (`U0-SETTINGS-002`). |

<!-- task-3-cluster:cbpos/ui/views/settings_pages/network.py:end -->

<!-- task-3-cluster:cbpos/ui/views/stock_take_view.py:start -->
### Stock Take (`cbpos/ui/views/stock_take_view.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Lazy Management destination with item model/count editor; new-count product/category/barcode/batch entry; draft/finalize/approve/void lifecycle; variance totals; history/open/resume/discard/context actions; translation/theme repaint (`stock_take_view.py` 1,226 lines after `#926`). |
| Owned state | `current_stock_count`, actor, item model/edit focus, category/note inputs, `_net_meaning`, selected tab/history row, and visible totals/action state. |
| Service / worker dependencies | `StockCountService`, product/category services, format/theme helpers and report dialog. Operations are synchronous; domain service owns draft/finalize/apply/void transitions and stock movements. |
| Representative test surfaces | Counted editor and scan-to-count keyboard flow; history actions/resume/discard; reset after void/approve; draft messaging; variance totals; empty states; table/status/translation/formatting tests. Domain stock-invariant tests cover conservation. |
| Shared mutable state | Active count identity and item model drive stats, save/finalize/approve/void actions. History resume can replace the active form; discarding the loaded draft must reset it coherently. |
| Natural seams | Item model/delegate; count-entry presenter; lifecycle command controller; variance presenter; history browser. |
| Do not split | Preserve `StockCountService` as the sole stock-movement/approval seam; never calculate authoritative variance or apply stock independently in the UI, and keep active-count identity coherent across form/history transitions. |

<!-- task-3-cluster:cbpos/ui/views/stock_take_view.py:end -->

<!-- task-3-cluster:cbpos/ui/views/warranty_claims_board_view.py:start -->
### Warranty Claims Board (`cbpos/ui/views/warranty_claims_board_view.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | Dashboard/modal entry creates a master-detail board. It owns debounced search/status filtering, table/detail/action state, inspection/status transitions, supplier RMA dispatch/return/outcome, resolution/rejection/void/collection, and slip/PDF actions (`warranty_claims_board_view.py:57-1001`). |
| Owned state | Detached `_claims`, `_selected_claim`, 250 ms search timer, filter/search widgets, detail/action state and short-lived artifact workers/dialogs. |
| Service / worker dependencies | Warranty claim/auth/product/supplier services and DTOs; claim receipt builder, print worker, PDF/export workers, and lifecycle dialogs. |
| Representative test surfaces | `tests/ui/test_warranty_claims_ui.py` covers board selection/layout, supplier columns/filter and dialog flows; domain warranty-claim transition, supplier RMA, reporting/reminder and sync tests cover lifecycle truth. |
| Shared mutable state | Selected detached claim controls detail and legal action buttons; each successful mutation must reload/reselect current truth before another action. Supplier and resolution transitions share the same claim state machine. |
| Natural seams | Query/list presenter; detail/action policy presenter; transition command adapter; supplier-RMA adapter; artifact/print adapter; modal wrapper. |
| Do not split | `WarrantyClaimService` remains the permission/audit/state-transition authority. UI action availability cannot replace service validation; workers must use detached data and late results must not act on a newly selected claim. |

<!-- task-3-cluster:cbpos/ui/views/warranty_claims_board_view.py:end -->

<!-- task-3-cluster:cbpos/ui/workers.py:start -->
### Shared UI Workers (`cbpos/ui/workers.py`)

| Contract facet | Evidence |
|---|---|
| Entry points / clusters | One process registry plus bounded adapters for import; backup/restore/verify/vacuum; hardware tests; export/report print/email; autocomplete/label loading; sync/catalog; PIN checks; tax/warranty artifacts; and cart autosave (`workers.py:37-1084`). |
| Owned state | `_BackgroundJobs._running` is the process-level strong-reference set. Each worker owns immutable/scalar request data and emits detached result/error values; view-local buttons and stale-result policy remain with callers. |
| Service / worker dependencies | Each adapter invokes its existing service. `start_background_job()` owns start/strong-reference/finish cleanup; `wait_for_background_jobs()` owns bounded exit waiting and safe C++ handoff for still-running threads. |
| Representative test surfaces | `test_report_jobs_outlive_view.py`, report print/email thread tests, scheduler auto-report tests, Sales autosave concurrency/lifecycle tests, hardware feedback/rerun tests, plus feature-specific worker callers. |
| Shared mutable state | Only the registry is shared across worker families. Individual jobs must not share widgets or SQLAlchemy sessions; caller-owned request IDs/generations distinguish stale results. |
| Natural seams | Worker families can live near their feature when that reduces coupling, while the small lifetime registry remains shared. Common result DTOs belong with services, not a base QThread hierarchy. |
| Do not split | Preserve the registry’s strong-reference and exit semantics; never parent a potentially view-outliving job to that view, read widgets from `run()`, reuse a UI-thread session, or perform Qt painting outside the main thread. |

<!-- task-3-cluster:cbpos/ui/workers.py:end -->

## Final-SHA Delta (`69fd64a` -> `e6bb35c`)

- **PR `#1048` (`ad021bc`):** `AdminToolsView` (`1,122` lines) now retains per-attempt tokens and keeps printer/drawer test actions disabled while the originating `QThread` is live (`U0-SETTINGS-001` fixed; physical hardware still unverified).
- **PR `#1039` (`d6879a4`, `#926`):** added two thin modals (`BatchPickerModal` in `cbpos/ui/dialogs/batch_picker.py` owned by `SalesView`; `ExpiringBatchesDialog` in `cbpos/ui/dialogs/expiring_batches_dialog.py` owned by `DashboardView`), added unparented `_ExpiringBatchesWorker` (`start_background_job` lifetime in `DashboardView`, now `994` lines — still `< 1,000`), moved `ManagerOverrideDialog` expired-batch warning styling to QSS `#LblOverrideWarning`, and extended `ProductEditor`, `StockAdjustmentDialog`, `PurchaseView`, `SalesView`, and `StockTakeView` with `BatchService` delegation. None added direct SQLAlchemy session logic in UI views.

## Current seam assessment

| Concern | Evidence-based status |
|---|---|
| Large view responsibilities | All ten ≥1,000-line candidates (`DashboardView` remains `994` lines) have uniform responsibility-cluster contracts grounded in state/dependency/test evidence. Extraction decisions are constrained by `ISSUE_RECONCILIATION.md`. |
| Scattered top-level ownership | Shell and all 167 module ownership/lifecycle rows are classified. |
| Help/About placement | Confirmed navigation gap (`U0-SHELL-001`, R3): global support is only exposed through the Sales side menu; F1 is separate Sales context help. |
| Update duplication | Multiple entry points, one shared controller/service; no duplicate deep implementation found. |
| Hardware duplication | Two UI contexts, one service/worker/feedback stack; no duplicate device rules found. PR `#1048` fixed `U0-SETTINGS-001`; physical device verification remains open on `#1043`. |
| UI-thread blocking | Update network/download and printer/drawer tests use QThreads. Remaining confirmed blocking seams are Network setup (`U0-SETTINGS-002`), Sales checkout/Quick Pay (`U0-SALES-001`), and Purchasing loads/GRN commit (`U0-PURCHASE-001`). |

## Completion status

- Service-level mutation permission and invariant tracing is recorded in `RETROSPECTIVE_INTEGRITY_AUDIT.md`.
- Final-SHA delta against `e6bb35c` (`d6879a4`) is complete, pending only owner approval of the final issue map (and merge approval for open PR `#1049` fixing `U0-SHELL-002`).
