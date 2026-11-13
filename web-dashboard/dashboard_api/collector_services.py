"""Collector read services and live telemetry outside the HTTP server.

Server-level wrappers preserve public call signatures and test monkeypatch
seams, while the collector dashboard service implementation lives here.
"""
from __future__ import annotations

from typing import Any
from contextlib import closing
import os
import math
import re
import sqlite3
import sys
from pathlib import Path

# Make project-root utilities available even when server.py is launched directly.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from process_utils import is_process_alive


def _int_or_default(value: Any, default: int) -> int:
    """Parse an integer configuration value without accepting booleans or fractions."""
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = int(value)
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(numeric) or numeric != parsed:
        return default
    return parsed

def _iran_tz():
    """Asia/Tehran zone — prefers injected IRAN from server, else ZoneInfo."""
    try:
        return IRAN  # type: ignore[name-defined]
    except NameError:
        try:
            from zoneinfo import ZoneInfo
        except ImportError:  # pragma: no cover
            from backports.zoneinfo import ZoneInfo  # type: ignore
        return ZoneInfo("Asia/Tehran")


_NAMES = frozenset(["read_recent_events","read_recent_points","_collector_status_payload","load_events_settings","load_points_settings","check_store_health","_read_process_heartbeat"])


def _is_excluded_series(series_id: object) -> bool:
    """Exclude the disabled Top-Policy WAF axis from collector status."""
    return "WAF_POLICY" in str(series_id or "").upper()


def invoke(services: dict[str, Any], function_name: str, *args, **kwargs):
    if function_name not in _NAMES:
        raise ValueError(f"Unknown Collector service: {function_name}")
    namespace = globals()
    namespace.update({
        name: value
        for name, value in services.items()
        if not name.startswith("__") and name not in _NAMES
    })
    return namespace[function_name](*args, **kwargs)


