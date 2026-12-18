# UI System Audit — Purchasing, Stock, Dashboard, Reports and Cross-Cutting Design

**Date:** 2026-10-29 · **Source:** owner's screenshots and notes, traced to code on `main` @ `5a45f5b`.
**U.0 revalidation:** 2026-11-24 against `69fd64a`, delta-verified against final Phase 10B `main` `e6bb35c` (`d6879a4`, PR `#1039`; `ad021bc`, PR `#1048`), and reconciled after Phase U Stage 4 completion on `main` @ `2125eb6a` (PR `#1076`). Detailed discovery evidence and `RETROSPECTIVE_INTEGRITY_AUDIT.md` are in `phase-u/ISSUE_RECONCILIATION.md`.
**Status:** Phase U Stage 4 complete (`#1041` and all owner-approved Stage 3/4 items merged and verified closed on GitHub; `#1043` remains open with `ready-for-human` for physical printer/cash-drawer verification). D16–D20 and D37–D42 remain locked.

## The historical root-cause hypothesis

The October audit attributed the screenshots to one missing **design system layer** between screens and Qt. Current evidence makes that premise historical rather than universal: QSS tokens, activation, table-column helpers, shared empty states, and the report registry/viewer now exist, while several screens still build one-off headers, filters, menus, dialogs, and colours. The original observations were:
- the same thing looks different on every screen;
- one fix doesn't fix anything else;
- every new screen adds new variations.

Evidence:
- 172 distinct hex colours in `dark.qss`, 150 in `light.qss`, and 176 hard-coded hex values in 36 Python UI files;
- one-off title styles;
- 11 hand-rolled date filters;
- 11 context menus, only 1 with icons;
- 21 screens with no shared "load when shown" behaviour.

## Findings

### A. Purchasing → Suppliers (screenshot 1)

| # | Problem | Root cause (code) |
|---|---|---|
| A1 | Columns are squeezed to the left with "Munchee …" truncation, and a large empty area sits to the right | The column resize modes are set on an empty header (`purchase_view.py:291`). `load_suppliers` then calls `setModel(...)` (`:641`) on every refresh, and the new model's sections fall back to defaults. Configuration runs before the data exists |
| A2 | Grey gutter on the left of the table | The vertical (row-number) header isn't hidden |
| A3 | Internal database **ID** shown as the first column | IDs mean nothing to a shop owner. Show the supplier code or name |
| A4 | No search or filter on the supplier list, and no double-click-to-edit | Table built by hand; no shared table component |
| A5 | Edit and Deactivate are always enabled; Deactivate is a solid red primary-size button | No selection-aware action state. The destructive action gets the same weight as Add |

### B. Purchasing → New GRN (screenshot 2)

| # | Problem | Root cause |
|---|---|---|
| B1 | Form looks unstructured: labels of different widths, a giant Ref # field, Date squeezed to the right, Supplier, Ref and Date crammed into one row | Hand-built `QHBoxLayout` rows instead of a form grid or section layout |
| B2 | The Date field shows tiny spin arrows, with no calendar | `QDateEdit` without `setCalendarPopup(True)`; no shared date input |
| B3 | **"Receive against Order" has no workflow behind it.** A Purchase Order can only be created from Reorder, for one supplier (`reorder_view.py:181-233`). There is **no Purchase Orders screen** to create, view, edit, send, print or cancel a PO, and the GRN dropdown (`purchase_view.py:341, 818-822`) only lists document numbers | The PO lifecycle exists in the service (`PurchaseOrderService.create_purchase_order`, `get_open_orders`) but has no UI |
| B4 | New GRN is a tab next to lists, so it reads as "a place" instead of "an action" | Information architecture: creating a document should be an action launched from the GRN list |

### C. Purchasing → Payables and the Make Supplier Payment dialog (screenshot 3)

