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
| #1079 | #1 | Remove stuck `ModalDimmer` backdrop scrim while keeping dialog table alternating rows | high | S | U2.1 | agent (`D55`) |
| #1080 | #11 | Eliminate 1.85 s main-thread stall (`IMKClient Stall detected`) via lazy `SettingsView` pages, signal-blocked `DocumentPage.load`, and cached collapsed logos | medium | M | U2.1 | agent |
| #1081 | #8 | Fix `FeaturesPage` dark label background, reconcile built-in/existing feature flags on upgrade, and close `SideMenu` / `Warranty` / `Sync` / `Payments` gating gaps | high | M | U2.2 | agent (`D56`) |
| #1083 | #7, #9 | Flatten `#PMCardScroll` inside bordered `#SettingsPaneFrame` on `PaymentMethodsView` and remove dark background on `QLabel#SidebarLogo` & `QLabel#AboutLogo` | low | S | U2.2 | agent |
| #1082 | #3, #5 | Remove duplicate `SideMenu` Help tile, unify all 7 green primary-button QSS rules & icon callers onto WCAG-AA emerald + white tokens, and add HiDPI icon-text spacing helper | medium | M | U2.3 | agent (`D57`) |
| #1084 | #2 | Replace `DatabaseSetupDialog` i18n emojis (`📊`, `🎪`) with vector icons, delete dead `_set_loading()`, and fix `#BtnSave` button hierarchy | medium | S | U2.3 | agent |
| #1085 | #4 | Overhaul `CategoryManagerDialog` and `UnitManagerDialog` UX, add fail-closed `UnitService.set_active`, QSS alternating rows, quiet saves, status pills, and till read-only guards | medium | M | U2.4 | agent |
| #1086 | #12 | Roll out shared `PageHeader` (and `DetailHeader` on Customer Ledger) across standard `ManagementView` screens and `WarrantyClaimsBoardView` | medium | M | U2.5 | agent (`D58`) |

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

**Severity:** high · **Size:** S · **Type:** bug · **Gate:** agent (`D55`)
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

**Fix design (locked by `D55` — Option B).**
- Remove `ModalDimmer` and `_IdKeyedDict` completely from `cbpos/ui/widgets/modal_dimmer.py` and `cbpos/ui/widgets/__init__.py`.
- Keep `ModalDimmerManager` strictly as a lightweight `QDialog` `Show` event filter calling `_enable_alternating_colors(obj)` once per dialog (skipping `event.spontaneous()` and dialogs already marked `_cbpos_alt_rows_applied`).

**Tests (write first).**
- `tests/ui/shell/test_modal_dimmer.py::TestNoModalBackdropScrimD55::test_issue_1079_modal_dialogs_and_static_message_boxes_never_create_backdrop_scrim`
- `tests/guardrails/test_qt_lifecycle_guardrails.py::test_issue_1079_modal_filter_enforces_alternating_rows_without_backdrop_scrim`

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
**Alembic base revision:** `e6f7a8b9c0d1` (shipped in Batch U2.1).

### #1081 (User #8) — `Settings → Features` dark background bars + inaccurate unticked state for built-in/active features

**Severity:** high · **Size:** M · **Type:** bug / ux · **Gate:** agent (`D56`)
**Skills:** `diagnosing-bugs` → `migration` → `impeccable` (`audit`, `clarify`, `polish`) → `tdd`

**Problem.**
1. Every feature card in `Settings → Features` displays an opaque `#1E1E1E` rectangular bar stretching behind the bold feature title (`Warranty & Repairs`, `Customer Credit Book`, etc.).
2. On existing/upgraded databases (`cbpos.db`), `power_cut_autosave` (D36) and actively used features appear **unticked**.
3. `WarrantyService.is_enabled()` ignores explicit `feature_flags.warranty = False`, `SideMenu.btn_receive_payment` ignores `Features.CREDIT_BOOK` and `Permissions.CREDIT_RECEIVE_PAYMENT`, `FeaturesPage` toggles do not refresh `SideMenu` / `ManagementView` live, `sync_apply_service.py` never invalidates `FeatureFlags` cache after applying synced rows, and `PaymentMethodsView` shows `Cheque`/`Credit` as green `Active` even when their feature toggle is OFF.

