# Shad/Rubika Formula V3 — R4.2 Display Smoothing + Historical Window Navigation

## Base and safety

Base archive: `Shad_Rubika_Traffic_Anomaly31-5_UPGRADED_R4_1.zip`.

R4.2 is deliberately a dashboard/display and navigation update. It does **not** change:
- Collector V4 ingestion, source quality, Hot/Cold SQLite, backfill, retry or raw telemetry.
- Formula V3 model calculations: Base, Level, Sigma, Expected, original Baseline Z-Score, m50/m80, outer-band multiplier, READY criteria or calibration.
- Sessions spike detector parameters, raw `spike_score`, `spike_detected`, event directions or main-chart markers.
- Traffic anomaly calculations.
- The 84-day causal history contract.

No Formula V3 cache model revision was incremented because no server-side statistical algorithm or cached model field changed.

## 1. Sessions impulse line — display-only smoothing

The amber Sessions impulse line now uses a causal, peak-preserving EMA for display:

`display_t = 0.45 × raw_t + 0.55 × display_(t-1)`

The filter resets when:
- A source/model point has no finite impulse score.
- The timestamp gap is greater than 180 seconds. Missing model timestamps are emitted as chart whitespace so the line does not visually bridge a data gap.
- A detector-confirmed event occurs.
- The absolute raw impulse score is at least 5.

For a detector-confirmed event or any raw score with `|score| >= 5`, the displayed point is the exact raw value. The filter resets so a high peak is not smeared into subsequent normal points.

The following remain raw and unchanged:
- Backend `spike_score`
- `spike_detected` and direction
- Main graph red/blue event markers
- Tooltip `SHORT-TERM IMPULSE`
- Diagnostics and event counts

The amber line is now labelled as a smoothed display; the tooltip continues to show the raw impulse score. The display line retains the existing ±8 chart clipping, while the tooltip can show the full raw score.

### Test on the supplied Sessions SQLite snapshot

On the latest available seven-day window:
- 1,669 valid source timestamps were returned.
- All 1,669 received READY Formula V3 points.
- 62 detector-confirmed impulse points were present.
- All 62 detector-confirmed points were preserved exactly in the display series.
- Median absolute consecutive plotted step: 0.831 raw → 0.288 smoothed.
- P90 absolute consecutive plotted step: 2.670 raw → 0.993 smoothed.

These are display smoothness measurements, not a claim that the anomaly detector became more accurate. The source window itself is incomplete: 1,669 of 5,041 expected two-minute slots (33.1%) were present in this uploaded snapshot, with a maximum gap of about 34.1 hours. Missing data is not interpolated.

## 2. Chart range controls now request real source data

Previously, chart-local `12h`, `24h` and `7d` controls only changed the visible viewport. They could not show points outside the six-hour source payload.

R4.2 connects the Formula V3 chart controls to the dashboard's source-window request:
- `15m`, `1h`, `6h`, `12h`, `24h`, `2d`, `3d`, `7d`
- Choosing a different duration requests the corresponding raw Collector V4 window and then requests Formula V3 points for those exact timestamps.
- If the requested duration is already loaded, the chart simply refits the existing window; it does not issue a redundant request.
- Changing duration while browsing history preserves the selected historical end timestamp instead of unexpectedly jumping to the latest data.
- The chart's left/right pan buttons still pan within the loaded window. At the left/right data boundary, another click requests the adjacent source window.
- The page-level Earlier/Later controls use the same adjacent-window navigation logic.
- The 90-day history navigator continues to move the selected window across retained history.
- The coverage label now reports the selected duration (for example `12-HOUR SOURCE WINDOW`) rather than always saying `SIX-HOUR WINDOW`.
- `Fit all` is renamed `Fit window` to clarify that it fits the currently selected source window, not all 90 days.

A single source-window request remains capped at seven days. The 90-day navigator can move a seven-day window through retained history. This cap matches the existing API validation and the derived cache tail capacity; it was not expanded without a separate performance review.

## 3. Historical Baseline and Z-Score calculation

The backend already supports historical Formula V3 evaluation. R4.2 connects the chart controls to that path and adds regression coverage; it does not invent a separate historical formula.

