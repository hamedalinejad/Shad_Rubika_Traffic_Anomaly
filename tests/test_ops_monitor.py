from __future__ import annotations

from core.ops_monitor import OpsMonitor, apply_ops_actions
from core.stores import AlertStore


def _monitor(**overrides):
    cfg = {
        "enabled": True,
        "expected_lag_seconds": 300,
        "point_change": {
            "enabled": True,
            "high_pct": 20.0,
            "low_pct": -20.0,
            "warn_after_hits": 1,
            "critical_after_hits": 2,
            "max_comparison_gap_slots": 1.5,
        },
        "missing_data": {
            "enabled": True,
            "warn_after_missed_slots": 1,
            "critical_after_missed_slots": 2,
            "never_seen_warn_after_seconds": 420,
            "never_seen_critical_after_seconds": 540,
        },
        "flatline": {"enabled": False, "warn_after_hits": 3, "critical_after_hits": 5},
    }
    cfg.update(overrides)
    return OpsMonitor(cfg=cfg)


def test_expected_grafana_lag_does_not_trigger_missing_data():
    monitor = _monitor()
    now_ms = 1_800_000_000_000
    last_ts = now_ms - 300_000

    actions = monitor.evaluate_silence(
        "SERIES_A", last_ts, now_ms=now_ms, interval_seconds=120,
        expected_lag_seconds=300, context={"panel_title": "WAN traffic", "axis_name": "RX"},
    )

    assert not [a for a in actions if a["action"] == "open" and a["direction"] == "MISSING"]


def test_missing_data_warns_then_escalates_after_expected_lag_plus_two_slots():
    monitor = _monitor()
    last_ts = 1_800_000_000_000

    warning_actions = monitor.evaluate_silence(
        "SERIES_A", last_ts, now_ms=last_ts + 420_000, interval_seconds=120,
        expected_lag_seconds=300,
    )
    warning = next(a for a in warning_actions if a["action"] == "open")
    assert warning["severity"] == "warning"
    assert warning["detail"]["missed_slots"] == 1
    assert warning["detail"]["expected_lag_seconds"] == 300

    critical_actions = monitor.evaluate_silence(
        "SERIES_A", last_ts, now_ms=last_ts + 540_000, interval_seconds=120,
        expected_lag_seconds=300,
    )
    critical = next(a for a in critical_actions if a["action"] == "open")
    assert critical["severity"] == "critical"
    assert critical["detail"]["missed_slots"] == 2


def test_never_seen_series_gets_warning_then_critical_after_grace():
    monitor = _monitor()
    start = 1_800_000_000_000

    grace_actions = monitor.evaluate_silence(
        "NEW_SERIES", None, now_ms=start, interval_seconds=120, expected_lag_seconds=300,
    )
    grace = next(action for action in grace_actions if action["direction"] == "MISSING")
    assert grace["action"] == "resolve"
    assert grace["detail"]["reason"] == "within_never_seen_grace"
    assert grace["detail"]["missed_slots"] == 0
    warning_actions = monitor.evaluate_silence(
        "NEW_SERIES", None, now_ms=start + 420_000, interval_seconds=120, expected_lag_seconds=300,
    )
    assert next(a for a in warning_actions if a["action"] == "open")["severity"] == "warning"
    critical_actions = monitor.evaluate_silence(
        "NEW_SERIES", None, now_ms=start + 540_000, interval_seconds=120, expected_lag_seconds=300,
    )
    assert next(a for a in critical_actions if a["action"] == "open")["severity"] == "critical"


def test_recovered_series_resolves_missing_alert_with_detailed_reason():
    monitor = _monitor()
    last_ts = 1_800_000_000_000
    warning_actions = monitor.evaluate_silence(
        "SERIES_A", last_ts, now_ms=last_ts + 420_000, interval_seconds=120, expected_lag_seconds=300,
    )
    assert next(a for a in warning_actions if a["action"] == "open")
    recovered = monitor.evaluate_silence(
        "SERIES_A", last_ts, now_ms=last_ts + 330_000, interval_seconds=120, expected_lag_seconds=300,
    )
    resolution = next(a for a in recovered if a["action"] == "resolve")
    assert resolution["direction"] == "MISSING"
    assert resolution["detail"]["reason"] == "recovered_within_threshold"


