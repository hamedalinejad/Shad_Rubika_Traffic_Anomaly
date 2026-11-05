from collector.extract import ExtractError, extract_last_point



def test_canonical_sample_on_odd_minute_zero_is_accepted_unchanged():
    # 2026-07-05 00:01:00 Asia/Tehran
    from collector.time_normalize import check_grid_timestamp_ms

    timestamp_ms = 1783197060000
    result = check_grid_timestamp_ms(timestamp_ms)
    assert result.on_grid is True
    assert result.timestamp_ms == timestamp_ms
    assert result.offset_ms == 0


def test_off_grid_ten_second_sample_is_reported_not_snapped():
    # 00:01:10 must never be moved onto the :01:00 grid.
    from collector.time_normalize import check_grid_timestamp_ms

    result = check_grid_timestamp_ms(1783197070000)
    assert result.on_grid is False
    assert result.timestamp_ms == 1783197070000
    assert result.offset_ms == 10_000


def test_non_zero_milliseconds_are_off_grid():
    from collector.time_normalize import check_grid_timestamp_ms

    assert check_grid_timestamp_ms(1783197060001).on_grid is False


def test_even_minute_sample_is_off_grid():
    # 00:02:00 Asia/Tehran
    from collector.time_normalize import check_grid_timestamp_ms

    assert check_grid_timestamp_ms(1783197120000).on_grid is False


def test_epoch_phase_matches_asia_tehran_odd_minute_labels():
    from datetime import datetime
    from collector.schedule import IRAN
    from collector.time_normalize import DEFAULT_PHASE_SEC, SLOT_MS, check_grid_timestamp_ms

    for hour, minute in [(0, 1), (0, 3), (0, 5), (0, 7), (23, 59)]:
        local = datetime(2026, 7, 5, hour, minute, 0, tzinfo=IRAN)
        ts_ms = int(local.timestamp() * 1000)
        assert ts_ms % SLOT_MS == DEFAULT_PHASE_SEC * 1000
        assert check_grid_timestamp_ms(ts_ms).on_grid is True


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


def test_normalizer_default_phase_is_confirmed_sixty_seconds():
    from collector.time_normalize import DEFAULT_PHASE_SEC

    assert DEFAULT_PHASE_SEC == 60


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
                                [1783197300000],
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

    runner._last_status_by_series.clear()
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
        cfg, FakeClient(), FakeBus(), events, series, phase_sec=60
    )
    runner._collect_series_once(
        cfg, FakeClient(), FakeBus(), events, series, phase_sec=60
    )

    stale_events = [row for row in events.rows if row[1] in {"stale_warning", "stale_error"}]
    assert len(stale_events) == 1



def test_six_minute_new_point_triggers_retry():
    from collector.runner import _should_retry_data
    assert _should_retry_data({"inserted": True, "lag_seconds": 361}, 360.0)


def test_poll_fires_on_even_minute_availability_boundary():
    from datetime import datetime
    from collector.schedule import IRAN, SeriesSchedule, seconds_until_next_collect

    sched = SeriesSchedule.from_cfg({}, {"schedule": {"phase_minute_mod": 0, "collect_delay_seconds": 22}})
    # at 00:10:00 the next poll is 00:10:22, when Grafana shows the 00:05 sample
    assert seconds_until_next_collect(sched, datetime(2026, 7, 5, 0, 10, 0, tzinfo=IRAN)) == 22
    # at 00:12:30 the next poll is 00:14:22
    assert seconds_until_next_collect(sched, datetime(2026, 7, 5, 0, 12, 30, tzinfo=IRAN)) == 112


def test_slow_source_cadence_extends_retry_deadline_and_avoids_duplicate_retry_bursts():
    from collector.runner import _retry_lag_threshold, _should_retry_data

    cfg = {
        "poll": {"interval_seconds": 120},
        "schedule": {
            "expected_lag_seconds": 300,
            "retry_lag_tolerance_seconds": 90,
        },
    }
    series = {"schedule": {"source_interval_seconds": 300}}

    threshold = _retry_lag_threshold(cfg, series)
    assert threshold == 570.0
    assert not _should_retry_data({"inserted": False, "lag_seconds": 550}, threshold)
    assert _should_retry_data({"inserted": False, "lag_seconds": 571}, threshold)


def test_slow_cadence_duplicate_streak_does_not_emit_redundant_warning():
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
        "lag_seconds": 550,
        "inserted": False,
    }
    for _ in range(3):
        runner._record_cycle_duplicate_outcome(
            "BDC_SLOW_SERIES",
            result,
            False,
            events,
            {"duplicate_streak_warn": 3},
            suppress_warning=True,
        )

    assert runner._duplicate_streak["BDC_SLOW_SERIES"] == 3
    assert not [row for row in events.rows if row[1] == "duplicate_streak"]


def test_extractor_does_not_silently_fallback_when_value_alias_is_wrong():
    payload = {
        "results": {
            "A": {
                "frames": [{
                    "schema": {"fields": [
                        {"name": "clock*1000", "type": "time"},
                        {"name": "UnexpectedAlias", "type": "number"},
                    ]},
                    "data": {"values": [
                        [1783197310000],
                        [12],
                    ]},
                }]
            }
        }
    }
    try:
        extract_last_point(
            payload,
            time_field_names=["clock*1000"],
            value_field_names=["ExpectedAlias"],
        )
    except ExtractError:
        pass
    else:
        raise AssertionError("an unexpected Grafana value alias must fail explicitly")



def test_bdc_five_minute_cadence_uses_non_false_positive_stale_thresholds():
    from collector.runner import _stale_thresholds

    cfg = {
        "schedule": {
            "expected_lag_seconds": 300,
            "stale_slack_seconds": 120,
            "stale_error_slack_seconds": 300,
        }
    }
    series = {
        "series_id": "MCI_BDC_EDGE_SESSIONS_INT",
        "schedule": {
            "source_interval_seconds": 300,
            "expected_lag_seconds": 300,
            "stale_slack_seconds": 300,
            "stale_error_slack_seconds": 600,
        },
    }

    # Observed normal BDC lag in the supplied logs reached ~550 seconds.
    # A warning must not be raised at the previous 420-second threshold.
    assert _stale_thresholds(cfg, series) == (600.0, 900.0)
