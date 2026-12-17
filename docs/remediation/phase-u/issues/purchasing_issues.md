# Purchasing Issues

> **Audit status:** Purchasing responsibility, activation, journey, visual states, local SQLite timing/query counts, and GRN synchronous-call shape traced against `69fd64a` with final Phase 10B delta verified against `e6bb35c` (`d6879a4`, PR `#1039`).
> **Evidence limits:** actual GRN commit latency, PostgreSQL contention, and larger-history scaling remain unverified.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 4 visible/stale classification records and 0 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (1)**
  - `cbpos/ui/views/purchase_view.py`
- **Modal surfaces (3)**
  - `cbpos/ui/dialogs/grn_detail_dialog.py`
  - `cbpos/ui/dialogs/supplier_dialog.py`
  - `cbpos/ui/dialogs/supplier_payment_dialog.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | measured locally: first entry 166.679 ms / 6 queries; repeat activation 6.042 ms / 2 queries; GRN commit uses a safe-double stall model |
| Loading, empty, validation, error, denied, cancel, success, re-entry | Task 4 supplier/GRN/payables journey passed in the local widget environment |
| Dark/light and EN/SI/TA at 1366×768 | Task 5 primary-state matrix complete |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded; `#926` GRN batch columns noted) |

<!-- task-2-surface-baseline:end -->

The uniform Task 3 contract in `../UI_ARCHITECTURE_MAP.md` adds Purchasing-owned mutable state, service/worker dependencies, representative test surfaces, natural seams, and do-not-split constraints to the detailed line map below. It groups activation/search/commit blocking under one missing asynchronous orchestration seam while preserving `PurchaseService.receive_goods()` as the atomic stock/AVCO/payable/document boundary.

## Responsibility trace

`PurchaseView` grew from 2,038 to 2,270 lines at `e6bb35c` (`#926` batch/expiry GRN columns) and currently owns four full screens inside one tab set. Phase 10B.4 `#926` screenshot review also recorded Tamil light-mode 10-column GRN horizontal scrolling (feeding narrowed `#968`) and low light-theme remove-line icon contrast (feeding `#974`). Retrospective integrity audit confirms `PurchaseService.receive_goods()` atomicity and confirms `SupplierPayableService.record_payment()` (`cbpos/core/services/supplier_payable_service.py:23-70`) still rejects `amount > supplier.current_payable` and lacks `payment_date` (`#969`):

| Area | Responsibilities | Representative lines |
|---|---|---|
| Suppliers | list, add, edit, deactivate, permission/read-only state | `purchase_view.py:360-417`, `773-887` |
| New GRN | supplier/product selection, editable lines, unit conversion, PO prefill, discrepancy confirmation, receive-goods commit | `419-540`, `889-1346` |
| GRN history | filters, model replacement, empty state, detail dialog | `542-618`, `739-771` |
| Payables | supplier list/search, detail header, ledger ranges, payment, adjustment | `1350-1929` |
| Cross-cutting | translation, activation reload, unit-conversion feature-state rebuild | `620-737`, `1931-2038` |

These are real responsibility seams, unlike a split based only on line count. They also align with the provisional Phase U purchasing hypotheses, but U.0 has not approved those implementations.

## U0-PURCHASE-001 — Purchasing loads and commits database work synchronously on the Qt UI thread

- **Risk:** R2 — important responsiveness and recovery defect.
- **State:** synchronous paths confirmed; local activation timing/query counts and a 50 ms GRN safe-double stall model recorded. Actual SQLite/PostgreSQL mutation latency and focused repair regressions remain required.
- **Affected paths:** tab activation, supplier search/CRUD, GRN history, product/open-order loading, GRN commit, payable list/detail/ledger/payment/adjustment.
- **Evidence:**
  - `on_activated()` directly reloads the visible tab through service calls (`cbpos/ui/views/purchase_view.py:2025-2038`).
  - Supplier, history, product, order, and payable loaders call database-backed services synchronously (`purchase_view.py:739-775`, `889-914`, `1138-1183`, `1596-1742`).
  - Payables search calls `SupplierService.get_all_suppliers()` again for each filter invocation before filtering in memory (`purchase_view.py:1601-1611`).
  - `commit_grn()` performs a discrepancy query and then executes the atomic `PurchaseService.receive_goods()` transaction directly in the click handler (`purchase_view.py:1189-1346`).
  - Local first entry measured 166.679 ms median with 6 statements; repeat activation measured 6.042 ms with 2 statements. A deliberate 50 ms GRN service double measured a 68.244 ms median / 71.441 ms p95 heartbeat gap (`../PERFORMANCE_BASELINE.md`). The safe double proves blocking shape, not real GRN latency.
- **Concrete scenario:** the shop uses network PostgreSQL and a query or row lock is slow. Entering Purchasing, switching tabs, typing in payable search, or confirming a GRN keeps the Qt event loop inside the service call. The window cannot repaint or accept keyboard/mouse input until it returns.
- **Wrong behavior:** a routine navigation/search action or stock-receipt commit can make the whole POS appear hung, with no responsive loading/committing state and no stale-result protection.

### Smallest repair acceptance criteria

1. Database-backed tab loading and GRN/payable mutations execute outside the Qt UI thread.
2. Each tab exposes loading, empty, error, permission-denied, success, cancellation/re-entry states as applicable; stale results from a previous tab/request are ignored.
3. Only one GRN commit can run at a time. The worker receives an immutable `GrnRequest`, never widgets, and returns detached result data.
4. Permission approval and discrepancy confirmation remain explicit; `PurchaseService.receive_goods()` remains the single atomic stock/payable/document seam.
5. Payable text filtering does not issue an unbounded database query per keystroke; reuse the loaded result or debounce one cancellable request.
6. Focused Qt regressions use controllable delayed services, prove a UI timer still fires, and assert database adapters ran outside `threading.main_thread()` for activation and commit paths.
7. PostgreSQL contention behavior is not claimed until the integration environment runs.
