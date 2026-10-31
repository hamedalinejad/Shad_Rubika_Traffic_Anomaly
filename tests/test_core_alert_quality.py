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

    gate.begin_observation("S", 1_000)
    first, first_meta = gate.adjust_severity(
        "S", "HIGH", "critical", timestamp_ms=1_000, force_record_breach=True
    )
    assert first == "warning"
    assert first_meta["short_hits"] == 1

    # This is a real normal observation and must occupy the middle window slot.
    gate.begin_observation("S", 121_000)

    gate.begin_observation("S", 241_000)
    third, third_meta = gate.adjust_severity(
        "S", "HIGH", "critical", timestamp_ms=241_000, force_record_breach=True
    )
    assert third == "warning"
    assert third_meta["short_hits"] == 1
    assert third_meta["long_hits"] == 2
    assert third_meta["confirmed"] is False

    gate.begin_observation("S", 361_000)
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
    gate.begin_observation("S", 5_000)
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
