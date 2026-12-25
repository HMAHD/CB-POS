# Remediation Progress

Live tracker for RELEASE_PLAN.md. **Update after every issue** (§0.4 step 8) and at every merge (§0.10).

Statuses: `todo` · `in-progress` · `blocked (Q#)` · `pr-open` · `done` (merged **and** verified closed on GitHub) · `wont-fix (D#)`.

**Spec status:** start a phase only when its spec file exists and is listed as written below. If it's missing, tell the human it isn't written yet. Don't improvise a spec.

| Phase | Spec |
|---|---|
| 1 | written |
| 2 | written |
| 3A | written |
| 3B | written |
| 4 | written |
| 5 | written |
| 6 | written |
| 7 | written |
| 8 | written |
| 9 | written |
| 10A | done |
| 10B | written |
| 10C | written |
| U | done |
| U2 | written |

## Current position

- Phase: U2 (Post-Phase-U Stabilization & UI/UX Polish) · Batch: U2.6 (`#1093`) in progress · `main`: `6c60973c` · Last session: 2026-12-25

## Issues

### Phase 1 — [spec](phases/phase-01-safety-auth-recovery.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #948 | CI runs no tests or lint: every job in ci.yml is commented out | high | 1.0 | done | #977 | 972c7a4 · restored CI workflow and quarantined 11 baseline failures under D21 |
| #833 | "Is setup needed?" answers yes on any DB error, so "Load Demo Data" can wipe … | critical | 1.1 | done | #978 | 65e7356 · fail closed on DB errors and guard demo data against wiping live DB |
| #791 | First-run setup wizard never appears; admin PIN from wizard is never applied … | critical | 1.1 | done | #978 | f2b43a8 · restore first-run setup wizard and apply admin PIN |
| #835 | A manager override permanently logs the manager in, so the cashier keeps all … | critical | 1.2 | done | #979 | 5f7613c · split login and authenticate_pin, preserve cashier session |
| #857 | Duplicate PINs are accepted, so a user can log in as a different, higher-priv… | high | 1.2 | done | #979 | 77586b4 · enforce unique active PINs and require new PIN on reactivation |
| #856 | The login screen has no brute-force lockout; lockout code exists only in an u… | high | 1.2 | done | #979 | a150ed7 · terminal-scoped lockout in login_throttle with countdown UI and dialog alerts |
| #859 | The last active Admin can be deactivated or demoted, locking everyone out of … | high | 1.2 | done | #979 | c0c8da2 · guard against deactivating or demoting last active admin in UserService and UserDialog |
| #860 | Logout and session timeout do not log the user out of AuthService, do not clo… | high | 1.2 | done | #979 | c6cd353, 92b18b5 · close modal dialogs, auto-hold cart, and end AuthService session with audit on logout/timeout |
| #837 | A database without an `alembic_version` table is stamped at head and its migr… | high | 1.3 | done | #980 | 0772c71 · SchemaMigrationService fingerprinting for legacy unstamped databases |
| #838 | A corrupt or empty settings.json silently becomes defaults and the next save … | high | 1.3 | done | #980 | 884bace · quarantine corrupted settings to settings.json.corrupt-<timestamp> and atomic write |
| #875 | Restoring on a replacement PC turns the encrypted SMTP password, sync secret … | medium | 1.3 | done | #980 | 775b3a7 · clear undecryptable ciphertext secrets and prompt for re-entry |
| #874 | A backup from a newer app version is accepted, and the app then refuses to st… | medium | 1.3 | done | #980 | 85f389f · reject backups from newer schema versions with newer_version |
| #839 | Backup, restore and maintenance work on the local SQLite file in network (Pos… | high | 1.3 | done | #980 | 55bedfe · disable local backup and maintenance in network mode with informative card |
| #873 | After a restore the app keeps running with stale in-memory settings that over… | medium | 1.3 | done | #980 | de0ab2d, 3cefa15 · reload settings, freeze writes, migrate restored DB, force restart, prevent test process leaks |

### Phase 2 — [spec](phases/phase-02-network-multi-terminal.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #799 | PostgreSQL Network mode has no schema-upgrade path after an app update | high | 2.1 | done | #981 | b408f6f · ShopMeta table, advisory lock 727001, guided stepper, startup gate |
| #904 | In network mode, `Database.get_session()` retries by yielding twice, so a dro… | medium | 2.1 | done | #981 | f5d1588 · yield session once and map connection lost errors |
| #800 | LAN Sync: no TLS certificate verification, so the shared secret is exposed to… | high | 2.2 | done | #984 | 57a79ce · TLS certificate pinning, zero-token fetch, pairing dialog, fingerprint verification |
| #866 | A till reinstalled, restored from a backup or re-created under the same termi… | high | 2.3 | done | #985 | f185f3e, 4319eb8 · local identity UUID, sync_terminals, protocol 1.1, restore idempotency |
| #867 | Terminal IDs are not unique: the default `TERM-01` on a till makes it overwri… | high | 2.3 | done | #985 | dbea579 · alphanumeric terminal ID receipt prefixes (TERM01, TILL01), ID validation and release |
| #868 | Any promotion with a daily time window breaks catalog sync for every till | high | 2.3 | done | #985 | 553a194 · support time serialization in sync protocol for daily promotion windows |
| #869 | Catalog rows created on a till get ids that clash with Main PC ids, poisoning… | high | 2.3 | done | #985 | 984aab9, 4319eb8 · require_catalog_writable guard on 34 service methods, ReadOnlyBanner UI |
| #836 | Product edits on the Main PC never reach a till, because the catalog merge fa… | critical | 2.4 | done | #986 | e7b37b9 · pop version_id before merge, hold watermark on error |
| #871 | Deletions on the Main PC never reach the tills: removed promotions, price-lis… | high | 2.4 | done | #986 | e7b37b9 · sync_deletions table, reverse FK deletion order, soft-delete fallback, Admin Tools reload |
| #872 | Role permissions never sync, so revoking or granting a permission on the Main… | high | 2.4 | done | #986 | e7b37b9 · permissions before roles, permission_codes sync, roles_changed signal refreshes current user |
| #903 | Till audit logs and inventory logs never reach the Main PC | medium | 2.4 | done | #986 | e7b37b9 · synced column on inventory_logs, _FLAT_PUSH_TABLES, terminal_id filter in Activity Log UI |
| #870 | One idle TCP connection stalls the whole Main PC sync server, before any auth… | high | 2.5 | done | #987 | 6b154a8 · do_handshake_on_connect=False, per-thread handshake timeout, 16-worker throttle |
| #905 | The document sequence is found by string sort, so `{seq}` breaks at 10 and `{… | medium | 2.5 | done | #987 | 6b154a8 · numeric sequence extraction via regex scan; collision retry increments sequence |
| #906 | A push that fails on every cycle is invisible: pending count is never set, se… | medium | 2.5 | done | #987 | 6b154a8 · pending_changed signal, persistent push error state, distinct terminals count, sync details dialog with retry |
| #884 | Same cashier on two terminals: both open shifts count each other's sales | medium | 2.6 | done | #988 | 49fada0, 6e192a8 · sales.shift_id, get_shift_summary isolated by shift_id, stale banner, force-close dialog |
| #886 | Dashboard charts fail in PostgreSQL mode (SQLite-only strftime) | medium | 2.6 | done | #988 | fc72a6c, 6e192a8 · extract(month/hour) and half-open date range replacing strftime |
| #914 | Network mode has no lock or unique index, so two tills can refund or void the… | low | 2.6 | done | #988 | 8b447fd, 6e192a8 · D23: with_for_update=True on Sale in void/refund, refusing void on refunded sale |

### Phase 3A — [spec](phases/phase-03a-money-ledger-refunds.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #834 | Every cash sale with change inflates the shift's expected cash by the change … | critical | 3A.1 | done | #989 | acaac07 · `_normalise_payments`, store applied amount, tendered_amount snapshot, SalesReceiptBuilder |
| #850 | The shift's expected cash never subtracts cash handed back on refunds | high | 3A.1 | done | #991 | a36d066, ca5f632 · xfail removed; expected cash reflects cash refunds |
| #854 | F12 Quick Pay records the payment as "CASH", so those sales are left out of t… | high | 3A.1 | done | #989 | fedf9d6 · `PaymentService.get_default_cash_method()` replaces hardcoded CASH |
| #885 | Expected cash matches only a method named exactly "Cash"; ignores PaymentMeth… | medium | 3A.1 | done | #989 | c43860c · ShiftService groups by `method_kind`, counting all CASH-kind methods |
| #802 | Shift summary misses "Bank Transfer" sales (expects the name "Transfer") | medium | 3A.1 | done | #989 | c43860c · ShiftService groups by `method_kind`, unifying Transfer and Bank Transfer |
| #849 | Refunding a credit sale that was overpaid on credit wipes more debt than the … | high | 3A.2 | done | #990 | a6694ea · cap credit reversal at sale.total_amount |
| #851 | Over-tender is accepted on Credit (and other non-cash) payments; the customer… | high | 3A.2 | done | #990 | d0fec1f · clamp non-cash over-tender in dialog, reject in service |
| #852 | A Credit payment is charged to the first customer in the list, not the custom… | high | 3A.2 | done | #990 | 3ea1717 · lock to cart customer or require pick by id, propagate to SalesView |
| #887 | Two CREDIT lines on one sale raise the debt by both but write only one ledger… | medium | 3A.2 | done | #990 | 20dca8d · accumulate credit lines in `_charge_credit`, write single consolidated ledger row |
| #888 | A balance adjustment clamps the debt at 0, which wipes store credit the shop … | medium | 3A.2 | done | #990 | 52ccceb, cf2d030 · remove 0-floor on adjustments, support store credit across UI & ledger |
| #812 | Partial / item-level refunds and returns | medium | 3A.3 | done | #991 | d423766, 9f3f791, cc50ec9, 22a601a · RefundService, migration refund_lines, manager override, RefundDialog UI |
| #847 | You can void a sale that was already refunded, which returns its stock twice … | high | 3A.3 | done | #991 | 3462a50 · raise ValueError("sale_has_refund") in void_sale; points < 0 in already_reversed |
| #848 | You can void a refund (credit note), which takes the stock back out but leave… | high | 3A.3 | done | #991 | e98a0ae · raise ValueError("cannot_void_refund") on refund docs; disable Void in Document Browser |
| #915 | Refunded sales still show as "Completed" with an active Refund button; a retr… | low | 3A.3 | done | #991 | cd78fb7 · derived refund states in SaleHistory, History, DocumentBrowser; guard buttons |

