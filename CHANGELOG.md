# Changelog

All notable changes to this project will be documented in this file. Never delete added changes; you may rewrite them, but never delete.

## [Unreleased]

## [1.5.0] - 2026-12-26

### December 30 update

- Existing 1.5.0 testers can install the refreshed `CBPOSSetup-1.5.0.exe` over their current installation. Back up first, close CB POS and keep the shop database. The version check only announces higher versions.
- Recognize unversioned v1.3.0 SQLite shops, verify a local snapshot before migration and provide recovery after interruptions. Block incompatible schemas.
- Use the arrow keys and Enter to select a suggested product at checkout. Duplicate names open Advanced Search.
- Browse price lists by name and status, then edit prices in the full content area. Refresh changed or deleted lists when returning.
- Fit Management and Settings navigation to the available height. Give update, receipt logo, hardware and other form hints the available row width.

### Windows pre-launch rebuild

- Restore packaged login and sales screens after fresh and demo setup. Preserve existing data during setup and upgrades.
- Handle Windows database paths, saved network credentials and report email auditing.
- Expand demo history with a month of sales, expiry batches, quotations, purchase orders, payments and claim timelines.

### Added — Warranty & Repairs (Phase 9)

- **Warranty policies & product assignment (#821)**: Configurable `WarrantyPolicy` models and CRUD management screen with default policy assignment per product.
- **Per-unit warranty registration & serial capture (#822, #823, #824)**: Automatic per-unit warranty registration on checkout with serial number capture and warranty certificate printing.
- **Warranty lookup & claims workflow (#825, #826)**: Lookup by serial, phone, or receipt, plus a full Warranty Claims Board tracking intake through resolution.
- **Claim resolution & supplier RMA (#827, #828)**: Repair, replacement, credit, and refund claim resolution flows with supplier RMA dispatch and waybill PDFs.
- **Extended plans & warranty reporting (#829, #830)**: Extended warranty plans and 5 dedicated warranty reports (Active Warranties, Expiring Warranties, Claims Register, Claims by Product/Supplier, and Claim Cost).

### Added — Batch/Expiry Tracking, Autosave, Price Board & Feature Flags (Phase 10B)

- **Batch & expiry FEFO tracking (#926)**: `ProductBatch` model with Alembic migration, `BatchService` FEFO allocation engine, `BatchPicker` dialog, per-batch stock takes, dashboard expiring tile, ProductEditor/GRN/StockAdjustment batch UI, and LAN sync 1.7 concurrency support (ADR 0003).
- **Power-cut bill autosave & recovery (#932)**: Continuous autosave of in-progress POS carts with crash/power-cut detection and one-click recovery on next launch.
- **Daily Price Board & bulk adjustments (#931)**: Fast daily price board with inline price updates, bulk adjustment tools, and instant barcode label printing.
- **Purchase-unit conversion for GRNs (#937)**: Receive supplier deliveries in pack/case units with automatic conversion into base selling units and weighted average cost (AVCO) calculation across the PO → GRN lifecycle.
- **Feature flags & shop presets (#942)**: Configurable `FeatureFlag` toggles with live UI gating and shop-type presets (general retail, pharmacy, electronics, hardware, etc.).

### Added — Reports Catalog Hub & Unified Templates (Phase U / U2)

- **Reports Catalog Hub (PR #1105)**: Full-width Reports landing experience with categorized hub cards, transparent `DateRangePicker`, auto-run support, KPI summary cards, and feature-gated visibility.
- **23 registered reports (PR #1105)**: Expanded to 23 reports across 5 categories, adding `SalesByProductReport` and `DiscountsOverridesReport` alongside the 5 warranty reports.
- **Unified Corporate Navy templates & `EmailReportDialog` (PR #1106)**: Consistent Corporate Navy PDF, Excel, and print templates across all reports, plus a redesigned `EmailReportDialog` with live preview and SMTP handling.

### Added — Packaging, Fonts & Installer (Phase 10A)

- **64-bit Windows installer (#815)**: Switched Inno Setup configuration to native 64-bit mode (`x64compatible`, Windows 10 minimum), automatic 32-to-64-bit upgrade path bridging (`HKLM32` lookup + legacy key cleanup), `CBPOSAppMutex` running-instance guard, strict `%LOCALAPPDATA%` user-data preservation, high-DPI Corporate Navy wizard artwork, and bundled A–Z `docs/UserGuide.pdf`.
- **Receipt font choice (#925)**: Configurable receipt font selection supporting crisp multilingual thermal output.

### Changed — Design System, UI/UX & Async Architecture (Phase U / U2)

- **Dark & Light design system overhaul**: Unified `PageHeader`, `DetailHeader`, `FormCard`, and `FilterBar` components rolled out across Management, Settings, and Credit views; removed `ModalDimmer`; improved emerald primary button contrast, radio indicators, icon spacing, and Sinhala/Tamil layout headroom (6,455 dark / 6,463 light QSS lines).
- **2-pane CRUD overhauls & Settings polish (PR #1094)**: Redesigned `CategoryManagerDialog` and `UnitManagerDialog` with hardened `UnitService`, polished `AboutDialog`/`SideMenu`/`DatabaseSetupDialog`, added live receipt preview and Network stepper in Settings, and compacted dialog headers.
- **Dashboard & stock control screens (PR #1070–#1076)**: Added dashboard date filter, redesigned Purchase Orders screen, focused New GRN workflow, Supplier Payment dialog, Payables shared headers, and hardened Stock Control screens.
- **CSV/Excel import template overhaul (PR #1098)**: Feature-aware import templates, compact mapping rows, and clean export round-tripping.
- **Off-UI-thread QThread workers (PR #1065–#1069, `a4106266`)**: Moved startup, navigation, document browsing, network setup, checkout, purchasing, and report work onto background workers, and fixed `_BackgroundJobs` signal ordering so workers stay tracked until their own `finished` signal arrives on the UI thread.

### Fixed — Security, Integrity, Migrations & Stability (Phases 1–8, U / U2)

- **Schema self-healing & startup migration safety**: Fail-closed database initialization, schema drift repair on startup, PostgreSQL schema ownership checks, backup/restore verification, and 70 Alembic migrations supporting SQLite and PostgreSQL.
- **Auth, permissions & secret safety**: Database-backed PIN brute-force lockout, session ownership, TLS pinning for LAN sync, DPAPI/encrypted secret safety, repaired permission catalogue and tab gating, and complete audit logging for critical actions.
- **POS checkout, scanner & dialog fixes (PR #1101–#1104)**: Fixed `BarcodeScanner` deleted-widget crash, `ReceivePaymentDialog` completer selection/empty state/hint clipping, `ProductEditor` warranty preview and 69 missing i18n keys, GRN/PromotionDialog stalls (`IMKClient`), Stale Shifts and Refund dialogs, instant scan (D61), and credit override (D62).
- **Core accounting & tax integrity**: Fixed stored tax facts, tax liability/filing reports, P&L/cash/sales report semantics, customer/supplier aging and statements, refund/void state machines, GRN/reorder/stock-take concurrency, and reprint truth (`ORIGINAL` / `COPY ONLY`).
- **Thermal barcode & multilingual receipt/PDF fixes**: Fixed barcode sizing, raster wrapping, printer transport selection, scheduler callback lifecycle, USB/writable-drive exports, and translation coverage (4,129 keys; 98% Sinhala and Tamil, 0 critical validation issues).

### Added — Packaging and Printing Improvements (Phase 10A.1)

- **Slimmed bundled Noto fonts (#923)**: Removed unused italic files and subsetted Noto Sans Latin fonts to essential characters and symbols, reducing font bundle size from 6.39 MB to 1.83 MB (~71% reduction) while preserving all UI weights (400, 500, 600, 700) and typographic naming records.
- **Vector Sinhala and Tamil A4 Invoices via HarfBuzz shaping (#924)**: Replaced 300 DPI PNG rasterization in commercial invoices, statutory VAT tax invoices, warranty certificates, and RMA waybills with native ReportLab vector text shaped by `uharfbuzz`. Sinhala and Tamil invoice text is now crisp vector glyphs and prints sharply at any resolution.
  *Note on PDF text extraction*: Copied or searchable ligature clusters in generated PDFs may not reproduce perfectly due to ReportLab ToUnicode mapping limitations with complex Indic scripts; visual rendering and physical printing are completely sharp and unaffected.

### Added — Pre-Release Remediation & Hardening (Phase 8)

- **Automatic update check and prompt (#808)**: Background check against GitHub Releases API with deferred non-blocking startup query, user-facing prompt, and skip option.
- **Shift opening and closing validation (#881)**: Reconciled cash drawer floats, cash discrepancy tracking, and audit trail for shift lifecycle.
- **Background automation scheduler (#882)**: Headless background scheduler service for recurring tasks (database backups, report generation, cleanup).
- **Statutory 2026 VAT Tax Invoice compliance (#814)**: Mandated `YYMMM_QQQQ_XXXXX` serial format, complete supplier and buyer particulars snapshot, amount in words, and explicit `ORIGINAL` / `COPY ONLY` markings.
- **Licensing and Legal compliance (#817)**: Official GNU General Public License v3.0 (`LICENSE`), comprehensive `PRIVACY.md` detailing zero telemetry and local storage, and deterministic `THIRD_PARTY_NOTICES.txt` generator from lockfile.
- **About and Help dialogs (#816)**: Centralized `AboutDialog` showing application version, build date, GPLv3 license, privacy policy, third-party notices, and sanitized bug reporting links.
- **Accurate multilingual label preview and sizing (#819)**: Real barcode generation via python-barcode replacing mock hash bars, trilingual name rendering via text rasterization, and presets (50×30 mm, 40×25 mm, 58 mm, custom).
- **Pre-release documentation truth alignment (#818)**: Corrected documentation drift across README, CLAUDE.md, TAX.md, and specifications to align with shipped behavior.

### Added — Full API documentation coverage + Sphinx docs build

- **Docstring coverage: 51% → 98.8%** (1,385/1,402 public classes/functions across `cbpos/`; the remaining gap is entirely `tests/`, deliberately out of scope since test names are self-documenting).
- **Sphinx API reference regenerated from 5 hand-picked files to the full 142-module `cbpos/` package** via `sphinx-apidoc`, so it can no longer silently go stale the way the old hand-maintained `docs/api_reference.rst` did.
- **Root-caused and fixed a real SQLAlchemy/Sphinx-autodoc bug**: importing `cbpos.core.models` a second time in the same process crashed (SQLAlchemy's declarative Table/mapper registry is a process-global singleton) — reproducible independently of Sphinx. Fixed with a one-line documented pre-import in `docs/conf.py`.
- **106 Sphinx build warnings fixed to 0 visible**, each root-caused rather than suppressed blind: PyQt6's `pyqtSignal` and SQLAlchemy's `MetaData` leaking their own library docstrings into ours (autodoc hook), missing `myst_heading_anchors` config (22 broken TOC links), a handful of real docstring RST bugs, and `docs/TAX.md`'s heading hierarchy.
- **`ruff`'s pydocstyle rules (D101/D102/D103) now enforced on every commit** for `cbpos/` — a docstring-less new class or function fails `pre-commit`/CI going forward, scoped to skip `tests/`, `scripts/`, and Alembic's auto-generated migrations.
- Removed 3 dead scaffold packages found while auditing autodoc's output: `cbpos/infrastructure/{repositories,database}/` and `cbpos/ui/controllers/` (empty `__init__.py`, zero references anywhere).
- `docs.yml` CI workflow builds the full docs on every push touching `docs/**` or `cbpos/**/*.py` and uploads them as a private, collaborator-only build artifact — **not published to GitHub Pages**, since CB-POS is closed-source software and Pages is public. Revisit if the project ever open-sources.

### Changed — Documentation reorganization

- Root-level docs pruned to what GitHub expects there (`README.md`, `CHANGELOG.md`, `SECURITY.md`) plus `PRODUCT.md` (a tool-convention file); `PROJECT_OVERVIEW.md` and `Roadmap.md` moved into `docs/`, alongside the existing `TAX.md` and `onboarding.md`.
- Two project-inception planning docs (`PRD.md`, the original "Software Architecture Document") moved to `docs/archive/`, marked superseded, and excluded from the Sphinx build — kept for history, not treated as current.
- `README.md` gained a Documentation table linking every doc in one place.

### Changed — Migrate dependency management from pip to uv

- `requirements.txt` replaced with `pyproject.toml`'s `[project.dependencies]` (runtime) and `[dependency-groups]` (`dev`, `build`) — `uv.lock` pins exact resolved versions and is committed.
- `release.yml`'s Windows installer build now uses `astral-sh/setup-uv` + `uv sync --locked --no-dev --group build`, installing only packaging tools, not the full dev/test toolchain.
- New contributor setup is `uv sync` instead of `python -m venv` + `pip install -r requirements.txt` (updated in `README.md`, `docs/onboarding.md`, `.github/copilot-instructions.md`, and the macOS setup workflow).

### Fixed — Reliability hardening

- **Global crash handler**: an uncaught exception on the packaged Windows build previously vanished into nowhere (no console); `sys.excepthook` now logs it via the existing rotating log handler before the process exits, so a crash report survives to be diagnosed.
- **Atomic settings/encryption-key writes**: `ConfigService` now writes `settings.json` and the encryption key to a temp file first, then `os.replace()`s it onto the real path — a crash or power cut mid-write can no longer leave either file truncated or half-written.
- **PyQt6 compatibility**: Fully compatible with PyQt6 6.11.0+ (no artificial cap; resolved in uv.lock).

### Added — Complete Sinhala/Tamil Trilingual Translation

- **Full UI translation coverage**: Translated the remaining ~700+ untranslated keys across document browser, admin tools, stock take, user management, report viewer, data export, shift closing, keyboard shortcuts, update dialog, receipt options/strings/reprint, database setup, setup wizard, and payment methods — bringing translation coverage to 2,090 keys, 97%+ translated in both Sinhala and Tamil, in casual native-speaker register matching the app's established tone.
- **Translation validation**: Ran `scripts/validate_translations.py --strict` (0 missing keys, 0 format-parameter issues), a full key-parity audit (2,090/2,090 keys match across en/si/ta), and a duplicate-value cross-reference audit confirming no copy-paste translation errors remain.

### Fixed — i18n bugs found during translation audit

- **Hardcoded enum values shown to users**: A log-level filter combo (Admin Tools) and a promotion-type combo displayed raw internal constants (`WARNING`/`ERROR`, `PERCENTAGE`/`FIXED_AMOUNT`/`BOGO`) directly instead of translated labels — neither was ever wired to `_t()`. Rewired both to display a translated label while keeping the underlying stored/compared value unchanged.
- **Broken format placeholder**: `stock_history.title` referenced `{product}` in Sinhala/Tamil when the code actually passes `name=...`, silently showing a literal `{product}` in the dialog title bar instead of the product name.
- **Duplicate JSON key**: A duplicate top-level `"errors"` key existed in all three translation files — JSON parsers silently keep only the last occurrence, so an entire block (`insufficient_stock`) was unreachable dead data. Merged and translated.
- **Stale cross-references to translated labels**: Several messages told users to navigate to a menu item or click a button by its English name (e.g. "Settings > Hardware", "Host, Database Name, Username", quoting `"Mode"` or `'Use Gmail'`) after those labels had since been translated elsewhere, which would confuse a Sinhala/Tamil-only user. Updated all references to match the actual translated labels.
- **Register/vocabulary consistency**: Fixed several places using archaic literary verb forms or formal/clinical phrasing inconsistent with the casual, spoken-register tone used throughout the rest of the app (most notably the entire `setup_wizard` — the first screen every new shop owner sees — and the shared `errors` section used across many features), plus vocabulary drift for "export" (native word vs. loanword) and "role" (Tamil) between sections.

## [1.3.0] - 2026-09-27 (Pre-release)

### Added — Multi-Terminal LAN Sync

- **Multi-terminal LAN sync architecture**: Connect 2-10 registers over a LAN cable with zero internet required. One PC acts as the Main (hub), others connect as Terminals. Uses SQLite-based HTTP/JSON sync over standard Python `http.server` — zero external dependencies.
- **Sync Server** (`sync_server.py`): HTTP server runs as a QThread on the Main PC. Endpoints: `/sync/register` (terminal announces itself), `/sync/heartbeat` (health check), `/sync/pull-catalog?since=ISO` (incremental catalog download for 12 tables), `/sync/pull-stock` (current stock quantities), `/sync/push-transactions` (receive sales with nested items/payments), `/sync/push-audit` (receive audit logs). Handles multiple concurrent terminals with thread-safe request processing.
- **Sync Client** (`sync_client.py`): Background QThread on Terminals with auto-register → initial full sync → push/pull loop (configurable interval, default 3s) → auto-reconnect with exponential backoff. Pushes unsynced sales, purchases, stock movements, cash movements, shifts, and audit logs. Pulls catalog updates (products, categories, customers, users, suppliers, promotions, payment methods, price lists, composite items, units). Connection state signaling (`connected`, `syncing`, `disconnected`, `error`).
- **Sync Protocol** (`sync_protocol.py`): JSON serialization layer that preserves `Decimal` as string (never floats — money-safe), ISO 8601 datetime encoding, envelope format with protocol versioning, and bidirectional `model_to_dict` / `dict_to_model` conversion for all 30 SQLAlchemy models including relationship serialization.
- **Schema extensions for sync**: Added `last_modified` (DateTime, auto-updated) to 12 catalog tables for incremental sync. Added `synced` (Boolean, default False) to 9 transaction tables for push tracking. Added `origin_terminal_id` to `documents` table to identify source terminal. New `sync_logs` table (direction, type, record count, status, timestamps) and `sync_queue` table (outbox pattern).
- **Alembic migration** (`91ce190ffa8b`): Adds all sync columns and tables with SQLite-safe `server_default` values for existing data compatibility.
- **Sync Status Widget** (`sync_status_widget.py`): Compact colored-dot indicator in the main window top bar. 🟢 Synced, 🟡 Syncing (N pending), 🔴 Disconnected, 🟣 Main PC (N terminals). Clickable for detailed sync info tooltip (mode, address, pending records, last sync time). Auto-hidden in standalone mode.
- **LAN Sync settings tab**: New Tab 4 in Settings → Network with terminal mode selector (Standalone / Main PC / Terminal), terminal ID, sync server port, Main PC address input, sync interval, and "Test Sync Connection" button that pings the heartbeat endpoint and shows protocol version.
- **Origin terminal stamping**: `TransactionService._execute_sale()` and `process_refund()` now set `origin_terminal_id` at document creation time, ensuring provenance tracking before sync occurs.
- **Restart-required detection**: Settings save detects `terminal_mode` changes and prompts for app restart (sync threads start at boot).
- **24 unit tests for sync protocol**: Covers SyncEncoder (Decimal/datetime/date), model roundtrips (Product, Sale with relationships, SyncLog), boolean coercion, None handling, Decimal precision preservation, envelope creation/validation (valid, missing fields, version compatibility), table-model mapping for all 30 tables, and full push-payload simulation.

### Added — Configuration

- **6 new config settings**: `terminal_mode` (standalone/main/terminal), `sync_server_port` (default 5555), `main_pc_address`, `sync_interval_seconds` (default 3), `terminal_id`, and `main_pc_address` — all managed through the Settings UI with sensible defaults.

### Changed

- **MainWindow lifecycle**: `closeEvent` now stops sync server/client threads before backup-on-close. Sync thread references stored on window for proper lifecycle management.
- **App bootstrap** (`main.py`): After creating MainWindow, checks `terminal_mode` config and starts `SyncServer` (main mode) or `SyncClient` (terminal mode) with Qt signals wired to the status widget.

## [1.2.5] - 2026-03-12

### Added

- **Database-backed brute-force lockout**: PIN lockout state (failed attempts, locked_until) now stored in User model columns instead of in-memory dict. Persists across restarts and shared across terminals in network mode (#169).
- **Terminal-aware models**: Added `terminal_id` column to Document, StockMovement, and Shift models. All sales, stock movements, and shifts now record which terminal processed them (#160).
- **Per-terminal settings**: Printer, language, theme, and other hardware settings are now stored per-terminal in network mode using terminal-prefixed keys (e.g., `TERM-01.printer_type`). Terminals no longer overwrite each other's configuration (#164, #172).
- **Concurrent session detection**: Login now checks AuditLog for active sessions on other terminals and logs a warning if the same user is logged in elsewhere (#161).
- **Document number terminal placeholder**: Document number format patterns now support `{T}` and `{terminal}` placeholders for terminal-specific numbering (#182).
- **Serializable transaction isolation**: `Database.get_session(serializable=True)` sets `SERIALIZABLE` isolation level for PostgreSQL, used by document numbering and credit operations (#163).
- **Network resilience**: Database session manager retries transient `OperationalError` up to 2 times in network mode (#159).
- **CategoryService expanded API**: Added `get_by_id()`, `get_top_level_with_subcategories()`, `get_descendant_ids()`, `get_product_count_for_ids()`, `delete_with_descendants()` methods and `parent_id` support in `update()` (#162).
- **Error message translation utility**: `translate_error()` maps common English service errors to i18n keys at the UI boundary. Added 7 error keys to en/si/ta translations (#179).
- **Unit tests for 3 critical services**: Added 18 tests covering CustomerCreditService (payments, credit sales, adjustments, ledger), ShiftService (start, duplicate, close with variance), and CategoryService (CRUD, descendant tree, product constraints) (#177).
- **Split god classes into focused services** (#180):
  - `TransactionService` (685 → 526 lines): Extracted `SaleQueryService` and `SuspendedTransactionService`. Added shared helpers for composite item handling and receipt printing.
  - `ReceiptBuilder` (804 → 30-line facade): Extracted `BaseReceiptBuilder`, `SalesReceiptBuilder`, `VoidReceiptBuilder`, `RefundReceiptBuilder`, `ProformaReceiptBuilder`, `StatementReceiptBuilder`. Backward-compatible facade preserves all existing imports.

### Fixed

- **Architecture: core layer imported UI dialog**: `permission_helper.py` directly imported `ManagerOverrideDialog`. Replaced with pluggable callback pattern via `set_override_handler()` (#158).
- **Float division in pricing service**: Changed `/ 100` to `/ Decimal("100")` and wrapped promo values in `Decimal(str())` (#174).
- **Unvalidated stock movement types**: Added `_VALID_MOVEMENT_TYPES` frozenset validation at top of `record_movement()` (#185).
- **Printer subprocess blocks UI thread**: Changed `subprocess.run()` to non-blocking `subprocess.Popen()` in printer service (#184).
- **Payment service missing error handling**: Complete rewrite with name validation, duplicate checking, referential integrity in delete (deactivates instead of deleting if method has sales), and proper `session.expunge()` (#186).
- **Insecure file permissions**: Settings file and encryption key now written with 0600 permissions via `os.open()` (#156).
- **Document number race condition**: Document numbering now uses serializable isolation with proper YEARLY/MONTHLY scope filtering and 5 retries (#157).
- **Customer credit race condition**: Payment and credit sale operations now use serializable isolation with row-level locking (#165).
- **Shift not terminal-aware**: `start_shift()` and `get_current_shift()` now filter by terminal_id, preventing cross-terminal shift conflicts (#166).
- **N+1 query in data export**: Added `joinedload(Product.category)` and `joinedload(Product.unit)` to product export query (#168).
- **Optimistic locking not handled**: `update_product()` and `adjust_stock()` now catch `StaleDataError` and raise user-friendly messages (#178).
- **DB calls in UI dialogs (MVC violation)**: Removed all direct `Database()` calls from `category_manager.py`, `category_dialog.py`, and `product_editor.py` — now use service layer exclusively (#162).
- **Duplicate tax calculation in refunds**: Refund now mirrors original sale's stored tax values instead of recalculating from total, fixing incorrect tax on sales with exempt items (#176).
- **Hardcoded tax rate labels on receipts**: Receipt tax labels now read VAT/SSCL rates from config instead of hardcoded 18%/2.5% (#176).
- **Error messages always English**: Added `translate_error()` utility for mapping service errors to i18n keys at the UI boundary (#179).
- **Refund stock audit trail missing**: `process_refund()` now uses `StockService.record_movement()` for proper audit records, matching `void_sale()` behavior (#180).

## [1.2.4] - 2026-03-12

### Changed

- **Sidebar defaults to expanded**: New installs now show the sidebar expanded by default instead of collapsed, so users can immediately see navigation labels.
- **Settings sidebar now includes POS/Sales and Logout buttons**: Matches the management sidebar — users can quickly jump to POS view or log out from settings without going back first. Both buttons prompt for unsaved changes before navigating.
- **Shared `CollapsibleSidebar` widget**: Extracted ~120 lines of duplicated sidebar code from `ManagementView` and `SettingsView` into a reusable `CollapsibleSidebar` widget (`cbpos/ui/widgets/collapsible_sidebar.py`). Both views now use the same widget — single source of truth for sidebar layout, animation, collapse/expand, and theme updates.
- **Responsive sidebar**: Both sidebars auto-collapse when the window width drops below 1024px and auto-expand when it widens again, ensuring usability on smaller displays and resolutions.
- **Smart settings footer**: Save Changes / Cancel footer is now hidden on operational pages (Payment Methods, Data Safety, Admin Tools) that auto-save per action. Footer only appears on config pages (Shop Info through Network) where batch save is needed.

### Fixed

- **Sidebar button spacing too tight**: Added `min-height: 36px` and vertical padding (`8px`) to sidebar nav buttons (`SidebarButton`, `BtnPos`, `BtnLogout`) in both dark and light themes. Menu items no longer overlap or feel cramped in packaged builds.

## [1.2.3] - 2026-03-12

### Added

- **VAT lock/unlock system**: All tax-related UI (dashboard Tax Today panel, cart tax labels, invoice tax rows, receipt tax breakdowns, customer VAT field, tax reports) is now hidden when `vat_registered` is `False` (the default). Enabling VAT in Settings → Tax tab instantly unlocks all tax features — no restart needed.
- **`TaxService.is_vat_active()`**: Single source of truth for VAT status, used by all UI components and services to gate tax visibility.
- **`requires_vat` report flag**: `TaxLiabilityReport` and `TaxFilingSummaryReport` are hidden from the report sidebar when VAT is off.
- **Light theme: 13 missing selector groups**: Added `CategoryManagerDialog`, `UnitManagerDialog`, `ReceivePaymentDialog`, `BalanceFrame`, `DocDetailsPanel`, `FilterBar`, `BtnTestConnection`, `NetworkWarningLabel`, and `BtnApplyDiscount:pressed` selectors adapted to light palette.

### Fixed

- **Dashboard Tax Today panel unstyled**: `QFrame#TaxTodayPanel` was missing from the grouped dashboard panel selector in both dark and light themes — now included.
- **Non-VAT businesses saw confusing "Rs. 0" tax values**: Tax labels in cart, dashboard, document details, and invoices always displayed even when VAT was off. Now hidden entirely for non-VAT businesses.
- **Historical invoice/receipt reprints preserved**: Reprinting old sales with tax values still shows original tax data (gated on `is_vat_active() OR sale.tax_vat > 0 OR sale.tax_sscl > 0`). Covers sale receipts, void receipts, refund receipts, document detail view, and both invoice types.
- **Invoice VAT reg tautology**: Fixed `if vat_number and (... or vat_number)` condition that always evaluated true — VAT registration line now correctly hidden when VAT is off.
- **Receipt tax breakdown toggle**: Kept always-enabled in receipt settings to allow one-pass setup (enable VAT + tax breakdown in the same save). Runtime gating in `ReceiptBuilder` handles the actual behavior.
- **Item tax exemptions checkbox active when VAT off**: Now disabled alongside tax rate fields when VAT is unchecked in Settings → Tax tab.
- **Report sidebar spacing with filtered categories**: Fixed leading spacer when first category was skipped due to VAT filtering.

## [1.2.2] - 2026-03-11

### Added

- **Sale History dialog**: New `SaleHistoryDialog` accessible from the side menu "Sales History" button. Browse recent sales with quick filter buttons (Today/Yesterday/This Week/This Month), debounced search by receipt # or customer name, sale details with line items, receipt reprinting, and inline refund processing with permission checks.
- **Improved refund flow**: Side menu "Refund" button now opens the Sale History dialog instead of the old manual-entry RefundDialog. Users can visually browse and select a sale to refund instead of typing invoice numbers. The ActionPanel "Ref" button retains the old behavior for backward compatibility.
- **First-run database setup dialog**: New users now choose between "Start Fresh" (empty database with only admin account) or "Load Demo Data" (80+ products, sample sales, customers). Shown automatically on first launch after the setup wizard.
- **DatabaseSetupService**: New service (`database_setup_service.py`) with `create_empty_database()` (minimal: permissions, roles, admin user, void reasons, payment methods, units) and `create_demo_database()` (full seed data).

### Fixed

- **"Sales History" side menu button was non-functional**: The `history_clicked` signal from `SideMenu` was never connected in `main_window.py`. Now wired to open the Sale History dialog.
- **PyInstaller missing modules**: Added `collect_all()` for `qtawesome`, `reportlab`, `xhtml2pdf`, `PIL`, `pandas`, and `cryptography` to `cbpos.spec` — resolves `ModuleNotFoundError` crashes in the built exe for barcode generation, PDF export, image handling, and encryption.
- **Missing `qtawesome` in requirements.txt**: Package was imported in code but never listed as a dependency, causing `collect_all()` to silently collect nothing during CI builds.
- **Inno Setup invalid `checked` flag**: Removed non-existent `Flags: checked` from `[Tasks]` section (tasks are checked by default).
- **Inno Setup finish page logo**: Changed `WizardImageFile` to `Logo_dark.png` with `WizardImageStretch=no` for proper branding on Welcome and Finish pages.
- **Flake8 F541 warnings in `scripts/seed.py`**: Removed unnecessary f-string prefixes on 5 lines with no placeholders.
- **Orphaned CCPlugins submodule**: Removed gitlink with no `.gitmodules` entry that caused CI post-job cleanup to fail.
- **GitHub Actions Node.js 20 deprecation**: Updated all actions to Node.js 24 compatible versions (checkout@v6, setup-python@v6, upload/download-artifact@v7, Inno-Setup-Action@v1.2.7).

### Changed

- **Switched to one-dir PyInstaller distribution**: Replaced single-file exe mode (slow startup, AV false positives, temp extraction) with industry-standard one-directory mode. The installer now copies the full application folder to Program Files — matching how VS Code, Discord, and OBS distribute.
- **Excluded dev-only packages from build**: Added `pytest`, `black`, `flake8`, `sphinx`, `myst_parser` to PyInstaller excludes to reduce bundle size.

## [1.2.1] - 2026-03-11

### Added

- **Comprehensive seed data**: 80 realistic Sri Lankan retail products (Munchee, Maliban, Dilmah, Sunlight, etc.) with Sinhala/Tamil names, 15 customers (incl. 3 B2B companies), 8 suppliers, 20 categories (hierarchical), 30+ historical sales, 5 purchase orders, shift history, cash movements, audit logs, inventory adjustments, promotions, and wholesale price lists.

### Fixed

- **DetachedInstanceError on barcode scan**: Product `unit` and `category` relationships now use `lazy="joined"` at the model level, ensuring they are always eager-loaded regardless of how the query is written. Removed redundant manual `joinedload()` calls from `product_service`, `inventory_service`, and `data_export_service`.
- **DetachedInstanceError in `get_by_barcode()`**: Product returned without `session.expunge()`, causing crashes when accessing attributes outside the session. Also fixes `recall_bill()` which depends on this method.
- **DetachedInstanceError in `get_last_sale()`**: Sale returned without eager-loading `items`, `customer`, or `payments` relationships, causing crashes on any relationship access after the method returns.
- **10 translation parameter mismatches**: Fixed `_t()` calls across 8 dialogs where `{placeholder}` text appeared in the UI instead of actual values — `receive_payment_dialog` (missing `customer`), `refund_dialog` (wrong param names for `reason`, `amount`, `error`), `product_editor` (missing `barcode`), `stock_adjustment_dialog` (missing `error`), `stock_history_dialog` (wrong param `name` → `product`), `csv_import_dialog` (missing `path`, wrong params for import summary), `data_export_dialog` (unused `{path}` in JSON).
- **Header logo not loading**: `ThemeService.get_logo_path()` pointed to non-existent `cbpos/ui/assets/logo/` instead of actual `cbpos/assets/logo/` — now displays the cover image instead of fallback text.
- **Quantity dialog input clipped**: Removed fixed dialog height, added minimum input height, reduced font size from 28px to 24px.
- **Cart price column truncated**: Widened Price column from 100px to 140px so strikethrough prices display fully.
- **Payment dialog styling issues**: Removed inline `setStyleSheet()` override on cash button that broke green styling when selected; moved shortcut labels to top-right corner; improved applied payments list border visibility.

### Changed

- **Updated PROJECT_OVERVIEW.md**: Corrected all file counts (52 services, 24 views, 36 dialogs, 12 widgets, 21 migrations, 230 Python files, ~43K LOC). Expanded i18n section with architecture details, translation service patterns, and validation script documentation.
- **Updated README.md**: Rewritten with current features including i18n (trilingual, 1,827 keys), tax compliance, credit book, label printing, reporting, accurate project structure, and translation validation commands.
- **Created SECURITY.md**: Security vulnerability reporting policy with version support table, responsible disclosure process, scope definitions, and deployment security best practices.
- **Removed** `tests/verify_automation.py` — obsolete manual test script superseded by pytest suite.

## [1.2.0] - 2026-03-10

### Added — Multilingual Support (i18n)

- **JSON-based translation system**: Centralized `TranslationService` with `_t("dot.notation.key")` lookup, automatic English fallback, and `{parameter}` interpolation. All 1,870+ translation keys managed in `cbpos/i18n/en.json`, `si.json`, and `ta.json`.
- **Live language switching**: UI language changes apply instantly without restart. Long-lived views implement `retranslate_ui()` and register with `TranslationService` for automatic updates when the language changes.
- **Trilingual support**: English (complete), Sinhala (core UI translated — login, sales, cart, payments, receipts, menus), Tamil (core UI translated). Untranslated keys fall back to English automatically.
- **Independent receipt language**: New "Receipt Language" setting in Receipt Settings allows printing receipts in a different language than the UI. Operators can work in English while printing Sinhala or Tamil thermal receipts for customers — an industry-standard pattern used by major POS systems in multilingual markets.
- **100% UI coverage**: Every dialog (30+), view (15+), and widget in `cbpos/ui/` converted to use `_t()` translation calls. Zero hardcoded user-facing English strings remain.
- **Receipt builder i18n**: Removed 96-line hardcoded `RECEIPT_STRINGS` dictionary from `receipt_builder.py`. All receipt text now uses the centralized JSON translation system via `_rt()` shorthand, supporting all three languages.
- **Language picker**: Settings > Shop Info page includes language selector (English/Sinhala/Tamil) with immediate application on save.

### Changed

- **Language applies immediately**: Settings save now calls `set_language()` directly instead of requiring app restart for language changes.
- **Removed Qt Linguist dependency**: Replaced `.qm` file-based `QTranslator` system with JSON-based translation service. `LanguageService` with `set_translator_handlers()` is no longer used for translations.

## [1.1.0] - 2026-03-09

### Added — Tax Compliance

- **VAT registration mode**: New "VAT Registered" toggle in Settings > Sales & Tax. When disabled, all tax calculations return zero — suitable for businesses below the registration threshold.
- **Per-category VAT exemption**: Categories can be marked as tax-exempt (e.g., pharmaceuticals, rice, books). When "Enable item-level tax exemptions" is on, CartService splits items into taxable/exempt amounts and only applies VAT/SSCL to the taxable portion.
- **Tax invoice format (2026 mandate)**: Produces statutory A4 PDF with "TAX INVOICE" title, supplier/buyer 9-digit TIN and particulars, YYMMM_QQQQ_XXXXX serial number, amount in words, Net/VAT breakdown, and ORIGINAL / COPY ONLY markings.
- **Customer TIN field**: Added `tax_id` to Customer model for B2B buyer identification on tax invoices.
- **Amount-to-words utility**: Converts Decimal amounts to English words (e.g., "One Thousand Two Hundred Rupees") for tax invoice compliance.
- **Tax filing summary report**: New period-based report (monthly/quarterly/custom) with sales summary, VAT/SSCL computation, refund/void handling, and payment breakdown for filing returns.
- **Tax summary on dashboard**: Tax Today panel showing VAT, SSCL, and Net Revenue for the current day.
- **Tax columns in document browser**: VAT, SSCL, and Net Revenue columns in document detail view.
- **Tax breakdown on receipts**: VAT/SSCL amounts shown on void and refund receipts when tax breakdown is enabled.
- **Tax rate change audit trail**: All tax rate modifications logged to AuditLog with old/new values.

### Added — UI/UX Improvements

- **Pagination for large tables**: Reusable PaginationWidget (50 rows/page) with Previous/Next navigation and "Showing X-Y of Z" indicator. Applied to customer list, inventory, report viewer, and admin tools logs.
- **Undo toast for cart item removal**: 4-second undo bar with Ctrl+Z support instead of confirmation dialog.
- **Cart highlight on item add**: 800ms cyan flash on newly added/updated cart row.
- **Active bill indicator**: Cyan border and bold font on the active held bill in the order bar.
- **Loading indicators**: Visual feedback during dashboard refresh, CSV import, and refund processing.
- **Empty state messages**: "No products match your search", "No customers found", "No credit customers found" placeholders.
- **Product unit hint in quantity dialog**: Shows unit abbreviation (e.g., "Unit: kg") when entering quantity.
- **Discount live preview**: "Original: Rs X → After discount: Rs Y" shown in real-time.
- **Price list management**: Delete button, start/end date validation, Active/Upcoming/Expired status badges.
- **Tooltips on all settings checkboxes**: Clear descriptions of what each setting controls.
- **Cart row tooltips**: Full product name shown on hover for truncated names.

### Fixed — Tax Calculation

- **SSCL calculated on VAT-exclusive base**: SSCL now correctly computed on VAT-exclusive turnover per Sri Lankan law.
- **Cart discount reduces tax base**: Tax now calculated on `final_total` (after cart-level discount) instead of `subtotal`.
- **Invoice service field names**: Fixed references to nonexistent `sale.tax_amount` → `sale.tax_vat` / `sale.tax_sscl`.
- **VAT number config key**: Standardized to `vat_number` (removed inconsistent `shop_vat_number` fallback).
- **Cart totals populate tax**: `CartService.get_totals()` now calls TaxService directly as single source of truth.

### Fixed — UI/UX

- **Receipt print errors in context**: Print failures shown within receipt dialog with Retry/Skip options instead of delayed out-of-context messages.
- **Context menu row selection**: Right-click now selects the row under cursor before showing the menu.
- **Focus restored after dialogs**: Barcode input regains focus after all dialog closures.
- **Cart row height**: Increased from 40px to 44px for better touch targets.
- **Payment dialog touch targets**: Remove-payment button increased from 32x32 to 44x44.
- **Sidebar collapsed by default**: Both Management and Settings sidebars start collapsed with state persisted.
- **Settings unsaved changes warning**: Prompts before switching pages when settings are modified.
- **SMTP port validation**: Added integer validator (1-65535) for email port setting.
- **Default receipt toggles**: All receipt options default to false to match clean initial state.

### Fixed — PR Review (Post-Review)

- **Payment dialog amount**: Now receives post-discount `final_total` instead of pre-discount `subtotal`.
- **Tax invoice serial number**: ORIGINAL and DUPLICATE copies now share the same serial number via `serial_number` parameter.
- **Tax exempt receipts**: `_exempt_amount` now set on Sale object so receipt builder can display taxable/exempt breakdown.
- **Amount-to-words overflow**: Fixed crash for amounts >= Rs. 100,000,000 by adding recursive conversion for large scale counts.
- **Single tax calculation**: Removed duplicate TaxService call in `_execute_sale()` — cart totals are now the single source of truth.
- **Dynamic tax rate labels**: Invoice PDF and tax filing report now use configured rates instead of hardcoded 18%/2.5%.
- **Tax filing report performance**: Replaced ORM object loading with SQL aggregation queries.
- **Dashboard tax query**: Consolidated 3 separate queries into 1 for today's tax summary.
- **Audit log failure**: Tax rate change audit failures now logged as warnings instead of silently swallowed.
- **Cart tax exemption safety**: Added try/except guard against `DetachedInstanceError` when accessing `product.category`.

## [1.0.0] - 2026-03-09

### Added — Packaging & Deployment (Phase 20)

- **Platform-aware user data directory**: New `Config.DATA_DIR` stores database, settings, encryption key, logs, and backups in the OS-standard location (`%LOCALAPPDATA%\CB POS` on Windows, `~/Library/Application Support/CB POS` on macOS, `~/.local/share/cbpos` on Linux). Install directory is never touched — data survives updates. Development mode keeps data in project root (unchanged behaviour).
- **Legacy data migration**: On first launch after upgrade, `ensure_data_dir()` automatically copies `cbpos.db`, `settings.json`, `.encryption_key`, and product images from the old install-relative location to the new `DATA_DIR`.
- **Inno Setup Windows installer** (`installer/cbpos.iss`): Professional installer with LZMA2 compression, desktop/Start Menu/startup shortcuts, running-app detection via Windows mutex, automatic `DATA_DIR` creation post-install, silent install support (`/SILENT`), modern wizard with CB POS branding. Minimum Windows 10.
- **Auto-update service** (`cbpos/core/services/update_service.py`): Checks `ceybyte/cbpos-releases` public repo for `latest.json` manifest on startup (3-second delay, non-blocking). Compares semantic versions; downloads installer with SHA-256 integrity verification.
- **Update dialog** (`cbpos/ui/dialogs/update_dialog.py`): Shows changelog, download progress bar, and launches installer automatically. App quits to allow in-place update.
- **Manual update check**: "Check for Updates" button added to Admin Tools view alongside version display (`v1.0.0`). Non-silent mode shows result even when up-to-date.
- **GitHub Actions CI/CD** (`.github/workflows/release.yml`): Tag push (`v*.*.*`) triggers Windows build — PyInstaller exe → Inno Setup installer → SHA-256 hash → publishes installer + `latest.json` to public `ceybyte/cbpos-releases` repo via GitHub Release.
- **App icon**: Updated PyInstaller spec to use multi-size `cbpos/assets/ico/cbpos_multi.ico`.

### Improved — Receipt Preview

- **Edge-to-edge separator lines**: Replaced `<hr>` approach (which had invisible internal margins in QTextBrowser) with a table-row technique — separators close the content cell and insert a full-width `<tr>` with `bgcolor='#000000'`, guaranteeing zero-gap lines from absolute left to right edge of the paper.
- **Barcode preview**: Replaced PIL-generated barcode PNG with a lightweight HTML bar pattern — alternating black/white table cells derived from a hash of the barcode value. Decorative only (not scannable), with invoice number text below. Removes dependency on `python-barcode` for preview.
- **Document margin eliminated**: Set `QTextDocument.setDocumentMargin(0)` so the paper table fills the viewport without internal gaps.

### Changed

- **Product images directory**: Moved from `cbpos/assets/products/` to `DATA_DIR/product_images/` so user-uploaded images are stored with user data, not inside the application bundle.
- **Log directory**: Moved from `BASE_DIR/logs/` to `DATA_DIR/logs/`.
- **Alembic migrations**: `alembic/env.py` now overrides `sqlalchemy.url` with runtime `Config.DATA_DIR` path, ensuring migrations always target the correct database regardless of working directory.

## [0.9.3] - 2026-03-07

### Improved — Receipt Layout & Preview Overhaul

- **Professional receipt layout**: Restructured receipt to match industrial POS standards — shop name (bold, centered), address, phone, TIN in header block; document title derived from payment method (CASH RECEIPT / CARD RECEIPT / CREDIT INVOICE); invoice number centered; date and time as clean split row without labels.
- **Item discount detection**: Discounts now detected by comparing `original_price` vs `unit_price` (persisted on SaleItem), not cart-only fields. Shows "Was Rs. X (-Y%)" with savings amount per line item.
- **Two-column split rows**: New `_split_row()` helper emits both `val` (space-padded for printer) and `left_val`/`right_val` (semantic split for preview HTML tables), ensuring parity between preview and print.
- **Payment & change section**: Receipt now shows PAID method + amount and CHANGE line with bold formatting.
- **Bold text support**: Receipt commands support `bold` flag; ESC/POS driver sets `bold=True` on printer; preview renders `<b>` tags.
- **Receipt preview rendering**: Rewrote `ReceiptPreviewWidget` with inline styles (no CSS classes) to work reliably in QTextBrowser's limited HTML 4 / CSS 2.1 engine. Separators use monospace characters with overflow clipping instead of unreliable `<hr>` tags.
- **Barcode only**: Removed QR code from entire system (builder, preview, settings, ESC/POS driver). Barcode encodes invoice number for return scanning.

### Fixed

- **Invisible preview text in dark theme**: Added `color: #000000` to QSS for `ReceiptPreviewBrowser` in both themes.
- **merge_items discount bug**: `ItemDisplay` now carries `original_price` so discount detection works when items are merged.
- **Bill-level discount calculation**: Percentage discounts now calculate actual amount from items subtotal instead of displaying raw percentage as currency.

### Changed — Discount Dialog

- **Redesigned discount dialog**: Updated to match Ceylon Byte system theme — segmented type selector, outlined cyan preset buttons, proper hover/pressed/disabled states in both dark and light themes.

## [0.9.2] - 2026-03-05

### Added — Receipt Settings Live Preview & UI Overhaul

- **Live receipt preview in settings**: Receipt settings page now uses a split-pane layout — settings on the left, live receipt preview on the right. Preview auto-updates on every change with 300ms debounce.
- **Reusable `ReceiptPreviewWidget`**: Extracted receipt rendering into `cbpos/ui/widgets/receipt_preview_widget.py` — accurate thermal paper simulation with monospace font, dashed separators, barcode/QR placeholders, and 80mm/58mm paper width support.
- **Section headers in settings pages**: New `_make_section_header()` base class helper with styled dividers (`SettingsSectionTitle` + `SettingsSectionLine`). Applied to Receipt and Hardware settings pages for visual grouping.
- **Realistic sample data**: Receipt preview uses 3 products (Paracetamol, Vitamin C, Hand Sanitizer) with realistic Sri Lankan pricing and document number format.

### Improved — Settings Page Layout

- **Receipt page redesign**: Replaced sparse QFormLayout with sectioned VBox layout — "Shop Logo", "Header & Footer" sections in Content tab; "Receipt Elements", "Staff & Terminal", "QR Code" sections in Display tab.
- **Hardware page redesign**: Applied same section-header pattern — "Printer Selection", "Print Behavior", "Test Hardware" in Printers tab; "Paper Cut", "Cash Drawer" in Cut & Drawer tab.
- **DRY preview rendering**: `ReceiptPreviewDialog` refactored to use `ReceiptPreviewWidget`, eliminating duplicate HTML rendering logic.
- **QSS theming**: Added styles for `ReceiptPreviewBrowser`, `ReceiptPreviewTitle`, `SettingsSectionTitle`, `SettingsSectionLine` in both dark and light themes.

## [0.9.1] - 2026-03-05

### Added — Receipt Printing Overhaul (Phase 31D)

- **Hardware settings controls**: Test Print and Open Drawer buttons in Settings > Hardware > Printers tab. New "Cut & Drawer" tab with auto-cut toggle, partial/full cut type, feed lines before cut (1-8), and drawer-on-cash-only setting (default: enabled).
- **Receipt content — Sri Lanka compliance**: Shop TIN/VAT number printed on receipts from existing `company_tax_id` config. Cashier name (from current session) and Terminal ID now printed when enabled.
- **QR code on receipt**: Configurable QR code (e.g. shop WhatsApp/website URL) — toggle + URL field in Settings > Receipt > Display.
- **VOID receipt template**: `build_void_receipt()` generates receipts with `*** VOIDED ***` header/footer, original sale reference, void reason, authorizer, and timestamp. Visually distinct with `===` border.
- **REFUND receipt template**: `build_refund_receipt()` generates receipts with `*** REFUND ***` header/footer, original sale reference, refund amount, authorizer, and timestamp.
- **Duplicate marking on reprints**: Reprinted receipts show `*** DUPLICATE — NOT FOR PAYMENT ***` at top and bottom. Reprint dialog passes `is_reprint=True` to ReceiptBuilder.
- **Printer error feedback**: `PrintWorker.error_occurred` signal connected to `SalesView` — shows non-blocking warning dialog with error message and "Check Settings > Hardware" guidance.
- **Receipt display toggles**: New settings in Receipt > Display: Show Cashier Name (default on), Show Terminal ID, Show QR Code, QR Content URL.

### Fixed — Printing Dead Code & ESC/POS Bugs

- **Removed duplicate `PrinterService._format_receipt()`**: Dead code that built raw ESC/POS bytes with hardcoded commands, wrong cut command (`ESC i` instead of `GS V`), and Windows-only `cmd /c copy` dispatch. `PrinterService` now routes through `ReceiptBuilder` + `PrintWorker`.
- **Partial/full cut support**: `ESCPOSDriver.print_commands()` handles `cut` command with `mode="PART"` or `mode="FULL"` based on config.
- **Cash drawer filtering**: Drawer kick passes payment methods; case-insensitive `CASH` comparison prevents drawer opening for card/credit-only transactions when `drawer_on_cash_only` is enabled.

### Improved — Code Quality (Review Feedback)

- **Logged broad exception handlers**: All `except Exception` fallbacks in `auth_service.py`, `cart_service.py`, and `receipt_builder.py` now log at `debug` level for troubleshooting.
- **Deterministic timestamps**: `build_void_receipt()` and `build_refund_receipt()` accept optional `void_timestamp` / `refund_timestamp` parameters — defaults to `datetime.now()` but injectable for testing.
- **Extracted shared receipt helpers**: `_append_header_block()`, `_append_branding()`, `_append_cut()`, `_get_conf()` reduce duplication across receipt builders.

## [0.9.0] - 2026-03-05

### Security — Permission System Enforcement (Phase 31A)

- **Fixed 3 mismatched permission codes**: `can_void_sale` → `sales.void_item`, `change_price` → `sales.change_price`, `can_refund` → `sales.refund` — previous codes silently failed, allowing anyone to void/refund/change prices.
- **Added 8 new permission codes**: `sales.refund`, `credit.receive_payment`, `credit.adjust_balance`, `purchase.adjust_payable`, `documents.void`, `inventory.delete`, `cash.open_drawer`, `reports.export`.
- **Enforced permission checks on 20+ critical operations**: discounts, user management, settings, backup/restore, inventory editing, credit adjustments, supplier payments, document voiding, stock take voiding, and data exports — all now gated via `check_permission_with_override()`.
- **Updated role seeds**: Manager gets Credit + Cash groups; Cashier gets `credit.receive_payment` and `cash.open_drawer`.

### Added — Payment & Settings Configuration (Phase 31B)

- **Payment Methods settings page**: Full CRUD management (add/edit/delete/toggle) for payment methods in Settings → Payments. Inline activate/deactivate toggle, compact action buttons, and QSS-themed table UI with proper row sizing.
- **Max Discount % setting**: New `max_discount_percent` (default 15%) in Sales & Tax → Sales. Enforced in `CartService` — raises `ValueError` when exceeded; UI catches and displays message.
- **Configurable login lockout**: `max_login_attempts` (default 5) and `lockout_duration_seconds` (default 300) in System → Security — `auth_service.py` now reads from config.
- **Loyalty points ratio setting**: `loyalty_points_ratio` (default Rs.100 per point) in Sales & Tax → Sales — `customer_service.py` reads from config.
- **Default credit limit setting**: `default_credit_limit` (default 0) in Sales & Tax → Sales.

### Fixed — Hardcoded Values & Polish (Phase 31C)

- **Replaced hardcoded payment lists**: `receive_payment_dialog.py` and `supplier_payment_dialog.py` now load methods from DB via `PaymentService.get_active_methods()` (excluding Credit).
- **Replaced CREDIT string comparisons**: 3 locations in `payment_dialog.py` and `transaction_service.py` now use `PaymentMethodType.CREDIT` constant instead of raw `"CREDIT"` string.
- **Payment method on receipts**: Receipt builder now shows payment breakdown (method + amount for each payment) with change calculation for cash overpayments.

## [0.8.11] - 2026-03-05

### Improved — Touch Product Grid UX Overhaul

- **Responsive card sizing**: Removed fixed 110×110px cards — cards now expand to fill available grid width with `MinimumSize(90, 100)` and `Expanding` size policy.
- **Product images**: Cards display product image (scaled 60×60) when `image_path` is set; gracefully omitted when no image exists.
- **Removed generic box icon**: Eliminated the identical box icon that wasted space on every card.
- **QSS-driven theming**: Removed all inline `setStyleSheet` calls from `ProductCard` and `CategoryButton` — styling now handled via `dark.qss` / `light.qss` using object names (`ProductCard`, `ProductCardName`, `ProductCardPrice`, `ProductCardImage`, `CategoryTab`).
- **Larger readable fonts**: Name 13px bold, price 15px bold (up from 12px/14px).
- **Wider grid panel**: Increased from 350px to 420px — fits 3 columns at ~130px each.
- **Dynamic column reflow**: Grid recalculates columns on resize (`max(2, width // 130)`) with even column stretch distribution.
- **Focus protection**: All card/button widgets set `NoFocus` policy to prevent stealing focus from barcode input.
- **CategoryButton**: Only minimal inline style retained for per-category dynamic checked background color.

## [0.8.10] - 2026-03-05

### Fixed — QFormLayout Field Growth Across All Dialogs

- **All QFormLayout instances** now use `ExpandingFieldsGrow` policy — input fields stretch to fill available dialog width instead of being narrow and centered.
- **Right-aligned labels** (`AlignRight`) applied globally for consistent visual alignment.
- **13 forms fixed across 13 files**: `customer_quick_add.py`, `category_dialog.py`, `profile_dialog.py`, `proforma_dialog.py`, `supplier_payment_dialog.py`, `receive_payment_dialog.py`, `stock_adjustment_dialog.py`, `setup_wizard.py` (3 forms), `data_export_dialog.py`, `backup_restore_dialog.py`, `category_manager.py`, `unit_manager.py`, `pricelist_view.py` (PriceListDialog).
- Previously fixed in `customer_editor.py` (3 forms) and `product_editor.py` (2 forms).

## [0.8.9] - 2026-03-04

### Changed — Report Viewer Redesign ("Data Observatory")

#### Bug Fixes
- **Duplicate report registration**: Added duplicate guard in `ReportRegistry.register()` — skips if `report_instance.id` already exists.
- **Missing reports**: Registered `CashMovementAuditReport` (Audit) and `CashFlowReport` (Financial) in `register_all_reports()`.
- **Duplicate viewer registrations**: Removed 4 duplicate `registry.register()` calls and stale imports from `report_viewer.py`.

#### Report Viewer — Full Rewrite (`report_viewer.py`)
- **Custom navigation sidebar**: Replaced generic QTreeWidget with a scrollable panel of styled QPushButtons grouped under category sections — full-width items with 40px+ click targets, cyan left-border accent on selection, count badges per category.
- **Empty state**: QPainter-rendered geometric bar chart icon (no emojis), centered text guidance.
- **Report header**: Shows report name + category when a report is selected, hidden until selection.
- **Filter bar**: Date edits and combo filters with Run Report button, hidden until report selected.
- **Data table**: QTableView with alternating rows, styled headers with cyan accent border, interactive column resize.
- **Action bar**: Row count label + Print/Excel/PDF/Email export buttons, hidden until data exists.
- **All inline setStyleSheet calls removed** — fully QSS-driven.

#### Filter Widget (`filter_widget.py`)
- Added objectNames: `ReportFilterWidget`, `ReportFilterLabel`, `ReportDateEdit`, `ReportFilterCombo`.

#### Dashboard View (`dashboard_view.py`)
- **SRP worker split**: Replaced monolithic `_DashboardWorker` with `_YearlyWorker` (Row 1) and `_PeriodicWorker` (Rows 3-4).
- **Added `refresh_periodic()` method**: Period refresh button now only re-fetches date-range data, not yearly data.
- **Year navigation optimized**: `_change_year()` now calls `_refresh_yearly()` only, not `refresh_all()`.

#### QSS (dark.qss + light.qss)
- Added ~150 lines per theme for Report Viewer: sidebar nav items, category labels, count badges, report header, filter bar, date edits, Run button, empty state, data table, action bar, export buttons.
- Dark: deep navy layers (`#0A1929` → `#112240` → `#0D2847`), cyan accents.
- Light: clean white/slate palette (`#FFFFFF` → `#F8FAFC` → `#EBF2FF`), blue accents.

## [0.8.8] - 2026-03-04

### Changed — Label Print Dialog, Product Editor & CSV Import UX Overhaul

#### Label Print Dialog (`label_print_dialog.py`)
- **QCompleter autocomplete**: Type-ahead search by product name or barcode (MatchContains, case-insensitive, max 10 items).
- **QStyledItemDelegate for Qty column**: Replaced setCellWidget approach with delegate — proper QSS rendering, validated integer input (1–999), centered bold text.
- **Preview Label button**: Opens thermal-label preview for selected product.
- **Completer + Enter key fix**: `activated` signal flag prevents double-add when selecting with arrow keys + Enter.

#### Label Preview Dialog (`label_preview_dialog.py`) — New
- **Thermal-label style preview**: White card on dark background, QPainter-rendered product name (bold), CODE128-style barcode bars (SHA256-based pattern), barcode text, and large price.
- **Theme-aware**: Uses `_get_text_color()` for dialog chrome; label card is always white.
- ObjectNames: `LabelPreviewDialog`, `LabelPreviewHeader`, `LabelPreviewHint`, `LabelCard`.

#### CSV Import Dialog (`csv_import_dialog.py`) — New
- **Two-step flow**: Step 1 downloads CSV template (headers + example row) via Save dialog; Step 2 picks and imports filled CSV with progress bar and results summary.
- **Background import**: Uses `CsvImportWorker` thread with progress/finished/error signals.
- Replaced direct `QFileDialog.getOpenFileName` in `inventory_view.py`.

#### Product Editor (`product_editor.py`)
- **Stock fields**: Replaced broken QDoubleSpinBox (buttons overlap under QSS) with QLineEdit + QDoubleValidator for Stock Qty, Reorder Point, Preferred Qty.
- **Supplier + Unit side-by-side**: Horizontal layout saves vertical space; works at small window sizes.
- **Item Type inline hints**: Checkbox + em-dash hint on same row (e.g. `☐ Weighted Item — sold by weight, cashier enters kg at checkout`). Reusable `ToggleHint` objectName pattern.
- **Image tab centered**: Placeholder and buttons centered both vertically and horizontally. Removed inline style — uses `ProductImagePreview` QSS objectName.

#### QSS (dark.qss + light.qss)
- Added styles for: `LabelPrintDialog`, `LabelQueueTable`, `LabelPreviewDialog`, `LabelPreviewHeader`, `LabelPreviewHint`, `CsvImportDialog`, `CsvImportSeparator`, `ToggleHint`, `ProductImagePreview`.

#### Import Service (`import_service.py`)
- Added `generate_template()` static method returning CSV headers + example row.

## [0.8.7] - 2026-03-04

### Changed — Comprehensive Dashboard with Animated Charts

#### Dashboard View — Full Redesign
- **Monthly Sales bar chart**: 12-month bar chart with per-month colors, year navigation arrows (◀ ▶), animated bar growth.
- **Yearly Summary panel**: Total Sales (large display) + Top Performing Month name and amount.
- **Date range selector**: Periodic Reports header with from/to date pickers and refresh button.
- **Top Products table**: Top 5 products by revenue within selected date range.
- **Hourly Sales bar chart**: Business hours (6AM–10PM) distribution with animated bars.
- **Quick Stats panel**: Average Order Value, Items Sold, Unique Customers, Transactions — all for selected period.
- **Top Selling Groups donut chart**: Category revenue breakdown with animated sweep, legend with percentages.
- **Top Customers horizontal bar chart**: Top 5 customers by spend with animated bars.
- **Auto-refresh on view switch**: `showEvent` triggers data reload.

#### Custom Chart Widgets (`cbpos/ui/widgets/charts.py`)
- **VerticalBarChart**: QPainter-rendered with rounded-top bars, Y-axis labels, grid lines, value labels on hover, grow animation (800ms OutCubic).
- **DonutChart**: Annular segments with sweep animation (900ms), center total, right-side legend with color swatches and percentages.
- **HorizontalBarChart**: Horizontal bars with labels, value text, grow animation (700ms).
- All charts are theme-aware via ThemeService (text/grid colors adapt to dark/light).

#### Dashboard Service — 7 New Methods
- `get_monthly_sales(year)` — 12-month totals using SQLite strftime.
- `get_yearly_summary(year)` — Total + top performing month.
- `get_period_top_products(start, end)` — Products by revenue in date range.
- `get_hourly_sales(start, end)` — Hourly distribution (6AM–10PM).
- `get_period_stats(start, end)` — Avg order, items sold, unique customers, txn count.
- `get_top_categories(start, end)` — Categories by revenue.
- `get_top_customers(start, end)` — Customers by spend.

#### QSS
- Added styles for 7 dashboard panels, yearly summary labels, quick stats, year nav buttons, period controls, and DashboardTable.
- Both dark.qss and light.qss fully themed.

## [0.8.6] - 2026-03-03

### Changed — Unified Settings Sidebar & Dashboard Redesign

#### Settings View
- **Rebuilt sidebar to match Management view**: Replaced QListWidget with QFrame + SidebarButton pattern — CB POS logo, hamburger collapse/expand animation (250px ↔ 70px), theme-aware icons.
- **Admin-only buttons**: Data Safety and Admin Tools hidden for non-admin users via `set_user()`.
- **Theme callback**: Sidebar icons and logo update on theme switch.

#### Dashboard View
- **Real-time KPI cards**: Today's Sales, Transactions, Average Sale, Items Sold — with yesterday % trend comparison.
- **Recent Transactions panel**: Last 10 sales with time, doc#, customer, payment method, total.
- **Top Selling Today panel**: Top 5 products by quantity with revenue.
- **Payment Methods panel**: Breakdown of payment method totals for today.
- **Removed**: Chart placeholder and hardcoded activity table.
- **Auto-refresh**: Dashboard refreshes on every `showEvent`.

#### Dashboard Service
- Added `get_yesterday_kpis()`, `get_recent_sales()`, `get_top_selling_today()`, `get_payment_breakdown()`.
- Extended `get_kpis()` with `items_sold` and `avg_sale`.

#### InfoCard Widget
- Changed from fixed 280×140 to responsive sizing (min 250×140, max height 160, expanding width).

#### QSS
- Added `RecentSalesPanel`, `TopProductsPanel`, `PaymentBreakdownPanel` + matching table styles.
- Removed dead `QListWidget#SettingsSidebar`, `QFrame#ChartPlaceholder`, `QTableWidget#ActivityTable` rules.

## [0.8.5] - 2026-03-03

### Fixed — Code Review Issues (#83–#96)

#### Critical
- **Double-click duplicate sale prevention (#83)**: Added `_processing` guard flag with try/finally in `process_payment()` and `quick_pay()`. Disabled FINISH SALE and PROCESS REFUND buttons during processing.
- **Thread-safe print queue (#84)**: Replaced plain `list` with `queue.Queue` in `PrintWorker` to prevent race conditions. Added `stop()` method and timeout-based dequeuing.
- **SQLite WAL mode + busy_timeout (#85)**: Added SQLAlchemy `connect` event listener to set `PRAGMA journal_mode=WAL`, `busy_timeout=30000`, and `foreign_keys=ON` for safe concurrent access.

#### High
- **Document number race condition (#86)**: Added `IntegrityError` retry loop with sequence increment for document number collisions.
- **Theme-aware dialog styles (#87)**: Removed all hardcoded navy-blue `setStyleSheet()` calls from BackupRestoreDialog and ValuationDialog. Replaced with `setObjectName()`/`setProperty("class", ...)` and QSS selectors in both dark.qss and light.qss.
- **Loading indicators (#88)**: Already implemented in Phase 26 — verified existing LoadingOverlay coverage.
- **Database indexes (#89)**: Added `index=True` to 12 frequently queried columns: Document.type/status/user_id, Sale.customer_id, SaleItem.sale_id/product_id, SalePayment.sale_id, PurchaseItem.purchase_id/product_id, Shift.user_id/status, CashMovement.shift_id.

#### Medium
- **Numeric precision (#90)**: Standardized all money columns from `Numeric(10,2)` to `Numeric(12,2)` across Sale, SaleItem, SalePayment, Purchase, PurchaseItem, Product, Customer, Shift, CashMovement, PriceListItem, Promotion, Proforma, ProformaItem.
- **Logger lazy formatting (#91)**: Converted 20+ `logger.error(f"...{e}")` calls to `logger.error("...%s", e)` across transaction_service, auth_service, user_service, and migration_service.
- **Legacy Query.get() → session.get() (#92)**: Replaced 24+ `session.query(Model).get(id)` calls with `session.get()` across 8 service files, including `joinedload` and `with_for_update` variants.
- **Proforma tax centralization (#93)**: Replaced hardcoded `Decimal("1.18")` tax math with `TaxService.calculate_taxes()` in proforma_service.
- **QThread memory cleanup (#94)**: Added `self.finished.connect(self.deleteLater)` to all 8 QThread workers.

#### Low
- **Decimal precision in receipts (#95)**: Replaced `float(entry.amount)` with `entry.amount` in receipt_builder to preserve Decimal precision.
- **Fernet encryption for credentials (#96)**: Replaced base64 encoding with `cryptography.fernet.Fernet` encryption using machine-derived key for stored passwords. Added legacy base64 migration fallback.

### Fixed — UI/UX Issues (#72–#81)
- **Integrity check async (#72)**: Replaced blocking `integrity_check()` with background `IntegrityCheckWorker` thread in Data Safety view.
- **Log row color coding (#73)**: Added background colors for WARNING (amber), ERROR (red), and CRITICAL (dark red) rows in error log table.
- **Secure backup password display (#74)**: Replaced plain `QMessageBox` with custom dialog featuring show/hide toggle and copy-to-clipboard button.
- **Hardware test timeout (#75)**: Added 15-second `QTimer.singleShot` timeout for printer and drawer test workers to prevent indefinite hangs.
- **Restore password visibility (#76)**: Added eye icon toggle button for password field in backup restore tab.
- **Docstring corrections (#77)**: Updated admin_tools_view and data_safety_view docstrings from "Management stack" to "Settings view".
- **Settings sidebar separator (#78)**: Added non-selectable visual separator between configuration pages and operational views in settings sidebar.
- **Log filter Enter key (#79)**: Connected `returnPressed` signal on log filter inputs for instant filtering on Enter.
- **Barcode scanner timing detection (#80)**: Added character timing analysis to distinguish scanner input (<50ms avg) from manual typing.
- **Inline data export (#81)**: Replaced stub Export Data tab with inline export UI featuring data type selector, format picker, date range, and direct export functionality.

## [0.8.4] - 2026-03-02

### Changed — Streamlined Sale Completion Flow
- **Removed success popup**: Eliminated blocking "Sale processed successfully!" QMessageBox that required an OK click after every sale.
- **Conditional receipt printing**: When receipt dialog is OFF (new default), receipt auto-prints and sale completes instantly with zero popups. When receipt dialog is ON, auto-print is skipped and the dialog handles printing.
- **Receipt dialog default OFF**: `show_receipt_dialog` default changed from `True` to `False` for frictionless checkout flow.
- **process_sale() returns Sale object**: `TransactionService.process_sale()` now returns the `Sale` object (or `None` on failure) instead of `bool`, eliminating an extra `get_last_sale()` DB query.
- **Print Receipt button works**: Receipt Options Dialog "Print Receipt" button now actually prints via `PrintWorker` (text or image based on language) and closes the dialog. Previously was a placeholder.

### Fixed
- **DetachedInstanceError in receipt dialog**: Fixed crash when clicking "Email Receipt" — `sale.customer` is now eager-loaded before session closes, with a fallback try/except in the dialog.

## [0.8.3] - 2026-03-02

### Redesigned — Receipt Options Dialog
- **Receipt Options Dialog**: Full redesign to match system dark/light theme. Replaced old navy-blue background and garish cyan/orange/gray buttons with proper theme surfaces (#1E1E1E dark, #F8F9FA light). New layout: success checkmark icon (48px), "Transaction Completed!" title, order info card with document number and bold total, icon-prefixed action buttons (Print with cyan accent border, Email with subtle border), centered ghost Close button. All selectors use objectName IDs instead of property-based class selectors.

### Fixed — Side Menu & Action Panel
- **Side Menu Layout**: Changed nav tiles from 2-column grid to single-column vertical list with uniform 20px spacing. Removed QGridLayout in favor of QVBoxLayout for cleaner item-by-item navigation.
- **Action Panel Visibility**: Fixed action panel not reappearing when returning to POS view from Management/Settings/Documents. `showEvent()` now closes the side menu and restores the action panel automatically.

## [0.8.2] - 2026-03-01

### Redesigned — Payment Dialog & Advanced Search
- **Payment Dialog**: Full redesign with new two-column layout (920×700). Left column: method tiles (2×3 grid with 12px gap, active tile gets accent border), searchable customer combo (type-to-filter with QCompleter, MatchContains), compact applied payments list with red SVG cross remove buttons. Right column: 28px amount input (auto-fills remaining for all methods), 72px touch-friendly numpad (fixed-size container with uniform 8px spacing), ADD PAYMENT button.
- **Numpad**: Wrapped in fixed-size container widget to prevent QGridLayout stretching. Buttons use NoFocus policy to avoid stealing focus from amount input. "C" clears, "." adds decimal, digits replace selected text.
- **Enter Key Fix**: Parent SalesView's QShortcut(Key_Return/Key_Enter) was stealing Enter presses before the dialog could handle them. Fixed by disabling parent shortcuts on dialog open and re-enabling in done() (same pattern as QuantityDialog).
- **Customer Search**: Made customer combo editable with QCompleter (CaseInsensitive + MatchContains). Placeholder "Type to search..." for quick lookup in large customer lists. Validates typed name exists before accepting credit payment.
- **Remove Payments**: Each applied payment has a red cross icon button (x-red.svg). Click removes that entry and recalculates balance. Full border visibility with proper margins (14px right, 8px vertical, 48px item height).
- **Advanced Search Dialog**: Added objectName "AdvancedSearchDialog" for QSS targeting. Replaced QFormLayout with horizontal filter rows (search + category + supplier row, price range row). Added result count label. All table items get explicit theme-aware foreground color (fixes invisible text in dark theme). Min size increased to 950×620.
- **QSS Themes**: Replaced all navy-blue (#0A1929, #132F4C) Payment Dialog styles with system theme colors (#1E1E1E/#252526 dark, #F8F9FA/#FFFFFF light). Added selected state for method tiles, BtnRemovePayment, PaymentListItemWidget/Label, AdvancedSearchDialog styles for both themes.

### Fixed
- **Export Path Validation**: `ExportService._validate_export_path()` now uses `tempfile.gettempdir()` instead of hardcoded `/tmp`. Fixes auto-report failure on macOS where temp dir is `/var/folders/.../T/`.

## [0.8.1] - 2026-03-01

### Fixed — UI/UX Polish
- **Login Screen**: Rewrote numpad layout with fixed-width container (294px) to fix button spacing. Added PIN heading, inline error label, help hint, and tagline. Removed QMessageBox for login errors.
- **POS Action Panel**: Fixed invisible button text in dark theme — added `setObjectName("ActionGridBtn")` so QSS exclusion rules work. Buttons now use flexible width (`SizePolicy.Expanding`) to prevent clipping.
- **POS Cart**: Fixed column mismatch in `update_cart_display()` — discount and total now populate correct columns. Merged duplicate `update_cart_ui()`/`update_cart_display()` into single method.
- **Payment Dialog**: Redesigned with dark-theme-native colors (deep navy palette), proper input/list styling, and two-line method buttons with shortcut labels.
- **Totals Area**: Added missing `DiscountLabel` objectName so discount label matches Subtotal/Tax styling.
- **Hamburger Menu**: Increased icon size (24px) and button size (42px) with hover effect.
- **ConfigService.get() crashes**: Fixed `TypeError` in `SoundService.play()` and `SalesView.quick_pay()` — removed invalid default argument from `ConfigService.get()` calls.
- **Receipt dialog bug**: Fixed `show_receipt_dialog` bool-vs-string comparison (`True == "True"` is `False` in Python).
- **QSS**: Moved ActionGridBtn from `[class=...]` attribute selector to `#ActionGridBtn` objectName selector for reliable specificity. Added NumpadContainer, PayMethodBtn, PaymentSeparator styles.
- **Action Button Labels (dark theme)**: Set label colors directly in Python (`_apply_theme_styles()`) since Qt QSS descendant selectors don't reliably cascade to child QLabels inside QPushButton. Added `refresh_theme()` method.
- **Side Menu**: Tightened layout — reduced nav margins (40→16px top), user section (30→20px), avatar (64→52px), spacing (5→2px). Moved Sign Out to separate container. Simplified `update_all_icons()`.
- **Settings View**: Removed unused `_CONFIG_PAGE_COUNT` and save/cancel visibility toggle.
- **Scheduler Service**: Fixed `ConfigService.update()` → `ConfigService.set()` method name.

## [0.8.0] - 2026-02-28

### Added — Phase 27: Admin Tools
- **Database Info (27.1)**: Admin Tools view with Database tab showing file path, size, last modified date, SQLite version, and table row counts. New `MaintenanceService.get_full_database_info()` method. Admin Tools sidebar button in Management view (admin-only).
- **Error Log Viewer (27.2)**: File-based logging via `RotatingFileHandler` (5 MB, 3 backups) writing WARNING+ to `logs/cbpos.log`. `ErrorLogService` for parsing, filtering, and exporting log entries. Error Logs tab with level/date/search filters, color-coded table (yellow warnings, red errors), stats summary, export to text file, and clear logs.
- **Hardware Test Page (27.3)**: `HardwareTestService` for testing receipt printer (sends test print), cash drawer (kick signal), and reading printer config. Background workers (`PrinterTestWorker`, `DrawerTestWorker`) keep UI responsive. Hardware tab shows printer configuration, test buttons with success/failure status, and barcode scanner test input field.
- **Permissions**: `admin.tools` permission code added to Admin group.

## [0.7.0] - 2026-02-28

### Added — Phase 22: Advanced Purchase & Inventory
- **GRN History (22.1)**: Browse all past Goods Received Notes with filters for supplier, status, and date range. Double-click opens read-only GRN detail dialog showing header info and items table with barcodes, quantities, costs, and line totals.
- **Physical Stock Take (22.2)**: Full count-compare-adjust workflow with StockCount/StockCountItem models. Create stock count, load all products or scan individual items, enter physical counts in editable table with real-time variance calculation (color-coded red/green). Three-stage lifecycle: Draft (counting) → Counted (finalized, pending approval) → Completed (stock adjustments applied via ADJUSTMENT movements). Variance report dialog for completed counts. Stock Take sidebar entry in Management view (admin-only).
- **Supplier Payment Tracking (22.3)**: Track supplier payables with SupplierPayment and SupplierLedgerEntry models. Automatic payable increase when GRN is committed. Two-panel Payables tab in Purchasing view (mirroring Credit Book pattern): supplier list with color-coded payable status, supplier ledger with debit/credit entries, date filters, and footer summary. Make Payment dialog with Pay Full button, payment method, reference, and note. Balance adjustment support. Payment terms field added to Supplier model and dialog.
- **Permissions**: Purchase group (purchase.view, purchase.create_grn, purchase.make_payment) and Stock Take group (stock_take.view, stock_take.create, stock_take.approve) permission codes. Admin and Manager roles updated with new permissions.
- **Migrations**: Alembic migrations for stock_counts, stock_count_items, supplier_payments, and supplier_ledger tables plus supplier column additions.

## [0.6.0] - 2026-02-28

### Added — Phase 26: UI Polish
- **Keyboard Shortcuts (26.1)**: F8/Ctrl+D to open cash drawer, F10 as payment alias, F12 quick close with full cash payment (skips dialog), PgUp/PgDn to select first/last cart item. F8 action panel button wired to PrintWorker kick_drawer. Updated shortcuts help dialog (F1) with all new shortcuts.
- **Sound Effects (26.2)**: SoundService with programmatically generated WAV tones — scan_success, scan_error, payment_complete, error. Audio feedback on barcode scan (success/fail), payment completion, and quick pay. Enable/disable toggle in Settings > System > POS Behavior. Graceful fallback when QtMultimedia is unavailable.
- **Loading Indicators (26.3)**: Reusable LoadingOverlay widget with animated spinner and status text. Integrated into report viewer (generation + export), inventory view (CSV import with row progress), and data safety view (backup/restore/vacuum). Replaces cursor-based wait indicators with visual overlay.

### Added — Phase 19: Quality Assurance
- **Math Engine Tests (19.1)**: 16 tests for TaxService (VAT backward calculation, SSCL on turnover, net revenue) and 24 tests for CartService (add/remove items, line discounts, cart discounts, price overrides, totals, rounding).
- **Transaction Service Tests (19.2)**: 8 new tests for void sale (double-void prevention, stock restoration, VOID movement audit trail) and refund workflow (full refund, voided sale rejection, double-refund prevention, refund-of-refund rejection).
- **Credit Service Tests (19.3)**: 19 tests for CustomerCreditService covering payment recording, credit sale ledger entries, balance adjustments (positive/negative/floor-at-zero), ledger querying, and customer summary.
- **Integration Tests (19.4)**: 8 end-to-end tests with real database: cash sale full workflow, credit sale with ledger, split payment, sale-then-void cycle, sale-then-refund cycle, insufficient payment rejection, credit limit enforcement, and tax breakdown accuracy.

### Fixed
- **Refund SaleItem missing original_price**: Fixed `process_refund` in TransactionService creating SaleItem without required `original_price` field, causing NOT NULL constraint failures.

### Added — Phase 17: Data Safety
- **Backup System (17.2)**: Complete backup/restore with AES-256 encryption. BackupRestoreDialog with Backup, Restore, Maintenance, and Export tabs. Backup list table, create/verify/restore operations. Auto-backup on app close with configurable retention (keep last N backups). Pre-restore safety snapshots. Data Safety sidebar button in Management view.
- **Database Maintenance (17.3)**: MaintenanceService with VACUUM (AUTOCOMMIT isolation), integrity check (PRAGMA integrity_check), and database info display (size, record counts). Maintenance tab in Data Safety dialog.
- **Data Export (17.4)**: DataExportService building pandas DataFrames for Products, Customers, and Sales with date filtering. DataExportDialog with checkboxes, date range pickers, and format selector (CSV/Excel/PDF). Export tab in Data Safety dialog.
- **Permissions**: DATA_SAFETY_BACKUP, DATA_SAFETY_RESTORE, DATA_SAFETY_MAINTENANCE permission codes.
- **Settings**: Backup settings group in System page — auto-backup toggle, retention count spinner, backup directory browser.
- **Tests**: 31 new unit tests covering backup (18), maintenance (5), and data export (8) services.

## [0.5.0] - 2026-02-27

### Added — Phase 31: Polish & Hardening
- **Returns/Refund UI (31.1)**: RefundDialog for processing returns against original sales with receipt lookup, reason entry, and manager override permission check. Stock automatically restored on refund.
- **Customer Account Statements (31.2)**: StatementService and CustomerStatementDialog for viewing/printing date-filtered account statements with debit/credit breakdown and running balances.
- **Barcode Label Printing (31.3)**: LabelService generating CODE128 barcode labels. LabelPrintDialog for batch printing with product search and quantity selection. Print Labels button added to inventory view.
- **End-of-Day Backup (31.4)**: BackupService that creates timestamped zip backups of the database, product images, and settings. Backup prompt integrated into ShiftClosingDialog after Z-report.
- **Receipt Reprint (31.5)**: ReceiptReprintDialog for searching past sales by document number or date range and reprinting receipts on thermal printer.
- **Manager Override Helper (31.7)**: `check_permission_with_override()` utility that checks user permissions and automatically shows ManagerOverrideDialog when access is denied. Refactored void_bill and change_line_price to use it.
- **Touch Visual Product Grid (31.8)**: ProductGridPanel with scrollable category tabs and product button grid for touch/visual POS mode. Collapsible panel in SalesView toggled via More button.
- **Branding on All Outputs (31.9)**: "Powered by CB POS — ceybyte.com" footer added to all receipts, invoices, PDF/Excel exports, and Z-reports. Invoice company details now read from ConfigService instead of hardcoded values.
- **Trilingual Receipt Strings (31.10)**: Receipt labels (Total, Date, Tax Breakdown, etc.) now use translated strings for English, Sinhala, and Tamil based on language configuration.
- **Units of Measurement CRUD (31.11)**: Unit model with name, abbreviation, and decimal places. UnitManagerDialog for creating, editing, and soft-deleting units with product guard. Unit selector in ProductEditor. Inventory table shows unit abbreviation. 8 default seed units (Piece, Kilogram, Gram, Liter, Meter, Pack, Box, Dozen).
- **Side Menu Enhancements**: Added Reprint Receipt and Refund buttons to POS side menu for quick access.

## [0.4.0] - 2026-02-27

### Added
- **Credit Book & Customer Payments**:
  - Credit Book view with customer ledger, outstanding balances, and payment history
  - Receive Payment dialog for recording customer credit payments (Cash, Card, Transfer, Cheque)
  - Customer Ledger Entry model for double-entry credit tracking
  - Overdue report for aged receivables
- **Proforma Invoices**:
  - Create, edit, and manage proforma/quotation documents
  - One-click conversion of proforma to sale (loads items into POS cart)
  - Proforma model with validity/expiry tracking
- **Document Browser**:
  - Unified document browser with filtering by type, status, and date range
  - Document details panel with receipt generation
  - Accessible from both Management sidebar and POS side menu
- **Category Manager**:
  - Full category manager dialog with tree view, color indicators, and product counts
  - Add/edit/delete categories with subcategory hierarchy support
  - Delete guard prevents removing categories with assigned products
- **System Settings Page**:
  - New "System" section in Settings consolidating session, POS behavior, inventory, and feature toggles
  - Configurable inactivity timeout (default: disabled, 0 = no auto-lock, 1-60 minutes)
  - Moved quick pay, void reason, receipt dialog, negative stock, auto barcodes, loyalty, touch mode settings into System page
- **Setup Wizard**:
  - First-run setup wizard for shop info, tax, and printer configuration
- **Keyboard Shortcuts Help**:
  - Shortcuts help dialog accessible from POS side menu

### Changed
- **Settings Overhaul**:
  - Consolidated settings pages: removed standalone Inventory page (merged into System)
  - Simplified Sales & Tax page to search mode + tax configuration only
  - Payment method expansion with configurable payment types
- **Product Editor UX Improvements**:
  - Reordered fields: product name first, then barcode, category, pricing
  - Added Rs. currency prefix on price/cost inputs
  - Grouped inventory fields with QGroupBox sections (Stock, Supplier, Item Type)
  - Fixed dark theme on image label (was hardcoded light background)
  - Fixed component remove handler with stable row index pattern
  - Added Enter key support in composition barcode input
  - Improved validation messages with field-specific focus navigation
- **Session Watchdog**:
  - Now reads timeout from config instead of hardcoded 5 minutes
  - Disabled by default (0 = no auto-lock) for uninterrupted POS usage

### Fixed
- Removed redundant "Edit Profile" sidebar button (Users tab provides full user editing)
- Removed BtnProfile QSS rules from dark theme
- Removed unused badge UI code and fixed receipt preview crash
- Security hardening: removed PyQt imports from service layer, standardized Decimal precision
- Escaped LIKE patterns in search queries, added sale error handling, limited history query size
- Added pagination, threading for heavy operations, input validation, SSL support, statement timeout
- Standardized DB session patterns, replaced print statements with proper logging
- Fixed detached object errors with eager loading

## [0.3.0] - 2026-02-18

### Added
- **LAN & Multi-Terminal Architecture** (Phase 18):
  - Network database mode supporting PostgreSQL for multi-terminal shared database
  - Network settings page with connection testing and server configuration
  - One-click data migration from SQLite to PostgreSQL
  - Terminal ID configuration for multi-register identification
  - Database mode switching (Standalone/Network) with restart handling

### Changed
- Introduced module-level logging throughout codebase
- Centralized network config extraction
- Bound parameters for sequence reset operations

### Fixed
- Prevented transaction abort on sequence reset
- Trigger application restart when db_mode changes
- Network PR review feedback fixes
- Space-efficient layout improvements
- Multiple UI fix iterations for settings and management views

## [0.2.0] - 2026-02-17

### Added
- **Dynamic Theme System**:
  - Dark theme ("Ceylon Night") and Light theme ("Ceylon Day")
  - ThemeService for stylesheet application with font variable injection
  - ResourceLoader for Qt font registration before UI initialization
- **Localization**:
  - LanguageService with English, Sinhala, Tamil support
  - Translation file generation script
- **Sales View Enhancements**:
  - ActionPanel with keyboard shortcut grid layout
  - Horizontal search modes (All, Barcode, Code, Name)
  - Resizable QSplitter-based layout
  - Side menu overlay with slide animation
- **Reporting & Automation** (Phase 14):
  - Profit & Loss report and Tax Liability report
  - EmailService with threaded SMTP and PDF attachments
  - SchedulerService for automated daily sales reports
  - ReportViewer with direct print and email capabilities
- **Shift Management**:
  - Shift closing wizard with blind cash counting
  - Z-Report generation with variance tracking
  - DenominationWidget for configurable currency counting

### Changed
- Refactored MainWindow as mode-switcher (Sales vs Management)
- Created ManagementView with collapsible sidebar and smooth animations
- Redesigned settings dialog with VS Code-inspired sidebar
- Standardized form layouts across all settings pages

### Fixed
- QPainter warnings from invalid pixmaps
- Asset paths for logo and user badges using pathlib
- Linting alignment between Black (120 chars) and Flake8

## [Unreleased] - 2025-12-01

### Added
  - Implemented Advanced Receipt Engine with support for graphical logos, barcodes, item merging, and a visual previewer.
  - Added "Receipt" tab in Settings for customizing header, footer, logo, barcode, tax breakdown, item merging, and print options.
  - Added Visual Receipt Preview dialog that simulates the final receipt layout.
  - Implemented item merging logic for receipts.
  - Implemented Shift Closing & Z-Report features.
- **Theme & Localization** (Phase 16):
  - Implemented Dynamic Theme Switching (Dark/Light).
  - Created `ThemeService` for handling stylesheet application and variable injection.
  - Created `LanguageService` for managing application translations.
  - Added Theme and Language selectors to `SettingsView`.
  - Added `scripts/update_translations.py` to generate translation files.
- **Sales View Polish** (Phase 16.2):
  - Implemented `ActionPanel` with "Key-Corner" layout.
  - Added Horizontal Search Modes (All, Barcode, Code, Name).
  - Replaced layout with resizable `QSplitter`.
  - Fixed Header Logo.
- **Shift Closing & Z-Report** (Phase 12):
  - Implemented `ShiftService.get_shift_summary` for financial snapshots.
  - Created `DenominationWidget` for blind cash counting.
  - Developed `ShiftClosingDialog` wizard (Count -> Review -> Close).
  - Implemented `ShiftClosingDialog` wizard (Count -> Review -> Close).
  - Added Z-Report generation in `ReceiptService` with variance tracking.
- **Reporting & Automation** (Phase 14):
  - Implemented `ProfitLossReport` and `TaxLiabilityReport` (Financials).
  - Implemented `EmailService` with threaded SMTP support and PDF attachments.
  - Styled Cart Table with borderless, alternating row colors and large text.
  - Added massive Green "PAY" button for improved usability.
  - Created `SchedulerService` for automated daily sales reports.
  - Enhanced `ReportViewer` with Direct Print and Email capabilities.
  - Added Automation Settings tab for configuring Auto-Report schedules and SMTP.

### Refactored
- **Settings Dialog UX Overhaul (Phase 3 - Vertical Alignment Fix)**:
  - Fixed vertical centering issue where content floated in the middle of the page.
  - Wrapped all FormLayout pages in VBoxLayout containers with AlignTop alignment.
  - Content now properly aligns to the top of the settings area for all pages.
  - Improved QComboBox and QSpinBox arrow visibility with larger CSS triangles and better colors (#CCCCCC for dark, #495057 for light).
- **Settings Dialog UX Overhaul (Phase 2 - Field Expansion Fix)**:
  - Fixed short input fields issue by implementing `QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow` across all settings pages.
  - Standardized form layouts with right-aligned labels and consistent spacing (15px vertical, 20px horizontal).
  - Removed redundant page headers inside content areas (headers were causing visual clutter).
  - Improved sidebar width to 260px for better proportions (25% sidebar, 75% content).
  - Enhanced input field styling with 32px minimum height and proper border radius (4px).
  - Updated all 10 settings pages (General, Sales, Tax, Inventory, Documents, Receipt, Hardware, Payment, Automation, Profile).
  - Ensured QTextEdit fields also expand properly with matching styles.
  - Applied industrial enterprise-standard form layouts with optimal margins (30px).
- **Settings Dialog UX Overhaul (Phase 1)**:
  - Removed redundant floating header (window title is sufficient).
  - Redesigned sidebar with VS Code-inspired styling (#252526 background).
  - Implemented active item indicator with 3px Cyan left border and cyan text.
  - Improved content area input styling with proper heights, consistent padding (10px left), and focus states.
  - Enhanced form label alignment and contrast (#DDDDDD on dark theme, #495057 on light theme).
  - Unified footer bar with better spacing and right-aligned action buttons.
  - Updated both dark.qss and light.qss for consistent industrial appearance.
- **Sales Screen Overhaul** (Phase 6):
  - Redesigned `SalesView` with a split-screen "Command Console" layout.
  - Implemented Left Panel (75%) for Cart, Search, and Totals.
  - Implemented Right Panel (25%) for Action Grid and Payment.
- **Management Sidebar Polish**:
  - Refactored sidebar to be collapsible with smooth animations.
  - Implemented full-width navigation buttons with dynamic styling (Center vs Left align).
  - Added distinct styling for "POS / Sales" (Green) and "Logout" (Red) buttons.
  - Fixed User Badge loading logic and asset paths.
- **UI Architecture**:
  - Refactored `MainWindow` to act as a mode-switcher (Sales vs. Management) without a permanent sidebar.
  - Created `ManagementView` (`ui/views/management_view.py`) as the dedicated Back Office container with sidebar navigation.
  - Updated `SalesView` (`ui/views/sales_view.py`) with a top header and "Three Dots" menu button for navigation.
  - Implemented `SideMenu` (`ui/widgets/side_menu.py`) skeleton for future slide-out navigation overlay.
- **Side Menu Overlay**:
  - Implemented fully functional `SideMenu` widget with Navigation, User Profile, and System Toolbar.
  - Added slide-in/out animation in `SalesView`.
  - Implemented click-outside-to-close behavior using `eventFilter`.
  - Wired up navigation signals (`Management`, `Logout`, `Fullscreen`, `Power`) in `MainWindow`.
- **Code Review Remediation** (PR #4):
  - Refactored `ReceiptService` to restore header logic and improve safety.
  - Refactored `ShiftService` to correctly handle shift end times in summary calculations.
  - Refactored `DenominationWidget` for configurable currency and robust math.
  - Refactored `ShiftClosingDialog` for safe access and better styling.
  - Fixed linting errors (E231, F401).
- **Code Review Remediation** (Reports & Tests):
  - Renamed `CashFlowReport` to `CashMovementAuditReport` to resolve naming collision.
  - Refactored `EmailService` to use `QThreadPool` for thread-safe email sending.
  - Restored missing `pin_input` field in `ManagerOverrideDialog`.
  - Restored missing Name and Price labels in `ProductCard` (Touch Widgets).
    - Deleted unused `ui/views/reports_view.py` after verifying `ManagementView` imports.
  - Fixed `test_purchase_service.py` to correctly match `PurchaseService` signature.

### Fixed
-   Resolved `QPainter` warnings by ensuring valid pixmaps and sizes in `ManagementView`.
-   Fixed asset paths for Logo and User Badges using `pathlib`.
### Added
- **Theme & Localization** (Phase 16):
    -   Implemented Dynamic Theme Switching (Dark/Light).
    -   Created `ThemeService` for handling stylesheet application and variable injection.
    -   Created `LanguageService` for managing application translations.
    -   Added Theme and Language selectors to `SettingsView`.
    -   Added `scripts/update_translations.py` to generate translation files.
- **Sales View Polish** (Phase 16.2):
    -   Implemented `ActionPanel` with "Key-Corner" layout.
    -   Added Horizontal Search Modes (All, Barcode, Code, Name).
    -   Replaced layout with resizable `QSplitter`.
    -   Fixed Header Logo.
- **Light Theme Overhaul** (Phase 16):
    -   Rewrote `light.qss` with "Enterprise Light" aesthetic (Borders, High Contrast).
    -   Implemented "Restart Required" strategy for theme changes to ensure asset integrity.
    -   Updated `ThemeService` to provide dynamic assets (Logo/Icons) based on theme.
    -   Fixed `CartService` crash by ensuring `tax` key defaults to Decimal.
    -   Refactored `SalesView` layout to ensure Header visibility.
  - Resolved `QPainter` warnings by ensuring valid pixmaps and sizes in `ManagementView`.
  - Fixed asset paths for Logo and User Badges using `pathlib`.
  - Resolved persistent `E501` line length errors across multiple files.
  - Fixed `IndentationError` in `side_menu.py`.
  - Removed unused imports (`F401`) in `manager_override_dialog.py`.
  - Aligned `black` and `flake8` configuration to use 120 characters line length.
  - Fixed `E702` multiple statements on one line in `email_service.py` and `history_view.py`.
  - Fixed `E231` missing whitespace in `history_view.py`.
- **Code Review Remediation (Critical)**:
  - Synced Black and Flake8 line lengths to 120 characters (`pyproject.toml`).

***

## [0.1.0] - 2025-11-29

### Added
- **Transaction History & Refunds** (Phase 8.3):
  - Implemented `HistoryView` with transaction filtering by date range and search.
  - Added full refund processing with automatic stock restoration.
  - Integrated refund tracking via `refund_of_sale_id` foreign key in `Sale` model.
  - Updated `ReceiptService` to format refund vouchers with `REFUND VOUCHER` header.
  - Added `TransactionService.process_refund()` method with validation and audit logging.
  - Supports refunds for both regular and composite products with proper stock restoration.
  - History view accessible via main window sidebar navigation.
- **Composite Products** (Phase 8.2):
  - Implemented bundle/hamper support in Product Editor.
  - Added `is_composite` flag to `Product` model for quick identification.
  - Created `ProductEditorDialog` with tabbed interface for managing compositions.
  - Stock deduction automatically handles child products when composite items are sold.

  ### Fixed
  - Resolved SQLite migration constraint naming issues for refund foreign key.
  - Fixed f-string format specifiers causing flake8 E231 errors.
  - Enforced validation on `HardwarePage` (`settings_pages.py`) so that **Scale Barcode Prefix** must be exactly 2 digits.
  - Updated `SettingsView.save_all` (`settings_view.py`) to catch validation errors and show a warning message instead of crashing or saving invalid data.
  - Switched `UserService.update_user_profile` (`user_service.py`) from `print` to `logging.error` for proper error logging.
  - Ran `pre-commit run --all-files` and confirmed it passes; verified changes match the requested logic.
  - Optimized `TransactionService` to use batch queries, eliminating N+1 performance issues.
  - Secured `ThemeService` against CSS injection by validating font size.

  - Hardened `UserService` with PIN validation, input sanitization, and added `get_recent_activity`.
  - Fixed `AttributeError` in `SalesView` by updating `update_cart_ui` to use `CartService.get_totals()`.
  - Fixed `AttributeError` in `SalesView` by renaming `total_label` to `lbl_total` to match usage.
  - Refactored `SalesView` summary panel to include `lbl_item_count`, `lbl_subtotal`, `lbl_tax`, and `lbl_discount`.
  - Fixed `TypeError` in `UserService.get_recent_activity` by making `user_id` optional.
  - Resolved `DetachedInstanceError` in `UserService` by eager loading user relationship.
  - Implemented missing `UserService` methods (`get_all_users`, `get_all_roles`, `create_user`, `update_user`).
  - Fixed `TypeError` in `SettingsView` by correcting boolean value in `settings.json`.

***

## [0.1.0] - 2025-11-25
### Added
  - Initial project structure scaffolding.
  - Configuration files (`.gitignore`, `requirements.txt`).
  - Database layer (`core/database.py`) with Singleton pattern and SQLAlchemy 2.0.
  - Domain models (`core/models/__init__.py`) for `User`, `Category`, `Product`, `Sale`, `SaleItem`.
  - Seeding script (`scripts/seed.py`) with Sri Lankan retail data.
  - Authentication Service (`core/services/auth_service.py`) with PIN hashing.
  - Global Theme (`ui/styles/theme.qss`) implementing "Ceylon Byte" industrial design.
  - Login UI (`ui/views/login_view.py`) with custom Numpad and Split Screen layout.
- **Transaction Operations** (Phase 8):
  - Implemented **Hold/Recall Bill** functionality.
  - Implemented **Void Bill** (Clear Cart) functionality.
  - Added `SuspendedTransaction` model.
- **Hardware & Receipts** (Phase 5 & 9):
  - Implemented `IPrinter` interface and `ESCPOSDriver` (with Mock fallback).
  - Implemented `ReceiptBuilder` for formatting Sri Lankan compliant receipts.
  - Integrated printing and cash drawer kick into `TransactionService`.
- **Inventory & Security** (Phase 3 & 4):
  - Implemented `InventoryMasterView` (Advanced Grid with Search).
  - Implemented RBAC Models (`Role`, `Permission`, `RolePermission`, `AuditLog`).
  - Updated `User` model to use `role_id` relationship.
  - Standardized Development Environment (`setup_development_environment.py`).
  - **Fixed**: Resolved `DetachedInstanceError` in Login by eagerly loading `User` roles.
  - **Fixed**: Corrected attribute name mismatch (`stock_qty`) in Inventory View.
  - **Fixed**: Resolved `InvalidRequestError` in Product Service by using `session.expunge_all()`.
- **Transaction Ops & Security** (Phase 3 & 8):
  - Implemented `PermissionService` and `ManagerOverrideDialog`.
  - Enforced RBAC on Void operations (requires Manager PIN if unauthorized).
  - Enhanced Hold/Recall with list selection (`SuspendedTransaction`).
- **Advanced Payments & Auditing** (Phase 2 & 10):
  - Implemented Split Payments (Cash/Card/Credit).
  - Implemented Credit Sales with Customer Credit Limit checks.
  - Added `LoggingService` for database-backed Audit Logs.
  - Enabled Database Connection Pooling for performance.
- **Inventory Integrity & Speed/UX** (Phase 4, 5, 6):
  - Implemented Composite Items (Bundles/Hampers) with component stock deduction.
  - Added Stock Adjustment Tool with audit logging (`InventoryLog`).
  - Implemented Low Stock Indicators in Inventory Master.
  - Added Global Barcode Scanner Hook for instant input handling.
  - Added System Status Bar (Printer/Network status).
  - Refined Login Screen: Hidden Status Bar, Enabled Numpad Support.