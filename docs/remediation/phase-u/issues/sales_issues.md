# Sales Issues

> **Audit status:** Sales responsibility map, checkout execution path, 1366×768 keyboard/mouse journey, and dark/light EN/SI/TA primary-state matrix completed against `69fd64a` with final Phase 10B delta verified against `e6bb35c` (`d6879a4`, PR `#1039`).
> **Evidence limits:** physical scanner, printer, and drawer behavior plus measured SQLite/PostgreSQL latency remain unverified.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 19 visible/stale classification records and 0 nonvisual support records at final Phase 10B `e6bb35c` (`+1` modal `cbpos/ui/dialogs/batch_picker.py` added by `#926` since `69fd64a`). The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (1)**
  - `cbpos/ui/views/sales_view.py`
- **Embedded surfaces (2)**
  - `cbpos/ui/widgets/action_panel.py`
  - `cbpos/ui/widgets/order_bar.py`
- **Modal surfaces (15)**
  - `cbpos/ui/dialogs/advanced_search_dialog.py`
  - `cbpos/ui/dialogs/autosave_recovery_dialog.py`
  - `cbpos/ui/dialogs/batch_picker.py`
  - `cbpos/ui/dialogs/bill_discount_dialog.py`
  - `cbpos/ui/dialogs/cash_movement_dialog.py`
  - `cbpos/ui/dialogs/discount_dialog.py`
  - `cbpos/ui/dialogs/force_close_shift_dialog.py`
  - `cbpos/ui/dialogs/payment_dialog.py`
  - `cbpos/ui/dialogs/plan_covered_item_chooser_dialog.py`
  - `cbpos/ui/dialogs/quantity_dialog.py`
  - `cbpos/ui/dialogs/serial_entry_dialog.py`
  - `cbpos/ui/dialogs/shift_closing_dialog.py`
  - `cbpos/ui/dialogs/shift_management_dialog.py`
  - `cbpos/ui/dialogs/shortcuts_help_dialog.py`
  - `cbpos/ui/dialogs/stale_shifts_dialog.py`
  - `cbpos/ui/dialogs/start_shift_dialog.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | recorded; measured timing and worker lifetime remain pending Task 6 |
| Loading, empty, validation, error, denied, cancel, success, re-entry | pending journey audit in Task 4 unless a finding below already traces a subset |
| Dark/light and EN/SI/TA at 1366×768 | complete for deterministic primary-state matrix; 3 light-theme cells record `U0-SALES-003` |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded; `+1` `#926` `BatchPickerModal`) |

<!-- task-2-surface-baseline:end -->

The uniform Task 3 contract in `../UI_ARCHITECTURE_MAP.md` adds Sales-owned mutable state, service/worker dependencies, representative test surfaces, natural seams, and do-not-split constraints to the detailed line map below. It groups checkout responsiveness under the one `TransactionService.process_sale()` call seam rather than counting normal payment and Quick Pay as separate defects.

## Responsibility trace

`SalesView` is 2,639 lines at `e6bb35c` (`2,530` at `69fd64a`, growing for `#926` `BatchPickerModal` and expired-batch override), but the finding below comes from execution ownership—not file length. The class currently owns these distinct orchestration areas:

