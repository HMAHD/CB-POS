# Shared UI Issues

> **Audit status:** reachability, ownership, lifecycle seams, visual primary states, worker lifetimes, and Management activation/reload behavior classified against product code `69fd64a`.
> **Evidence limits:** physical hardware, Windows worker/driver behavior, and service-level mutation permission checks remain pending.

<!-- task-2-surface-baseline:start -->
## Surface ownership baseline

This screen group owns 21 visible/stale classification records and 2 nonvisual support records at product baseline `69fd64a`. The detailed concrete caller, navigation gate, construction lifetime, activation seam, and state status for each path are in `../UI_SURFACE_INVENTORY.md`. This section records audit scope only; it does not turn file length, shared use, or a stale candidate into a defect.

- **State overlays (4)**
  - `cbpos/ui/widgets/empty_state_widget.py`
  - `cbpos/ui/widgets/loading_overlay.py`
  - `cbpos/ui/widgets/modal_dimmer.py`
  - `cbpos/ui/widgets/read_only_banner.py`
- **Reusable controls (15)**
  - `cbpos/ui/widgets/collapsible_sidebar.py`
  - `cbpos/ui/widgets/custom_widgets.py`
  - `cbpos/ui/widgets/date_range_picker.py`
  - `cbpos/ui/widgets/decimal_line_edit.py`
  - `cbpos/ui/widgets/denomination_widget.py`
  - `cbpos/ui/widgets/dialog_footer.py`
  - `cbpos/ui/widgets/elided_label.py`
  - `cbpos/ui/widgets/flow_layout.py`
  - `cbpos/ui/widgets/form_card.py`
  - `cbpos/ui/widgets/help_icon_button.py`
  - `cbpos/ui/widgets/info_card.py`
  - `cbpos/ui/widgets/pagination_widget.py`
  - `cbpos/ui/widgets/status_pill_delegate.py`
  - `cbpos/ui/widgets/table_helpers.py`
  - `cbpos/ui/widgets/wheel_guard.py`
- **Workers/adapters (1)**
  - `cbpos/ui/workers.py`
- **Nonvisual helpers (1)**
  - `cbpos/ui/widgets/__init__.py`
- **Unreachable/stale candidates (2)**
  - `cbpos/ui/utils/table_helpers.py`
  - `cbpos/ui/widgets/page_header.py`

| Evidence dimension | Status after Task 2 |
|---|---|
| Runtime reachability and owner/caller | complete at `69fd64a` |
| Navigation permission exposure | recorded; service mutation authorization audited in `../RETROSPECTIVE_INTEGRITY_AUDIT.md` |
| Construction lifetime and activation/reload seam | measured locally: current-tab click reactivates views; safe-double worker lifetimes recorded; `U0-SHARED-001` recorded |
| Loading, empty, validation, error, denied, cancel, success, re-entry | Task 4 representative journey states complete; hardware/OS boundaries remain blocked |
| Dark/light and EN/SI/TA at 1366×768 | Task 5 primary-state matrix complete |
| Final Phase 10B delta | complete at `e6bb35c` (`RETROSPECTIVE_INTEGRITY_AUDIT.md` recorded) |

<!-- task-2-surface-baseline:end -->

## Responsibility-cluster evidence

`cbpos/ui/workers.py` contains one process-lifetime registry and bounded import, backup/maintenance, hardware, report/export, sync/catalog, security/artifact/warranty and autosave adapters. The feature families are natural ownership seams, but the registry’s strong-reference, finish cleanup and bounded exit handoff are one shared safety contract. Workers must receive detached request data, never widgets or UI-thread SQLAlchemy sessions; callers retain request IDs/generations and stale-result policy. Representative outlive-view/exit, report, scheduler, autosave and hardware tests are mapped in `../UI_ARCHITECTURE_MAP.md`.

No “large worker file” finding is recorded. Task 6 measures lifetimes; Task 10 reviews cancellation, timeouts and destroy-time behavior.

## Evidence-backed findings

## U0-SHARED-001 — Clicking the current Management destination reloads it again

- **Risk:** R3 — avoidable lifecycle/query work and ambiguous refresh behavior.
- **State:** confirmed by QTest mouse delivery and 10-repeat local query/timing samples at `69fd64a`.
- **Affected path:** every Management sidebar destination whose view implements `Activatable`.
- **Evidence:**
  - `CollapsibleSidebar.add_nav_button()` emits `nav_clicked(index)` on every click, including the checked/current button (`cbpos/ui/widgets/collapsible_sidebar.py:133-152`).
  - `ManagementView.switch_tab()` always calls `activate(widget)` without checking whether the destination is already current (`cbpos/ui/views/management_view.py:236-243`).
  - A real QTest click on the selected Inventory button executed two SQL statements.
  - Across 10 same-tab calls, Inventory, Purchasing, and Credit Book each dispatched 10 reloads with two statements per call. Users, Price Lists, Promotions, Stock Take, and Reorder each dispatched 10 reloads with one statement per call; Warranty dispatched 10 activation calls with no SQL in this state (`../PERFORMANCE_BASELINE.md`).
  - No exact existing issue was found.
- **Concrete scenario:** a manager clicks the already-highlighted Inventory or Documents destination for orientation or by mistake. The unchanged page synchronously reloads data, even though no navigation occurred and no explicit Refresh action was requested.
- **Wrong behavior:** selected-state interaction has an undocumented data-refresh side effect and can trigger avoidable database work on the UI thread.

### Smallest repair acceptance criteria

1. Clicking or keyboard-activating the already-current destination does not dispatch `on_activated()` unless the product explicitly adopts and labels that interaction as Refresh.
2. Entering a different destination still activates it once, and returning later still refreshes stale data according to the existing lifecycle contract.
3. Mouse and keyboard navigation share the same current-destination rule and preserve visible selected/focus state.
4. The repair does not weaken feature-specific explicit Refresh actions or first-entry lazy construction.
5. A focused Qt regression clicks the selected Inventory button and asserts zero reload calls/queries, then switches away and back and asserts exactly one reload.
