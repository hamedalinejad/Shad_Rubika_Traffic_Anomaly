
"""Load config/core.json — NOC-editable thresholds and toggles."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "core.json"


def load_core_config(path: Path | None = None) -> dict[str, Any]:
    p = path or CONFIG_PATH
    if not p.is_file():
        raise FileNotFoundError(f"Core config not found: {p}")
    with open(p, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("core.json must be a JSON object")
    return cfg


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
