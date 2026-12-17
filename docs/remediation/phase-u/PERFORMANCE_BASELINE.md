# Phase U Performance Baseline

> **Status:** complete at provisional product baseline `69fd64a`, with final Phase 10B delta verified against `e6bb35c` (`d6879a4`, PR `#1039`) and `ad021bc` (PR `#1048`) in the local SQLite/offscreen environment.
> **Scope:** construction, first/repeat activation, SQL statement counts, event-loop stall shape, report generation, worker lifetime, and repeated reload behavior.
> **Result:** 41 ordered evidence rows, each with one warmup plus 10 measured repetitions. No product-code performance budget is introduced by this audit.

## Evidence contract

The canonical evidence is:

- `evidence/performance_baseline.json`: environment metadata and all 41 machine-readable rows;
- `scripts/measure_phase_u_ui.py`: observational timing, query-count, heartbeat, worker, and serialization helpers plus the reproducible runner;
- `tests/ui/shell/test_phase_u_measurement_tools.py`: deterministic contracts for median/nearest-rank p95, query counting, blocked-heartbeat detection, worker completion, and stable JSON serialization.

Each duration is measured with `time.perf_counter()`. Every deterministic local path has one warmup and 10 measured repetitions. `median_ms` is the sample median; `p95_ms` uses the nearest-rank method. `query_count` and `query_count_p95` are the per-sample median and p95 SQLAlchemy `before_cursor_execute` counts.

The measurements are observations, not release budgets. A high or low number is not classified by a generic threshold. Findings below require a traced avoidable mechanism: eager construction before use, query count growth with page size, or a current-tab click that unconditionally reloads data.

## Environment

| Property | Value |
|---|---|
| Product baseline | `69fd64a` |
| Capture date | 2026-11-24 UTC |
| OS | macOS 13.7.8, x86_64 |
| Python | 3.14.7 |
| PyQt / Qt | 6.11.0 / 6.11.2 |
| Qt platform | `offscreen` |
| Database mode | local SQLite; path redacted |
| Viewport contract | 1366×768 |
| Samples | 1 warmup + 10 measured |
| Heartbeat interval | 5 ms |

The current `uv` environment differs from the product's minimum Python 3.12 target. These numbers are valid only as this machine's provisional baseline. They are not Windows, frozen-executable, PostgreSQL, physical-hardware, or multi-machine measurements.

## Construction

Construction measures the Python/Qt constructor return boundary. Deferred worker lifetimes are excluded and measured separately.

| Surface | Median ms | P95 ms | Query median / p95 | Observation |
|---|---:|---:|---:|---|
| `MainWindow` | 2495.992 | 2596.517 | 9 / 9 | Eagerly constructs Login, Sales, Management, and all Settings pages before showing Login |
| Login | 269.228 | 280.137 | 0 / 0 | Standalone widget construction |
| Sales | 48.743 | 50.852 | 3 / 3 | Constructor boundary; deferred jobs excluded |
| Management shell + Dashboard | 69.166 | 72.930 | 0 / 0 | Dashboard is the only eagerly created Management destination |
| Settings, all pages eager | 1077.372 | 1243.869 | 6 / 6 | Seven config pages plus four operational views constructed before Settings is opened |

`SettingsView` alone measured about 43% of the independently measured `MainWindow` median. The component timings are separate runs and are not an additive startup decomposition.

## Management destinations

First entry measures lazy construction plus activation, except Dashboard, whose first entry is part of Management construction. Repeat entry calls `switch_tab()` for the already-current destination. `Reloads` is the number of `Activatable.on_activated()` dispatches across the 10 repeat samples.

| Destination | First median / p95 ms | First queries | Repeat median / p95 ms | Repeat queries | Reloads |
|---|---:|---:|---:|---:|---:|
| Dashboard | 72.718 / 75.530 | 0 | 3.410 / 4.663 | 0 | 0 |
| Inventory | 131.137 / 133.964 | 4 | 9.477 / 11.513 | 2 | 10 |
| Purchasing | 166.679 / 180.633 | 6 | 6.042 / 7.666 | 2 | 10 |
| Credit Book | 72.576 / 75.223 | 4 | 6.293 / 7.190 | 2 | 10 |
| Reports | 44.934 / 47.490 | 0 | 3.222 / 4.742 | 0 | 0 |
| Documents | 209.141 / 212.463 | 124 | 53.266 / 54.496 | 62 | 10 |
| Users | 93.745 / 102.114 | 5 | 4.464 / 5.484 | 1 | 10 |
| Price Lists | 53.835 / 54.644 | 2 | 4.765 / 6.046 | 1 | 10 |
| Promotions | 36.071 / 146.263 | 2 | 5.140 / 8.193 | 1 | 10 |
| Stock Take | 68.270 / 74.161 | 2 | 4.979 / 5.361 | 1 | 10 |
| Reorder | 23.915 / 25.448 | 2 | 4.810 / 6.310 | 1 | 10 |
| Warranty | 28.198 / 29.538 | 1 | 3.216 / 6.149 | 0 | 10 |

