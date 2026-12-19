# Phase U2 — Post-Phase-U Stabilization, Schema Drift Repair, and UI/UX Polish

> **Agent:** before anything else, read `docs/remediation/RELEASE_PLAN.md` Part 0 (especially §0.2, §0.5, §0.7 UI gate, and §0.12), `DECISIONS.md`, and `PROGRESS.md`.
> This spec was verified against `origin/main` @ `2125eb6a` (`docs/phase-u-exit-gate` @ `3c6cc68c`) on 2026-12-19. Re-verify every `file:line` before editing (§0.1 step 7).

## Phase brief

**Outcome (end state):**
- Pre-release and upgraded databases whose `alembic_version` reached `d5e6f7a8b9c0` across rebased branches have `inventory_logs.synced`, `sync_id_map.origin_db_instance_id`, nullable `audit_logs.user_id`, and warranty indexes reconciled safely on SQLite and PostgreSQL; opening Stock Control or Stock Adjustments never crashes or exposes raw SQL exceptions.
- Modal dialogs and `QMessageBox` / `QFileDialog` / `QColorDialog` alerts never leave a stuck dark scrim over the main window after closing.
- Opening Settings for the first time or collapsing the sidebar does not stall the Qt UI thread for ~1.85 s or trigger macOS `IMKClient Stall detected` warnings.
- `Settings → Features` renders with clean transparent card labels (no `#1E1E1E` dark bar behind titles), reflects built-in and already-active features truthfully on upgraded/demo databases, and consistently gates `SideMenu` Credit Book / Cheque workflows.
- `Settings → Payments` shares the bordered `SURFACE_1` content pane of every other Settings page, and top-left `CB CEYLON BYTES` sidebar logos render with transparent backgrounds.
- Primary green action buttons, `AboutDialog`, `UserView`, and `SideMenu` have consistent white text/icon contrast (pending owner confirmation on Q7), crisp icon-to-label spacing, and zero duplicate `Help & About` tile in the POS hamburger menu.
- First-run `DatabaseSetupDialog`, `CategoryManagerDialog`, and `UnitManagerDialog` use vector `qtawesome` icons (zero emojis in `en.json`/`si.json`/`ta.json`), proper primary/secondary/danger hierarchy, quiet routine saves, inline errors, and till read-only guards.
- Older `ManagementView` screens and tabs adopt `PageHeader` (and `DetailHeader` on Customer Ledger) so every destination shares the same top icon + title + one-line description orientation introduced in Phase U.

**Depends on:** Phase U (`2125eb6a`).
**Unblocks:** Final pre-release QA and public release gate (§1.3).

### Issues (mapping all 12 owner-reported post-Phase-U findings)

| ID | User # | Title | Sev | Size | Batch | Gate |
|---|---|---|---|---|---|---|
| #1078 | #6, #10 | Reconcile `inventory_logs.synced` schema drift, stop eager hidden `StockAdjustmentsTab` load, and translate worker errors | critical | M | U2.1 | agent |
| #1079 | #1 | Fix stuck `ModalDimmer` caused by transient PyQt6 SIP wrapper `id()` churn (or remove backdrop scrim) | high | S | U2.1 | human (`Q5`) |
| #1080 | #11 | Eliminate 1.85 s main-thread stall (`IMKClient Stall detected`) via lazy `SettingsView` pages, signal-blocked `DocumentPage.load`, and cached collapsed logos | medium | M | U2.1 | agent |
| #1081 | #8 | Fix `FeaturesPage` dark label background, reconcile built-in/existing feature flags on upgrade/seed, and close `SideMenu` / `Cheque` gating gaps | high | M | U2.2 | human (`Q6`) |
| #1083 | #7, #9 | Add bordered `#SettingsPaneFrame` to `PaymentMethodsView` and remove dark background on `QLabel#SidebarLogo` | low | S | U2.2 | agent |
| #1082 | #3, #5 | Remove duplicate `SideMenu` Help tile, unify primary green button text/icon contrast, fix `AboutDialog` blue icons, and add button icon-to-text spacing | medium | M | U2.3 | human (`Q7`) |
| #1084 | #2 | Replace `DatabaseSetupDialog` i18n emojis (`📊`, `🎪`) with vector icons and fix `#BtnSave` button hierarchy | medium | S | U2.3 | agent |
| #1085 | #4 | Overhaul `CategoryManagerDialog` and `UnitManagerDialog` UX, QSS alternating rows, quiet saves, status pills, and till read-only guards | medium | M | U2.4 | agent |
| #1086 | #12 | Roll out shared `PageHeader` (icon + title + description) across older `ManagementView` screens and subtabs | medium | M | U2.5 | human (`Q8`) |

> **GitHub issue creation rule (D15 / D38(5) / `PHASE_SPEC_TEMPLATE.md`):** Before starting each batch on a `fix/pu2-b<B>-<slug>` branch from fresh `origin/main`, file (or link) the GitHub issue numbers under Epic `#1040` and replace `PU2-0X` with `#NNNN` in `PROGRESS.md` and this file.

### Subsystem map (read before any batch)

- **Schema & migrations:**
  - `cbpos/core/models/__init__.py:828-848` (`InventoryLog` ORM defines `synced: Mapped[bool]` and `batch_id`).
  - `cbpos/core/services/schema_migration_service.py:80-192` (`SchemaMigrationService.migrate_to_head` only upgrades when `head_rev not in current_revs`).
  - `alembic/versions/d5e6f7a8b9c0_add_supplier_payment_date.py` (current Alembic head).
- **Stock Control & background workers:**
  - `cbpos/ui/views/stock_control_view.py:177-213, 352-372, 475-562` (`StockAdjustmentsTab.__init__` calls `self.load_adjustments()` on line 212 even while hidden behind Tab 0 `Reorder`; `_on_adjustments_loaded` shows raw `error_message` in `QMessageBox.warning`).
  - `cbpos/ui/workers.py:2040-2077` (`StockAdjustmentsLoadWorker` and `AdjustmentProductsLoadWorker` emit `str(e)` directly on failure).
  - Reuse `cbpos/core/utils/error_messages.py` (`translate_error`).
- **Modal dimmer & Qt lifecycle:**
  - `cbpos/ui/widgets/modal_dimmer.py:78-258` (`_IdKeyedDict`, `ModalDimmerManager._on_modal_shown`, `_on_modal_hidden_by_id`).
  - `cbpos/core/utils/destroy_hooks.py:33-69` (`call_on_destroyed` uses `WeakKeyDictionary` keyed by the Python wrapper).
