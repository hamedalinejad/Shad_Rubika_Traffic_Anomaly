from __future__ import annotations

from core.config import ConfigurationError, effective_series_config, series_config, series_config_sources, validate_core_config
from core.detectors.base import DetectionHit
from core.policy import evaluate_policy
from core.rules.multi_window import MultiWindowGate


def _hit(detector: str, status: str) -> DetectionHit:
    return DetectionHit(detector, status, 1.0, f"synthetic_{status.lower()}", {"source": "unit_test"})


def test_policy_never_combines_opposite_directions_into_consensus():
    decision = evaluate_policy(
        [_hit("l1_pct", "HIGH"), _hit("l2_robust_z", "LOW")],
        {
            "enabled": True,
            "min_methods_agree": 2,
            "severities": {"warning_when": "min_agree", "critical_when": "all_agree"},
        },
    )
    assert decision["label"] == "INCONCLUSIVE_MIXED"
    assert decision["should_alert"] is False
    assert decision["agree"] == 0
    assert decision["critical_eligible"] is False


def test_policy_uses_same_direction_votes_and_separates_critical_eligibility():
    decision = evaluate_policy(
        [_hit("l1_pct", "HIGH"), _hit("l2_robust_z", "HIGH"), _hit("l3_quantile", "LOW")],
        {
            "enabled": True,
            "min_methods_agree": 2,
            "severities": {"warning_when": "min_agree", "critical_when": "all_agree"},
        },
    )
    assert decision["label"] == "ANOMALY_HIGH"
    assert decision["should_alert"] is True
    assert decision["direction"] == "HIGH"
    assert decision["agree"] == 2
    assert decision["evaluated_methods"] == 3
    assert decision["opposing_detectors"] == ["l3_quantile"]
    assert decision["severity"] == "warning"
    assert decision["critical_eligible"] is False


def test_policy_marks_all_directional_consensus_as_critical_candidate_not_final_critical():
    decision = evaluate_policy(
        [_hit("l1_pct", "HIGH"), _hit("l2_robust_z", "HIGH")],
        {
            "enabled": True,
            "min_methods_agree": 2,
            "severities": {"critical_when": "all_agree"},
        },
    )
    assert decision["should_alert"] is True
    assert decision["critical_eligible"] is True
    # Pipeline applies the configured consecutive-hit and multi-window gates.
    assert decision["severity"] == "warning"


def test_multi_window_counts_normal_observations_and_needs_full_windows():
    gate = MultiWindowGate(
        {
            "multi_window": {
                "enabled": True,
                "short_slots": 2,
                "long_slots": 3,
                "min_short_breaches": 2,
                "min_long_breaches": 2,
                "apply_to_severity": "critical",
                "apply_to_directions": ["HIGH"],
            }
        }
    )

    gate.begin_baseline_observation("S", 1_000)
    first, first_meta = gate.adjust_severity(
        "S", "HIGH", "critical", timestamp_ms=1_000, force_record_breach=True
    )
    assert first == "warning"
    assert first_meta["short_hits"] == 1

    # This is a real normal observation and must occupy the middle window slot.
    gate.begin_baseline_observation("S", 121_000)

    gate.begin_baseline_observation("S", 241_000)
    third, third_meta = gate.adjust_severity(
        "S", "HIGH", "critical", timestamp_ms=241_000, force_record_breach=True
    )
    assert third == "warning"
    assert third_meta["short_hits"] == 1
    assert third_meta["long_hits"] == 2
    assert third_meta["confirmed"] is False

    gate.begin_baseline_observation("S", 361_000)
    fourth, fourth_meta = gate.adjust_severity(
        "S", "HIGH", "critical", timestamp_ms=361_000, force_record_breach=True
    )
    assert fourth == "critical"
    assert fourth_meta["short_hits"] == 2
    assert fourth_meta["long_hits"] == 2
    assert fourth_meta["confirmed"] is True


def test_multi_window_same_timestamp_breach_promotes_seeded_non_breach():
    gate = MultiWindowGate(
        {
            "multi_window": {
                "enabled": True,
                "short_slots": 1,
                "long_slots": 1,
                "min_short_breaches": 1,
                "min_long_breaches": 1,
                "apply_to_directions": ["HIGH"],
            }
        }
    )
    gate.begin_baseline_observation("S", 5_000)
    gate.record("S", "HIGH", True, timestamp_ms=5_000)
    history = gate.export_state()["history"]["S|HIGH"]
    assert history == [True]


def test_hard_and_drift_detectors_ignore_non_ready_baseline_slots():
    from core.rules.drift import DriftEngine
    from core.rules.hard import HardRulesEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "INSUFFICIENT",
                "median": 1_000.0,
                "mad": 2.0,
                "max": 2_000.0,
                "p90": 1_800.0,
                "count": 2,
            }

    hard = HardRulesEngine(
        {
            "hard_rules": {
                "enabled": True,
                "zero": {"enabled": True},
                "clip": {"enabled": True},
            }
        },
        baseline=Baseline(),
    )
    assert hard.evaluate_point(
        series_id="S", value=0, weekday_index=0, slot_index=0, timestamp_ms=1_800_000_000_000
    ) == []

    drift = DriftEngine(
        {"drift": {"enabled": True, "method": "ewma", "min_median": 1}},
        baseline=Baseline(),
    )
    assert drift.evaluate_point(
        series_id="S", value=1_500, weekday_index=0, slot_index=0, timestamp_ms=1_800_000_000_000
    ) == []
    assert drift.export_state() == {}


