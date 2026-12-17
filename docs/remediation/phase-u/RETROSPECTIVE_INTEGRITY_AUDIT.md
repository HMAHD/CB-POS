# Phase U.0 — Retrospective Integrity Audit

> **Status:** complete against final Phase 10B `main` SHA `e6bb35c786fdfa89269031c6804b4a40b1843229` (final product merge `d6879a42969a9aba0469819f6d3d08da266c25c7`, PR `#1039`; hardware timeout fix `ad021bca4a13fddf8a3cfe27c38440f6833b9632`, PR `#1048`; provisional baseline `69fd64a` included and delta-verified).
> **Post-merge CI:** `CI` [`50094102042`](https://github.com/HMAHD/CB-POS/actions/runs/50094102042) (`Code Quality & Linting`, `PostgreSQL Tests`, `Unit Tests` — all `success`) and `Documentation` [`50094102298`](https://github.com/HMAHD/CB-POS/actions/runs/50094102298) (`success`); final product merge `CI` [`50091380060`](https://github.com/HMAHD/CB-POS/actions/runs/50091380060) (`success`).
> **Contract:** `docs/remediation/PHASE_U_DISCOVERY_BRIEF.md` (lines 58–66). Every scoped boundary states its reviewed seam/callers, invariant, concrete evidence, single disposition, and unverified environment limits.

## Summary counts and R1 blocker state

| Category | Audited count | Resolved / fixed in branch PR | Merged on `main` (`e6bb35c`) | Surviving open (tracked) | Unverified human/env gates |
|---|---:|---:|---:|---:|---|
| Core boundaries audited | 11 | 1 (`U0-SHELL-002` in PR `#1049`) | 1 (`U0-SETTINGS-001` in PR `#1048`) | Existing Phase U / audit items below | Windows/DPI, live PostgreSQL, thermal/A4 printers, barcode scanners, cash drawers, scales, accountant/i18n review |
| R1 (release/data-integrity blocker) | 1 | 1 (`U0-SHELL-002` fixed in CI-green PR `#1049`) | 0 | **0 unresolved once PR `#1049` merges** | PR `#1049` (`fix/phase-u-demo-seed-reset`, `77257f3`) awaits owner merge approval |
| R2 (important correctness/recovery/responsiveness) | 10 | 0 | 1 (`U0-SETTINGS-001`, `#1043` stays `ready-for-human`) | 9 tracked in `ISSUES_SUMMARY.md` | Physical device overlap unverified on real hardware |
| R3 (evidence gap / maintainability / defense-in-depth) | 4 UI + boundary notes | 0 | 0 | 4 UI R3s + bounded service hardening notes (`#969`, `#975`, legacy permission guards) | See boundary sections 1, 3, 4, 7 |

No surviving unaddressed **R1** remains in the audited scope. No product-code repairs were placed inside documentation PR `#1042`; the `U0-SHELL-002` fix lives on its own branch `fix/phase-u-demo-seed-reset` (`77257f3`, PR `#1049`).

---

## Boundary audit

### 1. Money and `Decimal` arithmetic

- **Reviewed scope & PR/SHA:** `e6bb35c` (`d6879a4`, `#937` `69fd64a`, ADR 0002 loyalty redemption-as-discount, D4 rounding).
- **Invariant:** Monetary quantities use string-constructed `Decimal` values rounded via `round_money` (`ROUND_HALF_UP` to 2 decimal places) and `round_qty` (3 decimal places); no `float` arithmetic in checkout, tax, purchase, refund, or ledger persistence. Loyalty point redemptions reduce the taxable/payable bill as a discount rather than a split tender (ADR 0002).
- **Inspected seams & callers:**
  - `cbpos/core/utils/money.py:12-22` (`round_money`, `round_qty`, `round_quantity`)
  - `cbpos/core/services/loyalty_service.py:25-100` (`calculate_points_earned`, `calculate_redeem_value`, `can_redeem_points`)
  - `cbpos/core/services/transaction_service.py` (checkout lines, discounts, tenders)
  - `cbpos/core/reports/definitions/financial_reports.py:74-139`, `231-345`, `504-539` (gross margin / VAT / SSCL summary)
- **Focused evidence:** `tests/domain/test_money_invariants.py` and `tests/domain/test_report_reconciliation.py` pass at `e6bb35c`.
- **Surviving finding / gap (R3):** Some report definitions/exporters outside the core transactional path still coerce numeric display cells or config defaults with `float` (flagged in `ISSUE_RECONCILIATION.md` under Group G / `#975`). Because reporting is read-only and transactional ledger storage stays `Decimal`, this is **R3**, not R1/R2.
- **Disposition:** **Verified (track report float cleanup in replacement `#975`).**

### 2. VAT and SSCL tax calculation

- **Reviewed scope & PR/SHA:** `e6bb35c` (`#810`, `#797`, `#812`, `#831`, `#914`, D24, D25).
- **Invariant:** VAT is extracted from MRP (`taxable_mrp * r / (1 + r)`) only when `vat_registered` is active and line `vat_exempt` is false. Under D25, `sscl_exempt` is evaluated independently of `vat_exempt`: VAT-registered non-exempt lines use the VAT-exclusive base `amount / (1 + r)`, while VAT-exempt or non-VAT-registered SSCL-liable lines use full `amount`, multiplied by `turnover_rate * sscl_rate`. Net revenue equals `total_mrp_rounded - vat_amount - sscl_amount`. Refunds issue proportional negative tax snapshots and statutory Tax Credit Notes when the original sale had a VAT Tax Invoice (VAT Act No. 14 of 2002 s.25).
- **Inspected seams & callers:**
  - `cbpos/core/services/tax_service.py:141-232` (`calculate_taxes`, `distribute_bill_discount`)
  - `cbpos/core/services/tax_invoice_service.py:119-160`, `280-590` (`validate_eligibility`, `_create_tax_invoice_in_session`, `create_credit_note_in_session`)
  - `cbpos/core/reports/definitions/financial_reports.py:504-539`
- **Focused evidence:** `tests/domain/test_money_invariants.py`, `tests/domain/test_tax_invoice_service.py`, `tests/domain/test_tax_credit_note.py` pass at `e6bb35c`.
- **Environment limits:** Formal Sri Lankan Inland Revenue accountant confirmation of D25 / SSCL legal filings and physical A4/thermal tax-invoice/credit-note output remain human gates.
- **Disposition:** **Verified in domain code and tests (accountant sign-off and physical printing remain open human gates).**

### 3. Stock movements, AVCO, purchase-unit conversion (`#937`), and batch/expiry (`#926`)

- **Reviewed scope & PR/SHA:** `69fd64a` (`#937` PR `#1037`), `d6879a4` (`#926` PR `#1039` including connected-code audit fixes in `3ee0b82`).
- **Invariant:** Every stock change writes a `StockMovement` atomically with the stock update (`cbpos/core/services/stock_service.py:153-178`). Batch-tracked products require a valid `batch_id` belonging to `product_id`, acquire row locks in ascending `Product` -> `ProductBatch` hierarchy (`TransactionService._check_stock`, `PurchaseService.receive_goods:353-365`, `StockService._execute_movement:125`), deduct FEFO unless the user overrides expired batches via manager override (`BatchService.allocate_fefo_stock`), and compute moving-average cost (`AVCO`).
- **Retrospective audit of `#937` (`69fd64a`, no prior Claude final review before merge):**
  - `PurchaseService._validate_and_normalize_line()` (`cbpos/core/services/purchase_service.py:107-246`) snapshots `expected_base_unit_id`, `purchase_unit_id`, `purchase_factor`, and `expected_unit_conversion_on` from the UI request, raising `stale_conversion_configuration` if settings or product units changed mid-entry.
  - Under conversion (`use_conversion = is_unit_conv_on and has_product_conversion`), `base_qty = round_quantity(purchase_qty * purchase_factor_val)`, `base_unit_cost = round_money(purchase_unit_cost / purchase_factor_val)`, and `supplier_line_total = round_money(purchase_qty * purchase_unit_cost)`.
  - AVCO (`purchase_service.py:402-422`) uses `new_cost = vline.base_unit_cost` when `old_qty <= 0`, otherwise `round_money((old_qty * old_cost + vline.base_qty * vline.base_unit_cost) / (old_qty + vline.base_qty))`.
  - Bounded arithmetic check: when `purchase_unit_cost` is not evenly divisible by `purchase_factor_val`, `base_unit_cost` is rounded to 2 decimal places (`<= Rs. 0.005/base unit`), while `Purchase.total_cost` and the supplier payable ledger strictly use exact `supplier_line_total = round_money(purchase_qty * purchase_unit_cost)` rather than multiplying the rounded unit cost back out. Supplier payable books remain exact (`R3` verified-by-design).
- **PR `#1039` (`#926`, `d6879a4`) connected-code verification:** Before merge, verified and covered: `ExpiredBatchError` scalar field capture + FEFO `allow_expired` across normal checkout & Quick Pay; batch tracking across `WarrantyClaimService` replacement/refund/RMA; `batch_id`/`batch_mrp` preservation across `CartService.set_customer()`, Hold/Recall, and Autosave; `get_active_differing_mrps` null-MRP fallback; `SyncApplyService` positive-return batch reactivation + negative-only overdraft conflict logging + split-line idempotency; ascending `Product.id` lock ordering; and `ExpiringBatchesDialog` hiding unavailable supplier returns under D54.
- **Focused evidence:** `tests/domain/test_stock_invariants.py`, `test_purchase_unit_conversion.py`, `test_batch_expiry_service.py`, `test_sale_batch_integration.py`, `tests/integration/test_batch_concurrency.py`, `tests/ui/test_batch_ui.py` pass against `e6bb35c` (`PostgreSQL` CI also green on `d6879a4` & `e6bb35c`).
- **Disposition:** **Verified.**

### 4. Purchasing, GRNs, and supplier payables

- **Reviewed scope & PR/SHA:** `e6bb35c` (Phase 4.3 `PurchaseService.receive_goods`, ADR 0001 ledger-only balances).
- **Invariant:** `PurchaseService.receive_goods(GrnRequest)` (`cbpos/core/services/purchase_service.py:249-459`) validates lines, allocates document numbers in-session, inserts `Purchase` and `PurchaseItem` rows, creates/updates `ProductBatch` rows, writes `StockMovement`, updates AVCO, updates `Supplier` payable & `SupplierLedgerEntry`, updates linked `PurchaseOrder` status (`RECEIVED`/`PARTIALLY_RECEIVED`), and logs an `AuditLog` in a single atomic transaction. `SupplierPayableService` (`cbpos/core/services/supplier_payable_service.py:23-385`) enforces ledger parity (ADR 0001).
- **Surviving open items traced:**
  - `U0-PURCHASE-001` (**R2**): `PurchaseView` calls `PurchaseService.receive_goods()` and tab/search queries synchronously on the Qt UI thread (`issues/purchasing_issues.md`). Data atomicity is intact; responsiveness/recovery is tracked in Phase U.
  - `#969` (Phase U UM-3): Confirmed `SupplierPayableService.record_payment()` (`cbpos/core/services/supplier_payable_service.py:23-70`, especially lines 57–58) currently rejects `amount > supplier.current_payable` (`ValueError`) and omits a caller-supplied `payment_date`. Preserves existing `#969` service/schema API work.
- **Disposition:** **Verified data atomicity; `U0-PURCHASE-001` and `#969` API gaps remain tracked in Phase U.**

### 5. Sales, voids, refunds, and power-cut autosave

- **Reviewed scope & PR/SHA:** `e6bb35c` (`#914`, `#931`, `#932`, `#926`).
- **Invariant:**
  - `TransactionService.process_sale()` (`cbpos/core/services/transaction_service.py:77`) executes atomically inside one DB session with row locks, composite/batch stock deductions, credit ledger updates (ADR 0001), loyalty earn/redeem ledger writes (ADR 0002), sequential numbering, and CAS autosave invalidation.
  - `TransactionService.void_sale()` (`transaction_service.py:975-1067`) locks the sale (`with_for_update=True`), rejects already-voided sales, rejects refund documents (`#848`), rejects sales with existing refunds (`#847`/`#914`), rejects sales with issued Tax Invoices (VAT Act s.25), restores stock with original `item.batch_id`, reverses customer credit (`#715`), reverses earned/redeemed loyalty points (`#747`/`#755`), voids active warranties (`#822`), and records an `AuditLog`.
  - `RefundService.refund()` (`cbpos/core/services/refund_service.py:560-850`) enforces permission checks at service entry (`SALES_REFUND`, `SALES_REFUND_OVERRIDE_TENDER`), locks the original `Sale` (`with_for_update=True`), validates `refunded_qty` limits (`#914`), allocates tender refunds, reverses stock/batch/credit/loyalty/warranty, and creates statutory Tax Credit Notes when applicable.
- **Surviving open UI findings:** `U0-SALES-001` (**R2**, sync sale commit & Quick Pay on UI thread) and `U0-SALES-002` (**R2**, Delete-to-Void blocked by focused search line edit).
- **Disposition:** **Verified domain integrity; `U0-SALES-001` and `U0-SALES-002` remain tracked in Phase U.**

### 6. Warranty lifecycle (`#820`, `#821`–`#830`, `#926`)

- **Reviewed scope & PR/SHA:** `e6bb35c` (`d6879a4` `#926` RMA/batch alignment).
- **Invariant:** Every claim state transition, replacement from stock, claim refund, supplier RMA dispatch/receive/outcome, rejection, void, and customer collection runs through `WarrantyClaimService` (`cbpos/core/services/warranty_claim_service.py:156-1259`) with `_require_permission`, optimistic/locked row state, `WarrantyClaimEvent` history, stock/batch FEFO deduction (`replace_from_stock` lines 509-575, `refund_claim`), and audit logging. Voiding a sale voids linked active warranties inside the same transaction (`WarrantyService.void_sale_warranties_in_session` at line 559).
- **Focused evidence:** `tests/domain/test_warranty_claim_service.py`, `tests/domain/test_warranty_claim_resolution_rma.py`, `tests/domain/test_warranty_extended_plans.py`, `tests/domain/test_warranty_reports_reminders.py` pass against `e6bb35c`.
- **Disposition:** **Verified.**

### 7. Permissions and audit logs

- **Reviewed scope & PR/SHA:** `e6bb35c`.
- **Invariant:** Navigation visibility (`PermissionService.management_tabs()` / `settings_pages()`, `cbpos/core/services/permission_service.py:89-122`) is separate from mutation authorization. Critical operations require active or manager-overridden permission and write structured `AuditLog` entries (`cbpos/core/services/logging_service.py:85-158`).
- **Inspected seams & callers:**
  - Services enforcing `PermissionService.user_has_permission` (or `_require_permission`) inside the service boundary: `CategoryService`, `ImportService`, `InventoryService` (set cost, stock adjust), `MaintenanceService`, `PriceBoardService`, `ProformaService`, `PurchaseService.receive_goods`, `ReceiptReprintService`, `ReportService`, `StockCountService`, `SupplierService`, `UnitService`, `WarrantyService`, `WarrantyClaimService`, and `RefundService.refund`.
  - **Defense-in-depth observation (R3):** Legacy mutations `TransactionService.void_sale()` (called only by `DocumentBrowserView.void_document()` at `cbpos/ui/views/document_view.py:1059` after `check_permission_with_override(Permissions.DOCUMENTS_VOID, self)`), `CustomerCreditService.record_payment`/`record_adjustment` (`cbpos/core/services/customer_credit_service.py:27`, `367`), and `SupplierPayableService.record_payment`/`record_adjustment` (`cbpos/core/services/supplier_payable_service.py:23`, `171`) rely on UI caller/override checks and document `"Security: Caller must ensure user has permission"` rather than asserting permission inside the service method itself. Because every production caller checks permissions/override before invoking them (`UI_SURFACE_INVENTORY.md` caller trace), this is **no R1**, but an **R3** hardening item to close whenever those service methods are touched (e.g., `#969` for `SupplierPayableService`).
- **Focused evidence:** `tests/domain/test_audit_trail_coverage.py` passes (`e6bb35c`), `LoggingService.log_action` argument order bug in expired-batch override was fixed in PR `#1039` (`3ee0b82` -> `d6879a4`).
- **Disposition:** **No R1; add defense-in-depth service guards when modifying legacy payment/void services (`R3`, paired with `#969`).**

### 8. Migrations and first-run setup (including R1 `U0-SHELL-002`)

- **Reviewed scope & PR/SHA:** `e6bb35c` (`66` migration files under `alembic/versions/`, `cbpos/core/database.py`, `cbpos/core/services/database_setup_service.py`, `scripts/seed.py`).
- **Invariant:** Every schema change has a reversible SQLite/PostgreSQL Alembic migration (`a2b3c4d5e6f7` for `#937`; `b3c4d5e6f7a8` for `#926`). `DatabaseSetupService.check_setup_state()` (`cbpos/core/services/database_setup_service.py:75-100`) fails closed with `DatabaseUnavailableError` on unreachable or ambiguous states. SQLite engines enable `PRAGMA journal_mode=WAL`, `busy_timeout=30000`, and `PRAGMA foreign_keys=ON` (`cbpos/core/database.py:68-76`).
- **R1 Blocker Found & Repaired (`U0-SHELL-002`):**
  - **Defect on `e6bb35c`:** (1) `DatabaseSetupService.create_demo_database()` calls `scripts/seed.py:seed_data()`, which added grocery preset `FeatureFlag` objects and then called `session.get(FeatureFlag, flag_name)` before flushing, causing `UNIQUE constraint failed: feature_flags.name` on a fresh demo DB; (2) repeating `seed_data()` on a populated demo DB ran `Base.metadata.drop_all()` while SQLite `PRAGMA foreign_keys=ON` was active on the pooled connection, failing with `FOREIGN KEY constraint failed` while dropping `warranties` and leaving partial schema state.
  - **Repair branch:** Fixed in isolated branch `fix/phase-u-demo-seed-reset` (`77257f3`, **PR `#1049`**, separate from documentation PR `#1042`): merges `FeatureFlag` objects in a dict by name prior to `session.add` and wraps SQLite `drop_all`/`create_all` in connection-scoped `_reset_schema` disabling/restoring `PRAGMA foreign_keys` outside transactions.
  - **Regression evidence:** Failing-first tests `test_u0_shell_002_create_demo_database_fresh_succeeds` and `test_u0_shell_002_seed_data_repeat_reset_succeeds` added to `tests/domain/test_database_setup_service.py` (`9 passed` locally; `1403 passed` in `domain or guardrails`; **PR `#1049` CI green** across `Code Quality & Linting`, `PostgreSQL Tests`, and `Unit Tests`, awaiting owner merge approval).
- **Focused evidence:** `tests/domain/test_startup_migrations.py`, `tests/domain/test_database_setup_service.py`, `tests/domain/test_unit_conversion_migration.py`, `tests/domain/test_batch_schema.py` pass.
- **Disposition:** **R1 `U0-SHELL-002` fixed in CI-green PR `#1049` (pending owner merge approval).**

### 9. LAN sync and PostgreSQL

- **Reviewed scope & PR/SHA:** `e6bb35c` (`SYNC_PROTOCOL_VERSION = "1.7"`, `cbpos/core/services/sync_protocol.py:25`, `cbpos/core/services/sync_apply_service.py:220-826`, `cbpos/core/database.py:48-65`).
- **Invariant:** Terminal sync payloads are version-checked (`1.7` supporting `ProductBatch` and `batch_id` references), map cross-terminal entities safely, preserve idempotency across retries, log overdraft conflicts only on negative sync deductions, and maintain foreign-key/ledger coherence across terminals. Network PostgreSQL uses `QueuePool` (`pool_size=10`, `max_overflow=20`, `pool_pre_ping=True`) and configurable `statement_timeout`.
- **Surviving open finding:** `U0-SETTINGS-002` (**R2**): `NetworkPage` executes PostgreSQL connection test, schema inspect/create/upgrade, SQLite→PostgreSQL copy, and bcrypt PIN checks synchronously on the Qt UI thread (`issues/settings_issues.md`).
- **Environment limits:** CI `PostgreSQL Tests` passes against ephemeral test containers (`50094102042` & PR `#1049`), but live multi-terminal LAN deployment, real Windows LAN latency, and concurrent shop terminals remain unverified.
- **Disposition:** **Verified in automated SQLite/PostgreSQL CI; `U0-SETTINGS-002` tracked in Phase U; multi-machine runtime unverified.**

### 10. Printing, receipts, and hardware diagnostics

- **Reviewed scope & PR/SHA:** `e6bb35c` (`d6879a4` `#926`, `ad021bc` PR `#1048`).
- **Invariant:** Receipt and statutory PDF/thermal builders (`SalesReceiptBuilder`, `RefundReceiptBuilder`, `InvoiceService`, `TaxInvoiceService`, `WarrantyCardBuilder`, `WarrantyClaimReceiptBuilder`) read detached/eager-loaded snapshot data (`joinedload(Sale.items).joinedload(SaleItem.batch)` added in `3ee0b82`/`d6879a4`), never construct or mutate print output from stale ORM proxies off-thread, and format shaped Noto fonts cleanly. Printer/drawer tests delegate through `PrinterTestWorker`/`DrawerTestWorker` -> `HardwareTestService`.
- **Repaired finding (`U0-SETTINGS-001`):** PR `#1048` (`ad021bc`) resolved Admin Tools overlapping printer/drawer worker launches after the 15-second presentation timeout; `#1043` stays `OPEN` with `ready-for-human` pending real hardware verification.
- **Surviving finding:** `U0-SETTINGS-003` (**R2**): Sinhala and Tamil receipt-preview rows overlap vertically in `ReceiptPreviewWidget` (`issues/settings_issues.md`).
- **Environment limits:** Physical 58 mm / 80 mm thermal printers, A4/PDF printers on Windows, cash drawers, barcode scanners, and weighing scales remain unverified (`PROGRESS.md` **Verify on Windows** ledger + `#1043`).
- **Disposition:** **Software paths verified; `U0-SETTINGS-001` merged (`#1043` hardware check pending); `U0-SETTINGS-003` tracked in Phase U.**

### 11. Backups, restore, and recovery

- **Reviewed scope & PR/SHA:** `e6bb35c` (`cbpos/core/services/backup_service.py:69-738`, `#932` autosave).
- **Invariant:** In standalone SQLite mode, `BackupService` requires an explicit encryption password, writes AES-encrypted zip archives containing DB + product images, verifies archive integrity before destructive replacement, snapshots the existing DB prior to restore so failed restores roll back cleanly (`restore_backup` lines 234-381), and fails closed (`BackupError("network_mode", ...)`) in network PostgreSQL mode where external DB backups are admin-managed. `CartAutosaveService` uses monotonic generation numbers with CAS invalidation for power-cut recovery (`#932`).
- **Focused evidence:** `tests/domain/test_backup_password_storage.py`, `tests/domain/test_backup_shop_password.py`, `tests/domain/test_cart_autosave_concurrency.py` pass at `e6bb35c`.
- **Environment limits:** Windows filesystem permissions/antivirus lock contention during DB file replacement and external PostgreSQL `pg_dump` workflows remain unverified in this macOS offscreen pass.
- **Disposition:** **Verified in standalone SQLite; Windows filesystem/PostgreSQL external restore remain unverified.**

---

## Mandatory verification & remaining human gates

- **Required merge before Phase U product-code implementation:** PR `#1049` (`fix/phase-u-demo-seed-reset`, `77257f3`, CI green) resolves R1 `U0-SHELL-002` and must be merged onto `main` before broad Phase U work starts.
- **Unverified environments (never claimed as passed from CI):**
  1. Windows 10/11 installed/frozen builds and DPI display scaling (`100%` / `125%` / `150%`);
  2. Live multi-machine PostgreSQL and LAN sync deployment;
  3. Physical 58 mm / 80 mm ESC/POS thermal printers, A4/Microsoft Print to PDF, cash drawers (`#1043`, `#911`, `#731`, `#878`, `#877`, `#819`, `#824`), USB HID barcode scanners, and weighing scales;
  4. Native Sinhala and Tamil merchant review (`PROGRESS.md` i18n review table) and formal Sri Lankan VAT/SSCL accountant sign-off.

