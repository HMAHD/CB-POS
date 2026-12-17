# Phase U Issues Summary

> **Status:** U.0 discovery and integrity audit complete for #1041, awaiting owner approval of the final issue map and PR `#1049` / PR `#1042`. No broad Phase U product-code implementation is authorized yet.
> **Baselines:** final Phase 10B `main` `e6bb35c` (`e6bb35c786fdfa89269031c6804b4a40b1843229`, post-merge `CI` [`50094102042`](https://github.com/HMAHD/CB-POS/actions/runs/50094102042) & `Documentation` [`50094102298`](https://github.com/HMAHD/CB-POS/actions/runs/50094102298) `success`); final product merge `d6879a4` (PR `#1039`, `CI` [`50091380060`](https://github.com/HMAHD/CB-POS/actions/runs/50091380060) `success`); hardware fix `ad021bc` (PR `#1048`); provisional discovery baseline `69fd64a`.

## Current evidence

| Area | Status | Evidence |
|---|---|---|
| Surface/navigation inventory | complete (`e6bb35c` delta verified) | `UI_SURFACE_INVENTORY.md` + `evidence/ui_inventory.json` — all 167 Python modules (145 class-bearing, 209 top-level classes, 22 helper-only) classified once with concrete caller/lifecycle evidence |
| Architecture/ownership map | complete (`e6bb35c` delta verified) | `UI_ARCHITECTURE_MAP.md` + per-screen issue files — shell, permissions, lifecycle, Help/About, updates, hardware (`U0-SETTINGS-001` fixed in PR `#1048`), `#926` modal/worker additions, and all ten ≥1,000-line clusters |
| Journey audit | complete (`e6bb35c` delta verified) | `JOURNEY_AUDIT.md` + `evidence/journey_audit.json` + contact sheet — 16/16 journeys have terminal status, 50 real-widget checkpoints at 1366×768, focused UI/batch/worker tests pass; hardware/Windows/live PG remain blocked |
| Dark/light + EN/SI/TA visual audit | complete (`e6bb35c` delta verified) | `VISUAL_AUDIT.md` + `evidence/screenshot_manifest.json` + 150 stable-name PNGs (131 pass, 19 finding) plus 36 `#926` Phase 10B.4 screenshots (`p10b_b4_*.png`); Windows DPI scaling remains required |
| Measured performance baseline | complete (`e6bb35c` delta + deterministic CI fix) | `PERFORMANCE_BASELINE.md` + `evidence/performance_baseline.json` — 41 rows (`1 warmup + 10 samples`), deterministic `measure_event_loop` fix in `scripts/measure_phase_u_ui.py` |
| Existing audit + #963–#975 reconciliation | complete (`e6bb35c` delta verified) | `ISSUE_RECONCILIATION.md` + updated `../UI_SYSTEM_AUDIT.md` and `../phases/phase-U-ui-system.md` — all 31 historical findings and 13 open issues `#963`–`#975` have exact dispositions, dependencies, and acceptance criteria |
| Retrospective integrity audit | complete (`e6bb35c`) | `RETROSPECTIVE_INTEGRITY_AUDIT.md` — all 11 core integrity boundaries audited; **0 unresolved R1s** once CI-green PR `#1049` (`U0-SHELL-002`) merges |
| Owner-approved implementation map | ready for owner approval | Gate ready: PR `#1049` CI green (`fix/phase-u-demo-seed-reset`, `77257f3`), Draft PR `#1042` ready for review/approval before editing GitHub `#963`–`#975` |

## Findings

Fifteen evidence-backed UI/U.0 findings are catalogued against `e6bb35c` (`1` R1 fixed in CI-green open PR `#1049`; `10` R2 with `U0-SETTINGS-001` merged in PR `#1048` and `9` surviving open; `4` R3 surviving open). File length remains an inventory signal only.

| Severity | Catalogued | Resolved / Fixed | Surviving Open |
|---|---:|---:|---:|
| R1 release/data-integrity blocker | 1 | 1 (PR `#1049` CI green, pending merge approval) | 0 (after `#1049` merge) |
| R2 important correctness/recovery | 10 | 1 (`U0-SETTINGS-001` merged in PR `#1048`; `#1043` `ready-for-human`) | 9 |
| R3 evidence gap/maintainability | 4 | 0 | 4 |

| ID | Risk | Surface | Finding | Evidence |
|---|---|---|---|---|
| U0-SHELL-002 | R1 *(fixed PR `#1049`)* | First-run / Demo setup | Fresh demo initialization fails on duplicate feature flags; repeat reset fails while dropping warranty tables. **Fixed in CI-green PR `#1049` (`77257f3`), awaiting merge approval** | `issues/shell_support_issues.md` + `JOURNEY_AUDIT.md` + `RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| U0-SETTINGS-001 | R2 *(merged PR `#1048`)* | Admin Tools / Hardware | The 15-second timeout re-enabled a hardware-test action while its worker still ran. **Merged in PR `#1048` (`ad021bc`); `#1043` remains `ready-for-human` for hardware** | `issues/settings_issues.md` |
| U0-SETTINGS-002 | R2 | Settings / Network | Connection, schema, migration, and PIN operations run synchronously on the Qt UI thread | `issues/settings_issues.md` |
| U0-SALES-001 | R2 | Sales / Checkout | Normal payment and Quick Pay commit the database transaction synchronously on the Qt UI thread | `issues/sales_issues.md` |
| U0-SALES-002 | R2 | Sales / Keyboard flow | The advertised Delete-to-Void shortcut does not fire while the normal barcode/search field owns focus | `issues/sales_issues.md` + `evidence/j05_delete_shortcut_focus.png` |
| U0-PURCHASE-001 | R2 | Purchasing | Tab loads, payable search, and GRN receipt run database work synchronously on the Qt UI thread | `issues/purchasing_issues.md` |
| U0-SHELL-003 | R2 | Startup / Shell | `MainWindow` eagerly constructs Management and all Settings pages before Login; local median construction is 2495.992 ms | `issues/shell_support_issues.md` + `PERFORMANCE_BASELINE.md` |
| U0-DOCUMENTS-001 | R2 | Documents | First entry executes 124 SQL statements; 50-row reloads execute 62 because polymorphic/relationship loads fan out per row | `issues/documents_issues.md` + `PERFORMANCE_BASELINE.md` |
| U0-INVENTORY-001 | R2 | Inventory | Sinhala and Tamil toolbar labels collapse product search to an ellipsis-sized control in both themes | `issues/inventory_stock_issues.md` + `VISUAL_AUDIT.md` |
| U0-REPORTS-001 | R2 | Reports | Long Tamil report names are hard-clipped in the selector in both themes | `issues/dashboard_reports_issues.md` + `VISUAL_AUDIT.md` |
| U0-SETTINGS-003 | R2 | Settings / Receipts | Sinhala and Tamil receipt-preview item and amount rows overlap in both themes | `issues/settings_issues.md` + `VISUAL_AUDIT.md` |
| U0-SHELL-001 | R3 | Shell / Support | Global About/support is exposed only through the Sales side menu; a Settings move must preserve access for roles without Settings permission and keep Sales F1 | `issues/shell_support_issues.md` |
| U0-SALES-003 | R3 | Sales / Branding | The white Sales wordmark loses contrast against the light header in all three languages | `issues/sales_issues.md` + `VISUAL_AUDIT.md` |
| U0-WARRANTY-001 | R3 | Warranty Policies | The action-column heading exposes the raw `common.actions` translation key in every language and theme | `issues/warranty_issues.md` + `VISUAL_AUDIT.md` |
| U0-SHARED-001 | R3 | Management lifecycle | Clicking an already-current Management destination dispatches `on_activated()` and repeats avoidable SQL reloads | `issues/shared_ui_issues.md` + `PERFORMANCE_BASELINE.md` |

## Owner concerns tracker

| Concern | Status |
|---|---|
| Large view responsibilities | all ten ≥1,000-line candidates (`DashboardView` remains `994` lines) mapped at `e6bb35c`; performance baseline adds measured startup/activation/query evidence; extraction constrained by `RETROSPECTIVE_INTEGRITY_AUDIT.md` and `ISSUE_RECONCILIATION.md` |
| Full-product workflow and recovery UX | all 16 required journeys have terminal status: 50 real-widget checkpoints, 229 focused UI tests, two journey findings, and four environment-specific blocked boundaries recorded in `JOURNEY_AUDIT.md` |
| Scattered ownership | shell and all file-level feature ownership/lifecycle classified; all ten oversized responsibility clusters have uniform contracts in `UI_ARCHITECTURE_MAP.md` |
| Opaque/mismatched text backgrounds | all 150 primary-state cells reviewed; no recurring opaque/mismatched-background root cause observed, while five distinct visual/localization findings were recorded |
| Duplicate update/hardware checks | traced: multiple entry points share existing controller/service/worker seams; Admin Tools timeout overlap fixed in PR `#1048` (`#1043` hardware check remains human-only) |
| Help/About placement with contextual F1 help | traced: global support is Sales-menu-only; preserve permission-independent access and Sales F1 when dispositioned |

## Reconciled issue map proposal (`e6bb35c`)

`ISSUE_RECONCILIATION.md` revalidates all 31 historical findings and all 13 open issues `#963`–`#975` against final Phase 10B `main` `e6bb35c` (`d6879a4`):

- historical findings: 6 `already-fixed`, 16 `merge`, 5 `retain`, 2 `split`, 1 `replace`, and 1 `reject`;
- existing issues `#963`–`#975`: 7 `retain`, 3 `split`, and 3 `replace`;
- the historical one-root-cause premise is replaced by eleven current root-cause groups plus the 9 surviving UI R2s (`U0-SETTINGS-002`, `U0-SALES-001`, `U0-SALES-002`, `U0-PURCHASE-001`, `U0-SHELL-003`, `U0-DOCUMENTS-001`, `U0-INVENTORY-001`, `U0-REPORTS-001`, `U0-SETTINGS-003`) and 4 UI R3s (`U0-SHELL-001`, `U0-SALES-003`, `U0-WARRANTY-001`, `U0-SHARED-001`);
- historical `ready-for-agent` labels do not authorize implementation under D42 until owner approval.

These dispositions are complete and evidence-backed; GitHub issue edits, replacement issue creations, and closures wait for explicit owner approval.