### Phase 3B — [spec](phases/phase-03b-cart-checkout-controls.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #801 | Loyalty minimum-redeem setting is ignored (config key mismatch, regression of… | medium | 3B.1 | done | #992 | e043fd9, 13e3526 · LoyaltyService.min_redeem_points(), ConfigService migration |
| #804 | Recalled held bills lose line discounts, price overrides and notes | medium | 3B.1 | done | #992 | 238608c · held bill format v2, restore line overrides/discounts/notes, notice on changed price |
| #853 | A failed sale leaves the loyalty redemption on the cart, so a later walk-in s… | high | 3B.1 | done | #992 | cfd7d3f · don't mutate live cart redemption, ignore redemption if no customer |
| #892 | An unexpected error during checkout fails silently: `process_sale` returns No… | medium | 3B.1 | done | #992 | d400b8e · propagate checkout errors with logging, PaymentDialog stays open with entered payments |
| #913 | Loyalty reversal and redemption clamp points at 0 but write the unclamped led… | low | 3B.1 | done | #992 | a098dcc · remove at most current points, ledger matches actual change per ADR 0001 |
| #792 | "Email receipt" button crashes: EmailService.send_receipt does not exist | high | 3B.2 | done | #993 | b97d6dc · implement EmailService.send_receipt background worker with A4 invoice PDF and guard unconfigured SMTP |
| #793 | F8 / Ctrl+D "Open cash drawer" does nothing under default settings, and is no… | high | 3B.2 | done | #993 | f924581, 537720c · permission-gate manual open with override, audit NO_SALE_DRAWER_OPEN, support manual kick payload and classify payment methods |
| #813 | Expose bill-level discount (% or amount) in the sales screen | medium | 3B.2 | done | #993 | 9a02216, 537720c · BillDiscountDialog with Ctrl+B shortcut, persist discount on sale, display discount row on cart |
| #855 | Service products (is_service) cannot be sold under the default "no negative s… | high | 3B.2 | done | #993 | 72e899b · allow service items to sell under no negative stock setting |
| #890 | A barcode scan while any modal dialog is open (e.g. Payment) is routed to the… | medium | 3B.2 | done | #993 | 0fd40de · ignore barcode scans while modal dialog is open in ScannerFilter and SalesView |
| #891 | A FIXED line discount survives a quantity reduction and can exceed the max-di… | medium | 3B.2 | done | #993 | 5ff604b · scale fixed discounts on quantity changes and guard discount cap |
| #916 | A percentage promotion leaves an unrounded unit price, so the stored unit pri… | low | 3B.2 | done | #993 | 6849f39 · quantize final_price with round_money to reconcile stored lines |

### Phase 4 — [spec](phases/phase-04-inventory-purchasing.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #794 | Ad-hoc stock adjustment is unreachable and broken; product-editor stock edits… | high | 4.1 | done | #994 | 1d0ce36 · InventoryService.adjust_stock, StockAdjustmentDialog with make_dialog_footer, Ctrl+J and context menu in InventoryView |
| #861 | Stock take applies a stale delta, so sales or GRNs made between "Load Product… | high | 4.1 | done | #994 | bcade1e, 2c95ce8 · snapshot expected_qty on first count, enforce_non_negative=False on approve, secondary count info/tooltip |
| #862 | Saving the product editor silently overwrites current stock and cost with sta… | high | 4.1 | done | #994 | 6625cf7 · read-only stock/cost for existing products, set_cost with permission/audit, StaleProductError optimistic lock |
| #863 | Inventory screen shows and searches only the first 1,000 products | high | 4.1 | done | #994 | dfc6560 · InventoryService.list_products server-side paging & trilingual search, 300ms debounce, batch_table_update |
| #864 | Reorder → Purchase Order is unusable on any real (non-demo) database: supplie… | high | 4.2 | done | #995 | 894654f · resolve default_supplier or suppliers[0], split into POs per supplier with dialog prompt, hint unassigned items |
| #865 | CSV import maps columns by substring, so "Selling Price,Cost Price" imports t… | high | 4.2 | done | #995 | 6a10f9e · canonical alias mapping, reject duplicates, CsvImportDialog 2-step wizard with preview table |
| #900 | CSV import silently imports nothing for files outside the user's home folder … | medium | 4.2 | done | #995 | 009bd7f · support non-home file paths (USB/external), cp1252 auto-fallback, atomic batch rollback on failure |
| #901 | CSV import accepts negative prices, costs and stock | medium | 4.2 | done | #995 | afbd59a · shared ProductValidator for price/cost/stock, record OPENING stock movements on product creation |
| #895 | GRN "Date" field is ignored, so back-dated supplier invoices land in the wron… | medium | 4.3 | done | #996 | 5378a44 · pass date_received to GrnRequest, clamp date_input max to today, reject future dates |
| #899 | AVCO gives an inflated or wrong cost when a GRN arrives against negative stock | medium | 4.3 | done | #996 | 88dfc73 · Invariant 2: if old_qty <= 0 then unit_cost, else round_money weighted average |
| #902 | New GRN grid is fully editable and unvalidated (product ID, negative qty or c… | medium | 4.3 | done | #996 | a78b995 · GrnNumericDelegate for qty/cost, non-editable ID/Name/Total columns, itemChanged recalculation, remove-line action |
| #919 | Failed GRN commit leaves an orphan DRAFT purchase (and burns a GRN number) | low | 4.3 | done | #996 | c9abaef · atomic PurchaseService.receive_goods with GrnRequest, validate before service, rollback on failure |
| #920 | Supplier payable adjustment clamps the balance to 0 but writes the full amoun… | low | 4.4 | done | #997 | c59fe3a · remove 0-floor clamp on adjustments, display negative payable as supplier.credit_balance in UI |
| #921 | Categories nested under a subcategory disappear from the Category Manager | low | 4.4 | done | #997 | ca25103, 00b60da · parent combo top-level only, reject category_too_deep, migration reparents grandchildren, exit gate test |

### Phase 5 — [spec](phases/phase-05-permissions-security.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #858 | Stock Take, Price Lists and Promotions need `admin.manage_users`, so the defa… | high | 5.1 | done | #998 | 8e4ed10 · Tab permissions (stock_take.view, pricing.manage, promotions.manage), migration, prevent non-admin privilege escalation |
| #880 | reports.view_sales / view_profit never enforced; Email/Print skip REPORTS_EXPORT | medium | 5.1 | done | #998 | 8e4ed10 · Report view permissions (view_sales, view_profit, inventory.view), service enforcement in available_reports/run, export check for Print/Email |
| #889 | Refund from Management → Documents skips the `sales.refund` permission check | medium | 5.1 | done | #998 | 8e4ed10 · Route Documents refund through shared RefundDialog flow with preselected sale and override check |
| #893 | Lowering a cart line's quantity skips the void permission and leaves no audit… | medium | 5.1 | done | #998 | 8e4ed10 · Require sales.void or override when lowering cart quantity, audit LINE_QTY_REDUCED via CartAuditService |
| #894 | Eight permissions in the Permissions screen are checked nowhere, and CSV impo… | medium | 5.1 | done | #998 | 8e4ed10 · Permission catalogue audit, remove inventory.delete, gate CSV/categories/units/proforma/maintenance, AST guardrail |
| #896 | Committing a GRN has no permission check (purchase.create_grn is defined but … | medium | 5.1 | done | #998 | 8e4ed10 · Enforce purchase.create_grn on GRN commit, add suppliers.manage and migration |
| #809 | Settings encryption key is derived from hostname when missing (predictable) | medium | 5.2 | done | #999 | e8d78e6 · Random Fernet key, DPAPI/raw protection at rest, atomic legacy migration, unwrap quarantine |
| #898 | Excel export writes text cells starting with "=" as live formulas (CSV/formul… | medium | 5.2 | done | #999 | e8d78e6 · Prevent formula injection via XLSX_WRITER_OPTIONS and csv_safe escaping |
| #911 | Reprint prints voided sales and credit notes as ordinary "Cash Receipt" dupli… | low | 5.3 | blocked (ready-for-human) | #1000 | d9bf172 · ReceiptReprintService, sales.reprint permission & migration, refund document receipt truth, part-refunded note, void disable & tooltip (⚠️ Windows print pending) |
| #917 | PIN login runs one bcrypt check per active user on the UI thread, freezing th… | low | 5.4 | done | #1001 | e83346c · PinCheckWorker off UI thread for login/override/profile, disable UI with checking label, generation counter, no duplicate runs |
| #918 | Three places use the segfault-prone `destroyed` pattern that CLAUDE.md forbid… | low | 5.4 | done | #1001 | e83346c · Eliminated destroyed.connect outside destroy_hooks, call_on_destroyed with ID dict in ModalDimmerManager, AST guardrails |