def test_series_config_precedence_and_sources_match_runtime():
    cfg = {
        "baseline_detect": {
            "defaults": {
                "detectors": {"l1_pct": {"high_pct": 18, "low_pct": -18}},
            },
            "series": {
                "S": {"detectors": {"l1_pct": {"low_pct": -28}}},
            },
        },
        "defaults": {
            "detectors": {"l1_pct": {"high_pct": 22, "low_pct": -22}},
        },
        "series": {
            "S": {"enabled": True, "detectors": {"l1_pct": {"high_pct": 35}}},
        },
    }
    effective = series_config(cfg, "S")
    assert effective is not None
    assert effective["detectors"]["l1_pct"]["high_pct"] == 35
    assert effective["detectors"]["l1_pct"]["low_pct"] == -28
    sources = series_config_sources(cfg, "S")
    assert sources["detectors"]["l1_pct"]["high_pct"] == "series"
    assert sources["detectors"]["l1_pct"]["low_pct"] == "baseline_detect.series (legacy)"


def test_effective_series_gate_respects_disabled_legacy_series():
    cfg = {
        "baseline_detect": {
            "enabled": True,
            "series": {"S": {"enabled": False}},
        },
        "series": {},
    }
    effective = effective_series_config(cfg, "S")
    assert effective["configured"] is False
    assert effective["enabled"] is False


def test_config_validation_rejects_zero_robust_z_threshold_and_bad_critical_policy():
    import pytest

    with pytest.raises(ConfigurationError, match=r"z_threshold must be > 0"):
        validate_core_config(
            {"defaults": {"detectors": {"l2_robust_z": {"z_threshold": 0}}}}
        )

    with pytest.raises(ConfigurationError, match=r"critical_after_hits must be >= warn_after_hits"):
        validate_core_config(
            {
                "defaults": {
                    "alert_policy": {
                        "warn_after_hits": 4,
                        "critical_after_hits": 2,
                    }
                }
            }
        )


def test_inconclusive_observation_breaks_baseline_critical_streak_without_resolving(tmp_path, monkeypatch):
    from core import pipeline as pipeline_module
    from core.pipeline import process_point
    from core.stores import AlertStore, DetectionStore

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY",
                "count": 30,
                "median": 100.0,
                "mad": 3.0,
                "mean": 100.0,
                "std": 5.0,
                "p10": 80.0,
                "p25": 90.0,
                "p75": 110.0,
                "p90": 120.0,
                "iqr": 20.0,
                "min": 70.0,
                "max": 130.0,
            }

    decisions = [
        [_hit("l1_pct", "HIGH"), _hit("l2_robust_z", "HIGH")],
        [_hit("l1_pct", "HIGH"), _hit("l2_robust_z", "LOW")],
        [_hit("l1_pct", "HIGH"), _hit("l2_robust_z", "HIGH")],
    ]
    monkeypatch.setattr(
        pipeline_module,
        "run_detectors",
        lambda *_args, **_kwargs: decisions.pop(0),
    )

    alerts = AlertStore(tmp_path / "alerts.sqlite")
    detections = DetectionStore(tmp_path / "detections.sqlite")
    state = {}
    config = {
        "detectors": {},
        "alert_policy": {
            "enabled": True,
            "min_methods_agree": 2,
            "warn_after_hits": 1,
            "critical_after_hits": 2,
            "resolve_after_ok_hits": 2,
            "severities": {"warning_when": "min_agree", "critical_when": "all_agree"},
        },
    }
    start = 1_800_000_000_000
    results = []
    for index in range(3):
        results.append(
            process_point(
                {
                    "id": index + 1,
                    "series_id": "SERIES_A",
                    "timestamp_ms": start + index * 120_000,
                    "value": 125.0,
                },
                config,
                Baseline(),
                detections,
                alerts,
                bl_state=state,
            )
        )

    opened = alerts.open_alerts(10)
    assert len(opened) == 1
    assert opened[0]["severity"] == "warning"
    assert results[1]["label"] == "INCONCLUSIVE_MIXED"
    assert results[1]["alert"] == "no_resolve:INCONCLUSIVE_MIXED"
    assert results[2]["severity"] == "warning"
    assert state["anom_streak"] == 1
    assert state["direction"] == "HIGH"


def test_repository_core_config_passes_operational_and_detector_validation():
    import json
    from pathlib import Path

    config_path = Path(__file__).resolve().parents[1] / "config" / "core.json"
    validate_core_config(json.loads(config_path.read_text(encoding="utf-8")))


def test_operational_critical_threshold_cannot_be_below_warning_thresholds():
    import pytest

    with pytest.raises(ConfigurationError, match=r"critical_pct must be >= both warning magnitude thresholds"):
        validate_core_config(
            {
                "ops_monitor": {
                    "point_change": {
                        "high_pct": 20,
                        "low_pct": -30,
                        "critical_pct": 25,
                    }
                }
            }
        )


