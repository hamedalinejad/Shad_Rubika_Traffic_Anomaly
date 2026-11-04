from __future__ import annotations

import pytest

from core.features import (
    features_from_nearest_grid_timestamp_ms,
    nearest_grid_timestamp_ms,
)


def test_off_grid_source_timestamp_maps_to_nearest_baseline_slot_without_mutating_raw_value():
    raw_timestamp_ms = 1793823775000  # 2026-11-04 23:52:55 Asia/Tehran

    slot_timestamp_ms, offset_ms = nearest_grid_timestamp_ms(raw_timestamp_ms)
    features = features_from_nearest_grid_timestamp_ms(raw_timestamp_ms)

    assert raw_timestamp_ms == 1793823775000
    assert slot_timestamp_ms == 1793823780000  # 23:53:00 Asia/Tehran
    assert offset_ms == 5000
    assert features["baseline_slot_timestamp_ms"] == slot_timestamp_ms
    assert features["baseline_slot_offset_ms"] == offset_ms
    assert features["datetime_iran"] == "2026-11-04 23:53:00"


def test_two_raw_samples_can_share_a_baseline_slot_without_being_coerced():
    first_raw = 1793823468000
    second_raw = 1793823469000

    first_slot, _ = nearest_grid_timestamp_ms(first_raw)
    second_slot, _ = nearest_grid_timestamp_ms(second_raw)

    assert first_raw != second_raw
    assert first_slot == second_slot


def test_exact_half_slot_tie_maps_to_earlier_slot_deterministically():
    slot_timestamp_ms, offset_ms = nearest_grid_timestamp_ms(120000)

    assert slot_timestamp_ms == 60000
    assert offset_ms == 60000


@pytest.mark.parametrize("timestamp_ms", [0, -1, float("nan"), float("inf"), 1.5])
def test_invalid_source_timestamps_are_rejected(timestamp_ms):
    with pytest.raises(Exception):
        nearest_grid_timestamp_ms(timestamp_ms)



class _BaselineMustNotBeRead:
    def lookup(self, *args, **kwargs):
        raise AssertionError("stale samples must be rejected before Baseline lookup")


class _EvaluationsMustNotBeWritten:
    def save_many(self, rows):
        raise AssertionError("stale samples must not create rule evaluations")


def test_very_old_bus_point_is_skipped_without_advancing_live_state():
    from core.pipeline import process_point

    state = {"last_timestamp_ms": 1793823000000, "last_value": 100.0}
    before = dict(state)
    result = process_point(
        {
            "series_id": "SHAD_RUBIKA_TRAFFIC_IN",
            "source_timestamp_ms": 1793823775000,
            "value_raw": 123.0,
            # The original collection was fresh; the row became stale while queued.
            "source_lag_seconds": 0.5,
            "collected_at_utc": "2026-11-04T20:27:45.762Z",
        },
        _BaselineMustNotBeRead(),
        bl_state=state,
        core_cfg={"freshness": {"max_source_age_seconds": 600}},
        evaluations=_EvaluationsMustNotBeWritten(),
    )

    assert result["label"] == "STALE_SAMPLE"
    assert result["skip_reason"] == "source_data_too_old"
    assert result["source_lag_seconds"] > 600.0
    assert state == before


def test_future_dated_bus_point_is_skipped_before_live_state_advances():
    from datetime import datetime, timedelta, timezone
    from core.pipeline import process_point

    state = {}
    future_timestamp_ms = int(
        (datetime.now(timezone.utc) + timedelta(seconds=30)).timestamp() * 1000
    )
    result = process_point(
        {
            "series_id": "SHAD_RUBIKA_TRAFFIC_IN",
            "source_timestamp_ms": future_timestamp_ms,
            "value_raw": 123.0,
            "source_lag_seconds": -30.0,
            "collected_at_utc": datetime.now(timezone.utc).isoformat(),
        },
        _BaselineMustNotBeRead(),
        bl_state=state,
        core_cfg={"freshness": {"max_source_age_seconds": 600, "max_future_skew_seconds": 5}},
        evaluations=_EvaluationsMustNotBeWritten(),
    )

    assert result["label"] == "STALE_SAMPLE"
    assert result["skip_reason"] == "future_source_timestamp"
    assert state == {}



def test_legacy_bus_row_without_lag_metadata_uses_timestamp_age_fallback():
    from datetime import datetime, timedelta, timezone
    from core.pipeline import process_point

    old_timestamp_ms = int(
        (datetime.now(timezone.utc) - timedelta(days=90)).timestamp() * 1000
    )
    result = process_point(
        {
            "series_id": "SHAD_RUBIKA_TRAFFIC_IN",
            "source_timestamp_ms": old_timestamp_ms,
            "value_raw": 123.0,
        },
        _BaselineMustNotBeRead(),
        bl_state={},
        core_cfg={"freshness": {"max_source_age_seconds": 600}},
        evaluations=_EvaluationsMustNotBeWritten(),
    )

    assert result["label"] == "STALE_SAMPLE"
    assert result["skip_reason"] == "source_data_too_old"
    assert result["source_lag_seconds"] >= 89 * 24 * 60 * 60
