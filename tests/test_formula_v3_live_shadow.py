"""Focused contract tests for the Formula v3 live Shadow helpers."""
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.web_dashboard_live_formula_v3 import _normalise_observations, _slot


def test_two_minute_grid_phase_is_preserved():
    assert _slot(60_000) == 60_000
    assert _slot(180_000) == 180_000
    assert _slot(120_000) == 60_000
    assert _slot(240_000) == 180_000


def test_conflicting_and_interpolated_observations_are_not_filled():
    frame = _normalise_observations([
        {"source_ts": 60_000, "raw_value": 10, "grid_status": "unknown"},
        {"source_ts": 180_000, "raw_value": 11, "grid_status": "interpolated"},
        {"source_ts": 180_001, "raw_value": 12, "grid_status": "unknown"},
        {"source_ts": 180_002, "raw_value": 13, "grid_status": "unknown"},
        {"source_ts": 300_000, "raw_value": 14, "grid_status": "unknown"},
    ])
    assert frame["baseline_slot_timestamp_ms"].tolist() == [60_000, 300_000]
    assert frame["value"].tolist() == [10.0, 14.0]