### Phase 6 — [spec](phases/phase-06-tax-reports.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #797 | Tax-exempt categories cannot be set from the UI; exempt split is not stored o… | high | 6.1 | done | #1002 | 7d3ce6e · CategoryService tax_exempt/sscl_exempt flag persistence & inheritance, UI checkboxes in CategoryManagerDialog, Sale/SaleItem exemption facts & cost snapshot, line-aware refund split |
| #810 | Tax rounding uses banker's rounding (ROUND_HALF_EVEN); VAT rate field is inte… | medium | 6.1 | done | #1002 | 7d3ce6e · ROUND_HALF_UP via round_money, net = total - vat - sscl, QDoubleSpinBox with 2 decimals, guardrail test |
| #831 | SSCL: not calculated for non-VAT-registered liable shops (Rs 36M threshold fr… | high | 6.1 | done | #1002 | 7d3ce6e · Independent sscl_registered config and migration, turnover presets (Retail 50%, Manufacturer 85%, Distributor 25%, Custom), VAT-exclusive SSCL base, SSCL removed from receipts & invoices, settings UI split, D25 |
| #795 | Tax Liability Report includes voided sales and hard-codes "VAT (18%)" / "SSCL… | high | 6.2 | done | #1003 | eb6112b · completed_sales/refund_documents filters exclude voids, separate refund section with net totals, dynamic VAT/SSCL headers, per-rate breakdown table |
| #796 | Tax Filing Summary: period selector not wired, Total Discounts always 0, SSCL… | high | 6.2 | done | #1003 | eb6112b · interactive monthly/quarterly/custom period resolution in FilterWidget, discounts computed from lines/bill/loyalty, reconciled SSCL liable turnover and quarterly liability section, method_kind grouping |
| #811 | Invoice reprint shows the current tax % next to amounts stored at the old rate | low | 6.2 | done | #1003 | eb6112b · resolve_historical_vat_rate snapshot fallback, format_rate cleanly, receipt and invoice PDF use sale rate, receipt_strings.vat_with_rate translation |
| #798 | Profit & Loss report uses VAT-inclusive revenue, current cost and float math | high | 6.3 | done | #1004 | 09e47e7 · P&L uses VAT-exclusive turnover (net_revenue + tax_sscl), stored SaleItem.unit_cost, SSCL expense line, Decimal arithmetic, AST guardrail |
| #843 | Refunds never appear in the Void/Refund report | high | 6.3 | done | #1004 | 4148a70 · Report queries or_(voided(), refund_documents()), shows negative refund amount, original receipt, approver from AuditLog, Part/Full scope, pure Decimal |
| #844 | Cash Flow report adds refunds back (net too high by 2× refunds) | high | 6.3 | done | #1004 | dad0755 · Cash flow from SalePayment grouped by PaymentMethodKind, legacy cash-back attributed to CASH, drawer movements reconciled, Decimal math |
| #845 | Daily Sales, Cashier Performance, Sales by Category, Dashboard and the auto-e… | high | 6.3 | done | #1004 | dccec60 · Unified sale_filters across Daily Sales, Cashier, Category, Dashboard, and Scheduler; txn_count counts non-refunds only; voids excluded |
| #883 | Overdue Customers report resets the clock on every new credit sale | medium | 6.4 | done | #1005 | a370b2d · cbpos/core/utils/aging.py oldest_open_charge FIFO matching, oldest_unpaid_charge_date on CustomerCreditService, float removed from overdue_report |
| #897 | "Overdue suppliers" measures days since the last ledger entry of any type, so… | medium | 6.4 | done | #1005 | a370b2d · SupplierPayableService.oldest_unpaid_charge_date via shared oldest_open_charge, FIFO aging in get_overdue_suppliers |
| #907 | The thermal customer statement shows today's debt as both opening and closing… | low | 6.4 | done | #1005 | a370b2d · CustomerCreditService.balance_at historical lookup, StatementReceiptBuilder opening/closing derived from period facts, statement.period_range i18n |
| #909 | Low Stock report and dashboard count list every service item and bundle | low | 6.4 | done | #1005 | a370b2d · ProductService.stock_tracked helper excluding services & bundles applied to LowStockReport, DashboardService, StockService, and InventoryService |
| #910 | Sales by Category and the dashboard category chart drop uncategorized products | low | 6.4 | done | #1005 | a370b2d · outerjoin(Category) in SalesByCategoryReport and DashboardService, None returned by service and reports.uncategorized translated at presentation |
| #912 | Date filters ending at 23:59:59 or "midnight − 1s" drop sales in the last sec… | low | 6.4 | done | #1005 | a370b2d · cbpos/core/utils/date_ranges.py with day_range/range_for, half-open date boundaries across services & UI, 23:59:59 & timedelta(seconds=1) eliminated |

### Phase 7 — [spec](phases/phase-07-printing-i18n-hardware.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #876 | `_validate_name` rejects common Windows printer names and 8.3 temp paths, and… | medium | 7.1 | done | #1008 | 681c8ee/35297a0 · Print worker job identity, validate printer name by EnumPrinters, ShellExecute/lp with quoted args, spool dir cleanup |
| #803 | Configured A4 printer is ignored; invoices go to the Windows default printer | medium | 7.1 | done | #1008 | 9a8cc00 · _resolve_a4_printer routes A4 invoice to configured printer or falls back to default |
| #879 | The A4 tax invoice PDF is built synchronously on the UI thread inside checkout | medium | 7.1 | done | #1008 | b08a23f/82dff26/41e2854 · a4_invoice background worker job, eager relationship loading, queue via _print_a4_invoice in print_transaction |
| #731 | Verify report printing from the background thread on real Windows printers | medium | 7.1 | ready-for-human | #1008 | 190d202 · report_print_main_thread_final setting, queued main-thread print fallback, offline/cancel error checks; real Windows hardware verification matrix pending |
| #840 | Product labels print without a barcode, because python-escpos rejects CODE128… | high | 7.2 | done | #1010, #1011 | fee23fd/dfe1306, d311f62 · choose_barcode helper (EAN13 / CODE128 {C / {B), driver barcode command error handling fails job with job_result and error_occurred, GS k verified on Dummy |
| #877 | Sinhala/Tamil lines that the builders don't wrap (shop address, customer name… | medium | 7.2 | done | #1010, #1011 | 504fc30/dfe1306, d311f62 · _draw_wrapped shared helper in text_raster.py, wrap overflowing lines with TextWordWrap, dynamic QFontMetrics height, preserve grapheme clusters |
| #878 | The receipt's CODE39 invoice barcode is wider than the paper at python-escpos… | medium | 7.2 | ready-for-human | #1010, #1011 | 1b675f9/dfe1306, d311f62 · D10 · Pure barcode utilities (barcode.py), calculate_barcode_width, CODE128 {B scaling to paper dot width, height 60, omit if exceeds dots; physical print-and-scan pending |
| #908 | With "Merge items" on, merged receipt lines print the first line's unit price… | low | 7.2 | done | #1010, #1011 | 46ad88b/dfe1306, d311f62 · _merge_items groups by (product_id, unit_price, original_price, is_manual_price), honest printed unit price, accurate per-line savings ((original_price - unit_price) * qty) |
| #841 | The scanner filter counts each keystroke once per widget the key propagates t… | high | 7.3 | done | #1012, #1013 | 9643662/09c6ea1, e611c36 · Buffer keys only at focusWidget()/activeWindow(), deduplicate propagation hops via ancestor check and timestamp, preserve repeated digits ('444777999'), keyClick Qt.Key types |
| #842 | After one reprint from Management → Documents, the hidden Document view shows… | high | 7.3 | done | #1012, #1013 | b2ec51d/f48b197/09c6ea1, e611c36 · Migrate all UI print result listeners to job_result with job ID filtering; capture doc_number and doc_type at reprint time; re-enable reprint button on None result |
| #846 | Dashboard aborts the app (SIGABRT) when re-shown while a load is still running | high | 7.3 | done | #1012, #1013 | 4ef4fae/09c6ea1, e611c36 · start_background_job keeps workers alive, rename finished to loaded, in-flight locks and generation counters, real-thread verified, fixture descriptor restore & non-blocking test teardown |
| #805 | Thermal receipts always print English item names, whatever the receipt language | medium | 7.4 | done | #1014 | 8af4a31, 61217a4 · ProductService.display_name single rule, wired in SalesReceiptBuilder, VoidReceiptBuilder, RefundReceiptBuilder, InvoiceService |
| #806 | Report PDF export cannot render Sinhala/Tamil (Helvetica only) | medium | 7.4 | done | #1014 | 7fa7cd8, 61217a4 · ReportPDFBuilder Platypus template with HarfBuzz/uharfbuzz shaping, Noto font families, column-aware wrapping, atomic write |
| #807 | Hard-coded English: crash dialog, daily report email, and 16 missing Tamil keys | low | 7.4 | done | #1014 | 20c69d2 · Crash dialog _t fallback to English literals, SchedulerService translate_in for receipt_language, 17 missing Tamil keys added, validate_translations --strict and key parity guardrail |

### Phase 8 — [spec](phases/phase-08-release-legal-docs.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #808 | Update check: cannot be disabled, min_version ignored, release changelog alwa… | medium | 8.1 | done | #1015, #1016 | 2de4530, c116d3b · auto_update_check setting on System tab 5, packaging Version comparison for min_version required dialog, changelog_section.py and release workflow, plain text changelog |
| #881 | Exports to USB / another drive refused ("Export path outside allowed director… | medium | 8.1 | done | #1015, #1016 | 37f4601, c116d3b · ensure_writable_target helper in cbpos/core/utils/paths.py, parent existence/W_OK check, format_export_error translated notice |
| #882 | Auto-report email resent every minute while a send is in progress or failing | medium | 8.1 | done | #1015, #1016 | cd523ee, c116d3b, 2f565b2 · AutoReportWorker off UI thread, 15m stuck recovery, 2^n*5m backoff capped at 6h, max 5 daily failures, Management notice for admin, receiver QueuedConnection, email callback delegation |
| #814 | Tax invoice compliance features listed in CHANGELOG are missing (serial forma… | high | 8.2 | blocked (ready-for-human) | #1017 | d09688f, 0702157 · research note, 814 design, TaxInvoice / TaxInvoiceLine / TaxCreditNote models & migration, TaxInvoiceService serial generator YYMMM_QQQQ_XXXXX, ReportLab TaxInvoicePDFBuilder ORIGINAL/COPY ONLY, BuyerDetailsDialog, PaymentDialog & HistoryView integration; final statutory/owner verification pending |
| #816 | Add About dialog and help/report-issue links (CB POS website branding) | low | 8.3 | done | #1018 | 482f4e0, b2f6de6 · AboutDialog, SideMenu Help tile, links.py safe URL opener, QUrl validation, trilingual support, TextViewerDialog, focus chain & Esc close |
| #817 | Add EULA, privacy notice and third-party licence notices before public release | high | 8.3 | in-progress (ready-for-human) | #1018 | 251a37e, 395e647 · Decision D27 (GPLv3), LICENSE, PRIVACY.md, THIRD_PARTY_NOTICES.txt generator with complete shipped texts, release workflow tag & count check, legal research note; open pending final lawyer/owner review |
| #818 | Fix documentation drift found in the pre-release audit | medium | 8.4 | done | #1020 | Aligned documentation drift across README, CLAUDE.md, TAX.md, PROJECT_OVERVIEW.md, Roadmap.md, CHANGELOG.md, SECURITY.md, PRODUCT.md, CONTEXT.md, create_installer.py, shortcuts dialog, and CBPOS_FACTS.md |
| #819 | Product labels: English-only names, fake barcode in preview, no label size se… | low | 8.4 | blocked (ready-for-human) | #1020 | d5d3e5c, 8839ead · LabelOptions/LabelLayout models, python-barcode real CODE128/EAN13, ProductService.display_name for si/ta/bilingual, missing local name fallback warning, 50x30/40x25/58mm/custom presets & validation, live preview panel; physical print verification pending on Windows hardware |