| # | Problem | Root cause |
|---|---|---|
| C1 | The "Supplier Payables" title is 22 px **bold cyan**, a style used nowhere else | One-off QSS rules `QLabel#CreditPageTitle, QLabel#PayablePageTitle` (`dark.qss:3846`). The shared `PageHeader` widget exists but only 1 file uses it (most page headers were removed in 0e94b07) |
| C2 | The supplier ledger header looks improvised: a "< Back to Suppliers" text link, a grey card, a red "Payable", stray phone and "Last Payment" text, solid cyan buttons | No shared "detail page header" (title, key figures, actions) |
| C3 | Ledger columns cluster: Date and Type on the left, Debit, Credit and Balance far right, with a wide empty middle | The description/doc column doesn't stretch; per-table column config |
| C4 | Footer totals in red and green text | Semantic colour used for plain figures. Red should mean "problem", not "purchases" |
| C5 | Dialog title shown twice (window title bar and body heading) | The dialog adds its own title label (`supplier_payment_dialog.py:53`) on top of `setWindowTitle` |
| C6 | Method combo is narrow while the other fields are full width; "Pay Full" is a cyan accent button unlike any other secondary action | Hand-built form rows and button styles |
| C7 | The footer is hand-rolled (`:145`), with two equally weighted big buttons | Doesn't use `make_dialog_footer`, the standard footer |
| C8 | No payment date (always "now"), no "balance after payment" preview, no warning when paying more than outstanding, and the Reference field doesn't change with the method (cheque number vs transfer reference) | Missing form behaviour |
| C9 | Methods are filtered by **name** ("excluding Credit") | The same name-matching bug class as Phase 3A; use the payment-method kind |

### D. Stock Take and Reorder

