"""Load and validate config/core.json — NOC-editable thresholds and toggles."""
from __future__ import annotations

import json
import math
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "core.json"


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be a JSON object")
    return value


def _finite_number(value: Any, path: str, *, minimum: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{path} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{path} must be a finite number")
    if minimum is not None and number < minimum:
        raise ValueError(f"{path} must be >= {minimum}")
    return number


def _validate_hit_thresholds(rule: dict[str, Any], path: str) -> None:
    if "warn_after_hits" in rule:
        warn = _finite_number(rule["warn_after_hits"], f"{path}.warn_after_hits", minimum=1)
        if not warn.is_integer():
            raise ValueError(f"{path}.warn_after_hits must be an integer")
    else:
        warn = 1.0
    if "critical_after_hits" in rule:
        critical = _finite_number(rule["critical_after_hits"], f"{path}.critical_after_hits", minimum=1)
        if not critical.is_integer():
            raise ValueError(f"{path}.critical_after_hits must be an integer")
        if critical < warn:
            raise ValueError(f"{path}.critical_after_hits must be >= warn_after_hits")


def _validate_missed_thresholds(rule: dict[str, Any], path: str) -> None:
    warn = _finite_number(rule.get("warn_after_missed_slots", 2), f"{path}.warn_after_missed_slots", minimum=1)
    critical = _finite_number(rule.get("critical_after_missed_slots", 3), f"{path}.critical_after_missed_slots", minimum=1)
    if not warn.is_integer() or not critical.is_integer():
        raise ValueError(f"{path} missed-slot thresholds must be integers")
    if critical < warn:
        raise ValueError(f"{path}.critical_after_missed_slots must be >= warn_after_missed_slots")


def validate_core_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Fail fast on configuration errors that could silently disable monitoring."""
    for key in ("bus", "baseline", "stores", "time", "worker", "defaults", "series", "ops_monitor"):
        if key in cfg:
            _mapping(cfg[key], key)

    worker = cfg.get("worker") or {}
    bus = cfg.get("bus") or {}
    batch_size = worker.get("batch_size", bus.get("batch_size", 200))
    batch_num = _finite_number(batch_size, "worker.batch_size", minimum=1)
    if not batch_num.is_integer():
        raise ValueError("worker.batch_size must be an integer")
    poll = _finite_number(worker.get("poll_seconds", 30), "worker.poll_seconds", minimum=0.1)

    ops = cfg.get("ops_monitor") or {}
    _finite_number(ops.get("expected_lag_seconds", 0), "ops_monitor.expected_lag_seconds", minimum=0)
    rules = {}
    for name in ("point_change", "missing_data", "flatline"):
        value = ops.get(name, {})
        rules[name] = _mapping(value, f"ops_monitor.{name}") if value is not None else {}

    for name, rule in rules.items():
        path = f"ops_monitor.{name}"
        if name in ("point_change", "flatline"):
            _validate_hit_thresholds(rule, path)
        elif name == "missing_data":
            _validate_missed_thresholds(rule, path)
            for key in ("never_seen_warn_after_seconds", "never_seen_critical_after_seconds", "lag_slack_seconds", "expected_lag_seconds"):
                if key in rule:
                    _finite_number(rule[key], f"{path}.{key}", minimum=0)

    if "point_change" in rules:
        change = rules["point_change"]
        high = _finite_number(change.get("high_pct", 20), "ops_monitor.point_change.high_pct")
        low = _finite_number(change.get("low_pct", -20), "ops_monitor.point_change.low_pct")
        if high < 0 or low > 0:
            raise ValueError("ops_monitor.point_change.high_pct must be >= 0 and low_pct must be <= 0")
        if change.get("critical_pct") is not None:
            _finite_number(change["critical_pct"], "ops_monitor.point_change.critical_pct", minimum=0)

    series = cfg.get("series") or {}
    for sid, item in series.items():
        row = _mapping(item, f"series.{sid}")
        if "detectors" in row:
            detectors = _mapping(row["detectors"], f"series.{sid}.detectors")
            for name, options in detectors.items():
                _mapping(options, f"series.{sid}.detectors.{name}")
        if "alert_policy" in row:
            _mapping(row["alert_policy"], f"series.{sid}.alert_policy")

    overrides = ops.get("series_overrides", {})
    if overrides is not None:
        _mapping(overrides, "ops_monitor.series_overrides")
        for sid, value in overrides.items():
            _mapping(value, f"ops_monitor.series_overrides.{sid}")

    # Keep type validation near loading so downstream code can rely on mappings.
    _ = poll
    return cfg


def load_core_config(path: Path | None = None) -> dict[str, Any]:
    p = path or CONFIG_PATH
    if not p.is_file():
        raise FileNotFoundError(f"Core config not found: {p}")
    with open(p, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("core.json must be a JSON object")
    return validate_core_config(cfg)


def resolve_path(rel: str) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path.resolve()


def series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any] | None:
    """Merge defaults + per-series overrides. None if series disabled/missing."""
    series_map = cfg.get("series") or {}
    if series_id not in series_map:
        return None
    sc = series_map[series_id]
    if not sc.get("enabled", True):
        return None
    defaults = deepcopy(cfg.get("defaults") or {})
    det_def = defaults.get("detectors") or {}
    pol_def = defaults.get("alert_policy") or {}
    det = deepcopy(det_def)
    for name, ov in (sc.get("detectors") or {}).items():
        det.setdefault(name, {})
        det[name].update(ov or {})
    pol = deepcopy(pol_def)
    pol.update(sc.get("alert_policy") or {})
    return {"series_id": series_id, "detectors": det, "alert_policy": pol}