For every requested window:
- Raw chart points are read from Collector V4 Hot + Cold SQLite for the exact `from_ms` / `to_ms` interval.
- Formula V3 reads 84 days of causal history **before the earliest requested timestamp**.
- The read ends at the latest requested canonical slot; no later source samples are included.
- The walk-forward model calculates Base, Level, Sigma, Expected, Z, m50 and m80 at each requested timestamp using only prior observations.
- The response returns model points matched to the exact requested source timestamps.
- The 6,000-row derived cache tail is sufficient for the maximum seven-day request (approximately 5,043 two-minute slots including endpoints and allowance).
- Raw observed points remain visible even if a model point is not READY. Missing or insufficient historical context remains visibly WARMUP/INSUFFICIENT_REFERENCE; no expected value, band or Z-Score is fabricated.

### Validation against the supplied SQLite snapshot

The uploaded Sessions database was copied into an isolated test project and read through `read_graph_points` in read-only mode. The uploaded file itself was not modified.

| Requested window | Source timestamps | Formula matched | READY | Result |
|---|---:|---:|---:|---|
| Latest 12 hours | 152 | 152 | 152 | `shadow_ready` |
| Latest 7 days | 1,669 | 1,669 | 1,669 | `shadow_ready` |
| 12 hours, 14 days earlier | 361 | 361 | 361 | `shadow_ready` |
| 12 hours, 30 days earlier | 361 | 361 | 361 | `shadow_ready` |
| 12 hours, 80 days earlier | 325 | 325 | 0 | `shadow_warmup` |

The latest 12-hour window only contained 152 eligible source points, spanning about 5.03 hours; it therefore has 42.1% coverage of the expected 361 slots. The latest seven-day window contained 1,669 of 5,041 expected slots (33.1%). The Formula V3 model was READY for every eligible point, but the missing source intervals remain missing. The 80-day historical window correctly remained in warm-up because the uploaded database does not contain enough preceding seasonal history for those early timestamps.

This verifies the historical calculation path on the uploaded Sessions series at 12-hour, seven-day and older historical windows. Traffic uses the same range and Formula V3 request path, but no Traffic SQLite snapshot was included in this validation.

## 4. Verification

### Passed
- `tests.test_formula_v3_dashboard_tuning`: 13 tests.
- `tests.test_formula_v3_live_shadow`: 9 tests.
- `tests.test_formula_v3_level_mask`: 4 tests.
- `tests.test_collector_v4`: 42 tests.
- `tests.test_session_spike`: 6 tests.

**Targeted total: 74 tests passed.**

Also passed:
- Python `compileall` for `core`, `src`, `collector_v4`, `web-dashboard/dashboard_api` and `tests`.
- TypeScript TSX syntax/transpile check for `FormulaV3AnalysisChart.tsx` and `SourceDashboardPage.tsx`: zero syntax diagnostics.
- Actual SQLite historical-window evaluation described above.

### Production build limitation
`npm run build` could not complete in this environment. The partial dependency installation is missing the `vite/client` and `node` type definitions, so TypeScript project build stops with TS2688 before Vite runs. The two changed TSX files passed syntax/transpile validation, but that is not a substitute for the complete project build.

On the Windows development machine, run:

```powershell
cd web-dashboard
npm ci
npm run build
```

The ZIP includes the complete updated source and the prior packaged `dist` folder. Rebuild locally before launching the packaged dashboard so `dist` is regenerated from the R4.2 source.

## 5. Changed files

- `web-dashboard/src/FormulaV3AnalysisChart.tsx`
- `web-dashboard/src/SourceDashboardPage.tsx`
- `tests/test_formula_v3_dashboard_tuning.py`
- `UPGRADE_REPORT_31-5_R4_2.md`

No backend formula, Collector V4 source, raw database, configuration, or model cache revision was changed.

## Conclusion

R4.2 makes the amber Sessions impulse line easier to read without changing the raw anomaly score or hiding confirmed/strong peaks. It also makes chart range controls request actual historical Collector V4 samples and Formula V3 calculations, so the baseline and Z-Score are available for 12-hour, multi-day and older historical windows whenever the preceding history is sufficient. Source gaps and insufficient history remain explicit rather than being filled or mislabelled as normal.