| # | Problem |
|---|---|
| D1 | Stock Take and Reorder are separate sidebar entries, though both are "keep stock right" tasks. The owner wants them under one section, with Stock Take renamed to match what it does (counting) |
| D2 | Reorder lists low-stock items with **no context menu and no row actions**. The only action is "Create Purchase Order", which fails with "Select items from a single supplier…", a rule the screen never explains before the click (prevent, don't error: §0.7) |
| D3 | Phase 4 #864 already specifies grouping by supplier and "one PO per supplier"; the UI should present it that way from the start |

### E. Cross-cutting behaviour

| # | Problem | Root cause |
|---|---|---|
| E1 | **Data appears only after pressing Refresh** | Management views are created once and cached (`management_view.py:_get_or_create_view`). `switch_tab` (`:227-233`) only changes the visible page; views get no "activated" call. 21 views have load methods and no reload-on-show |
| E2 | Context menus have no icons (1 of 11 has) | No shared menu builder |
| E3 | Colours everywhere | No token layer: hex values in QSS and Python |
| E4 | Some labels show a dark background on light or themed surfaces | Labels inherit a non-transparent background from broad QSS rules; there's no "text on surface" rule |
| E5 | Date/time filters differ on every screen | The shared `DateRangePicker` is used in only 3 files; 11 others build their own |

### F. Header and Dashboard

| # | Problem |
|---|---|
| F1 | "POS / Sales" is a solid **green** button found nowhere else; Logout is a red outline. The header has no consistent button language (`#ManagementHeaderPosBtn`, `#ManagementHeaderLogoutBtn`) |
| F2 | Date and time are hard to read: low contrast, small |
| F3 | Dashboard date filter does nothing until Refresh is pressed. The From/To edits only constrain each other (`dashboard_view.py:310-311`); data reloads only on `btn_refresh` |
| F4 | The calendar popup is cramped and shows few numbers: the default `QCalendarWidget`, unstyled and unsized |

### G. Reports (`docs/remediation/report_enhace.md`)

The **architecture** in that document is right and should be adopted:
- a declarative report registry (`ReportDefinition`, `ColumnDef`, `KpiDef`, `FilterConfig`);
- one hub (card grid) plus one viewer;
- one table model (`QAbstractTableModel`, never `QTableWidget`);
- one query controller off the UI thread, with request-id cancellation;
- one PDF engine and one Excel exporter;
- a pinned totals row;
- KPIs that follow the filtered rows.

What must **not** be taken from it, because it conflicts with locked rules:
- **Its colour tokens** (`#16191D`…). Use the system tokens (§H).
- **`float()` in `format_cell_value`.** Money must use `Decimal` and `round_money` (D4).
- **Helvetica in the PDF.** It can't render Sinhala or Tamil. Use the Noto fonts with shaping (Phase 7 #806).
- **The `cb_pos/modules/...` paths.** The repo uses `cbpos/core/reports/` (definitions) and `cbpos/ui/views/reports/`.
- **Favourites in `QSettings`.** Reuse the existing favourites (#542).
- **The "CeyByte.com" spelling.** Branding is "CB POS · ceybyte.com" (§0.2).
- **Hard-coded English labels.** Everything goes through `_t()`.

Related open bugs that this rebuild should close: #950 (filter bar layout), #806, #843–#845, #880.

## Proposed foundation (H): a design system layer

1. **Tokens.** One file of named tokens per theme: surfaces 0–3, text primary/secondary/muted, border, accent, success, warning, danger, info, focus, and spacing and radius steps. `dark.qss` and `light.qss` reference **only** tokens through the existing `{{TOKEN}}` template mechanism. A guardrail bans hex outside the tokens file (QSS and Python).
2. **Components** (`cbpos/ui/components/`), each styled once:
   - `PageHeader`: title, optional subtitle and key figures, plus an action area.
   - `ActionBar`: buttons in the primary, secondary, ghost and danger variants, selection-aware.
   - `DataTable`: `QTableView` plus a column spec (format, alignment, stretch), with search, empty, loading and error states, a context menu with icons and shortcuts, double-click to open, hidden row header and persisted widths.
   - `FilterBar`: search, a `DateRangeFilter` with presets, and dropdowns. It emits one `FilterState`, and the same component is used by the dashboard, reports, documents and ledgers.
   - `KpiStrip`.
   - `FormDialog`: header, a two-column form grid, and the standard footer.
   - `EntityPicker`: a searchable combo.
   - `StatusPill`.
   - `ContextMenu` builder: icon, label, shortcut and permission per action.
3. **View lifecycle contract.** Every management view implements `on_activated()`. `ManagementView.switch_tab` and inner tab widgets call it. A view reloads if it is stale; a change signal such as "suppliers changed" marks dependent views stale.
4. **Information architecture.**
   - Purchasing tabs: **Suppliers | Purchase Orders (new) | Goods Received | Payables**. New PO and New GRN are actions with focused forms, and a GRN can be started from a PO.
   - The sidebar gets one **Stock Control** section with tabs **Reorder | Stock Count | Adjustments**. Adjustments comes from Phase 4 #794.
5. **Guardrails** to keep it consistent:
   - no hex outside the tokens file;
   - no `QTableWidget` in new code;
   - every management view implements `on_activated`;
   - every `QMenu` action has an icon;
   - every dialog uses the standard footer.

## Decisions (filled in from the owner's answers)

_The owner's 2026-10-29 answers are recorded as D16–D20 in `DECISIONS.md`. U.0 must not reopen those locked decisions without new evidence and Stop & Ask._

## Final Phase U reconciliation

All 31 historical findings are closed at their owner-approved Phase U dispositions (merged PR numbers and verification details recorded in `PROGRESS.md` and `phases/phase-U-ui-system.md`):

| Finding | Approved disposition | Issue / PR | Resolution summary |
|---|---|---|---|
| A1 | already-fixed | `#961` / PR `#962` | Column-layout helper `configure_table_columns` after `setModel` (`CLOSED`) |
| A2 | already-fixed | `#961` / PR `#962` | Vertical row-number header hidden (`CLOSED`) |
| A3 | already-fixed | `#961` / PR `#962` | Internal database ID hidden on supplier table (`CLOSED`) |
| A4 | split | `#963` / PR `#1060` | Preserved double-click; added in-memory supplier search (`CLOSED`) |
| A5 | merge | `#963` / PR `#1060` | Selection-aware Edit/Deactivate with secondary destructive weight (`CLOSED`) |
| B1 | merge | `#965` / PR `#1062` & `#968` / PR `#1071` | Responsive `FormDialog` / 2-to-1 col `FormCard` header (`CLOSED`) |
| B2 | already-fixed | `#895` / PR `#996` & `#966` / PR `#1063` | Shared `configure_calendar_popup` + wheel guard (`CLOSED`) |
| B3 | retain | `#967` / PR `#1070` | Purchase Orders tab, lifecycle (`Draft`→`Cancelled`), and receive-to-GRN flow (`CLOSED`) |
| B4 | merge | `#967` / PR `#1070` & `#968` / PR `#1071` | D17 4-tab Purchasing layout with focused New GRN action (`CLOSED`) |
| C1 | merge | `#964` / PR `#1062` & `#970` / PR `#1073` | Shared `PageHeader` list header; removed `#PayablePageTitle`/`#CreditPageTitle` (`CLOSED`) |
| C2 | merge | `#964` / PR `#1062` & `#970` / PR `#1073` | Shared `DetailHeader` on Supplier Ledger (`CLOSED`) |
| C3 | already-fixed | commit `0aff6b37` & `#970` / PR `#1073` | Description/doc column stretches cleanly on Payables ledger (`CLOSED`) |
| C4 | merge | `#970` / PR `#1073` | Neutral totals row (`#PayableLedgerTotal`) with danger semantic restricted to `payable > 0` (`CLOSED`) |
| C5 | merge | `#965` / PR `#1062` & `#969` / PR `#1072` | Single window-title dialog header via `FormDialog` (`CLOSED`) |
| C6 | merge | `#965` / PR `#1062` & `#969` / PR `#1072` | Uniform grid fields + link-styled Pay Full action (`CLOSED`) |
| C7 | merge | `#965` / PR `#1062` & `#969` / PR `#1072` | Standard `make_dialog_footer` with primary/cancel weighting (`CLOSED`) |
| C8 | retain | `#969` / PR `#1072` | Payment date, live after-payment preview, overpay warning, method-aware ref (`CLOSED`) |
| C9 | merge | `#969` / PR `#1072` | Eligible payment methods filtered by `PaymentMethodKind` (`CLOSED`) |
| D1 | merge | `#971` / PR `#1074` | Unified Stock Control sidebar entry (`Reorder \| Stock Count \| Adjustments`) (`CLOSED`) |
| D2 | merge | `#971` / PR `#1074` & `#967` / PR `#1070` | Supplier-grouped `ReorderView` with row actions & prefilled PO creation (`CLOSED`) |
| D3 | merge | `#971` / PR `#1074` & `#967` / PR `#1070` | Mixed-supplier selection splits cleanly into one PO per supplier (`CLOSED`) |
| E1 | already-fixed | `#959` / PR `#960` | Shared `Activatable.on_activated` contract enforced by `test_view_activation.py` (`CLOSED`) |
| E2 | merge | `#1050` / PR `#1060` | Shared `build_menu` (`MenuAction`) + AST `QMenu.addAction` icon guardrail (`CLOSED`) |
| E3 | split | `#974` + `#956` / PR `#1064` | Zero inline `.setStyleSheet()`, theme tokens, and zero-regression Python hex guardrail (`CLOSED`) |
| E4 | reject | `#972` / PR `#1063` | No recurring opaque-label defect in U.0 matrix; broad `QLabel` rewrite rejected |
| E5 | merge | `#966` / PR `#1063` | Extended `DateRangePicker` half-open `[start, end_exclusive)` + shared `FilterBar` (`CLOSED`) |
| F1 | retain | `#972` / PR `#1063` | Semantic `primary` POS/Sales & `secondary` Logout with danger icon (`CLOSED`) |
| F2 | retain | `#972` / PR `#1063` | `>= 13px` tabular-numeral header clock (`CLOSED`) |
| F3 | retain | `#973` / PR `#1075` | `DashboardView` `DateRangePicker` debounced `_PeriodicWorker` auto-reload (`CLOSED`) |
| F4 | merge | `#966` / PR `#1063` | Shared styled `configure_calendar_popup` across pickers (`CLOSED`) |
| G | replace | `#975` & `#950` / PR `#1076` | Hardened `ReportRegistry`/`ReportViewer`/`PandasModel`: `_WrappingNavButton`, FlowLayout `#950` fix, `Decimal` guardrail `ALLOWED_LEGACY_FILES = set()`, i18n filters, aligned pinned totals row (`CLOSED`) |
