from collector.extract import extract_last_point
from collector.time_normalize import normalize_timestamp_ms


def test_observed_timestamp_phase_preserves_odd_minute_ten_seconds():
    # 2026-07-05 00:01:10 Asia/Tehran from the production sample.
    timestamp_ms = 1783197070000
    result = normalize_timestamp_ms(timestamp_ms, phase_sec=70)
    assert result.normalized_ms == timestamp_ms
    assert result.snapped is False
    assert result.offset_sec == 0


def test_extractor_chooses_max_timestamp_not_last_array_element():
    payload = {
        "results": {
            "A": {
                "frames": [{
                    "schema": {"fields": [
                        {"name": "clock*1000", "type": "time"},
                        {"name": "Shad-Traffic", "type": "number"},
                    ]},
                    "data": {"values": [
                        [1783197190000, 1783197070000, 1783197310000],
                        [11, 10, 12],
                    ]},
                }]
            }
        }
    }
    assert extract_last_point(
        payload,
        time_field_names=["clock*1000", "time"],
        value_field_names=["Shad-Traffic", "value"],
    ) == (1783197310000, 12)
