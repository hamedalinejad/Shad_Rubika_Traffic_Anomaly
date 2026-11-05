from datetime import datetime

import pytest

from collector.schedule import IRAN, SeriesSchedule, next_collect_at, seconds_until_next_collect


@pytest.mark.parametrize(
    ("now", "delay", "expected"),
    [
        (datetime(2026, 7, 5, 0, 10, 0, tzinfo=IRAN), 25, 25),
        (datetime(2026, 7, 5, 0, 10, 26, tzinfo=IRAN), 25, 119),
        (datetime(2026, 7, 5, 0, 11, 0, tzinfo=IRAN), 25, 85),
        (datetime(2026, 7, 5, 0, 12, 30, tzinfo=IRAN), 22, 112),
        (datetime(2026, 7, 5, 0, 14, 0, tzinfo=IRAN), 25, 25),
    ],
)
def test_poll_is_always_scheduled_inside_an_even_minute(now, delay, expected):
    schedule = SeriesSchedule.from_cfg(
        {},
        {"schedule": {"phase_minute_mod": 0, "collect_delay_seconds": delay}},
    )
    seconds = seconds_until_next_collect(schedule, now)
    fire = next_collect_at(schedule, now)
    assert int(seconds) == expected
    assert fire.minute % 2 == 0
    assert fire.second == delay


def test_scheduler_does_not_shift_even_minute_anchor_when_searching_backwards():
    schedule = SeriesSchedule.from_cfg(
        {},
        {"schedule": {"phase_minute_mod": 0, "collect_delay_seconds": 25}},
    )
    now = datetime(2026, 7, 5, 0, 10, 0, tzinfo=IRAN)
    assert seconds_until_next_collect(schedule, now) == 25


def test_collect_delay_cannot_roll_poll_into_the_following_minute():
    with pytest.raises(ValueError, match="below 60"):
        SeriesSchedule.from_cfg(
            {},
            {"schedule": {"phase_minute_mod": 0, "collect_delay_seconds": 60}},
        )


def test_global_schedule_ignores_per_series_phase_override():
    cfg = {
        "time_grid": {"slot_seconds": 120},
        "schedule": {"phase_minute_mod": 0, "collect_delay_seconds": 25},
    }
    odd_series = {"schedule": {"phase_minute_mod": 1, "collect_delay_seconds": 25}}
    global_schedule = SeriesSchedule.from_cfg(cfg)
    per_series_schedule = SeriesSchedule.from_cfg(cfg, odd_series)
    assert global_schedule.phase_minute_mod == 0
    assert per_series_schedule.phase_minute_mod == 1


def test_duplicate_is_retried_inside_cycle_even_before_stale_threshold():
    from collector.runner import _should_retry_data

    result = {"inserted": False, "lag_seconds": 325}
    assert not _should_retry_data(result, 390)
    assert _should_retry_data(result, 390, retry_duplicate_within_cycle=True)


def test_freshness_attempts_fill_cycle_window_but_stay_bounded():
    from collector.runner import _freshness_attempt_limit

    assert _freshness_attempt_limit(110, 15, 4) == 8
    assert _freshness_attempt_limit(30, 15, 4) == 4
    assert _freshness_attempt_limit(110, 2, 4) == 20

def test_global_poll_phase_must_be_even_minute():
    with pytest.raises(ValueError, match="even-minute"):
        SeriesSchedule.from_cfg({"schedule": {"phase_minute_mod": 1}})


def test_live_sampling_grid_is_exactly_120_seconds():
    with pytest.raises(ValueError, match="exactly 120"):
        SeriesSchedule.from_cfg({"schedule": {"slot_seconds": 60}})

def test_poll_exactly_two_seconds_away_is_not_treated_as_already_due():
    schedule = SeriesSchedule.from_cfg(
        {"schedule": {"phase_minute_mod": 0, "collect_delay_seconds": 25}}
    )
    now = datetime(2026, 7, 5, 0, 10, 23, tzinfo=IRAN)
    target = next_collect_at(schedule, now)
    assert seconds_until_next_collect(schedule, now) == 2
    assert target == datetime(2026, 7, 5, 0, 10, 25, tzinfo=IRAN)