A real QTest click on the already-selected Inventory sidebar button emitted `nav_clicked`, entered `ManagementView.switch_tab()`, and executed two SQL statements. The repeat rows are therefore reachable mouse behavior, not only direct method calls.

### Document query scaling probe

A separate query-count probe called `DocumentBrowserService.search_documents()` at increasing page sizes:

| Requested / returned rows | SQL statements |
|---:|---:|
| 1 | 4 |
| 5 | 10 |
| 10 | 18 |
| 20 | 30 |
| 50 | 62 |

The SQL sequence contains the page/count statements followed by repeated joined-inheritance subclass queries and customer/supplier relationship queries. The first Documents entry executes 124 statements because `DocumentBrowserView.__init__()` loads once and Management activation immediately loads the same page again.

## Report generation and worker lifetimes

| Path | Evidence kind | Median ms | P95 ms | Queries | What it proves |
|---|---|---:|---:|---:|---|
| Customer Credit report service | measured local | 1.232 | 2.096 | 1 | Actual local SQLite `ReportService.run()` |
| Customer Credit `ReportWorker` | measured local | 1.361 | 2.146 | 1 | Actual report QThread completion and local query |
| Printer test worker | safe-double worker | 14.432 | 16.109 | 0 | Actual `PrinterTestWorker` lifecycle around a 10 ms service double |
| Drawer test worker | safe-double worker | 13.931 | 23.491 | 0 | Actual `DrawerTestWorker` lifecycle around a 10 ms service double |
| Update check worker | safe-double worker | 13.423 | 16.072 | 0 | Actual update-check QThread lifecycle around a 10 ms no-update double |

No printer, drawer, update endpoint, export adapter, or email adapter was contacted. These safe-double worker rows measure Qt lifecycle overhead and terminal-signal tracking only.

## Synchronous-seam heartbeat models

The runner inserted a deliberate 50 ms sleep at each statically traced synchronous seam and measured the action plus the largest 5 ms Qt heartbeat gap. This is a shape test: it demonstrates that a synchronous call prevents heartbeats for its duration. It does **not** measure actual sale, purchase, PostgreSQL, migration, PIN, or network latency.

| Traced seam | Action median / p95 ms | Heartbeat-gap median / p95 ms |
|---|---:|---:|
| Sales checkout commit | 56.893 / 59.882 | 67.176 / 70.821 |
| GRN receive goods | 57.857 / 59.302 | 68.244 / 71.441 |
| Network connection test | 58.245 / 60.066 | 68.223 / 75.690 |
| Network schema inspection | 58.864 / 59.673 | 65.717 / 73.049 |
| Network copy data | 57.369 / 59.446 | 66.968 / 70.819 |
| Network Start Empty | 58.317 / 60.779 | 68.931 / 71.857 |
| Network Make Main & Update | 57.767 / 60.709 | 68.446 / 72.279 |

The exact p95 heartbeat values are retained in the JSON evidence. The model reinforces the already traced synchronous ownership in `U0-SALES-001`, `U0-PURCHASE-001`, and `U0-SETTINGS-002`; it does not replace real environment latency evidence.

## Findings

### U0-SHELL-003: startup eagerly constructs destinations that are not yet reachable

- **Risk:** R2, important startup responsiveness defect.
- `MainWindow.init_views()` constructs all four top-level views before Login is shown (`cbpos/ui/main_window.py:92-136`).
- Settings eagerly constructs all eleven pages/views (`cbpos/ui/views/settings_view.py:140-174`).
- The local constructor baseline is 2495.992 ms median for `MainWindow` and 1077.372 ms for Settings alone.
- Closed #227 fixed eager construction *inside* Management, but does not cover top-level Management/Settings creation. Closed #722 improves truthful splash progress but does not remove the work. No exact issue was found for lazy top-level view ownership.

### U0-DOCUMENTS-001: the document list scales with per-row subclass and relationship queries

