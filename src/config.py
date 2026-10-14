"""
Finalized operational config for SHAD + RUBIKA traffic anomaly.

Decision summary (from experiments):
- ONE production baseline (raw), not multiple parallel baselines.
- All detection stats live as columns in that single table.
- Group key: series_id + weekday_index + slot_index.
- Default history window: 60 days (adaptive to recent level).
- Smooth-5 remains optional lab only (not production).
- Alert rule (detection phase): L1 or L2 on center AND neighbor support ±3.
"""

from __future__ import annotations

# Baseline
DEFAULT_WINDOW_DAYS = 60          # rolling window; None = all historical rows
MIN_SAMPLES_READY = 7
GROUP_COLS = ["series_id", "weekday_index", "slot_index"]

BASELINE_COLUMNS = [
    "series_id",
    "weekday_index",
    "slot_index",
    "count",
    "median",      # L1 reference
    "mad",         # L2 reference
    "mean",
    "std",
    "p10",         # L3 lower band
    "p25",
    "p75",
    "p90",         # L3 upper band
    "iqr",
    "min",
    "max",
    "status",      # READY | INSUFFICIENT
]

# Detection thresholds (mid profile from tests)
THRESH_HIGH_PCT = 15.0
THRESH_LOW_PCT = -20.0
THRESH_ROBUST_Z = 2.5
MAD_SCALE = 1.4826

# Persistence / neighborhood (production alert gate)
NEIGHBOR_RADIUS = 3
MIN_NEIGHBOR_FLAGS = 1   # at least one neighbor must also flag

# Lab only
SMOOTH_WINDOW_LAB = 5
