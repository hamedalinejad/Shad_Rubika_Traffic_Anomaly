from __future__ import annotations

import pytest

from core.feedback import FeedbackStore
from core.feedback_tune import _get_ops_pc, apply_tune_plan
from core.maintenance import _m_cfg
from core.config import ConfigurationError, validate_core_config


def test_zero_notify_and_shadow_retention_means_keep_forever():
    config = _m_cfg({
        "maintenance": {
            "notify_log_keep_days": 0,
            "feedback_keep_days": 0,
            "shadow_keep_days": 0,
            "detections_keep_days": 0,
            "interval_hours": 24,
        }
    })
    assert config["notify_log_keep_days"] == 0
    assert config["shadow_keep_days"] == 0
    assert config["feedback_keep_days"] == 0
    assert config["detections_keep_days"] == 0


def test_maintenance_interval_must_be_positive():
    with pytest.raises(ConfigurationError, match=r"maintenance\.interval_hours must be >= 1"):
        validate_core_config({"maintenance": {"interval_hours": 0}})


def test_feedback_whitespace_idempotency_key_is_treated_as_absent(tmp_path):
    store = FeedbackStore(tmp_path / "feedback.sqlite")
    first = store.record(series_id="S", label="false_positive", idempotency_key="   ")
    second = store.record(series_id="S", label="false_positive", idempotency_key="   ")
    assert first != second


def test_feedback_tuner_respects_disabled_point_change(tmp_path):
    cfg = {
        "ops_monitor": {
            "point_change": {"enabled": False, "high_pct": 20, "low_pct": -20, "critical_pct": 30},
            "series_overrides": {},
        }
    }
    assert _get_ops_pc(cfg, "S")["enabled"] is False
    cfg["ops_monitor"]["series_overrides"]["S"] = {"point_change": {"enabled": True}}
    assert _get_ops_pc(cfg, "S")["enabled"] is True


def test_apply_tune_plan_refuses_to_enable_disabled_point_change(tmp_path, monkeypatch):
    import core.feedback_tune as tune

    cfg_path = tmp_path / "core.json"
    cfg_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(tune, "CONFIG_PATH", cfg_path)
    cfg = {
        "ops_monitor": {
            "point_change": {"enabled": False, "high_pct": 20, "low_pct": -20, "critical_pct": 30},
            "series_overrides": {},
        }
    }
    plan = {"changes": [{"series_id": "S", "to": {"high_pct": 25, "low_pct": -25, "critical_pct": 40, "warn_after_hits": 2, "critical_after_hits": 3}}]}
    with pytest.raises(ValueError, match="Refusing to enable disabled point_change detector"):
        apply_tune_plan(plan, cfg, dry_run=False)