def test_core_rejects_time_grid_values_that_do_not_match_baseline_features():
    import pytest

    with pytest.raises(ConfigurationError, match=r"slot_minutes is fixed at 2"):
        validate_core_config({"time": {"slot_minutes": 1}})
    with pytest.raises(ConfigurationError, match=r"timezone is fixed at 'Asia/Tehran'"):
        validate_core_config({"time": {"timezone": "UTC"}})
    with pytest.raises(ConfigurationError, match=r"weekday_start is fixed at 'saturday'"):
        validate_core_config({"time": {"weekday_start": "monday"}})


def test_core_config_rejects_multiwindow_settings_that_runtime_would_silently_clamp():
    import pytest

    with pytest.raises(ConfigurationError, match=r"min_short_breaches must be <= short_slots"):
        validate_core_config(
            {"multi_window": {"short_slots": 2, "long_slots": 6, "min_short_breaches": 3}}
        )
    with pytest.raises(ConfigurationError, match=r"long_slots must be >= short_slots"):
        validate_core_config(
            {"multi_window": {"short_slots": 4, "long_slots": 3}}
        )
    with pytest.raises(ConfigurationError, match=r"series_overrides.S.min_long_breaches must be <= long_slots"):
        validate_core_config(
            {
                "multi_window": {
                    "short_slots": 2,
                    "long_slots": 6,
                    "series_overrides": {
                        "S": {"long_slots": 3, "min_long_breaches": 4}
                    },
                }
            }
        )


def test_core_config_rejects_non_effective_hard_and_drift_parameters():
    import pytest

    with pytest.raises(ConfigurationError, match=r"hard_rules.clip.max_multiplier must be > 0"):
        validate_core_config({"hard_rules": {"clip": {"max_multiplier": 0}}})
    with pytest.raises(ConfigurationError, match=r"drift.z_threshold must be > 0"):
        validate_core_config({"drift": {"z_threshold": 0}})
    with pytest.raises(ConfigurationError, match=r"drift.series_overrides.S.scale_floor_ratio must be > 0"):
        validate_core_config({"drift": {"series_overrides": {"S": {"scale_floor_ratio": 0}}}})


def test_core_config_checks_critical_pct_against_default_warning_band_when_fields_are_inherited():
    import pytest

    with pytest.raises(ConfigurationError, match=r"critical_pct must be >= both effective warning magnitude thresholds"):
        validate_core_config(
            {"ops_monitor": {"series_overrides": {"S": {"point_change": {"critical_pct": 15}}}}}
        )

def test_baseline_multiwindow_records_anomaly_during_warning_warmup(tmp_path, monkeypatch):
    from core import pipeline as pipeline_module
    from core.pipeline import process_point
    from core.stores import AlertStore, DetectionStore

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY",
                "count": 40,
                "median": 100.0,
                "mad": 3.0,
                "mean": 100.0,
                "std": 5.0,
                "p10": 80.0,
                "p25": 90.0,
                "p75": 110.0,
                "p90": 120.0,
                "iqr": 20.0,
                "min": 70.0,
                "max": 130.0,
            }

    monkeypatch.setattr(
        pipeline_module,
        "run_detectors",
        lambda *_args, **_kwargs: [
            _hit("l1_pct", "HIGH"),
            _hit("l2_robust_z", "HIGH"),
        ],
    )
    alerts = AlertStore(tmp_path / "alerts.sqlite")
    detections = DetectionStore(tmp_path / "detections.sqlite")
    state = {}
    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True,
            "short_slots": 2,
            "long_slots": 3,
            "min_short_breaches": 2,
            "min_long_breaches": 2,
            "apply_to_severity": "critical",
            "apply_to_directions": ["HIGH"],
        }
    })
    series_cfg = {
        "detectors": {},
        "alert_policy": {
            "enabled": True,
            "min_methods_agree": 2,
            "warn_after_hits": 2,
            "critical_after_hits": 3,
            "resolve_after_ok_hits": 2,
            "severities": {"warning_when": "min_agree", "critical_when": "all_agree"},
        },
    }
    start = 1_800_000_000_000
    results = []
    for index in range(3):
        timestamp = start + index * 120_000
        gate.begin_observation("SERIES_A", timestamp)
        results.append(
            process_point(
                {
                    "id": index + 1,
                    "series_id": "SERIES_A",
                    "timestamp_ms": timestamp,
                    "value": 125.0,
                },
                series_cfg,
                Baseline(),
                detections,
                alerts,
                bl_state=state,
                multi_window=gate,
            )
        )

    # The first anomaly is below warn_after_hits, but is still a real breach
    # and must be included in the confirmation history.
    assert results[0]["alert"] == "pending_hits:1/2"
    assert gate._window_counts("SERIES_A", "HIGH")["long_hits"] == 3
    assert gate._window_counts("SERIES_A", "HIGH")["short_hits"] == 2
    current = alerts.open_alerts(10)
    assert len(current) == 1
    assert current[0]["severity"] == "critical"
    import json
    detail = json.loads(current[0]["detail_json"])
    assert detail["multi_window"]["confirmed"] is True
    assert detail["multi_window"]["short_hits"] == 2
    assert detail["multi_window"]["long_hits"] == 3