- **Settings shell, FeatureFlags, and logos:**
  - `cbpos/ui/views/settings_view.py:94-192, 490-498` (`SettingsView.init_ui` eagerly instantiates all 11 pages on first open).
  - `cbpos/ui/views/settings_pages/document.py:58-67, 115-142, 156-168` (`DocumentPage.load` triggers `_update_previews()` SQL queries repeatedly via unblocked `textChanged`/`currentIndexChanged`).
  - `cbpos/ui/views/settings_pages/features.py:73-115` (`FeaturesPage` cards; `QLabel#FeatureName` lacks `background: transparent` and mutates `QFont` point size in Python).
  - `cbpos/core/services/feature_flags.py:48-221`, `cbpos/core/constants/features.py:28-198`, `alembic/versions/d6e7f8a9b0c1_add_feature_flags_table.py`, `alembic/versions/e7f8a9b0c1d2_add_autosave_to_suspended_transactions.py:57-77`.
  - `cbpos/ui/views/payment_methods_view.py:195-244` (lacks `QTabWidget::pane` / `#SettingsPaneFrame` border; nests inner `QScrollArea#PMCardScroll` inside `SettingsView._scrollable`).
  - `cbpos/ui/widgets/collapsible_sidebar.py:77-80, 345-379` (`QLabel#SidebarLogo`; loads 6834×4397 30-MP `01.png`/`02.png` uncached on collapse).
- **Buttons, icons, About, SideMenu, Setup, and CRUD dialogs:**
  - `cbpos/ui/styles/tokens.py:16-63`, `cbpos/ui/styles/dark.qss:560-630, 1212-1216, 3412-3438, 5181-5193, 5441-5446`, `cbpos/ui/styles/light.qss` (matching rules).
  - `cbpos/ui/resources/icons.py:80-91` (`Icons.get` defaults `color="white"`, lacks padded button-icon helper).
  - `cbpos/ui/widgets/side_menu.py:246-277, 477-497` (duplicate `btn_help` tile; `btn_receive_payment` missing `Features.CREDIT_BOOK` visibility check).
  - `cbpos/ui/dialogs/about_dialog.py:124-142, 255-279` (`ThemeService.get_accent_color()` paints cyan icons onto green primary buttons; no icon-text gap).
  - `cbpos/ui/views/user_view.py:88-105` (`btn_add`, `btn_perms`, `btn_roles` pass uncolored `"white"` icons with no theme callback).
  - `cbpos/ui/dialogs/database_setup_dialog.py:59-128` + `cbpos/i18n/{en,si,ta}.json:3582-3586`.
  - `cbpos/ui/dialogs/category_manager.py:52-394`, `cbpos/ui/dialogs/unit_manager.py:43-266`.
- **Shared headers across Management:**
  - `cbpos/ui/widgets/page_header.py:19-126` (`PageHeader`), `cbpos/ui/components/detail_header.py` (`DetailHeader`).

### Domain invariants this phase must preserve

1. **Never edit a shipped Alembic migration (Rule 8).** Schema drift repair must ship as a new forward head migration using `op.batch_alter_table` on SQLite and dialect-safe DDL on PostgreSQL, acting as an idempotent no-op when columns/indexes/nullability already match `Base.metadata`.
2. **UI never touches the database (Rule 1) and never exposes raw exceptions (§0.7 Rule 4).** Any feature-flag inspection or upgrade reconciliation lives in `FeatureFlags` / Alembic migration, and worker errors pass through `translate_error()`.
3. **No raw hex in Python UI code or QSS (`test_no_raw_hex_in_ui.py`, `test_colour_tokens.py`), and dark/light QSS selector parity (`test_qss_theme_parity.py`).**
4. **No `destroyed.connect` to lambdas or nested functions (Rule 6 / D12).** Use `call_on_destroyed` or owner-bound callbacks.
5. **Trilingual parity (`en.json`, `si.json`, `ta.json`) validated with `uv run python scripts/validate_translations.py --strict` and `test_ampersand_mnemonic_escaping.py`.**

### Batches (one PR each)

| Batch | Branch | Issues (in order) | Why grouped |
|---|---|---|---|
| U2.1 | `fix/pu2-b1-schema-dimmer-perf` | #1078, #1079, #1080 | Runtime crashes, permanent modal scrim lockup, and 1.85 s UI-thread stall — highest operational severity first |
| U2.2 | `fix/pu2-b2-features-settings-shell` | #1081, #1083 | Settings shell visuals (`FeaturesPage`, `PaymentMethodsView`, `SidebarLogo`) + `FeatureFlags` truth & gating |
| U2.3 | `fix/pu2-b3-buttons-about-setup` | #1082, #1084 | Button token/icon contrast & spacing helper, `AboutDialog` + `SideMenu` cleanup, and `DatabaseSetupDialog` emoji removal |
| U2.4 | `fix/pu2-b4-category-unit-managers` | #1085 | Self-contained CRUD dialog overhaul (`CategoryManagerDialog` & `UnitManagerDialog`) with full 1366×768 UI gate |
| U2.5 | `fix/pu2-b5-management-page-headers` | #1086 | Cross-screen `PageHeader` / `DetailHeader` consistency sweep across `ManagementView` destinations |

---

## Batch U2.1 — Schema Drift Repair, Modal Dimmer Lifecycle, and Main-Thread Responsiveness

**Branch:** `fix/pu2-b1-schema-dimmer-perf` · **Issues:** #1078, #1079, #1080 · **Order:** #1078 first (fixes broken DB queries in Stock Control), then #1079 (modal dimmer), then #1080 (Settings/IME stall).

### #1078 (User #6 & #10) — Stock Control & Stock Adjustments fail with `no such column: inventory_logs.synced` and dump raw SQL

**Severity:** critical · **Size:** M · **Type:** bug · **Gate:** agent
**Skills:** `diagnosing-bugs` → `migration` → `surgical-patch` → `tdd`

