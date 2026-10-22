"""Core configuration loading, fail-fast validation and path resolution."""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "core.json"


def _number(
    value: Any,
    label: str,
    errors: list[str],
    *,
    minimum: float | None = None,
    strictly_positive: bool = False,
) -> float | None:
    if isinstance(value, bool):
        errors.append(f"{label} must be numeric, not boolean")
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        errors.append(f"{label} must be a finite number")
        return None
    if not math.isfinite(number):
        errors.append(f"{label} must be finite")
        return None
    if minimum is not None and number < minimum:
        errors.append(f"{label} must be >= {minimum:g}")
    if strictly_positive and number <= 0:
        errors.append(f"{label} must be > 0")
    return number


def _integer(
    value: Any,
    label: str,
    errors: list[str],
    *,
    minimum: int = 1,
) -> int | None:
    number = _number(value, label, errors, minimum=minimum)
    if number is None:
        return None
    if not number.is_integer():
        errors.append(f"{label} must be an integer")
        return None
    return int(number)


def _validate_rule(
    rule: Any,
    label: str,
    errors: list[str],
    *,
    minimum_slots: bool = False,
) -> None:
    if not isinstance(rule, dict):
        errors.append(f"{label} must be an object")
        return

    if "enabled" in rule and not isinstance(rule["enabled"], bool):
        errors.append(f"{label}.enabled must be boolean")

    if label.endswith("point_change"):
        high = _number(rule.get("high_pct", 20), f"{label}.high_pct", errors)
        low = _number(rule.get("low_pct", -20), f"{label}.low_pct", errors)
        if high is not None and high < 0:
            errors.append(f"{label}.high_pct must be >= 0")
        if low is not None and low > 0:
            errors.append(f"{label}.low_pct must be <= 0")
        if "critical_pct" in rule and rule["critical_pct"] is not None:
            _number(rule["critical_pct"], f"{label}.critical_pct", errors, minimum=0)
        if "max_comparison_gap_slots" in rule:
            _number(rule["max_comparison_gap_slots"], f"{label}.max_comparison_gap_slots", errors, minimum=1)
        warn = rule.get("warn_after_hits", 1)
        critical = rule.get("critical_after_hits", warn)
        warn_n = _integer(warn, f"{label}.warn_after_hits", errors, minimum=1)
        critical_n = _integer(critical, f"{label}.critical_after_hits", errors, minimum=1)
        if warn_n is not None and critical_n is not None and critical_n < warn_n:
            errors.append(f"{label}.critical_after_hits must be >= warn_after_hits")
    elif label.endswith("missing_data"):
        warn_n = _integer(
            rule.get("warn_after_missed_slots", 2),
            f"{label}.warn_after_missed_slots", errors, minimum=1,
        )
        critical_n = _integer(
            rule.get("critical_after_missed_slots", warn_n or 3),
            f"{label}.critical_after_missed_slots", errors, minimum=1,
        )
        if warn_n is not None and critical_n is not None and critical_n < warn_n:
            errors.append(f"{label}.critical_after_missed_slots must be >= warn_after_missed_slots")
        for key, default in (
            ("never_seen_warn_after_seconds", 600),
            ("never_seen_critical_after_seconds", 900),
            ("lag_slack_seconds", 0),
            ("expected_lag_seconds", 0),
        ):
            if key in rule:
                _number(rule[key], f"{label}.{key}", errors, minimum=0)
            elif key.startswith("never_seen") and default <= 0:
                errors.append(f"{label}.{key} must be > 0")
    elif label.endswith("flatline"):
        warn_n = _integer(rule.get("warn_after_hits", 5), f"{label}.warn_after_hits", errors, minimum=1)
        critical_n = _integer(rule.get("critical_after_hits", 10), f"{label}.critical_after_hits", errors, minimum=1)
        if warn_n is not None and critical_n is not None and critical_n < warn_n:
            errors.append(f"{label}.critical_after_hits must be >= warn_after_hits")


def _validate_detector_config(detectors: Any, label: str, errors: list[str]) -> None:
    if not isinstance(detectors, dict):
        errors.append(f"{label} must be an object")
        return

    supported = {"l1_pct", "l2_robust_z", "l3_quantile"}
    for name, rule in detectors.items():
        detector_label = f"{label}.{name}"
        if name not in supported:
            errors.append(f"{detector_label} is not registered; supported detectors: {', '.join(sorted(supported))}")
            continue
        if not isinstance(rule, dict):
            errors.append(f"{detector_label} must be an object")
            continue
        if "enabled" in rule and not isinstance(rule["enabled"], bool):
            errors.append(f"{detector_label}.enabled must be boolean")

        if name == "l1_pct":
            high = _number(rule.get("high_pct", 15), f"{detector_label}.high_pct", errors)
            low = _number(rule.get("low_pct", -20), f"{detector_label}.low_pct", errors)
            if high is not None and high < 0:
                errors.append(f"{detector_label}.high_pct must be >= 0")
            if low is not None and low > 0:
                errors.append(f"{detector_label}.low_pct must be <= 0")
        elif name == "l2_robust_z":
            _number(rule.get("z_threshold", 2.5), f"{detector_label}.z_threshold", errors, strictly_positive=True)
            _number(rule.get("mad_scale", 1.4826), f"{detector_label}.mad_scale", errors, strictly_positive=True)


def _validate_alert_policy(policy: Any, label: str, errors: list[str]) -> None:
    if not isinstance(policy, dict):
        errors.append(f"{label} must be an object")
        return
    if "enabled" in policy and not isinstance(policy["enabled"], bool):
        errors.append(f"{label}.enabled must be boolean")
    if "min_methods_agree" in policy:
        _integer(policy["min_methods_agree"], f"{label}.min_methods_agree", errors, minimum=1)
    if "cooldown_slots" in policy:
        _integer(policy["cooldown_slots"], f"{label}.cooldown_slots", errors, minimum=0)


