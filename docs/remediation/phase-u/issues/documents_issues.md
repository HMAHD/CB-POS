# Documents, History, and Refunds Issues

> **Audit status:** reachability, ownership, lifecycle, keyboard/mouse journey, visual primary states, and local SQLite query/timing behavior classified against product code `69fd64a`.
> **Evidence limits:** PostgreSQL, larger history volumes, physical printing, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 12 visible/stale classification records and 0 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **Direct views (1)**
  - `cbpos/ui/views/document_view.py`
- **Modal surfaces (9)**
  - `cbpos/ui/dialogs/buyer_details_dialog.py`
  - `cbpos/ui/dialogs/proforma_dialog.py`
  - `cbpos/ui/dialogs/receipt_options_dialog.py`
  - `cbpos/ui/dialogs/receipt_preview_dialog.py`
  - `cbpos/ui/dialogs/receipt_reprint_dialog.py`
  - `cbpos/ui/dialogs/refund_dialog.py`
  - `cbpos/ui/dialogs/sale_history_dialog.py`
  - `cbpos/ui/dialogs/serial_refund_selection_dialog.py`
  - `cbpos/ui/dialogs/void_reason_dialog.py`
- **Reusable controls (1)**
  - `cbpos/ui/widgets/receipt_preview_widget.py`
- **Unreachable/stale candidates (1)**
  - `cbpos/ui/views/history_view.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | measured locally: first entry 209.141 ms / 124 queries; repeat 53.266 ms / 62 queries; `U0-DOCUMENTS-001` recorded |
| Loading, empty, validation, error, denied, cancel, success, re-entry | Task 4 history/refund journey evidence recorded; physical printing remains blocked |
| Dark/light and EN/SI/TA at 1366×768 | Task 5 primary-state matrix complete |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded; UI void permission caller verified) |

<!-- task-2-surface-baseline:end -->

## Responsibility-cluster evidence

`DocumentBrowserView` has query/filter/page, master-detail rendering, action-policy, correlated print-job, and mutation-launcher clusters. They share `current_doc` and status-derived action eligibility; the reprint adapter additionally owns a job ID so a global/late result cannot claim success for another document. Representative layout/refund/void/transfer/status, print-lifetime, translation, table and conversion tests are mapped in `../UI_ARCHITECTURE_MAP.md`.

No extraction may weaken domain action guards or print-job correlation. No new finding is recorded from the cluster boundary alone.

## Evidence-backed findings

## U0-DOCUMENTS-001 — Document list queries grow with each returned row and the first entry loads twice

- **Risk:** R2 — important scalability and network-mode responsiveness defect.
- **State:** confirmed with one warmup plus 10 local SQLite samples and an independent page-size query-count probe at `69fd64a`; PostgreSQL amplification remains unmeasured.
- **Affected path:** first and repeat entry to Management → Documents, with the default 50-row page.
- **Evidence:**
  - First entry measured 209.141 ms median / 212.463 ms p95 and exactly 124 SQL statements per sample. Same-tab activation measured 53.266 ms / 54.496 ms and 62 statements (`../PERFORMANCE_BASELINE.md`; `../evidence/performance_baseline.json`).
  - `search_documents()` query count grows with returned rows: 1→4, 5→10, 10→18, 20→30, and 50→62 statements.
  - The SQL sequence contains repeated joined-inheritance subclass selects and customer/supplier relationship selects after the page/count queries.
  - `DocumentBrowserService.search_documents()` queries the polymorphic base and then reads subclass fields and relationships per row (`cbpos/core/services/document_browser_service.py:24-118`).
  - `DocumentBrowserView.__init__()` loads once, then `ManagementView.switch_tab()` immediately calls `on_activated()` and loads the same page again (`cbpos/ui/views/document_view.py:93-111`, `1213-1215`; `cbpos/ui/views/management_view.py:236-243`).
  - Closed #89 addresses indexes, not this joined-inheritance/relationship query fan-out. No exact issue was found.
- **Concrete scenario:** a shop opens Documents with a normal 50-row page. Local SQLite executes 124 statements on first entry. In network mode, the same per-row fan-out can multiply round trips before the table appears, and clicking the current Documents destination repeats 62 statements.
- **Wrong behavior:** query count scales with visible rows rather than staying bounded, and initial lifecycle wiring duplicates the full load.

### Smallest repair acceptance criteria

1. The 50-row list is assembled with a bounded number of SQL statements that does not grow linearly with returned documents.
2. Type-specific total/entity fields, user names, ordering, filters, pagination totals, and detached result dictionaries remain correct for Sale, Purchase, and Proforma rows.
3. First construction/activation performs one logical list load, not two.
4. Re-entering Documents after another destination still refreshes stale data once; an already-current click follows the shared lifecycle disposition in `U0-SHARED-001`.
5. A service regression compares 1-row and 50-row pages and enforces the bounded-query contract while asserting mixed document types and relationships.
6. A focused Qt regression proves first entry invokes one list load and preserves loading/empty/error presentation.
7. PostgreSQL timing and realistic long-history data remain required before making network-latency claims.