### Phase 9 — [spec](phases/phase-09-warranty.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #821 | Warranty W1: Warranty policies and assignment to products and categories | — | 9.1 | done | #1021 | d787378 · Decisions D28/D29; WarrantyPolicy model, migration, WarrantyService, product/category assignment, feature gating, UI dialogs & views |
| #822 | Warranty W2: Register a warranty per sold unit and cascade on void or refund | — | 9.2 | done | #1022 | 62498f3 · Decision D30; Warranty model, migration, per-unit registration at checkout, whole-unit guard, void/refund cascades, LAN sync 1.4 |
| #823 | Warranty W3: Optional serial/IMEI capture at checkout | — | 9.3 | done | #1023 | 0aedb47, 03ed8de · Serial/IMEI capture at checkout, IMEI Luhn validator, cart serial bookkeeping, held bill persistence, checkout guard, serial-aware partial refunds, SerialEntryDialog |
| #824 | Warranty W4: Print the warranty on the receipt, the A4 invoice and a standalo… | — | 9.3 | blocked (ready-for-human) | #1023 | 0aedb47, 03ed8de · Sales receipt warranty blocks & terms, A4 invoice warranty lines, standalone thermal cards (58/80mm) with cut, A5/A4 PDF cards, reprint workflows, audit logging; pending physical printer & statutory text verification |
| #825 | Warranty W5: Warranty lookup by receipt, serial, phone or customer | — | 9.4 | done | #1026 | ae95ea2 · WarrantyDTO, WarrantyService.search, calculate_effective_status, update_warranty_admin with audit logging, WarrantyLookupDialog, WarrantyCorrectionDialog, F9 shortcut |
| #826 | Warranty W6: Warranty claims: intake, inspection, resolution and collection | — | 9.4 | done | #1026 | e6e9e9b · WarrantyClaim & WarrantyClaimEvent models, migration, WarrantyClaimService state machine, replacement warranty creation, refund/void claim guards, WarrantyClaimReceiptBuilder thermal slips, WarrantyClaimIntakeDialog, WarrantyClaimResolveDialog, WarrantyClaimsBoardView, sync protocol 1.5 |
| #827 | Warranty W7: Claim replacement and refund with correct stock movements | — | 9.5 | done | #1027 | 1bce4ea · MovementType.WARRANTY stock deduction, atomic replacement with fresh/remaining term, refund claim integration with stock neutralization and audit logging, SQLite/PostgreSQL migration |
| #828 | Warranty W8: Supplier and manufacturer RMA tracking | — | 9.5 | done | #1027 | 096e049 · Supplier RMA state machine (SENT_TO_SUPPLIER, SUPPLIER_RETURNED), SupplierPayableService.record_credit_note_in_session, FIFO aging credit_types, supplier coverage estimator, privacy-compliant RMA thermal dispatch & vector PDF waybill, WarrantySupplierDispatchDialog, WarrantySupplierReceiveDialog, WarrantySupplierOutcomeDialog, claims board RMA integration & overdue supplier filter |
| #829 | Warranty W9: Extended warranty sold as a paid add-on | — | 9.6 | done | #1028 | 496e5a5 · Product.is_warranty_plan/plan_policy_id, stable cart line IDs, atomic base+extended creation, void/refund cascade, receipt/card builders, PlanCoveredItemChooserDialog |
| #830 | Warranty W10: Warranty reports, dashboard alerts and expiry reminders | — | 9.6 | done | #1028 | 7c225ef · Active/Expiring/Claims/Product-Supplier/Cost reports, dual permissions seam, clickable Management dashboard tile, SchedulerService alerts & reminders, translations, seed update |

### Phase 10A — [spec](phases/phase-10a-packaging-printing.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #815 | Installer: 32-bit install mode (Program Files (x86)), unsigned binaries, no p… | medium | 10A.3 | done | #1031 | 710b438 · 64-bit installer mode (x64compatible), GetInstallDir Pascal script bridging HKLM32 upgrades, legacy uninstaller cleanup, data safety guardrails |
| #923 | Slim the font bundle from 6.4 MB to 1.9 MB (drop italics, subset Noto Sans to… | — | 10A.1 | done | #1029 | 88f829a · slim Noto Sans Latin subsets with --name-IDs='*', delete unused italics (6.11 MB -> 1.83 MB), tests, 60 UI gate screenshots |
| #924 | A4 invoice: real vector Sinhala/Tamil text via ReportLab shaping (uharfbuzz) … | — | 10A.1 | done | #1029 | 88f829a · vector Indic PDF generation via ReportLab shaping=1, unified make_shaped_paragraph across commercial/tax/warranty/RMA builders, sample PDFs, changelog |
| #925 | Receipt font choice: short tested list (Clear/Noto default, Compact/Yaldevi) … | — | 10A.2 | done | #1030 | f6a7f2d · tested receipt font choices, Yaldevi variable font bundling, ReceiptFontService, live preview raster, test print, font benchmark |

### Phase 10B — [spec](phases/phase-10b-shop-workflows.md)

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #942 | Shop-type presets at first run (Grocery, Pharmacy, Hardware, Clothing, Phone,… | — | 10B.0 | done | #1032 | 6478505 · Database-backed FeatureFlags service, 8-preset matrix (D34), setup wizard step, features settings page, idempotent category/unit seeding (D35), LAN catalog sync 1.6, UI gate screenshots |
| #932 | Power-cut safety: autosave the in-progress bill and restore it on restart | — | 10B.1 | done | #1034 | bdc96ec · D36 · CartAutosaveService, atomic CAS update & insert retry, monotonic generation registry, clean session shutdown, PostgreSQL tests, UI gate screenshots |
| #926 | Expiry dates and batches, with per-batch MRP (pharmacy, grocery, bakery) | — | 10B.4 | done | #1039 | `d6879a4` (`d6879a42969a9aba0469819f6d3d08da266c25c7`) · D42–D53, ADR 0003 · ProductBatch, FEFO engine, per-batch MRP baseline, BatchPicker, Cart/Checkout/Warranty/Sync/A4-Invoice integration, per-batch stock take, dashboard expiring tile, LAN sync 1.7, 36 screenshots, invariant coverage, post-merge main CI `50091380060` green |
| #930 | Supplier returns with debit note (pairs with expiry/batch) | — | 10B.5 | parked | — | D54 (2026-12-14): deferred past Phase U & real-shop validation; proposal preserved in #943; #930 closed |
| #931 | Price board: fast daily price editing for items flagged "price changes often" | — | 10B.2 | done | #1035 | 967a5b3 · D39/D40 · Product.price_changes_often flag, PriceBoardService batch update with OCC rollback, F11 PriceBoardDialog, label print integration |
| #933 | Serial/IMEI capture (phone and electronics shops), linked to the warranty epic | — | 10B decision | done | — | D54 (2026-12-14): closed as delivered for current scope via #823 + `PHONE_ELECTRONICS` preset (#942); inbound GRN serial inventory parked in #943 |
| #936 | Size/colour variants and exchange (clothing) | — | 10B.6 | parked | — | D54 (2026-12-14): deferred past Phase U & real-shop validation; proposal preserved in #943; #936 closed |
| #937 | Unit conversion: buy by box, sell by piece; ft/m/sqft for hardware | — | 10B.3 | done | #1037 | `69fd64a` · D41 · Purchase-unit GRN intake, exact base stock/AVCO and supplier totals, immutable snapshots, PostgreSQL/migration coverage; post-merge main CI `44994304427` green |
| #941 | Deposits and empties (gas cylinders, bottles) | — | 10B.7 | parked | — | D54 (2026-12-14): parked pending real-shop evidence; proposal preserved in #943; #941 closed |

### Phase 10C — [spec](phases/phase-10c-comms-finance-onboarding.md)

> Deferred to a later release under D37/D42. A remaining Phase 10B issue may continue in parallel with provisional U.0 only after its own owner gate passes and the decision is recorded; D42 does not authorize feature scope. Do not start Phase 10C.

| # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #927 | WhatsApp bill and reminders via click-to-chat (no API, no cost) | — | 10C.? | todo | | |
| #928 | Daily summary to the owner at shift close (email / WhatsApp text) | — | 10C.? | todo | | |
| #929 | Cheque register: post-dated cheques, due list, returned-cheque handling | — | 10C.? | todo | | |
| #934 | SMS via the shop's own gateway account (text.lk / notify.lk / Dialog eSMS) | — | 10C.? | todo | | |
| #935 | Quotations → convert to bill (hardware, computer, bookshop school lists, cake… | — | 10C.? | todo | | |
| #938 | Backup to a Google Drive / OneDrive synced folder of the user's choice | — | 10C.? | todo | | |
| #939 | Customer display on a second monitor (items, total, the shop's LankaQR image) | — | 10C.? | todo | | |
| #940 | Owner-only anomaly report: voids, deletions after print, no-sale drawer opens… | — | 10C.? | todo | | |
| #943 | Parked ideas and do-not-build list (market research reference) | — | 10C.? | todo | | |

### Phase U — [spec](phases/phase-U-ui-system.md) · [discovery brief](PHASE_U_DISCOVERY_BRIEF.md) · [reconciliation](phase-u/ISSUE_RECONCILIATION.md)

> D37–D42 & owner approval (`2026-12-17`): U.0 discovery (`#1041`, PR `#1042` merge `7964dfc`) and R1 blocker (`U0-SHELL-002`, PR `#1049` merge `ab470a9`) are landed on `main` @ `497bceb`. Stage 3 backlog is approved and tracked below. Tracked foundation/standalone items start in dependency order.

