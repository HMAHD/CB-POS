# Phase U Visual Audit

> **Status:** 150-cell matrix complete at provisional baseline `69fd64a`, with final Phase 10B delta verified against `e6bb35c` (`d6879a4`, PR `#1039`).
> **Scope:** deterministic primary states for 25 reachable top-level, Management, and Settings surfaces at 1366×768 in dark/light themes and English/Sinhala/Tamil, plus the 36-PNG `#926` Phase 10B.4 screenshot gate set.
> **Result:** 150/150 readable PNGs reviewed: 131 pass, 19 finding, 0 blocked, 0 pending review.

## Evidence contract

The canonical evidence is:

- `evidence/screenshot_manifest.json`: one row per surface/theme/language cell, including journey/state, viewport, baseline SHA, evidence kind, file, disposition, and review notes;
- `evidence/screenshots/`: 150 stable-name PNGs produced by `scripts/capture_phase_u_screenshots.py`;
- `tests/ui/shell/test_phase_u_capture_manifest.py`: exact matrix, filename, viewport, privacy-redaction, state-normalization, readable-PNG, review-completion, and no-pixel-comparison contract;
- `JOURNEY_AUDIT.md`: separate real-flow evidence for navigation, authentication, keyboard, mouse, modal, success, cancellation, and recovery behavior.

Every matrix row is labeled `synthetic`. The harness constructs the real Login, Sales, Management, and Settings widgets, applies the real QSS and translation system, selects real pages/tabs, waits for Qt layout, and captures with `QWidget.grab()`. It does not enter these states through a logged-in `MainWindow`, so these PNGs do not prove navigation, authentication, permissions, physical hardware, native OS input, PostgreSQL, or multi-machine behavior. Those claims remain with the Task 4 journey evidence or an explicitly blocked environment boundary.

The matrix is a deterministic review baseline, not a pixel-golden test. The checker validates exact coverage and readable PNG structure but never compares colours or pixel values.

## Capture controls

| Control | Ruling |
|---|---|
| Product baseline | `69fd64a` in every manifest row |
| Viewport | exactly 1366×768 |
| Combinations | dark/light × EN/SI/TA |
| Surface count | 25 |
| Total cells | 150 |
| Evidence kind | `synthetic` for every matrix cell |
| Local privacy | machine-local home/project roots are replaced with `/AUDIT` before capture |
| Sales state | the process-global one-shot printer notice is hidden so all six cells represent the same empty-cart state |
| Review method | human inspection of every contact-sheet cell, followed by full-resolution checks of dense and finding-prone surfaces |
| Automated comparison | forbidden; no colour-value or pixel comparison |

The privacy substitution changes only machine-local path text in captured labels, line edits, and tooltips. It does not alter product data or behavior. Hiding the one-shot Sales notice likewise normalizes an incidental banner; printer configuration behavior is covered separately and is not claimed as verified here.

## Review criteria

Every cell was inspected for:

1. clipping, overlap, collapse, and unintended wrapping;
2. visual hierarchy and primary-action discoverability;
3. opaque or mismatched text backgrounds;
4. visible keyboard focus in states where a focus owner is presented;
5. table and dense-form readability;
6. dark/light theme coherence;
7. Sinhala and Tamil glyph rendering and whole-sentence flow;
8. raw translation identifiers or untranslated implementation text;
9. privacy-sensitive machine-local paths;
10. blank, missing, or structurally collapsed surfaces.

A `pass` means no defect was observed in that selected primary state under these criteria. It is not a claim that every loading, empty, error, denied, modal, hardware, or responsive state passed.

## Matrix disposition

Legend: **P** = pass; **F** = finding. No cell is blocked or pending.

