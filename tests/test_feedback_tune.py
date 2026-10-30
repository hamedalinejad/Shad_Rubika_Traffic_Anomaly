from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.feedback import FeedbackStore
from core.feedback_tune import _series_label_counts, _tune_cfg, apply_tune_plan, build_tune_plan


def test_feedback_tune_aggregates_all_rows_not_only_the_most_recent_10000(tmp_path):
    store = FeedbackStore(tmp_path / "feedback.sqlite")
    with store._connect() as conn:
        conn.executemany(
            "INSERT INTO alert_feedback(series_id, label) VALUES (?, ?)",
            [("SERIES_A", "false_positive")] * 10_005
            + [("SERIES_A", "true_positive")] * 3
            + [("SERIES_B", "expected")] * 2,
        )

    assert _series_label_counts(store) == {
        "SERIES_A": {"false_positive": 10_005, "true_positive": 3},
        "SERIES_B": {"expected": 2},
    }


@pytest.mark.parametrize(
    ("label_counts", "action", "expected_low", "expected_fp", "expected_noise"),
    [
        ([{"series_id": "S", "label": "false_positive", "n": 3},
          {"series_id": "S", "label": "true_positive", "n": 2}], "widen", -25.0, 0.6, 0.6),
        ([{"series_id": "S", "label": "false_positive", "n": 1},
          {"series_id": "S", "label": "true_positive", "n": 9}], "tighten", -18.0, 0.1, 0.1),
        ([{"series_id": "S", "label": "false_positive", "n": 2},
          {"series_id": "S", "label": "expected", "n": 2},
          {"series_id": "S", "label": "true_positive", "n": 1}], "widen", -25.0, 0.4, 0.8),
    ],
)
def test_feedback_tune_separates_fp_rate_from_noise_and_moves_negative_bound(
    monkeypatch, label_counts, action, expected_low, expected_fp, expected_noise
):
    import core.feedback_tune as tune_module

    class FakeStore:
        def counts_by_series_and_label(self):
            return label_counts

    monkeypatch.setattr(tune_module, "open_feedback_store", lambda cfg: FakeStore())
    cfg = {
        "feedback_tune": {
            "min_labels": 5,
            "fp_rate_widen": 0.4,
            "fp_rate_tighten": 0.1,
            "tp_rate_tighten_min": 0.7,
            "widen_factor": 1.25,
            "tighten_factor": 0.9,
            "min_low_pct": -80,
            "max_low_pct": -10,
        },
        "ops_monitor": {
            "point_change": {
                "high_pct": 20,
                "low_pct": -20,
                "critical_pct": 30,
                "warn_after_hits": 1,
                "critical_after_hits": 2,
            }
        },
    }

    plan = build_tune_plan(cfg)

    assert plan["change_count"] == 1
    change = plan["changes"][0]
    assert change["action"] == action
    assert change["to"]["low_pct"] == expected_low
    assert change["fp_rate"] == expected_fp
    assert change["noise_rate"] == expected_noise


def test_feedback_tune_rejects_invalid_bounds_and_preserves_explicit_zero_rates():
    with pytest.raises(ValueError, match="widen_factor"):
        _tune_cfg({"feedback_tune": {"widen_factor": 1.0}})
    with pytest.raises(ValueError, match="low-percent bounds"):
        _tune_cfg({"feedback_tune": {"min_low_pct": -5, "max_low_pct": 0}})
    zero_rates = _tune_cfg({
        "feedback_tune": {"fp_rate_widen": 0.0, "fp_rate_tighten": 0.0}
    })
    assert zero_rates["fp_rate_widen"] == 0.0
    assert zero_rates["fp_rate_tighten"] == 0.0


def test_feedback_tune_skips_invalid_current_threshold_signs(monkeypatch):
    import core.feedback_tune as tune_module

    class FakeStore:
        def counts_by_series_and_label(self):
            return [{"series_id": "S", "label": "false_positive", "n": 5}]

    monkeypatch.setattr(tune_module, "open_feedback_store", lambda cfg: FakeStore())
    cfg = {
        "ops_monitor": {"point_change": {"high_pct": 20, "low_pct": 10, "critical_pct": 30}}
    }
    plan = build_tune_plan(cfg)
    assert plan["change_count"] == 0
    assert plan["skipped"][0]["reason"] == "invalid_current_threshold_sign_or_value"


def test_apply_tune_plan_writes_config_atomically_and_keeps_unique_backup(tmp_path, monkeypatch):
    import core.feedback_tune as tune_module

    config_path = tmp_path / "core.json"
    original = {"version": "3.0", "ops_monitor": {"series_overrides": {}}}
    config_path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(tune_module, "CONFIG_PATH", config_path)
    plan = {
        "changes": [{
            "series_id": "SERIES_A",
            "to": {
                "high_pct": 25.0, "low_pct": -25.0, "critical_pct": 40.0,
                "warn_after_hits": 2, "critical_after_hits": 3,
            },
        }]
    }

    result = apply_tune_plan(plan, original, dry_run=False)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert result["written"] is True
    assert result["backup_path"]
    assert json.loads(Path(result["backup_path"]).read_text(encoding="utf-8")) == original
    assert saved["ops_monitor"]["series_overrides"]["SERIES_A"]["point_change"]["low_pct"] == -25.0
    assert list(tmp_path.glob(".core.json.*.tmp")) == []


def test_feedback_tune_excludes_unknown_labels_from_reviewed_rates(monkeypatch):
    import core.feedback_tune as tune_module

    class FakeStore:
        def counts_by_series_and_label(self):
            return [
                {"series_id": "S", "label": "false_positive", "n": 2},
                {"series_id": "S", "label": "true_positive", "n": 3},
                {"series_id": "S", "label": "unknown", "n": 100},
            ]

    monkeypatch.setattr(tune_module, "open_feedback_store", lambda cfg: FakeStore())
    cfg = {
        "feedback_tune": {"min_labels": 5, "fp_rate_widen": 0.4},
        "ops_monitor": {"point_change": {"high_pct": 20, "low_pct": -20, "critical_pct": 30}},
    }
    plan = build_tune_plan(cfg)
    assert plan["change_count"] == 1
    assert plan["changes"][0]["samples"] == 5
    assert plan["changes"][0]["fp_rate"] == 0.4
    assert plan["changes"][0]["noise_rate"] == 0.4