def validate_core_config(cfg: dict[str, Any]) -> None:
    """Validate structure and high-impact runtime thresholds before worker startup."""
    errors: list[str] = []
    sections = (
        "bus", "baseline", "stores", "time", "worker", "defaults",
        "series", "baseline_detect", "ops_monitor",
    )
    for section in sections:
        if section in cfg and not isinstance(cfg[section], dict):
            errors.append(f"{section} must be an object")
    if errors:
        raise ValueError("Invalid Core configuration:\n- " + "\n- ".join(errors))

    defaults = cfg.get("defaults") or {}
    if defaults:
        _validate_detector_config(defaults.get("detectors") or {}, "defaults.detectors", errors)
        _validate_alert_policy(defaults.get("alert_policy") or {}, "defaults.alert_policy", errors)

    bus = cfg.get("bus") or {}
    if "table" in bus:
        table = str(bus["table"])
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table) is None:
            errors.append(
                "bus.table must start with an ASCII letter or underscore and contain only ASCII letters, digits, and underscores"
            )

    worker = cfg.get("worker") or {}
    if "batch_size" in worker:
        _integer(worker["batch_size"], "worker.batch_size", errors, minimum=1)
    if "poll_seconds" in worker:
        _number(worker["poll_seconds"], "worker.poll_seconds", errors, strictly_positive=True)
    if "max_processing_attempts" in worker:
        _integer(worker["max_processing_attempts"], "worker.max_processing_attempts", errors, minimum=1)

    time_cfg = cfg.get("time") or {}
    if "slot_minutes" in time_cfg:
        _integer(time_cfg["slot_minutes"], "time.slot_minutes", errors, minimum=1)

    ops = cfg.get("ops_monitor") or {}
    if "enabled" in ops and not isinstance(ops["enabled"], bool):
        errors.append("ops_monitor.enabled must be boolean")
    if "expected_lag_seconds" in ops:
        _number(ops["expected_lag_seconds"], "ops_monitor.expected_lag_seconds", errors, minimum=0)

    for rule_name in ("point_change", "missing_data", "flatline"):
        if rule_name in ops:
            _validate_rule(ops[rule_name], f"ops_monitor.{rule_name}", errors)

    overrides = ops.get("series_overrides") or {}
    if not isinstance(overrides, dict):
        errors.append("ops_monitor.series_overrides must be an object")
    else:
        for series_id, override in overrides.items():
            label = f"ops_monitor.series_overrides[{series_id!r}]"
            if not isinstance(override, dict):
                errors.append(f"{label} must be an object")
                continue
            for rule_name in ("point_change", "missing_data", "flatline"):
                if rule_name in override:
                    _validate_rule(override[rule_name], f"{label}.{rule_name}", errors)
            for key in ("interval_seconds", "expected_lag_seconds"):
                if key in override:
                    if key == "interval_seconds":
                        _integer(override[key], f"{label}.{key}", errors, minimum=30)
                    else:
                        _number(override[key], f"{label}.{key}", errors, minimum=0)

    series = cfg.get("series") or {}
    if isinstance(series, dict):
        for series_id, item in series.items():
            if not isinstance(item, dict):
                errors.append(f"series[{series_id!r}] must be an object")
                continue
            if "enabled" in item and not isinstance(item["enabled"], bool):
                errors.append(f"series[{series_id!r}].enabled must be boolean")
            if "interval_seconds" in item:
                _integer(item["interval_seconds"], f"series[{series_id!r}].interval_seconds", errors, minimum=30)
            if "expected_lag_seconds" in item:
                _number(item["expected_lag_seconds"], f"series[{series_id!r}].expected_lag_seconds", errors, minimum=0)
            _validate_detector_config(
                item.get("detectors") or {}, f"series[{series_id!r}].detectors", errors
            )
            _validate_alert_policy(
                item.get("alert_policy") or {}, f"series[{series_id!r}].alert_policy", errors
            )

    if errors:
        raise ValueError("Invalid Core configuration:\n- " + "\n- ".join(errors))


def load_core_config(path: Path | None = None) -> dict[str, Any]:
    p = path or CONFIG_PATH
    if not p.is_file():
        raise FileNotFoundError(f"Core config not found: {p}")
    with open(p, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("core.json must be a JSON object")
    validate_core_config(cfg)
    return cfg


def resolve_path(rel: str | Path) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path.resolve()


def series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any] | None:
    """Merge defaults + per-series overrides. None if series disabled/missing."""
    series_map = cfg.get("series") or {}
    if not isinstance(series_map, dict):
        return None
    sc = series_map.get(series_id)
    if not isinstance(sc, dict) or sc.get("enabled", True) is False:
        return None
    defaults = deepcopy(cfg.get("defaults") or {})
    det_def = defaults.get("detectors") or {}
    pol_def = defaults.get("alert_policy") or {}
    det = deepcopy(det_def) if isinstance(det_def, dict) else {}
    overrides = sc.get("detectors") or {}
    if isinstance(overrides, dict):
        for name, ov in overrides.items():
            if not isinstance(ov, dict):
                continue
            if not isinstance(det.get(name), dict):
                det[name] = {}
            det[name].update(ov)
    pol = deepcopy(pol_def) if isinstance(pol_def, dict) else {}
    series_policy = sc.get("alert_policy") or {}
    if isinstance(series_policy, dict):
        pol.update(series_policy)
    return {"series_id": series_id, "detectors": det, "alert_policy": pol}