**Problem.** Opening **Management → Stock Control** immediately pops up a huge warning dialog containing a raw 2,000-character SQLAlchemy `OperationalError: (sqlite3.OperationalError) no such column: inventory_logs.synced [SQL: SELECT ...]` (User #6). Clicking the **Adjustments** tab inside Stock Control pops up the exact same raw SQL error again (User #10), completely breaking adjustment history and alarming non-technical shop owners.

**Evidence and root cause.**
1. **Rebased pre-release schema drift (`cbpos.db` vs `Base.metadata`):** Inspecting `cbpos.db` against `Base.metadata` via Alembic `compare_metadata` shows `alembic_version = 'd5e6f7a8b9c0'` (current head), yet three earlier Phase 1/2 migrations that landed on parallel branches were bypassed on pre-release databases already stamped past their insertion point:
   - `inventory_logs.synced` (`Boolean NOT NULL DEFAULT 0` + `ix_inventory_logs_synced`, from `2b3c4d5e6f7a`, #903) is missing;
   - `sync_id_map.origin_db_instance_id` (`String(36) NOT NULL DEFAULT 'legacy'` + composite unique constraint, from `7a8f1b2c3d4e`, #866) is missing;
   - `audit_logs.user_id` is still `NOT NULL` instead of `NULL` (`07efbe333f81`, #856 / D22);
   - `ix_warranties_covers_warranty_id` and `ix_warranties_replaces_warranty_id` indexes are missing.
   Because `cbpos/core/services/schema_migration_service.py:181` checks only `if not current_revs or head_rev not in current_revs:`, `migrate_to_head()` skips databases already stamped at `d5e6f7a8b9c0`.
2. **Eager background query from hidden inactive subtab (`cbpos/ui/views/stock_control_view.py:212, 508`):**
   ```python
   # stock_control_view.py:212 (inside StockAdjustmentsTab.__init__)
   self.load_adjustments()
   ```
   `StockControlView.init_ui()` (`line 508`) constructs `StockAdjustmentsTab()` while Tab 0 (`Reorder`) is visible, firing `StockAdjustmentsLoadWorker` immediately on Stock Control entry (User #6), and then firing it again via `on_activated()` when switching to Tab 2 (`Adjustments`, User #10).
3. **Raw SQL exception surfaced directly to UI (`cbpos/ui/workers.py:2053, 2076` & `stock_control_view.py:368, 448`):**
   ```python
   except Exception as e:
       logger.exception("StockAdjustmentsLoadWorker failed: %s", e)
       self.finished_result.emit(self.generation, None, str(e))
   ```
   `_on_adjustments_loaded` passes `error_message` directly to `QMessageBox.warning(...)`, violating §0.7 Rule 4.

**Fix design.**
- *Recommended:*
  1. Add a new idempotent forward Alembic migration `e6f7a8b9c0d1_reconcile_prerelease_schema_drift.py` (`down_revision = "d5e6f7a8b9c0"`) that inspects actual table columns/indexes/nullability on SQLite (`batch_alter_table(..., reflect_kwargs={"resolve_fks": False})`) and PostgreSQL and applies any missing `inventory_logs.synced` (+ index), `sync_id_map.origin_db_instance_id` (+ unique constraint), `audit_logs.user_id` nullability, and warranty FK indexes. On databases that already have all four, `upgrade()` is a fast metadata-inspection no-op.
  2. Add `load_on_init: bool = True` to `StockAdjustmentsTab.__init__` and pass `load_on_init=False` from `StockControlView.init_ui()` (`stock_control_view.py:508`), matching `DocumentBrowserView(load_on_init=False)` (`#1053`). `StockControlView._on_tab_changed` and `on_activated` already call `activate(current)` when Tab 2 is selected.
  3. Map worker exceptions through `translate_error(str(e))` (falling back to `_t("stock_control.adjustments_load_failed")` for unmapped DB/driver exceptions instead of raw SQL text) while preserving full `logger.exception(...)` server-side logging.
- *Rejected alternatives:* Editing `2b3c4d5e6f7a` or manually mutating `cbpos.db` via sqlite3 CLI — forbidden by Rule 8 and would leave other 1.3.0 test machines unfixed.
- *Data/schema:* New idempotent Alembic revision `e6f7a8b9c0d1`. `downgrade()` is a safe no-op (must never drop columns that belong to earlier base revisions `07efbe333f81`/`7a8f1b2c3d4e`/`2b3c4d5e6f7a`).
- *Sync/network impact:* Restores `inventory_logs.synced` and `sync_id_map.origin_db_instance_id` required by LAN sync protocol 1.7.

**Implementation steps.**
1. Create `alembic/versions/e6f7a8b9c0d1_reconcile_prerelease_schema_drift.py` revising `d5e6f7a8b9c0` with idempotent column/constraint/nullability/index checks for `inventory_logs`, `sync_id_map`, `audit_logs`, and `warranties`.
2. Update `StockAdjustmentsTab.__init__` (`cbpos/ui/views/stock_control_view.py:182, 212`) to accept `*, load_on_init: bool = True` and pass `load_on_init=False` in `StockControlView.init_ui()` (`line 508`).
3. Update `StockAdjustmentsLoadWorker` and `AdjustmentProductsLoadWorker` (`cbpos/ui/workers.py:2051-2077`) + `StockAdjustmentsTab` error handlers (`stock_control_view.py:367-369, 447-449`) to surface translated, non-SQL user messages via `translate_error` / `_t("stock_control.adjustments_load_failed")` (+ EN/SI/TA i18n key).

**Tests (write first).**
- `tests/domain/test_schema_migration_service.py::test_pu2_01_reconciles_drifted_head_missing_inventory_logs_synced`: Build a SQLite DB stamped at `d5e6f7a8b9c0` whose `inventory_logs` lacks `synced` and `audit_logs.user_id` is `NOT NULL`; run `SchemaMigrationService.migrate_to_head()`; assert `InventoryService().list_adjustments()` succeeds and `compare_metadata` shows zero missing columns.
- `tests/ui/inventory/test_stock_control_view.py::test_pu2_01_stock_control_does_not_load_adjustments_until_tab_activated`: Construct `StockControlView`; assert `StockAdjustmentsLoadWorker` does not run on Tab 0 (`Reorder`) and runs once when switching to Tab 2 (`Adjustments`), and simulated `OperationalError` never exposes `"SELECT "` in the warning message.

**Do NOT.**
- Do NOT drop `inventory_logs.synced` in `e6f7a8b9c0d1.downgrade()` — `synced` belongs to `2b3c4d5e6f7a`; dropping it on one-step downgrade would corrupt a normal database.
- Do NOT run destructive commands against live `cbpos.db`; test `alembic upgrade head` on a throwaway copy of `cbpos.db` first (§0.3, §0.8).

**Acceptance criteria.**
- [ ] Copy of `cbpos.db` upgrades cleanly to `e6f7a8b9c0d1` with `compare_metadata` reporting zero missing columns/constraints.
- [ ] Opening `Management → Stock Control` triggers zero `inventory_logs` queries while on `Reorder` or `Stock Count`.
- [ ] Switching to `Stock Control → Adjustments` loads adjustment rows cleanly and never leaks raw SQL on error.

---

### #1079 (User #1) — `ModalDimmer` stays stuck over the main window after closing dialogs/alerts

**Severity:** high · **Size:** S · **Type:** bug · **Gate:** human (`Q5`)
**Skills:** `diagnosing-bugs` → `surgical-patch` → `tdd`

**Problem.** After completing an action that shows a confirmation/warning box or native dialog (e.g. `QMessageBox.information` on saving settings or units, `QMessageBox.question` on delete, `QFileDialog`, `QColorDialog`), the dark `ModalDimmer` backdrop remains permanently stuck over `MainWindow` until the app is restarted.

**Evidence and root cause.**
- Verified with a deterministic 1-second offscreen PyQt6 reproduction (`QMessageBox.information` + `sip.simplewrapper` allocation while open):
  - `cbpos/ui/widgets/modal_dimmer.py:190-211`:
    ```python
    target_id = id(target)
    dialog_id = id(dialog)
    ...
    call_on_destroyed(dialog, self._on_modal_hidden_by_id, dialog_id)
    ```
  - For C++-owned modal dialogs with no Python local variable holding the wrapper (`QMessageBox.information/warning/question/critical`, `QFileDialog.getOpenFileName/getSaveFileName`, `QColorDialog.getColor`), PyQt6/SIP creates a **temporary Python wrapper** `obj` solely for the `eventFilter(self, obj, QEvent.Type.Show)` call (`id = A`).
  - As soon as `eventFilter` returns, `obj`'s refcount hits `0`: Python frees wrapper `A` (and `destroy_hooks._hooks`, a `WeakKeyDictionary` keyed by `obj`, silently drops the `destroyed` hook).
  - While the alert is open, the 1-second header clock (`QDateTime.currentDateTime()`) or any `QObject`/`QWidget` allocation reuses `pymalloc` slot `A`.
  - When the user clicks OK, `QEvent.Type.Hide` creates a **new temporary SIP wrapper** at `id = B` (`B != A`). `_on_modal_hidden_by_id(B)` misses `A`, leaving `A` in `self._active_modals[target_id]` forever and `dimmer.isVisible() == True`.

**Fix design.**
- *Option A (Recommended — fix at root cause & harden):*
  1. Key `ModalDimmerManager` by the stable C++ `QWidget*` address via `sip.unwrapinstance(widget)` instead of Python wrapper `id(widget)` — `sip.unwrapinstance` returns the exact same C++ pointer across transient SIP wrappers on `Show`, `Hide`, and `Close`.
  2. Add a live reconciliation sweep `_prune_stale_modals()` invoked on `Hide`, `Close`, `WindowActivate`, and `ApplicationActivate`: inspect `[w for w in QApplication.topLevelWidgets() if isinstance(w, QDialog) and not sip.isdeleted(w) and w.isVisible() and (w.isModal() or w.windowModality() != Qt.WindowModality.NonModal)]` so any pointer not backed by an actually visible modal `QDialog` is pruned immediately. A dimmer can never outlive the last visible modal dialog.
- *Option B (Owner-suggested alternative — remove backdrop dimming):*
  - Remove `ModalDimmer` scrim creation from `ModalDimmerManager` (keeping only the lightweight `_enable_alternating_colors` table/tree helper, or removing `install_modal_dimmer_filter` once all tables set `setAlternatingRowColors(True)`), deleting the scrim overlay code and updating `tests/ui/shell/test_modal_dimmer.py`.

**Stop & Ask (`Q5`).**
```
QUESTION (#1079 / Report #1): Keep ModalDimmer fixed via stable C++ pointers + live modal pruning, or remove the modal backdrop dimmer completely?
Context: ModalDimmer sticks forever after any QMessageBox.information/warning/question or QFileDialog because modal_dimmer.py:191 keys on Python id(dialog), which changes across transient PyQt6 SIP wrappers while the 1s clock allocates QObjects.
Options:
  A) Fix and harden ModalDimmer (sip.unwrapinstance C++ pointer keys + prune against live visible QApplication.topLevelWidgets() modals) — keeps visual focus dimming behind modal dialogs with zero risk of sticking.
  B) Remove ModalDimmer backdrop overlay completely (keep only alternating-row table enforcement) — cleaner native window look and zero overlay code to maintain.
Recommendation: A (or B if you prefer no dark backdrop behind popups).
```

---

### #1080 (User #11) — macOS `IMKClient Stall detected (1.85 secs)` on first Settings open / sidebar collapse

**Severity:** medium · **Size:** M · **Type:** bug (performance / UI thread) · **Gate:** agent
**Skills:** `diagnosing-bugs` (perf branch) → `surgical-patch` → `pyqt6-ui-development-rules`

**Problem.** Transitioning from `SalesView` into `SettingsView` stalls the Qt main thread long enough (~1.85 s on macOS Cocoa) for macOS `InputMethodKit` to emit:
`IMKClient Stall detected ... (imkxpc_bundleIdentifierWithReply:) block performed very slowly (1.85 secs)` while switching input focus from `SalesView.barcode_input` to `SettingsView` form inputs.

**Evidence and root cause.**
- Measured page-by-page with a timing harness on this machine:
  1. `cbpos/ui/views/settings_view.py:144-178, 490-498`: Unlike `ManagementView` (`#1051`, which lazily instantiates only the active tab in ~130 ms), `SettingsView.__init__()` eagerly constructs, wires `_watch_page_edits()`, and calls `.load(settings)` on **all 11 Settings pages synchronously** on first open (`~810 ms` headless offscreen; `~1.5–1.85 s` under live Cocoa window layout + IME XPC handshake).
  2. `cbpos/ui/views/settings_pages/document.py:63-67, 115-141, 156-168`: `DocumentPage` connects `textChanged` / `currentIndexChanged` on 5 widgets directly to `_update_previews()` (which runs 3 synchronous `DocumentService.preview_number(...)` SQL queries per call). During `retranslate_ui()` + `load(settings)`, `_update_previews()` executes **6× back-to-back (18 synchronous SQL queries = 221.5 ms)** before the user ever opens the Documents tab!
  3. `cbpos/ui/widgets/collapsible_sidebar.py:348-358`: `01.png` and `02.png` (`cbpos/assets/logo/`) are **6834×4397 (30-megapixel / 120 MB RGBA)** images decoded from disk and smooth-scaled on the UI thread every time the sidebar collapses or changes theme.
  4. `main.py:291-293`: `QApplication` sets `setApplicationName("CB POS")` without `setOrganizationName` / `setOrganizationDomain`, leaving unbundled macOS Python runs without bundle metadata during Cocoa `IMKClient` queries.

**Fix design.**
- *Recommended:*
  1. Block signals on `DocumentPage`'s 5 inputs inside `DocumentPage.load()` (`document.py:156`) and refresh `_update_previews()` **once** at the end of `load()` (or defer DB preview query until `DocumentPage.showEvent` when visible).
  2. Make `SettingsView` instantiate operational tool views (`PaymentMethodsView`, `DataSafetyView`, `AdminToolsView`, `FeaturesPage`) lazily on first `switch_page(index)` (they do not participate in `ConfigService` dirty-tracking `self.pages`), and defer heavy `equalize_form_labels()` layout measurement on hidden config pages until their `showEvent`.
  3. Downscale `cbpos/assets/logo/01.png` and `02.png` (or cache the scaled `44×32` `QPixmap` per theme in `CollapsibleSidebar`) so collapsing the sidebar never decodes a 30-megapixel bitmap on the UI thread.
  4. Set `app.setOrganizationName("Ceylon Byte")` and `app.setOrganizationDomain("ceybyte.com")` in `main.py:293`.

**Tests (write first).**
- `tests/ui/settings/test_settings_lazy_and_perf.py::test_pu2_03_settings_first_open_defers_operational_views_and_batches_doc_previews`: Assert constructing `SettingsView()` does not instantiate `AdminToolsView` / `DataSafetyView` / `PaymentMethodsView` / `FeaturesPage` until their page index is selected, and `DocumentPage.load()` invokes `DocumentService.preview_number` at most 3 times (once per doc type, not 15–18 times).

---

## Batch U2.2 — Features Truth & Dark-Background Fixes, and Settings Border Parity

**Branch:** `fix/pu2-b2-features-settings-shell` · **Issues:** #1081, #1083

### #1081 (User #8) — `Settings → Features` dark background bars + inaccurate unticked state for built-in/active features

**Severity:** high · **Size:** M · **Type:** bug / ux · **Gate:** human (`Q6`)
**Skills:** `diagnosing-bugs` → `impeccable` (`audit`, `clarify`, `polish`) → `tdd`

**Problem.**
1. Every feature card in `Settings → Features` displays an ugly `#1E1E1E` dark rectangular bar stretching behind the bold feature title (`Warranty & Repairs`, `Customer Credit Book`, etc.).
2. On existing/upgraded databases and `cbpos.db`, features that are built-in ON by default (`Power-Cut Autosave` per D36) or already actively used/visible in the shop (`Cheque Payments`, `Customer Credit Book` / POS `Receive Payment`, `Warranty`, `Batches`/`Expiry`) appear **unticked**, and toggling some flags leaves parts of their UI visible anyway.

**Evidence and root cause.**
1. **Opaque dark bar behind `#FeatureName` (`cbpos/ui/views/settings_pages/features.py:86-92` & `dark.qss:28, 2013, 5441`):**
   - `QWidget { background-color: {{SURFACE_0}}; }` (`#1E1E1E`) applies to every `QLabel` unless overridden. `lbl_desc` has `class="muted"` (`background: transparent;` at `dark.qss:645`), whereas `lbl_name` (`objectName="FeatureName"`) has no QSS rule in `dark.qss` or `light.qss` (and mutates `QFont` point size in Python at `features.py:88-91`, breaking `#572` font scaling).
2. **Migration & upgrade backfill bug (`alembic/versions/d6e7f8a9b0c1` + `e7f8a9b0c1d2:57-60`):**
   - `d6e7f8a9b0c1` created `feature_flags` with **0 rows** on existing databases.
   - `e7f8a9b0c1d2:58-59` checked `SELECT COUNT(*) FROM feature_flags; if count and count > 0:` before inserting `power_cut_autosave = True`. Because `count` was `0`, **`power_cut_autosave` was skipped on every upgraded database**, contradicting Decision D36(4)!
   - Likewise, databases seeded or used prior to `#942` (like `cbpos.db`, which has `feature_flags = [('credit_book', 1)]` despite containing seeded warranties, active `Cheque` payment method, and batch/unit products) never reconciled existing shop data into `feature_flags`.
3. **Inconsistent feature gating across UI (`cbpos/ui/widgets/side_menu.py:246, 488-496` & `payment_methods_view.py`):**
   - `SideMenu.set_user()` hides `btn_warranty` when `WarrantyService.is_enabled()` is False, **but never gates `self.btn_receive_payment`** on `feature_visible(Features.CREDIT_BOOK)`! Thus "Receive Payment" (Credit Book debt collection) always shows in Sales even when `Customer Credit Book` is unticked.
   - `PaymentMethodsView` (`Settings → Payments`) shows `Cheque` and `Credit` as green `Active` even when `Features.CHEQUES` or `Features.CREDIT_BOOK` is OFF in `Settings → Features` (which silently hides them at checkout via `PaymentService.get_active_methods()`, confusing shop owners!).

**Stop & Ask (`Q6`).**
```
QUESTION (#1081 / Report #8): How should upgraded/existing databases reconcile unticked feature flags, and how should Cheque / Credit Book gating behave when unticked?
Context: On upgraded DBs (including cbpos.db), d6e7f8a9b0c1 created an empty feature_flags table so e7f8a9b0c1d2 skipped enabling power_cut_autosave (D36) and left already-used features unticked. Also SideMenu "Receive Payment" ignores Features.CREDIT_BOOK, and Settings -> Payments shows Cheque/Credit as "Active" even when their feature toggle is OFF.
Options:
  A) Backfill unconfigured flags from existing DB evidence + D36 defaults via migration (enable power_cut_autosave when missing if shop is already set up; enable warranty/credit_book/cheques/batches/expiry_dates/price_board/unit_conversion if matching active records/data exist and the flag row has never been set by a user), gate SideMenu "Receive Payment" on Features.CREDIT_BOOK, and show a "Disabled in Features" badge/hint on Cheque/Credit cards in Settings -> Payments when their feature flag is OFF.
  B) Only backfill power_cut_autosave = True on existing configured DBs (D36), leave other unset flags OFF until manually ticked, and still fix SideMenu "Receive Payment" gating + Settings -> Payments badge.
Recommendation: A because an existing/demo shop that already has warranties, active cheque/credit methods, or batch items should never wake up after an upgrade with its active workflows silently unticked/hidden.
```

---

### #1083 (User #7 & #9) — `Settings → Payments` missing bordered pane & top-left `SidebarLogo` dark background

**Severity:** low · **Size:** S · **Type:** ui/ux · **Gate:** agent
**Skills:** `surgical-patch` → `impeccable` (`polish`)

**Problem.**
1. (**User #7**) Every Settings page (`Shop Info` through `Network`, `Data Safety`, `Admin Tools`) frames its body inside a `1px solid {{BORDER}}` container on `{{SURFACE_1}}` (via `QTabWidget::pane`), whereas `Settings → Payments` (`PaymentMethodsView`) floats its cards directly on `{{SURFACE_0}}` with no outer border frame (and nests a redundant inner `QScrollArea#PMCardScroll` inside `SettingsView._scrollable`).
2. (**User #9**) The top-left `CB CEYLON BYTES` logo in `ManagementView` and `SettingsView` (`CollapsibleSidebar`) sits inside a visible `#1E1E1E` dark rectangle against the `#252526` sidebar surface.

**Evidence and root cause.**
1. `cbpos/ui/views/payment_methods_view.py:212-244`: `PaymentMethodsView._init_ui()` has no outer bordered `QFrame`, unlike `SettingsPage` (`QTabWidget::pane` at `dark.qss:1015-1018`: `border: 1px solid {{BORDER}}; background-color: {{SURFACE_1}};`).
2. `cbpos/ui/styles/dark.qss:1212-1216` & `light.qss:1222-1226`: `QLabel#SidebarLogo` omits `background-color: transparent;` (and `QLabel#AboutLogo` has no explicit transparent rule either), so `QLabel#SidebarLogo` inherits `QWidget { background-color: {{SURFACE_0}}; }` (`#1E1E1E` on `#252526` in Dark; `#F8F9FA` on `#FFFFFF` in Light). Verified via Pillow that `cover_white.png` and `cover_black.png` themselves have true `alpha=0` transparent backgrounds.

**Implementation steps.**
1. Add `background-color: transparent;` to `QLabel#SidebarLogo` and `QLabel#AboutLogo` (and replace `color: white;` in `dark.qss:1213` with `color: {{TEXT}};`) in both `dark.qss` and `light.qss`.
2. Wrap `PaymentMethodsView`'s action bar, card list, and hint inside `QFrame#SettingsPaneFrame` styled identically to `QTabWidget::pane` (`background-color: {{SURFACE_1}}; border: 1px solid {{BORDER}}; border-radius: 6px;` in both `dark.qss` and `light.qss`), keeping the page header (`_title`, `_subtitle`, `read_only_banner`) above the frame just like `SettingsPage`, `DataSafetyView`, and `AdminToolsView`.

**Tests (write first).**
- `tests/ui/settings/test_payment_methods_and_logo_styling.py::test_pu2_06_sidebar_logo_transparent_and_payments_pane_framed`: Render both Dark and Light stylesheets via `ThemeService.render_stylesheet` and verify `PaymentMethodsView` mounts `#SettingsPaneFrame` wrapping its cards.

---

## Batch U2.3 — Primary Green Button Contrast & Icon Spacing, `AboutDialog` + `SideMenu` Cleanup, and First-Run `DatabaseSetupDialog` Polish

**Branch:** `fix/pu2-b3-buttons-about-setup` · **Issues:** #1082, #1084

### #1082 (User #3 & #5) — Remove `Help & About` from `SideMenu`, fix green primary button white text/icon contrast, fix `AboutDialog` blue icons, and add button icon-text spacing

**Severity:** medium · **Size:** M · **Type:** ui/ux · **Gate:** human (`Q7`)
**Skills:** `impeccable` (`audit`, `polish`) → `surgical-patch`

**Problem.**
1. (**User #3a**) `Help & About` still appears as a large tile in the Sales slide-out `SideMenu` even though `#1056` moved `Help & About` to the top header bar of Sales, Management, and Settings (`Shift+F1`).
2. (**User #3b**) In `AboutDialog`, `User Guide` and `Check for Updates` render **cyan/blue (`#00BCEB`) icons** on **green (`#39FF14`) buttons**.
3. (**User #3c**) Across `AboutDialog` (all 8 buttons) and other QSS-styled `QPushButton`s (`Pay`, `+ Add User`), the icon touches the first letter of the label with zero horizontal gap.
4. (**User #3d & #5**) Primary green buttons (`class="primary"`, `#BtnSave`, `#PayBtn`) currently render **black/dark-navy (`#001F3F`) text**, while `Management → Users → + Add User` renders a **white `+` icon next to black text** (`user_view.py:88-90`). The owner requested **white text (and white icons) on green buttons**.

**Evidence and root cause.**
- `cbpos/ui/widgets/side_menu.py:272-276`: `self.btn_help = NavTile("side_menu.help_about", "fa5s.question-circle")` was left behind after `#1056`.
- `cbpos/ui/dialogs/about_dialog.py:268-269`: `icon_color = ThemeService.get_accent_color() if primary else ThemeService.get_icon_color()` explicitly tints primary button icons cyan/blue!
- `cbpos/ui/views/user_view.py:88-100`: `Icons.get("fa5s.plus")` defaults to `"white"` (`cbpos/ui/resources/icons.py:83`), clashing with `color: {{ON_ACCENT}}` (`#001F3F` in Dark mode) on `btn_add`, and leaving white-on-light-grey icons on `btn_perms` and `btn_roles` in Light mode!
- **Contrast math warning for Q7 (D20 check):** In Light theme, `SUCCESS` is `#198754` (emerald green), giving **4.53 : 1** WCAG AA contrast against `#FFFFFF` white text. In Dark theme, `SUCCESS` is `#39FF14` (neon lime, luminance `0.718`), which has only **1.37 : 1** contrast against `#FFFFFF` white text (unreadable glare!). To put **crisp white text and white icons on green primary buttons in Dark theme**, primary green buttons need a dedicated darker emerald button fill token (e.g. `PRIMARY_GREEN = "#198754"` / `#16A34A`, hover `#157347`, `ON_PRIMARY = "#FFFFFF"`), while keeping `SUCCESS = "#39FF14"` for positive money/status text (`Rs. 0.00`, ledger credits) on dark surfaces!
- **Missing icon-to-text gap in Qt `QStyleSheetStyle`:** Once QSS styles `QPushButton`, Qt drops native icon spacing. `SidebarButton` (`#314`) and `customer_editor.py:62` solved this by adding transparent right-side padding pixels to the rendered `QIcon` pixmap. Centralizing `Icons.button_icon(name, color, size=18, gap=6)` in `cbpos/ui/resources/icons.py` fixes icon-to-text spacing everywhere cleanly without string-space hacks.

**Stop & Ask (`Q7`).**
```
QUESTION (#1082 / Reports #3 & #5): Use an emerald green fill (#198754 / #16A34A) for green primary buttons in Dark theme so white text and white icons are crisp and readable?
Context: You asked for green button text (and icons) to be white instead of black (#3, #5). In Light theme, green buttons already use #198754 with #FFFFFF white text (4.53:1 contrast). In Dark theme, tokens.py uses neon lime #39FF14 (D20), where white #FFFFFF text has 1.37:1 contrast and becomes nearly unreadable.
Options:
  A) Add a dedicated green-button fill token (e.g. #16A34A / #198754 in Dark & #198754 in Light, with ON_PRIMARY = #FFFFFF white text and white icons) while keeping neon #39FF14 for dark-surface money/totals/status text — gives crisp white text + white icons on every green button in both themes.
  B) Keep neon #39FF14 button background in Dark theme with dark #001F3F text AND matching dark #001F3F icons (fixing UserView's white icon and AboutDialog's blue icons to match the dark text), using white text + white icons only in Light theme.
Recommendation: A because it fulfills "green color button text should be white not black" across both themes with >=4.5:1 enterprise legibility, matching the green "Received" badge already visible in Dark theme.
```

---

### #1084 (User #2) — First-run `DatabaseSetupDialog` uses emojis in translation JSONs and has broken `#BtnSave` styling

**Severity:** medium · **Size:** S · **Type:** ui/ux / i18n · **Gate:** agent
**Skills:** `impeccable` (`onboard`, `clarify`, `polish`) → `surgical-patch`

**Problem.** On first run, `DatabaseSetupDialog` ("Welcome to CB POS! — Start Fresh vs Demo Data") renders raw emoji characters (`📊` and `🎪`, stored inside `en.json`, `si.json`, and `ta.json`!) as its card icons, and both cards' action buttons render identical green primary fills due to duplicate `objectName("BtnSave")`.

**Evidence and root cause.**
- `cbpos/i18n/{en,si,ta}.json:3582, 3586`: `"empty_icon": "📊"` and `"demo_icon": "🎪"`.
- `cbpos/ui/dialogs/database_setup_dialog.py:66-69, 84-88, 99-102, 117-123`:
  - Renders `_t("db_setup.empty_icon")` and `_t("db_setup.demo_icon")` inside `QLabel#SetupCardIcon`.
  - Sets `setObjectName("BtnSave")` on **both** `btn_empty` (`line 85`) and `btn_demo` (`line 118`), so `QPushButton#BtnSave` (`dark.qss:560`) overrides `btn_demo.setProperty("class", "accent")` (`line 119`), making both buttons green (`§0.7` Rule 2 violation: one primary action per dialog).
  - Fixed `520×380` minimum size clips expanded Sinhala/Tamil descriptions, and `_set_loading` (`line 143`) calls `QApplication.processEvents()`.

**Implementation steps.**
1. Remove `db_setup.empty_icon` and `db_setup.demo_icon` from `en.json`, `si.json`, and `ta.json` (verify zero other callers first; Note: keep `✓`/`✗` plain text symbols in `data_safety`/`network` untouched unless requested, as those are standard BMP checkmarks supported by Noto Sans, not colour emojis).
2. Update `DatabaseSetupDialog` (`cbpos/ui/dialogs/database_setup_dialog.py`) to render `Icons.get(Icons.STORE, tokens["ACCENT"]).pixmap(40, 40)` for **Start Fresh** and `Icons.get(Icons.INVENTORY, tokens["TEXT_SECONDARY"]).pixmap(40, 40)` for **Demo Data** inside subtle icon badges, with `btn_empty` as `class="primary"` (`objectName="BtnStartFresh"`) and `btn_demo` as `class="secondary"` (`objectName="BtnLoadDemo"`), clean Tab/Enter/Esc focus, transparent card labels in QSS, and roomier `600×420` responsive sizing for Sinhala/Tamil.

---

## Batch U2.4 — Category Manager and Units Manager Enterprise UI/UX Polish

**Branch:** `fix/pu2-b4-category-unit-managers` · **Issues:** #1085

### #1085 (User #4) — `CategoryManagerDialog` and `UnitManagerDialog` UI/UX overhaul

**Severity:** medium · **Size:** M · **Type:** ui/ux · **Gate:** agent
**Skills:** `impeccable` (`critique` → `audit` → `harden` → `clarify` → `polish`) → `tdd`

**Problem.** Both `Inventory → Categories` (`CategoryManagerDialog`) and `Inventory → Units` (`UnitManagerDialog`) still use pre-Phase-U layouts and patterns: cramped vertical 4-button stacks where destructive red `Delete` sits 6 px below green `Save`, sunken 3D native `QFrame.Shadow.Sunken` lines, broken tree alternating-row QSS, popup `QMessageBox.information` modals on routine unit saves, missing vertical header hiding and status pills on Units, hardcoded `" (inactive)"` and raw hex literals in Categories, no search/empty-state on Categories, and no `ReadOnlyBanner` on till terminals.

**Evidence and root cause.**
- `cbpos/ui/styles/dark.qss:3419-3424`: `QDialog#CategoryManagerDialog QTreeWidget` sets both `background-color` and `alternate-background-color` to `{{SURFACE_0}}`, wiping out alternating row contrast.
- `cbpos/ui/dialogs/category_manager.py`:
  - Lines `59, 212, 224, 244, 382`: raw hex literals `"#00BCEB"` and `"#FFFFFF"`.
  - Line `256`: hardcoded English `f"{pol.get_display_name()} (inactive)"`.
  - Lines `154-187`: 4 full-width stacked buttons (`Save`, `Delete`, `QFrame.Shadow.Sunken`, `Clear`, `Close`); no `make_close_footer`, no category filter input, no empty state when 0 categories exist, left-aligned `Products` count column (`line 210`), and modal `QMessageBox.warning` for empty name instead of inline field validation.
  - Missing `ReadOnlyBanner` / `catalog_is_read_only()` disablement on tills (`#869`).
- `cbpos/ui/dialogs/unit_manager.py`:
  - Line `63-84`: `self.table.verticalHeader().setVisible(False)` is missing (shows duplicate row numbers), and inactive units only dim via `palette().ColorRole.Mid` (`line 162, 177`) with no `Status` column/pill and no way to re-activate a deactivated unit!
  - Line `101`: `_t("common.name") + ":"` string-concatenates a colon.
  - Lines `223, 226`: `QMessageBox.information(self, _t("common.success"), ...)` pops a modal dialog on every routine add/update (violates §0.7 Rule 3 and triggered #1079's stuck dimmer!).
  - Missing `ReadOnlyBanner` / `catalog_is_read_only()` disablement on tills.

**Implementation steps.**
1. Redesign both `CategoryManagerDialog` and `UnitManagerDialog` onto a clean, consistent 2-pane master-detail CRUD layout (`760×540` min-safe for 1366×768 EN/SI/TA):
   - Top `ReadOnlyBanner` when `catalog_is_read_only()` is True (disabling Save/Delete/inputs with `_t("catalog.read_only_tooltip")`).
   - **Left master pane:** Search/filter `QLineEdit` (with clear button) above a properly themed `QTreeWidget` / `QTableWidget` (`SURFACE_1` base + `SURFACE_2` alternating rows, `1px solid {{BORDER}}`, hidden vertical header, right-aligned numeric columns, `StatusPillDelegate` on Units `Status` column, and `EmptyStateWidget` when empty). "+ New Category" / "+ New Unit" button in the master header to switch cleanly to create mode.
   - **Right detail card (`QFrame#CrudDetailCard`):** Mode heading ("New Category" vs "Edit Category: <Name>"), aligned two-column form fields with inline `[error="true"]` validation label (no modal warning popup for blank required fields), and a clean card action row (`[Save / Update (primary)] [Reset / Cancel Edit (secondary)]` + right-separated or bottom-separated `[Delete / Deactivate (danger)]`, plus Reactivate toggle for inactive units).
   - **Dialog footer:** Standard `make_close_footer` at bottom right (`Esc` closes).
   - Quiet inline status feedback label (auto-clearing subtle success text) instead of `QMessageBox.information` on routine unit/category save.
2. Replace hardcoded `" (inactive)"` with `_t("common.inactive_suffix")` in EN/SI/TA, and source default swatch colors from `THEME_TOKENS`.
3. Check whether `cbpos/ui/dialogs/category_dialog.py` and `cbpos/ui/dialogs/category_tree_dialog.py` have zero production/test callers; if unused, leave untouched or document for cleanup (do not bundle unrelated deletions unless zero callers confirmed).

**Tests (write first).**
- `tests/ui/inventory/test_category_and_unit_managers.py`:
  - `test_pu2_08_category_manager_search_inline_validation_and_readonly_guard`
  - `test_pu2_08_unit_manager_quiet_save_status_pill_reactivate_and_readonly_guard`
- Full §0.7 UI gate screenshots (`1366×768`, Dark & Light, EN/SI/TA) before and after.

---

## Batch U2.5 — Consistent `PageHeader` Rollout Across `ManagementView`

**Branch:** `fix/pu2-b5-management-page-headers` · **Issues:** #1086

### #1086 (User #12) — Roll out `PageHeader` (icon + title + description) across older `ManagementView` screens and tabs

**Severity:** medium · **Size:** M · **Type:** ui/ux · **Gate:** human (`Q8`)
**Skills:** `impeccable` (`layout`, `clarify`, `polish`) → `surgical-patch`

**Problem.** Screens built or migrated in Phase U (`Purchasing → Purchase Orders` and `Purchasing → Payables`, see Screenshot 3) start with `PageHeader` (icon + bold title + concise 1-line description of what the screen does), which orients first-time non-technical shop owners immediately. Older screens and sibling tabs (`Purchasing → Suppliers`, `Purchasing → Goods Received`, `Inventory`, `Customers`, `Documents`, `Users`, `Promotions`, `Stock Control` subtabs, etc.) lack `PageHeader` (some have nothing at all, some have a lone muted subtitle, and `Customers` detail uses a custom header instead of `DetailHeader`), making the app feel half-migrated.

**Evidence and root cause (complete surface audit across `ManagementView`):**
- **Already using `PageHeader` / `DetailHeader`:**
  - `PurchaseView` Tab 1 (`Purchase Orders`, `purchase_view.py:650`) and Tab 3 (`Payables`, `purchase_view.py:2743` + `DetailHeader` at `2834`).
- **Missing `PageHeader`:**
  1. `PurchaseView` Tab 0 (`Suppliers`) & Tab 2 (`Goods Received` list) (`cbpos/ui/views/purchase_view.py`) — directly visible inconsistency inside the same `Purchasing` tab bar!
  2. `InventoryView` (`cbpos/ui/views/inventory_view.py:126-181`) — no header above search/action rows.
  3. `CreditBookView` (`cbpos/ui/views/credit_book_view.py:101-125`) — Page 0 (`Customers` list) has no `PageHeader` (and Page 1 Customer Ledger uses an older custom header rather than `DetailHeader`).
  4. `DocumentBrowserView` (`cbpos/ui/views/document_view.py:120-137`) — has a bare `lbl_subtitle` + right-aligned `New Quotation` button instead of `PageHeader(..., actions=[self.new_proforma_btn])`.
  5. `UserView` (`cbpos/ui/views/user_view.py:78-107, 134-193`) — `Users` tab and `Activity Log` tab have no `PageHeader`.
  6. `PromotionView` (`cbpos/ui/views/promotion_view.py:68-85`) — has a bare right-aligned `Create Promotion` button instead of `PageHeader(..., actions=[self.btn_add])`.
  7. `StockControlView` subtabs: `ReorderView` (`reorder_view.py:186-190`, bare `lbl_info`), `StockTakeView` (`stock_take_view.py:355-402`), and `StockAdjustmentsTab` (`stock_control_view.py:222-266`).
  8. `WarrantyClaimsBoardView` / `WarrantyPoliciesView` (`cbpos/ui/views/warranty_claims_board_view.py`, `warranty_policies_view.py`) — check/align custom titles onto `PageHeader`.
  9. *(Special layouts to confirm in Q8)*: `DashboardView` (KPI overview), `PriceListView` (full-height left list splitter), and `ReportViewer` (full-height left report nav splitter).

**Stop & Ask (`Q8`).**
```
QUESTION (#1086 / Report #12): Which Management destinations should receive the shared PageHeader (icon + title + 1-line description)?
Context: Purchase Orders and Payables use PageHeader (icon + title + 1-line description). Nine other Management list/tab screens lack it, while Dashboard, Reports, and Price Lists have special full-height splitters or KPI grids where an extra header costs vertical table rows at 1366x768.
Options:
  A) Add PageHeader to all standard list & tabbed Management screens (Purchasing -> Suppliers & Goods Received, Inventory, Customers list [+ DetailHeader on Customer Ledger], Documents, Users & Activity Log, Promotions, Stock Control -> Reorder / Stock Count / Adjustments, and Warranty tabs), while keeping compact full-height splitters on Reports & Price Lists (putting a compact header inside their right-hand detail pane or sidebar) and keeping Dashboard's existing overview bar.
  B) Add PageHeader uniformly to EVERY Management screen including the top of Dashboard, Reports, and Price Lists above their splitters.
Recommendation: A because it makes every operational list/tab screen 100% consistent with Screenshot 3 while preserving maximum vertical rows on 1366x768 for Reports, Price Lists, and Dashboard charts.
```

**Tests & UI Gate.**
- `tests/ui/shell/test_management_page_headers.py::test_pu2_09_all_standard_management_surfaces_mount_page_header_and_retranslate`: Instantiate each migrated view/subtab, verify a visible `PageHeader` with non-empty title & subtitle across `en`, `si`, and `ta`, and verify `1366×768` non-clipping in Dark and Light themes.
- Full §0.7 UI gate screenshots (`1366×768`, Dark & Light, EN/SI/TA) attached to the PR.

---

## Phase exit gate

- [ ] All 9 Phase U2 items (`#1078`..`#1086`, covering user reports #1–#12) merged to `main` via `--merge` PRs and verified `CLOSED` on GitHub.
- [ ] Locked owner decisions for `Q5`–`Q8` appended to `DECISIONS.md` (`D55`–`D58`).
- [ ] `alembic upgrade head` verified on a copy of `cbpos.db`, an empty DB via `DatabaseSetupService`, and PostgreSQL CI job.
- [ ] Zero emojis in `cbpos/i18n/{en,si,ta}.json` (`db_setup.*`), `uv run python scripts/validate_translations.py --strict` green, and any draft SI/TA strings recorded in `PROGRESS.md`'s i18n review list.
- [ ] `SettingsView` first-open main-thread time `< 200 ms` (down from `> 800–1,850 ms`); zero `IMKClient Stall detected` on macOS interactive walkthrough.
- [ ] Full test suite (`QT_QPA_PLATFORM=offscreen uv run python -m pytest -q -n auto`), `uv run pre-commit run --all-files`, and `graphify update .` green on `main`.
- [ ] §0.7 UI gate screenshots (`1366×768`, Dark & Light, EN & SI/TA) captured and verified for every modified UI surface.
