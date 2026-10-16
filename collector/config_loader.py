"""Load and resolve config/collector.json (multi-endpoint aware)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.utils import CONFIG_DIR, ROOT_DIR


def load_collector_config() -> dict[str, Any]:
    path = CONFIG_DIR / "collector.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing config: {path}")
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("collector.json must be a JSON object")
    return cfg


def resolve_bus_path(cfg: dict[str, Any]) -> Path:
    rel = cfg.get("bus", {}).get("sqlite_path", "data/bus/points.sqlite")
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path


def resolve_endpoint(cfg: dict[str, Any], series: dict[str, Any]) -> dict[str, Any]:
    """
    Merge defaults + named endpoint + optional per-series overrides.
    Series may set: endpoint (name), or base_url directly.
    """
    defaults = dict(cfg.get("defaults") or {})
    endpoints = cfg.get("endpoints") or {}
    ep_name = series.get("endpoint") or "main"
    ep = dict(endpoints.get(ep_name) or {})

    merged = {**defaults, **ep}

    # per-series overrides
    for key in (
        "base_url",
        "auth_mode",
        "timeout_seconds",
        "verify_tls",
        "username_env",
        "password_env",
    ):
        if series.get(key) is not None:
            merged[key] = series[key]

    if not merged.get("base_url"):
        # fallback legacy single grafana block
        g = cfg.get("grafana") or {}
        if g.get("base_url"):
            merged = {**merged, **g}

    merged["_endpoint_name"] = ep_name
    return merged