def test_percent_change_escalates_from_warning_to_critical_on_consecutive_slots():
    monitor = _monitor()
    start = 1_800_000_000_000
    assert monitor.on_point("S", start, 100, interval_seconds=120) == []

    first = monitor.on_point("S", start + 120_000, 125, interval_seconds=120, context={"panel_title": "WAN", "axis_name": "RX"})
    warning = next(a for a in first if a["action"] == "open")
    assert warning["severity"] == "warning"
    assert warning["detail"]["percent_change"] == 25.0
    assert warning["detail"]["previous_value"] == 100.0
    assert warning["detail"]["axis_name"] == "RX"

    second = monitor.on_point("S", start + 240_000, 157, interval_seconds=120)
    critical = next(a for a in second if a["action"] == "open")
    assert critical["severity"] == "critical"
    assert critical["detail"]["streak"] == 2


def test_in_band_change_resolves_spike_alert():
    monitor = _monitor()
    start = 1_800_000_000_000
    monitor.on_point("S", start, 100)
    actions = monitor.on_point("S", start + 120_000, 125)
    assert any(a["action"] == "open" for a in actions)
    recovery = monitor.on_point("S", start + 240_000, 126)
    assert any(a["action"] == "resolve" and a["direction"] == "SPIKE_UP" for a in recovery)


def test_direction_reversal_resolves_old_alert_before_opening_opposite_direction():
    monitor = _monitor()
    start = 1_800_000_000_000
    monitor.on_point("S", start, 100)

    upward = monitor.on_point("S", start + 120_000, 130)
    assert any(a["action"] == "open" and a["direction"] == "SPIKE_UP" for a in upward)

    reversal = monitor.on_point("S", start + 240_000, 95)
    assert any(
        a["action"] == "resolve"
        and a["direction"] == "SPIKE_UP"
        and a["detail"]["reason"] == "direction_reversed"
        for a in reversal
    )
    assert any(a["action"] == "open" and a["direction"] == "SPIKE_DOWN" for a in reversal)
    assert monitor.snapshot("S")["change_direction"] == "SPIKE_DOWN"


def test_duplicate_or_out_of_order_point_does_not_rewind_or_escalate():
    monitor = _monitor()
    start = 1_800_000_000_000
    monitor.on_point("S", start, 100)
    monitor.on_point("S", start + 120_000, 125)
    before = monitor.snapshot("S")

    assert monitor.on_point("S", start + 120_000, 200) == []
    assert monitor.on_point("S", start + 60_000, 50) == []
    assert monitor.snapshot("S") == before


def test_large_gap_breaks_consecutive_change_streak_and_is_not_compared():
    monitor = _monitor()
    start = 1_800_000_000_000
    monitor.on_point("S", start, 100)
    first = monitor.on_point("S", start + 120_000, 130)
    assert any(a["action"] == "open" for a in first)

    after_gap = monitor.on_point("S", start + 360_000, 260)
    assert any(a["action"] == "resolve" and a["direction"] == "SPIKE_UP" for a in after_gap)
    assert not any(a["action"] == "open" and a["direction"].startswith("SPIKE") for a in after_gap)
    assert monitor.snapshot("S")["change_streak"] == 0


def test_flatline_rule_is_opt_in_and_escalates_when_enabled():
    cfg = {
        "flatline": {"enabled": True, "warn_after_hits": 2, "critical_after_hits": 3}
    }
    monitor = _monitor(**cfg)
    start = 1_800_000_000_000
    monitor.on_point("S", start, 0)
    assert monitor.on_point("S", start + 120_000, 0) == []
    warning_actions = monitor.on_point("S", start + 240_000, 0)
    assert next(a for a in warning_actions if a["direction"] == "FLATLINE")["severity"] == "warning"
    critical_actions = monitor.on_point("S", start + 360_000, 0)
    assert next(a for a in critical_actions if a["direction"] == "FLATLINE")["severity"] == "critical"
    recovery = monitor.on_point("S", start + 480_000, 5)
    assert any(a["action"] == "resolve" and a["direction"] == "FLATLINE" for a in recovery)