**Evidence and root cause.**
- `cbpos/ui/views/settings_pages/features.py:86-92`, `cbpos/ui/styles/dark.qss:28, 5441`, `cbpos/ui/styles/light.qss:5438`: `QLabel#FeatureName` lacks `background-color: transparent;` and mutates `QFont` point size in Python.
- `alembic/versions/d6e7f8a9b0c1` created an empty `feature_flags` table; `e7f8a9b0c1d2:57-60` skipped inserting `power_cut_autosave = True` when `COUNT(*) == 0`.
- `DatabaseSetupService.create_empty_database()` (`database_setup_service.py:251-345`) seeds active `CREDIT`/`CHEQUE` `PaymentMethod` rows, 8 `Unit` rows, and 5 inactive template `WarrantyPolicy` rows on every DB — so raw row counts there would produce 100% false positives.
- `cbpos/core/services/warranty_service.py:98-112` falls through to `ConfigService.get("warranty_enabled")` and active policies even when `feature_flags.warranty` is explicitly `False`.
- `cbpos/ui/widgets/side_menu.py:488-501` never gates `btn_receive_payment` (nor hides it when `user is None`).
- `cbpos/core/services/sync_apply_service.py` never calls `FeatureFlags.invalidate_cache()` after syncing `feature_flags`.

**Fix design (locked by `D56`).**
1. Add paired `QLabel#FeatureName` rules in both `dark.qss` and `light.qss` (`background-color: transparent; font-size: 13px; font-weight: 600; color: {{TEXT}};`), removing Python `QFont` mutation in `features.py:88-91`.
2. Add forward Alembic migration revising `e6f7a8b9c0d1` (no-op `downgrade()`). Insert only when a `feature_flags.flag` row does **not** already exist (never overwrite user choices), using dialect-safe SQLAlchemy (`sa.true()`, `sa.false()`) **transactional evidence only**:
   - `power_cut_autosave`: `EXISTS (SELECT 1 FROM users)`
   - `warranty`: `EXISTS` in `warranties` OR `warranty_claims` OR `warranty_policies WHERE is_active IS TRUE AND is_template IS FALSE` OR `products.warranty_policy_id IS NOT NULL` OR `categories.default_warranty_policy_id IS NOT NULL`
   - `serial_tracking`: `EXISTS (SELECT 1 FROM warranties WHERE serial_number IS NOT NULL AND serial_number != '')`
   - `credit_book`: `EXISTS` in `customer_credit_ledger` OR `customers WHERE credit_balance != 0 OR credit_limit > 0` OR `payments` joined to `payment_methods` where `kind = 'CREDIT'`
   - `cheques`: `EXISTS` in `cheques` OR `payments` joined to `payment_methods` where `kind = 'CHEQUE'`
   - `batches`: `EXISTS (SELECT 1 FROM product_batches WHERE batch_no IS NOT NULL)`
   - `expiry_dates`: `EXISTS (SELECT 1 FROM product_batches WHERE expiry_date IS NOT NULL)`
   - `price_board`: `EXISTS (SELECT 1 FROM products WHERE price_changes_often IS TRUE)`
   - `unit_conversion`: `EXISTS (SELECT 1 FROM products WHERE purchase_unit_id IS NOT NULL)` OR `EXISTS (SELECT 1 FROM purchase_items WHERE purchase_unit_id IS NOT NULL)`
3. Make an explicit `FeatureFlag` DB row authoritative inside `WarrantyService.is_enabled()` (return `False` immediately when `feature_flags.warranty` exists and is `False`).
4. Gate `SideMenu.btn_receive_payment` on both `feature_visible(Features.CREDIT_BOOK)` and `PermissionService.has_permission(user, Permissions.CREDIT_RECEIVE_PAYMENT)` (hidden when `user is None`). Refresh `SideMenu` feature visibility on open (`SalesView.toggle_side_menu`) and `ManagementView` tab visibility in `showEvent()`.
5. Call `FeatureFlags.invalidate_cache()` in `sync_apply_service.py` whenever `feature_flags` rows are applied.
6. In `PaymentMethodsView._MethodCard` (`payment_methods_view.py:72-181`), when `method.kind == "CHEQUE"` and `not feature_visible(Features.CHEQUES)`, or `method.kind == "CREDIT"` and `not feature_visible(Features.CREDIT_BOOK)`, keep the method's `is_active` toggle intact and show a warning pill/hint (`QLabel#PMFeatureDisabledBadge`) with EN/SI/TA keys `payment_methods.feature_disabled_badge` and `payment_methods.feature_disabled_hint` (paired QSS in both `dark.qss` and `light.qss`).