| Surface | Dark EN | Dark SI | Dark TA | Light EN | Light SI | Light TA |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| Login | P | P | P | P | P | P |
| Sales | P | P | P | F | F | F |
| Management Dashboard | P | P | P | P | P | P |
| Management Inventory | P | F | F | P | F | F |
| Management Purchasing | P | P | P | P | P | P |
| Management Credit Book | P | P | P | P | P | P |
| Management Reports | P | P | F | P | P | F |
| Management Documents | P | P | P | P | P | P |
| Management Users | P | P | P | P | P | P |
| Management Price Lists | P | P | P | P | P | P |
| Management Promotions | P | P | P | P | P | P |
| Management Stock Take | P | P | P | P | P | P |
| Management Reorder | P | P | P | P | P | P |
| Management Warranty | F | F | F | F | F | F |
| Settings Shop Info | P | P | P | P | P | P |
| Settings Sales & Tax | P | P | P | P | P | P |
| Settings Documents | P | P | P | P | P | P |
| Settings Hardware | P | P | P | P | P | P |
| Settings Receipts | P | F | F | P | F | F |
| Settings System | P | P | P | P | P | P |
| Settings Network | P | P | P | P | P | P |
| Settings Payment Methods | P | P | P | P | P | P |
| Settings Data Safety | P | P | P | P | P | P |
| Settings Admin Tools | P | P | P | P | P | P |
| Settings Features | P | P | P | P | P | P |
| **Totals** | **24 P / 1 F** | **22 P / 3 F** | **21 P / 4 F** | **23 P / 2 F** | **21 P / 4 F** | **20 P / 5 F** |

## Findings

Five root causes account for all 19 finding cells.

| ID | Risk | Cells | Finding | Owning evidence |
|---|---|---:|---|---|
| `U0-SALES-003` | R3 | 3 | The always-white Sales logo loses its wordmark against the light header in all languages. | `issues/sales_issues.md`; `cbpos/ui/views/sales_view.py:562-578` |
| `U0-INVENTORY-001` | R2 | 4 | Sinhala and Tamil toolbar labels collapse product search to an ellipsis-sized control in both themes. | `issues/inventory_stock_issues.md`; `cbpos/ui/views/inventory_view.py:108-453` |
| `U0-REPORTS-001` | R2 | 2 | Long Tamil report names are hard-clipped in the bounded selector pane in both themes. | `issues/dashboard_reports_issues.md`; `ReportViewer` sidebar construction |
| `U0-WARRANTY-001` | R3 | 6 | Warranty Policies exposes the missing translation key `common.actions` in every language and theme. | `issues/warranty_issues.md`; `cbpos/ui/views/warranty_policies_view.py:132-163` |
| `U0-SETTINGS-003` | R2 | 4 | Sinhala and Tamil receipt-preview item and amount rows overlap in both themes. | `issues/settings_issues.md`; `cbpos/ui/widgets/receipt_preview_widget.py:226-237` |

### Root-cause notes

- **Sales:** `SalesView.update_logo()` loads `cover_white.png` for both themes. This is asset selection at the existing theme-refresh seam, not a global QSS defect.
- **Inventory:** one horizontal toolbar gives translated action labels and search no adaptive allocation. This is one localized layout root cause, not four language/theme defects.
- **Reports:** the report selector is bounded to 260–340 px without a complete-name treatment for long Tamil labels. This is one report-navigation root cause, not one defect per report name.
- **Warranty:** the view requests a key absent from all three locale files. Disabled action controls in the synthetic no-session state are not classified as a permission defect.
- **Receipts:** the localized raster path inserts successive images into zero-line-height containers without reliable vertical reservation in `QTextBrowser`. The preview uses the real receipt builder; the finding does not claim physical printer output is wrong.

## Existing-issue reconciliation performed for these findings

Issue-title/body searches were completed before assigning new U.0 IDs:

- Sales logo contrast: no exact issue found.
- Inventory localized toolbar collapse: #587, #589, and #649 are adjacent but do not record this state.
- Tamil report selector clipping: #286, #584, and #649 are adjacent but not exact matches.
- Warranty raw key: #582, #585, #825, and #828 are adjacent but do not cover `common.actions`.
- Receipt-preview overlap: #325 and #326 concern preview width/rendering boundaries but do not record this localized row overlap.