def test_alert_updates_title_escalation_history_and_monitor_state_are_persisted_atomically(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    first_state = {"last_timestamp_ms": 123, "last_value": 100.0, "monitored_since_ms": 100}
    first = {
        "action": "open", "direction": "SPIKE_UP", "series_id": "S",
        "severity": "warning", "title": "WAN RX +25%",
        "detail": {"rule": "point_change", "percent_change": 25, "axis_name": "RX"},
    }
    result = apply_ops_actions(store, [first], state_updates={"S": first_state})
    assert result["opened"] == 1
    assert store.load_ops_states()["S"] == first_state
    assert store.open_alerts(10)[0]["title"] == "WAN RX +25%"

    critical_state = {**first_state, "last_timestamp_ms": 243, "last_value": 130.0}
    second = {
        **first,
        "severity": "critical",
        "title": "WAN RX +30% (hit 2)",
        "detail": {"rule": "point_change", "percent_change": 30, "axis_name": "RX", "streak": 2},
    }
    result = apply_ops_actions(store, [second], state_updates={"S": critical_state})
    assert result["updated"] == 1
    assert store.open_alerts(10)[0]["severity"] == "critical"
    assert store.open_alerts(10)[0]["title"] == "WAN RX +30% (hit 2)"
    assert store.load_ops_states()["S"]["last_timestamp_ms"] == 243

    history = store.alert_history(10)
    assert [row["event_type"] for row in reversed(history)] == ["OPENED", "ESCALATED"]

    resolved = {"action": "resolve", "direction": "SPIKE_UP", "series_id": "S", "detail": {"reason": "back_within_threshold"}}
    apply_ops_actions(store, [resolved], state_updates={"S": critical_state})
    assert store.open_alerts(10) == []
    assert store.alert_history(10)[0]["event_type"] == "RESOLVED"


def test_per_series_rule_overrides_replace_global_thresholds_and_escalation():
    monitor = _monitor(series_overrides={
        "CUSTOM": {
            "point_change": {
                "high_pct": 30.0,
                "low_pct": -30.0,
                "warn_after_hits": 1,
                "critical_after_hits": 2,
            },
            "missing_data": {
                "warn_after_missed_slots": 2,
                "critical_after_missed_slots": 3,
            },
        }
    })
    start = 1_800_000_000_000
    monitor.on_point("CUSTOM", start, 100, interval_seconds=120)

    # Global threshold is 20%; this series overrides it to 30%.
    assert monitor.on_point("CUSTOM", start + 120_000, 125, interval_seconds=120) == []
    warning = monitor.on_point("CUSTOM", start + 240_000, 166, interval_seconds=120)
    alert = next(item for item in warning if item["action"] == "open")
    assert alert["severity"] == "warning"
    assert alert["detail"]["high_pct"] == 30.0

    # Series-specific missing-data thresholds are evaluated after 300 s
    # of expected upstream lag has already been subtracted.
    assert not [
        item for item in monitor.evaluate_silence(
            "CUSTOM", start, now_ms=start + 420_000,
            interval_seconds=120, expected_lag_seconds=300,
        ) if item["action"] == "open"
    ]
    at_two_slots = monitor.evaluate_silence(
        "CUSTOM", start, now_ms=start + 540_000,
        interval_seconds=120, expected_lag_seconds=300,
    )
    assert next(item for item in at_two_slots if item["action"] == "open")["severity"] == "warning"
    at_three_slots = monitor.evaluate_silence(
        "CUSTOM", start, now_ms=start + 660_000,
        interval_seconds=120, expected_lag_seconds=300,
    )
    assert next(item for item in at_three_slots if item["action"] == "open")["severity"] == "critical"


def test_monitored_catalog_discovers_enabled_axes_and_uses_series_lag_metadata(monkeypatch):
    from core import worker

    from core import catalog as catalog_module

    monkeypatch.setattr(catalog_module, "load_collector_config_soft", lambda: {
        "bus": {"table": "points"},
        "series": [
        {
            "series_id": "AXIS_A",
            "enabled": True,
            "bus_table": "points_axis_a",
            "panel_title": "Router A traffic",
            "axis_name": "RX",
            "panel_id": 11,
            "itemid": "1001",
            "dashboard_url": "http://grafana.local/d/abc/router",
            "query_file": "config/queries/axis_a.json",
            "schedule": {"slot_seconds": 120, "expected_lag_seconds": 300},
            "priority": 10,
        },
        {
            "series_id": "AXIS_B",
            "enabled": True,
            "bus_table": "points_axis_b",
            "axis_name": "TX",
            "schedule": {"slot_seconds": 120},
        },
        ],
    })
    config = {
        "bus": {"table": "points"},
        "time": {"slot_minutes": 2},
        "ops_monitor": {
            "auto_discover_collector_series": True,
            "expected_lag_seconds": 240,
            "series_overrides": {
                "AXIS_A": {"interval_seconds": 90, "expected_lag_seconds": 480},
                "CUSTOM_SERIES": {"interval_seconds": 150, "expected_lag_seconds": 180},
            },
        },
        "series": {
            "AXIS_A": {"enabled": True, "panel_title": "Core override"},
            "CUSTOM_SERIES": {
                "enabled": True,
                "bus_table": "points_custom",
                "panel_title": "Custom counter",
                "interval_seconds": 60,
                "expected_lag_seconds": 90,
            },
            "OFF_SERIES": {"enabled": False},
        },
    }

    catalog = worker._monitored_catalog(config)
    by_id = {row["series_id"]: row for row in catalog}

    assert set(by_id) == {"AXIS_A", "AXIS_B", "CUSTOM_SERIES"}
    assert by_id["AXIS_A"]["bus_table"] == "points_axis_a"
    assert by_id["AXIS_A"]["expected_lag_seconds"] == 480
    assert by_id["AXIS_A"]["interval_seconds"] == 90
    assert by_id["AXIS_A"]["panel_title"] == "Core override"
    assert by_id["AXIS_A"]["axis_name"] == "RX"
    assert by_id["AXIS_A"]["dashboard_url"] == "http://grafana.local/d/abc/router"
    assert by_id["AXIS_B"]["expected_lag_seconds"] == 240
    assert by_id["CUSTOM_SERIES"]["expected_lag_seconds"] == 180
    assert by_id["CUSTOM_SERIES"]["interval_seconds"] == 150


def test_zero_transition_is_warning_by_default_when_hit_threshold_is_not_met():
    monitor = _monitor(
        point_change={
            "enabled": True,
            "high_pct": 20,
            "low_pct": -20,
            "warn_after_hits": 1,
            "critical_after_hits": 2,
            "alert_zero_transition": True,
        }
    )
    monitor.on_point("SERIES_A", 1_800_000_000_000, 0.0, interval_seconds=120)
    actions = monitor.on_point("SERIES_A", 1_800_000_120_000, 100.0, interval_seconds=120)
    opened = [action for action in actions if action.get("action") == "open"]
    assert len(opened) == 1
    assert opened[0]["severity"] == "warning"
    assert opened[0]["detail"]["immediate_critical"] is False
    assert opened[0]["detail"]["critical_trigger"] is None
    assert "Critical requires 2 consecutive" in opened[0]["detail"]["explanation"]


def test_zero_transition_can_be_explicitly_configured_as_immediate_critical():
    monitor = _monitor(
        point_change={
            "enabled": True,
            "high_pct": 20,
            "low_pct": -20,
            "warn_after_hits": 1,
            "critical_after_hits": 3,
            "alert_zero_transition": True,
            "zero_transition_critical": True,
        }
    )
    monitor.on_point("SERIES_A", 1_800_000_000_000, 0.0, interval_seconds=120)
    actions = monitor.on_point("SERIES_A", 1_800_000_120_000, 100.0, interval_seconds=120)
    opened = [action for action in actions if action.get("action") == "open"]
    assert len(opened) == 1
    assert opened[0]["severity"] == "critical"
    assert opened[0]["detail"]["critical_trigger"] == "configured_zero_transition_override"



def test_immediate_magnitude_threshold_is_explicit_and_can_escalate_first_hit():
    monitor = _monitor(
        point_change={
            "enabled": True,
            "high_pct": 20,
            "low_pct": -20,
            "critical_pct": 30,
            "warn_after_hits": 1,
            "critical_after_hits": 2,
        }
    )
    monitor.on_point("SERIES_A", 1_800_000_000_000, 100.0, interval_seconds=120)
    actions = monitor.on_point("SERIES_A", 1_800_000_120_000, 131.0, interval_seconds=120)
    opened = [action for action in actions if action.get("action") == "open"]
    assert len(opened) == 1
    assert opened[0]["severity"] == "critical"
    assert opened[0]["detail"]["magnitude_critical"] is True
    assert opened[0]["detail"]["streak_critical"] is False
    assert opened[0]["detail"]["critical_trigger"] == "configured_magnitude_threshold"


def test_per_series_critical_magnitude_is_checked_against_inherited_warning_thresholds():
    import pytest
    from core.config import ConfigurationError, validate_core_config

    with pytest.raises(ConfigurationError, match=r"critical_pct must be >= both warning magnitude thresholds"):
        validate_core_config(
            {
                "ops_monitor": {
                    "point_change": {
                        "high_pct": 20,
                        "low_pct": -20,
                        "critical_pct": 30,
                    },
                    "series_overrides": {
                        "SERIES_A": {
                            "point_change": {"critical_pct": 15},
                        }
                    },
                }
            }
        )


def test_spike_down_reports_positive_distance_beyond_low_threshold():
    monitor = _monitor(
        point_change={
            "enabled": True,
            "high_pct": 20,
            "low_pct": -20,
            "warn_after_hits": 1,
            "critical_after_hits": 3,
        }
    )
    start = 1_800_000_000_000
    monitor.on_point("SERIES_A", start, 100.0, interval_seconds=120)
    actions = monitor.on_point("SERIES_A", start + 120_000, 70.0, interval_seconds=120)
    opened = [action for action in actions if action.get("action") == "open"]
    assert len(opened) == 1
    assert opened[0]["direction"] == "SPIKE_DOWN"
    assert opened[0]["detail"]["percent_change"] == -30.0
    assert opened[0]["detail"]["over_threshold_pp"] == 10.0
    assert "10.0pp beyond threshold" in opened[0]["detail"]["explanation"]

def test_spike_streak_is_reset_by_an_in_band_observation_before_recovery_resolves():
    monitor = _monitor(
        point_change={
            "enabled": True,
            "high_pct": 20.0,
            "low_pct": -20.0,
            "warn_after_hits": 1,
            "critical_after_hits": 2,
            "resolve_after_ok_hits": 2,
        }
    )
    start = 1_800_000_000_000
    monitor.on_point("SERIES_A", start, 100.0, interval_seconds=120)

    first = monitor.on_point("SERIES_A", start + 120_000, 130.0, interval_seconds=120)
    first_open = next(action for action in first if action.get("action") == "open")
    assert first_open["severity"] == "warning"
    assert first_open["detail"]["streak"] == 1

    # One in-band point keeps the alert open for its two-point recovery
    # hysteresis, but it must break the consecutive-anomaly counter.
    assert monitor.on_point(
        "SERIES_A", start + 240_000, 130.0, interval_seconds=120
    ) == []

    second_spike = monitor.on_point(
        "SERIES_A", start + 360_000, 170.0, interval_seconds=120
    )
    second_open = next(action for action in second_spike if action.get("action") == "open")
    assert second_open["severity"] == "warning"
    assert second_open["detail"]["streak"] == 1
    assert second_open["detail"]["streak_critical"] is False


def test_ops_exposes_spike_and_flatline_breaches_before_warning_threshold():
    monitor = _monitor(
        point_change={
            "enabled": True,
            "high_pct": 20.0,
            "low_pct": -20.0,
            "warn_after_hits": 3,
            "critical_after_hits": 5,
            "resolve_after_ok_hits": 2,
        },
        flatline={"enabled": True, "warn_after_hits": 4, "critical_after_hits": 6},
    )
    start = 1_800_000_000_000
    monitor.on_point("SERIES_A", start, 100.0, interval_seconds=120)
    actions = monitor.on_point("SERIES_A", start + 120_000, 130.0, interval_seconds=120)
    assert actions == []
    assert monitor.window_signals("SERIES_A") == ("SPIKE_UP",)

    # A fresh in-band point contributes no SPIKE breach even though the
    # existing alert's recovery hysteresis may still be pending.
    monitor.on_point("SERIES_A", start + 240_000, 130.0, interval_seconds=120)
    assert monitor.window_signals("SERIES_A") == ()

    # Unchanged values are also visible to the Multi-window gate before
    # the flatline alert's own warning-hit threshold is reached.
    monitor.on_point("SERIES_A", start + 360_000, 130.0, interval_seconds=120)
    assert monitor.window_signals("SERIES_A") == ("FLATLINE",)

