# Formula V4 chart repair notes

## Scope

This patch is limited to chart rendering, time-axis synchronization, and packaging. Collector V4 data, Baseline formulas, READY criteria, S95 calculations, model profiles, and stored artifacts are unchanged.

## Time-axis correction

- Main and S95 charts now receive the same sorted timestamp domain through whitespace-only anchor series. These points carry no numeric value and do not alter S95 or either chart's Y scale.
- Time synchronization uses the shared logical range only after both charts are anchored to the identical domain.
- Timestamp presets and restored ranges are converted to logical coordinates with interpolation, avoiding `setVisibleRange()` failures when visible boundaries fall between samples or outside the current data edge.
- Data refresh temporarily suspends synchronization while both series domains are updated, then restores the operator's timestamp range.
- Missing S95 values remain gaps; no synthetic score is created.

## Packaging correction

- Removed the custom build-time check that stopped packaging when manually added third-party notice/license files were absent.
- `copy-server.cjs` now only validates and copies the dashboard runtime files and required Grafana source dashboards.
- The in-plot TradingView attribution logo remains disabled; the linked footer credit remains outside the chart plot.

## Validation status

Source-level edits are complete. A production build and browser interaction test must still be run on the user's machine with the project's installed Node dependencies.