def test_drift_exposes_raw_breaches_before_warning_warmup():
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {"status": "READY", "median": 100.0, "mad": 1.0, "count": 40}

    engine = DriftEngine(
        {
            "drift": {
                "enabled": True,
                "method": "ewma",
                "alpha": 1.0,
                "z_threshold": 2.0,
                "warn_after_hits": 3,
                "critical_after_hits": 5,
                "min_median": 1.0,
                "scale_floor_ratio": 0.01,
            }
        },
        baseline=Baseline(),
    )
    first = engine.evaluate_point(
        series_id="S", value=110.0, weekday_index=0, slot_index=0, timestamp_ms=1_000,
    )
    assert not any(action.get("action") == "open_or_touch" for action in first)
    assert engine.window_signals("S") == ("DRIFT_UP",)
    neutral = engine.evaluate_point(
        series_id="S", value=100.0, weekday_index=0, slot_index=1, timestamp_ms=121_000,
    )
    assert engine.window_signals("S") == ()

def test_hard_zero_respects_explicit_zero_epsilon_and_ratio(tmp_path):
    from core.rules.hard import HardRulesEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY",
                "median": 100.0,
                "max": 120.0,
                "p90": 115.0,
                "count": 40,
            }

    engine = HardRulesEngine(
        {
            "hard_rules": {
                "enabled": True,
                "zero": {
                    "enabled": True,
                    "abs_epsilon": 0.0,
                    "relative_to_median": 0.0,
                    "min_median": 100.0,
                    "severity": "critical",
                },
                "clip": {"enabled": False},
            }
        },
        baseline=Baseline(),
    )
    actions = engine.evaluate_point(
        series_id="S",
        value=0.5,
        weekday_index=0,
        slot_index=0,
        timestamp_ms=1_800_000_000_000,
    )
    assert not any(
        action.get("action") in {"open", "open_or_touch"}
        and action.get("direction") == "HARD_ZERO"
        for action in actions
    )

def test_missing_data_critical_bypasses_sample_confirmation_gate():
    from core import constants as C
    from core.rules.multi_window import MultiWindowGate

    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True,
            "short_slots": 2,
            "long_slots": 6,
            "min_short_breaches": 2,
            "min_long_breaches": 3,
            "apply_to_severity": "critical",
        }
    })
    gate.begin_observation("S", 1_000)
    gate.record("S", C.DIR_MISSING, True, timestamp_ms=1_000)
    severity, meta = gate.adjust_severity(
        "S", C.DIR_MISSING, "critical", timestamp_ms=1_000,
    )
    assert severity == "critical"
    assert meta["applies"] is False
    assert meta["bypass_reason"] == "age_based_missing_data_rule"
    assert "S|MISSING" not in gate.export_state()["history"]


def test_multiwindow_configuration_rejects_missing_direction():
    import pytest
    from core.config import ConfigurationError, validate_core_config

    with pytest.raises(ConfigurationError, match=r"multi_window.apply_to_directions"):
        validate_core_config({
            "multi_window": {
                "enabled": True,
                "apply_to_directions": ["MISSING"],
            }
        })

def test_opposing_detector_vote_keeps_baseline_alert_warning_after_multiwindow():
    import json

    from core import pipeline as pipeline_module
    from core.pipeline import process_point
    from core.stores import AlertStore, DetectionStore

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY",
                "count": 40,
                "median": 100.0,
                "mad": 3.0,
                "p10": 80.0,
                "p90": 120.0,
            }

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            pipeline_module,
            "run_detectors",
            lambda *_args, **_kwargs: [
                _hit("l1_pct", "HIGH"),
                _hit("l2_robust_z", "HIGH"),
                _hit("l3_quantile", "LOW"),
            ],
        )
        alerts = AlertStore(tmp_path / "alerts.sqlite")
        detections = DetectionStore(tmp_path / "detections.sqlite")
        gate = MultiWindowGate({
            "multi_window": {
                "enabled": True,
                "short_slots": 1,
                "long_slots": 1,
                "min_short_breaches": 1,
                "min_long_breaches": 1,
                "apply_to_severity": "critical",
                "apply_to_directions": ["HIGH"],
            }
        })
        ts = 1_800_000_000_000
        gate.begin_observation("SERIES_A", ts)
        result = process_point(
            {"id": 1, "series_id": "SERIES_A", "timestamp_ms": ts, "value": 125.0},
            {
                "detectors": {},
                "alert_policy": {
                    "enabled": True,
                    "min_methods_agree": 2,
                    "warn_after_hits": 1,
                    "critical_after_hits": 1,
                    "resolve_after_ok_hits": 2,
                    "severities": {
                        "warning_when": "min_agree",
                        "critical_when": "all_agree",
                    },
                },
            },
            Baseline(),
            detections,
            alerts,
            bl_state={},
            multi_window=gate,
        )

        open_rows = alerts.open_alerts(10)
        assert len(open_rows) == 1
        assert open_rows[0]["severity"] == "warning"
        alert_detail = json.loads(open_rows[0]["detail_json"])
        assert alert_detail["critical_eligible"] is False
        assert alert_detail["opposing_detectors"] == ["l3_quantile"]
        assert alert_detail["multi_window"]["confirmed"] is False
        assert alert_detail["multi_window"]["long_hits"] == 0
        assert result["severity"] == "warning"
    finally:
        monkeypatch.undo()




