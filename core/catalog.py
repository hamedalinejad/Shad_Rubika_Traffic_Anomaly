"""Build the monitored-series catalog from Collector + Core config.

WAF top-policy series stay excluded (disabled in collector / name filter).
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from core.config import ROOT, load_collector_config_soft
from core.logging_util import get_logger

log = get_logger("core.catalog")

_WAF_MARKERS = ("WAF_POLICY", "WAF_TOP")
_SAFE_TABLE = re.compile(r"^[A-Za-z0-9_]+$")


def _safe_bus_table(value: Any, fallback: Any = "points") -> str:
    name = str(value or fallback or "points")
    if _SAFE_TABLE.fullmatch(name):
        return name
    fallback_name = str(fallback or "points")
    if _SAFE_TABLE.fullmatch(fallback_name):
        log.warning("invalid collector bus table %r; falling back to %s", name, fallback_name)
        return fallback_name
    log.warning("invalid collector bus table %r and fallback %r; using points", name, fallback_name)
    return "points"


def _nonnegative_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) and number >= 0 else default


def _as_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"false", "0", "no", "off", "disabled"}:
            return False
        if normalized in {"true", "1", "yes", "on", "enabled"}:
            return True
    return default


def _int_or_default(value: Any, default: int) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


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
    raw_default_lag = ops_cfg.get("expected_lag_seconds")
    default_lag = 360.0 if raw_default_lag is None else _nonnegative_float(raw_default_lag, 360.0)

    catalog: dict[str, dict[str, Any]] = {}

    # Prefer collector.json when present (source of truth for enabled panels).
    coll = load_collector_config_soft()
    coll_series = []
    if not isinstance(coll, dict):
        coll = {}
    if coll:
        raw_series = coll.get("series")
        coll_series = [s for s in raw_series if isinstance(s, dict)] if isinstance(raw_series, list) else []
        collector_bus = coll.get("bus")
        if isinstance(collector_bus, dict) and collector_bus:
            bus_cfg = collector_bus

    auto = bool(ops_cfg.get("auto_discover_collector_series", True))
    if auto and coll_series:
        for item in coll_series:
            if not _as_bool(item.get("enabled", True), True):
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
                lag_f = _nonnegative_float(expected_lag, default_lag)
            except (TypeError, ValueError):
                lag_f = default_lag
            catalog[sid] = {
                "series_id": sid,
                "bus_table": _safe_bus_table(item.get("bus_table"), bus_cfg.get("table") or "points"),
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
                "priority": _int_or_default(item.get("priority"), 100),
            }

    # Explicit Core series entries (metadata merge / non-collector series).
    for sid, sc in (core_cfg.get("series") or {}).items():
        if not isinstance(sc, dict):
            continue
        if _is_excluded_series(str(sid)):
            continue
        if not _as_bool(sc.get("enabled", True), True) and sid not in catalog:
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
            lag_f = _nonnegative_float(expected_lag, default_lag)
        except (TypeError, ValueError):
            lag_f = default_lag
        catalog[sid] = {
            "series_id": sid,
            "bus_table": _safe_bus_table(sc.get("bus_table"), bus_cfg.get("table") or "points"),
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
            "enabled": _as_bool(sc.get("enabled", True), True),
            "priority": _int_or_default(sc.get("priority"), 100),
        }

    log.debug("catalog size=%s", len(catalog))
    return catalog
