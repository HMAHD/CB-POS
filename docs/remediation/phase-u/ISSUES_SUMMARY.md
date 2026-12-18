# Phase U Issues Summary

> **Status:** Phase U Stage 4 complete on `main` @ `2125eb6a` (PR `#1076`). All 15 U.0 findings, `#1041`, and all approved Stage 3/4 backlog items (`#963`–`#975`, `#1050`–`#1059`, `#950`, `#956`) have reached their approved dispositions (`#1043` remains open with `ready-for-human` pending physical printer/cash-drawer verification).
> **Baselines:** Final Phase U code `main` `2125eb6a` (`2125eb6a1b5c5e7a6792bf63739a7a2bff79ef30`, PR `#1076`, post-merge `CI` [`50345117972`](https://github.com/HMAHD/CB-POS/actions/runs/50345117972) & `Documentation` [`50345117952`](https://github.com/HMAHD/CB-POS/actions/runs/50345117952) `success`); Phase 10B exit `e6bb35c` (`e6bb35c786fdfa89269031c6804b4a40b1843229`, post-merge `CI` [`50094102042`](https://github.com/HMAHD/CB-POS/actions/runs/50094102042) `success`); hardware fix `ad021bc` (PR `#1048`); provisional discovery baseline `69fd64a`.

## Current evidence

| Area | Status | Evidence |
|---|---|---|
| Surface/navigation inventory | complete (`e6bb35c` delta verified) | `UI_SURFACE_INVENTORY.md` + `evidence/ui_inventory.json` — all 167 Python modules (145 class-bearing, 209 top-level classes, 22 helper-only) classified once with concrete caller/lifecycle evidence |
| Architecture/ownership map | complete (`e6bb35c` delta verified) | `UI_ARCHITECTURE_MAP.md` + per-screen issue files — shell, permissions, lifecycle, Help/About, updates, hardware (`U0-SETTINGS-001` fixed in PR `#1048`), `#926` modal/worker additions, and all ten ≥1,000-line clusters |
| Journey audit | complete (`e6bb35c` delta verified) | `JOURNEY_AUDIT.md` + `evidence/journey_audit.json` + contact sheet — 16/16 journeys have terminal status, 50 real-widget checkpoints at 1366×768, focused UI/batch/worker tests pass; hardware/Windows/live PG remain blocked |
| Dark/light + EN/SI/TA visual audit | complete (`e6bb35c` delta verified) | `VISUAL_AUDIT.md` + `evidence/screenshot_manifest.json` + 150 stable-name PNGs (131 pass, 19 finding) plus 36 `#926` Phase 10B.4 screenshots (`p10b_b4_*.png`); Windows DPI scaling remains required |
| Measured performance baseline | complete (`e6bb35c` delta + deterministic CI fix) | `PERFORMANCE_BASELINE.md` + `evidence/performance_baseline.json` — 41 rows (`1 warmup + 10 samples`), deterministic `measure_event_loop` fix in `scripts/measure_phase_u_ui.py` |
| Existing audit + #963–#975 reconciliation | complete (`e6bb35c` delta verified) | `ISSUE_RECONCILIATION.md` + updated `../UI_SYSTEM_AUDIT.md` and `../phases/phase-U-ui-system.md` — all 31 historical findings and 13 open issues `#963`–`#975` have exact dispositions, dependencies, and acceptance criteria |
| Retrospective integrity audit | complete (`e6bb35c`) | `RETROSPECTIVE_INTEGRITY_AUDIT.md` — all 11 core integrity boundaries audited; **0 unresolved R1s** (R1 `U0-SHELL-002` merged in PR `#1049`, `ab470a9`) |
| Owner-approved implementation map | **executed & closed (`2125eb6a`)** | All approved Stage 3/4 items (`PRs #1060, #1062–#1076`) merged and verified closed (`#1043` stays `ready-for-human` for hardware) |

## Findings

All fifteen U.0 findings catalogued against `e6bb35c` have resolved in code (`1` R1, `10` R2, `4` R3; **0 surviving code blockers**, `#1043` open `ready-for-human` only for physical hardware verification).

| Severity | Catalogued | Resolved / Fixed | Surviving Code Open |
|---|---:|---:|---:|
| R1 release/data-integrity blocker | 1 | 1 (PR `#1049`) | 0 |
| R2 important correctness/recovery | 10 | 10 (`#1048` / `#1043` `ready-for-human` for hardware + `#1065`–`#1069`, `#1076`) | 0 |
| R3 evidence gap/maintainability | 4 | 4 (`#1065`, `#1066`) | 0 |

| ID | Risk | Surface | Finding | Resolution / PR |
|---|---|---|---|---|
| U0-SHELL-002 | R1 *(fixed)* | First-run / Demo setup | Fresh demo initialization fails on duplicate feature flags; repeat reset fails while dropping warranty tables | PR `#1049` (`ab470a9`, `#1041` `CLOSED`) |
| U0-SETTINGS-001 | R2 *(fixed)* | Admin Tools / Hardware | 15-second timeout re-enabled hardware-test action while worker still ran | PR `#1048` (`ad021bc`; `#1043` `ready-for-human`) |
| U0-SETTINGS-002 | R2 *(fixed)* | Settings / Network | Connection, schema, migration, and PIN operations run synchronously on the Qt UI thread | `#1057` / PR `#1067` (`2f417858`, `CLOSED`) |
| U0-SALES-001 | R2 *(fixed)* | Sales / Checkout | Normal payment and Quick Pay commit DB transaction synchronously on Qt UI thread | `#1058` / PR `#1068` (`0e442ad4`, `CLOSED`) |
| U0-SALES-002 | R2 *(fixed)* | Sales / Keyboard flow | Delete-to-Void shortcut blocked while barcode/search field owns focus | `#1054` / PR `#1066` (`6d9a52d7`, `CLOSED`) |
| U0-PURCHASE-001 | R2 *(fixed)* | Purchasing | Tab loads, payable search, and GRN receipt run synchronously on Qt UI thread | `#1059` / PR `#1069` (`19f3770a`, `CLOSED`) |
| U0-SHELL-003 | R2 *(fixed)* | Startup / Shell | `MainWindow` eagerly constructs Management and Settings pages before Login | `#1051` / PR `#1065` (`af7b042f`, `CLOSED`) |
| U0-DOCUMENTS-001 | R2 *(fixed)* | Documents | First entry and reloads fan out N+1 polymorphic queries | `#1053` / PR `#1065` (`af7b042f`, `CLOSED`) |
| U0-INVENTORY-001 | R2 *(fixed)* | Inventory | Sinhala/Tamil toolbar labels collapse product search to ellipsis | `#1055` / PR `#1066` (`6d9a52d7`, `CLOSED`) |
| U0-REPORTS-001 | R2 *(fixed)* | Reports | Long Tamil report names hard-clipped in selector in both themes | `#975` / PR `#1076` (`2125eb6a`, `CLOSED`) |
| U0-SETTINGS-003 | R2 *(fixed)* | Settings / Receipts | Sinhala/Tamil receipt-preview item and amount rows overlap | `#1055` / PR `#1066` (`6d9a52d7`, `CLOSED`) |
| U0-SHELL-001 | R3 *(fixed)* | Shell / Support | Global About/support exposed only via Sales menu; role/F1 safety needed | `#1056` / PR `#1066` (`6d9a52d7`, `CLOSED`) |
| U0-SALES-003 | R3 *(fixed)* | Sales / Branding | White Sales wordmark loses contrast against light header | `#1054` / PR `#1066` (`6d9a52d7`, `CLOSED`) |
| U0-WARRANTY-001 | R3 *(fixed)* | Warranty Policies | Action-column heading exposes raw `common.actions` translation key | `#1055` / PR `#1066` (`6d9a52d7`, `CLOSED`) |
| U0-SHARED-001 | R3 *(fixed)* | Management lifecycle | Re-selecting active Management tab repeats avoidable SQL reloads | `#1052` / PR `#1065` (`af7b042f`, `CLOSED`) |

## Owner concerns tracker

| Concern | Status |
|---|---|
| Large view responsibilities | all ten ≥1,000-line candidates (`DashboardView` remains `994` lines) mapped at `e6bb35c`; performance baseline adds measured startup/activation/query evidence; extraction constrained by `RETROSPECTIVE_INTEGRITY_AUDIT.md` and `ISSUE_RECONCILIATION.md` |
| Full-product workflow and recovery UX | all 16 required journeys have terminal status: 50 real-widget checkpoints, 229 focused UI tests, two journey findings, and four environment-specific blocked boundaries recorded in `JOURNEY_AUDIT.md` |
| Scattered ownership | shell and all file-level feature ownership/lifecycle classified; all ten oversized responsibility clusters have uniform contracts in `UI_ARCHITECTURE_MAP.md` |
| Opaque/mismatched text backgrounds | all 150 primary-state cells reviewed; no recurring opaque/mismatched-background root cause observed, while five distinct visual/localization findings were recorded |
| Duplicate update/hardware checks | traced: multiple entry points share existing controller/service/worker seams; Admin Tools timeout overlap fixed in PR `#1048` (`#1043` hardware check remains human-only) |
| Help/About placement with contextual F1 help | traced: global support is Sales-menu-only; preserve permission-independent access and Sales F1 when dispositioned |

## Reconciled issue map execution (`2125eb6a`)

All 31 historical findings (`6 already-fixed`, `16 merge`, `5 retain`, `2 split`, `1 replace`, `1 reject`) and all Stage 3/4 issues (`#963`–`#975`, `#1050`–`#1059`, `#1041`, `#950`, `#956`) have been executed through regular `--merge` PRs `#1042`, `#1048`, `#1049`, `#1060`, and `#1062`–`#1076`, verified closed on GitHub, and reconciled in `../UI_SYSTEM_AUDIT.md`, `../phases/phase-U-ui-system.md`, and `../PROGRESS.md`. Only human/Windows hardware and environment checks (`#1043` et al.) remain open.
