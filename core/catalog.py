"""Build the monitored-series catalog from the Collector Registry only.

A4.2.2: Core does not invent series from core.json parallel catalogs.
A4.6.1: Registry load is validated; bus_table is never guessed.
"""

from __future__ import annotations

import math
from typing import Any

from core.config import load_collector_config_required
from core.logging_util import get_logger

log = get_logger("core.catalog")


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


def _baseline_folder_component(value: Any) -> str:
    """Normalize Registry folder names from POSIX or Windows-style paths."""
    raw = str(value or "").strip().replace("\\", "/")
    parts = [part for part in raw.strip("/").split("/") if part and part != "."]
    if not parts or ".." in parts:
        return ""
    return parts[-1]


def _int_or_default(value: Any, default: int) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def build_series_catalog(
    core_cfg: dict[str, Any],
    collector_cfg: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return series_id -> metadata using only Collector Registry enabled rows.

    Core may supply system_status.series_overrides for health parameters of an
    already-registered series; it cannot create, enable, or route a series.
    """
    ops_cfg = core_cfg.get("system_status") if isinstance(core_cfg.get("system_status"), dict) else {}
    series_overrides = ops_cfg.get("series_overrides") or {}
    if not isinstance(series_overrides, dict):
        series_overrides = {}

    coll = collector_cfg if isinstance(collector_cfg, dict) else load_collector_config_required()
    global_schedule = coll.get("schedule") if isinstance(coll.get("schedule"), dict) else {}
    poll_cfg = coll.get("poll") if isinstance(coll.get("poll"), dict) else {}

    default_interval = 120
    try:
        default_interval = max(1, int((core_cfg.get("time") or {}).get("slot_minutes", 2) * 60))
    except (TypeError, ValueError, OverflowError):
        default_interval = 120
    try:
        default_interval = max(1, int(poll_cfg.get("interval_seconds") or default_interval))
    except (TypeError, ValueError, OverflowError):
        pass

    raw_default_lag = ops_cfg.get("expected_lag_seconds")
    if raw_default_lag is None:
        raw_default_lag = global_schedule.get("expected_lag_seconds")
    default_lag = 360.0 if raw_default_lag is None else _nonnegative_float(raw_default_lag, 360.0)

    raw_series = coll.get("series")
    if not isinstance(raw_series, list):
        raise ValueError("Collector Registry series must be an array")

    catalog: dict[str, dict[str, Any]] = {}
    for item in raw_series:
        if not isinstance(item, dict):
            continue
        if not _as_bool(item.get("enabled", True), True):
            continue
        sid = str(item.get("series_id") or "").strip()
        if not sid:
            continue
        # bus_table already validated by Registry load; still require presence
        bus_table = item.get("bus_table")
        if not isinstance(bus_table, str) or not bus_table.strip():
            raise ValueError(f"Registry series {sid!r} has no bus_table")

        override = series_overrides.get(sid) if isinstance(series_overrides.get(sid), dict) else {}
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
        registry_interval = (
            schedule.get("source_interval_seconds")
            or item.get("source_interval_seconds")
            or item.get("interval_seconds")
            or default_interval
        )
        interval = override.get("interval_seconds", registry_interval)
        registry_expected_lag = schedule.get("expected_lag_seconds")
        if registry_expected_lag is None:
            registry_expected_lag = item.get("expected_lag_seconds")
        expected_lag = override.get("expected_lag_seconds", registry_expected_lag)
        if expected_lag is None:
            expected_lag = default_lag
        try:
            interval_number = float(interval)
            interval_i = int(interval_number)
            if not math.isfinite(interval_number) or interval_number != interval_i or interval_i <= 0:
                raise ValueError("interval must be a positive integer")
        except (TypeError, ValueError, OverflowError):
            interval_i = default_interval
        lag_f = _nonnegative_float(expected_lag, default_lag)

        catalog[sid] = {
            "series_id": sid,
            "bus_table": bus_table,
            "interval_seconds": interval_i,
            "source_interval_seconds": interval_i,
            "expected_lag_seconds": lag_f,
            "panel_title": str(item.get("panel_title") or item.get("axis_name") or sid),
            "baseline_folder": _baseline_folder_component(item.get("baseline_folder")),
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

    log.debug("catalog size=%s (Registry only)", len(catalog))
    return catalog