def test_multi_window_restore_preserves_per_series_long_window_larger_than_global():
    config = {
        "multi_window": {
            "enabled": True,
            "short_slots": 1,
            "long_slots": 2,
            "min_short_breaches": 1,
            "min_long_breaches": 2,
            "apply_to_severity": "critical",
            "apply_to_directions": ["HIGH"],
            "series_overrides": {
                "S": {
                    "short_slots": 2,
                    "long_slots": 5,
                    "min_short_breaches": 1,
                    "min_long_breaches": 3,
                }
            },
        }
    }
    original = MultiWindowGate(config)
    for index, breached in enumerate((True, False, True, False, True), start=1):
        timestamp = index * 120_000
        original.begin_baseline_observation("S", timestamp)
        if breached:
            original.record("S", "HIGH", True, timestamp_ms=timestamp)

    snapshot = original.export_state()
    restored = MultiWindowGate(config)
    restored.load_state(snapshot)

    counts = restored._window_counts("S", "HIGH")
    assert counts["long_slots"] == 5
    assert counts["long_observations"] == 5
    assert counts["long_hits"] == 3
    assert counts["long_ready"] is True
    assert counts["short_slots"] == 2
    assert restored.confirmed("S", "HIGH") is True

    # The restored timestamp cursor still prevents a replayed source point
    # from changing a previously persisted breach.
    before = restored.export_state()
    restored.record("S", "HIGH", False, timestamp_ms=600_000)
    assert restored.export_state() == before


def test_baseline_retry_replays_detection_when_alert_persistence_failed(tmp_path, monkeypatch):
    import pytest

    from core import pipeline as pipeline_module
    from core.pipeline import BaselinePersistenceError, process_point
    from core.detectors.base import DetectionHit
    from core.stores import AlertStore, DetectionStore

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY", "count": 40, "median": 100.0, "mad": 2.0,
                "p10": 80.0, "p25": 90.0, "p75": 110.0, "p90": 120.0,
                "iqr": 20.0, "min": 70.0, "max": 130.0,
            }

    class FailOnceAlerts:
        def __init__(self, store):
            self.store = store
            self.fail = True

        def open_or_touch(self, *args, **kwargs):
            if self.fail:
                self.fail = False
                raise OSError("simulated alert database write failure")
            return self.store.open_or_touch(*args, **kwargs)

        def resolve_if_open(self, *args, **kwargs):
            return self.store.resolve_if_open(*args, **kwargs)

    monkeypatch.setattr(
        pipeline_module,
        "run_detectors",
        lambda *_args, **_kwargs: [
            DetectionHit("l1_pct", "HIGH", 24.0, "high", {"dev_pct": 24.0}),
            DetectionHit("l2_robust_z", "HIGH", 4.0, "high", {"z": 4.0}),
        ],
    )
    point = {
        "id": 1,
        "series_id": "SERIES_A",
        "timestamp_ms": 1_800_000_000_000,
        "value": 124.0,
    }
    series_cfg = {
        "detectors": {},
        "alert_policy": {
            "enabled": True,
            "min_methods_agree": 2,
            "warn_after_hits": 1,
            "critical_after_hits": 2,
            "resolve_after_ok_hits": 2,
            "severities": {"critical_when": "all_agree"},
        },
    }
    detections = DetectionStore(tmp_path / "detections.sqlite")
    persisted_alerts = AlertStore(tmp_path / "alerts.sqlite")
    alerts = FailOnceAlerts(persisted_alerts)
    state = {}

    with pytest.raises(BaselinePersistenceError, match="baseline alert persistence failed"):
        process_point(point, series_cfg, Baseline(), detections, alerts, bl_state=state)

    # Neither the detection timestamp nor the worker cursor is committed
    # while the required alert transition is still failing. The bus point
    # therefore remains retryable instead of being mistaken for stale data.
    state.clear()
    assert detections.latest_timestamp("SERIES_A") is None
    assert state.get("last_timestamp_ms") is None

    retried = process_point(point, series_cfg, Baseline(), detections, alerts, bl_state=state)
    assert retried["label"] == "ANOMALY_HIGH"
    assert retried["alert"] == "opened"
    assert state["last_timestamp_ms"] == point["timestamp_ms"]
    assert len(persisted_alerts.open_alerts(10)) == 1

    duplicate = process_point(point, series_cfg, Baseline(), detections, alerts, bl_state=state)
    assert duplicate["label"] == "STALE_SAMPLE"
    assert duplicate["skip_reason"] == "already_completed_timestamp"
    assert len(persisted_alerts.open_alerts(10)) == 1



