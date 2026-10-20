from collector.extract import ExtractError, extract_last_point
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


def test_extractor_skips_non_finite_and_out_of_range_samples():
    payload = {
        "results": {
            "A": {
                "frames": [{
                    "schema": {"fields": [
                        {"name": "clock*1000", "type": "time"},
                        {"name": "value", "type": "number"},
                    ]},
                    "data": {"values": [
                        [float("inf"), 1783197070000],
                        [float("nan"), float("inf")],
                    ]},
                }]
            }
        }
    }
    try:
        extract_last_point(
            payload,
            time_field_names=["clock*1000"],
            value_field_names=["value"],
        )
    except ExtractError:
        pass
    else:
        raise AssertionError("non-finite samples must not be accepted")


def test_normalizer_default_phase_is_observed_seventy_seconds():
    from collector.time_normalize import DEFAULT_PHASE_SEC

    assert DEFAULT_PHASE_SEC == 70


def test_retry_thresholds_follow_configured_policy():
    from collector.runner import _stale_thresholds

    cfg = {
        "events": {
            "policy": {
                "use_schedule_stale_thresholds": False,
                "stale_lag_seconds": 90,
                "stale_lag_error_seconds": 180,
            }
        }
    }

    assert _stale_thresholds(cfg, {}) == (90.0, 180.0)


def test_retry_thresholds_use_schedule_when_enabled():
    from collector.runner import _stale_thresholds

    cfg = {
        "schedule": {
            "expected_lag_seconds": 300,
            "stale_slack_seconds": 120,
            "stale_error_slack_seconds": 300,
        },
        "events": {"policy": {"use_schedule_stale_thresholds": True}},
    }

    assert _stale_thresholds(cfg, {}) == (420.0, 600.0)


def test_duplicate_streak_is_not_incremented_when_cycle_received_new_data():
    from collector import runner

    class RecordingEvents:
        def __init__(self):
            self.rows = []

        def emit(self, level, event_type, message, series_id=None, detail=None):
            self.rows.append((level, event_type, message, series_id, detail))

    runner._duplicate_streak.clear()
    events = RecordingEvents()
    result = {
        "timestamp_ms": 1783197310000,
        "value": 12,
        "lag_seconds": 300,
        "inserted": False,
    }

    runner._record_cycle_duplicate_outcome(
        "TEST_SERIES", result, True, events, {"duplicate_streak_warn": 1}
    )

    assert runner._duplicate_streak["TEST_SERIES"] == 0
    assert not [row for row in events.rows if row[1] == "duplicate_streak"]


def test_duplicate_streak_warns_on_configured_cycle_threshold():
    from collector import runner

    class RecordingEvents:
        def __init__(self):
            self.rows = []

        def emit(self, level, event_type, message, series_id=None, detail=None):
            self.rows.append((level, event_type, message, series_id, detail))

    runner._duplicate_streak.clear()
    events = RecordingEvents()
    result = {
        "timestamp_ms": 1783197310000,
        "value": 12,
        "lag_seconds": 300,
        "inserted": False,
    }

    for _ in range(3):
        runner._record_cycle_duplicate_outcome(
            "TEST_SERIES", result, False, events, {"duplicate_streak_warn": 3}
        )

    assert runner._duplicate_streak["TEST_SERIES"] == 3
    assert len([row for row in events.rows if row[1] == "duplicate_streak"]) == 1


def test_repeated_stale_sample_emits_only_one_stale_event_for_same_signature():
    from collector import runner

    class RecordingEvents:
        def __init__(self):
            self.rows = []

        def emit(self, level, event_type, message, series_id=None, detail=None):
            self.rows.append((level, event_type, message, series_id, detail))

    class FakeClient:
        endpoint_name = "test"

        def query(self, body):
            return {
                "results": {
                    "A": {
                        "frames": [{
                            "schema": {"fields": [
                                {"name": "clock*1000", "type": "time"},
                                {"name": "value", "type": "number"},
                            ]},
                            "data": {"values": [
                                [1783197310000],
                                [10],
                            ]},
                        }]
                    }
                }
            }

        def rebuild(self):
            return self

    class FakeBus:
        def publish(self, point):
            return False

    runner._last_stale_signature.clear()
    events = RecordingEvents()
    cfg = {
        "defaults": {
            "time_field_names": ["clock*1000"],
            "value_field_names": ["value"],
        },
        "schedule": {
            "expected_lag_seconds": 300,
            "stale_slack_seconds": 120,
            "stale_error_slack_seconds": 300,
        },
        "events": {
            "policy": {
                "use_schedule_stale_thresholds": True,
                "snap_event_min_offset_sec": 15,
            }
        },
    }
    series = {"series_id": "TEST_STALE", "query": {"refId": "A"}}

    runner._collect_series_once(
        cfg, FakeClient(), FakeBus(), events, series, phase_sec=70
    )
    runner._collect_series_once(
        cfg, FakeClient(), FakeBus(), events, series, phase_sec=70
    )

    stale_events = [row for row in events.rows if row[1] == "stale_data"]
    assert len(stale_events) == 1



def test_six_minute_new_point_triggers_retry():
    from collector.runner import _should_retry_data
    assert _should_retry_data({"inserted": True, "lag_seconds": 361}, 360.0)