| # | Title | Owner | Item | Status | PR | Notes |
|---|---|---|---|---|---|---|
| #1041 | Discovery, integrity audit, and final re-baselining | Gemini | U.0 | **done** | #1042 | merged `7964dfc`; R1 `U0-SHELL-002` merged in PR `#1049` (`ab470a9`); `U0-SETTINGS-001` merged in PR `#1048` (`#1043` `ready-for-human`) |
| #963 | Purchasing → Suppliers: search & selection-aware actions | Gemini | B1 (UF-1a) | **done** | #1060 | merged `71fd953` (`50118729452` CI green); verified `CLOSED`; in-memory supplier search + selection-aware Edit/Deactivate (`A4`/`A5` split) |
| #1050 | UI foundation: ContextMenu icon builder & QMenu guardrail | Gemini | B1 (UF-1b) | **done** | #1060 | merged `71fd953` (`50118729452` CI green); verified `CLOSED`; shared `build_menu` (`MenuAction`) + AST `QMenu.addAction` icon guardrail (`E2`) |
| #964 | Reuse `PageHeader` & add minimal shared `DetailHeader` | Gemini | B2 (UF-2) | **done** | #1062 | merged `25c119f0` (`50220915317` CI green); verified `CLOSED`; hardened `PageHeader`, added `DetailHeader` + `MetricSpec`, removed `#PayablePageTitle`/`#CreditPageTitle` |
| #965 | Shared `FormDialog` contract (`make_dialog_footer`) | Gemini | B2 (UF-3) | **done** | #1062 | merged `25c119f0` (`50220915317` CI green); verified `CLOSED`; aligned grid, inline `[invalid="true"]` errors, Enter/Esc & multiline keyboard contract |
| #966 | Extend `DateRangePicker` & shared `FilterBar`/calendar | Gemini | B3 (UF-4) | **done** | #1063 | merged `0d3b962a` (`50225794080` CI green); verified `CLOSED`; half-open `[start, end_exclusive)`, inverted edit clamping, readable `QCalendarWidget`, `QDateEdit::down-arrow`, debounced `FilterBar` |
| #974 | Classify & migrate semantic UI colours/inline stylesheets (+`#956`) | Gemini | B4 (UM-8) | **done** | #1064 | merged `9450181d` (`50233669819` CI green); verified `CLOSED`; zero inline `.setStyleSheet()` (`#956` guardrail green), 27 semantic-hex UI files migrated to theme tokens, shrinking allow-list hex guardrail, theme-aware `PurchaseView.btn_remove_line` & `WarrantyClaimsBoardView` icons/card transparency |
| #1051 | Startup lazy `ManagementView` & `SettingsView` (`U0-SHELL-003`) | Gemini | B5 (U0-R2) | **done** | #1065 | merged `af7b042f` (`50239690467` CI green); verified `CLOSED`; lazy factories & auth-gated construction in `MainWindow` (~371 ms / 3 SQL local startup) |
| #1052 | Management current-destination no-op activation (`U0-SHARED-001`) | Gemini | B5 (U0-R3) | **done** | #1065 | merged `af7b042f` (`50239690467` CI green); verified `CLOSED`; early no-op return on re-selecting active tab in `ManagementView.switch_tab` (0 SQL queries) |
| #1053 | Documents N+1 query fan-out & duplicate init load (`U0-DOCUMENTS-001`) | Gemini | B5 (U0-R2) | **done** | #1065 | merged `af7b042f` (`50239690467` CI green); verified `CLOSED`; scalar count + `with_polymorphic` eager loading (2 SQL statements) + single first-entry load via `load_on_init=False` |
| #1054 | Sales Delete-to-Void shortcut (`U0-SALES-002`) & wordmark (`U0-SALES-003`) | Gemini | B6 (U0-R2/R3) | **done** | #1066 | merged `6d9a52d7` (`50246144529` CI green); verified `CLOSED`; empty-search `Delete` routing (`eventFilter`) + theme-aware `cover_white`/`cover_black` wordmark |
| #1055 | Localized 1366×768 UI/i18n (`U0-INVENTORY-001`, `U0-SETTINGS-003`, `U0-WARRANTY-001`) | Gemini | B6 (U0-R2/R3) | **done** | #1066 | merged `6d9a52d7` (`50246144529` CI green); verified `CLOSED`; 2-row Inventory toolbar (`search_input >= 260`), explicit SI/TA raster block height/margins in `ReceiptPreviewWidget`, `common.actions` in EN/SI/TA |
| #1056 | Global Help & About placement (`U0-SHELL-001`) | Gemini | B6 (U0-R3) | **done** | #1066 | merged `6d9a52d7` (`50246144529` CI green); verified `CLOSED`; Sales/Management/Settings header Help buttons (`&&` escaped) + authenticated `Shift+F1`, preserving Sales `F1` shortcuts |
| #1057 | Network setup off Qt UI thread (`U0-SETTINGS-002`) | Gemini | B7 (U0-R2) | **done** | #1067 | merged `2f417858` (`50252212729` CI green); verified `CLOSED`; `SchemaMigrationService` PG setup helpers + `NetworkConnectionTestWorker`/`NetworkInitEmptyWorker`/`NetworkUpgradeSchemaWorker`/`NetworkMigrationWorker` via `start_background_job`, credential redaction & `call_on_destroyed` |
| #1058 | Sales normal & Quick Pay checkout off UI thread (`U0-SALES-001`) | Gemini | B8 (U0-R2) | **done** | #1068 | merged `0e442ad4` (`50261628678` CI green); verified `CLOSED`; `CartService.snapshot_for_checkout`, `SaleCheckoutWorker`, `PaymentDialog` async committing lock, and single-in-flight `SalesView` normal/Quick Pay workers |
| #1059 | Purchasing tab loads, payable search & GRN commit off UI thread (`U0-PURCHASE-001`) | Gemini | B9 (U0-R2) | **done** | #1069 | merged `19f3770ab560d3c98cf591340c9b792e8c7fb5d6` (`CI` `50270213183` & `Documentation` `50270213377` green); verified `CLOSED`; 8 async Purchasing workers (`start_background_job` + gen guards), in-memory payable search, off-thread GRN discrepancy/commit (`GrnRequest`) & payable ledger/adjustments, `call_on_destroyed` |
| #967 | Purchase Orders screen + D17 Purchasing tabs | Gemini | B10 (UM-1) | **done** | #1070 | merged `4f3b44ae2e0ae207133f8a1c2de70d58b96ae89f` (`CI` `50283684666` & `Documentation` `50283684821` green); verified `CLOSED`; PO schema (`notes`, `cancel_reason`, `expected_cost`) + SQLite/PG migration `c4d5e6f7a8b9`, `purchase.create_po`, `PurchaseOrderService` lifecycle & `AuditLog`, A4 PDF builder, async PO workers, `PurchaseOrderDialog`/`CancelPurchaseOrderDialog`/`PurchaseOrderDetailDialog`, D17 4-tab `PurchaseView`, EN/SI/TA i18n, 1366×768 UI gate |
| #968 | Narrowed focused New GRN form | Gemini | B11 (UM-2) | **done** | #1071 | merged `63569c7721e4fa5382c057488eb59b6a52fdfaba` (`CI` `50292745046` & `Documentation` `50292744974` green); verified `CLOSED`; responsive 2-col/1-col `FormCard` header (`<820px` reflow), `configure_calendar_popup` + wheel guard, read-only linked-PO unlock, Cancel/Esc discard reset, `FlowLayout` toolbars/footer, 10-col `ID`-hidden fit across EN/SI/TA |
| #969 | Supplier payment dialog + `SupplierPayableService.record_payment` | Gemini | B12 (UM-3) | **done** | #1072 | merged `0126b231a50108f70b83cd24c9ea50c1088df5a1` (`CI` `50304626516` & `Documentation` `50304627433` green); verified `CLOSED`; `SupplierPayment.payment_date` + Alembic `d5e6f7a8b9c0`, service permission/audit/overpay ledger parity, `SupplierPaymentWorker`, `FormDialog` single-title rebuild, link Pay Full, Cash/Cheque/Transfer ref adaptation, live preview & warning |
| #970 | Payables list + ledger on shared headers/tables | Gemini | B13 (UM-4) | **done** | #1073 | merged `a6fd58f2841acf93f9dc91872fd5a38d9ed2f78b` (`CI` `50314768031` & `Documentation` `50314768319` green); verified `CLOSED`; `PageHeader` list + inline loading/error/retry, `DetailHeader` detail (`Payable` danger only `>0`, `overdue_days` summary metric, `Last Payment`), `C3` stretched ledger + `C4` neutral totals (`#PayableLedgerTotal`) |
| #971 | Stock Control section + one PO per supplier | Gemini | B14 (UM-5) | **done** | #1074 | merged `36a2ab9558460c300cde44e59311c1f8087fa622` (`CI` `50325450324` & `Documentation` `50325450329` green); verified `CLOSED`; `StockControlView` (`Reorder` \| `Stock Count` \| `Adjustments`), `STOCK_CONTROL_TAB_PERMISSIONS` + `#858`, supplier-grouped `ReorderView` with row actions & mixed-supplier multi-PO split, `StockAdjustmentsTab` wrapping `#794`, EN/SI/TA `Stock Count` rename |
| #972 | Management header semantic actions & `>=13px` clock | Gemini | B3 (UM-6) | **done** | #1063 | merged `0d3b962a` (`50225794080` CI green); verified `CLOSED`; ACCENT primary `POS/Sales`, neutral secondary `Logout` (danger icon only), 13px `tnum` clock (`ManagementView` & `SettingsView`); `E4` rejected |
| #973 | Dashboard date filter auto-reload via `_PeriodicWorker` | Gemini | B15 (UM-7) | **done** | #1075 | merged `148c50acb139ca47657b9f9ef700ad9583fdc4d2` (`CI` `50334562686` & `Documentation` `50334562530` green); verified `CLOSED`; `DateRangePicker(max_date=today)`, debounced generation-guarded `_PeriodicWorker`, `dashboard_periodic_date_*` persistence, stacked wrapped panel titles & theme-aware bar labels |
| #975 | Reports hardening (supersedes `#950`; no rebuild) | Gemini | B16 (UM-9) | **done** | #1076 | merged `2125eb6a1b5c5e7a6792bf63739a7a2bff79ef30` (`CI` `50345117972` & `Documentation` `50345117952` green); verified `CLOSED`; `_WrappingNavButton` (`U0-REPORTS-001`), `#950` FlowLayout/compact filter & export layout (all 10 strict xfails removed), KPI `FlowLayout` at 1024px, `Decimal` guardrail `ALLOWED_LEGACY_FILES = set()`, localized filters/months/quarters, aligned `#ReportTotalsView` pinned totals row & worker generation guard |

### Phase U2 — [spec](phases/phase-U2-post-u-stabilization-polish.md)

> Post-Phase-U stabilization, schema drift reconciliation, main-thread responsiveness, and UI/UX polish across 12 owner-reported findings (`2026-12-19`, Decisions `D55`–`D58`, under Epic `#1040`).

