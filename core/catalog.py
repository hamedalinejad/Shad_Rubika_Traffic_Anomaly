"""Build the monitored-series catalog from Collector + Core config.

WAF top-policy series stay excluded (disabled in collector / name filter).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.config import ROOT, load_collector_config_soft
from core.logging_util import get_logger

log = get_logger("core.catalog")

_WAF_MARKERS = ("WAF_POLICY", "WAF_TOP")


def _is_excluded_series(series_id: str) -> bool:
    sid = (series_id or "").upper()
    return any(m in sid for m in _WAF_MARKERS)


def build_series_catalog(core_cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return series_id -> metadata for ops monitor + bus routing."""
    bus_cfg = core_cfg.get("bus") or {}
    ops_cfg = core_cfg.get("ops_monitor") or {}
    series_overrides = ops_cfg.get("series_overrides") or {}
    if not isinstance(series_overrides, dict):
        series_overrides = {}

    default_interval = 120
    try:
        default_interval = max(30, int((core_cfg.get("time") or {}).get("slot_minutes", 2) * 60))
    except (TypeError, ValueError):
        default_interval = 120
    default_lag = float(ops_cfg.get("expected_lag_seconds") or 360)

    catalog: dict[str, dict[str, Any]] = {}

    # Prefer collector.json when present (source of truth for enabled panels).
    coll = load_collector_config_soft()
    coll_series = []
    if coll:
        coll_series = [s for s in (coll.get("series") or []) if isinstance(s, dict)]
        bus_cfg = coll.get("bus") or bus_cfg

    auto = bool(ops_cfg.get("auto_discover_collector_series", True))
    if auto and coll_series:
        for item in coll_series:
            if not item.get("enabled", True):
                continue
            sid = str(item.get("series_id") or "").strip()
            if not sid or _is_excluded_series(sid):
                continue
            override = series_overrides.get(sid) if isinstance(series_overrides.get(sid), dict) else {}
            interval = override.get("interval_seconds", item.get("interval_seconds") or default_interval)
            expected_lag = override.get(
                "expected_lag_seconds",
                item.get("expected_lag_seconds", default_lag),
            )
            try:
                interval_i = max(30, int(interval or default_interval))
            except (TypeError, ValueError):
                interval_i = default_interval
            try:
                lag_f = max(0.0, float(expected_lag or 0))
            except (TypeError, ValueError):
                lag_f = default_lag
            catalog[sid] = {
                "series_id": sid,
                "bus_table": str(item.get("bus_table") or bus_cfg.get("table") or "points"),
                "interval_seconds": interval_i,
                "expected_lag_seconds": lag_f,
                "panel_title": str(item.get("panel_title") or item.get("axis_name") or sid),
                "axis_name": str(item.get("axis_name") or ""),
                "panel_id": item.get("panel_id"),
                "itemid": str(item.get("itemid") or ""),
                "dashboard_uid": str(item.get("dashboard_uid") or ""),
                "dashboard_url": str(item.get("dashboard_url") or ""),
                "query_file": str(item.get("query_file") or ""),
                "endpoint": str(item.get("endpoint") or ""),
                "enabled": True,
                "priority": int(item.get("priority") or 100),
            }

    # Explicit Core series entries (metadata merge / non-collector series).
    for sid, sc in (core_cfg.get("series") or {}).items():
        if not isinstance(sc, dict):
            continue
        if _is_excluded_series(str(sid)):
            continue
        if sc.get("enabled", True) is False and sid not in catalog:
            continue
        if sid in catalog:
            for key in (
                "panel_title", "axis_name", "panel_id", "itemid",
                "dashboard_uid", "dashboard_url", "query_file", "endpoint",
            ):
                if sc.get(key) is not None:
                    catalog[sid][key] = sc[key]
            continue
        override = series_overrides.get(sid) if isinstance(series_overrides.get(sid), dict) else {}
        interval = override.get("interval_seconds", sc.get("interval_seconds") or default_interval)
        expected_lag = override.get("expected_lag_seconds", sc.get("expected_lag_seconds", default_lag))
        try:
            interval_i = max(30, int(interval or default_interval))
        except (TypeError, ValueError):
            interval_i = default_interval
        try:
            lag_f = max(0.0, float(expected_lag or 0))
        except (TypeError, ValueError):
            lag_f = default_lag
        catalog[sid] = {
            "series_id": sid,
            "bus_table": str(sc.get("bus_table") or bus_cfg.get("table") or "points"),
            "interval_seconds": interval_i,
            "expected_lag_seconds": lag_f,
            "panel_title": str(sc.get("panel_title") or sc.get("axis_name") or sid),
            "axis_name": str(sc.get("axis_name") or ""),
            "panel_id": sc.get("panel_id"),
            "itemid": str(sc.get("itemid") or ""),
            "dashboard_uid": str(sc.get("dashboard_uid") or ""),
            "dashboard_url": str(sc.get("dashboard_url") or ""),
            "query_file": str(sc.get("query_file") or ""),
            "endpoint": str(sc.get("endpoint") or ""),
            "enabled": bool(sc.get("enabled", True)),
            "priority": int(sc.get("priority") or 100),
        }

    log.debug("catalog size=%s", len(catalog))
    return catalog
