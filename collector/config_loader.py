"""Load and resolve config/collector.json (multi-endpoint, separate events DB)."""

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


def _resolve_path(rel: str) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path


def resolve_bus_path(cfg: dict[str, Any]) -> Path:
    bus = cfg.get("bus")
    rel = bus.get("sqlite_path") if isinstance(bus, dict) else None
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError("config/collector.json bus.sqlite_path must be a non-empty path")
    path = _resolve_path(rel.strip())
    if path.exists() and path.is_dir():
        raise ValueError(f"config/collector.json bus.sqlite_path points to a directory: {path}")
    return path


def resolve_events_path(cfg: dict[str, Any]) -> Path:
    """Separate SQLite for operational events (not mixed with points)."""
    store = cfg.get("events_store") or {}
    rel = store.get("sqlite_path") or "data/events/collector_events.sqlite"
    return _resolve_path(str(rel))


def resolve_events_table(cfg: dict[str, Any]) -> str:
    store = cfg.get("events_store") or {}
    return str(store.get("table") or "collector_events")


def event_policy(cfg: dict[str, Any]) -> dict[str, Any]:
    return dict((cfg.get("events") or {}).get("policy") or {})


def resolve_endpoint(cfg: dict[str, Any], series: dict[str, Any]) -> dict[str, Any]:
    defaults = dict(cfg.get("defaults") or {})
    endpoints = cfg.get("endpoints") or {}
    ep_name = series.get("endpoint") or "main"
    ep = dict(endpoints.get(ep_name) or {})
    merged = {**defaults, **ep}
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
        g = cfg.get("grafana") or {}
        if g.get("base_url"):
            merged = {**merged, **g}
    merged["_endpoint_name"] = ep_name
    return merged
