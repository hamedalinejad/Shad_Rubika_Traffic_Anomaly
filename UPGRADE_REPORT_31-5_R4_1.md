# R4.1 — TypeScript unused-variable correction

## Change
Removed the unused `outerBandLabel` declaration from `web-dashboard/src/FormulaV3AnalysisChart.tsx`.

The `outerBandMultiplier` remains in use by the calibration diagnostics and history metadata, so no statistical calculation or displayed coefficient was changed.

## Validation
- Confirmed `outerBandLabel` has no remaining references.
- Confirmed `outerBandMultiplier` remains referenced by the two intended UI diagnostics.
- The full local `npm run build` must be run in the user's development environment after restoring dependencies. The previous R4 environment could not complete a full build because its `node_modules` installation was incomplete.

## Algorithm direction
R4's separate Sessions impulse score is an experimental diagnostic, not the final recommended architecture. The next algorithm revision should be designed as one calibrated anomaly score that combines seasonal level deviation and short-term change deviation, with one operational threshold and a single main-graph anomaly marker. The absolute-versus-relative change transform and false-positive threshold must be selected through walk-forward backtesting on the actual Collector V4 Sessions history; they should not be guessed from synthetic examples.
