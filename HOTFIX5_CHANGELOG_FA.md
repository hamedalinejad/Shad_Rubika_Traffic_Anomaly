# HOTFIX5 — Change Log

## Critical correctness
- Fixed `int8` overflow in weekday/half-hour calibration bucket construction.
- Bumped Formula V4 algorithm revision to `4.3.8` and live cache model revision to `28` to invalidate artifacts/checkpoints built with the faulty bucket key.
- Added regression coverage for weekday bucket counts and 18-point incremental/full calibration-band parity.

## Performance
- Added safe typed-NumPy checkpoint serialization with zlib fallback when Arrow is unavailable; legacy JSON checkpoints remain readable.
- Reduced incremental history materialization to the required state columns and avoided unnecessary full-history sorting/copying.
- Added strict revision-summary/tail-only fast append with full-rebuild fallback on ambiguity.
- Deferred unused quantile output during profile/stress replay while preserving full causal history and exact outputs in the evaluated window.
- Added replay memory cleanup and release of unselected candidate frames.

## Dashboard alignment
- Canonicalized Observed chart timestamps to the same two-minute slots used by Formula V4 Base/Expected/Bands.
- Preserved the TypeScript Gap-aware point type guard and gap rendering.

## Data safety
- No raw SQLite rows, Hot/Cold data, Grafana queries, Item IDs, or Core Active Baseline pointers are modified.
- No artificial band widening or forced Expected-to-Observed adjustment was introduced.