def read_recent_events(limit: int) -> dict:
    db_path, table = load_events_settings()
    if not db_path.is_file():
        raise DashboardError(f"Events database not found: {db_path}")

    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(db_uri, uri=True, timeout=3.0)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            quoted_table = '"' + table.replace('"', '""') + '"'
            rows = connection.execute(
                f"""
                SELECT id, level, event_type, series_id, message, created_at_utc
                FROM {quoted_table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read the events database: {exc}") from exc

    events = []
    for row in rows:
        level = str(row["level"] or "info").strip().lower()
        if level in ("error", "critical"):
            status = "Critical"
        elif level in ("warn", "warning"):
            status = "Warning"
        else:
            status = "Info"
        events.append(
            {
                "id": f"EVT-{row['id']}",
                "title": str(row["event_type"] or "event").replace("_", " ").title(),
                "source": str(row["series_id"] or "COLLECTOR"),
                "time": str(row["created_at_utc"] or ""),
                "status": status,
                "description": str(row["message"] or ""),
                "value": level.upper(),
            }
        )
    return {
        "events": events,
        "count": len(events),
        "limit": limit,
        "database": db_path.name,
        "table": table,
        "generated_at_utc": utc_now(),
    }

def read_recent_points(limit: int) -> dict:
    db_path, table = load_points_settings()
    if not db_path.is_file():
        raise DashboardError(f"Points database not found: {db_path}")

    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(db_uri, uri=True, timeout=3.0)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            quoted_table = '"' + table.replace('"', '""') + '"'
            rows = connection.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, processed, created_at_utc
                FROM {quoted_table}
                ORDER BY timestamp_ms DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            stats = connection.execute(
                f"""
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END) AS pending
                FROM {quoted_table}
                """
            ).fetchone()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read the points database: {exc}") from exc

    points = []
    for row in reversed(list(rows)):
        ts_ms = int(row["timestamp_ms"])
        iran = datetime.fromtimestamp(ts_ms / 1000.0, tz=_iran_tz())
        points.append(
            {
                "id": int(row["id"]),
                "series_id": str(row["series_id"]),
                "timestamp_ms": ts_ms,
                "value": float(row["value"]),
                "source": str(row["source"] or ""),
                "processed": bool(row["processed"]),
                "collected_at_utc": str(row["collected_at_utc"] or ""),
                "label_iran": iran.strftime("%H:%M"),
                "datetime_iran": iran.strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    total = int(stats["total"] or 0) if stats else 0
    pending = int(stats["pending"] or 0) if stats else 0
    return {
        "points": points,
        "count": len(points),
        "limit": limit,
        "total": total,
        "pending": pending,
        "processed": total - pending,
        "latest": points[-1] if points else None,
        "database": db_path.name,
        "table": table,
        "generated_at_utc": utc_now(),
    }

def _collector_status_payload() -> dict:
    """Read-only operational telemetry assembled from the collector's actual SQLite writes."""
    config = load_config()
    bus_cfg = config.get("bus") or {}
    relative_bus = str(bus_cfg.get("sqlite_path") or "data/bus/points.sqlite")
    default_table = str(bus_cfg.get("table") or "points")
    events_cfg = config.get("events_store") or {}
    relative_events = str(events_cfg.get("sqlite_path") or "data/events/collector_events.sqlite")
    events_table = str(events_cfg.get("table") or "collector_events")
    if not IDENTIFIER_RE.fullmatch(default_table) or not IDENTIFIER_RE.fullmatch(events_table):
        raise DashboardError("Invalid table name in collector configuration.")
    bus_path = _resolve(relative_bus)
    events_path = _resolve(relative_events)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    poll_cfg = config.get("poll") or {}
    interval_seconds = max(1, _int_or_default(poll_cfg.get("interval_seconds"), 120))

    series_cfg = [item for item in (config.get("series") or []) if isinstance(item, dict)]
    table_groups = {}
    normalized_series = []
    for item in series_cfg:
        series_id = str(item.get("series_id") or "").strip()
        if not series_id or _is_excluded_series(series_id):
            continue
        table_name = str(item.get("bus_table") or default_table)
        if not IDENTIFIER_RE.fullmatch(table_name):
            normalized_series.append({
                "series_id": series_id, "enabled": bool(item.get("enabled")),
                "table": table_name, "status": "unknown",
                "error": "Invalid SQLite table name in series configuration.",
                "timestamp_ms": None, "last_point_iran": None, "age_seconds": None,
                "total": 0, "pending": 0, "processed": 0, "expected_lag_seconds": None,
            })
            continue
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
        global_schedule = config.get("schedule") if isinstance(config.get("schedule"), dict) else {}
        # Freshness health must match collector.schedule.SeriesSchedule:
        # expected source lag + the configured warning/error slack. Retry
        # tolerance and source cadence affect retry timing, not stale severity.
        raw_expected_lag = schedule.get("expected_lag_seconds")
        if raw_expected_lag is None: raw_expected_lag = item.get("expected_lag_seconds")
        if raw_expected_lag is None: raw_expected_lag = global_schedule.get("expected_lag_seconds")
        raw_retry_tolerance = schedule.get("retry_lag_tolerance_seconds")
        if raw_retry_tolerance is None: raw_retry_tolerance = item.get("retry_lag_tolerance_seconds")
        if raw_retry_tolerance is None: raw_retry_tolerance = global_schedule.get("retry_lag_tolerance_seconds", 0)
        raw_stale_slack = schedule.get("stale_slack_seconds")
        if raw_stale_slack is None: raw_stale_slack = item.get("stale_slack_seconds")
        if raw_stale_slack is None: raw_stale_slack = global_schedule.get("stale_slack_seconds", interval_seconds)
        raw_stale_error_slack = schedule.get("stale_error_slack_seconds")
        if raw_stale_error_slack is None: raw_stale_error_slack = item.get("stale_error_slack_seconds")
        if raw_stale_error_slack is None: raw_stale_error_slack = global_schedule.get("stale_error_slack_seconds", 300)
        raw_source_interval = schedule.get("source_interval_seconds")
        if raw_source_interval is None: raw_source_interval = item.get("source_interval_seconds")
        if raw_source_interval is None: raw_source_interval = item.get("interval_seconds")
        source_interval = max(1, _int_or_default(raw_source_interval, interval_seconds))
        expected_source_lag = max(0, _int_or_default(raw_expected_lag, 300))
        retry_tolerance = max(0, _int_or_default(raw_retry_tolerance, 0))
        expected_lag = expected_source_lag
        stale_slack = max(0, _int_or_default(raw_stale_slack, 120))
        stale_error_slack = max(0, _int_or_default(raw_stale_error_slack, 300))
        # Match collector.schedule.SeriesSchedule exactly. Retry tolerance and
        # source cadence affect retries, not the stale warning/error thresholds.
        stale_warn_age = expected_lag + stale_slack
        error_age = expected_lag + stale_error_slack
        entry = {
            "series_id": series_id,
            "enabled": bool(item.get("enabled", True)),
            "endpoint": str(item.get("endpoint") or "main"),
            "table": table_name,
            "status": "disabled" if not item.get("enabled", True) else "never_seen",
            "timestamp_ms": None,
            "last_point_iran": None,
            "last_collected_at_utc": None,
            "age_seconds": None,
            "total": 0,
            "pending": 0,
            "processed": 0,
            "expected_source_lag_seconds": expected_source_lag,
            "expected_lag_seconds": expected_lag,
            "poll_interval_seconds": interval_seconds,
            "source_interval_seconds": source_interval,
            "retry_lag_tolerance_seconds": retry_tolerance,
            "fresh_age_seconds": stale_warn_age,
            "warn_age_seconds": stale_warn_age,
            "stale_age_seconds": error_age,
            "error_age_seconds": error_age,
            "error": None,
        }
        normalized_series.append(entry)
        table_groups.setdefault(table_name, []).append(entry)

    point_store = {
        "exists": bus_path.is_file(), "readable": False, "path": relative_bus,
        "total": 0, "pending": 0, "processed": 0, "error": None,
        "table_errors": [],
    }
    if point_store["exists"]:
        try:
            with closing(sqlite3.connect(bus_path.as_uri() + "?mode=ro", uri=True, timeout=1.5)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only = ON")
                tables = {
                    str(row[0]) for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                stats_schema_ready = {
                    "collector_bus_stats", "collector_bus_stats_state"
                }.issubset(tables)
                for table_name, entries in table_groups.items():
                    if table_name not in tables:
                        for entry in entries:
                            entry["error"] = "Configured points table does not exist."
                            if entry["enabled"]:
                                entry["status"] = "unknown"
                                point_store["table_errors"].append(
                                    f"{entry['series_id']}: configured points table is missing"
                                )
                        continue
                    quoted = '"' + table_name.replace('"', '""') + '"'
                    column_set = {
                        str(column["name"])
                        for column in connection.execute(f"PRAGMA table_info({quoted})").fetchall()
                    }
                    try:
                        initialized = None
                        if stats_schema_ready:
                            initialized = connection.execute(
                                "SELECT 1 FROM collector_bus_stats_state WHERE table_name = ?",
                                (table_name,),
                            ).fetchone()

                        if initialized is not None:
                            # Exact totals/pending are maintained transactionally by
                            # PointBus triggers; reading them is independent of history size.
                            stats_rows = connection.execute(
                                f"""
                                SELECT s.series_id, s.total, s.pending,
                                       COALESCE(latest.source_timestamp_ms, latest.timestamp_ms) AS timestamp_ms,
                                       latest.collected_at_utc
                                FROM collector_bus_stats AS s
                                LEFT JOIN {quoted} AS latest
                                  ON latest.id = (
                                      SELECT candidate.id
                                      FROM {quoted} AS candidate
                                      WHERE candidate.series_id = s.series_id
                                      ORDER BY COALESCE(
                                          candidate.source_timestamp_ms,
                                          candidate.timestamp_ms
                                      ) DESC
                                      LIMIT 1
                                  )
                                WHERE s.table_name = ?
                                """,
                                (table_name,),
                            ).fetchall()
                            point_store["total"] += sum(int(row["total"] or 0) for row in stats_rows)
                            point_store["pending"] += sum(int(row["pending"] or 0) for row in stats_rows)
                            by_series = {
                                str(row["series_id"]): {
                                    "total": int(row["total"] or 0),
                                    "pending": int(row["pending"] or 0),
                                    "timestamp_ms": row["timestamp_ms"],
                                    "collected_at_utc": row["collected_at_utc"],
                                }
                                for row in stats_rows
                            }
                        else:
                            # Compatibility path for databases not yet initialized by
                            # the current PointBus schema. It is used only until startup
                            # creates and seeds the transactional counters.
                            source_ts_expr = "COALESCE(source_timestamp_ms, timestamp_ms)" if "source_timestamp_ms" in column_set else "timestamp_ms"
                            aggregate_rows = connection.execute(
                                f"SELECT series_id, COUNT(*) AS total, "
                                f"SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END) AS pending, "
                                f"MAX({source_ts_expr}) AS timestamp_ms, MAX(collected_at_utc) AS collected_at_utc "
                                f"FROM {quoted} GROUP BY series_id"
                            ).fetchall()
                            point_store["total"] += sum(int(row["total"] or 0) for row in aggregate_rows)
                            point_store["pending"] += sum(int(row["pending"] or 0) for row in aggregate_rows)
                            by_series = {str(row["series_id"]): row for row in aggregate_rows}

                        for entry in entries:
                            row = by_series.get(entry["series_id"])
                            if row is None:
                                continue
                            entry["total"] = int(row["total"] or 0)
                            entry["pending"] = int(row["pending"] or 0)
                            entry["processed"] = entry["total"] - entry["pending"]
                            entry["timestamp_ms"] = int(row["timestamp_ms"]) if row["timestamp_ms"] is not None else None
                            entry["last_collected_at_utc"] = row["collected_at_utc"]
                            if entry["timestamp_ms"] is not None:
                                local = datetime.fromtimestamp(entry["timestamp_ms"] / 1000, tz=_iran_tz())
                                entry["last_point_iran"] = local.strftime("%Y-%m-%d %H:%M:%S")
                                entry["age_seconds"] = round((now_ms - entry["timestamp_ms"]) / 1000, 1)
                                if not entry["enabled"]:
                                    entry["status"] = "disabled"
                                elif entry["age_seconds"] < 0:
                                    entry["status"] = "future"
                                elif entry["age_seconds"] >= entry["error_age_seconds"]:
                                    entry["status"] = "error"
                                elif entry["age_seconds"] >= entry["warn_age_seconds"]:
                                    entry["status"] = "delayed"
                                else:
                                    entry["status"] = "fresh"
                    except sqlite3.Error as exc:
                        for entry in entries:
                            entry["error"] = "Cannot query points table: " + str(exc)
                            if entry["enabled"]:
                                entry["status"] = "unknown"
                                point_store["table_errors"].append(
                                    f"{entry['series_id']}: points table query failed ({exc})"
                                )
                point_store["readable"] = not bool(point_store["table_errors"])
                if point_store["table_errors"]:
                    point_store["error"] = "; ".join(point_store["table_errors"][:8])
                point_store["processed"] = max(
                    0, point_store["total"] - point_store["pending"]
                )
        except (sqlite3.Error, OSError) as exc:
            point_store["readable"] = False
            point_store["error"] = str(exc)

    event_store = {
        "exists": events_path.is_file(), "readable": False, "path": relative_events,
        "recent": [], "error_count_15m": 0, "warning_count_15m": 0,
        "latest_event_utc": None, "error": None,
    }
    if event_store["exists"]:
        try:
            with closing(sqlite3.connect(events_path.as_uri() + "?mode=ro", uri=True, timeout=1.5)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only = ON")
                rows = connection.execute(
                    f'SELECT id, level, event_type, series_id, message, created_at_utc FROM "{events_table}" ORDER BY id DESC LIMIT 40'
                ).fetchall()
                event_store["readable"] = True
                event_store["recent"] = [
                    {
                        "id": int(row["id"]),
                        "level": str(row["level"] or "info").lower(),
                        "event_type": str(row["event_type"] or "event"),
                        "series_id": str(row["series_id"] or ""),
                        "message": str(row["message"] or ""),
                        "created_at_utc": str(row["created_at_utc"] or ""),
                    }
                    for row in rows
                ]
                if rows:
                    event_store["latest_event_utc"] = str(rows[0]["created_at_utc"] or "")
                cutoff = (datetime.now(timezone.utc) - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
                severity_counts = connection.execute(
                    f"""
                    SELECT
                        SUM(CASE WHEN lower(level) IN ('error', 'critical') THEN 1 ELSE 0 END) AS errors,
                        SUM(CASE WHEN lower(level) IN ('warn', 'warning') THEN 1 ELSE 0 END) AS warnings
                    FROM \"{events_table}\"
                    WHERE created_at_utc >= ?
                      AND lower(level) IN ('error', 'critical', 'warn', 'warning')
                    """,
                    (cutoff,),
                ).fetchone()
                event_store["error_count_15m"] = int(severity_counts["errors"] or 0)
                event_store["warning_count_15m"] = int(severity_counts["warnings"] or 0)
        except (sqlite3.Error, OSError) as exc:
            event_store["readable"] = False
            event_store["error"] = str(exc)

    process_heartbeat = _read_process_heartbeat(config, interval_seconds)

    # A Series that has never produced a point must still escalate. Its
    # availability clock starts with the current collector process; elapsed
    # time alone is insufficient, so both elapsed seconds and completed
    # collector cycles must have crossed their configured thresholds.
    started_stamp = str(process_heartbeat.get("started_at_utc") or "").strip()
    if started_stamp:
        try:
            normalized_started = started_stamp[:-1] + "+00:00" if started_stamp.endswith("Z") else started_stamp
            started_at = datetime.fromisoformat(normalized_started)
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
            elapsed_since_start = max(0.0, (datetime.now(timezone.utc) - started_at.astimezone(timezone.utc)).total_seconds())
            completed_cycles = max(0, _int_or_default(process_heartbeat.get("cycle_count"), 0))
            cycle_elapsed = completed_cycles * interval_seconds
            never_seen_age = round(min(elapsed_since_start, cycle_elapsed), 1)
            for entry in normalized_series:
                if not entry.get("enabled") or entry.get("status") != "never_seen":
                    continue
                entry["age_seconds"] = never_seen_age
                entry["cycles_without_data"] = completed_cycles
                entry["freshness_reference"] = "collector_started_at"
                if never_seen_age >= float(entry.get("error_age_seconds") or 0):
                    entry["status"] = "error"
                    entry["error"] = "No source data has been received since the collector started; critical freshness threshold reached."
                elif never_seen_age >= float(entry.get("warn_age_seconds") or 0):
                    entry["status"] = "delayed"
                    entry["error"] = "No source data has been received since the collector started; warning freshness threshold reached."
        except (TypeError, ValueError, OverflowError):
            # Invalid process-start metadata must not break read-only telemetry.
            pass

    enabled = [item for item in normalized_series if item["enabled"]]
    fresh_count = sum(1 for item in enabled if item["status"] == "fresh")
    delayed_count = sum(1 for item in enabled if item["status"] == "delayed")
    stale_count = sum(1 for item in enabled if item["status"] == "error")
    error_count = sum(1 for item in enabled if item["status"] == "error")
    future_count = sum(1 for item in enabled if item["status"] == "future")
    never_count = sum(1 for item in enabled if item["status"] == "never_seen")
    heartbeat_status = str(process_heartbeat.get("status") or "unknown")
    if not point_store["readable"] or not event_store["readable"]:
        overall = "unknown"
    elif heartbeat_status in {"missing", "invalid", "unknown"}:
        overall = "unknown"
    elif heartbeat_status == "starting":
        overall = "starting"
    elif heartbeat_status in {"degraded", "stopped", "stale"}:
        overall = "degraded"
    elif stale_count or future_count or never_count:
        overall = "degraded"
    elif delayed_count:
        overall = "delayed"
    else:
        overall = "active" if enabled and heartbeat_status == "running" else "unknown"

    latest_timestamps = [item["timestamp_ms"] for item in enabled if item.get("timestamp_ms") is not None]
    latest_ms = max(latest_timestamps) if latest_timestamps else None
    latest_point_iran = datetime.fromtimestamp(latest_ms / 1000, tz=_iran_tz()).strftime("%Y-%m-%d %H:%M:%S") if latest_ms else None
    result = {
        "generated_at_utc": utc_now(),
        "poll_seconds": 3,
        "overall_state": overall,
        "state_explanation": (
            "A fresh process heartbeat confirms the collector loop is running; per-series source freshness is assessed independently."
            if process_heartbeat.get("status") == "running" else
            "The collector process reported repeated cycle failures; inspect last_error and the event stream."
            if process_heartbeat.get("status") == "degraded" else
            "The collector is starting and has not entered its first collection cycle yet."
            if process_heartbeat.get("status") == "starting" else
            "The collector loop has stopped and its last state was recorded."
            if process_heartbeat.get("status") == "stopped" else
            "The last process heartbeat is stale. The collector may have stopped or become unresponsive."
            if process_heartbeat.get("status") == "stale" else
            "Process-level status is unavailable because no valid heartbeat has been published. Data-store freshness is still reported separately."
        ),
        "process_heartbeat": process_heartbeat,
        "poll_interval_seconds": interval_seconds,
        "summary": {
            "enabled_series": len(enabled),
            "fresh_series": fresh_count,
            "delayed_series": delayed_count,
            "stale_series": stale_count,
            "error_series": error_count,
            "future_timestamp_series": future_count,
            "never_seen_series": never_count,
            "disabled_series": sum(1 for item in normalized_series if not item["enabled"]),
            "points_total": point_store["total"],
            "points_pending": point_store["pending"],
            "points_processed": point_store["processed"],
            "latest_point_timestamp_ms": latest_ms,
            "latest_point_iran": latest_point_iran,
            "latest_point_age_seconds": round((now_ms - latest_ms) / 1000, 1) if latest_ms else None,
            "events_errors_15m": event_store["error_count_15m"],
            "events_warnings_15m": event_store.get("warning_count_15m", 0),
            "events_issues_15m": event_store["error_count_15m"] + event_store.get("warning_count_15m", 0),
        },
        "stores": {"points": point_store, "events": event_store},
        "series": sorted(
            normalized_series,
            key=lambda item: (
                {"error": 0, "never_seen": 1, "delayed": 2, "unknown": 3, "fresh": 4, "disabled": 5}.get(item["status"], 6),
                -(item.get("age_seconds") or 0),
                item["series_id"].casefold(),
            ),
        ),
        "recent_events": event_store["recent"][:20],
    }
    return result

def load_events_settings() -> tuple[Path, str]:
    config = load_config()
    store = config.get("events_store") or {}
    relative_path = store.get(
        "sqlite_path",
        "data/events/collector_events.sqlite",
    )
    table = str(store.get("table") or "collector_events")
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise DashboardError("Invalid events_store.sqlite_path in config.")
    if not IDENTIFIER_RE.fullmatch(table):
        raise DashboardError("Invalid SQLite table name in collector config.")
    return _resolve(relative_path), table

def load_points_settings() -> tuple[Path, str]:
    """Optional bus DB — chart data. Failures must not break /api/events."""
    config = load_config()
    bus = config.get("bus") or {}
    relative_path = bus.get("sqlite_path", "data/bus/points.sqlite")
    table = str(bus.get("table") or "points")
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise DashboardError("Invalid bus.sqlite_path in config.")
    if not IDENTIFIER_RE.fullmatch(table):
        raise DashboardError("Invalid points table name in collector config.")
    return _resolve(relative_path), table

def check_store_health(db_path: Path, table: str) -> dict:
    """Check one configured SQLite store without modifying it."""
    result = {
        "exists": db_path.is_file(),
        "readable": False,
        "database": db_path.name,
        "table": table,
        "error": None,
    }
    if not result["exists"]:
        result["error"] = "Database file not found."
        return result

    db_uri = db_path.as_uri() + "?mode=ro"
    quoted_table = '"' + table.replace('"', '""') + '"'
    try:
        with closing(sqlite3.connect(db_uri, uri=True, timeout=1.5)) as connection:
            connection.execute("PRAGMA query_only = ON")
            connection.execute(f"SELECT 1 FROM {quoted_table} LIMIT 1").fetchone()
        result["readable"] = True
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    return result

def check_bus_store_health(db_path: Path, tables: list[str]) -> dict:
    """Check all Registry Bus tables through one read-only SQLite connection."""
    result = {
        "exists": db_path.is_file(),
        "readable": False,
        "database": db_path.name,
        "table": tables[0] if tables else None,
        "tables_checked": [],
        "error": None,
    }
    if not result["exists"]:
        result["error"] = "Database file not found."
        return result
    if not tables:
        result["error"] = "No enabled Bus tables are configured."
        return result

    db_uri = db_path.as_uri() + "?mode=ro"
    checked: list[dict[str, Any]] = []
    try:
        with closing(sqlite3.connect(db_uri, uri=True, timeout=3.0)) as connection:
            connection.execute("PRAGMA query_only = ON")
            existing = {
                str(row[0]) for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            for table in dict.fromkeys(str(value) for value in tables):
                item = {"table": table, "readable": False, "error": None}
                if not IDENTIFIER_RE.fullmatch(table):
                    item["error"] = "Invalid SQLite table name."
                elif table not in existing:
                    item["error"] = "Configured Bus table does not exist."
                else:
                    quoted = '"' + table.replace('"', '""') + '"'
                    try:
                        connection.execute(
                            f"SELECT 1 FROM {quoted} LIMIT 1"
                        ).fetchone()
                        item["readable"] = True
                    except sqlite3.Error as exc:
                        item["error"] = str(exc)
                checked.append(item)
    except (sqlite3.Error, OSError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["tables_checked"] = checked
        return result

    failed = [item for item in checked if not item["readable"]]
    result["tables_checked"] = checked
    result["readable"] = bool(checked) and not failed
    if failed:
        result["error"] = "; ".join(
            f"{item['table']}: {item['error'] or 'unreadable'}"
            for item in failed
        )
    return result


def _read_process_heartbeat(config: dict, interval_seconds: int) -> dict:
    """Read process heartbeat without claiming liveness from traffic freshness alone."""
    runtime = config.get("runtime") or {}
    raw_path = runtime.get("heartbeat_path") or "data/runtime/collector_heartbeat.json"
    if not isinstance(raw_path, str) or not raw_path.strip():
        raw_path = "data/runtime/collector_heartbeat.json"
    path = _resolve(raw_path)
    display_path = raw_path
    interval = max(1, _int_or_default(runtime.get("heartbeat_interval_seconds"), 10))
    try:
        configured_stale = float(runtime.get("heartbeat_stale_after_seconds") or 35)
        if not (configured_stale > 0):
            configured_stale = 35
    except (TypeError, ValueError):
        configured_stale = 35
    stale_after = max(configured_stale, interval * 2.5)

    if not path.is_file():
        return {
            "available": False, "status": "missing", "path": display_path,
            "age_seconds": None, "pid": None, "hostname": None,
            "phase": None, "cycle_count": 0, "consecutive_failures": 0,
            "last_heartbeat_utc": None, "started_at_utc": None,
            "last_cycle_started_utc": None, "last_cycle_finished_utc": None,
            "last_cycle_result": None, "last_error": None,
            "heartbeat_interval_seconds": interval, "stale_after_seconds": stale_after,
            "error": "No heartbeat file exists yet. Start the collector loop to enable process-level live status.",
        }
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict):
            raise ValueError("heartbeat JSON must be an object")
        stamp = str(payload.get("last_heartbeat_utc") or "").strip()
        if not stamp:
            raise ValueError("last_heartbeat_utc is missing")
        normalized = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        age_raw = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
        age_seconds = round(age_raw, 1)
        recorded_status = str(payload.get("status") or "unknown").strip().lower()
        if recorded_status not in {"starting", "running", "degraded", "stopped"}:
            recorded_status = "unknown"
        pid = _int_or_default(payload.get("pid"), 0) or None
        process_alive = None
        if pid is not None:
            try:
                process_alive = is_process_alive(
                    pid,
                    expected_started_at=payload.get("started_at_utc"),
                )
            except Exception:
                # Process telemetry is observational and must never break the
                # dashboard health endpoint or mark a live collector as stopped.
                process_alive = None

        status = recorded_status
        if age_raw < -5 or (pid is None and recorded_status in {"starting", "running", "degraded"}):
            status = "invalid"
        elif process_alive is False and recorded_status in {"starting", "running", "degraded"}:
            status = "stopped"
        elif recorded_status in {"starting", "running", "degraded"} and age_seconds > stale_after:
            status = "stale"
        return {
            "available": True,
            "status": status,
            "recorded_status": recorded_status,
            "path": display_path,
            "age_seconds": age_seconds,
            "pid": pid,
            "process_alive": process_alive,
            "hostname": str(payload.get("hostname") or "") or None,
            "phase": str(payload.get("phase") or "unknown"),
            "cycle_count": max(0, _int_or_default(payload.get("cycle_count"), 0)),
            "enabled_series_count": max(0, _int_or_default(payload.get("enabled_series_count"), 0)),
            "schedule_interval_seconds": max(1, _int_or_default(payload.get("schedule_interval_seconds"), interval_seconds)),
            "consecutive_failures": max(0, _int_or_default(payload.get("consecutive_failures"), 0)),
            "last_heartbeat_utc": stamp,
            "started_at_utc": payload.get("started_at_utc"),
            "stopped_at_utc": payload.get("stopped_at_utc"),
            "last_cycle_started_utc": payload.get("last_cycle_started_utc"),
            "last_cycle_finished_utc": payload.get("last_cycle_finished_utc"),
            "last_cycle_result": payload.get("last_cycle_result"),
            "last_cycle_counts": payload.get("last_cycle_counts") if isinstance(payload.get("last_cycle_counts"), dict) else None,
            "last_error": str(payload.get("last_error") or "") or None,
            "heartbeat_interval_seconds": interval,
            "stale_after_seconds": stale_after,
            "error": None,
        }
    except (OSError, json.JSONDecodeError, TypeError, ValueError, OverflowError) as exc:
        return {
            "available": False, "status": "invalid", "path": display_path,
            "age_seconds": None, "pid": None, "hostname": None,
            "phase": None, "cycle_count": 0, "consecutive_failures": 0,
            "last_heartbeat_utc": None, "started_at_utc": None,
            "last_cycle_started_utc": None, "last_cycle_finished_utc": None,
            "last_cycle_result": None, "last_error": None,
            "heartbeat_interval_seconds": interval, "stale_after_seconds": stale_after,
            "error": f"Cannot read collector heartbeat: {exc}",
        }
