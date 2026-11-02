"""Shad/Rubika dashboard data service, separated from HTTP server bootstrap.

The server service namespace is injected at call time. Existing tests and
integrations can continue to patch Collector/config/history helpers on the
server module while this domain implementation remains outside server.py.
"""
from __future__ import annotations

from typing import Any

# Canonical series for the dedicated Shad/Rubika traffic page.
# Kept local so this module works even if server inject omits the name.
SHAD_RUBIKA_SERIES_ID = "SHAD_RUBIKA_TRAFFIC"


def read_shad_rubika_dashboard(services: dict[str, Any], *, limit: int = 120) -> dict:
    namespace = globals()
    namespace.update({
        name: value
        for name, value in services.items()
        if not name.startswith("__") and name != "read_shad_rubika_dashboard"
    })
    return _read_shad_rubika_dashboard_impl(limit=limit)


def _live_detection(value, reference, core_config):
    """D1.2: Live page must NOT compute anomaly — Evaluation Store is source of truth."""
    return {
        "label": "EVAL_ONLY",
        "severity": "none",
        "alert": False,
        "agree": 0,
        "methods": [],
        "note": "anomaly_computation_removed_use_evaluations_api",
    }



def _resolve_shad_points_table(collector_cfg: dict) -> tuple[str, str]:
    """Prefer the bus_table declared on SHAD_RUBIKA_TRAFFIC series."""
    points_path, default_table = load_points_settings()
    table = default_table
    for item in (collector_cfg.get("series") or []):
        if not isinstance(item, dict):
            continue
        if str(item.get("series_id") or "").strip() == SHAD_RUBIKA_SERIES_ID:
            candidate = str(item.get("bus_table") or "").strip()
            if candidate and IDENTIFIER_RE.fullmatch(candidate):
                table = candidate
            break
    return str(points_path), table


def _fetch_shad_point_rows(connection: sqlite3.Connection, table: str, limit: int):
    """Load SHAD traffic points with resilient series matching."""
    quoted_table = '"' + table.replace('"', '""') + '"'
    limit = max(1, min(int(limit), MAX_POINTS))
    # 1) Exact series_id
    rows = connection.execute(
        "SELECT id, series_id, timestamp_ms, value, source, collected_at_utc, processed "
        "FROM " + quoted_table + " WHERE series_id = ? "
        "ORDER BY timestamp_ms DESC LIMIT ?",
        (SHAD_RUBIKA_SERIES_ID, limit),
    ).fetchall()
    if rows:
        return rows, "exact:" + SHAD_RUBIKA_SERIES_ID
    # 2) Case-insensitive / partial traffic id
    rows = connection.execute(
        "SELECT id, series_id, timestamp_ms, value, source, collected_at_utc, processed "
        "FROM " + quoted_table + " WHERE upper(series_id) LIKE ? "
        "ORDER BY timestamp_ms DESC LIMIT ?",
        ("%SHAD%TRAFFIC%", limit),
    ).fetchall()
    if rows:
        return rows, "like:SHAD%TRAFFIC"
    # 3) Last resort: newest rows in this table (single-series deployments)
    rows = connection.execute(
        "SELECT id, series_id, timestamp_ms, value, source, collected_at_utc, processed "
        "FROM " + quoted_table + " ORDER BY timestamp_ms DESC LIMIT ?",
        (limit,),
    ).fetchall()
    if rows:
        return rows, "table_latest"
    return [], "none"