def test_baseline_pipeline_still_rejects_strictly_out_of_order_timestamp(tmp_path):
    from core.pipeline import process_point
    from core.stores import AlertStore, DetectionStore

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {"status": "READY", "count": 40, "median": 100.0, "mad": 2.0, "p10": 80.0, "p90": 120.0}

    detections = DetectionStore(tmp_path / "detections.sqlite")
    detections.save({
        "series_id": "S",
        "timestamp_ms": 1_800_000_120_000,
        "value": 100.0,
        "weekday_index": 0,
        "slot_index": 0,
        "label": "NORMAL",
        "severity": "none",
        "agree": 2,
        "baseline_status": "READY",
    })

    result = process_point(
        {"id": 1, "series_id": "S", "timestamp_ms": 1_800_000_000_000, "value": 100.0},
        {"detectors": {}, "alert_policy": {"enabled": True, "min_methods_agree": 2}},
        Baseline(),
        detections,
        AlertStore(tmp_path / "alerts.sqlite"),
        bl_state={},
    )

    assert result["label"] == "STALE_SAMPLE"
    assert result["skip_reason"] == "out_of_order_timestamp"


def test_multi_window_discards_legacy_sparse_alert_only_history_after_upgrade():
    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True,
            "short_slots": 1,
            "long_slots": 2,
            "min_short_breaches": 1,
            "min_long_breaches": 2,
        }
    })
    # Legacy checkpoints stored only alert events. They are not a valid sample
    # window and must not immediately confirm a Critical escalation.
    gate.load_state({
        "history": {"S|HIGH": [True, True]},
        "last_timestamp_ms": {"S|HIGH": 2000},
    })
    assert gate.confirmed("S", "HIGH") is False
    migrated_state = gate.export_state()
    assert migrated_state["history"] == {}
    assert migrated_state["last_timestamp_ms"]["S|HIGH"] == 2000
    gate.record("S", "HIGH", False, timestamp_ms=2000)
    assert gate.export_state()["history"] == {}

    gate.begin_observation("S", 3000)
    gate.record("S", "HIGH", True, timestamp_ms=3000)
    assert gate.confirmed("S", "HIGH") is False

    gate.begin_observation("S", 4000)
    gate.record("S", "HIGH", True, timestamp_ms=4000)
    assert gate.confirmed("S", "HIGH") is True


def test_detection_store_upgrades_legacy_incomplete_row_to_completed_v4(tmp_path):
    import json
    from core.stores import DetectionStore

    store = DetectionStore(tmp_path / "detections.sqlite")
    legacy = {
        "series_id": "SERIES_A",
        "timestamp_ms": 1_800_000_000_000,
        "value": 123.0,
        "weekday_index": 1,
        "slot_index": 42,
        "label": "ANOMALY_HIGH",
        "severity": "warning",
        "agree": 2,
        "baseline_status": "READY",
        "detail": {
            "rule": "baseline_detect",
            "decision": {"label": "ANOMALY_HIGH"},
            "pipeline_completion_version": 3,
            "pipeline_completed": True,
            "baseline_state_after": {"anom_streak": 1, "direction": "HIGH"},
        },
    }
    assert store.save(legacy) is True
    # Version 3 carried a Baseline cursor but no per-series Multi-window
    # snapshot; it must be upgraded rather than treated as restart-complete.
    assert store.is_completed_timestamp("SERIES_A", legacy["timestamp_ms"]) is False

    completed = {
        **legacy,
        "severity": "critical",
        "detail": {
            "rule": "baseline_detect",
            "pipeline_completion_version": 4,
            "pipeline_completed": True,
            "baseline_state_after": {"anom_streak": 2, "direction": "HIGH", "last_timestamp_ms": legacy["timestamp_ms"]},
            "multi_window_state_after": {
                "history_schema_version": 2,
                "history": {"SERIES_A|HIGH": [True, True]},
                "last_timestamp_ms": {"SERIES_A|HIGH": legacy["timestamp_ms"]},
            },
            "final_severity": "critical",
            "alert_action": "opened",
        },
    }
    assert store.upgrade_incomplete_timestamp(completed) is True
    assert store.is_completed_timestamp("SERIES_A", legacy["timestamp_ms"]) is True
    record = store.completed_record("SERIES_A", legacy["timestamp_ms"])
    assert record is not None
    assert record["severity"] == "critical"
    assert record["detail"]["pipeline_completed"] is True
    assert store.upgrade_incomplete_timestamp(completed) is False
    assert json.loads(store.recent(1)[0]["detail_json"])["final_severity"] == "critical"


def test_drift_both_mode_does_not_alert_when_ewma_and_cusum_disagree():
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {"status": "READY", "count": 40, "median": 100.0, "mad": 1.0}

    engine = DriftEngine(
        {
            "drift": {
                "enabled": True,
                "method": "both",
                "alpha": 0.5,
                "z_threshold": 3.0,
                "cusum_k": 0.5,
                "cusum_h": 5.0,
                "warn_after_hits": 1,
            }
        },
        baseline=Baseline(),
    )
    # A large negative CUSUM memory conflicts with the current positive
    # EWMA residual. Neither detector should be allowed to win by order.
    engine.load_state({"S": {"cusum_neg": -1000.0, "last_timestamp_ms": 100}})
    actions = engine.evaluate_point(
        series_id="S", value=110.0, weekday_index=0, slot_index=0, timestamp_ms=200,
    )

    assert actions == []
    state = engine.export_state()["S"]
    assert state["last_timestamp_ms"] == 200
    assert state["streak"] == 0
    assert state["ok_streak"] == 0