**Tests (write first).**
- `tests/domain/test_issue_1081_feature_flag_backfill.py`:
  - `test_issue_1081_backfill_uses_transactional_evidence_and_preserves_explicit_false`: seeded empty DB with active `CHEQUE`/`CREDIT` `PaymentMethod`s, 8 `Unit`s, and 5 inactive template `WarrantyPolicy` rows must keep `cheques`, `credit_book`, `warranty`, `serial_tracking`, `batches`, `expiry_dates`, `price_board`, `unit_conversion` OFF while enabling `power_cut_autosave` when a user exists; rows explicitly set to `False` must never be overwritten; second upgrade run is idempotent; `downgrade()` is a no-op.
  - `test_issue_1081_warranty_service_honors_explicit_false_and_sync_invalidates_cache`.
- `tests/ui/settings/test_issue_1081_features_gating.py`:
  - `test_issue_1081_feature_name_transparent_qss_in_both_themes`
  - `test_issue_1081_side_menu_gates_receive_payment_and_refreshes_live`
  - `test_issue_1081_payment_methods_shows_disabled_in_features_badge`

**Do NOT.**
- Do NOT use `payment_methods.is_active`, raw `warranty_policies` count, or `units` row count as backfill evidence.
- Do NOT edit `d6e7f8a9b0c1` or `e7f8a9b0c1d2` (Rule 8).

**Acceptance criteria.**
- [ ] `QLabel#FeatureName` renders with transparent background and QSS font sizing in Dark and Light themes.
- [ ] Backfill migration passes on SQLite and PostgreSQL without false positives or overwriting explicit `False` rows.
- [ ] Unticking `CREDIT_BOOK` or `WARRANTY` hides `SideMenu` actions and updates `Settings → Payments` immediately without restart.
- [ ] `sync_apply_service.py` invalidates `FeatureFlags` cache after applying synced `feature_flags` rows.

---

### #1083 (User #7 & #9) — `Settings → Payments` missing bordered pane & top-left `SidebarLogo` dark background

**Severity:** low · **Size:** S · **Type:** ui/ux · **Gate:** agent
**Skills:** `surgical-patch` → `impeccable` (`polish`)

