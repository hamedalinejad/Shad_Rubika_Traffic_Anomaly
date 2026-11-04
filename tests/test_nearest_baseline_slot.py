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