These are discovery findings only. Phase U.0 does not create external issues or repair product code. Final reconciliation and owner-approved implementation sequencing remain later gates.

## What passed in the selected states

Across the 131 passing cells:

- every required surface rendered a nonblank, structurally intact primary shell;
- dark and light themes both applied;
- Sinhala and Tamil glyphs rendered rather than appearing as missing-glyph boxes;
- sampled dense tables and forms remained readable;
- Login and Sales retained visible focus presentation;
- no recurring opaque or mismatched text-background root cause was observed;
- no unredacted machine-local home path remained in the durable set.

These statements are bounded to the selected primary states and the offscreen Qt capture environment.

## Environment limits

The matrix ran on macOS through Qt's offscreen platform using the repository's current `uv` environment. Qt emitted offscreen `propagateSizeHints()` and bundled-font OpenType support warnings during capture, but the reviewed PNGs rendered Sinhala and Tamil glyphs. This evidence does not substitute for the required Windows and display-scale walkthrough.

Not verified here:

- physical receipt/label printers, cash drawers, barcode scanners, or scales;
- OS-level HID delivery or native accessibility automation;
- Windows installer or installed-path behavior;
- PostgreSQL, synchronization, or multi-machine presentation;
- physical receipt paper output;
- viewports other than the release baseline 1366×768.

## Reproduction and checks

Generate the matrix from the product baseline:

```bash
QT_QPA_PLATFORM=offscreen uv run python scripts/capture_phase_u_screenshots.py \
  --baseline-sha 69fd64a
```

After manual dispositions are recorded, verify exact coverage and readable evidence:

```bash
QT_QPA_PLATFORM=offscreen uv run python scripts/capture_phase_u_screenshots.py --check
QT_QPA_PLATFORM=offscreen uv run python -m pytest \
  tests/ui/shell/test_phase_u_capture_manifest.py -v
```

Expected final checker result:

```text
PASS: 150 reviewed screenshots
```

The capture command intentionally recreates rows as `pending-review`; any regenerated baseline must be manually reviewed again before `--check` can pass.

## Final-SHA Delta (`69fd64a` -> `e6bb35c`)

- **Unchanged 150-cell baseline:** All five visual/i18n findings recorded in the 25×6 matrix (`U0-SALES-003`, `U0-INVENTORY-001`, `U0-REPORTS-001`, `U0-WARRANTY-001`, `U0-SETTINGS-003`) remain unchanged on `e6bb35c`.
- **Phase 10B.4 `#926` visual gate delta (`PR #1039`, `d6879a4`):** Reviewed 36 dark/light × EN/SI/TA PNGs (`docs/remediation/screenshots/p10b_b4_*.png`) covering the Dashboard expiring-batches tile, `ExpiringBatchesDialog`, `BatchPickerModal`, `ProductEditor` batch tracking, `StockAdjustmentDialog` batch selector, and `PurchaseView` New GRN batch/expiry columns (`batch_picker.py` and `expiring_batches_dialog.py` are the two new modal modules added since `69fd64a`):
  - `ManagerOverrideDialog` moved its expired-batch inline warning styling out to `#LblOverrideWarning` in `dark.qss` and `light.qss` (`inline_stylesheet_calls: 0`, `hex_literals: 0`).
  - `BatchPickerModal`, `ExpiringBatchesDialog`, `PurchaseView`, `ProductEditor`, `StockAdjustmentDialog`, and `DashboardView` contribute to the updated static inventory totals at `e6bb35c` (`523` hex literals across `100` files; `58` inline `setStyleSheet()` calls across `16` files under the strict-xfail guardrail tracked in `#956` / `#974`).
  - Two minor visual observations on the `#926` New GRN table feed existing Phase U candidates rather than introducing new findings: Tamil light-mode 10-column GRN triggers horizontal scroll (`purchasing_issues.md` / narrowed `#968`), and the light-theme remove-line icon remains low contrast (`purchasing_issues.md` / `#974`).
- **Environment limits:** Windows display scaling, frozen resource/font packaging, physical printer output, and multi-machine presentation remain unverified.
