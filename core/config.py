"""Load config/core.json — NOC-editable thresholds and toggles."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "core.json"
COLLECTOR_CONFIG_PATH = ROOT / "config" / "collector.json"


class ConfigurationError(Exception):
    """Raised when core.json is missing, unreadable, or structurally invalid."""


def load_core_config(path: Path | None = None) -> dict[str, Any]:
    p = path or CONFIG_PATH
    if not p.is_file():
        raise ConfigurationError(f"Core config not found: {p}")
    try:
        with open(p, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except OSError as exc:
        raise ConfigurationError(f"Cannot read core config: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"Invalid JSON in core config: {exc}") from exc
    if not isinstance(cfg, dict):
        raise ConfigurationError("core.json must be a JSON object")
    try:
        validate_core_config(cfg)
    except ConfigurationError:
        raise
    except Exception as exc:
        raise ConfigurationError(f"Invalid core config: {exc}") from exc
    return cfg


def load_collector_config_soft() -> dict[str, Any] | None:
    """Best-effort collector config (Core must not crash if missing)."""
    p = COLLECTOR_CONFIG_PATH
    if not p.is_file():
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def resolve_path(rel: str) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path.resolve()


def validate_core_config(cfg: dict[str, Any]) -> None:
    """Soft structural checks — raise only on clearly broken shapes."""
    if "ops_monitor" in cfg and cfg["ops_monitor"] is not None and not isinstance(cfg["ops_monitor"], dict):
        raise ConfigurationError("ops_monitor must be an object")
    if "series" in cfg and cfg["series"] is not None and not isinstance(cfg["series"], dict):
        raise ConfigurationError("series must be an object map")
    if "defaults" in cfg and cfg["defaults"] is not None and not isinstance(cfg["defaults"], dict):
        raise ConfigurationError("defaults must be an object")
    if "baseline_detect" in cfg and cfg["baseline_detect"] is not None and not isinstance(cfg["baseline_detect"], dict):
        raise ConfigurationError("baseline_detect must be an object")
    stores = cfg.get("stores")
    if stores is not None and not isinstance(stores, dict):
        raise ConfigurationError("stores must be an object")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = deepcopy(val)
    return out


def _default_detectors() -> dict[str, Any]:
    return {
        "l1_pct": {"enabled": True, "high_pct": 15.0, "low_pct": -20.0},
        "l2_robust_z": {"enabled": True, "z_threshold": 2.5, "mad_scale": 1.4826},
        "l3_quantile": {
            "enabled": True,
            "low_field": "p10",
            "high_field": "p90",
        },
        "l4_iqr": {"enabled": False, "k": 1.5},
    }


def _default_alert_policy() -> dict[str, Any]:
    return {
        "enabled": True,
        "min_methods_agree": 2,
        "cooldown_slots": 0,
        "warn_after_hits": 1,
        "critical_after_hits": 2,
        "resolve_after_ok_hits": 2,
        "severities": {
            "critical_when": "all_agree",
            "warning_when": "min_agree",
        },
    }


def baseline_detect_enabled(cfg: dict[str, Any]) -> bool:
    bd = cfg.get("baseline_detect")
    if isinstance(bd, dict) and "enabled" in bd:
        return bool(bd.get("enabled"))
    return True


def series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any] | None:
    """Merge baseline defaults + per-series overrides.

    Resolution order (baseline world):
      built-in defaults
      → cfg.defaults
      → cfg.baseline_detect.defaults (if present)
      → cfg.series[series_id]
      → cfg.baseline_detect.series[series_id] (if present)

    Returns None if series is not listed or explicitly disabled.
    """
    series_map = cfg.get("series") if isinstance(cfg.get("series"), dict) else {}
    bd = cfg.get("baseline_detect") if isinstance(cfg.get("baseline_detect"), dict) else {}
    bd_series = bd.get("series") if isinstance(bd.get("series"), dict) else {}

    if series_id not in series_map and series_id not in bd_series:
        return None

    sc = series_map.get(series_id) if isinstance(series_map.get(series_id), dict) else {}
    sc_bd = bd_series.get(series_id) if isinstance(bd_series.get(series_id), dict) else {}
    # Explicit disable wins
    if sc.get("enabled") is False or sc_bd.get("enabled") is False:
        return None
    # If only in one map and missing enabled, default True
    if not sc and not sc_bd:
        return None

    defaults_root = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
    bd_defaults = bd.get("defaults") if isinstance(bd.get("defaults"), dict) else {}

    det = _default_detectors()
    det = _deep_merge(det, defaults_root.get("detectors") or {})
    det = _deep_merge(det, bd_defaults.get("detectors") or {})
    det = _deep_merge(det, sc.get("detectors") or {})
    det = _deep_merge(det, sc_bd.get("detectors") or {})

    pol = _default_alert_policy()
    pol = _deep_merge(pol, defaults_root.get("alert_policy") or {})
    pol = _deep_merge(pol, bd_defaults.get("alert_policy") or {})
    pol = _deep_merge(pol, sc.get("alert_policy") or {})
    pol = _deep_merge(pol, sc_bd.get("alert_policy") or {})

    return {
        "series_id": series_id,
        "enabled": True,
        "detectors": det,
        "alert_policy": pol,
    }


def ops_series_override(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    """Return merged ops_monitor defaults + series_overrides[series_id]."""
    ops = cfg.get("ops_monitor") if isinstance(cfg.get("ops_monitor"), dict) else {}
    out: dict[str, Any] = {
        "expected_lag_seconds": ops.get("expected_lag_seconds"),
        "point_change": deepcopy(ops.get("point_change") or {}),
        "missing_data": deepcopy(ops.get("missing_data") or {}),
        "flatline": deepcopy(ops.get("flatline") or {}),
    }
    overrides = ops.get("series_overrides") if isinstance(ops.get("series_overrides"), dict) else {}
    ov = overrides.get(series_id) if isinstance(overrides.get(series_id), dict) else {}
    if not ov:
        return out
    for key in ("expected_lag_seconds",):
        if key in ov:
            out[key] = ov[key]
    for key in ("point_change", "missing_data", "flatline"):
        if isinstance(ov.get(key), dict):
            out[key] = _deep_merge(out.get(key) or {}, ov[key])
    return out