- **Risk:** R2, important scalability and network-mode responsiveness defect.
- First entry measured 124 statements and 209.141 ms median; every same-tab activation measured 62 statements and 53.266 ms on local SQLite.
- Query count grows from 4 for one row to 62 for 50 rows.
- `DocumentBrowserService.search_documents()` queries the polymorphic base and then reads type-specific fields and relationships per document (`cbpos/core/services/document_browser_service.py:24-118`).
- `DocumentBrowserView.__init__()` loads once and `ManagementView.switch_tab()` immediately activates and loads again (`cbpos/ui/views/document_view.py:93-111`, `1213-1215`; `cbpos/ui/views/management_view.py:236-243`).
- Closed #89 concerns missing indexes, not this joined-inheritance/relationship query fan-out. No exact issue was found.

### U0-SHARED-001: clicking the current Management destination reloads it again

- **Risk:** R3, avoidable lifecycle/query work and an ambiguous refresh behavior.
- Every sidebar button emits `nav_clicked` on every click (`cbpos/ui/widgets/collapsible_sidebar.py:133-152`).
- `ManagementView.switch_tab()` always calls `activate(widget)`, even when the destination is already current (`cbpos/ui/views/management_view.py:236-243`).
- The QTest current-Inventory click executed two SQL statements. Across 10 same-tab calls, Inventory, Purchasing, and Credit Book each reloaded 10 times with two statements per call; six other activatable destinations reloaded with zero or one statement per call.
- No exact existing issue was found.

## Measured non-findings

- Management lazy construction introduced by #227 is present: only Dashboard is built with the shell; other destinations are constructed on first entry.
- The sampled Customer Credit report used one local query and completed in a background worker.
- Printer, drawer, and update-check worker classes completed and emitted terminal `finished` signals under safe doubles.
- No generic defect is asserted from the Promotions p95 spread or from file size alone; repeat measurements and a user-visible consequence would be required.

## Static trace only

The following statements are code-path observations, not environment timings:

- Sales normal payment and Quick Pay call the sale transaction synchronously on the UI thread.
- GRN confirmation calls the atomic receive-goods transaction synchronously on the UI thread.
- Network connection, schema inspection, data copy, Start Empty, and Make Main & Update run their blocking adapters synchronously.
- Admin Tools can re-enable hardware-test actions after 15 seconds while the original worker remains live.

## Still required

- Windows installed/frozen startup on representative low-end shop hardware and at supported display scales;
- PostgreSQL connection, row-lock contention, schema inspection, migration, and multi-machine runs;
- real printer, drawer, scanner, scale, and driver timeout behavior;
- actual sale commit and GRN commit latency against disposable SQLite and PostgreSQL datasets with realistic history volumes;
- cold import timing, filesystem/antivirus effects, and packaged font/resource loading;
- larger document-history datasets and network round-trip amplification.

## Reproduction

```bash
QT_QPA_PLATFORM=offscreen uv run python scripts/measure_phase_u_ui.py \
  --baseline-sha 69fd64a \
  --repetitions 10

QT_QPA_PLATFORM=offscreen uv run python -m pytest \
  tests/ui/shell/test_phase_u_measurement_tools.py -v
```

The runner is observational. It does not move product work to threads, alter timeouts, contact external services, or mutate production behavior.

## Final-SHA Delta (`69fd64a` -> `e6bb35c`)

- **Worker & timeout fix (`U0-SETTINGS-001`):** `PR #1048` (`ad021bc`) resolved the Admin Tools timeout worker-overlap path while preserving `PrinterTestWorker` / `DrawerTestWorker` background execution (`tests/ui/shell/test_worker_rerun.py` passes on `e6bb35c`).
- **Batch UI additions (`#926`, `d6879a4`):** `DashboardView` (`994` lines, still under 1,000) added unparented `_ExpiringBatchesWorker` under `_BackgroundJobs` so the expiring-batches badge queries off the UI thread. `SalesView` (`U0-SALES-001`) and `PurchaseView` (`U0-PURCHASE-001`) gained batch/expiry UI fields but retained their unchanged synchronous payment/Quick Pay and tab-load/GRN-commit call seams.
- **Unchanged performance baselines:** `U0-SHELL-003` (`MainWindow` / eager `SettingsView` construction), `U0-DOCUMENTS-001` (`DocumentBrowserService` N+1 / duplicate init load), `U0-SHARED-001` (current-tab click reload), `U0-SALES-001`, `U0-PURCHASE-001`, and `U0-SETTINGS-002` remain unchanged at `e6bb35c`.
- **Deterministic measurement CI fix:** `scripts/measure_phase_u_ui.py` (`measure_event_loop`) was hardened using deterministic condition-based waiting (`_wait_for_timestamps`) rather than lowering assertions or inflating sleeps, eliminating the parallel-CI flake in `tests/ui/shell/test_phase_u_measurement_tools.py` (10 consecutive runs passed + parallel suite passed).