def test_drift_both_mode_explains_real_trigger_and_all_supporting_engines():
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {"status": "READY", "count": 40, "median": 100.0, "mad": 1.0}

    engine = DriftEngine(
        {
            "drift": {
                "enabled": True,
                "method": "both",
                "alpha": 0.5,
                "z_threshold": 3.0,
                "cusum_k": 0.5,
                "cusum_h": 2.0,
                "warn_after_hits": 1,
            }
        },
        baseline=Baseline(),
    )
    actions = engine.evaluate_point(
        series_id="S", value=110.0, weekday_index=0, slot_index=0, timestamp_ms=200,
    )
    alert = next(action for action in actions if action["action"] == "open_or_touch")
    detail = alert["detail"]

    assert detail["triggered_by"] == "CUSUM"
    assert detail["threshold_parameter"] == "cusum_h"
    assert detail["threshold_applied"] == 2.0
    assert detail["supporting_engines"] == ["EWMA", "CUSUM"]
    assert detail["ewma_direction"] == "DRIFT_UP"
    assert detail["cusum_direction"] == "DRIFT_UP"
    assert "CUSUM normalized score" in detail["explanation"]
    assert "cusum_h=2" in detail["explanation"]


def test_hard_rules_explain_exact_zero_and_clip_formulae():
    from core.rules.hard import HardRulesEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY",
                "count": 42,
                "median": 1000.0,
                "max": 2000.0,
                "p90": 1800.0,
            }

    engine = HardRulesEngine(
        {
            "hard_rules": {
                "enabled": True,
                "zero": {
                    "enabled": True,
                    "abs_epsilon": 1.0,
                    "relative_to_median": 0.01,
                    "min_median": 100.0,
                },
                "clip": {"enabled": True, "max_multiplier": 3.0},
            }
        },
        baseline=Baseline(),
    )
    zero = engine.evaluate_point(
        series_id="S", value=1.0, weekday_index=0, slot_index=0, timestamp_ms=1000,
    )
    zero_alert = next(action for action in zero if action.get("direction") == "HARD_ZERO")
    assert zero_alert["detail"]["near_zero_threshold"] == 10.0
    assert "max(abs_epsilon" in zero_alert["detail"]["explanation"]
    assert "historical slot samples=42" in zero_alert["detail"]["explanation"]

    clip = engine.evaluate_point(
        series_id="S", value=7000.0, weekday_index=0, slot_index=0, timestamp_ms=1120,
    )
    clip_alert = next(action for action in clip if action.get("direction") == "HARD_CLIP")
    assert clip_alert["detail"]["reference_value"] == 2000.0
    assert clip_alert["detail"]["ceiling"] == 6000.0
    assert clip_alert["detail"]["ceiling_formula"] == "max × max_multiplier"
    assert clip_alert["detail"]["excess_absolute"] == 1000.0
    assert round(clip_alert["detail"]["excess_pct"], 3) == 16.667
    assert "max × max_multiplier=6,000" in clip_alert["detail"]["explanation"]


def test_inconclusive_baseline_does_not_fill_multi_window_as_normal(tmp_path, monkeypatch):
    from core import pipeline as pipeline_module
    from core.pipeline import process_point
    from core.rules.multi_window import MultiWindowGate
    from core.stores import AlertStore, DetectionStore

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY", "count": 30, "median": 100.0, "mad": 3.0,
                "p10": 80.0, "p90": 120.0,
            }

    # One HIGH vote, one NORMAL vote and one unavailable method: the point
    # is INCONCLUSIVE, not a valid normal vote and not a Critical breach.
    monkeypatch.setattr(
        pipeline_module,
        "run_detectors",
        lambda *_args, **_kwargs: [
            _hit("l1_pct", "HIGH"),
            _hit("l2_robust_z", "OK"),
            _hit("l3_quantile", "SKIP"),
        ],
    )
    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True,
            "short_slots": 2,
            "long_slots": 3,
            "min_short_breaches": 1,
            "min_long_breaches": 1,
        }
    })
    # The Worker seeds only non-Baseline rule families before routing.
    gate.begin_observation("SERIES_A", 1_800_000_000_000)
    result = process_point(
        {
            "id": 1, "series_id": "SERIES_A",
            "timestamp_ms": 1_800_000_000_000, "value": 130.0,
        },
        {
            "detectors": {},
            "alert_policy": {
                "enabled": True, "min_methods_agree": 2,
                "warn_after_hits": 1, "critical_after_hits": 2,
                "resolve_after_ok_hits": 2,
                "severities": {"warning_when": "min_agree", "critical_when": "all_agree"},
            },
        },
        Baseline(),
        DetectionStore(tmp_path / "detections.sqlite"),
        AlertStore(tmp_path / "alerts.sqlite"),
        multi_window=gate,
    )

    assert result["label"] == "INCONCLUSIVE_HIGH"
    assert gate.export_state()["history"].get("SERIES_A|HIGH") is None
    assert gate.export_state()["history"].get("SERIES_A|LOW") is None
    assert gate.export_state()["history"].get("SERIES_A|MIXED") is None


