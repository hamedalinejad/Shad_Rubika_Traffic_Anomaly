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
    with open(p, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ConfigurationError("core.json must be a JSON object")
    validate_core_config(cfg)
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
    stores = cfg.get("stores")
    if stores is not None and not isinstance(stores, dict):
        raise ConfigurationError("stores must be an object")


def series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any] | None:
    """Merge defaults + per-series overrides. None if series disabled/missing."""
    series_map = cfg.get("series") or {}
    if series_id not in series_map:
        return None
    sc = series_map[series_id]
    if not isinstance(sc, dict) or not sc.get("enabled", True):
        return None
    defaults = deepcopy(cfg.get("defaults") or {})
    det_def = defaults.get("detectors") or {}
    pol_def = defaults.get("alert_policy") or {}
    det = deepcopy(det_def) if isinstance(det_def, dict) else {}
    for name, ov in (sc.get("detectors") or {}).items():
        det.setdefault(name, {})
        if isinstance(ov, dict):
            det[name].update(ov)
    pol = deepcopy(pol_def) if isinstance(pol_def, dict) else {}
    if isinstance(sc.get("alert_policy"), dict):
        pol.update(sc["alert_policy"])
    return {"series_id": series_id, "detectors": det, "alert_policy": pol}