| Responsibility | Representative methods / lines | Existing deep seams |
|---|---|---|
| Screen composition, translation, theme, responsive layout | `init_ui`, `retranslate_ui`, `resizeEvent` (`sales_view.py:160-761`) | shared widgets, `ThemeService` |
| Barcode, scale, search, autocomplete | `process_barcode`, `_add_scale_item`, `setup_autocomplete` (`787-868`, `1590-1646`) | `ProductService`, `ScaleService`, `AutocompleteLoadWorker` |
| Cart rendering and totals | `update_cart_display` (`870-1065`) | `CartService`, `TaxService` |
| Power-cut autosave and recovery | `_schedule_autosave` through `check_autosave_recovery` (`1094-1245`) | `CartAutosaveService`, `CartAutosaveWorker` |
| Customer selection and cart customer state | `select_customer` through `clear_customer` (`1247-1298`) | `CustomerService`, customer dialogs |
| Payment, sale commit, and post-sale completion | `process_payment`, `_finalize_sale`, `quick_pay` (`1300-1413`, `2381-2505`) | `PaymentDialog`, `TransactionService`, receipt/peripheral modules |
| Held bills, session exit, multi-order switching | `hold_bill` through `void_bill`; order methods (`1415-1586`, `2171-2244`) | `SuspendedTransactionService`, autosave seam |
| Cart mutation, permissions, discounts, serials | context menu through serial editing (`1648-2169`) | Cart methods, permission helper, serial dialogs/services |
| Operational dialog launchers | receive payment, reprint, refund, warranty, price board, history, shift (`2235-2341`) | feature dialogs and services |
| Cash drawer and print error feedback | `open_cash_drawer`, `_on_print_error` (`2343-2379`) | `CashDrawerService`, `PrintWorker` |

This establishes natural responsibility clusters for later design. It does not prove that each cluster should become a new file or class. Existing services already hold most business rules; U.0 still needs journey, state, performance, and test-surface evidence before proposing an extraction.

## U0-SALES-001 — Sale commits run synchronously on the Qt UI thread

- **Risk:** R2 — important checkout responsiveness and recovery defect.
- **State:** synchronous path confirmed; a 50 ms safe-double model produced a 67.176 ms median Qt heartbeat gap. Actual SQLite/PostgreSQL commit latency and focused repair regressions remain required.
- **Affected paths:** Payment dialog completion (F5/F10) and Quick Pay (F12).
- **Evidence:**
  - `process_payment()` invokes `TransactionService.process_sale()` directly from the Payment dialog's finish callback (`cbpos/ui/views/sales_view.py:1327-1402`).
  - `quick_pay()` invokes the same service directly from its shortcut handler (`sales_view.py:2440-2505`).
  - `TransactionService.process_sale()` immediately enters `_execute_sale()` (`cbpos/core/services/transaction_service.py:75-114`). `_execute_sale()` opens a database session, queries payment methods and products, takes stock/customer row locks, writes the sale and related history, and commits (`transaction_service.py:583-724`).
  - A deliberate 50 ms service double at this traced synchronous seam measured 56.893 ms action median and a 67.176 ms median / 70.821 ms p95 Qt heartbeat gap (`../PERFORMANCE_BASELINE.md`; `../evidence/performance_baseline.json`). This models event-loop blocking shape only, not real commit latency.
- **Concrete scenario:** a network PostgreSQL connection is slow, another transaction holds a required row lock, or SQLite is temporarily busy. The cashier confirms payment. The Qt event loop remains inside the database transaction, so the payment/POS window cannot repaint or respond until the database call succeeds or fails.
- **Wrong behavior:** the release-critical checkout surface appears hung at the moment payment is committed, with no responsive in-progress state or cancellation-safe failure presentation.

### Smallest repair acceptance criteria

1. Sale persistence executes outside the Qt UI thread for both normal payment and Quick Pay.
2. Only one commit attempt can run at a time; payment/cart controls remain disabled until one terminal result is handled.
3. The worker receives an immutable checkout snapshot and never reads or mutates Qt widgets.
4. Success returns detached sale/receipt data needed by `_finalize_sale`; failure keeps the cart and payment context intact and presents the existing translated error.
5. Existing autosave generation/invalidation, tax-invoice, proforma-conversion, loyalty, serial, warranty, receipt, and cash-drawer ordering invariants remain covered.
6. A focused Qt regression replaces `TransactionService.process_sale` with a controllable wait, proves a Qt timer still fires, and asserts the service ran outside `threading.main_thread()` for both entry points.
7. PostgreSQL contention behavior is not claimed until the integration environment runs.

## U0-SALES-002 — Advertised Delete-to-Void does not fire from normal cashier focus

