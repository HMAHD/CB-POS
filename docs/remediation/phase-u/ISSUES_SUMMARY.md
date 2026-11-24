# Phase U Issues Summary

> **Status:** U.0 inventory in progress for #1041. No product-code implementation is authorized.
> **Baselines:** product code `69fd64a`; Phase U record `504df7f`. Final Phase 10B delta is still required.

## Current evidence

| Area | Status | Evidence |
|---|---|---|
| Surface/navigation inventory | complete at provisional baseline | `UI_SURFACE_INVENTORY.md` + `evidence/ui_inventory.json` — all 165 Python modules classified exactly once with concrete caller/lifecycle evidence; final Phase 10B delta remains required |
| Architecture/ownership map | complete at provisional baseline | `UI_ARCHITECTURE_MAP.md` + per-screen issue files — shell, permissions, lifecycle, Help/About, updates, hardware, all file-level owners/callers, and uniform responsibility-cluster contracts for all ten ≥1,000-line candidates; final Phase 10B delta remains required |
| Journey audit | complete at provisional baseline | `JOURNEY_AUDIT.md` + `evidence/journey_audit.json` + contact sheet — 16/16 journeys have terminal status, 50 real-widget checkpoints at 1366×768, 229 focused UI tests passed, and absent hardware/OS/network boundaries remain explicitly blocked |
| Dark/light + EN/SI/TA visual audit | todo | — |
| Measured performance baseline | todo | — |
| Existing audit + #963–#975 reconciliation | todo | — |
| Retrospective integrity audit | todo | — |
| Owner-approved implementation map | blocked | waits for complete evidence and final Phase 10B delta |

## Findings

Seven evidence-backed findings are recorded. File length remains an inventory signal only.

| Severity | Count |
|---|---:|
| R1 release/data-integrity blocker | 1 |
| R2 important correctness/recovery | 5 |
| R3 evidence gap/maintainability | 1 |

| ID | Risk | Surface | Finding | Evidence |
|---|---|---|---|---|
| U0-SHELL-002 | R1 | First-run / Demo setup | Fresh demo initialization fails on duplicate feature flags; repeat reset fails while dropping warranty tables | `issues/shell_support_issues.md` + `JOURNEY_AUDIT.md` |
| U0-SETTINGS-001 | R2 | Admin Tools / Hardware | The 15-second timeout re-enables a hardware-test action while its worker still runs, allowing overlapping device operations | `issues/settings_issues.md` |
| U0-SETTINGS-002 | R2 | Settings / Network | Connection, schema, migration, and PIN operations run synchronously on the Qt UI thread | `issues/settings_issues.md` |
| U0-SALES-001 | R2 | Sales / Checkout | Normal payment and Quick Pay commit the database transaction synchronously on the Qt UI thread | `issues/sales_issues.md` |
| U0-SALES-002 | R2 | Sales / Keyboard flow | The advertised Delete-to-Void shortcut does not fire while the normal barcode/search field owns focus | `issues/sales_issues.md` + `evidence/j05_delete_shortcut_focus.png` |
| U0-PURCHASE-001 | R2 | Purchasing | Tab loads, payable search, and GRN receipt run database work synchronously on the Qt UI thread | `issues/purchasing_issues.md` |
| U0-SHELL-001 | R3 | Shell / Support | Global About/support is exposed only through the Sales side menu; a Settings move must preserve access for roles without Settings permission and keep Sales F1 | `issues/shell_support_issues.md` |

## Owner concerns tracker

| Concern | Status |
|---|---|
| Large view responsibilities | all ten ≥1,000-line candidates mapped by entry points, owned state, dependencies, tests, shared state, natural seams and do-not-split constraints; extraction decisions still wait for journey/performance evidence |
| Full-product workflow and recovery UX | all 16 required journeys have terminal status: 50 real-widget checkpoints, 229 focused UI tests, two journey findings, and four environment-specific blocked boundaries recorded in `JOURNEY_AUDIT.md` |
| Scattered ownership | shell and all file-level feature ownership/lifecycle classified; all ten oversized responsibility clusters have uniform contracts in `UI_ARCHITECTURE_MAP.md` |
| Opaque/mismatched text backgrounds | visual audit todo |
| Duplicate update/hardware checks | traced: multiple entry points share existing controller/service/worker seams; one Admin Tools worker-timeout defect recorded |
| Help/About placement with contextual F1 help | traced: global support is Sales-menu-only; preserve permission-independent access and Sales F1 when dispositioned |

## Provisional issue reconciliation

Issues #963–#975 remain open inputs. No item has been approved, rejected, expanded, or superseded yet.
