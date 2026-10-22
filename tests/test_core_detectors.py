
"""Pure detector + policy tests (no SQLite/Grafana)."""

from core.detectors import l1_pct, l2_robust_z, l3_quantile
from core.policy import evaluate_policy
from core.features import features_from_timestamp_ms


def test_l1_high():
    bl = {"median": 100.0}
    h = l1_pct.detect(130.0, bl, {"high_pct": 15, "low_pct": -20})
    assert h.status == "HIGH"


def test_l1_ok():
    bl = {"median": 100.0}
    h = l1_pct.detect(105.0, bl, {"high_pct": 15, "low_pct": -20})
    assert h.status == "OK"


def test_l2_z():
    bl = {"median": 100.0, "mad": 5.0}
    h = l2_robust_z.detect(130.0, bl, {"z_threshold": 2.5, "mad_scale": 1.4826})
    assert h.status in ("HIGH", "LOW")


def test_l3_band():
    bl = {"p10": 80.0, "p90": 120.0}
    assert l3_quantile.detect(70.0, bl, {}).status == "LOW"
    assert l3_quantile.detect(100.0, bl, {}).status == "OK"


def test_policy_min_agree():
    hits = [
        l1_pct.detect(140.0, {"median": 100}, {"high_pct": 15, "low_pct": -20}),
        l2_robust_z.detect(140.0, {"median": 100, "mad": 2}, {"z_threshold": 2.5}),
        l3_quantile.detect(140.0, {"p10": 80, "p90": 120}, {}),
    ]
    d = evaluate_policy(hits, {"enabled": True, "min_methods_agree": 2})
    assert d["should_alert"] is True
    assert d["agree"] >= 2


def test_features_slot():
    # 2026-10-17 19:05:00 Iran ≈ need known ts from collector logs
    # 1792251300000 -> 19:05 Iran from earlier conversation
    feat = features_from_timestamp_ms(1792251300000)
    assert feat["slot_index"] == (19 * 60 + 5) // 2


def test_non_finite_detector_inputs_are_skipped_not_normal():
    import math

    assert l1_pct.detect(110.0, {"median": math.nan}, {}).status == "SKIP"
    assert l2_robust_z.detect(110.0, {"median": 100.0, "mad": math.nan}, {}).status == "SKIP"
    assert l3_quantile.detect(110.0, {"p10": math.nan, "p90": 120.0}, {}).status == "SKIP"


def test_policy_reports_insufficient_when_every_detector_skips():
    from core.detectors.base import DetectionHit

    hits = [
        DetectionHit("l1_pct", "SKIP", 0.0, "non_finite_numeric_input", {}),
        DetectionHit("l2_robust_z", "SKIP", 0.0, "mad_zero", {}),
    ]
    decision = evaluate_policy(hits, {"enabled": True, "min_methods_agree": 2})

    assert decision["label"] == "INSUFFICIENT"
    assert decision["should_alert"] is False


def test_policy_does_not_call_single_valid_normal_vote_normal():
    from core.detectors.base import DetectionHit

    hits = [
        DetectionHit("l1_pct", "OK", 0.0, "within_band", {}),
        DetectionHit("l2_robust_z", "SKIP", 0.0, "mad_zero", {}),
        DetectionHit("l3_quantile", "SKIP", 0.0, "missing_quantiles", {}),
    ]
    decision = evaluate_policy(hits, {"enabled": True, "min_methods_agree": 2})

    assert decision["label"] == "INSUFFICIENT"
    assert decision["should_alert"] is False


def test_policy_does_not_clear_alert_on_below_consensus_anomaly_vote():
    from core.detectors.base import DetectionHit

    hits = [
        DetectionHit("l1_pct", "HIGH", 24.0, "high", {"dev_pct": 24}),
        DetectionHit("l2_robust_z", "OK", 0.5, "normal", {}),
        DetectionHit("l3_quantile", "SKIP", 0.0, "missing_quantiles", {}),
    ]
    decision = evaluate_policy(hits, {"enabled": True, "min_methods_agree": 2})

    assert decision["label"] == "INCONCLUSIVE_HIGH"
    assert decision["should_alert"] is False