| # | User # | Title | Sev | Batch | Status | PR | Notes |
|---|---|---|---|---|---|---|---|
| #1078 | #6, #10 | Reconcile `inventory_logs.synced` schema drift, stop eager hidden `StockAdjustmentsTab` load, and translate worker SQL errors | critical | U2.1 | **done** | #1088 | merged `01958411`, verified `CLOSED`; Alembic `e6f7a8b9c0d1` + `StockAdjustmentsTab(load_on_init=False)` + `translate_error` |
| #1079 | #1 | Remove `ModalDimmer` backdrop scrim that stays stuck after C++-owned modal dialogs close | high | U2.1 | **done** | #1088 | merged `01958411`, verified `CLOSED`; D55: remove `ModalDimmer` scrim; keep table/tree alternating-row enforcement |
| #1080 | #11 | Eliminate 1.85 s main-thread stall (`IMKClient Stall detected`) via lazy `SettingsView` tool pages, signal-blocked `DocumentPage.load`, and cached collapsed logos | medium | U2.1 | **done** | #1088 | merged `01958411`, verified `CLOSED`; warm `SettingsView()` `103.9 ms` + `DocumentPage` signal block + downscaled `01.png`/`02.png` cache |
| #1081 | #8 | Fix `FeaturesPage` dark label background, reconcile built-in/existing feature flags on upgrade/seed, and close `SideMenu` / `Cheque` gating gaps | high | U2.2 | **done** | #1089 | merged `6084c4b6`, verified `CLOSED`; D56: `QWidget#SettingsContent QLabel#FeatureName` transparent QSS + `f7a8b9c0d1e2` backfill + `WarrantyService` fail-closed + live `SideMenu`/`ManagementView` gating + `Payments` `WARNING_TEXT` badge/hint + TA `sidebar_payments` clipping fix |
| #1083 | #7, #9 | Add bordered `#SettingsPaneFrame` to `PaymentMethodsView` and remove dark background on `QLabel#SidebarLogo` | low | U2.2 | **done** | #1089 | merged `6084c4b6`, verified `CLOSED`; `PaymentMethodsView` flattened inside `SURFACE_1` `#SettingsPaneFrame` + `#SidebarLogo`/`#AboutLogo` transparent bg + Light `#PMCard` `SURFACE_0` separation |
| #1082 | #3, #5 | Remove duplicate `SideMenu` Help tile, unify primary green button white text/icon contrast, fix `AboutDialog` blue icons, and add button icon-to-text spacing | medium | U2.3 | **done** | #1090 | merged `f6a3dadf`, verified `CLOSED`; D57: `PRIMARY_BTN`/`PRIMARY_BTN_HOVER`/`ON_PRIMARY` tokens + QSS `:focus`/`:pressed` + `Icons.apply_button_icon` + `SideMenu.btn_help` removed + `AboutDialog` auto-fit + weakref theme callbacks; 16/16 Visual QA PASS |
| #1084 | #2 | Replace `DatabaseSetupDialog` i18n emojis (`📊`, `🎪`) with vector `qtawesome` icons and fix `#BtnSave` button hierarchy | medium | U2.3 | **done** | #1090 | merged `f6a3dadf`, verified `CLOSED`; Removed `db_setup.empty_icon`/`demo_icon` emojis from EN/SI/TA; HiDPI 40×40 circular vector badges; equal-column `QGridLayout`; `BtnStartFresh` primary vs `BtnLoadDemo` secondary; 16/16 Visual QA PASS |
| #1085 | #4 | Overhaul `CategoryManagerDialog` and `UnitManagerDialog` UX, QSS alternating rows, quiet saves, status pills, and till read-only guards | medium | U2.4 | **done** | #1091 | merged `c906ecf5`, verified `CLOSED`; `UnitService` fail-closed + `set_active` + `AuditLog`; 2-pane `QSplitter` CRUD + `CrudDetailCard` + `StatusPillDelegate` + `ReadOnlyBanner` + zero raw hexes + `impeccable critique` + 16/16 Visual QA PASS |
| #1086 | #12 | Roll out shared `PageHeader` (icon + title + description) across standard `ManagementView` screens and subtabs | medium | U2.5 | **done** | #1092 | merged `6c60973c`, verified `CLOSED`; D58 rollout + `CreditDetail` redesign + `WarrantyPolicies` padding fix + `warranty.serial_number` + search bar blue border removal; 5-round Visual QA `4.0/10 → 9.2/10` |
| #1093 | follow-up | Settings pages UI/UX overhaul: Receipt preview clipping, Network progressive stepper & dark-strip QSS fixes, and sibling Settings polish | high | U2.6 | **done** | #1094 | merged `9f04f249`, verified `CLOSED`; 3-round Visual QA PASS (`6.2/10 → 9.2/10`), all 3 CI checks green |
| #1095 | follow-up | Inventory CSV/Excel Import, Feature-Aware Templates & Export Round-Trip | high | U2.7 | **done** | #1098 | merged `cf71e725`, verified `CLOSED`; D60; 3-round Visual QA PASS (`6.5/10 → 9.0/10`), all 3 CI checks green |
| #1099 | follow-up | Fix GRN `#FormCard` & sibling card dark boxes, overhaul `PromotionDialog` UI/UX & eliminate `IMKClient Stall` main-thread blockers | high | U2.10 | **done** | #1101 | merged `e9738a95`, verified `CLOSED`; `#FormCard` + 6 sibling cards QSS (`#StatementCustId` specificity fixed), `PromotionDialog` overhaul (`680×591–669px`, `QTimeEdit` +/- SVGs, `PromoQuickDayBtn`, `PromoValueUnit`, `WARNING_TEXT` overlap banner, debounced overlap timer), `PROMOTIONS_MANAGE` guards + `daily_start`/`daily_end` audit, `load_on_init=False`, debounced credit search, lazy `PaymentDialog` customers; 3-round Visual QA PASS (`6.8/10 → 7.4/10 → 9.3/10`); full suite `4275 passed, 12 skipped, 241 warnings` |
| #1100 | follow-up | POS Sales Screen P0/P1/P2 Hardening (`D61` Instant Scan & `D62` Credit Limit Manager Override) | high | U2.11 | in-review | #1102 | `fix/pu2-b11-pos-sales-hardening`; 10 P0 financial/crash/auth fixes, Hold/Recall/Autosave parity, keyboard checkout, SSCL-only tax display, localized cash drawer kick, D61 instant scan, D62 credit limit override, 6 async `QThread` workers + `call_on_destroyed` guards, EGM remediation + follow-up fixes (`BarcodeScanner` Win-key/deleted-widget crash, `StaleShiftsDialog`/`ForceCloseShiftDialog`/`ShiftManagementDialog`, `ReceivePaymentDialog`, `RefundDialog` QSS/banners/safety); Visual QA PASS (`8.9/10` main + `9.2/10` follow-up + `9.0/10` `ReceivePaymentDialog` v2, 0 BLOCKER, 0 MAJOR); `domain+guardrails` `1465 passed`, UI suites `1415 passed` |
| #1096 | follow-up | System Backup & Data Safety Hardening | high | U2.8 | todo | | D59: consolidate settings onto Data Safety → Backup, restore-restart `closeEvent` bypass, full rollback, async close backup, permissions + `AuditLog`, network guards |
| #1097 | follow-up | Cross-Feature P0 Critical Bugs & Parity Audit Follow-Ups | high | U2.9 | todo | | PG migration missing tables & `documents_id_seq`, VAT invoice `short_name` & `%` discount, loyalty receipt line, `SERIAL_TRACKING` isolation, feature-flag leaks, demo data, UI stragglers |

### Tracking epics

| # | Title | Closes when |
|---|---|---|
| #832 | Pre-release audit: fixes required before the first public build | all audit children (#791–#819, #831) and #922 closed |
| #922 | Pre-release bug hunt: 89 verified defects (2026-10-21) | all of #833–#921 closed |
| #820 | EPIC: Product warranty and repairs (policies, per-unit warranties, cla | #821–#830 closed |
| #1040 | EPIC: Phase U — UI/UX and UI architecture | #1041 and the owner-approved post-U.0 implementation map reach their approved dispositions |
| #944 | EPIC: Feature & printing backlog (researched, not scheduled) | its children closed or explicitly parked in #943 |

## Open questions (Stop & Ask, §0.5)

| Q# | Issue | Question | Asked | Answer → D# |
|---|---|---|---|---|
| Q1 | #914 | D11's unique index on `refund_of_sale_id` would block partial refunds (D5). Replace it with row locks plus a CHECK on `sale_items.refunded_qty`? (Recommended: yes; record as the next free D-number) | 2026-10-28 (plan) | 2026-11-04 → D23 |
| Q2 | #812 | Partial-refund VAT proportional to value now, switching to line-level once #797 stores the per-line taxable flag? (Recommended: yes) | 2026-10-28 (plan) | 2026-11-05 → D24 (resolved in Phase 6.1 by #797) |
| Q3 | #817 | D8 says GPLv3 (publish source) but product notes say free + closed code. Choose GPLv3 / PyQt6 commercial licence / PySide6 migration (lawyer review) | 2026-10-28 (plan) | 2026-11-12 → D27 |
| Q4 | #831 | VAT-exempt items: SSCL on full MRP unless the category is also SSCL-exempt? (Recommended: yes, independent flags; accountant to confirm) | 2026-10-28 (plan) | 2026-11-08 → D25 |
| Q5 | #1079 (#1) | Fix and harden `ModalDimmer` (`sip.unwrapinstance` C++ pointer keys + live visible-modal pruning) or remove the modal backdrop scrim completely? | 2026-12-19 | 2026-12-19 → D55 (Option B: remove scrim) |
| Q6 | #1081 (#8) | Reconcile unconfigured `feature_flags` on upgraded DBs from existing shop data + D36 `power_cut_autosave`, gate `SideMenu` "Receive Payment" on `Features.CREDIT_BOOK`, and show a "Disabled in Features" badge on Cheque/Credit in `Settings → Payments`? | 2026-12-19 | 2026-12-19 → D56 (Option A) |
| Q7 | #1082 (#3, #5) | Use an emerald green button fill (`#16A34A` / `#198754`) for primary green buttons in Dark theme so white `#FFFFFF` text and white icons achieve `>= 4.5:1` contrast (keeping neon `#39FF14` for money/totals text on dark surfaces)? | 2026-12-19 | 2026-12-19 → D57 (Option A) |
| Q8 | #1086 (#12) | Roll out `PageHeader` (icon + title + 1-line description) to all standard list/tabbed Management screens (+ `DetailHeader` on Customer Ledger) while keeping compact full-height splitters on Reports/Price Lists and Dashboard's overview bar? | 2026-12-19 | 2026-12-19 → D58 (Option A) |

## Discovered during remediation (§0.9)

| Issue | Title | Sev | Found while | Phase/Batch |
|---|---|---|---|---|
| #950 | Reports: Run Report wraps below filters; export labels clipped | medium | measuring the suite (2026-10-28) | **done** (PR #1076) |
| #953 | Theme callbacks never unregistered (deleted widgets called) | medium | diagnosing log noise | **done** (PR #954) |
| #956 | 8 inline setStyleSheet calls (guardrail failing on main) | low | test restructure | **done** (PR #1064) |
| #959 | Management screens show stale data until Refresh | medium | UI review | **done** (PR #960) |
| #961 | Table column layouts lost on setModel (Suppliers squeezed) | medium | UI review | **done** (PR #962) |
| #948 | CI runs no tests or lint (ci.yml fully commented out) | high | writing the remediation plan (2026-10-28) | 1 / 1.0 |
| #1009 | CodeQL workflow fails immediately because the entire workflow is commented out | medium | verifying Phase 7.1 completion (2026-11-10) | Release gate / pre-release |

## i18n review list (keys with English fallback in si/ta, §0.2)