def test_normal_baseline_observation_fills_every_direction_window_as_false(tmp_path):
    from core.pipeline import process_point
    from core.rules.multi_window import MultiWindowGate

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {
                "status": "READY", "count": 30, "median": 100.0, "mad": 3.0,
                "p10": 80.0, "p90": 120.0,
            }

    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True, "short_slots": 2, "long_slots": 3,
            "min_short_breaches": 1, "min_long_breaches": 1,
        }
    })
    result = process_point(
        {
            "id": 1, "series_id": "SERIES_A",
            "timestamp_ms": 1_800_000_000_000, "value": 100.0,
        },
        {
            "detectors": {},
            "alert_policy": {
                "enabled": True, "min_methods_agree": 2,
                "warn_after_hits": 1, "critical_after_hits": 2,
                "resolve_after_ok_hits": 2,
            },
        },
        Baseline(),
        DetectionStore(tmp_path / "detections.sqlite"),
        AlertStore(tmp_path / "alerts.sqlite"),
        multi_window=gate,
    )
    assert result["label"] == "NORMAL"
    history = gate.export_state()["history"]
    assert history["SERIES_A|HIGH"] == [False]
    assert history["SERIES_A|LOW"] == [False]
    assert history["SERIES_A|MIXED"] == [False]


def test_drift_multi_window_uses_only_valid_ready_baseline_observations():
    from core.rules.drift import DriftEngine
    from core.rules.multi_window import MultiWindowGate

    class Baseline:
        def __init__(self):
            self.status = "INSUFFICIENT"

        def lookup(self, *_args, **_kwargs):
            return {"status": self.status, "median": 100.0, "mad": 1.0, "count": 2}

    baseline = Baseline()
    engine = DriftEngine(
        {
            "drift": {
                "enabled": True, "method": "ewma", "alpha": 1.0,
                "z_threshold": 2.0, "warn_after_hits": 1, "min_median": 1.0,
            }
        },
        baseline=baseline,
    )
    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True, "short_slots": 1, "long_slots": 2,
            "min_short_breaches": 1, "min_long_breaches": 1,
        }
    })
    timestamp = 1_800_000_000_000
    actions = engine.evaluate_point(
        series_id="S", value=120.0, weekday_index=0, slot_index=0,
        timestamp_ms=timestamp,
    )
    assert actions == []
    assert engine.window_observation_valid("S") is False
    assert gate.export_state()["history"].get("S|DRIFT_UP") is None

    baseline.status = "READY"
    timestamp += 120_000
    actions = engine.evaluate_point(
        series_id="S", value=120.0, weekday_index=0, slot_index=1,
        timestamp_ms=timestamp,
    )
    assert engine.window_observation_valid("S") is True
    gate.record("S", "DRIFT_UP", False, timestamp_ms=timestamp)
    for direction in engine.window_signals("S"):
        gate.record("S", direction, True, timestamp_ms=timestamp)
    assert gate.export_state()["history"]["S|DRIFT_UP"] == [True]


def test_multi_window_absolute_hard_guards_are_explicitly_bypassed():
    from core.rules.multi_window import MultiWindowGate

    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True, "short_slots": 1, "long_slots": 1,
            "min_short_breaches": 1, "min_long_breaches": 1,
        }
    })
    for direction in ("HARD_ZERO", "HARD_CLIP"):
        severity, meta = gate.adjust_severity("S", direction, "critical", timestamp_ms=1000)
        assert severity == "critical"
        assert meta["applies"] is False
        assert meta["bypass_reason"] == "absolute_guard_bypasses_multi_window"
        assert f"S|{direction}" not in gate.export_state()["history"]


def test_hard_and_drift_fail_closed_when_baseline_status_is_missing():
    from core.rules.drift import DriftEngine
    from core.rules.hard import HardRulesEngine

    class UnclassifiedBaseline:
        def lookup(self, *_args, **_kwargs):
            # Numerically plausible values are not enough: readiness is unknown.
            return {
                "median": 1_000.0,
                "mad": 2.0,
                "max": 2_000.0,
                "p90": 1_800.0,
                "count": 40,
            }

    baseline = UnclassifiedBaseline()
    hard = HardRulesEngine(
        {"hard_rules": {"enabled": True, "zero": {"enabled": True}, "clip": {"enabled": True}}},
        baseline=baseline,
    )
    assert hard.evaluate_point(
        series_id="S", value=0, weekday_index=0, slot_index=0, timestamp_ms=1_800_000_000_000
    ) == []

    drift = DriftEngine(
        {"drift": {"enabled": True, "method": "ewma", "min_median": 1}},
        baseline=baseline,
    )
    assert drift.evaluate_point(
        series_id="S", value=1_500, weekday_index=0, slot_index=0, timestamp_ms=1_800_000_000_000
    ) == []
    assert drift.export_state() == {}
