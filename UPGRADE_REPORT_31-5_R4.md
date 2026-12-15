# Shad/Rubika Formula V3 — R4 Sessions Impulse + Six-Hour Window Fix

## Scope and safety

Base archive: `Shad_Rubika_Traffic_Anomaly31-5_UPGRADED_R3.zip`.

This update adds a Sessions-only short-term impulse detector and corrects how the live six-hour window is selected and rendered.

The following remain unchanged:
- Collector V4 collection, backfill, Hot/Cold SQLite storage, retry/recovery and raw values.
- Historical Formula V3 Base, Sigma, Level, Expected, raw Baseline Z-Score, m50/m80 calibration, bands and READY rules.
- Traffic anomaly logic.
- The configured outer-band multiplier (1.10).
- Existing API contracts except additional optional per-point Sessions impulse fields and the existing source-window audit display.

## 1. Sessions-only short-term impulse detector

A separate signal is now calculated only for `SHAD_RUBIKA_SESSIONS`.

It compares each two-minute log-change with the robust median of the seven immediately preceding two-minute log-changes. The current point is scored before it is added to the reference window, so the calculation is strictly past-only.

Parameters:
- Lookback: 7 prior steps = 14 minutes.
- Minimum prior steps: 5.
- Local robust scale: `max(1.4826 × MAD, 0.015)` in log1p change space.
- Minimum excess over recent trend: `0.05` log1p.
- Detection threshold: local impulse score >= +3 or <= -3.
- Only a positive actual step can be classified as an upward spike; only a negative actual step can be classified as a sudden drop.
- A data gap resets the short-term history. The detector never compares across a missing two-minute slot.
- No current or future point is used to calculate the prior reference.

The detector returns:
- `spike_score`
- `spike_detected`
- `spike_direction` (`UP` / `DOWN`)
- current two-minute log change
- recent median step
- excess over recent trend
- local robust scale

### Why this is separate from Baseline Z

The original Baseline Z-Score remains exactly as before. The new value is a *local impulse score*, not a replacement or rescaling of the historical Baseline Z. The m50/m80 calibrated limits apply only to Baseline Z. The impulse score has its own ±3 local threshold.

This separation prevents changes to Base, Level, Sigma, Expected, m50/m80, the prediction bands, and historical Z.

### Synthetic regression examples

Using a normal +1M-per-two-minute ramp:
- 19M -> 22M instead of the expected 20M is detected as an upward impulse; the quick return to 21M is detected as a downward impulse.
- 30M -> 34M instead of the expected 31M is also detected; the return to 32M is detected.
- The two upward local scores are within 1.0 of each other, showing that the detector uses relative log changes rather than raw session counts.
- A regular +1M ramp is not flagged.

These are deterministic synthetic tests, not measurements from the user's live SQLite data.

## 2. Sessions chart presentation

For the Sessions series only:
- Upward impulse points receive red markers on the main Observed graph.
- Sudden downward-return points receive blue markers.
- The lower chart displays an amber short-term impulse-score line alongside the unchanged purple Baseline Z-Score.
- Tooltip fields distinguish Baseline Z from local impulse score, show the event direction, and show the two-minute change and excess versus recent trend.
- Diagnostics include upward/downward impulse counts and the maximum absolute local impulse score.

Traffic does not receive this additional detector or markers.

## 3. Six-hour window correction

The API already accepted an explicit six-hour `from_ms` / `to_ms` window and read the V4 Hot + Cold stores over those bounds. The live Formula V3 evaluator also reads its 84-day causal history context and computes outputs for the requested timestamps.

The display issue was in the chart selection/rendering path:
- It built the main observed line only from READY model points, which could hide real source observations when some model points were in warm-up or not READY.
- It could select a saved historical artifact instead of the current live window merely because no live point was READY.

R4 corrects this:
- The main Observed line is built from the union of raw source timestamps and model timestamps, so every valid raw point in the requested six-hour window remains visible.
- Expected, bands and Z are drawn wherever the live model has those values; unavailable model points are not fabricated or marked normal.
- Live points take precedence over a saved historical artifact even during warm-up.
- A saved artifact is only used as the display fallback when there are no live model points **and** no live source observations.
- The dashboard now displays requested-window source slot coverage and Formula READY coverage for Sessions and Traffic.

The initial UI window remains Last 6 hours and slides forward during live refresh. Formula V3 continues to use its 84-day causal history context; it does not train the model on only six hours.

## 4. Cache safety

`_CACHE_MODEL_REVISION` was incremented from 15 to 16. Existing derived cache entries are therefore invalidated and recomputed once, so older cached point objects cannot omit the new Sessions impulse fields. Collector V4 raw data and its revision token are unchanged.

## 5. Verification

### Passed
- Targeted Python tests: **72 passed** across:
  - Sessions impulse detector
  - Formula V3 dashboard tuning and six-hour window checks
  - Live Formula V3 cache/restart tests
  - Level behavior tests
  - Collector V4 tests
- Python compile check for `core`, `src`, `collector_v4`, `web-dashboard/dashboard_api`, and `tests`: passed.
- TypeScript TSX syntax/transpile check for `FormulaV3AnalysisChart.tsx` and `SourceDashboardPage.tsx`: **0 diagnostics**.
- Synthetic tests cover upward spikes, downward returns, 19M/22M and 30M/34M examples, regular +1M ramp, gaps, and no future-data leakage.

### Full suite and environment limitations
- Full Python discovery: **92 tests total; 84 passed; 8 errored**. All eight errors are Baseline publication tests that require `pyarrow` or `fastparquet` to write Parquet. Neither engine is installed in this environment.
- Full `npm run build` could not be completed because the workspace has no complete `node_modules`; TypeScript reports missing `vite/client` and `node` type definitions. `npm ci` did not complete in this environment. The two modified TSX files passed syntax/transpile checks, but this is not a substitute for the full TypeScript project build.

**Required local build step:** In `web-dashboard` on the development machine, restore dependencies and run:

```powershell
npm ci
npm run build
```

The ZIP includes the updated TypeScript/CSS source and the prior `dist` output. Rebuild locally before launching the packaged dashboard so `dist` is regenerated from the R4 source.

## 6. Changed files

- `src/session_spike.py` (new)
- `web-dashboard/dashboard_api/web_dashboard_live_formula_v3.py`
- `web-dashboard/src/FormulaV3AnalysisChart.tsx`
- `web-dashboard/src/FormulaV3AnalysisChart.css`
- `web-dashboard/src/SourceDashboardPage.tsx`
- `tests/test_session_spike.py` (new)
- `tests/test_formula_v3_dashboard_tuning.py`
- `tests/test_formula_v3_live_shadow.py`
- `UPGRADE_REPORT_31-5_R4.md`

## Conclusion

R4 adds an independent, causal Sessions impulse signal for short-lived increases and returns, without changing historical Baseline Z or the statistical model. It also ensures the live six-hour source window remains visible during Formula warm-up and exposes source/READY coverage so missing historical samples can be diagnosed instead of silently hidden.
