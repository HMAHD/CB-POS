# Locked Decisions

Append-only log of decisions the owner has made. An agent may **not** reverse or reinterpret a decision here. If one looks wrong given new evidence, raise it with Stop & Ask (RELEASE_PLAN.md §0.5).

Format: `D<n> — <date> — #<issue> — <decision>`. New decisions go at the bottom with the next number.

## Carried over from the 2026-10-23 plan

**D1 — 2026-10-23 — #731 — Full printer verification.** Test report printing from the background thread on Windows with real thermal (58 mm and 80 mm) and A4 printers, plus Microsoft Print to PDF.

**D2 — 2026-10-23 — #799 — PostgreSQL network mode is fully supported.** Connection and migration belong in one guided Network Setup flow. After a successful connection, an administrator on the designated **Main PC** may run Alembic. Tills never migrate. A till that finds a schema mismatch blocks with "Main PC update required."

**D3 — 2026-10-23 — #800 — Verified first connection (certificate pinning).** Show the Main PC certificate's SHA-256 fingerprint on both machines, require the user to confirm they match, persist the pin, and block and audit any later certificate change. The sync token is never sent before the pin is verified.

**D4 — 2026-10-23 — #810 — `ROUND_HALF_UP` everywhere.** One explicit money-rounding helper governs currency, taxes, AVCO and totals. The rounded net is calculated as total − rounded VAT − rounded SSCL, so the components always reconcile to the total. The VAT rate accepts two decimals.

**D5 — 2026-10-23 — #812 — Partial refunds.** Refunds are allocated to the original tenders proportionally by default. A manager with permission may override to cash or customer credit, but only with a reason, and the override writes an AuditLog entry.

**D6 — 2026-10-23 — #814 — Full tax-invoice compliance.** Verify against official IRD/Gazette sources. Implement the mandated serial, the required fields, amount in words where required, and `ORIGINAL` / `COPY ONLY` marking. Ordinary retail receipts stay a separate document type.

**D7 — 2026-10-23 — #815 — Installer architecture deferred.** Paid code signing is not viable now. (Re-scoped by D13: the parts of #815 that need no paid signing are now in Phase 10A.)

**D8 — 2026-10-23 — #817 — GPLv3 distribution.** Keep PyQt6. Distribute CB-POS and its corresponding source under GPLv3, and add privacy and third-party notices. Legal review is required before public release.

**D9 — 2026-10-23 — #831 — Independent SSCL model.** `sscl_registered` is independent of VAT registration. Support Retail / Manufacturer / Distributor turnover presets. Model SSCL exemptions separately. Remove SSCL from customer receipts and keep it in liability reporting.

**D10 — 2026-10-23 — #878 — CODE128 for the receipt invoice barcode.** Use code set `{B}`, with dimensions calculated to fit the longest allowed document number on both 58 mm and 80 mm paper.

**D11 — 2026-10-23 — #914 — Database-enforced concurrency.** Use PostgreSQL row locking (`SELECT … FOR UPDATE`) plus a partial unique index, proven by a test with two concurrent database connections.

**D12 — 2026-10-23 — #918 — Remove every forbidden Qt `destroyed` hook.** Use `call_on_destroyed` or owner-bound callbacks, remove redundant cleanup hooks, and add a guardrail test that fails if `destroyed.connect(` appears outside `destroy_hooks.py`.

## 2026-10-28

