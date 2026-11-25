# Phase U Issues Summary

> **Status:** U.0 inventory in progress for #1041. No product-code implementation is authorized.
> **Baselines:** product code `69fd64a`; Phase U record `504df7f`. Final Phase 10B delta is still required.

## Current evidence

| Area | Status | Evidence |
|---|---|---|
| Surface/navigation inventory | complete at provisional baseline | `UI_SURFACE_INVENTORY.md` + `evidence/ui_inventory.json` — all 165 Python modules classified exactly once with concrete caller/lifecycle evidence; final Phase 10B delta remains required |
| Architecture/ownership map | complete at provisional baseline | `UI_ARCHITECTURE_MAP.md` + per-screen issue files — shell, permissions, lifecycle, Help/About, updates, hardware, all file-level owners/callers, and uniform responsibility-cluster contracts for all ten ≥1,000-line candidates; final Phase 10B delta remains required |
| Journey audit | complete at provisional baseline | `JOURNEY_AUDIT.md` + `evidence/journey_audit.json` + contact sheet — 16/16 journeys have terminal status, 50 real-widget checkpoints at 1366×768, 229 focused UI tests passed, and absent hardware/OS/network boundaries remain explicitly blocked |
| Dark/light + EN/SI/TA visual audit | complete at provisional baseline | `VISUAL_AUDIT.md` + `evidence/screenshot_manifest.json` + 150 stable-name PNGs — 25 surfaces × 6 combinations at 1366×768; 131 pass, 19 finding, 0 blocked, 0 pending; final Windows/display-scale walkthrough remains required |
| Measured performance baseline | complete at provisional baseline | `PERFORMANCE_BASELINE.md` + `evidence/performance_baseline.json` — 41 rows with 1 warmup + 10 samples; construction, 12 Management first/repeat paths, query counts, report/worker lifetimes, safe-double stall models, and environment limits |
| Existing audit + #963–#975 reconciliation | complete at provisional baseline | `ISSUE_RECONCILIATION.md` + updated `../UI_SYSTEM_AUDIT.md` and `../phases/phase-U-ui-system.md` — all 31 historical findings and 13 open issues appear exactly once with current evidence, root group, disposition, dependencies, acceptance criteria, and owner-decision need |
| Retrospective integrity audit | todo | — |
| Owner-approved implementation map | blocked | waits for complete evidence and final Phase 10B delta |

## Findings

Fifteen evidence-backed findings are recorded. File length remains an inventory signal only.

| Severity | Count |
|---|---:|
| R1 release/data-integrity blocker | 1 |
| R2 important correctness/recovery | 10 |
| R3 evidence gap/maintainability | 4 |

| ID | Risk | Surface | Finding | Evidence |
|---|---|---|---|---|
| U0-SHELL-002 | R1 | First-run / Demo setup | Fresh demo initialization fails on duplicate feature flags; repeat reset fails while dropping warranty tables | `issues/shell_support_issues.md` + `JOURNEY_AUDIT.md` |
| U0-SETTINGS-001 | R2 | Admin Tools / Hardware | The 15-second timeout re-enables a hardware-test action while its worker still runs, allowing overlapping device operations | `issues/settings_issues.md` |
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
| Large view responsibilities | all ten ≥1,000-line candidates mapped; performance baseline adds measured startup/activation/query evidence, including 124-query Documents first entry and eager Settings construction; extraction decisions still wait for integrity evidence |
| Full-product workflow and recovery UX | all 16 required journeys have terminal status: 50 real-widget checkpoints, 229 focused UI tests, two journey findings, and four environment-specific blocked boundaries recorded in `JOURNEY_AUDIT.md` |
| Scattered ownership | shell and all file-level feature ownership/lifecycle classified; all ten oversized responsibility clusters have uniform contracts in `UI_ARCHITECTURE_MAP.md` |
| Opaque/mismatched text backgrounds | all 150 primary-state cells reviewed; no recurring opaque/mismatched-background root cause observed, while five distinct visual/localization findings were recorded |
| Duplicate update/hardware checks | traced: multiple entry points share existing controller/service/worker seams; one Admin Tools worker-timeout defect recorded |
| Help/About placement with contextual F1 help | traced: global support is Sales-menu-only; preserve permission-independent access and Sales F1 when dispositioned |

## Provisional issue reconciliation

`ISSUE_RECONCILIATION.md` revalidates all 31 historical findings and all 13 open issues #963–#975 against product baseline `69fd64a`:

- historical findings: 6 already-fixed, 16 merge, 5 retain, 2 split, 1 replace, and 1 reject;
- existing issues: 7 retain, 3 split, and 3 replace;
- the historical one-root-cause premise is replaced by eleven current root-cause groups;
- `ready-for-agent` labels remain historical and do not authorize work under D42.

These are evidence-backed proposals, not approved GitHub changes. No issue will be edited, closed, split, or created until Tasks 8–10, the final Phase 10B delta, and owner approval are complete.
