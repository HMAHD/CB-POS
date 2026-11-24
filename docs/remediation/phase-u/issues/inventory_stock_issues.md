# Inventory and Stock Control Issues

> **Audit status:** reachability, ownership, permission exposure, and lifecycle seams classified against product code `69fd64a`.
> **Evidence limits:** journeys, visual states, measured performance, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 14 visible/stale classification records and 0 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (3)**
  - `cbpos/ui/views/inventory_view.py`
  - `cbpos/ui/views/reorder_view.py`
  - `cbpos/ui/views/stock_take_view.py`
- **Modal surfaces (9)**
  - `cbpos/ui/dialogs/category_manager.py`
  - `cbpos/ui/dialogs/csv_import_dialog.py`
  - `cbpos/ui/dialogs/label_preview_dialog.py`
  - `cbpos/ui/dialogs/label_print_dialog.py`
  - `cbpos/ui/dialogs/product_editor.py`
  - `cbpos/ui/dialogs/stock_adjustment_dialog.py`
  - `cbpos/ui/dialogs/stock_count_report_dialog.py`
  - `cbpos/ui/dialogs/stock_history_dialog.py`
  - `cbpos/ui/dialogs/unit_manager.py`
- **Unreachable/stale candidates (2)**
  - `cbpos/ui/dialogs/category_dialog.py`
  - `cbpos/ui/dialogs/category_tree_dialog.py`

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

- `ProductEditor` couples one optimistic product/version snapshot across general, inventory/pricing/unit/serial, composition, image, warranty, aggregate save, and stock/cost actions. Its natural presentation seams must not become partial product commits or duplicate `InventoryService` rules.
- `StockTakeView` couples one active count and item model across barcode/count entry, draft/finalize/approve/void, variance totals, and history resume/discard. `StockCountService` remains the sole stock-movement and lifecycle authority.
- Representative regressions cover Product Editor price/concurrency/warranty/batch/conversion behavior and Stock Take scan/editor/lifecycle/variance/history behavior. The full cluster contracts and test-surface references are in `../UI_ARCHITECTURE_MAP.md`.

No repeated root-cause defect is asserted from these cluster boundaries alone; journey/performance and retrospective invariant evidence remain required.

## Evidence-backed findings

No finding is recorded from reachability alone. Any stale candidate above remains a re-baseline and disposition input, not a deletion recommendation.