- **Risk:** R2 — important keyboard-flow correctness defect.
- **State:** confirmed in the real 1366×768 Sales widget with QTest keyboard delivery; visible mouse action parity confirmed.
- **Affected path:** whole-bill Void from the normal cashier state where barcode/search owns focus.
- **Evidence:**
  - `SalesView.setup_shortcuts()` registers `QShortcut(Delete)` on the view and connects it to `void_bill()` (`cbpos/ui/views/sales_view.py:598-623`).
  - The Sales workflow intentionally restores focus to `barcode_input` after operations, so that `QLineEdit` is the normal keyboard start state.
  - With one selected cart row and barcode/search focused, Delete opened no modal and left the cart unchanged. The durable screenshot is `../evidence/j05_delete_shortcut_focus.png`; structured checkpoint 17 is in `../evidence/journey_audit.json`.
  - Clicking `ActionPanel.btn_del` immediately opened the expected whole-bill confirmation; choosing the cancel/default path preserved the cart.
  - Closed #218 is adjacent but not a resolution: it concerned cart context-menu keyboard access, and its accepted code deliberately leaves Delete globally owned by whole-bill Void.
- **Concrete scenario:** a keyboard-first cashier scans an item, leaves focus in the search field as designed, and presses the displayed **Del / Void** shortcut. Qt routes Delete to text editing in the focused line edit, so no void confirmation appears. The cashier must reach for the mouse despite the advertised shortcut.
- **Wrong behavior:** the destructive action itself remains permission-gated and available by mouse, but its documented keyboard path is unavailable from the screen's normal focus state.

### Smallest repair acceptance criteria

1. The advertised whole-bill keyboard action opens the existing permission/confirmation flow from the normal barcode/search focus when the cart is non-empty, or the UI adopts and advertises a non-conflicting keyboard sequence.
2. Ordinary text correction in the search field remains possible; the repair must not turn every Delete used while editing query text into an accidental whole-bill action.
3. Cancellation leaves cart, customer, autosave generation, and focus unchanged except for restoring normal search focus.
4. Confirmation success still passes through `check_permission_with_override()` and the existing autosave invalidation/audit path.
5. Cart context-menu line removal remains a separate explicit action; no focus-dependent key performs two different destructive operations.
6. A focused Qt regression starts with a non-empty cart and `barcode_input` focused, sends the final advertised sequence, observes the confirmation, cancels it, and proves the cart remains intact.

## U0-SALES-003 — The light theme loses the Sales header wordmark

- **Risk:** R3 — visible branding and hierarchy defect.
- **State:** confirmed in all three light-theme primary-state captures; dark-theme contrast is readable.
- **Affected paths:** Sales header in English, Sinhala, and Tamil when the light theme is active.
- **Evidence:**
  - `SalesView.update_logo()` always loads `cbpos/assets/logo/cover_white.png`, independent of the active theme (`cbpos/ui/views/sales_view.py:562-578`).
  - In the light-theme captures, the white **CEYLON BYTES** wordmark blends into the white header while the same asset remains legible on the dark header.
  - The affected manifest cells are `sales/light/en`, `sales/light/si`, and `sales/light/ta` in `../evidence/screenshot_manifest.json`.
  - A GitHub issue-title/body search found adjacent UI work but no exact issue for theme-aware Sales logo contrast.
- **Wrong behavior:** the primary checkout screen loses most of the product wordmark in one supported theme.

### Smallest repair acceptance criteria

1. Sales chooses a theme-appropriate existing logo asset, or gives the current wordmark a readable theme-aware treatment, without changing header geometry.
2. The full logo and wordmark remain legible in all six dark/light and EN/SI/TA release captures at 1366×768.
3. Live theme switching refreshes the logo without reconstructing the Sales view.
4. A focused Qt regression switches themes and proves the selected asset/treatment changes at the existing `update_logo()` seam; final contrast remains a human visual-review gate.
