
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