**D13 — 2026-10-28 — scope — Former backlog is in scope.** All 23 `backlog` issues (#815, #923–#944) are included in this plan as Phases 10A–10C, after the public release gate. Product-design gates in those issues still require Stop & Ask before implementation.

**D14 — 2026-10-28 — priority — Phase order approved.** Data loss and money first, then security, cross-till correctness, report truth, hardware and language output, release paperwork, and finally features (RELEASE_PLAN.md §1.1).

**D15 — 2026-10-28 — process — Defects discovered during remediation** are filed as GitHub issues and added to PROGRESS.md and the relevant phase (RELEASE_PLAN.md §0.9).

## 2026-10-29 — UI system (from docs/remediation/UI_SYSTEM_AUDIT.md)

**D16 — 2026-10-29 — UI — Foundation first.**
1. Build the design system layer: tokens, shared components (PageHeader, ActionBar, DataTable, FilterBar/DateRangeFilter, KpiStrip, FormDialog, EntityPicker, StatusPill, ContextMenu builder), the view lifecycle contract (`on_activated`), and guardrails.
2. Then migrate screens one by one.
3. No screen gets one-off styling.

**D17 — 2026-10-29 — Purchasing IA.**
- Tabs: Suppliers | Purchase Orders (new screen) | Goods Received | Payables.
- "New PO" and "New GRN" are actions that open focused forms. A GRN can be started from a PO ("Receive this order").

**D18 — 2026-10-29 — Stock Control.**
- One sidebar section, **Stock Control**, with tabs Reorder | Stock Count (renamed from Stock Take) | Adjustments (Phase 4 #794).

**D19 — 2026-10-29 — Who builds.**
- Claude builds the foundation (tokens, components, view lifecycle, guardrails).
- Gemini migrates screens onto it, following specs in the remediation plan.

**D20 — 2026-10-29 — UI — Colour tokens keep the documented palette.**
- The tokens are the palette in CLAUDE.md: dark `#1E1E1E`/`#252526`, cyan `#00BCEB`, green `#39FF14`, yellow `#FFDC00`, red `#FF4136`; light `#F8F9FA`/`#FFFFFF`, blue `#0D6EFD`, green `#198754`, red `#DC3545`.
- Every stray shade snaps to its nearest token.
- The goal is consistency, not a new look.

**D21 — 2026-10-29 — #948 — Quarantining tracked pre-existing failures.** Pre-existing failures that are already tracked by an open issue may be quarantined with `xfail(strict=True)` and a reason naming the issue. `strict=True` makes CI fail when the bug is fixed, so the marker must be removed in the fixing PR. Any other use of xfail or skip is still forbidden (§0.3).

**D22 — 2026-10-30 — #856 — Nullable audit_logs.user_id for terminal events.** Make audit_logs.user_id nullable via an Alembic migration so terminal-scoped security events like LOCKOUT can be recorded with user_id=None without attributing unknown attempts to the Admin user or polluting the audit trail.

**D23 — 2026-11-04 — #914 — Concurrency locking via `FOR UPDATE` and `refunded_qty` CHECK (amending D11).** Replace D11's partial unique index on `sales.refund_of_sale_id` with row-level locking (`SELECT … FOR UPDATE` via `with_for_update=True`) on the original sale in `void_sale` and refund operations, paired with the database CHECK constraint on `sale_items.refunded_qty` (`ck_sale_items_refunded_qty`) from Phase 3A (D5, #812). This prevents concurrent over-refunds and race conditions in network mode while allowing legitimate multiple partial refunds of a single sale.

**D24 — 2026-11-05 — #812 — Partial-refund VAT proportional to value.** A partial refund's VAT is proportional to value now (`round_money(sale.tax_vat * value / sale.total_amount)` with remainder reconciliation on final refund). Switch to line-level calculation once #797 stores the per-line taxable flag in Phase 6.1.

**D25 — 2026-11-08 — #831 — Independent SSCL registration and presets.** `sscl_registered` is independent of `vat_registered` (defaulting on config load to current `vat_registered` if unset). Support turnover presets: RETAIL (50%), MANUFACTURER (85%), DISTRIBUTOR (25%), CUSTOM. SSCL base is VAT-exclusive turnover: `amount / (1 + vat_rate/100)` for VAT-taxable lines in VAT-registered shops; full `amount` for lines where no VAT was charged (VAT-exempt or shop not VAT-registered); 0.00 for SSCL-exempt lines. SSCL is removed from customer receipts and invoices, shown in tax reports only.

**D26 — 2026-11-09 — #810, #831 — Accountant review packet for Tax Filing Summary and Profit & Loss.** Tax Filing Summary and P&L report outputs for the reconciliation day (incorporating VAT/SSCL combinations, voids, partial/full refunds, discounts and loyalty redemptions) are exported and reconciled. The accountant review packet is attached to the PR with the reconciliation artifacts confirming exact tie-out across gross revenue, net revenue, input VAT, output VAT, SSCL liable turnover, and net cash flow.

## 2026-11-12

**D27 — 2026-11-12 — #817 — GNU GPLv3 distribution confirmed (confirming D8, superseding closed-source notes).** The owner chose the GPLv3 distribution path on 2026-11-12. Keep PyQt6. CB POS is free and open-source software under the GNU General Public License version 3 (GPLv3). Every binary release provides the complete corresponding source code for that exact version via public tagged repository link (`https://github.com/HMAHD/CB-POS/tree/v{version}`). There is no closed-source freeware EULA and no additional "no resale", "no modification", or other GPL-incompatible restrictions. This supersedes all previous "closed source / not open source" product notes. Final owner and lawyer review remains required before the first public release.

**D28 — 2026-11-12 — #820, #821 — Phase 9 warranty development pulled forward.** The owner explicitly approved starting Phase 9 (Warranty and Repairs) before the public release gate (§1.3) passes, as permitted by the Phase 9 dependency rule in `phase-09-warranty.md`. Warranty development and testing proceed on internal pre-release builds while unresolved legal review gates (#817) and physical hardware verification gates (#819, #911, #731, #878, #877) continue to hold the public release gate.

**D29 — 2026-11-12 — #821, #822 — Warranty Policy Resolution Semantics and Decision Gate for Deactivated Policies.**
1. In W1 (#821), `WarrantyService.resolve_policy()` returns the explicitly assigned policy (or category default) even if `is_active is False`, ensuring historical truth and auditability are preserved without silent fallback to category or none.
2. New assignments of deactivated policies to products or categories are rejected at the service and UI layers.
3. Owner decision gate for W2 (#822): The product/business policy for checkout behavior on existing products carrying an inactive policy must be explicitly resolved prior to implementing #822 (Options: A) Honor inactive policy for existing inventory at checkout; B) Treat inactive policy as no coverage at checkout; C) Warn cashier at checkout and prompt for manager override).
4. Under D15, security hardening was added to `CategoryService.create()` and `update()` to fail closed if `acting_user_id` is None/unauthenticated whenever a warranty policy assignment is attempted, matching `WarrantyService` and `InventoryService` mutation boundaries.

**D30 — 2026-11-12 — #822 — Inactive Policy Resolution at Checkout (W2).**
For checkout and per-unit warranty registration in W2 (#822), resolving a product or category assignment to an inactive policy produces no new warranty coverage (`WarrantyService.resolve_coverage_for_sale` or registration issues no `Warranty` row). The inactive assignment remains visible and preserved on the product/category; it does not fall through to any category or parent policy (fail-closed against silent substitution), and W2 adds no cashier warning or manager override prompt.

## 2026-11-19

**D31 — 2026-11-19 — scope — Phase 10A packaging and printing development authorized ahead of public release gate.**
The owner explicitly authorized internal development of Phase 10A (Packaging and Printing) prior to resolving the public-release human gates (legal review #817, label hardware verification #819, receipt hardware verifications #731/#877/#878/#911, and warranty card hardware verification #824). Development and testing proceed on internal pre-release builds; the public release gate has not passed.

**D32 — 2026-11-19 — #925 — Receipt font choice and benchmark.**
1. Ship Clear (Noto Sans default) and Compact (Yaldevi for Sinhala; retain Noto Sans Tamil for Tamil because Yaldevi is not a Tamil font).
2. Offer Windows Nirmala UI only if it passes the same benchmark; otherwise keep it hidden rather than guessing.
3. Never offer arbitrary system fonts. Persist selection safely with Clear as fallback.

**D33 — 2026-11-19 — #815 — Installer 64-bit architecture and signing scope.**
1. First public build remains unsigned, following D7.
2. Publish clear SmartScreen instructions in user-facing installation documentation.
3. Track paid code signing separately for later in a dedicated GitHub follow-up issue once a legal entity and signing budget exist.
4. Do not ship a portable ZIP. The installer must install in 64-bit mode (`Program Files`), while upgrading existing 32-bit installations in place under `Program Files (x86)`.

## 2026-11-20

**D34 — 2026-11-20 — scope, #942 — Phase 10B shop workflows authorization and shop presets foundation.**
1. Starting Phase 10B now authorizes internal development before unresolved public-release human gates; it does not declare the release gate passed.
2. The documented seven-shop preset matrix in #942 is approved (Grocery, Pharmacy, Hardware, Clothing, Phone & Electronics, Bookshop, Bakery).
3. `optional` cells in the matrix mean OFF initially but available later in Settings → Features.
4. The wizard step "What kind of shop is this?" appears after Shop Information in the first-run Setup Wizard.
5. "Other" enables no optional features and ensures the basic `pcs` unit exists.
6. Before implementation, propose a minimal seeded-category matrix for owner approval via Stop & Ask.

**D35 — 2026-11-20 — #942 — Seeded-category matrix and localized Category.name storage (Option A).**
1. The proposed minimal category matrix for the 7 shop types (and empty list for Other) is approved. All seeded categories are top-level.
2. Deduplication is normalized (case-insensitive, trimmed) and idempotent.
3. Category.name is stored directly in the active setup-wizard language chosen by the merchant (EN/SI/TA), without adding name_si/name_ta schema columns.
4. The 28 draft Sinhala and Tamil category names are added to the PROGRESS.md i18n review list for native review.

**D36 — 2026-11-20 — #932 — Phase 10B.1 Power-cut autosave scope, preset enablement, and compatibility.**
1. Build #932 now as Phase 10B.1.
2. `power_cut_autosave` is ON in every shop preset in `PRESET_MATRIX`, including Other.
3. A fresh database with no applied preset remains OFF.
4. Upgraded/existing shops: do not reapply a whole preset because that could overwrite customized flags. If a shop already has configured feature flags, the migration / compatibility path safely ensures `power_cut_autosave` is enabled without resetting any user-configured flags.

**D37 — 2026-11-20 — roadmap, Phase U — Phase sequencing and ownership.**
1. Complete Phase 10B before Phase U. Defer Phase 10C to a later release.
2. Run the risk-ranked retrospective integrity audit of completed remediation work before Phase U structural changes.
3. Claude owns all Phase U discovery, architecture, implementation, review, and integration. This supersedes D19's Claude-foundation/Gemini-migration split for Phase U.
4. Existing issues #963–#975 remain inputs, but none proceeds automatically: Phase U.0 must re-baseline and reconcile them against the final Phase 10B `main`.

**D38 — 2026-11-20 — Phase U — Discovery gate and interaction model.**
1. CB POS is keyboard-first and mouse-friendly. Touch-specific sizing, gestures, and interaction patterns are not current Phase U requirements unless separately approved later.
2. Phase U begins with U.0 discovery: a complete surface inventory, UI architecture map, journey-based UX audit, dark/light and trilingual visual audit, measured performance baseline, and reconciliation of `UI_SYSTEM_AUDIT.md` plus issues #963–#975.
3. U.0 must investigate the owner's six concerns: oversized view responsibilities; unfriendly workflows; scattered view/dialog ownership; opaque or mismatched text backgrounds; duplicated update/hardware checking; and moving Help/About from Sales navigation toward Settings while retaining keyboard-accessible contextual help.
4. File length is a maintainability signal, not proof of slowness. Runtime claims require measurements, and extraction follows natural responsibility seams rather than an arbitrary line target.
5. Before implementation issues are created or expanded, present an evidence-backed, deduplicated issue map for owner approval. The durable brief is `PHASE_U_DISCOVERY_BRIEF.md`.

## 2026-11-21

**D39 — 2026-11-21 — #931 — Phase 10B.2 Price Board scope, keyboard shortcut, and actions.**
1. Internal/test-only implementation now; validation with 5–10 real shops remains mandatory before public release.
2. F11 opens Price Board from Sales.
3. Actions: Save and Save & Print Labels.

**D40 — 2026-11-21 — #931 — Price Board language resolution.**
Price Board is an operator-facing management dialog, so product names follow the current UI language (`get_language()`) with fallback to English, not customer-facing receipt language. An English UI displays English product names even when `receipt_language` is configured as Sinhala or Tamil.

**D41 — 2026-11-21 — #937 — Purchase-unit conversion MVP scope.**
1. Build and test #937 internally now; validation with 5–10 real shop owners remains mandatory before public release.
2. MVP supports purchasing in one purchase unit and stocking/selling in the base unit only.
3. Multi-unit selling and separate sale prices per unit are deferred.

## 2026-11-22

> [!NOTE]
> Disambiguation: Two `D42` entries were recorded on 2026-11-22 for different scopes — `D42–D53` cover `#926` batch/expiry decisions, and the second `D42` covers the Phase U parallel-handoff amendment. Historical headings are preserved unchanged without renumbering; new decisions continue from `D54`.

**D42 — 2026-11-22 — #926 — Batch tracking toggle and independent nullability.**
Product batch tracking is controlled via a single per-product toggle `Product.tracks_batches: bool` (default False). In `ProductBatch`, `batch_no` and `expiry_date` are independently nullable in the database schema. Validation requires at least one of `batch_no` or `expiry_date` to be specified upon batch creation (supporting expiry-only bakery items, batch-only hardware items, and full pharmacy batches).

**D43 — 2026-11-22 — #926 — Synthetic opening batch migration.**
When `tracks_batches` is enabled for an existing product with `stock_qty != 0`, the service automatically generates a synthetic opening batch (`batch_no="OPENING"`, `expiry_date=None`, `qty_on_hand=stock_qty`, `cost=product.cost`, `mrp=product.price`, `is_active=True`). This guarantees the mathematical invariant `Σ batch.qty_on_hand == product.stock_qty` holds from the exact moment tracking is enabled without blocking the merchant or requiring an upfront inventory count, even if stock is negative under `allow_negative_stock = True`.

**D44 — 2026-11-22 — #926 — Per-batch stock count (stock take).**
Stock counts (stock take) for batch-tracked products are conducted per batch. The counting interface displays expected quantities grouped by batch (`batch_no`, `expiry_date`, `mrp`), records counted quantities per batch in `StockCountItem.batch_id`, and generates `StockMovement` rows capturing `batch_id`. Variance adjustments adjust specific batches directly so `Σ batch.qty_on_hand == Product.stock_qty` is preserved without arbitrary variance dumping.

**D45 — 2026-11-22 — #926 — FEFO allocation, line splitting, and concurrency locking.**
Automated allocation applies strict First-Expiry-First-Out (FEFO) sorting (`expiry_date ASC NULLS LAST`, `received_at ASC`, `id ASC`). In PostgreSQL network mode, candidate batches are locked using `SELECT ... FOR UPDATE` in deterministic order. If a requested quantity spans multiple batches, the sale splits into distinct `SaleItem` rows. When negative stock is permitted by shop settings and available batch stock is exhausted, the newest active batch absorbs the negative balance to maintain `Σ batch.qty_on_hand == product.stock_qty`.

**D46 — 2026-11-22 — #926 — Cashier interaction, differing MRPs, and mid-sale expiry.**
When active batches share identical MRPs, FEFO allocation is silent. When active batches carry differing MRPs, a lightweight `BatchPicker` dialog appears (defaulting to FEFO, displaying batch, expiry, MRP, and stock) enabling the cashier to match the shelf box. Lines with different MRPs are displayed as distinct cart lines. At checkout payment commit, `process_sale` re-validates expiry dates against current system date; if expired, checkout blocks until manager override or line removal.

**D47 — 2026-11-22 — #926 — Manager override permission and audit for expired stock.**
Selling an expired batch requires the `sales.override_expired_batch` permission (assigned by default to Admin and Manager roles). Encountering an expired batch presents `ManagerOverrideDialog` with regulatory warnings (NMRA/CAA compliance). On manager PIN authorization, an `AuditLog` row (`EXPIRED_BATCH_OVERRIDE`) records manager ID, cashier ID, product ID, batch number, and expiry date. If cancelled, the line or checkout remains blocked.

**D48 — 2026-11-22 — #926 — Voids and refunds return to original batch.**
Stock returned via sale void or customer refund returns strictly to the original `SaleItem.batch_id` via `StockMovement(type="RETURN"|"VOID", batch_id=...)`. Foreign key `RESTRICT` prevents deletion of referenced batches. If the batch was inactive (`is_active=False`) or at zero quantity, receiving returns reactivates it (`is_active=True`). Expired returned stock correctly appears as expired on hand.

**D49 — 2026-11-22 — #926 — Per-batch MRP as line base price and tax/receipt truth.**
When `ProductBatch.mrp` is defined, it establishes the line's `original_price` and default `unit_price`. Line discounts and promotions reduce from this MRP. Overriding prices above `batch.mrp` requires manager override (CAA compliance). Phase 6 tax calculations and `round_money` apply to the resulting line subtotal. Thermal receipts and A4 tax invoices print the batch number and expiration date alongside the item name.

**D50 — 2026-11-22 — #926 — GRN interaction with unit conversion (#937).**
On GRN entry, batch details (`batch_no`, `expiry_date` [MM/YY parsed to month end], and optional base `mrp`) are captured. `ProductBatch` stores stock and cost strictly in base units (`base_qty = purchase_qty * factor`, `base_unit_cost = purchase_unit_cost / factor`). If an identical `(product_id, batch_no, expiry_date, mrp)` lot exists, its `qty_on_hand` is incremented and `received_at` updated; otherwise a new batch is created. `PurchaseItem.batch_id` captures the immutable batch reference.

**D51 — 2026-11-22 — #926 — Main-PC catalog ownership, LAN sync 1.7, and offline conflict handling.**
Batches are catalog entities created and edited exclusively on the Main PC under `require_catalog_writable`. Batch definitions and active balances sync down to tills via LAN sync protocol 1.7. Deletions propagate via `sync_deletions` tombstones. Tills push sales referencing `batch_id`. If concurrent offline tills overdraft a batch, the Main PC absorbs the overdraft as a negative batch balance, records the stock movement, and writes a `BATCH_OVERDRAFT_SYNC_CONFLICT` audit log entry, never retroactively invalidating completed offline sales.

**D52 — 2026-11-22 — #926 — Dashboard expiring list actions pending #930.**
The Dashboard "Expiring in 30/60/90 Days" view provides two active remediation workflows: "Write-off / Mark Expired" (opening Phase 4 `StockAdjustmentDialog` with reason `EXPIRED` and preselected batch) and "Discount / Clearance" (opening quick price markdown). The "Return to Supplier" action is shown but disabled with an informative tooltip (`batches.supplier_return_available_soon`) pending Phase 10B.5 (#930 Supplier Returns).

**D53 — 2026-11-22 — #926 — Alembic migration and recovery policy.**
Database changes use a dedicated Alembic migration: creates `product_batches` table with `version_id` optimistic locking, check constraint `ck_product_batches_has_identity`, and indexes on `(product_id, is_active, expiry_date, received_at)`, adds `tracks_batches` (Boolean, server_default 0) to `products`, and adds nullable `batch_id` FKs (with `ondelete="RESTRICT"`) to `sale_items`, `stock_movements`, `purchase_items`, `stock_count_items`, and `inventory_logs`. Batch mode (`batch_alter_table`) is strictly enforced for SQLite compatibility. Standard recovery policy applies: automatic pre-upgrade backup; transaction rollback on failure; in production, restore from backup if rollback is required after data entry.

**D42 — 2026-11-22 — roadmap, Phase U — Token-limited parallel handoff (amending D37(1) and D37(3)).**
1. As an exception to D37(1), after #937 is merged and post-merge `main` CI is green, provisional Phase U.0 discovery may begin while Gemini completes remaining Phase 10B work whose issue-specific owner gate has passed and decision has been recorded. This concurrency exception does not approve any feature's scope. Phase U product-code implementation still waits for the Phase 10B exit gate.
2. U.0 remains provisional until the Phase 10B exit gate has passed and discovery is delta-rebaselined against the recorded final Phase 10B `main` SHA with green post-merge CI.
3. No Phase U product-code implementation starts until that final baseline exists, the risk-ranked retrospective integrity audit is complete with release/data-integrity blockers resolved, and the owner has approved the deduplicated issue map.
4. Claude starts Phase U. As the exception to D37(3), Gemini may continue Phase U from the Phase 10B/Phase U execution playbook if Claude usage is unavailable; the same discovery, review, and integration gates still apply.

## 2026-12-14

**D54 — 2026-12-14 — #930, #933, #936, #941, #943 — Remaining Phase 10B issue dispositions (park/defer to unblock Phase U).**
Approve Option A: dispose the four remaining Phase 10B issues so Phase U can proceed after completing PR #1039 (`#926`), PR #1048 (`#1043`), and every checkbox of the canonical Phase 10B exit gate:
1. **#930 Supplier returns:** defer until after Phase U and real-shop validation. Preserve the research and design proposal in `#943` and close `#930` as parked for the current release scope. Also remove/hide any misleading "Return to Supplier — available soon (#930)" UI promise in `ExpiringBatchesDialog` (neutral copy or hidden control, keeping EN/SI/TA parity).
2. **#933 Serial/IMEI:** sale-side serial capture and lookup are delivered by `#823`, and `ShopTypes.PHONE_ELECTRONICS` preset (`#942`) enables both `Features.WARRANTY` and `Features.SERIAL_TRACKING`. Close `#933` as delivered for the current release scope, and record inbound GRN serial inventory in `#943` as a separate parked idea.
3. **#936 Size/colour variants and exchange:** defer until after Phase U and validation with real clothing shops. Preserve it in `#943` and close `#936` as parked for the current release scope.
4. **#941 Deposits and empties:** park in `#943` and close `#941`. Do not build it without evidence from real shops.

## 2026-12-19 — Phase U2 Post-Phase-U Stabilization & UI/UX Polish

**D55 — 2026-12-19 — #1079 — Remove `ModalDimmer` backdrop scrim overlay (Option B).**
Remove the `ModalDimmer` backdrop scrim overlay completely rather than maintaining cross-platform event-filter window dimming (eliminating the stuck-scrim failure mode caused by transient PyQt6 SIP wrapper churn on C++-owned dialogs such as `QMessageBox.information/warning/question`, `QFileDialog`, and `QColorDialog`). Retain lightweight automatic alternating-row-color enforcement (`_enable_alternating_colors`) on dialog `QTableWidget`, `QTableView`, `QTreeWidget`, and `QTreeView` instances.

**D56 — 2026-12-19 — #1081 — Evidence-based `feature_flags` backfill on upgrade and consistent Credit/Cheque/Warranty UI gating (Option A, refined after EGM audit 2026-12-24).**
1. Style `QLabel#FeatureName` in both `dark.qss` and `light.qss` with `background-color: transparent;` and QSS typography (removing Python-side `QFont` point-size mutation).
2. Reconcile unconfigured `feature_flags` rows on existing/upgraded databases via an idempotent forward Alembic migration (revising `e6f7a8b9c0d1`, no-op downgrade) without overwriting any row that already exists in `feature_flags`. Use **transactional evidence only** — never `payment_methods.is_active`, template `warranty_policies`, or raw `units` row count (all seeded by `DatabaseSetupService.create_empty_database()`):
   - `power_cut_autosave`: `EXISTS (SELECT 1 FROM users)` (fulfilling D36(4)).
   - `warranty`: `EXISTS` in `warranties` OR `warranty_claims` OR `warranty_policies WHERE is_active IS TRUE OR is_template IS FALSE` OR `products.warranty_policy_id IS NOT NULL` OR `products.plan_policy_id IS NOT NULL` OR `categories.default_warranty_policy_id IS NOT NULL` (matching `#821` / `WarrantyService.is_enabled()`).
   - `serial_tracking`: `EXISTS (SELECT 1 FROM warranties WHERE serial_number IS NOT NULL AND TRIM(serial_number) != '')`.
   - `credit_book`: `EXISTS` in `customer_ledger` OR `customer_payments` OR `customers WHERE current_debt != 0 OR credit_limit > 0` OR `sale_payments WHERE method_kind = 'CREDIT'`.
   - `cheques`: `EXISTS` in `sale_payments WHERE method_kind = 'CHEQUE' OR LOWER(TRIM(payment_method)) IN ('cheque', 'check')` OR `customer_payments WHERE LOWER(TRIM(payment_method)) IN ('cheque', 'check')`.
   - `batches`: `EXISTS (SELECT 1 FROM product_batches WHERE batch_no IS NOT NULL AND TRIM(batch_no) != '')`.
   - `expiry_dates`: `EXISTS (SELECT 1 FROM product_batches WHERE expiry_date IS NOT NULL)`.
   - `price_board`: `EXISTS (SELECT 1 FROM products WHERE price_changes_often IS TRUE)`.
   - `unit_conversion`: `EXISTS (SELECT 1 FROM products WHERE purchase_unit_id IS NOT NULL)` OR `EXISTS (SELECT 1 FROM purchase_items WHERE purchase_unit_id IS NOT NULL)`.
3. Gate `SideMenu.btn_receive_payment` ("Receive Payment") on both `feature_visible(Features.CREDIT_BOOK)` and `Permissions.CREDIT_RECEIVE_PAYMENT`; make `WarrantyService.is_enabled()` honor an explicit `feature_flags.warranty` DB row (never falling through to `ConfigService` or active policies when explicitly `False`, and failing closed on DB errors); refresh `SideMenu` (including `btn_management`) and `ManagementView` feature visibility live when opened/shown; cache invalidation on till catalog pull already lives in `cbpos/infrastructure/sync_client.py:1133`.
4. Show a clear translated warning badge/hint on `Cheque` and `Credit` cards in `Settings → Payments` (`PaymentMethodsView`) when their corresponding feature toggle is OFF in `Settings → Features`.

**D57 — 2026-12-19 — #1082 — Emerald green primary button tokens with white text/icons, `SideMenu` Help removal, and button icon spacing (Option A, amending D20; refined after EGM audit 2026-12-24).**
1. Remove the duplicate `Help & About` tile (`btn_help`), `_on_help`, and `help_clicked` signal from `SideMenu` and disconnect `main_window.py:116` (superseded by `#1056` top-header `Help & About` buttons and `Shift+F1`; retain `side_menu.help_about` i18n key used by the header buttons).
2. Add dedicated primary-green button tokens in both `"Dark"` and `"Light"` `THEME_TOKENS`: `PRIMARY_BTN = "#198754"` (WCAG AA `4.53:1` vs `#FFFFFF`), `PRIMARY_BTN_HOVER = "#157347"` (`5.87:1` vs `#FFFFFF`), and `ON_PRIMARY = "#FFFFFF"`. **Explicitly ban `#16A34A`** (`3.30:1` vs `#FFFFFF`, fails WCAG AA). Keep neon `#39FF14` (`SUCCESS`) for positive money, totals, and status figures on dark surfaces, and keep `ON_ACCENT` on cyan `{{ACCENT}}` buttons (`#ManagementHeaderPosBtn`, `#SettingsHeaderPosBtn`, `#PayablePayBtn`, `class="accent"`).
3. Migrate all 7 green button QSS selectors in both `dark.qss` and `light.qss`: `QPushButton[class="primary"]`, `#BtnSave`, `#PayBtn`, `#BtnPay`, `#BtnFinishSale:enabled`, `#BtnApplyDiscount`, and `#CreditPayBtn`. Update all Python primary green button icon callers (`about_dialog.py`, `user_view.py`, `action_panel.py`, `stock_control_view.py`, `warranty_claims_board_view.py`, `credit_book_view.py`) to `tokens["ON_PRIMARY"]` and fix `warranty_policies_view.py` secondary button icons for Light theme visibility. Enforce `(PRIMARY_BTN, ON_PRIMARY)` and `(PRIMARY_BTN_HOVER, ON_PRIMARY)` `>= 4.5:1` contrast in `tests/guardrails/test_colour_tokens.py`.
4. Provide a HiDPI-safe `Icons.apply_button_icon(btn, name, color, size=18, gap=6)` helper (setting both icon and padded `QSize(size + gap, size)` so Qt does not squash the gap back into `size×size`).

**D58 — 2026-12-19 — #1086 — Roll out `PageHeader` (and `DetailHeader`) across standard `ManagementView` screens and views (Option A, refined after EGM audit 2026-12-24).**
Add `PageHeader` (icon + bold title + 1-line description, with `AlignTop` icon alignment and primary actions folded into `actions=[...]` to avoid stacked toolbar rows) across standard list and tabbed `ManagementView` destinations (`Purchasing → Suppliers`, `Purchasing → Goods Received` list page 0, `Inventory`, `Customers` list + `DetailHeader` on Customer Ledger, `Documents`, `Users → Users` & `Activity Log`, `Promotions`, `Stock Control → Reorder / Stock Count / Adjustments`, `WarrantyPoliciesView`, and modal `WarrantyClaimsBoardView`). Keep `ReportViewer` and `PriceListView` full-height splitters untouched, and keep `Dashboard`'s overview bar so 1366×768 vertical table density is maintained. On `CreditBookView` Page 1, keep only the primary action (`Receive Payment`) inside `DetailHeader.nav_row` (avoiding 5-button horizontal overflow at 1366×768 in SI/TA) and preserve `#CreditAdjustBtn` / `#CreditEditBtn` objectNames.

## 2026-12-25 — Post-U2.6 Audits (Import/Export, Backup & Feature Parity)

**D59 — 2026-12-25 — #1096 — Consolidate backup settings onto `Settings → Data Safety → Backup`.**
Remove the split backup configuration controls from `Settings → System → Backup` (which caused stale display and silent `backup_dir` clobbering on Save All) and replace that section with a concise status summary + button that navigates directly to **Settings → Data Safety → Backup**. All backup configuration (`auto_backup_on_close`, `backup_retention_count`, `backup_dir` with default reset, shop backup password, backup list, Verify/Restore/Delete/Clean/Open Folder) lives in one canonical home on `Data Safety → Backup`.

**D60 — 2026-12-25 — #1095 — Feature-aware Excel (`.xlsx`) + UTF-8 BOM CSV (`.csv`) product import/templates with Skip vs Update-details mode.**
Offer **Excel Template (`.xlsx`, default recommended)** alongside **CSV Template (`.csv`, UTF-8 BOM `utf-8-sig`)** for Windows Excel compatibility with Sinhala/Tamil scripts. Templates include core product fields plus optional columns matching enabled `Features` (with live DB dropdowns and `@` Text barcode formatting in `.xlsx`). Import supports both `.xlsx` and `.csv`, fails closed on `Permissions.INVENTORY_EDIT` with manager-override `acting_user_id` pass-through and `AuditLog`, provides **Skip existing** (default) vs **Update details** (preserving `stock_qty` and `cost`), and displays a dedicated Step 3 Results screen with downloadable failed-rows CSV.

## 2026-12-25 — POS Sales Screen Audit Decisions

**D61 — 2026-12-25 — #1100 — Instant Scan mode (`instant_barcode_scan`, default `True`).**
Add a `Settings → System` toggle `instant_barcode_scan` defaulting to `True` so exact barcode scans immediately add `qty=1` without opening `QuantityDialog` on every item (keeping `qty*barcode` syntax and `F4` Qty to adjust).

**D62 — 2026-12-25 — #1100 — Credit limit Manager PIN override.**
Keep a customer's credit limit as a hard stop by default at checkout, with an optional Manager PIN override that is recorded in `AuditLog` when a supervisor authorizes exceeding the limit.

## 2026-12-25 — Reports EGM Polish & Catalog Decisions

**D63 — 2026-12-25 — Reports KPI coverage, fail-closed feature gating, and Sales catalog rebalance.**
1. **KPI summary cards:** Display full-width responsive `InfoCard` KPI strips (semantic theme tokens, `ROUND_HALF_UP` via `round_money()`) on all reports except `TaxFilingSummaryReport` (already a vertical key-value filing sheet where cards duplicate rows and risk confusing Output vs. Net VAT). Suppress `#ReportTotalsView` on 1-row tables to eliminate triple repetition, and never sum mixed-sign Voids/Refunds (`VoidRefundReport` sets `"total_columns": []`).
2. **Fail-closed feature gating:** Add `required_feature: str | None = None` on `BaseReport`. Gate the 5 Warranty reports on `Features.WARRANTY` (via `WarrantyService.is_enabled()`) and the 2 Credit reports on `Features.CREDIT_BOOK` (via `feature_visible()`), enforced in both `ReportService.available_reports()` and `ReportService.run()` and refreshed in `ReportViewer.showEvent()`.
3. **Sales catalog rebalance:** Add `SalesByProductReport` (`sales_by_product`) and `DiscountsOverridesReport` (`discounts_overrides`) under `CATEGORY_SALES` using pure `Decimal` math, void exclusion, and full EN/SI/TA i18n.


## 2026-12-25 — Unified Report PDF, Excel, Print & Email Decisions

**D64 — 2026-12-25 — Corporate Navy house style, two-batch PDF rollout, and zero-dep Print architecture.**
1. **House style (Style 2 — Corporate Navy):** Standardize exported report PDFs, Excel workbooks, and printed HTML on deep navy headers (`#0F2942` fill, crisp `#FFFFFF` text), `#001F3F` top accent bar and title rules, `#F1F5F9` KPI summary band with `#CBD5E1` dividers, `#F8FAFC` zebra rows, and `#E2E8F0` totals bar with `1.5pt` top + `2pt` bottom `#0F2942` rules.
2. **Two-batch PDF rollout:** Batch 1 introduces `cbpos/core/reports/export_context.py` (`ReportExportContext`) and `cbpos/infrastructure/pdf_chrome.py`, unifying all 23 Reports across PDF, Excel (`xlsxwriter`, atomic write, `=SUBTOTAL(9,...)` totals, formula-injection safe), Print, and `EmailReportDialog(FormDialog)`. Batch 2 (follow-up PR) adopts `pdf_chrome.py` in PO, Commercial Invoice, and Warranty PDFs while keeping IRD-regulated `TaxInvoicePDFBuilder` isolated.
3. **Zero-new-dependency Print path:** Upgrade `report_print_html()` + `ReportPrintWorker` to consume the shared `ReportExportContext`, Corporate Navy house style, bundled Noto fonts, A4 auto-orientation, and `Page X of Y` footer while preserving the `#731` Windows `main_thread_final` fallback.