def _read_shad_rubika_dashboard_impl(limit: int = 120) -> dict:
    """Return read-only SHAD/RUBIKA live points, matching baselines and explainable decisions."""
    collector_cfg = load_config()
    points_path_str, table = _resolve_shad_points_table(collector_cfg)
    points_path = Path(points_path_str)
    if not points_path.is_file():
        raise DashboardError("Points database not found: " + str(points_path))
    db_uri = points_path.as_uri() + "?mode=ro"
    match_mode = "none"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            rows, match_mode = _fetch_shad_point_rows(connection, table, limit)
    except sqlite3.Error as exc:
        raise DashboardError("Cannot read SHAD/RUBIKA points: " + str(exc)) from exc

    baseline_lookup, baseline_meta = _load_baseline_csv()
    core_config = load_core_config()
    configured_series = next(
        (item for item in (collector_cfg.get("series") or [])
         if str(item.get("series_id") or "") == SHAD_RUBIKA_SERIES_ID),
        {},
    )
    schedule_cfg = configured_series.get("schedule") or {}
    freshness_threshold_seconds = (
        _int_or_default(schedule_cfg.get("expected_lag_seconds"), 300)
        + _int_or_default(schedule_cfg.get("retry_lag_tolerance_seconds"), 60)
    )
    baseline_root = PROJECT_ROOT / "config" / "baseline.json"
    min_samples = 7
    try:
        if baseline_root.is_file():
            with baseline_root.open("r", encoding="utf-8") as file:
                baseline_settings = json.load(file)
            min_samples = max(1, _int_or_default(baseline_settings.get("min_samples_ready"), 7))
    except (OSError, json.JSONDecodeError, AttributeError):
        min_samples = 7

    prepared = []
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    for row in reversed(list(rows)):
        ts_ms = int(row["timestamp_ms"])
        iran = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
        # Python Monday=0; the project's baseline weekday index is Saturday=0.
        weekday_index = (iran.weekday() + 2) % 7
        slot_index = (iran.hour * 60 + iran.minute) // 2
        value = _number_or_none(row["value"])
        value = value if value is not None else 0.0
        reference = baseline_lookup.get((SHAD_RUBIKA_SERIES_ID, weekday_index, slot_index))
        if reference is None:
            # Some baseline CSV exporters omit series_id for the single-series file.
            reference = baseline_lookup.get(("", weekday_index, slot_index))
        ready = bool(reference) and str(reference.get("status") or "READY").upper() == "READY" and int(reference.get("count") or 0) >= min_samples
        if not ready:
            decision = {
                "alert": False,
                "label": "NO_BASELINE",
                "severity": "none",
                "direction": "",
                "agree": 0,
                "min_methods_agree": 2,
                "detectors": {},
                "reasons": [
                    "No READY baseline row for Saturday-based weekday index "
                    + str(weekday_index) + ", 2-minute slot " + str(slot_index) + "."
                ],
                "deviation_pct": None,
                "robust_z": None,
                "robust_z_display": "—",
                "baseline_median": None,
                "delta_from_median": None,
            }
        else:
            decision = _live_detection(value, reference, core_config)
        age_seconds = max(0.0, (now_ms - ts_ms) / 1000.0)
        prepared.append({
            "id": int(row["id"]),
            "series_id": str(row["series_id"] or SHAD_RUBIKA_SERIES_ID),
            "timestamp_ms": ts_ms,
            "value": int(round(value)),
            "source": str(row["source"] or ""),
            "processed": bool(row["processed"]),
            "collected_at_utc": str(row["collected_at_utc"] or ""),
            "datetime_iran": iran.strftime("%Y-%m-%d %H:%M:%S"),
            "label_iran": iran.strftime("%H:%M"),
            "weekday_index": weekday_index,
            "slot_index": slot_index,
            "age_seconds": round(age_seconds, 1),
            "baseline_ready": ready,
            "baseline": reference,
            "detection": decision,
        })

    for index, point in enumerate(prepared):
        low = max(0, index - 3)
        high = min(len(prepared), index + 4)
        point["neighbor_alarm_count"] = sum(
            1 for neighbor in prepared[low:high]
            if neighbor is not point and neighbor["detection"]["alert"]
        )

    recent_alarms = []  # D1.2: no estimated alerts on live page
    current = prepared[-1] if prepared else None
    try:
        core_alert_data = read_core_alerts(100, open_only=True)
        stored_alerts = [
            alert for alert in core_alert_data.get("alerts", [])
            if alert.get("series_id") == SHAD_RUBIKA_SERIES_ID
        ]
        core_alerts_available = bool(core_alert_data.get("exists"))
        core_alert_error = None
    except DashboardError as exc:
        stored_alerts = []
        core_alerts_available = False
        core_alert_error = str(exc)

    try:
        all_events = read_recent_events(100)
        operational_events = [
            event for event in all_events.get("events", [])
            if str(event.get("source") or "").upper() == SHAD_RUBIKA_SERIES_ID
            or (
                "SHAD" in (str(event.get("title") or "") + " " + str(event.get("description") or "")).upper()
                and "RUBIKA" in (str(event.get("title") or "") + " " + str(event.get("description") or "")).upper()
            )
        ][:50]
        collector_events_available = True
        collector_events_error = None
    except DashboardError as exc:
        operational_events = []
        collector_events_available = False
        collector_events_error = str(exc)

    alarm_count = 0
    critical_count = sum(
        1 for point in prepared
        if point["detection"]["alert"] and point["detection"]["severity"] == "critical"
    )
    warning_count = alarm_count - critical_count
    return {
        "generated_at_utc": utc_now(),
        "series_id": SHAD_RUBIKA_SERIES_ID,
        "poll_seconds": 5,
        "freshness_threshold_seconds": freshness_threshold_seconds,
        "points": prepared,
        "source": {
            "database": points_path.name,
            "table": table,
            "series_id": SHAD_RUBIKA_SERIES_ID,
            "match_mode": match_mode,
            "rows_raw": len(rows),
            "rows_prepared": len(prepared),
            "status": "ready" if prepared else "empty",
        },
        "latest": current,
        "recent_alarms": recent_alarms[:50],
        "persisted_core_alerts": stored_alerts,
        "core_alerts_available": core_alerts_available,
        "collector_events": operational_events,
        "collector_events_available": collector_events_available,
        "collector_events_error": collector_events_error,
        "core_alert_error": core_alert_error,
        "baseline": baseline_meta | {"min_samples_ready": min_samples},
        "historical_comparison": _historical_weekday_comparison(prepared),
        "thresholds": {
            "high_pct": float((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("detectors") or {}).get("l1_pct", {}).get("high_pct", 15.0)),
            "low_pct": float((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("detectors") or {}).get("l1_pct", {}).get("low_pct", -20.0)),
            "robust_z": float((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("detectors") or {}).get("l2_robust_z", {}).get("z_threshold", 2.5)),
            "min_methods_agree": _int_or_default(((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("alert_policy") or {}).get("min_methods_agree")), 2),
        },
        "summary": {
            "points": len(prepared),
            "alarms": alarm_count,
            "critical": critical_count,
            "warning": warning_count,
            "latest_alert": bool(current and current["detection"]["alert"]),
            "latest_status": current["detection"]["label"] if current else "NO_DATA",
            "latest_age_seconds": current["age_seconds"] if current else None,
        },
    }


# ---------------------------------------------------------------------------
# Historical weekday comparison + collector operations telemetry.
# These dashboard endpoints are read-only. Collector process liveness is not
# claimed unless a future collector heartbeat is explicitly implemented.
# ---------------------------------------------------------------------------
HISTORICAL_PARQUET_NAME = "shad_rubika_traffic_historical.parquet"
HISTORICAL_CSV_NAME = "shad_rubika_traffic_historical.csv"
_HISTORICAL_CACHE = {
    "path": None, "mtime_ns": None, "size": None, "records": [],
    "rows": 0, "min_timestamp_ms": None, "max_timestamp_ms": None, "error": None,
}