| Key | File(s) | Why unsure |
|---|---|---|
| `presets.categories.*` (28 seeded category names in SI & TA per D35) | `cbpos/core/services/presets.py` | Draft Sinhala/Tamil retail category names require native merchant review |
| `presets.shop_type.*` (8 shop types and descriptions) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil preset titles and subtitles require native merchant review |
| `features.*` (feature flag names and 1-line explanations) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil feature flag descriptions require native review |
| `autosave.*` (power-cut recovery dialog title, header, body, prompts) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil power-cut recovery texts require native merchant review |
| `price_board.*` (daily price board dialog titles, column headers, actions, empty states) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil daily price board texts require native merchant review |
| `product_editor.purchase_*`, `purchase.grn_header_*`, `purchase.conversion_mode_changed_*` (unit conversion fields, table headers, reload prompts) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil purchase-unit conversion strings require native review |
| `batch_picker.*`, `expiring_batches.*`, `product_editor.tracks_batches*`, `stock_adjust.*batch*`, `dashboard.expiring_batches*`, `purchase.grn_header_batch*`, `manager_override.expired_batch_warning`, `errors.batch_*`, `features.*.batches`, `features.*.expiry_dates` (#926 batch & expiry) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil batch/expiry workflows, FEFO picker, expired override warnings, and expiring-batches strings require native pharmacy/grocery review |
| `purchase.search_suppliers_list_placeholder` (#963) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil supplier list search placeholder requires native merchant review |
| `common.actions` (#1055) | `en.json`, `si.json`, `ta.json` | Draft Sinhala (`ක්‍රියා`) / Tamil (`செயல்கள்`) table header column label requires native review |
| `management.sidebar_stock_control`, `stock_control.*`, `reorder.*` (#971) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil Stock Control tabs, Reorder actions, multi-PO confirmation/partial errors, and adjustment history labels require native merchant review |
| `reports.filter_cashier`, `reports.filter_all_cashiers`, `reports.days_ahead`, `reports.month_1..12`, `reports.quarter_1..4`, `report_viewer.totals_label` (#975) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil report filter labels, period month/quarter dropdown options, and pinned totals row label require native review |
| `purchase.suppliers_subtitle`, `purchase.grn_history_subtitle`, `inventory.subtitle`, `credit_book.subtitle`, `user.subtitle`, `user.activity_log_subtitle`, `promotion.subtitle`, `stock_control.stock_take_subtitle`, `stock_control.adjustments_subtitle`, `warranty.policies_subtitle`, `warranty.serial_number`, `warranty_claim.board_subtitle`, `warranty_claim.col_{customer,product,supplier}` (#1086) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil `PageHeader` subtitles and warranty table headers require native merchant review (note `overrides` / `theft` phrasing nuances flagged in U2.5 audit) |
| `settings.network.{schema_check_error,stepper_connect,stepper_database,stepper_switch,migration_test_first_hint}`, `data_safety.maintenance_{db_size,products,customers,sales}_sub`, `admin_tools.default_print_spooler` (#1093) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil Network stepper labels, migration hint, maintenance KPI subtitles, and spooler label require native merchant review |
| `csv_import.*` (updated/new template, results & duplicate-mode keys), `import.{error_no_header,error_encoding,field_preferred_qty..field_warranty_policy}` (#1095) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil CSV/Excel import, mapping fields, duplicate-mode options, and results labels require native merchant review |
| `sales.{insufficient_batch_stock,discount_limit_fixed_message,non_cash_overpay_warning}`, `refund.{status_voided,status_refund_doc,vat_incl_note,overridden_badge}`, `customer_menu.{clear_customer,details_title,details_body}`, `settings.system.{instant_barcode_scan,tooltip_instant_barcode_scan}`, `manager_override.{mrp_override_warning,credit_limit_warning,discount_cap_warning}`, `shortcuts.{price_board,line_discount,price_override,remove_line,add_note,navigate_cart}`, `sale_history.sales_found_one`, `receive_payment.{no_debt_hint,overpay_hint,no_methods_error,search_customer_placeholder,select_customer_prompt}` (#1100) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil POS sales hardening, D61/D62 override warnings, shortcuts, singular sale-count, and receive-payment hint strings require native merchant review |
| `common.{preview,customer,product,retry,none,item,notice,not_found,unknown_product,no_records_found}`, `errors.{unknown_error,permission_denied,unauthorized}`, `permission.admin_override_failed`, `refund.credit_override_needs_customer`, `cart.empty_cart`, `category_manager.cannot_delete_msg`, `reports.generated_on`, `product_editor.{warranty_policy_label,warranty_preview_extended_plan}`, `warranty_policy.{type_shop,type_manufacturer,type_extended}`, `warranty_claim.{resolution,resolution_repaired,resolution_replaced_same,resolution_replaced_different,resolution_refunded,resolution_rejected_uncovered}`, `warranty.policy.{extended_starts,extended_starts_after_base,extended_starts_from_sale}` | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil keys added to resolve 69 missing static `_t()` calls (including `common.preview` on ProductEditor Warranty tab) require native merchant review |
| `report_viewer.{hub_title,hub_subtitle,search_placeholder,category_all,btn_all_reports,switch_report_tooltip,no_matching_reports,no_data_title,status_updating,status_updated,status_no_data,status_error}` | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil Reports Catalog Hub, quick-switcher, inline empty-state, and live auto-run status strings require native merchant review |
| `reports.{sales_by_product,discounts_overrides}`, `reports.col_{share,line_discounts,bill_discount,loyalty_discount,total_discount,manual_overrides}`, `reports.summary_{products_sold,units_sold,gross_revenue,top_category,below_reorder,out_of_stock,restock_qty,total_receivable,credit_accounts,utilization,overdue_receivable,overdue_accounts,worst_overdue,inflows,outflows,net_cash_flow,net_revenue,cogs_sscl,gross_profit,gross_margin,output_vat,input_vat,net_vat_payable,sscl_liability,movements,stock_in,stock_out,cash_in,cash_out,net_movement,closed_shifts,short_shifts,over_shifts,net_variance,voided_value,refunded_value,total_exceptions,cash_share,non_cash_share,discounted_bills,total_discounts,manual_overrides}` | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil Sales by Product, Discounts & Overrides, report column headers, and KPI summary card titles require native merchant review |
| `report_viewer.export_success`, `email_report.*` (D64) | `en.json`, `si.json`, `ta.json` | Draft Sinhala/Tamil EmailReportDialog labels, hints, SMTP readiness warnings, and retry/error messages require native merchant review |


## ⚠️ Verify on Windows

| Issue | What to verify | Result |
|---|---|---|
| #911 | Physical thermal print of duplicate receipt (SalesReceiptBuilder & RefundReceiptBuilder duplicate markers) | pending |
| #731 | Real printer matrix with Inventory Valuation & Tax Filing Summary: <br>• 58 mm thermal: [ ] Sinhala/Tamil [ ] UI responsive [ ] Cancel/offline error<br>• 80 mm thermal: [ ] Sinhala/Tamil [ ] UI responsive [ ] Cancel/offline error<br>• A4 laser/inkjet: [ ] Sinhala/Tamil [ ] UI responsive [ ] Cancel/offline error<br>• Microsoft Print to PDF: [ ] Sinhala/Tamil [ ] UI responsive [ ] Cancel/offline error | pending |
| #878 | Physical print-and-scan check of CODE128 receipt invoice barcode on 58 mm and 80 mm thermal printers | pending |
| #877 | Physical 58 mm thermal receipt print of wrapped Sinhala and Tamil lines (shop address, item names) | pending |
| #819 | Physical print of product labels on 50x30 mm, 40x25 mm, 58 mm receipt paper with Sinhala/Tamil text and real barcode scanning | pending |
| #824 | Physical print check of 58mm/80mm thermal warranty cards with cut and A4 PDF warranty certificates | pending |

## Handoff

Phase 10B.0–10B.4 and all remaining Phase 10B dispositions are complete and verified on `main`:
- `#942` presets and feature flags: PR `#1032` (`6478505`), verified closed.
- `#932` power-cut autosave: PR `#1034` (`bdc96ec`), verified closed.
- `#931` Price Board: PR `#1035` (`967a5b3`), verified closed.
- `#937` purchase-unit conversion: PR `#1037` (`69fd64a`), post-merge `main` CI run `44994304427` green, verified closed.
- `#926` expiry dates and batches with per-batch MRP: PR `#1039` merged via regular merge commit `d6879a42969a9aba0469819f6d3d08da266c25c7`, verified `CLOSED`.
  - Post-merge `main` CI run [`50091380060`](https://github.com/HMAHD/CB-POS/actions/runs/50091380060): `Code Quality & Linting` (`success`), `PostgreSQL Tests` (`success`), `Unit Tests` (`success`).
  - Post-merge `main` Documentation run [`50091380059`](https://github.com/HMAHD/CB-POS/actions/runs/50091380059): `success`.
- `#1043` (`U0-SETTINGS-001` hardware test timeout fix): PR `#1048` merged via regular merge commit `ad021bca4a13fddf8a3cfe27c38440f6833b9632`; post-merge `main` CI [`49355101248`](https://github.com/HMAHD/CB-POS/actions/runs/49355101248) and Docs [`49355101243`](https://github.com/HMAHD/CB-POS/actions/runs/49355101243) green; issue remains `OPEN` with `ready-for-human` pending physical printer/cash-drawer verification.
- D54 remaining 10B dispositions (`2026-12-14`): `#930`, `#933`, `#936`, `#941` verified `CLOSED`; `#943` updated with parked proposals (and inbound GRN serial inventory for `#933`).

Phase U Stage 1–3 prerequisites are landed on `main` @ `497bceb6caa1e20806bd82ac7cb32b66667cfea5` (`CI` [`50103688521`](https://github.com/HMAHD/CB-POS/actions/runs/50103688521) & `Documentation` [`50103688505`](https://github.com/HMAHD/CB-POS/actions/runs/50103688505) green):
- PR `#1049` (`ab470a9`): R1 `U0-SHELL-002` demo DB init/reset fix merged.
- PR `#1042` (`7964dfc`): Phase U.0 discovery, `RETROSPECTIVE_INTEGRITY_AUDIT.md`, and reconciled issue map merged; `#1041` verified closed.
- Dependabot PR `#1047` (`d11bac7`, `ruff-pre-commit` v0.17.7) & PR `#1046` (`497bceb`, `setup-uv` v10.4.2) merged. Dependabot PR `#1024` left unmerged (`tests/guardrails/test_legal_and_notices.py:85` checks literal `actions/checkout@v4`); ImgBot PR `#1036` left unmerged.
- Stage 3 backlog executed on GitHub (`#963`–`#975` updated, `#1050`–`#1059` created under Epic `#1040`).
- Stage 4 Batch 1 (`#963` Suppliers search & selection-aware actions + `#1050` shared `build_menu` ContextMenu icon builder & AST guardrail): PR [`#1060`](https://github.com/HMAHD/CB-POS/pull/1060) merged via regular merge commit `71fd953a80fdd1880fe3d23c3e75eba41fefb993`; post-merge `main` CI [`50118729452`](https://github.com/HMAHD/CB-POS/actions/runs/50118729452) `success`; `#963` and `#1050` verified `CLOSED`.
- Guardrail chore & Dependabot unblock: PR `#1061` (`test(guardrails): allow any actions/checkout major version`) merged at `3ffee4b80c8fcd571e3faaa7f7797458d44a1b19` (`CI` [`50120698642`](https://github.com/HMAHD/CB-POS/actions/runs/50120698642) `success`), followed by Dependabot PR [`#1024`](https://github.com/HMAHD/CB-POS/pull/1024) (`actions/checkout@v7` in `.github/workflows/release.yml`) merged at `21e9082b70d7275d366e156cae40ae8d82b3dfc8` (`CI` [`50122623968`](https://github.com/HMAHD/CB-POS/actions/runs/50122623968) `success`).
- Stage 4 Batch 2 (`#964` `PageHeader`/`DetailHeader` + `#965` `FormDialog`): PR [`#1062`](https://github.com/HMAHD/CB-POS/pull/1062) merged via regular merge commit `25c119f04ec14637469011f9b6b7140c30f7e92b`; post-merge `main` CI [`50220915317`](https://github.com/HMAHD/CB-POS/actions/runs/50220915317) `success`; `#964` and `#965` verified `CLOSED`.
- Stage 4 Batch 3 (`#966` `DateRangePicker`/`FilterBar`/calendar + `#972` Management & Settings header actions & 13px `tnum` clock): PR [`#1063`](https://github.com/HMAHD/CB-POS/pull/1063) merged via regular merge commit `0d3b962a1af6fbcee606d929bdfdbe4e3bcc121f`; post-merge `main` CI [`50225794080`](https://github.com/HMAHD/CB-POS/actions/runs/50225794080) `success`; `#966` and `#972` verified `CLOSED`.
- Stage 4 Batch 4 (`#974` semantic hex token migration & `test_no_raw_hex_in_ui.py` guardrail + `#956` zero inline `.setStyleSheet()` across 16 files + theme-aware `PurchaseView.btn_remove_line` and `WarrantyClaimsBoardView` icons/card transparency): PR [`#1064`](https://github.com/HMAHD/CB-POS/pull/1064) merged via regular merge commit `9450181d82d2ca9c1007a7e0ff7493f5fc597b14`; post-merge `main` CI [`50233669819`](https://github.com/HMAHD/CB-POS/actions/runs/50233669819) and Docs [`50233669762`](https://github.com/HMAHD/CB-POS/actions/runs/50233669762) `success`; `#974` and `#956` verified `CLOSED`.
- Stage 4 Batch 5 (`#1051` startup lazy `ManagementView` & `SettingsView` + `#1052` Management current-destination no-op re-activation + `#1053` Documents bounded polymorphic queries & single first load): PR [`#1065`](https://github.com/HMAHD/CB-POS/pull/1065) merged via regular merge commit `af7b042fb1e69028c4d5d668cb92790f1c6f1816`; post-merge `main` CI [`50239690467`](https://github.com/HMAHD/CB-POS/actions/runs/50239690467) and Docs [`50239690474`](https://github.com/HMAHD/CB-POS/actions/runs/50239690474) `success`; `#1051`, `#1052`, and `#1053` verified `CLOSED`.
- Stage 4 Batch 6 (`#1054` Sales Delete-to-Void shortcut & theme wordmark + `#1055` 2-row Inventory toolbar, SI/TA `ReceiptPreviewWidget` block height/margins, `common.actions` EN/SI/TA + `#1056` role-independent header Help & About + `Shift+F1`): PR [`#1066`](https://github.com/HMAHD/CB-POS/pull/1066) merged via regular merge commit `6d9a52d7` (`CI` `50246144529` green); `#1054`, `#1055`, and `#1056` verified `CLOSED`.
- Stage 4 Batch 10 (`#967` Purchase Orders screen + D17 Purchasing 4-tab structure): PR [`#1070`](https://github.com/HMAHD/CB-POS/pull/1070) merged via regular merge commit `4f3b44ae2e0ae207133f8a1c2de70d58b96ae89f`; post-merge `main` `CI` [`50283684666`](https://github.com/HMAHD/CB-POS/actions/runs/50283684666) and `Documentation` [`50283684821`](https://github.com/HMAHD/CB-POS/actions/runs/50283684821) `success`; `#967` verified `CLOSED`.
- Stage 4 Batch 11 (`#968` Narrowed focused New GRN form & 10-col table fit): PR [`#1071`](https://github.com/HMAHD/CB-POS/pull/1071) merged via regular merge commit `63569c7721e4fa5382c057488eb59b6a52fdfaba`; post-merge `main` `CI` [`50292745046`](https://github.com/HMAHD/CB-POS/actions/runs/50292745046) and `Documentation` [`50292744974`](https://github.com/HMAHD/CB-POS/actions/runs/50292744974) `success`; `#968` verified `CLOSED`.
- Stage 4 Batch 12 (`#969` `SupplierPaymentDialog` on `FormDialog` & `SupplierPayableService.record_payment` API): PR [`#1072`](https://github.com/HMAHD/CB-POS/pull/1072) merged via regular merge commit `0126b231a50108f70b83cd24c9ea50c1088df5a1`; post-merge `main` `CI` [`50304626516`](https://github.com/HMAHD/CB-POS/actions/runs/50304626516) and `Documentation` [`50304627433`](https://github.com/HMAHD/CB-POS/actions/runs/50304627433) `success`; `#969` verified `CLOSED`.
- Stage 4 Batch 13 (`#970` Payables list & ledger on `PageHeader`/`DetailHeader` with neutral totals): PR [`#1073`](https://github.com/HMAHD/CB-POS/pull/1073) merged via regular merge commit `a6fd58f2841acf93f9dc91872fd5a38d9ed2f78b`; post-merge `main` `CI` [`50314768031`](https://github.com/HMAHD/CB-POS/actions/runs/50314768031) and `Documentation` [`50314768319`](https://github.com/HMAHD/CB-POS/actions/runs/50314768319) `success`; `#970` verified `CLOSED`.
- Stage 4 Batch 14 (`#971` Stock Control section + supplier-grouped Reorder & multi-PO split): PR [`#1074`](https://github.com/HMAHD/CB-POS/pull/1074) merged via regular merge commit `36a2ab9558460c300cde44e59311c1f8087fa622`; post-merge `main` `CI` [`50325450324`](https://github.com/HMAHD/CB-POS/actions/runs/50325450324) and `Documentation` [`50325450329`](https://github.com/HMAHD/CB-POS/actions/runs/50325450329) `success`; `#971` verified `CLOSED`.
- Stage 4 Batch 15 (`#973` Dashboard `DateRangePicker` auto-reload via `_PeriodicWorker` + stacked wrapped panel titles + Light bar-label contrast): PR [`#1075`](https://github.com/HMAHD/CB-POS/pull/1075) merged via regular merge commit `148c50acb139ca47657b9f9ef700ad9583fdc4d2`; post-merge `main` `CI` [`50334562686`](https://github.com/HMAHD/CB-POS/actions/runs/50334562686) and `Documentation` [`50334562530`](https://github.com/HMAHD/CB-POS/actions/runs/50334562530) `success`; `#973` verified `CLOSED`.
- Stage 4 Batch 16 (`#975` / `#950` Reports hardening: `_WrappingNavButton` Tamil wrapping + literal `&`, `#950` FlowLayout & KPI 1024px wrap + removal of all 10 strict xfails, `Decimal` guardrail `ALLOWED_LEGACY_FILES = set()`, localized filters/months/quarters, aligned `#ReportTotalsView` & generation guard): PR [`#1076`](https://github.com/HMAHD/CB-POS/pull/1076) merged via regular merge commit `2125eb6a1b5c5e7a6792bf63739a7a2bff79ef30`; post-merge `main` `CI` [`50345117972`](https://github.com/HMAHD/CB-POS/actions/runs/50345117972) and `Documentation` [`50345117952`](https://github.com/HMAHD/CB-POS/actions/runs/50345117952) `success`; `#975` and `#950` verified `CLOSED`.
- **Phase U Exit Gate verified (`2125eb6a`):** all approved Stage 3/4 issues (`#963`–`#975`, `#1050`–`#1059`, `#1041`, `#950`, `#956`) verified `CLOSED`; `0 xfail` markers remaining across `tests/`; guardrails, `validate_translations.py --strict`, and Sphinx docs green. Remaining human-only verification before public release: `#1043` physical printer/cash drawer, `#911`, `#731`, `#878`, `#877`, `#819`, `#824` Windows hardware printing, `#814`/`#817` statutory & legal review, Windows/DPI scaling, live PostgreSQL/LAN runtime, and native Sinhala/Tamil merchant review.
- **Phase U2 diagnosed & planned (`2026-12-19`):** Root causes verified across all 12 post-Phase-U owner findings (`#1078`–`#1086`) and recorded in [`docs/remediation/phases/phase-U2-post-u-stabilization-polish.md`](phases/phase-U2-post-u-stabilization-polish.md) with decisions `D55`–`D58` in [`DECISIONS.md`](DECISIONS.md).
- **EGM Goldfish Audit completed (`2026-12-24`):** Parallel `egm-codebase-details`, `egm-design`, and `egm-implementation-readiness` reviews audited Batch U2.1 (`#1078`–`#1080`) and Batches U2.2–U2.5 (`#1081`–`#1086`). All Batch U2.1 code findings (local SQLite error classification, `sync_id_map`/`warranties` migration guards, `ModalDimmer` spontaneous-show guard, `DocumentPage.validate(force=True)`, reverting inverted `DEFER_LABEL_EQUALIZE`, `ReceiptPage.load()` timer stop, `switch_page` single `_ensure_tool`, `aboutToQuit` logo cache cleanup) landed in `964512e9`. All 4 spec blockers across U2.2–U2.5 (`D56` transactional evidence predicates + `serial_tracking` + `WarrantyService`/live-refresh/`sync_apply_service`, `D57` WCAG AA `#198754` banning `#16A34A` + all 7 QSS selectors & icon callers + `main_window.py:116`, `#1085` `UnitService.set_active` fail-closed + `CrudDetailCard`, `#1086` `WarrantyClaimsBoardView` modal + `CreditBookView` `DetailHeader` + `test_management_screens_page_header.py`) are resolved in `DECISIONS.md` and `phase-U2-post-u-stabilization-polish.md`.

