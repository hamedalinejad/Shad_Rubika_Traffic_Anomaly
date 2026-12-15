# Shad/Rubika Dashboard R3 — Build Fix and Chart UI Update

## Scope and safety

Base archive: `Shad_Rubika_Traffic_Anomaly31-5_UPGRADED_R2.zip`.

The update is deliberately limited to:
- Formula V3 chart rendering and interaction (`FormulaV3AnalysisChart.tsx`)
- Its presentation styles (`FormulaV3AnalysisChart.css`)
- Focused regression tests
- This report

Collector V4, collection/backfill, SQLite history, baseline generation, statistical formulas, API calculations, data schemas, and configured outer-band multipliers were not changed.

## 1. TypeScript build error fixed

The reported errors were:

- `Cannot find name 'zRecomputeMismatches'`
- `Cannot find name 'zBand80ParityMismatches'`

Both values were already computed inside the chart's `validation` memo, but were not returned from that memo or destructured into the JSX scope.

R3 now returns and destructures both counters. The existing diagnostic labels and mismatch counts remain intact. This addresses the two reported missing-name references in the source.

## 2. Chart usability and visual refinements

### Toolbar and range selection
- Reorganized controls into `RANGE`, `NAVIGATE`, and `DISPLAY` groups.
- Added active/pressed state and descriptive tooltips to range presets.
- Improved wrapping and spacing for narrow screens.
- Retained 15m, 1h, 6h, 12h, 24h, 7d, Fit all, Fit Y, Log Y, Select range, and Previous range.

### Navigation
- Added left/right time-pan controls. Each shifts the current visible window by 25% of its current span.
- Retained drag-to-pan, mouse-wheel zoom, Zoom +/−, and drag-on-price-axis scaling.
- Main and Z-Score charts continue to share the time range and crosshair.
- Pan/zoom preserve a previous visible range for the Back control.

### Chart and diagnostics presentation
- Main chart container height increased from 282px to 306px on desktop (270px on narrow mobile screens).
- Z-Score chart remains at 180px, preserving the already enlarged lower chart.
- Improved chart borders, background, spacing, typography, hover/focus feedback, legend, tooltip cards, diagnostic cards, and mobile responsiveness.
- `Expected` and `Observed` remain available in the legend. No series title is added to the chart plot itself, avoiding duplicate/overlapping labels.

## 3. Statistical and operational invariants

No changes were made to:
- Base, Level, Sigma, Expected, or raw Z-Score calculations.
- m50 or m80 calibration.
- READY thresholds or missing-data policy.
- Collector V4 collection, retry, backfill, or storage.
- Dashboard API transformations.
- `outer_band_multiplier` values or existing series overrides.

The 1.10 outer-band multiplier already present in the R2 configuration is retained unchanged.

## 4. Verification

### Passed
- Focused Formula V3 dashboard tests: **9/9 passed**.
- Python compile check for `core`, `src`, and `web-dashboard/dashboard_api`: passed.
- TypeScript TSX transpile/syntax check using the globally available TypeScript transpiler: **0 syntax diagnostics**.
- Regression checks added for both mismatch counters and the new pan/toolbar controls.
- Existing `dist/index.html` asset-reference check passed.

### Environment-limited checks
- Full Python test discovery ran **84 tests**; **76 passed and 8 errored**. The eight errors occur in Baseline publication tests when Pandas attempts to write Parquet, because this environment has neither `pyarrow` nor `fastparquet`. These are missing runtime dependencies, not failures in the changed chart component.
- `npm run build` could not complete here. The extracted `node_modules` is incomplete/unwritable: TypeScript reports missing `vite/client` and `node` type definitions, and cannot create `node_modules/.tmp` (`EACCES`). The TSX transpile/syntax check passed, but this is not a substitute for the full project type-check.

**Required final local step:** On the development machine, in `web-dashboard`, restore/install the project's npm dependencies and run:

```powershell
npm ci
npm run build
```

If dependencies are already correctly installed and the lockfile is intentionally unchanged, `npm run build` alone is sufficient. The ZIP retains the existing generated `dist` output because Vite could not be run in this environment; the updated source becomes the served UI only after a successful local build.

## 5. Changed source files

- `web-dashboard/src/FormulaV3AnalysisChart.tsx`
- `web-dashboard/src/FormulaV3AnalysisChart.css`
- `tests/test_formula_v3_dashboard_tuning.py`
- `UPGRADE_REPORT_31-5_R3.md`

## Conclusion

R3 fixes the two reported missing-variable references in source and improves chart navigation and presentation without changing the anomaly model or Collector V4. The focused tests and syntax checks pass. A full frontend build remains to be confirmed after restoring the local npm dependencies.
