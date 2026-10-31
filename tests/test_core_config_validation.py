from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.config import ConfigurationError, validate_core_config


def test_repository_core_config_passes_deep_validation():
    config_path = Path(__file__).resolve().parents[1] / "config" / "core.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    validate_core_config(config)


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"worker": []}, "worker must be an object"),
        ({"ops_monitor": {"point_change": []}}, "ops_monitor.point_change must be an object"),
        ({"hard_rules": {"clip": "enabled"}}, "hard_rules.clip must be an object"),
        ({"drift": {"alpha": 1.5}}, "drift.alpha must be <= 1"),
        ({"multi_window": {"short_slots": 0}}, "multi_window.short_slots must be >= 1"),
        ({"series": {"SERIES_A": {"detectors": []}}}, "series.SERIES_A.detectors must be an object"),
        ({"notify": {"webhook": []}}, "notify.webhook must be an object"),
    ],
)
def test_invalid_core_config_shapes_and_ranges_are_rejected(config, message):
    with pytest.raises(ConfigurationError, match=message.replace(".", r"\.")):
        validate_core_config(config)


def test_booleans_are_not_accepted_as_numeric_thresholds():
    with pytest.raises(ConfigurationError, match=r"drift\.alpha must be a finite number"):
        validate_core_config({"drift": {"alpha": True}})


def test_non_finite_numeric_values_are_rejected():
    with pytest.raises(ConfigurationError, match=r"ops_monitor\.expected_lag_seconds must be a finite number"):
        validate_core_config({"ops_monitor": {"expected_lag_seconds": float("nan")}})


def test_optional_baseline_paths_may_be_null():
    validate_core_config({"baseline": {"root": "data/baseline", "path": None, "csv_fallback": None}})


def test_non_finite_values_are_rejected_even_in_nested_unknown_sections():
    with pytest.raises(ConfigurationError, match=r"defaults\.detectors\.custom\.threshold must be finite"):
        validate_core_config({"defaults": {"detectors": {"custom": {"threshold": float("inf")}}}})


def test_nested_detector_and_per_series_override_types_are_checked():
    with pytest.raises(ConfigurationError, match=r"series\.SERIES_A\.detectors\.l1_pct\.enabled must be a boolean"):
        validate_core_config({"series": {"SERIES_A": {"detectors": {"l1_pct": {"enabled": "false"}}}}})
    with pytest.raises(ConfigurationError, match=r"ops_monitor\.series_overrides\.SERIES_A\.point_change\.enabled must be a boolean"):
        validate_core_config({"ops_monitor": {"series_overrides": {"SERIES_A": {"point_change": {"enabled": "false"}}}}})


def test_fractional_max_comparison_gap_slots_is_valid():
    validate_core_config({
        "ops_monitor": {
            "point_change": {"max_comparison_gap_slots": 1.5},
            "series_overrides": {
                "SERIES_A": {"point_change": {"max_comparison_gap_slots": 1.5}}
            },
        }
    })


def test_feedback_tune_accepts_negative_low_threshold_bounds():
    validate_core_config({
        "feedback_tune": {
            "enabled": True,
            "min_labels": 5,
            "fp_rate_widen": 0.4,
            "fp_rate_tighten": 0.1,
            "tp_rate_tighten_min": 0.7,
            "widen_factor": 1.25,
            "tighten_factor": 0.9,
            "min_high_pct": 10,
            "max_high_pct": 200,
            "min_low_pct": -80,
            "max_low_pct": -10,
            "min_critical_pct": 15,
            "max_critical_pct": 300,
            "also_bump_warn_hits_on_widen": True,
            "report_path": "data/reports/core/feedback_tune_report.json",
        }
    })


def test_feedback_tune_rejects_invalid_rate_bounds():
    with pytest.raises(ConfigurationError, match=r"feedback_tune\.fp_rate_widen must be <= 1"):
        validate_core_config({"feedback_tune": {"fp_rate_widen": 1.5}})


def test_ops_boolean_flags_must_be_json_booleans():
    with pytest.raises(ConfigurationError, match=r"ops_monitor\.point_change\.alert_zero_transition must be a boolean"):
        validate_core_config({"ops_monitor": {"point_change": {"alert_zero_transition": "false"}}})


def test_core_config_snapshot_hashes_the_exact_validated_bytes(tmp_path):
    import hashlib
    import json

    from core.config import load_core_config_snapshot

    path = tmp_path / "core.json"
    raw = json.dumps({"version": "snapshot-test", "worker": {"poll_seconds": 12}}, separators=(",", ":")).encode("utf-8")
    path.write_bytes(raw)

    config, revision, mtime_ns = load_core_config_snapshot(path)

    assert config["version"] == "snapshot-test"
    assert revision == hashlib.sha256(raw).hexdigest()
    assert mtime_ns == path.stat().st_mtime_ns


def test_load_core_config_snapshot_migrates_legacy_multiwindow_directions_without_changing_disk(tmp_path):
    import hashlib

    from core.config import load_core_config_snapshot

    path = tmp_path / "core.json"
    raw = json.dumps(
        {
            "multi_window": {
                "enabled": True,
                "short_slots": 2,
                "long_slots": 6,
                "min_short_breaches": 2,
                "min_long_breaches": 3,
                "apply_to_directions": ["MISSING", "HIGH", "HARD_ZERO"],
                "series_overrides": {
                    "SERIES_A": {"apply_to_directions": ["HARD_CLIP", "DRIFT_UP"]},
                    "SERIES_B": {"apply_to_directions": ["MISSING", "HARD_ZERO"]},
                },
            }
        },
        separators=(",", ":"),
    ).encode("utf-8")
    path.write_bytes(raw)

    config, revision, _mtime_ns = load_core_config_snapshot(path)

    assert revision == hashlib.sha256(raw).hexdigest()
    assert config["multi_window"]["apply_to_directions"] == ["HIGH"]
    assert config["multi_window"]["series_overrides"]["SERIES_A"]["apply_to_directions"] == ["DRIFT_UP"]
    assert "apply_to_directions" not in config["multi_window"]["series_overrides"]["SERIES_B"]
    # Read-time migration does not rewrite an operator-owned config file.
    assert path.read_bytes() == raw


@pytest.mark.parametrize("direction", ["MISSING", "HARD_ZERO", "HARD_CLIP"])
def test_new_multiwindow_config_still_rejects_non_sample_directions(direction):
    with pytest.raises(ConfigurationError, match=r"multi_window.apply_to_directions"):
        validate_core_config({
            "multi_window": {
                "enabled": True,
                "apply_to_directions": [direction],
            }
        })