**Problem.**
1. (**User #7**) Every Settings page frames its body inside a `1px solid {{BORDER}}` container on `{{SURFACE_1}}`, whereas `Settings → Payments` (`PaymentMethodsView`) floats cards directly on `{{SURFACE_0}}` and nests a redundant `QScrollArea#PMCardScroll` inside `SettingsView._scrollable`.
2. (**User #9**) `QLabel#SidebarLogo` inherits `QWidget { background-color: {{SURFACE_0}}; }` (`#1E1E1E` on `#252526` in Dark; `#F8F9FA` on `#FFFFFF` in Light), drawing a box behind the transparent PNG logos.

**Implementation steps.**
1. In both `dark.qss` and `light.qss`, add `background-color: transparent;` to `QLabel#SidebarLogo` (replacing literal `color: white;` in `dark.qss:1213` with `color: {{TEXT}};`) and add a paired `QLabel#AboutLogo { background-color: transparent; }` rule (`about_dialog.py:81`).
2. In `cbpos/ui/views/payment_methods_view.py:212-244`, flatten the redundant nested `QScrollArea#PMCardScroll` (mount the cards container directly inside `QFrame#SettingsPaneFrame` with padding `16px`, since `SettingsView._scrollable` already scrolls the page; remove dead `#PMCardScroll` rules from `dark.qss:4919` and `light.qss:4825`). Add paired `QFrame#SettingsPaneFrame { background-color: {{SURFACE_1}}; border: 1px solid {{BORDER}}; border-radius: 6px; }` in both `dark.qss` and `light.qss`. Keep page header (`_title`, `_subtitle`, `read_only_banner`) above `#SettingsPaneFrame`.

**Tests (write first).**
- `tests/ui/settings/test_issue_1083_payment_pane_and_logo_styling.py::test_issue_1083_logos_transparent_and_payments_pane_framed`: Render Dark and Light QSS via `ThemeService.render_stylesheet`, assert `QLabel#SidebarLogo` and `QLabel#AboutLogo` have `background-color: transparent` with zero `color: white` on `#SidebarLogo`, assert `PaymentMethodsView` mounts `#SettingsPaneFrame` and does NOT nest `QScrollArea#PMCardScroll`.

---

## Batch U2.3 — Primary Green Button Contrast & Icon Spacing, `AboutDialog` + `SideMenu` Cleanup, and First-Run `DatabaseSetupDialog` Polish

**Branch:** `fix/pu2-b3-buttons-about-setup` · **Issues:** #1082, #1084

### #1082 (User #3 & #5) — Remove `Help & About` from `SideMenu`, unify green primary button WCAG-AA contrast, fix `AboutDialog` blue icons, and add HiDPI button icon spacing

**Severity:** medium · **Size:** M · **Type:** ui/ux · **Gate:** agent (`D57`)
**Skills:** `impeccable` (`audit`, `polish`) → `surgical-patch`

**Problem.**
1. (**User #3a**) Duplicate `Help & About` tile (`btn_help`) remains in POS `SideMenu` after `#1056` moved it to the top header bar (`Shift+F1`).
2. (**User #3b**) `AboutDialog` tints primary green button icons cyan (`ThemeService.get_accent_color()`).
3. (**User #3c**) QSS-styled `QPushButton`s (`AboutDialog`, `Pay`, `+ Add User`, etc.) render zero horizontal gap between icon and text.
4. (**User #3d & #5**) Primary green buttons render dark navy text (`#001F3F`) or mismatched white-icon/black-text (`UserView`).

**Fix design (locked by `D57`, WCAG AA verified).**
1. **Tokens (`cbpos/ui/styles/tokens.py`):** Add identical keys in both `"Dark"` and `"Light"` dicts:
   - `"PRIMARY_BTN": "#198754"` (`4.53:1` vs `#FFFFFF`)
   - `"PRIMARY_BTN_HOVER": "#157347"` (`5.82:1` vs `#FFFFFF`)
   - `"ON_PRIMARY": "#FFFFFF"`
   - **Never use `#16A34A`** (`3.30:1`, fails WCAG AA). Keep `SUCCESS = "#39FF14"` for positive money/totals text on dark surfaces, and keep `ON_ACCENT` on cyan `{{ACCENT}}` buttons (`#ManagementHeaderPosBtn`, `#SettingsHeaderPosBtn`, `#PayablePayBtn`, `class="accent"`).
2. **All 7 green button QSS selectors (both `dark.qss` and `light.qss`):** Migrate to `background-color: {{PRIMARY_BTN}}; color: {{ON_PRIMARY}};` (hover `{{PRIMARY_BTN_HOVER}}`):
   - `QPushButton[class="primary"]`, `QPushButton#BtnSave`, `QPushButton#PayBtn`, `QPushButton#BtnPay` (`action_panel.py:361`), `QPushButton#BtnFinishSale:enabled`, `QPushButton#BtnApplyDiscount`, `QPushButton#CreditPayBtn` (fixing Dark hover `#163A12` + `#001F3F` bug at `dark.qss:4330`).
3. **HiDPI-safe icon-spacing helper (`cbpos/ui/resources/icons.py`):** Add `Icons.apply_button_icon(btn, name, color, size=18, gap=6)` (plus `Icons.button_icon(...)` returning `(QIcon, QSize)` with `2x` HiDPI pixmap and transparent right padding), setting **both** `btn.setIcon(icon)` and `btn.setIconSize(QSize(size + gap, size))` so Qt does not squash the padded pixmap back into `size×size`. Clear any new cache inside `Icons.clear_cache()`.
4. **Update all Python primary green button & Light-theme icon callers to `tokens["ON_PRIMARY"]` + `Icons.apply_button_icon`:**
   - `cbpos/ui/dialogs/about_dialog.py:268-275` (`ON_PRIMARY` for primary green buttons, `get_icon_color()` for secondary)
   - `cbpos/ui/views/user_view.py:88-105` (register theme callback with `owner=self` so `btn_perms`/`btn_roles` update on Dark↔Light)
   - `cbpos/ui/widgets/action_panel.py:377` (`btn_pay`, `#BtnPay`)
   - `cbpos/ui/views/stock_control_view.py:227` (`btn_new_adjustment`, `class="primary"`)
   - `cbpos/ui/views/warranty_claims_board_view.py:384` (`btn_new_claim`, `class="primary"`)
   - `cbpos/ui/views/credit_book_view.py:385` (`btn_receive_payment`, `#CreditPayBtn`)
   - `cbpos/ui/views/warranty_policies_view.py:78-91` (fix secondary buttons using `"white"` icons invisible in Light theme)
5. **Remove `SideMenu.btn_help` cleanly:** Remove `btn_help`, `_on_help`, and `help_clicked` from `cbpos/ui/widgets/side_menu.py:162, 272-276, 452-454`; remove `self.sales_view.side_menu.help_clicked.connect(self.open_about_dialog)` from `cbpos/ui/main_window.py:116` (keep header `about_requested` and keep `side_menu.help_about` i18n key). Update `tests/ui/shell/test_about_dialog.py:227-325` and `tests/ui/shell/test_issue_1056_global_help_about.py:47` in their own test commit per §0.3.

**Tests (write first).**
- `tests/guardrails/test_colour_tokens.py::test_issue_1082_primary_btn_wcag_aa_contrast`: assert WCAG 2.1 contrast `>= 4.5` for `(PRIMARY_BTN, ON_PRIMARY)` and `(PRIMARY_BTN_HOVER, ON_PRIMARY)` in both Dark and Light.
- `tests/ui/shell/test_issue_1082_buttons_about_sidemenu.py`: assert `SideMenu` has no `btn_help`, `Icons.apply_button_icon` sets `iconSize().width() == size + gap`, `AboutDialog` primary buttons use `ON_PRIMARY` (not `ACCENT`), and all 7 green QSS selectors render `{{PRIMARY_BTN}}` / `{{ON_PRIMARY}}`.

---

### #1084 (User #2) — First-run `DatabaseSetupDialog` uses emojis in translation JSONs and has broken `#BtnSave` styling

**Severity:** medium · **Size:** S · **Type:** ui/ux / i18n · **Gate:** agent
**Skills:** `impeccable` (`onboard`, `clarify`, `polish`) → `surgical-patch`

**Problem.** On first run, `DatabaseSetupDialog` renders raw emoji characters (`📊` and `🎪` stored inside `en.json`, `si.json`, and `ta.json`) and sets `objectName="BtnSave"` on **both** cards' action buttons, giving both identical green primary fills.

**Evidence and root cause.**
- `cbpos/i18n/{en,si,ta}.json:3582, 3586`: `"empty_icon": "📊"` and `"demo_icon": "🎪"` (zero other callers).
- `cbpos/ui/dialogs/database_setup_dialog.py:66-123`: duplicate `setObjectName("BtnSave")`; dead `_set_loading()` (`lines 139-143`) calling `QApplication.processEvents()` has zero callers.
- `cbpos/ui/styles/dark.qss:732-735` & `light.qss:733-736`: `QLabel#SetupCardIcon` keeps emoji-era `font-size: 36px;`.

**Implementation steps.**
1. Remove `db_setup.empty_icon` and `db_setup.demo_icon` from `en.json`, `si.json`, and `ta.json`.
2. Update `DatabaseSetupDialog`:
   - Read theme tokens directly from `THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])` (never touch DB / `ConfigService` before DB setup).
   - Render `Icons.get(Icons.STORE, tokens["ACCENT"]).pixmap(40, 40)` for **Start Fresh** and `Icons.get(Icons.INVENTORY, tokens["TEXT_SECONDARY"]).pixmap(40, 40)` for **Demo Data**.
   - Set `btn_empty` as `objectName="BtnStartFresh"`, `class="primary"` and `btn_demo` as `objectName="BtnLoadDemo"`, `class="secondary"`.
   - Delete dead `_set_loading()` method.
   - Set responsive `setMinimumSize(600, 420)` for Sinhala/Tamil text.
3. Update `QLabel#SetupCardIcon` in both `dark.qss` and `light.qss` (remove `font-size: 36px;`, add clean icon badge padding/sizing) and add `QFrame#SetupCard QLabel { background-color: transparent; }` in both themes.

**Tests (write first).**
- `tests/ui/shell/test_issue_1084_database_setup_dialog.py::test_issue_1084_vector_icons_button_hierarchy_and_no_i18n_emojis`: assert `db_setup.empty_icon` and `db_setup.demo_icon` are absent from `en`/`si`/`ta`, both card icon labels have non-null `pixmap()`, `BtnStartFresh` has `class="primary"` while `BtnLoadDemo` has `class="secondary"`, `_set_loading` is removed, and dialog renders cleanly in EN/SI/TA at `1366×768`.

---

## Batch U2.4 — Category Manager and Units Manager Enterprise UI/UX Polish

**Branch:** `fix/pu2-b4-category-unit-managers` · **Issues:** #1085

### #1085 (User #4) — `CategoryManagerDialog` and `UnitManagerDialog` UI/UX overhaul

**Severity:** medium · **Size:** M · **Type:** ui/ux · **Gate:** agent
**Skills:** `impeccable` (`critique` → `audit` → `harden` → `clarify` → `polish`) → `tdd`

**Problem.** Both `CategoryManagerDialog` and `UnitManagerDialog` use cramped pre-Phase-U vertical button stacks, raw hexes, hardcoded `" (inactive)"`, broken `QTreeWidget` alternating-row QSS (`dark.qss:3419-3424`), modal `QMessageBox.information` on routine saves, missing vertical header hiding / status pill / reactivation API on Units, fail-open `_require_inventory_edit` in `UnitService`, and missing `ReadOnlyBanner` on tills.

**Fix design.**
1. **Service layer (`cbpos/core/services/unit_service.py`):**
   - Fix `_require_inventory_edit(session, acting_user_id)` (`lines 20-30`) to **fail closed** (never allow missing actor silently — follow Rule 3 & Rule 9).
   - Add `UnitService.set_active(unit_id: int, is_active: bool, acting_user_id: int | None = None) -> Unit` enforcing `require_catalog_writable()`, `_require_inventory_edit()`, and writing an `AuditLog` entry (`unit_deactivated` / `unit_reactivated`).
   - Write `AuditLog` on `UnitService.delete()` as well.
2. **2-pane master-detail CRUD layout (both dialogs):**
   - `setMinimumSize(680, 480)` and `resize(780, 560)` so neither dialog clips at `1366×768` × 125% Windows scaling (~550 px usable height). Wrap right detail card inside a `QScrollArea` (`QFrame#CrudDetailCard`).
   - Top `ReadOnlyBanner` when `catalog_is_read_only()` is True (disabling inputs/Save/Delete/Reactivate with `_t("catalog.read_only_tooltip")`).
   - **Left master pane:** Search/filter `QLineEdit` (with clear button), `+ New Category` / `+ New Unit` button, `EmptyStateWidget` when empty, properly themed `QTreeWidget` / `QTableWidget` (`SURFACE_1` base + `SURFACE_2` alternating rows, `1px solid {{BORDER}}`, hidden vertical header, right-aligned numeric columns).
   - **Units table 5-column layout:** `0: id (hidden)`, `1: name`, `2: abbreviation`, `3: decimals (right-aligned)`, `4: status` (`StatusPillDelegate`). When an inactive unit is selected, replace/switch `Deactivate` danger button to `Reactivate` secondary button calling `UnitService.set_active(..., True, ...)`.
   - **Right detail card (`QFrame#CrudDetailCard`):** Mode heading ("New ..." vs "Edit ...: <Name>"), aligned form fields with inline `[error="true"]` label (for blank required fields; keep `QMessageBox.warning` for service-layer `ValueError`s to preserve `test_unit_manager_translates_service_errors.py`), action row (`Save/Update` primary, `btn_clear` secondary, separated `Delete/Deactivate` danger), and quiet auto-clearing inline status label (safe `QTimer` owned by dialog — zero `QMessageBox.information` on routine save).
   - **Dialog footer:** `make_close_footer()` wired to `self.btn_close` (preserving `btn_clear` and `btn_close` attributes with `class="secondary"` required by `test_dialog_button_class_consistency.py:29-45`, and keeping `CategoryManagerDialog` tree column resize modes required by `test_category_manager_tree_columns.py:22-29`).
   - Catch `(ValueError, PermissionError, ReadOnlyCatalogError)` cleanly in `UnitManagerDialog` so auth/read-only errors never crash unhandled.
3. **Tokens, QSS, and i18n:**
   - Replace raw hexes (`#00BCEB`, `#FFFFFF`) in `category_manager.py` with `THEME_TOKENS` (`tokens["ACCENT"]`, `tokens["ON_ACCENT"]`).
   - Fix `QDialog#CategoryManagerDialog QTreeWidget` (`dark.qss:3419-3424`, `light.qss:5111-5117`) and add paired rules for `QDialog#UnitManagerDialog QTableWidget`, `QFrame#CrudDetailCard`, and quiet status feedback in both `dark.qss` and `light.qss`.
   - Add trilingual EN/SI/TA keys: `common.inactive_suffix`, mode headings (`category.new_title`, `category.edit_title`, `unit.new_title`, `unit.edit_title`), search placeholders, `+ New Category` / `+ New Unit`, `unit.col_status`, `unit.btn_reactivate`, `unit.name_label`, quiet save feedback strings (removing `_t("common.name") + ":"` concatenation at `unit_manager.py:101`).

**Tests (write first).**
- `tests/domain/test_issue_1085_unit_service.py`: `test_issue_1085_unit_set_active_audits_and_fails_closed_without_actor`.
- `tests/ui/inventory/test_issue_1085_category_and_unit_managers.py`:
  - `test_issue_1085_category_manager_search_inline_validation_and_readonly_guard`
  - `test_issue_1085_unit_manager_quiet_save_status_pill_reactivate_and_readonly_guard`
- Full §0.7 UI gate screenshots (`1366×768`, Dark & Light, EN/SI/TA).

---

## Batch U2.5 — Consistent `PageHeader` Rollout Across `ManagementView`

**Branch:** `fix/pu2-b5-management-page-headers` · **Issues:** #1086

### #1086 (User #12) — Roll out `PageHeader` (and `DetailHeader` on Customer Ledger) across standard `ManagementView` screens and views

**Severity:** medium · **Size:** M · **Type:** ui/ux · **Gate:** agent (`D58`)
**Skills:** `impeccable` (`layout`, `clarify`, `polish`) → `surgical-patch`

**Problem.** `Purchasing → Purchase Orders` and `Purchasing → Payables` mount `PageHeader` (icon + bold title + 1-line description), while sibling tabs and older Management screens lack consistent orientation headers.

**Per-screen contract (locked by `D58`).**
1. **`PageHeader` tweak (`cbpos/ui/widgets/page_header.py:44-66`):** Align `_icon_label` with `Qt.AlignmentFlag.AlignTop` so it stays anchored to the title when SI/TA subtitles wrap to 2 lines, and tighten bottom margin to `8px` to preserve table rows on `1366×768`.
2. **Inactive Warranty tabs perf:** Pass `load_on_init=False` when constructing `WarrantyPoliciesView` / `WarrantyClaimsBoardView` where inactive.
3. **Standard screens receiving `PageHeader(icon_name, title, subtitle, actions=...)` (folding primary action into `actions=` to avoid stacked toolbar rows; `ReadOnlyBanner` sits directly below `PageHeader`):**
   - `PurchaseView` Tab 0 (`Suppliers`) & Tab 2 (`Goods Received` list page 0 only — leave `grn_tab` form page 1 untouched)
   - `InventoryView` (`inventory_view.py:126-181`)
   - `CreditBookView` Page 0 (`Customers` list, `credit_book_view.py:101-125`)
   - `DocumentBrowserView` (`document_view.py:120-137`, moving `new_proforma_btn` into `actions=[...]`)
   - `UserView` (`Users` tab & `Activity Log` tab, `user_view.py:54-103`)
   - `PromotionView` (`promotion_view.py:68-85`, moving `btn_add` into `actions=[...]`)
   - `StockControlView` subtabs: `ReorderView`, `StockTakeView`, `StockAdjustmentsTab` (`stock_control_view.py:229-272`)
   - `WarrantyPoliciesView` (`management_view.py:317-319`, replacing `lbl_title`) and modal `WarrantyClaimsBoardView` (`warranty_claims_board_view.py:90-92`, replacing `lbl_title`) — **note:** these are NOT tabs in `ManagementView`; `WarrantyClaimsBoardView` is a modal `QDialog`.
4. **`CreditBookView` Page 1 → `DetailHeader`:** Replace `CreditHeaderCard` with `DetailHeader` (title, subtitle, status badge, `MetricSpec` list). Put **only the primary action (`Receive Payment`)** in `DetailHeader.nav_row` and keep the remaining 4 secondary actions on a wrapped compact bar below (preventing 5-button horizontal overflow at `1366×768` in SI/TA). Preserve `#CreditAdjustBtn` and `#CreditEditBtn` objectNames (`test_credit_adjust_balance_button_color.py`). Remove obsolete `QWidget#CreditBookView QLabel` from `dark.qss:3367` **and** shrink `_KNOWN_DARK_ONLY` in `tests/guardrails/test_qss_theme_parity.py:16`.
5. **Explicitly untouched layouts:** `DashboardView` (overview bar), `ReportViewer` (full-height splitter), and `PriceListView` (full-height splitter).
6. **i18n:** Add concise EN/SI/TA `*.subtitle` keys (and reuse existing screen titles) for every migrated view, validated with `uv run python scripts/validate_translations.py --strict`.
7. **Update existing colliding test (separate commit per §0.3):** Update `tests/ui/shell/test_management_screens_page_header.py` (`TestManagementScreensNoPageHeader`) to reflect `D58` (asserting `_page_header` IS mounted on migrated standard screens and NOT on untouched `DashboardView`/`ReportViewer`/`PriceListView`).

**Tests & UI Gate.**
- `tests/ui/shell/test_issue_1086_management_page_headers.py::test_issue_1086_standard_management_surfaces_mount_page_header_and_retranslate`: verify visible `PageHeader` with non-empty title & subtitle across `en`, `si`, `ta` and non-clipping at `1366×768` in Dark and Light themes.
- Full §0.7 UI gate screenshots (`1366×768`, Dark & Light, EN/SI/TA) attached to the PR.

---

## Phase exit gate

- [ ] All 9 Phase U2 items (`#1078`..`#1086`, covering user reports #1–#12) merged to `main` via `--merge` PRs and verified `CLOSED` on GitHub.
- [x] Locked owner decisions for `Q5`–`Q8` appended to `DECISIONS.md` (`D55`–`D58`) and hardened via EGM Goldfish audit (`2026-12-24`).
- [ ] `alembic upgrade head` verified on a copy of `cbpos.db`, an empty DB via `DatabaseSetupService`, and PostgreSQL CI job.
- [ ] Zero emojis in `cbpos/i18n/{en,si,ta}.json` (`db_setup.*`), `uv run python scripts/validate_translations.py --strict` green, and any draft SI/TA strings recorded in `PROGRESS.md`'s i18n review list.
- [ ] Warm `SettingsView` construction time `< 200 ms` (verified `103.9 ms` offscreen in Batch U2.1); monitor macOS live walkthrough for `IMKClient Stall detected`.
- [ ] Full test suite (`QT_QPA_PLATFORM=offscreen uv run python -m pytest -q -n auto`), `uv run pre-commit run --all-files`, and `graphify update .` green on `main`.
- [ ] §0.7 UI gate screenshots (`1366×768`, Dark & Light, EN & SI/TA) captured and verified for every modified UI surface.
