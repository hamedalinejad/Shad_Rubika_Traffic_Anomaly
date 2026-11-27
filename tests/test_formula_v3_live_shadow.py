"""Focused contract tests for the Formula v3 live Shadow helpers."""
import sys
from pathlib import Path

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

def test_frozen_historical_reference_projects_saved_v3_parameters_onto_live_data():
    from dashboard_api.web_dashboard_live_formula_v3 import (
        _build_frozen_reference_points,
        _latest_ready_artifact_anchor,
    )

    grid_ms = 120_000
    day_ms = 86_400_000
    week_ms = 7 * day_ms
    live_timestamp = 80 * week_ms + 60_000
    artifact_rows = []

    # Create all 42 exact seasonal reference candidates from the saved artifact.
    for week in range(1, 7):
        for offset in range(-3, 4):
            timestamp = live_timestamp - week * week_ms + offset * grid_ms
            artifact_rows.append({
                "source_ts": timestamp,
                "raw_value": 100.0 + week * 0.1 + offset * 0.01,
                "grid_status": "unknown",
                "artifact_status": "",
                "level": None,
                "m50": None,
                "m80": None,
            })

    # The latest READY historical row supplies the fixed Level and quantiles.
    anchor_timestamp = live_timestamp - 60 * grid_ms
    artifact_rows.append({
        "source_ts": anchor_timestamp,
        "raw_value": 105.0,
        "grid_status": "unknown",
        "artifact_status": "READY",
        "level": 0.08,
        "m50": 0.50,
        "m80": 1.10,
        "level_sample_count": 700,
        "calibration_sample_count": 9_800,
    })

    # An interpolated candidate must not be used to calculate the weekly Base.
    artifact_rows[0]["grid_status"] = "interpolated"

    anchor = _latest_ready_artifact_anchor(artifact_rows)
    assert anchor is not None
    assert anchor["timestamp_ms"] == anchor_timestamp
    assert anchor["level"] == 0.08
    assert anchor["m50"] == 0.50
    assert anchor["m80"] == 1.10

    live_rows = [{
        "source_ts": live_timestamp,
        "raw_value": 130.0,
        "grid_status": "unknown",
    }]
    points, metadata = _build_frozen_reference_points(
        [live_timestamp],
        artifact_rows,
        live_rows,
        {"sigma_floor": 0.07},
        anchor,
    )

    assert metadata["mode"] == "frozen_historical_v3_test_only"
    assert metadata["status"] == "available"
    assert metadata["not_operational_ready"] is True
    assert metadata["anchor_timestamp_ms"] == anchor_timestamp
    assert len(points) == 1
    point = points[0]
    assert point["status"] == "FROZEN_TEST"
    assert point["timestamp_ms"] == live_timestamp
    assert point["actual"] == 130.0
    assert point["expected"] is not None
    assert point["lower_50"] is not None
    assert point["upper_50"] is not None
    assert point["lower_80"] is not None
    assert point["upper_80"] is not None
    assert point["reference_count"] == 41
    assert point["level"] == 0.08
    assert point["m50"] == 0.50
    assert point["m80"] == 1.10
    assert point["anchor_timestamp_ms"] == anchor_timestamp
    assert point["status"] != "READY"


def test_frozen_historical_reference_requires_ready_artifact_anchor():
    from dashboard_api.web_dashboard_live_formula_v3 import _build_frozen_reference_points

    points, metadata = _build_frozen_reference_points(
        [60_000],
        [{"source_ts": 1, "raw_value": 10.0, "grid_status": "unknown"}],
        [],
        {"sigma_floor": 0.07},
    )

    assert points == []
    assert metadata["status"] == "unavailable"
    assert metadata["not_operational_ready"] is True

