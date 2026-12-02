"""
Collector runner — bounded parallel collection, meaningful events, resilient loop.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import random
import re
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from collector.bus import PointBus
from collector.config_loader import (
    load_collector_config,
    resolve_bus_path,
    resolve_endpoint,
    resolve_events_path,
    resolve_events_table,
    resolve_query_file_path,
    event_policy,
)
from collector.events import EventStore
from collector.progress import ParallelCollectionProgress
from collector.resilience import get_endpoint_circuit
from collector.extract import (
    DataSourceQueryError,
    EmptyResultError,
    ExtractError,
    FieldMappingError,
    extract_points,
)
from collector.grafana_client import GrafanaClient, GrafanaClientError
from collector.schema import TrafficPoint
from collector.time_normalize import check_grid_timestamp_ms
from collector import ui
from collector.time_display import fmt_iran, ms_to_utc, now_pair
from process_utils import is_process_alive
from collector.schedule import SeriesSchedule, seconds_until_next_collect, next_collect_at, describe_next_collect, iran_now
from collector.raw_archive import run_if_due as run_raw_archive_if_due
from src.utils import ROOT_DIR, setup_logger

logger = setup_logger("collector")

# in-process streak counters (reset on process restart — OK for operational signal)
_duplicate_streak: dict[str, int] = {}
_last_value_conflict_signature = {}
_last_status_by_series: dict[tuple[str, str], str] = {}

HEARTBEAT_SCHEMA_VERSION = 1


def _heartbeat_file_path(cfg: dict[str, Any]) -> Path:
    runtime = cfg.get("runtime") or {}
    configured = runtime.get("heartbeat_path") or "data/runtime/collector_heartbeat.json"
    path = Path(str(configured)).expanduser()
    return path if path.is_absolute() else (ROOT_DIR / path).resolve()


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _update_heartbeat_state(
    state: dict[str, Any],
    lock: threading.Lock,
    **changes: Any,
) -> None:
    with lock:
        state.update(changes)


def _publish_heartbeat(
    cfg: dict[str, Any],
    state: dict[str, Any],
    lock: threading.Lock,
) -> None:
    """Atomically publish real process/cycle state; telemetry failure never stops collection."""
    path = _heartbeat_file_path(cfg)
    with lock:
        payload = dict(state)
    payload["schema_version"] = HEARTBEAT_SCHEMA_VERSION
    payload["last_heartbeat_utc"] = _utc_stamp()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass


def _heartbeat_worker(
    stop_event: threading.Event,
    interval_seconds: float,
    cfg: dict[str, Any],
    state: dict[str, Any],
    lock: threading.Lock,
) -> None:
    """Refresh heartbeat while the loop is waiting between collection cycles."""
    while not stop_event.wait(max(1.0, interval_seconds)):
        try:
            _publish_heartbeat(cfg, state, lock)
        except Exception:
            # A status file must never crash or interrupt the data collector.
            logger.exception("Could not publish collector process heartbeat")





def _series_priority(series: dict[str, Any]) -> int:
    """Lower number = collect earlier. Explicit series.priority wins; else infer."""
    raw = series.get("priority")
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    # Intake ordering is configuration-driven. Missing priority receives
    # one neutral fallback; series names must not encode runtime policy.
    return 40


def _enabled_series(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Return enabled series sorted by intake priority (stable for equal priority)."""
    configured = cfg.get("series")
    if not isinstance(configured, list):
        return []
    enabled = [item for item in configured if isinstance(item, dict) and item.get("enabled")]
    intake = cfg.get("intake") or {}
    if intake.get("prefer_priority_order", True) is False:
        return enabled
    decorated = list(enumerate(enabled))
    decorated.sort(key=lambda pair: (_series_priority(pair[1]), pair[0]))
    return [item for _idx, item in decorated]


def _cycle_budget_seconds(cfg: dict[str, Any]) -> float:
    intake = cfg.get("intake") or {}
    try:
        return max(30.0, float(intake.get("cycle_budget_seconds") or 95))
    except (TypeError, ValueError):
        return 95.0


def _series_bus(cfg: dict[str, Any], series: dict[str, Any]) -> PointBus:
    """Resolve the exact table declared by this series in the Registry."""
    table = series.get("bus_table")
    if not isinstance(table, str) or not table.strip():
        raise ValueError(f"series {series.get('series_id')!r} has no Registry bus_table")
    base = _bus(cfg)
    if table == base.table:
        return base
    return base.for_table(table)


def _bus(cfg: dict[str, Any]) -> PointBus:
    """Open the shared SQLite file using a table declared in series[]."""
    series = next(
        (
            item for item in (cfg.get("series") or [])
            if isinstance(item, dict) and item.get("enabled") is True
        ),
        None,
    )
    table = series.get("bus_table") if isinstance(series, dict) else None
    if not isinstance(table, str) or not table.strip():
        raise ValueError("Collector Registry has no enabled series with an explicit bus_table")
    return PointBus(resolve_bus_path(cfg), table=table)


def _ensure_registry_bus_tables(cfg: dict[str, Any]) -> PointBus:
    """Prepare every enabled Registry table before Core or collection can depend on it."""
    series = _enabled_series(cfg)
    if not series:
        raise ValueError("Collector Registry has no enabled series to initialize")
    tables: list[str] = []
    seen: set[str] = set()
    for item in series:
        sid = str(item.get("series_id") or "").strip()
        table = item.get("bus_table")
        if not isinstance(table, str) or not table.strip():
            raise ValueError(f"series {sid!r} has no Registry bus_table")
        safe_table = PointBus._safe_table(table)
        folded = safe_table.casefold()
        if folded in seen:
            raise ValueError(f"Duplicate Collector Bus table in enabled Registry: {safe_table}")
        seen.add(folded)
        tables.append(safe_table)
    bus = _bus(cfg)
    bus.ensure_tables(tables)
    logger.info(
        "Collector Bus Registry schema ready db=%s tables=%d",
        bus.db_path.resolve(), len(tables),
    )
    return bus


def _events(cfg: dict[str, Any]) -> EventStore:
    return EventStore(
        resolve_events_path(cfg),
        table=resolve_events_table(cfg),
    )


def _policy(cfg: dict[str, Any]) -> dict[str, Any]:
    return event_policy(cfg)


def _safe_emit(
    events: EventStore,
    level: str,
    event_type: str,
    message: str,
    series_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """An event-store outage must not turn a valid collection into a lost point."""
    safe_message = str(message)
    if len(safe_message) > 500:
        safe_message = safe_message[:499] + "…"
    try:
        events.emit(
            level,
            event_type,
            safe_message,
            series_id=series_id,
            detail=detail,
        )
    except Exception:
        logger.exception("Could not persist collector event type=%s series=%s", event_type, series_id)


def _retry_delay_seconds(
    base_seconds: float,
    attempt: int,
    *,
    max_seconds: float,
    jitter_seconds: float,
) -> float:
    """Exponential retry backoff with bounded jitter, without holding endpoint slots."""
    base = max(0.0, float(base_seconds))
    exponent = max(0, min(int(attempt) - 1, 10))
    delay = min(max(0.0, float(max_seconds)), base * (2 ** exponent))
    jitter = max(0.0, float(jitter_seconds))
    return min(max(0.0, float(max_seconds)), delay + random.uniform(0.0, jitter))


def _is_retryable_grafana_error(exc: GrafanaClientError) -> bool:
    """Never retry panel/config/auth 4xx responses as if they were transient outages."""
    if exc.kind in {"config", "unauthorized"} or exc.status in (400, 401, 403, 404, 405, 422):
        return False
    if exc.status in (408, 425, 429) or (exc.status is not None and exc.status >= 500):
        return True
    return exc.kind in {"network", "timeout", "json"}


def _endpoint_failure_policy(
    exc: GrafanaClientError,
    circuit: Any | None = None,
) -> tuple[bool, bool, float | None]:
    """Return (counts_as_endpoint_failure, force_open, cooldown_override).

    Critical design rule for multi-series collectors sharing one Grafana URL:
    - Per-panel query timeouts / extract/json issues must NOT open the endpoint
      circuit. Slow MSSQL WAF panels would otherwise blacklist healthy Zabbix series.
    - Only true endpoint-level signals open the circuit: auth, rate-limit, 5xx,
      and hard network failures (connection refused/reset/DNS).
    """
    if exc.kind == "unauthorized" or exc.status in (401, 403):
        return True, True, float(getattr(circuit, "auth_cooldown", 60.0))
    if exc.status == 429:
        return True, True, min(30.0, float(getattr(circuit, "max_cooldown", 180.0)))
    if exc.status is not None and exc.status >= 500:
        return True, False, None
    if exc.kind == "network":
        # Connection refused / reset / DNS — whole endpoint likely unhealthy.
        return True, False, None
    # timeout, json, panel 4xx: series-local failures only.
    return False, False, None


def _record_endpoint_circuit_failure(
    circuit: Any,
    endpoint_name: str,
    endpoint_url: str,
    error: GrafanaClientError,
    events: EventStore,
    series_id: str,
    permit: tuple[int, bool] | None = None,
) -> None:
    counts, force_open, cooldown = _endpoint_failure_policy(error, circuit)
    if not counts:
        # Panel-local HTTP/extract errors are not endpoint health successes.
        # In half-open state keep the circuit protected until a real successful
        # panel response proves that Grafana is healthy again.
        circuit.record_neutral(permit=permit, reason=str(error))
        return
    opened = circuit.record_failure(
        str(error),
        force_open=force_open,
        cooldown_override_seconds=cooldown,
        permit=permit,
    )
    if opened:
        snapshot = circuit.snapshot()
        _safe_emit(
            events,
            "error" if force_open or (error.status is not None and error.status >= 500) else "warn",
            "endpoint_circuit_open",
            f"Grafana endpoint circuit opened after {error.kind or error.status} failure: {error}",
            series_id=series_id,
            detail={
                "endpoint": endpoint_name,
                "base_url": endpoint_url,
                "kind": error.kind,
                "http_status": error.status,
                "cooldown_remaining_seconds": snapshot["cooldown_remaining_seconds"],
                "consecutive_failures": snapshot["consecutive_failures"],
            },
        )


def _event_kind_from_error(exc: Exception) -> str:
    if isinstance(exc, GrafanaClientError):
        if exc.kind == "timeout":
            return "query_timeout"
        if exc.kind == "unauthorized":
            return "query_unauthorized"
        if exc.kind == "config":
            return "auth_config"
        return "query_fail"
    if isinstance(exc, ExtractError):
        return "extract_fail"
    return "collect_exception"


def _lag_seconds(timestamp_ms: int) -> float:
    now_ms = time.time_ns() // 1_000_000
    # Keep negative age visible: a future source timestamp is clock skew, not fresh data.
    return (now_ms - int(timestamp_ms)) / 1000.0


def _stale_thresholds(
    cfg: dict[str, Any], series: dict[str, Any]
) -> tuple[float, float]:
    """Resolve freshness thresholds from explicit legacy policy or the series schedule."""
    policy = _policy(cfg)
    if policy.get("use_schedule_stale_thresholds", True) is False:
        warn = float(policy.get("stale_lag_seconds", 90))
        error = float(policy.get("stale_lag_error_seconds", 180))
        return max(0.0, warn), max(0.0, error)
    schedule = SeriesSchedule.from_cfg(cfg, series)
    return schedule.stale_warn_seconds(), schedule.stale_error_seconds()


def _record_bus_staleness(
    cfg: dict[str, Any],
    series: dict[str, Any],
    bus: PointBus,
    events: EventStore,
) -> dict[str, Any] | None:
    """Check the last persisted source sample even when Grafana returns no rows.

    Empty query results are not evidence that the source is healthy. The Bus is
    the durable source of truth for last-seen telemetry and must drive stale
    warning/error transitions independently of the current query response.
    """
    series_id = str(series.get("series_id") or "").strip()
    table_value = series.get("bus_table")
    if not series_id or not isinstance(table_value, str) or not table_value.strip():
        return None
    table = PointBus._safe_table(table_value)
    connection: sqlite3.Connection | None = None
    try:
        uri = bus.db_path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=3)
        row = connection.execute(
            f"SELECT COALESCE(source_timestamp_ms, timestamp_ms) "
            f"FROM [{table}] WHERE series_id = ? "
            f"ORDER BY COALESCE(source_timestamp_ms, timestamp_ms) DESC LIMIT 1",
            (series_id,),
        ).fetchone()
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.warning("Could not inspect last Bus sample for stale status series=%s: %s", series_id, exc)
        return None
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                logger.debug("Could not close stale-status Bus reader for series=%s", series_id, exc_info=True)

    if not row or row[0] is None or isinstance(row[0], bool):
        return None
    try:
        timestamp_ms = int(row[0])
        if timestamp_ms <= 0 or float(row[0]) != timestamp_ms:
            return None
    except (TypeError, ValueError, OverflowError):
        return None

    lag = _lag_seconds(timestamp_ms)
    if lag < 0:
        _emit_status_transition(
            events, series_id, "clock", "future_timestamp",
            "future_source_timestamp", "warn",
            f"Last stored source timestamp is {-lag:.1f}s ahead of collector time (clock skew).",
            {"lag_seconds": lag, "timestamp_ms": timestamp_ms, "source": "bus_watchdog"},
        )
        return {"level": "warn", "lag_seconds": lag, "timestamp_ms": timestamp_ms}

    _last_status_by_series.pop((series_id, "clock"), None)
    stale_warn, stale_error = _stale_thresholds(cfg, series)
    if lag >= stale_error:
        level, event_type, threshold = "error", "stale_error", stale_error
    elif lag >= stale_warn:
        level, event_type, threshold = "warn", "stale_warning", stale_warn
    else:
        _last_status_by_series.pop((series_id, "lag"), None)
        return {"level": "healthy", "lag_seconds": lag, "timestamp_ms": timestamp_ms}

    _emit_status_transition(
        events, series_id, "lag", level, event_type, level,
        f"Last stored source sample is {lag / 60:.1f} min old (threshold {threshold / 60:.0f} min); Grafana has not supplied a newer usable sample.",
        {
            "lag_seconds": lag,
            "timestamp_ms": timestamp_ms,
            "threshold_seconds": threshold,
            "source": "bus_watchdog",
            "query_response": "no_usable_new_sample",
        },
    )
    return {"level": level, "lag_seconds": lag, "timestamp_ms": timestamp_ms}


def _retry_lag_threshold(cfg: dict[str, Any], series: dict[str, Any]) -> float:
    """
    Retry only after the source publication deadline, including slower source cadence.

    A duplicate is normal when a source publishes every 5 minutes but the collector
    polls every 2 minutes. The cadence grace prevents spending four retry attempts
    before the next source sample is expected to exist.
    """
    schedule_cfg = dict(cfg.get("schedule") or {})
    schedule_cfg.update(series.get("schedule") or {})
    for key in ("expected_lag_seconds", "retry_lag_tolerance_seconds", "source_interval_seconds"):
        if series.get(key) is not None:
            schedule_cfg[key] = series[key]
    expected_raw = schedule_cfg.get("expected_lag_seconds")
    tolerance_raw = schedule_cfg.get("retry_lag_tolerance_seconds")
    expected = float(300 if expected_raw is None else expected_raw)
    tolerance = float(60 if tolerance_raw is None else tolerance_raw)
    poll_interval = float((cfg.get("poll") or {}).get("interval_seconds") or 120)
    source_interval = float(schedule_cfg.get("source_interval_seconds") or poll_interval)
    cadence_grace = max(0.0, source_interval - poll_interval)
    return expected + max(0.0, tolerance) + cadence_grace


def _should_retry_data(
    result: dict[str, Any],
    retry_lag_threshold: float,
    *,
    retry_duplicate_within_cycle: bool = False,
) -> bool:
    """Retry stale points, and optionally provisional duplicates before cycle end."""
    is_stale = float(result.get("lag_seconds", 0.0)) >= retry_lag_threshold
    is_provisional_duplicate = retry_duplicate_within_cycle and not bool(result.get("inserted"))
    return is_stale or is_provisional_duplicate


def _freshness_attempt_limit(
    cycle_budget_seconds: float,
    retry_delay_seconds: float,
    configured_minimum: int,
) -> int:
    """Calculate enough attempts to use the cycle window without crossing its deadline."""
    delay = max(2.0, float(retry_delay_seconds))
    window_attempts = max(
        1,
        min(20, int(max(0.0, float(cycle_budget_seconds) - 1.0) // delay) + 1),
    )
    return max(1, int(configured_minimum), window_attempts)


def _record_cycle_duplicate_outcome(
    series_id: str,
    last_result: dict[str, Any],
    cycle_had_new_point: bool,
    events: EventStore,
    policy: dict[str, Any],
    *,
    suppress_warning: bool = False,
) -> None:
    """Count duplicate streaks once per scheduled cycle, not per retry."""
    if cycle_had_new_point:
        _duplicate_streak[series_id] = 0
        return

    _duplicate_streak[series_id] = _duplicate_streak.get(series_id, 0) + 1
    streak = _duplicate_streak[series_id]
    # Slow-cadence sources naturally repeat the same point between publications.
    # Their real outage signal is the per-series stale_error transition, not dup count.
    if suppress_warning:
        return
    need = max(1, int(policy.get("duplicate_streak_warn", 3)))
    if streak == need or (streak > need and streak % need == 0):
        _safe_emit(events, 
            "warn",
            "duplicate_streak",
            f"no new point for {streak} collects (ts={last_result['timestamp_ms']})",
            series_id=series_id,
            detail={
                "streak": streak,
                "timestamp_ms": last_result["timestamp_ms"],
                "value": last_result["value"],
                "lag_seconds": last_result["lag_seconds"],
            },
        )


def cmd_init() -> None:
    cfg = load_collector_config()
    bus_path = resolve_bus_path(cfg)
    ev_path = resolve_events_path(cfg)
    base_bus = _ensure_registry_bus_tables(cfg)
    ev = EventStore(ev_path, table=resolve_events_table(cfg))
    ui.ok(f"Points bus : {bus_path}")
    ui.ok(f"Events DB  : {ev_path}")
    if _policy(cfg).get("log_loop_lifecycle", True):
        _safe_emit(ev, "info", "init", "Collector points bus + events DB initialized")
    cmd_status()


def cmd_status() -> None:
    cfg = load_collector_config()
    bus = _bus(cfg)
    ev = _events(cfg)
    st = bus.stats()
    table_stats = []
    for s in _enabled_series(cfg):
        sb = _series_bus(cfg, s)
        ss = sb.stats()
        table_stats.append((s.get("series_id"), sb.table, ss["pending"], ss["total"]))
    poll = cfg.get("poll") or {}
    series = _enabled_series(cfg)
    levels = ev.count_by_level()
    endpoints = cfg.get("endpoints") or {}
    ui.header("COLLECTOR STATUS", subtitle="points bus + events store")
    ui.kv_table("Runtime", [
        ("Config", f"v{cfg.get('version')}"),
        ("UI", "rich" if ui.has_rich() else "plain"),
        ("Endpoints", len(endpoints)),
        ("Series on", len(series)),
        ("Bus total", st["total"]),
        ("Bus pending", st["pending"]),
        ("Bus processed", st["processed"]),
        ("Events error", levels.get("error", 0)),
        ("Events warn", levels.get("warn", 0)),
        ("Interval", f"{poll.get('interval_seconds', 120)}s"),
        ("Collect delay", f"{SeriesSchedule.from_cfg(cfg, (series[0] if series else None)).collect_delay_seconds}s"),
    ])

    ep_rows = [(name, ep.get("base_url", "-")) for name, ep in endpoints.items()]
    if ep_rows:
        ui.kv_table("Endpoints", ep_rows)

    freshness_rows = [
        (
            str(item.get("series_id")),
            f"warn>{_stale_thresholds(cfg, item)[0]:.0f}s · error>{_stale_thresholds(cfg, item)[1]:.0f}s",
        )
        for item in series
    ]
    if freshness_rows:
        ui.kv_table("Freshness thresholds (per series)", freshness_rows)

    if table_stats:
        ui.kv_table("Bus tables", [
            (sid, f"{tbl}  pending={pen} total={tot}")
            for sid, tbl, pen, tot in table_stats
        ])
    for s in series:
        ep = resolve_endpoint(cfg, s)
        ui.dim(
            f"  {s.get('series_id')}  table={s.get('bus_table')}  "
            f"endpoint={ep.get('_endpoint_name')}  query={s.get('query_file') or 'inline'}"
        )
    ui.points_table(bus.recent(5))


def cmd_ping() -> None:
    cfg = load_collector_config()
    ev = _events(cfg)
    series_list = _enabled_series(cfg)
    seen = set()
    targets = series_list or [{"endpoint": "main"}]
    for series in targets:
        ep = resolve_endpoint(cfg, series)
        key = ep.get("base_url")
        if key in seen:
            continue
        seen.add(key)
        try:
            client = GrafanaClient.from_endpoint(ep)
            org = client.ping()
            msg = (
                f"Auth OK endpoint={ep.get('_endpoint_name')} "
                f"org={org.get('name')} id={org.get('id')}"
            )
            ui.ok(msg)
            if _policy(cfg).get("log_ping_ok", True):
                _safe_emit(ev, "info", "ping_ok", msg, detail={"base_url": key})
        except GrafanaClientError as e:
            ui.error(str(e))
            _safe_emit(ev, "error", "ping_fail", str(e), detail={"base_url": key, "kind": e.kind})
            logger.error("ping failed: %s", e)



def _emit_status_transition(
    events: EventStore,
    series_id: str,
    channel: str,
    status: str,
    event_type: str,
    level: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> bool:
    """Persist meaningful status transitions, not one event per poll/retry."""
    key = (str(series_id), str(channel))
    if _last_status_by_series.get(key) == status:
        return False
    _last_status_by_series[key] = status
    _safe_emit(events, level, event_type, message, series_id=series_id, detail=detail)
    return True



def _build_history_recovery_query_body(
    series: dict[str, Any],
    query_body: dict[str, Any],
    latest_timestamp_ms: int | None,
    *,
    now_ms: int | None = None,
) -> tuple[dict[str, Any], tuple[int, int]]:
    """Build an absolute-time SQL query that catches up a series after downtime.

    Only Registry entries with history_recovery.enabled=True use this path.
    Source timestamps remain Unix epoch values and are never timezone-shifted.
    """
    policy = series.get("history_recovery")
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        raise ValueError("history recovery is not enabled for this series")

    def safe_identifier(value: Any, label: str) -> str:
        identifier = str(value or "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", identifier):
            raise ValueError(f"history recovery {label} is not a safe SQL identifier")
        return identifier

    dataset = safe_identifier(series.get("source_dataset"), "source_dataset")
    source_table = safe_identifier(series.get("source_table"), "source_table")
    time_column = safe_identifier(policy.get("time_column", "clock"), "time_column")
    value_column = safe_identifier(policy.get("value_column", "value"), "value_column")
    itemid = str(series.get("itemid") or "").strip()
    if not re.fullmatch(r"[0-9]+", itemid):
        raise ValueError("history recovery itemid must contain decimal digits only")

    alias = str(policy.get("value_alias") or "").strip()
    if not alias or any(ord(char) < 32 for char in alias):
        raise ValueError("history recovery value_alias is missing or invalid")

    queries = query_body.get("queries")
    if not isinstance(queries, list) or len(queries) != 1 or not isinstance(queries[0], dict):
        raise ValueError("history recovery requires exactly one datasource query")

    now_ms = int(now_ms if now_ms is not None else time.time_ns() // 1_000_000)
    if now_ms <= 0:
        raise ValueError("history recovery current timestamp is invalid")
    overlap_seconds = max(0, int(policy.get("overlap_seconds", 300)))
    initial_lookback_seconds = max(60, int(policy.get("initial_lookback_seconds", 900)))
    if latest_timestamp_ms is None:
        start_ms = max(0, now_ms - initial_lookback_seconds * 1000)
    else:
        latest_ms = min(max(0, int(latest_timestamp_ms)), now_ms)
        start_ms = max(0, latest_ms - overlap_seconds * 1000)
    end_ms = now_ms
    if start_ms >= end_ms:
        start_ms = max(0, end_ms - initial_lookback_seconds * 1000)

    start_seconds = start_ms // 1000
    end_seconds = end_ms // 1000 + 1
    duration_seconds = max(1, end_seconds - start_seconds)
    schedule = series.get("schedule") if isinstance(series.get("schedule"), dict) else {}
    cadence_raw = (
        schedule.get("source_interval_seconds")
        or series.get("source_interval_seconds")
        or series.get("interval_seconds")
        or 120
    )
    try:
        cadence_seconds = float(cadence_raw)
    except (TypeError, ValueError, OverflowError):
        cadence_seconds = 120.0
    if not math.isfinite(cadence_seconds) or cadence_seconds <= 0:
        cadence_seconds = 120.0
    try:
        point_cap = max(50, min(1_000_000, int(policy.get("max_data_points", 1_000_000))))
    except (TypeError, ValueError, OverflowError):
        point_cap = 1_000_000
    max_points = min(point_cap, max(50, int(math.ceil(duration_seconds / cadence_seconds * 1.25)) + 10))

    escaped_alias = alias.replace("`", "``")
    table_sql = f"`{dataset}`.`{source_table}`"
    query = copy.deepcopy(queries[0])
    query["rawSql"] = (
        f"SELECT `{time_column}` * 1000 AS `time`, "
        f"`{value_column}` AS `{escaped_alias}` "
        f"FROM {table_sql} "
        f"WHERE `itemid` = {itemid} "
        f"AND `{time_column}` >= {start_seconds} "
        f"AND `{time_column}` < {end_seconds} "
        f"ORDER BY `{time_column}` ASC"
    )
    query["format"] = "table"
    query["rawQuery"] = True
    query["maxDataPoints"] = max_points
    query["intervalMs"] = max(1000, int(cadence_seconds * 1000))
    recovered_body = copy.deepcopy(query_body)
    recovered_body["queries"] = [query]
    recovered_body["from"] = str(start_ms)
    recovered_body["to"] = str(end_ms)
    return recovered_body, (start_ms, end_ms)


def _collect_series_once(
    cfg: dict[str, Any],
    client: GrafanaClient,
    bus: PointBus,
    events: EventStore,
    series: dict[str, Any],
    phase_sec: int,
    query_body: dict[str, Any] | None = None,
    bus_override: PointBus | None = None,
) -> tuple[GrafanaClient, dict[str, Any]]:
    series_id = series["series_id"]
    # Keep the shared base Bus handle, but do not create/migrate this series table
    # during serial preflight. Resolve its table only after Grafana has returned a
    # usable point, so new DCN tables cannot block legacy panels before intake.
    base_bus = bus
    bus = bus_override
    body = query_body if query_body is not None else GrafanaClient.load_query_body(series)
    history_recovery = series.get("history_recovery")
    if isinstance(history_recovery, dict) and history_recovery.get("enabled") is True:
        table = series.get("bus_table")
        if not isinstance(table, str) or not table.strip():
            raise ValueError(f"series {series_id!r} has no Registry bus_table for history recovery")
        if bus is None:
            bus = base_bus if table == base_bus.table else base_bus.for_table(table)
        latest_saved_timestamp_ms = bus.latest_timestamp_ms(series_id)
        body, recovery_window = _build_history_recovery_query_body(
            series, body, latest_saved_timestamp_ms,
        )
        logger.info(
            "history recovery series=%s latest_saved_ms=%s query_from_ms=%s query_to_ms=%s",
            series_id, latest_saved_timestamp_ms, recovery_window[0], recovery_window[1],
        )
    query_file_value = str(series.get("query_file") or "").strip()
    # Match History Collector and Baseline Creator: when no explicit stable
    # source_query_key exists, the canonical identity is the query filename,
    # not the Registry's config/queries/... path spelling.
    query_identity = str(
        series.get("source_query_key")
        or (Path(query_file_value).name if query_file_value else "")
        or series_id
    ).strip()
    query_hash = ""
    if query_file_value:
        try:
            query_hash = hashlib.sha256(resolve_query_file_path(query_file_value).read_bytes()).hexdigest()
        except OSError as exc:
            # Collection remains available, but provenance is explicitly incomplete.
            logger.warning("Could not hash Registry query file series=%s query=%s: %s", series_id, query_file_value, exc)

    query_started = time.monotonic()
    try:
        payload = client.query(body)
        query_duration_seconds = time.monotonic() - query_started
        _last_status_by_series.pop((series_id, "transport"), None)
        collected_at_ms = time.time_ns() // 1_000_000
        collected_at = ms_to_utc(collected_at_ms)
        collected_at_utc = collected_at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except GrafanaClientError as e:
        query_duration_seconds = time.monotonic() - query_started
        et = _event_kind_from_error(e)
        transport_detail = {
            "kind": e.kind, "status": e.status, "endpoint": client.endpoint_name,
            "query_duration_seconds": round(query_duration_seconds, 3),
            "query_file": str(series.get("query_file") or ""),
        }
        _safe_emit(events, "error", et, str(e), series_id=series_id, detail=transport_detail)
        _emit_status_transition(
            events, series_id, "transport", "failed", "transport_failure", "error",
            "Grafana request failed; no source observation was accepted.", transport_detail,
        )
        # GrafanaClient uses a fresh urllib request per call (Connection: close),
        # so there is no persistent session/socket pool to rebuild here. The
        # retry path issues a new HTTP request; avoid implying this local
        # reassignment repairs the caller's client, because the exception means
        # the replacement would never be returned.
        raise

    extract_started = time.monotonic()
    try:
        defaults = cfg.get("defaults") or {}
        raw_points = extract_points(
            payload,
            time_field_names=series.get("time_field_names")
            or defaults.get("time_field_names")
            or ["clock*1000", "time"],
            value_field_names=series.get("value_field_names")
            or defaults.get("value_field_names")
            or ["value"],
        )
        ts_raw, val = raw_points[-1]
        extract_duration_seconds = time.monotonic() - extract_started
    except DataSourceQueryError as e:
        _emit_status_transition(
            events, series_id, "source_result", "query_error",
            "datasource_query_error", "error",
            f"Grafana returned a datasource/query error: {e}",
            {
                "query_file": str(series.get("query_file") or ""),
                "endpoint": client.endpoint_name,
                "query_duration_seconds": round(query_duration_seconds, 3),
                "extract_duration_seconds": round(time.monotonic() - extract_started, 3),
            },
        )
        raise
    except EmptyResultError as e:
        _emit_status_transition(
            events, series_id, "source_result", "empty",
            "source_empty_result", "warn",
            f"Grafana query completed but returned no samples: {e}",
            {
                "query_file": str(series.get("query_file") or ""),
                "endpoint": client.endpoint_name,
                "query_duration_seconds": round(query_duration_seconds, 3),
                "extract_duration_seconds": round(time.monotonic() - extract_started, 3),
            },
        )
        raise
    except FieldMappingError as e:
        _emit_status_transition(
            events, series_id, "source_result", "field_mapping_error",
            "field_mapping_error", "error",
            f"Grafana returned rows that could not be mapped: {e}",
            {
                "query_file": str(series.get("query_file") or ""),
                "endpoint": client.endpoint_name,
                "query_duration_seconds": round(query_duration_seconds, 3),
                "extract_duration_seconds": round(time.monotonic() - extract_started, 3),
            },
        )
        raise
    except ExtractError as e:
        _safe_emit(events, "error", "extract_fail", str(e), series_id=series_id)
        raise

    _last_status_by_series.pop((series_id, "source_result"), None)

    # Preserve the exact source timestamp. Exact-grid membership is diagnostic only;
    # Core maps the unchanged timestamp to the nearest Baseline slot.
    grid = check_grid_timestamp_ms(ts_raw, phase_sec=phase_sec)
    grid_status = "on_grid" if grid.on_grid else "off_grid"
    if not grid.on_grid:
        _emit_status_transition(
            events, series_id, "grid", "off_grid", "off_grid_sample", "info",
            f"Raw timestamp is {grid.offset_ms} ms from an exact grid point; raw data is retained and Core maps Baseline to the nearest 2-minute slot.",
            {
                "timestamp_ms": int(ts_raw),
                "value_raw": val,
                "offset_ms": int(grid.offset_ms),
                "phase_sec": int(phase_sec),
                "grid_status": grid_status,
                "reason": "nearest_baseline_slot_mapping",
                "query_file": str(series.get("query_file") or ""),
                "endpoint": str((resolve_endpoint(cfg, series) or {}).get("_endpoint_name") or series.get("endpoint") or ""),
            },
        )

    # Staleness thresholds must match the retry policy below.
    lag = _lag_seconds(ts_raw)
    if lag < 0:
        _emit_status_transition(
            events, series_id, "clock", "future_timestamp",
            "future_source_timestamp", "warn",
            f"Source timestamp is {-lag:.1f}s ahead of collector time (clock skew).",
            {"lag_seconds": lag, "timestamp_ms": int(ts_raw)},
        )
    else:
        _last_status_by_series.pop((series_id, "clock"), None)
    stale_warn, stale_err = _stale_thresholds(cfg, series)
    stale_level = "error" if lag >= stale_err else "warn" if lag >= stale_warn else ""
    if stale_level:
        threshold = stale_err if stale_level == "error" else stale_warn
        event_type = "stale_error" if stale_level == "error" else "stale_warning"
        _emit_status_transition(
            events, series_id, "lag", stale_level, event_type, stale_level,
            f"Point lag {lag/60:.1f} min (>= {threshold/60:.0f} min).",
            {"lag_seconds": lag, "timestamp_ms": int(ts_raw), "threshold_seconds": threshold},
        )
    else:
        _last_status_by_series.pop((series_id, "lag"), None)

    source_lag_seconds = (collected_at_ms - int(ts_raw)) / 1000.0
    if bus is None:
        if base_bus is None:
            raise RuntimeError(f"No base PointBus is available for series {series_id}")
        table = series.get("bus_table")
        if not isinstance(table, str) or not table.strip():
            raise ValueError(f"series {series_id!r} has no Registry bus_table")
        bus = base_bus if table == base_bus.table else base_bus.for_table(table)

    # Persist the complete Grafana batch oldest-to-newest. Bus uniqueness makes
    # overlap between adjacent bounded queries idempotent.
    published_rows: list[tuple[TrafficPoint, bool, bool, Any]] = []
    detailed_publish = getattr(bus, "publish_detailed", None)
    for sample_ts, sample_val in raw_points:
        sample_grid = check_grid_timestamp_ms(sample_ts, phase_sec=phase_sec)
        sample_grid_status = "on_grid" if sample_grid.on_grid else "off_grid"
        sample_point = TrafficPoint(
            series_id=series_id,
            source_timestamp_ms=int(sample_ts),
            value_raw=sample_val,
            source="grafana_ds_query",
            collected_at_utc=collected_at_utc,
            source_lag_seconds=(collected_at_ms - int(sample_ts)) / 1000.0,
            query_identity=query_identity,
            query_hash=query_hash,
            grid_status=sample_grid_status,
        )
        if callable(detailed_publish):
            was_inserted, was_conflict, stored = detailed_publish(sample_point)
        else:
            was_inserted, was_conflict, stored = bus.publish(sample_point), False, None
        published_rows.append((sample_point, bool(was_inserted), bool(was_conflict), stored))

    newest_point, inserted, latest_conflict, latest_stored_value = published_rows[-1]
    inserted_count = sum(1 for _point, was_inserted, _conflict, _stored in published_rows if was_inserted)
    duplicate_count = len(published_rows) - inserted_count
    conflict_rows = [
        (row_point, row_stored)
        for row_point, _was_inserted, was_conflict, row_stored in published_rows
        if was_conflict
    ]
    value_conflict = bool(conflict_rows)
    stored_value = latest_stored_value if latest_conflict else (
        conflict_rows[-1][1] if conflict_rows else None
    )

    if inserted:
        if not stale_level:
            _emit_status_transition(
                events, series_id, "sample", "new_fresh", "new_fresh", "info",
                f"A new {grid_status} newest source sample was stored within the configured freshness window.",
                {"timestamp_ms": int(ts_raw), "lag_seconds": lag, "grid_status": grid_status,
                 "batch_rows": len(published_rows), "inserted_rows": inserted_count},
            )
    elif latest_conflict:
        _emit_status_transition(
            events, series_id, "sample", "duplicate", "duplicate_no_new_sample", "warn",
            "Newest source timestamp already exists with a different value; first stored value retained.",
            {"timestamp_ms": int(ts_raw), "lag_seconds": lag, "value_conflict": True},
        )
    else:
        _emit_status_transition(
            events, series_id, "sample", "duplicate", "duplicate_no_new_sample", "info",
            "Newest source timestamp already exists; previous newest point remains unchanged.",
            {"timestamp_ms": int(ts_raw), "lag_seconds": lag, "batch_rows": len(published_rows)},
        )

    if conflict_rows:
        signature = tuple(
            (pt.timestamp_ms, float(pt.value), float(v) if v is not None else None)
            for pt, v in conflict_rows
        )
        if _last_value_conflict_signature.get(series_id) != signature:
            _safe_emit(
                events, "warn", "point_value_conflict",
                "One or more returned samples conflict with first-write-wins Bus values.",
                series_id=series_id,
                detail={
                    "conflicts": [
                        {"timestamp_ms": pt.timestamp_ms, "incoming_value": pt.value, "stored_value": v}
                        for pt, v in conflict_rows
                    ],
                    "policy": "retain_first_no_overwrite",
                },
            )
            _last_value_conflict_signature[series_id] = signature
    else:
        _last_value_conflict_signature.pop(series_id, None)

    if inserted_count:
        logger.info(
            "collect series=%s rows=%d inserted=%d duplicates=%d newest_ts=%s newest_value=%s newest_lag=%.0fs newest_inserted=%s query=%.3fs extract=%.3fs",
            series_id, len(published_rows), inserted_count, duplicate_count,
            newest_point.timestamp_ms, newest_point.value, lag, inserted,
            query_duration_seconds, extract_duration_seconds,
        )

    return client, {
        "series_id": series_id,
        "timestamp_ms": newest_point.timestamp_ms,
        "value": newest_point.value,
        # "inserted" retains newest-row semantics for freshness retry decisions.
        "inserted": inserted,
        "inserted_count": inserted_count,
        "row_count": len(published_rows),
        "duplicate_count": duplicate_count,
        "backfilled_count": max(0, inserted_count - int(inserted)),
        "value_conflict": value_conflict,
        "stored_value": stored_value,
        "grid_status": newest_point.grid_status,
        "off_grid": newest_point.grid_status == "off_grid",
        "offset_sec": 0.0,
        "lag_seconds": lag,
        "collected_at_utc": newest_point.collected_at_utc,
        "source_lag_seconds": newest_point.source_lag_seconds,
        "query_duration_seconds": round(query_duration_seconds, 3),
        "extract_duration_seconds": round(extract_duration_seconds, 3),
    }


def cmd_once(
    with_retry: bool = True,
    quiet: bool = False,
    *,
    ensure_registry: bool = True,
) -> dict[str, Any]:
    """Collect configured series in parallel, with per-endpoint backpressure and isolation."""
    cfg = load_collector_config()
    poll = cfg.get("poll") or {}
    parallel_cfg = cfg.get("parallel") or {}
    resilience_cfg = cfg.get("resilience") or {}
    try:
        error_retries = max(1, min(8, int(poll.get("retry_count") or 2))) if with_retry else 1
    except (TypeError, ValueError):
        error_retries = 2 if with_retry else 1
    try:
        freshness_retries = max(1, min(12, int(poll.get("freshness_retry_count") or 5))) if with_retry else 1
    except (TypeError, ValueError):
        freshness_retries = 5 if with_retry else 1
    try:
        max_attempts = max(1, min(8, int(poll.get("max_attempts") or 3))) if with_retry else 1
    except (TypeError, ValueError, OverflowError):
        max_attempts = 3 if with_retry else 1
    try:
        freshness_delay = max(2.0, float(poll.get("freshness_retry_delay_seconds") or 12))
    except (TypeError, ValueError):
        freshness_delay = 12.0
    # Freshness retries are bounded by the remaining cycle window, not by a
    # small fixed attempt count. This lets a source publish a few seconds after
    # the first poll without waiting for the next 2-minute cycle.
    configured_cycle_budget = _cycle_budget_seconds(cfg)
    schedule_for_cycle = SeriesSchedule.from_cfg(cfg)
    until_next_cycle = seconds_until_next_collect(schedule_for_cycle)
    cycle_budget = min(configured_cycle_budget, max(1.0, until_next_cycle - 2.0))
    freshness_attempt_limit = (
        min(
            max_attempts,
            _freshness_attempt_limit(cycle_budget, freshness_delay, freshness_retries),
        )
        if with_retry else 1
    )
    # max_attempts is the hard per-series ceiling across the first pass and
    # all coordinator-managed retries. The cycle deadline remains an independent limit.
    try:
        base_delay = max(0.0, float(poll.get("retry_delay_seconds") or 8))
    except (TypeError, ValueError):
        base_delay = 8.0
    try:
        configured_workers = max(1, min(256, int(parallel_cfg.get("max_workers") or 200)))
    except (TypeError, ValueError):
        configured_workers = 200
    # Keep the process thread count bounded independently of the number of
    # configured panels. Jobs remain priority-ordered in the executor queue;
    # endpoint semaphores separately cap simultaneous Grafana HTTP requests.
    max_workers = configured_workers
    try:
        max_per_endpoint = max(1, min(max_workers, int(parallel_cfg.get("max_per_endpoint") or 200)))
    except (TypeError, ValueError):
        max_per_endpoint = min(max_workers, 200)
    try:
        queue_timeout = max(1.0, float(parallel_cfg.get("queue_timeout_seconds") or 60))
        max_backoff = max(base_delay, float(parallel_cfg.get("retry_backoff_max_seconds") or 30))
        jitter_seconds = max(0.0, float(parallel_cfg.get("retry_jitter_seconds") or 1.0))
    except (TypeError, ValueError):
        queue_timeout, max_backoff, jitter_seconds = 60.0, max(base_delay, 30.0), 1.0
    # Respect the configured queue-wait ceiling, while never exceeding the cycle deadline.
    queue_timeout = min(queue_timeout, cycle_budget)
    phase_raw = (cfg.get("time_grid") or {}).get("phase_sec")
    phase_sec = int(60 if phase_raw is None else phase_raw)
    series_list = _enabled_series(cfg)
    if not series_list:
        ui.error("No enabled series in config/collector.json")
        raise SystemExit(1)

    disabled_n = sum(
        1 for item in (cfg.get("series") or [])
        if isinstance(item, dict) and not item.get("enabled")
    )

    events = _events(cfg)
    if disabled_n and not quiet:
        ui.dim(f"Panels disabled in config: {disabled_n} (not collected this cycle)")
    # Prepare the complete Registry schema before accepting collection work.
    # The operation is one bounded SQLite transaction and is idempotent.
    base_bus = _ensure_registry_bus_tables(cfg) if ensure_registry else _bus(cfg)
    prepared_clients: dict[str, GrafanaClient] = {}
    client_errors: dict[str, Exception] = {}
    endpoint_semaphores: dict[str, threading.BoundedSemaphore] = {}
    endpoint_breakers: dict[str, Any] = {}
    jobs: list[dict[str, Any]] = []
    final_results: list[dict[str, Any]] = []
    display_ids: list[str] = []
    seen_series_ids: set[str] = set()
    emitted_preflight_errors: set[tuple[str, str, str]] = set()
    start_clock = time.monotonic()

    try:
        breaker_threshold = max(1, int(resilience_cfg.get("failure_threshold") or 3))
        breaker_cooldown = max(1.0, float(resilience_cfg.get("cooldown_seconds") or 15))
        breaker_max_cooldown = max(breaker_cooldown, float(resilience_cfg.get("max_cooldown_seconds") or 180))
        auth_cooldown = max(1.0, float(resilience_cfg.get("auth_cooldown_seconds") or 60))
    except (TypeError, ValueError):
        breaker_threshold, breaker_cooldown, breaker_max_cooldown, auth_cooldown = 3, 15.0, 180.0, 60.0

    for index, series in enumerate(series_list, start=1):
        sid_value = series.get("series_id")
        sid = str(sid_value or "").strip()
        display_id = sid or f"UNNAMED_SERIES_{index}"
        if display_id in display_ids:
            display_id = f"{display_id} [duplicate config #{index}]"
        display_ids.append(display_id)

    progress = ParallelCollectionProgress(display_ids, max_workers=max_workers)
    with progress:
        for index, series in enumerate(series_list, start=1):
            sid = str(series.get("series_id") or "").strip()
            display_id = display_ids[index - 1]
            if not sid:
                message = "series_id is missing or empty in collector config"
                progress.update(display_id, state="INVALID QUERY", detail=message)
                _safe_emit(events, "error", "series_config_invalid", message, series_id=None)
                final_results.append({"progress_id": display_id, "series_id": sid, "status": "failed", "error": message, "attempts": 0, "last_result": None, "cycle_had_new_point": False})
                continue
            if sid in seen_series_ids:
                message = "duplicate series_id in config; duplicate entry skipped to avoid concurrent writes"
                progress.update(display_id, state="INVALID QUERY", detail=message)
                _safe_emit(events, "error", "series_config_duplicate", message, series_id=sid)
                final_results.append({"progress_id": display_id, "series_id": sid, "status": "failed", "error": message, "attempts": 0, "last_result": None, "cycle_had_new_point": False})
                continue
            seen_series_ids.add(sid)
            progress.update(display_id, state="PREPARING", attempt="—", detail="Resolving panel query and endpoint")
            preflight_stage = "endpoint"
            try:
                endpoint = resolve_endpoint(cfg, series)
                ep_name = str(endpoint.get("_endpoint_name") or "main")
                base_url = str(endpoint.get("base_url") or "").strip().rstrip("/")
                if not base_url:
                    raise GrafanaClientError(f"{sid}: endpoint base_url is empty", kind="config")
                endpoint_key = base_url.casefold()
                client_key = "|".join((ep_name, endpoint_key, str(endpoint.get("username_env") or ""), str(endpoint.get("password_env") or ""), str(endpoint.get("timeout_seconds") or 30), str(endpoint.get("verify_tls", True))))
                preflight_stage = "query"
                query_body = GrafanaClient.load_query_body(series)
                if not isinstance(query_body, dict) or not isinstance(query_body.get("queries"), list) or not query_body.get("queries"):
                    raise GrafanaClientError(f"{sid}: query body must contain a non-empty 'queries' array", kind="config")
                preflight_stage = "storage"
                table_value = series.get("bus_table")
                if not isinstance(table_value, str) or not table_value.strip():
                    raise ValueError(f"{sid}: Registry bus_table is missing")
                table = table_value
                # Validate the Registry identifier without touching SQLite here.
                # Table creation/migration is deferred until a valid Grafana point
                # arrives in the worker, preserving priority for existing panels.
                PointBus._safe_table(table)
                preflight_stage = "credentials"
                if client_key not in prepared_clients and client_key not in client_errors:
                    try:
                        prepared_clients[client_key] = GrafanaClient.from_endpoint(endpoint)
                    except Exception as exc:
                        client_errors[client_key] = exc
                if client_key in client_errors:
                    raise client_errors[client_key]
                if endpoint_key not in endpoint_semaphores:
                    try:
                        endpoint_limit = max(1, min(max_workers, int(endpoint.get("max_concurrent_requests") or max_per_endpoint)))
                    except (TypeError, ValueError):
                        endpoint_limit = max_per_endpoint
                    endpoint_semaphores[endpoint_key] = threading.BoundedSemaphore(endpoint_limit)
                if endpoint_key not in endpoint_breakers:
                    endpoint_breakers[endpoint_key] = get_endpoint_circuit(
                        base_url,
                        failure_threshold=breaker_threshold,
                        cooldown_seconds=breaker_cooldown,
                        max_cooldown_seconds=breaker_max_cooldown,
                        auth_cooldown_seconds=auth_cooldown,
                        probe_timeout_seconds=max(5.0, float(resilience_cfg.get("probe_timeout_seconds") or 60.0), float(endpoint.get("timeout_seconds") or 30.0) + 5.0),
                    )
                jobs.append({
                    "progress_id": display_id, "series": series, "series_id": sid,
                    "endpoint": endpoint, "endpoint_name": ep_name, "base_url": base_url,
                    "endpoint_key": endpoint_key, "client_key": client_key,
                    "query_body": query_body, "bus_table": table,
                    "semaphore": endpoint_semaphores[endpoint_key],
                    "circuit": endpoint_breakers[endpoint_key],
                })
                progress.update(display_id, endpoint=ep_name, state="QUEUED", detail=f"Validated · endpoint={ep_name} · table={table}")
            except Exception as exc:
                kind = getattr(exc, "kind", "config")
                message = f"Preflight failed at {preflight_stage} ({kind}): {exc}"
                state = "INVALID QUERY" if preflight_stage == "query" else "FAILED"
                progress.update(display_id, endpoint=str(series.get("endpoint") or "—"), state=state, detail=message)
                event_signature = (preflight_stage, str(exc), str(series.get("endpoint") or ""))
                if event_signature not in emitted_preflight_errors:
                    _safe_emit(events, "error", "series_preflight_failed", message, series_id=sid, detail={"stage": preflight_stage, "kind": kind})
                    emitted_preflight_errors.add(event_signature)
                final_results.append({"progress_id": display_id, "series_id": sid, "status": "failed", "final_state": state, "error": message, "attempts": 0, "last_result": None, "cycle_had_new_point": False})

        def collect_job(job: dict[str, Any]) -> dict[str, Any]:
            # One request per scheduling turn. Retry policy belongs to the
            # coordinator below, never inside a worker thread.
            job_retries = 1
            job_error_retries = 1
            job_freshness_attempt_limit = 1
            sid = job["series_id"]
            display_id = job["progress_id"]
            endpoint_name = job["endpoint_name"]
            endpoint_url = job["base_url"]
            semaphore = job["semaphore"]
            circuit = job["circuit"]
            # Each production series gets an isolated client so its
            # per-request timeout can be capped without cross-thread mutation.
            shared_client = prepared_clients[job["client_key"]]
            rebuild_client = getattr(shared_client, "rebuild", None)
            client = rebuild_client() if callable(rebuild_client) else shared_client
            configured_request_timeout = float(getattr(client, "timeout", 30.0))
            last_error: Exception | None = None
            last_result: dict[str, Any] | None = None
            new_point_result: dict[str, Any] | None = None
            cycle_had_new_point = False
            attempts_made = 0
            freshness_attempts_made = 0
            error_attempts_made = 0
            began = time.monotonic()
            queue_wait_seconds_total = 0.0
            attempt_processing_seconds_total = 0.0
            query_duration_seconds_total = 0.0
            final_state = "FAILED"
            final_detail = "No collection attempt completed"
            retry_exhausted = False
            retry_candidate = False

            for attempt in range(1, job_retries + 1):
                attempts_made = attempt
                # Never start a new attempt after this cycle's hard deadline.
                remaining_before_slot = cycle_deadline - time.monotonic()
                if remaining_before_slot <= 1.0:
                    final_state = "BUDGET SKIP"
                    final_detail = f"Cycle budget {cycle_budget:.0f}s exhausted before attempt {attempt}/{job_retries}"
                    progress.update(display_id, endpoint=endpoint_name, state=final_state, attempt=f"{attempt}/{job_retries}", detail=final_detail)
                    break
                progress.update(display_id, endpoint=endpoint_name, state="WAIT SLOT", attempt=f"{attempt}/{job_retries}", detail="Waiting for endpoint concurrency permit")
                slot_wait_started = time.monotonic()
                acquired = semaphore.acquire(timeout=min(queue_timeout, max(0.1, remaining_before_slot - 1.0)))
                queue_wait_seconds_total += time.monotonic() - slot_wait_started
                if not acquired:
                    if time.monotonic() >= cycle_deadline - 1.0:
                        final_state = "BUDGET SKIP"
                        final_detail = f"Cycle budget {cycle_budget:.0f}s exhausted while waiting for endpoint slot"
                    else:
                        last_error = TimeoutError(f"Timed out waiting {queue_timeout:.0f}s for an endpoint worker slot")
                        final_state = "QUEUE TIMEOUT"
                        final_detail = str(last_error)
                        # A queue timeout means no request was sent. Treat it
                        # as a deferred retry candidate so transient endpoint
                        # backpressure does not permanently skip this series.
                        retry_candidate = True
                    break
                result: dict[str, Any] | None = None
                attempt_error: Exception | None = None
                circuit_denied: tuple[str | None, float] | None = None
                attempt_started = time.monotonic()
                try:
                    allowed, reason, remaining, permit = circuit.acquire_permit()
                    if not allowed:
                        circuit_denied = (reason, remaining)
                    else:
                        remaining_for_request = cycle_deadline - time.monotonic()
                        if remaining_for_request <= 1.0:
                            circuit.record_success(permit=permit)
                            final_state = "BUDGET SKIP"
                            final_detail = "Cycle budget exhausted before Grafana request"
                            break
                        client.timeout = min(configured_request_timeout, max(1.0, remaining_for_request - 0.5))
                        progress.update(display_id, state="QUERYING", attempt=f"{attempt}/{job_retries}", detail=f"Grafana request in flight · timeout={client.timeout:g}s")
                        try:
                            client, result = _collect_series_once(
                                cfg, client, base_bus, events, job["series"], phase_sec,
                                query_body=job["query_body"], bus_override=None,
                            )
                            circuit.record_success(permit=permit)
                        except GrafanaClientError as exc:
                            attempt_error = exc
                            _record_endpoint_circuit_failure(
                                circuit, endpoint_name, endpoint_url, exc, events, sid, permit=permit
                            )
                        except ExtractError as exc:
                            circuit.record_success(permit=permit)
                            attempt_error = exc
                        except sqlite3.OperationalError as exc:
                            circuit.record_success(permit=permit)
                            attempt_error = exc
                        except Exception as exc:
                            circuit.record_success(permit=permit)
                            attempt_error = exc
                finally:
                    attempt_processing_seconds_total += time.monotonic() - attempt_started
                    client.timeout = configured_request_timeout
                    semaphore.release()

                if circuit_denied is not None:
                    reason, remaining = circuit_denied
                    final_state = "CIRCUIT OPEN"
                    final_detail = f"No request sent · {reason or 'endpoint circuit open'} · retry in {remaining:.1f}s"
                    last_error = RuntimeError(final_detail)
                    # Make each panel skipped by endpoint protection observable.
                    # A shared Grafana outage should not flood the event store with
                    # repeated transport errors, but operators still need to know
                    # which panels were deliberately not queried.
                    _safe_emit(
                        events,
                        "warn",
                        "endpoint_circuit_skipped",
                        f"Panel query skipped because endpoint circuit is open: {reason or 'cooldown active'}",
                        series_id=sid,
                        detail={
                            "endpoint": endpoint_name,
                            "base_url": endpoint_url,
                            "cooldown_remaining_seconds": round(remaining, 1),
                            "reason": reason,
                        },
                    )
                    break

                if result is not None:
                    query_duration_seconds_total += float(result.get("query_duration_seconds") or 0.0)
                    # Clear a transient error from a previous attempt after recovery.
                    last_error = None
                    last_result = result
                    if result.get("inserted") or result.get("inserted_count"):
                        new_point_result = result
                    cycle_had_new_point = (
                        cycle_had_new_point
                        or bool(result.get("inserted"))
                        or bool(result.get("inserted_count"))
                    )
                    retry_lag_threshold = _retry_lag_threshold(cfg, job["series"])
                    source_interval = float(
                        (job["series"].get("schedule") or {}).get("source_interval_seconds")
                        or job["series"].get("source_interval_seconds")
                        or (poll.get("interval_seconds") or 120)
                    )
                    poll_interval = float(poll.get("interval_seconds") or 120)
                    # For sources sampled at the collector cadence, a duplicate
                    # immediately after the even-minute poll is provisional:
                    # the new point may be published seconds later. Retry it
                    # inside this same cycle even before the stale-lag threshold.
                    should_retry_data = _should_retry_data(
                        result,
                        retry_lag_threshold,
                        retry_duplicate_within_cycle=(source_interval <= poll_interval),
                    )
                    # Freshness path: Grafana has not published a newer point yet.
                    # Keep polling inside the cycle budget until a NEW timestamp arrives.
                    freshness_attempts_made += 1
                    if should_retry_data and freshness_attempts_made < job_freshness_attempt_limit:
                        remaining_budget = cycle_deadline - time.monotonic()
                        wait_s = min(freshness_delay, max(0.0, remaining_budget - 1.0))
                        is_dup = not bool(result["inserted"])
                        reason = (
                            "duplicate timestamp — waiting for next source point"
                            if is_dup
                            else f"source lag {result['lag_seconds']:.0f}s >= {retry_lag_threshold:.0f}s"
                        )
                        final_detail = (
                            f"{reason}; ts={result['timestamp_ms']} · lag={result['lag_seconds']/60:.1f}m · "
                            f"next try in {wait_s:.0f}s ({freshness_attempts_made}/{freshness_attempt_limit})"
                        )
                        progress.update(
                            display_id,
                            state="RETRYING",
                            attempt=f"{freshness_attempts_made}/{freshness_attempt_limit}",
                            detail=final_detail,
                        )
                        if freshness_attempts_made == 1 or freshness_attempts_made + 1 >= freshness_attempt_limit:
                            _safe_emit(
                                events,
                                "info",
                                "freshness_retry",
                                reason,
                                series_id=sid,
                                detail={
                                    "attempt": freshness_attempts_made,
                                    "max_attempts": job_freshness_attempt_limit,
                                    "timestamp_ms": result["timestamp_ms"],
                                    "lag_seconds": result["lag_seconds"],
                                    "wait_seconds": round(wait_s, 1),
                                },
                            )
                        if wait_s > 0.5:
                            time.sleep(wait_s)
                            continue
                        # No budget remains for another poll; classify the last valid response
                        # and expose that freshness retry was cut short by the cycle budget.
                        retry_exhausted = True
                    if cycle_had_new_point:
                        stored_result = new_point_result or result
                        is_off_grid = stored_result.get("grid_status") == "off_grid"
                        final_state = "NEW OFF-GRID" if is_off_grid else "NEW"
                        final_detail = (
                            f"Stored raw point ({stored_result.get('grid_status', 'on_grid')}) · "
                            f"{fmt_iran(stored_result['timestamp_ms'])} Iran · "
                            f"value={stored_result['value']:,} · lag={stored_result['lag_seconds']/60:.1f}m"
                        )
                    elif result.get("off_grid"):
                        final_state = "OFF_GRID DUPLICATE"
                        final_detail = (
                            f"Raw source timestamp is off the Baseline grid; no new row this cycle · "
                            f"{fmt_iran(result['timestamp_ms'])} Iran · value={result['value']:,} · "
                            f"lag={result['lag_seconds']/60:.1f}m"
                        )
                    elif should_retry_data:
                        final_state = "STALE/DUP" if result['lag_seconds'] >= retry_lag_threshold else "DUPLICATE"
                        final_detail = f"No new timestamp · {fmt_iran(result['timestamp_ms'])} Iran · value={result['value']:,} · lag={result['lag_seconds']/60:.1f}m"
                        retry_exhausted = True
                    else:
                        final_state = "DUPLICATE"
                        final_detail = f"No new timestamp · {fmt_iran(result['timestamp_ms'])} Iran · value={result['value']:,}"
                    if should_retry_data:
                        retry_exhausted = retry_exhausted or result["lag_seconds"] >= retry_lag_threshold
                        # Duplicate rows inside the freshness budget are surfaced in the
                        # live panel state and duplicate-streak policy, not as a warning
                        # event every 2-minute cycle. Stale samples already emit stale_warning or stale_error.
                    break

                if attempt_error is not None:
                    error_attempts_made += 1
                    last_error = attempt_error
                    if isinstance(attempt_error, GrafanaClientError):
                        retryable = _is_retryable_grafana_error(attempt_error)
                        snapshot = circuit.snapshot()
                        if snapshot["state"] == "open":
                            final_state = "CIRCUIT OPEN"
                            final_detail = f"{attempt_error.kind} · circuit cooldown {snapshot['cooldown_remaining_seconds']:.1f}s · {attempt_error}"
                            break
                    elif isinstance(attempt_error, EmptyResultError):
                        # Empty results can be transient. Give the query one
                        # deferred retry after every series has had its first pass.
                        retry_candidate = True
                        final_state = "EMPTY RESULT"
                        final_detail = str(attempt_error)
                        break
                    elif isinstance(attempt_error, DataSourceQueryError):
                        # Datasource execution errors also receive one deferred
                        # retry; they never hold a worker ahead of first-pass jobs.
                        retry_candidate = True
                        final_state = "QUERY ERROR"
                        final_detail = str(attempt_error)
                        break
                    elif isinstance(attempt_error, FieldMappingError):
                        final_state = "FIELD MAPPING ERROR"
                        final_detail = str(attempt_error)
                        break
                    elif isinstance(attempt_error, ExtractError):
                        final_state = "EXTRACT ERROR"
                        final_detail = str(attempt_error)
                        break
                    elif isinstance(attempt_error, sqlite3.OperationalError):
                        retryable = any(token in str(attempt_error).lower() for token in ("locked", "busy", "temporarily"))
                    else:
                        retryable = False
                    final_detail = f"{type(attempt_error).__name__}: {attempt_error}"
                    retry_candidate = bool(retryable)
                    if not retryable or error_attempts_made >= job_error_retries:
                        final_state = "FAILED"
                        break
                    remaining_budget = cycle_deadline - time.monotonic()
                    delay = _retry_delay_seconds(base_delay, error_attempts_made, max_seconds=max_backoff, jitter_seconds=jitter_seconds)
                    delay = min(delay, max(0.0, remaining_budget - 1.0))
                    if delay <= 0.0:
                        final_state = "BUDGET SKIP"
                        final_detail = f"Cycle budget exhausted before transport retry: {attempt_error}"
                        break
                    progress.update(display_id, state="RETRYING", attempt=f"{error_attempts_made}/{job_error_retries}", detail=final_detail)
                    logger.warning("retrying panel=%s attempt=%s/%s endpoint=%s error=%s wait=%.1fs", sid, error_attempts_made, job_error_retries, endpoint_name, attempt_error, delay)
                    time.sleep(delay)
                    continue

                # Circuit denial is evaluated before any request; result may otherwise be empty.
                final_state = "FAILED"
                final_detail = "Request produced neither a result nor a classified exception"
                break

            # The persisted Bus is the single source of truth for freshness. Always
            # inspect it after the query/retry sequence, even when Grafana returned
            # a usable-but-old duplicate sample; response-local lag can otherwise
            # hide an older persisted last-seen state.
            stale_status = _record_bus_staleness(cfg, job["series"], base_bus, events)
            if stale_status and stale_status.get("level") == "error":
                final_state = "STALE ERROR"
                final_detail = (
                    f"Last usable source sample is {float(stale_status['lag_seconds']) / 60:.1f} min old; "
                    "source freshness exceeded the configured error threshold."
                )
            elif stale_status and stale_status.get("level") == "warn" and final_state in {"EMPTY RESULT", "BUDGET SKIP"}:
                final_state = "STALE"
                final_detail = (
                    f"Last usable source sample is {float(stale_status['lag_seconds']) / 60:.1f} min old; "
                    "source freshness exceeded the warning threshold."
                )

            if cycle_had_new_point and last_error is not None and final_state != "STALE ERROR":
                final_state = "NEW OFF-GRID" if (new_point_result or {}).get("grid_status") == "off_grid" else "NEW"
                final_detail += f" · point saved; later retry failed: {last_error}"
            elif last_error is not None and final_state == "FAILED":
                final_detail = str(last_error)
            # Do not mark a series complete while the coordinator still owns
            # a deferred retry for it. The coordinator publishes its terminal
            # state after the retry lifecycle (or cycle budget) has settled.
            display_state = "RETRY QUEUED" if (retry_candidate or retry_exhausted) else final_state
            progress.update(display_id, endpoint=endpoint_name, state=display_state, attempt=f"{attempts_made}/{job_retries}", detail=final_detail)
            result_status = (
                "failed" if final_state == "STALE ERROR"
                else "empty" if isinstance(last_error, EmptyResultError)
                else "collected" if last_result is not None or cycle_had_new_point
                else "failed"
            )
            duration_seconds = round(time.monotonic() - began, 3)
            query_duration_seconds = query_duration_seconds_total
            logger.info(
                "collector_series_result series=%s endpoint=%s state=%s attempts=%d "
                "duration=%.3fs queue_wait=%.3fs attempt_time=%.3fs query=%.3fs "
                "timestamp_ms=%s lag_seconds=%s inserted=%s error=%s",
                sid,
                endpoint_name,
                final_state,
                attempts_made,
                duration_seconds,
                queue_wait_seconds_total,
                attempt_processing_seconds_total,
                query_duration_seconds,
                (last_result or {}).get("timestamp_ms"),
                (last_result or {}).get("lag_seconds"),
                bool(cycle_had_new_point),
                str(last_error)[:300] if last_error else "",
            )
            return {
                "progress_id": display_id, "series_id": sid,
                "status": result_status,
                "final_state": final_state, "error": str(last_error) if last_error else None,
                "attempts": attempts_made, "last_result": last_result,
                "cycle_had_new_point": cycle_had_new_point,
                "new_point_result": new_point_result,
                "has_bus_point": stale_status is not None,
                "retry_exhausted": retry_exhausted,
                "retry_candidate": retry_candidate,
                "duration_seconds": duration_seconds,
                "queue_wait_seconds": round(queue_wait_seconds_total, 3),
                "attempt_processing_seconds": round(attempt_processing_seconds_total, 3),
                "query_duration_seconds": round(query_duration_seconds, 3),
                "endpoint": endpoint_name,
            }

        # Serial preflight is not collection time. In particular, opening/migrating
        # dozens of newly registered DCN Bus tables must not consume the 110s
        # request window and cause every panel to be skipped before its first query.
        preflight_duration = time.monotonic() - start_clock
        execution_started = time.monotonic()
        cycle_deadline = execution_started + cycle_budget
        logger.info(
            "collector preflight complete series=%d jobs=%d duration=%.3fs; request budget=%.1fs",
            len(series_list), len(jobs), preflight_duration, cycle_budget,
        )
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="grafana-series") as executor:
            # Pass 1: every valid series gets its first query before any panel is
            # allowed to consume time in retry/backoff/freshness polling.
            first_pass: dict[str, dict[str, Any]] = {}
            future_map = {executor.submit(collect_job, job): job for job in jobs}
            for future in as_completed(future_map):
                job = future_map[future]
                try:
                    result = future.result()
                except Exception as exc:
                    sid = job["series_id"]
                    display_id = job["progress_id"]
                    message = f"Worker boundary caught {type(exc).__name__}: {exc}"
                    logger.exception("Unhandled worker exception for series=%s", sid)
                    _safe_emit(events, "error", "worker_boundary_error", message, series_id=sid)
                    progress.update(display_id, endpoint=job["endpoint_name"], state="FAILED", detail=message)
                    result = {"progress_id": display_id, "series_id": sid, "status": "failed", "final_state": "FAILED", "error": message, "attempts": 0, "last_result": None, "cycle_had_new_point": False}
                first_pass[job["series_id"]] = result

            # Retry phase: coordinator-owned, per-series due times.
            # First-pass workers never sleep or retry. A slow freshness candidate
            # must not delay a transport retry that is already eligible.
            retry_jobs = [
                job for job in jobs
                if (
                    first_pass.get(job["series_id"], {}).get("retry_candidate")
                    or first_pass.get(job["series_id"], {}).get("retry_exhausted")
                )
                and time.monotonic() < cycle_deadline - 1.0
            ]
            # Give series with no usable response/data the first retry slots;
            # keep configured priority and original order as stable tie-breakers.
            retry_jobs.sort(
                key=lambda job: (
                    0 if (
                        not first_pass.get(job["series_id"], {}).get("has_bus_point")
                        and not first_pass.get(job["series_id"], {}).get("cycle_had_new_point")
                    ) else 1,
                    _series_priority(job["series"]),
                )
            )
            no_data_retry_count = sum(
                1 for job in retry_jobs
                if not first_pass.get(job["series_id"], {}).get("has_bus_point")
                and not first_pass.get(job["series_id"], {}).get("cycle_had_new_point")
            )
            logger.info(
                "collector retry queue prioritized no_data=%d other=%d",
                no_data_retry_count,
                len(retry_jobs) - no_data_retry_count,
            )
            # Configured counts are TOTAL attempts and include the first-pass result.
            total_attempts_by_series = {
                job["series_id"]: int(first_pass.get(job["series_id"], {}).get("attempts") or 0)
                for job in jobs
            }
            freshness_retry_rounds = {
                job["series_id"]: int(bool(first_pass.get(job["series_id"], {}).get("retry_exhausted")))
                for job in retry_jobs
            }
            error_retry_rounds = {
                job["series_id"]: int(bool(first_pass.get(job["series_id"], {}).get("retry_candidate")))
                for job in retry_jobs
            }
            retry_due_at: dict[str, float] = {}
            for job in retry_jobs:
                sid = job["series_id"]
                initial = first_pass.get(sid, {})
                if initial.get("retry_exhausted"):
                    delay = freshness_delay
                else:
                    delay = _retry_delay_seconds(
                        base_delay, 1, max_seconds=max_backoff,
                        jitter_seconds=jitter_seconds,
                    )
                retry_due_at[sid] = time.monotonic() + delay
            
            while retry_jobs and time.monotonic() < cycle_deadline - 1.0:
                now = time.monotonic()
                next_due = min(retry_due_at.get(job["series_id"], now) for job in retry_jobs)
                if next_due > now:
                    wait_seconds = min(
                        next_due - now,
                        max(0.0, cycle_deadline - now - 1.0),
                    )
                    if wait_seconds > 0:
                        time.sleep(wait_seconds)
                now = time.monotonic()
                if now >= cycle_deadline - 1.0:
                    break
            
                due_jobs = [
                    job for job in retry_jobs
                    if retry_due_at.get(job["series_id"], now) <= now + 0.01
                ]
                if not due_jobs:
                    continue
                pending_jobs = [
                    job for job in retry_jobs
                    if retry_due_at.get(job["series_id"], now) > now + 0.01
                ]
            
                logger.info(
                    "collector retry dispatch due=%d pending=%d remaining_budget=%.1fs",
                    len(due_jobs),
                    len(pending_jobs),
                    max(0.0, cycle_deadline - now),
                )
                retry_future_map = {
                    executor.submit(collect_job, job): job
                    for job in due_jobs
                }
                next_retry_jobs: list[dict[str, Any]] = []
                for future in as_completed(retry_future_map):
                    job = retry_future_map[future]
                    sid = job["series_id"]
                    previous = first_pass.get(sid, {})
                    try:
                        retried = future.result()
                        # Count the returned failure class as an attempted outcome. This
                        # handles transitions between stale data and transport failures.
                        if retried.get("retry_exhausted"):
                            freshness_retry_rounds[sid] = freshness_retry_rounds.get(sid, 0) + 1
                        elif retried.get("retry_candidate"):
                            error_retry_rounds[sid] = error_retry_rounds.get(sid, 0) + 1
                        if not retried.get("last_result") and previous.get("last_result"):
                            retried["last_result"] = previous["last_result"]
                        retried["cycle_had_new_point"] = bool(
                            retried.get("cycle_had_new_point") or previous.get("cycle_had_new_point")
                        )
                        if not retried.get("new_point_result") and previous.get("new_point_result"):
                            retried["new_point_result"] = previous["new_point_result"]
                        if retried.get("cycle_had_new_point") and retried.get("new_point_result"):
                            stored = retried["new_point_result"]
                            retried["final_state"] = (
                                "NEW OFF-GRID" if stored.get("grid_status") == "off_grid" else "NEW"
                            )
                            retried["status"] = "collected"
                        elif retried.get("final_state") in {"FAILED", "BUDGET SKIP", "QUEUE TIMEOUT"} and previous.get("last_result"):
                            retried["final_state"] = previous.get("final_state", retried["final_state"])
                            retried["status"] = previous.get("status", retried["status"])
                        retried["attempts"] = int(previous.get("attempts") or 0) + int(retried.get("attempts") or 0)
                        total_attempts_by_series[sid] = retried["attempts"]
                        for metric in (
                            "duration_seconds", "queue_wait_seconds",
                            "attempt_processing_seconds", "query_duration_seconds",
                        ):
                            retried[metric] = round(
                                float(previous.get(metric) or 0.0)
                                + float(retried.get(metric) or 0.0), 3
                            )
                        first_pass[sid] = retried
            
                        # Per-reason limits control retry eligibility; max_attempts
                        # independently caps the combined first-pass + retry total.
                        below_total_attempt_cap = total_attempts_by_series[sid] < max_attempts
                        if below_total_attempt_cap and retried.get("retry_exhausted"):
                            keep_retrying = freshness_retry_rounds.get(sid, 0) < freshness_attempt_limit
                        elif below_total_attempt_cap and retried.get("retry_candidate"):
                            keep_retrying = error_retry_rounds.get(sid, 0) < error_retries
                        else:
                            keep_retrying = False
            
                        if keep_retrying and time.monotonic() < cycle_deadline - 1.0:
                            next_retry_jobs.append(job)
                            if retried.get("retry_exhausted"):
                                delay = freshness_delay
                            else:
                                delay = _retry_delay_seconds(
                                    base_delay,
                                    error_retry_rounds.get(sid, 0),
                                    max_seconds=max_backoff,
                                    jitter_seconds=jitter_seconds,
                                )
                            retry_due_at[sid] = time.monotonic() + delay
                        else:
                            retry_due_at.pop(sid, None)
                    except Exception as exc:
                        logger.exception("Retry phase worker boundary failed for series=%s", sid)
                        previous["retry_error"] = f"{type(exc).__name__}: {exc}"
                        first_pass[sid] = previous
                        retry_due_at.pop(sid, None)
            
                retry_jobs = pending_jobs + next_retry_jobs
            
            # Finalize live progress only after the coordinator has exhausted
            # or completed every deferred retry for each first-pass series.
            for item in first_pass.values():
                progress.update(
                    str(item.get("progress_id") or item.get("series_id") or "UNKNOWN"),
                    endpoint=str(item.get("endpoint") or "—"),
                    state=str(item.get("final_state") or "FAILED"),
                    attempt=str(item.get("attempts") or 0),
                    detail=str(item.get("error")) if item.get("error") else None,
                )
            final_results.extend(first_pass.values())

        # Apply per-cycle duplicate/failure accounting once, after deferred retries
        # have settled. A first-pass duplicate that recovers must not count as a
        # duplicate streak or emit a terminal collect_failed event.
        series_by_id = {str(item.get("series_id")): item for item in series_list}
        for item in final_results:
            sid = str(item.get("series_id") or "")
            last_result = item.get("last_result")
            series_cfg = series_by_id.get(sid)
            if last_result is not None and series_cfg is not None:
                _record_cycle_duplicate_outcome(
                    sid, last_result, bool(item.get("cycle_had_new_point")),
                    events, _policy(cfg),
                    suppress_warning=(
                        float(
                            (series_cfg.get("schedule") or {}).get("source_interval_seconds")
                            or series_cfg.get("source_interval_seconds")
                            or (poll.get("interval_seconds") or 120)
                        ) > float(poll.get("interval_seconds") or 120)
                    ),
                )
            final_state = str(item.get("final_state") or "")
            error = item.get("error")
            if error and int(item.get("attempts") or 0) > 0 and final_state not in {"CIRCUIT OPEN"} and not item.get("cycle_had_new_point"):
                _safe_emit(
                    events, "error", "collect_failed", str(error),
                    series_id=sid or None,
                    detail={
                        "kind": "final_collection_failure",
                        "attempts": int(item.get("attempts") or 0),
                        "final_state": final_state,
                    },
                )

    # Render the complete summary after Rich's live region has been closed.
    final_table = progress.final_table()

    final_results.sort(key=lambda item: display_ids.index(item["progress_id"]) if item.get("progress_id") in display_ids else len(display_ids))
    collected = sum(1 for item in final_results if item.get("status") == "collected")
    hard_failure_states = {
        "FAILED", "CIRCUIT OPEN", "QUEUE TIMEOUT", "INVALID QUERY",
        "QUERY ERROR", "FIELD MAPPING ERROR", "EXTRACT ERROR", "STALE ERROR",
    }
    empty_results = sum(1 for item in final_results if item.get("status") == "empty")
    query_errors = sum(1 for item in final_results if item.get("final_state") == "QUERY ERROR")
    mapping_errors = sum(1 for item in final_results if item.get("final_state") == "FIELD MAPPING ERROR")
    failed = sum(
        1 for item in final_results
        if item.get("status") not in {"collected", "empty"} or item.get("final_state") in hard_failure_states
    )
    budget_skips = sum(1 for item in final_results if item.get("final_state") == "BUDGET SKIP")
    timeouts = sum(
        1 for item in final_results
        if "timeout" in str(item.get("error") or item.get("final_detail") or item.get("detail") or "").lower()
        or item.get("final_state") == "FAILED" and "timeout" in str(item.get("error") or "").lower()
    )
    new_points = sum(1 for item in final_results if item.get("cycle_had_new_point"))
    duplicates = sum(1 for item in final_results if item.get("final_state") in {"DUPLICATE", "STALE/DUP", "OFF_GRID DUPLICATE"})
    warnings = sum(1 for item in final_results if item.get("retry_exhausted") or (item.get("error") and item.get("cycle_had_new_point")) or bool((item.get("last_result") or {}).get("value_conflict")))
    # Full COUNT(*) statistics are useful for an interactive one-shot run,
    # but are O(N). The daemon loop calls cmd_once(quiet=True), so do not scan
    # the growing Bus tables at the end of every live cycle.
    if not quiet:
        try:
            stats = base_bus.stats()
            ui.dim(
                f"Points bus · pending={stats['pending']:,} · "
                f"total={stats['total']:,} · processed={stats['processed']:,}"
            )
        except Exception as exc:
            logger.exception("Could not read final points bus statistics")
            ui.warn(f"Points bus statistics unavailable: {exc}")
    duration = time.monotonic() - start_clock
    execution_duration = time.monotonic() - execution_started
    query_durations = sorted(
        float(item.get("query_duration_seconds") or 0.0)
        for item in final_results
        if float(item.get("query_duration_seconds") or 0.0) > 0
    )
    p95_query_seconds = (
        query_durations[min(len(query_durations) - 1, int(0.95 * (len(query_durations) - 1)))]
        if query_durations else 0.0
    )
    total_query_seconds = sum(query_durations)
    total_queue_wait_seconds = sum(float(item.get("queue_wait_seconds") or 0.0) for item in final_results)
    slowest_series = sorted(
        (
            {
                "series_id": item.get("series_id"),
                "state": item.get("final_state"),
                "duration_seconds": float(item.get("duration_seconds") or 0.0),
                "queue_wait_seconds": float(item.get("queue_wait_seconds") or 0.0),
                "query_duration_seconds": float(item.get("query_duration_seconds") or 0.0),
                "attempts": int(item.get("attempts") or 0),
            }
            for item in final_results
        ),
        key=lambda item: item["duration_seconds"],
        reverse=True,
    )[:10]
    logger.info(
        "collector_cycle_summary total=%d enabled=%d collected=%d empty=%d failed=%d "
        "new_points=%d duplicates=%d budget_skips=%d timeouts=%d workers=%d endpoint_cap=%d "
        "preflight=%.3fs execution=%.3fs total=%.3fs query_total=%.3fs query_p95=%.3fs "
        "queue_wait_total=%.3fs",
        len(series_list), len(series_list), collected, empty_results, failed,
        new_points, duplicates, budget_skips, timeouts, max_workers, max_per_endpoint,
        preflight_duration, execution_duration, duration, total_query_seconds,
        p95_query_seconds, total_queue_wait_seconds,
    )
    for slow in slowest_series:
        logger.info(
            "collector_slowest_series series=%s state=%s duration=%.3fs queue_wait=%.3fs "
            "query=%.3fs attempts=%d",
            slow["series_id"], slow["state"], slow["duration_seconds"],
            slow["queue_wait_seconds"], slow["query_duration_seconds"], slow["attempts"],
        )
    # Show detailed table when not quiet, or when quiet but something failed.
    if (not quiet) or failed > 0:
        if final_table is not None and ui.console is not None:
            ui.console.print(final_table)
        elif final_table is None and failed > 0:
            # Plain fallback already printed inside final_table()
            pass
    if not quiet:
        ui.header("COLLECTION SUMMARY", subtitle=f"elapsed {duration:.1f}s · {max_workers} workers · error×{error_retries} · freshness×{freshness_attempt_limit} · total cap×{max_attempts}")
        ui.kv_table("Batch results", [
            ("Panels enabled", len(series_list)),
            ("Workers / endpoint cap", f"{max_workers} / {max_per_endpoint}"),
            ("Preflight", f"{preflight_duration:.1f}s"),
            ("Request execution", f"{execution_duration:.1f}s / {cycle_budget:.0f}s budget"),
            ("Cycle budget", f"{cycle_budget:.0f}s"),
            ("Panel responses with samples", collected),
            ("Valid empty query results", empty_results),
            ("Datasource query errors", query_errors),
            ("Field mapping errors", mapping_errors),
            ("Failed / preflight rejected", failed),
            ("Budget skips", budget_skips),
            ("Timeout-like failures", timeouts),
            ("Points newly inserted", new_points),
            ("No-new-point results", duplicates),
            ("Retry-exhausted / partial warnings", warnings),
            ("Duration", f"{duration:.1f}s"),
        ])
    summary = {
        "total": len(series_list), "collected": collected, "empty_results": empty_results,
        "query_errors": query_errors, "mapping_errors": mapping_errors, "failed": failed,
        "budget_skips": budget_skips, "timeouts": timeouts,
        "new_points": new_points, "duplicates": duplicates, "warnings": warnings,
        "duration_seconds": round(duration, 3),
        "preflight_duration_seconds": round(preflight_duration, 3),
        "execution_duration_seconds": round(execution_duration, 3),
        "max_workers": max_workers,
        "max_per_endpoint": max_per_endpoint, "cycle_budget_seconds": cycle_budget,
        "total_query_seconds": round(total_query_seconds, 3),
        "p95_query_seconds": round(p95_query_seconds, 3),
        "total_queue_wait_seconds": round(total_queue_wait_seconds, 3),
        "slowest_series": slowest_series,
        "results": final_results,
    }
    # Preserve the prior loop contract: a cycle with zero valid panel responses is a failed cycle.
    if collected + empty_results == 0:
        raise SystemExit(1)
    return summary

class CollectorLoopAlreadyRunning(RuntimeError):
    """Raised when another collector daemon already owns the project lock."""


def _collector_process_is_alive(pid: Any, expected_started_at: Any = None) -> bool:
    """Check both PID liveness and the original process creation time."""
    return is_process_alive(pid, expected_started_at=expected_started_at)


@contextmanager
def _collector_loop_process_lock() -> Iterator[None]:
    """One stable cross-process lock for the continuous Collector loop.

    It is deliberately independent of configurable Bus, Events, and heartbeat
    paths. A changed storage path must not let a second live collector process
    start against the same Grafana endpoints/project.
    """
    project_root = Path(__file__).resolve().parents[1]
    lock_path = project_root / "data" / "runtime" / "collector-loop.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "started_at_utc": _utc_stamp(),
        "token": uuid.uuid4().hex,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
    descriptor: int | None = None
    for _attempt in range(2):
        try:
            descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                descriptor = None
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            break
        except FileExistsError:
            try:
                existing = lock_path.read_text(encoding="utf-8")
            except OSError as exc:
                raise CollectorLoopAlreadyRunning(
                    f"Collector lock cannot be inspected at {lock_path}: {exc}"
                ) from exc
            try:
                owner = json.loads(existing)
            except (TypeError, json.JSONDecodeError):
                owner = {}

            owner_pid = None
            if isinstance(owner, dict):
                try:
                    candidate_pid = int(owner.get("pid"))
                    if candidate_pid > 0:
                        owner_pid = candidate_pid
                except (TypeError, ValueError, OverflowError):
                    owner_pid = None

            if owner_pid is not None:
                owner_host = str(owner.get("hostname") or "").strip()
                local_host = socket.gethostname()
                if owner_host and owner_host.casefold() != local_host.casefold():
                    raise CollectorLoopAlreadyRunning(
                        f"Collector lock belongs to host {owner_host} (PID {owner_pid}); "
                        "do not remove a lock owned by another host."
                    )
                if _collector_process_is_alive(
                    owner_pid,
                    expected_started_at=owner.get("started_at_utc"),
                ):
                    raise CollectorLoopAlreadyRunning(
                        f"Another Collector loop is already running (PID {owner_pid}, host {owner_host or 'unknown'})."
                    )
            else:
                # A just-created or partially written lock must not be removed
                # while its owner is still publishing the JSON record.
                try:
                    lock_age = max(0.0, time.time() - lock_path.stat().st_mtime)
                except FileNotFoundError:
                    continue
                if lock_age < 15:
                    raise CollectorLoopAlreadyRunning(
                        "Collector lock is invalid or still initializing; retry after the 15-second safety window."
                    )

            # Re-read before unlinking: a competing process may have replaced it.
            try:
                if lock_path.read_text(encoding="utf-8") == existing:
                    lock_path.unlink()
            except FileNotFoundError:
                pass
    else:
        raise CollectorLoopAlreadyRunning(f"Could not acquire Collector loop lock: {lock_path}")

    try:
        yield
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            if lock_path.read_text(encoding="utf-8") == encoded:
                lock_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.exception("Could not remove Collector process lock %s", lock_path)


def cmd_loop() -> None:
    cfg = load_collector_config()
    try:
        with _collector_loop_process_lock():
            _cmd_loop(cfg)
    except CollectorLoopAlreadyRunning as exc:
        ui.error(str(exc))
        # A zero exit code made launch_all.bat close the window silently, hiding
        # the lock conflict and making it look as though Collector had crashed.
        raise SystemExit(2) from exc


def _cmd_loop(cfg: dict[str, Any]) -> None:
    poll = cfg.get("poll") or {}
    try:
        fail_warn = max(1, int(3 if poll.get("max_consecutive_failures_warn") is None else poll.get("max_consecutive_failures_warn")))
    except (TypeError, ValueError, OverflowError):
        fail_warn = 3
    # The daemon has one global wall-clock cadence. Per-series freshness
    # thresholds may differ, but a single panel must never move the whole
    # collector loop onto an odd-minute phase.
    series_list = _enabled_series(cfg)
    if not series_list:
        raise ValueError("Collector Registry has no enabled series to initialize")
    # Establish every configured points table before publishing the starting
    # heartbeat or allowing Core to attach to the shared Bus.
    _ensure_registry_bus_tables(cfg)
    primary = series_list[0]
    sched = SeriesSchedule.from_cfg(cfg)

    events = _events(cfg)
    if _policy(cfg).get("log_loop_lifecycle", True):
        _safe_emit(events, 
            "info",
            "loop_start",
            (
                f"grid phase_mod={sched.phase_minute_mod} "
                f"delay={sched.collect_delay_seconds}s "
                f"expected_lag={sched.expected_lag_seconds}s"
            ),
        )

    ui.header("COLLECTOR LOOP")
    ui.kv_table("Schedule (Iran)", [
        ("Source sample grid", ":01:00/:03:00/:05:00/... (epoch phase=60s mod 120s)"),
        ("Poll wall-clock", f"even minute + {sched.collect_delay_seconds:02d}s (phase_minute_mod={sched.phase_minute_mod})"),
        ("Expected lag", f"{sched.expected_lag_seconds}s (~{sched.expected_lag_seconds/60:.0f} min)"),
        ("Retry if lag >=", f"{_retry_lag_threshold(cfg, primary):.0f}s"),
        ("Stale warn >", f"{sched.stale_warn_seconds():.0f}s"),
        ("Stale error >", f"{sched.stale_error_seconds():.0f}s"),
        ("Next collect", describe_next_collect(sched)),
        ("Now", iran_now().strftime("%Y-%m-%d %H:%M:%S IRAN")),
    ])
    ui.dim("Aligned to Iran wall clock — not random UTC offset")
    ui.dim("Ctrl+C to stop")

    runtime_cfg = cfg.get("runtime") or {}
    try:
        heartbeat_interval = max(1, int(runtime_cfg.get("heartbeat_interval_seconds") or 10))
    except (TypeError, ValueError):
        heartbeat_interval = 10

    started_utc = _utc_stamp()
    heartbeat_state: dict[str, Any] = {
        "pid": os.getpid(),
        "hostname": socket.gethostname(),
        "status": "starting",
        "phase": "aligning",
        "started_at_utc": started_utc,
        "stopped_at_utc": None,
        "cycle_count": 0,
        "enabled_series_count": len(series_list),
        "schedule_interval_seconds": int((cfg.get("poll") or {}).get("interval_seconds") or 120),
        "heartbeat_interval_seconds": heartbeat_interval,
        "consecutive_failures": 0,
        "last_cycle_started_utc": None,
        "last_cycle_finished_utc": None,
        "last_cycle_result": None,
        "last_cycle_counts": None,
        "last_error": None,
        "next_collect_at_iran": describe_next_collect(sched),
    }
    heartbeat_lock = threading.Lock()
    heartbeat_stop = threading.Event()
    try:
        _publish_heartbeat(cfg, heartbeat_state, heartbeat_lock)
    except Exception:
        logger.exception("Could not create initial collector heartbeat")
    heartbeat_thread = threading.Thread(
        target=_heartbeat_worker,
        args=(heartbeat_stop, heartbeat_interval, cfg, heartbeat_state, heartbeat_lock),
        name="collector-heartbeat",
        daemon=True,
    )
    heartbeat_thread.start()

    consecutive_fail = 0
    last_issue_fp: tuple | None = None
    try:
        # Keep initial alignment inside the heartbeat cleanup scope. Ctrl+C
        # during this wait must publish a final stopped heartbeat and join the
        # heartbeat thread, just like a stop during a regular cycle.
        first_collect_at = next_collect_at(sched, safety_margin_seconds=0.0)
        scheduled_cycle_at_iran = first_collect_at.strftime("%Y-%m-%d %H:%M:%S IRAN")
        wait0 = max(0.0, (first_collect_at - iran_now()).total_seconds())
        if wait0 > 0.05:
            ui.info(f"Aligning to grid — first collect at {scheduled_cycle_at_iran}")
            ui.sleep_with_countdown(wait0, label="Align to grid")

        while True:
            utc_s, iran_s = now_pair()
            cycle_started = _utc_stamp()
            with heartbeat_lock:
                heartbeat_state["cycle_count"] += 1
                cycle_no = int(heartbeat_state["cycle_count"])
                heartbeat_state["status"] = "running"
                heartbeat_state["phase"] = "collecting"
                heartbeat_state["last_cycle_started_utc"] = cycle_started
                heartbeat_state["last_error"] = None
                heartbeat_state["next_collect_at_iran"] = describe_next_collect(sched)
            try:
                _publish_heartbeat(cfg, heartbeat_state, heartbeat_lock)
            except Exception:
                logger.exception("Could not publish collector cycle-start heartbeat")

            # One compact status line while collecting starts (collection itself still uses live progress).
            ui.status_line(
                f"COLLECT cycle={cycle_no}  planned={scheduled_cycle_at_iran}  started={iran_s}  ·  running panels…"
            )
            try:
                cycle_summary = cmd_once(with_retry=True, quiet=True, ensure_registry=False)
                cycle_finished_iran = fmt_iran(time.time_ns() // 1_000_000) + " IRAN"
                consecutive_fail = 0
                has_panel_failures = bool(cycle_summary.get("failed", 0))
                cycle_result = "partial" if has_panel_failures else "success"
                cycle_status = "degraded" if has_panel_failures else "running"
                # Compact one-line cycle result (no scroll spam).
                ui.end_status_line()
                ui.status_line(
                    f"COLLECT cycle={cycle_no}  started={iran_s}  finished={cycle_finished_iran}  "
                    f"ok={cycle_summary.get('collected', 0)}/{cycle_summary.get('total', 0)}  "
                    f"new={cycle_summary.get('new_points', 0)}  "
                    f"dup={cycle_summary.get('duplicates', 0)}  "
                    f"fail={cycle_summary.get('failed', 0)}  "
                    f"warn={cycle_summary.get('warnings', 0)}  "
                    f"in {cycle_summary.get('duration_seconds', 0)}s"
                )
                # Expand failure list only when the issue set changes.
                fail_rows = [
                    r for r in (cycle_summary.get("results") or [])
                    if str(r.get("final_state") or r.get("status") or "").upper() in {
                        "FAILED", "CIRCUIT OPEN", "INVALID QUERY", "QUEUE TIMEOUT", "RETRY EXHAUSTED", "STALE ERROR"
                    } or r.get("status") == "failed"
                ]
                issue_fp = tuple(sorted(
                    (str(r.get("series_id") or ""), str(r.get("final_state") or r.get("status") or ""), str(r.get("error") or "")[:80])
                    for r in fail_rows
                ))
                if fail_rows and issue_fp != last_issue_fp:
                    ui.end_status_line()
                    ui.warn(f"Panel issues this cycle ({len(fail_rows)}):")
                    for r in fail_rows[:30]:
                        ui.error(
                            f"{r.get('series_id') or r.get('progress_id')}  "
                            f"[{r.get('final_state') or r.get('status')}]  "
                            f"{r.get('error') or (r.get('last_result') or {}).get('detail') or ''}"
                        )
                    last_issue_fp = issue_fp
                elif not fail_rows:
                    last_issue_fp = None
                _update_heartbeat_state(
                    heartbeat_state, heartbeat_lock,
                    last_cycle_result=cycle_result,
                    last_cycle_counts={
                        "total": cycle_summary.get("total", 0),
                        "collected": cycle_summary.get("collected", 0),
                        "failed": cycle_summary.get("failed", 0),
                        "new_points": cycle_summary.get("new_points", 0),
                        "duplicates": cycle_summary.get("duplicates", 0),
                        "warnings": cycle_summary.get("warnings", 0),
                        "duration_seconds": cycle_summary.get("duration_seconds", 0),
                    },
                    consecutive_failures=0,
                    last_error=(f"{cycle_summary.get('failed')} panel(s) failed or were rejected" if has_panel_failures else None),
                    status=cycle_status,
                )
            except SystemExit as exc:
                consecutive_fail += 1
                _update_heartbeat_state(
                    heartbeat_state, heartbeat_lock,
                    last_cycle_result="failed",
                    consecutive_failures=consecutive_fail,
                    last_error=f"Collection cycle exited with code {exc.code}"[:400],
                    status="degraded" if consecutive_fail >= fail_warn else "running",
                )
                if consecutive_fail >= fail_warn:
                    _safe_emit(events, 
                        "error",
                        "consecutive_fail",
                        f"{consecutive_fail} consecutive failed cycles",
                        detail={"count": consecutive_fail},
                    )
                    ui.error(f"consecutive failures: {consecutive_fail}")
            except Exception as exc:
                consecutive_fail += 1
                _update_heartbeat_state(
                    heartbeat_state, heartbeat_lock,
                    last_cycle_result="failed",
                    consecutive_failures=consecutive_fail,
                    last_error=f"{type(exc).__name__}: {exc}"[:400],
                    status="degraded" if consecutive_fail >= fail_warn else "running",
                )
                ui.error(f"cycle error: {exc}")
                _safe_emit(events, "error", "cycle_error", str(exc))
                logger.exception("cycle error")

            # Move only acknowledged raw Bus rows older than the six-hour live window.
            # Archive failures are isolated from collection and retried on the next cycle.
            try:
                archive_result = run_raw_archive_if_due(cfg)
                if archive_result.get("status") == "success":
                    logger.info(
                        "Raw archive status=success rows_copied=%s rows_deleted=%s tables=%s",
                        archive_result.get("rows_copied"),
                        archive_result.get("rows_deleted"),
                        archive_result.get("tables_processed"),
                    )
            except Exception:
                logger.exception("Raw Collector archive cycle failed; live collection will continue")

            finished_utc = _utc_stamp()
            next_cycle_at = next_collect_at(sched)
            scheduled_cycle_at_iran = next_cycle_at.strftime("%Y-%m-%d %H:%M:%S IRAN")
            _update_heartbeat_state(
                heartbeat_state, heartbeat_lock,
                phase="waiting",
                last_cycle_finished_utc=finished_utc,
                next_collect_at_iran=scheduled_cycle_at_iran,
            )
            try:
                _publish_heartbeat(cfg, heartbeat_state, heartbeat_lock)
            except Exception:
                logger.exception("Could not publish collector cycle-end heartbeat")

            sleep_for = max(0.0, (next_cycle_at - iran_now()).total_seconds())
            ui.end_status_line()
            ui.sleep_with_countdown(
                sleep_for,
                label=f"Next collect {scheduled_cycle_at_iran} |",
            )
    except KeyboardInterrupt:
        if _policy(cfg).get("log_loop_lifecycle", True):
            _safe_emit(events, "info", "loop_stop", "stopped by user (Ctrl+C)")
        ui.warn("Loop stopped by user")
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join()
        _update_heartbeat_state(
            heartbeat_state, heartbeat_lock,
            status="stopped",
            phase="stopped",
            stopped_at_utc=_utc_stamp(),
            next_collect_at_iran=None,
        )
        try:
            _publish_heartbeat(cfg, heartbeat_state, heartbeat_lock)
        except Exception:
            logger.exception("Could not publish final collector heartbeat")


def cmd_recent(n: int = 15) -> None:
    n = int(n)
    if n < 1:
        raise ValueError("recent limit must be a positive integer")
    cfg = load_collector_config()
    ui.points_table(_bus(cfg).recent(n))


def cmd_events(n: int = 40) -> None:
    n = int(n)
    if n < 1:
        raise ValueError("events limit must be a positive integer")
    cfg = load_collector_config()
    ev = _events(cfg)
    ui.header("COLLECTOR EVENTS")
    ui.dim("Policy: success collects are silent; only real issues are stored")
    by_type = ev.count_by_type(15)
    if by_type:
        ui.kv_table("Event counts", [(t, c) for t, c in by_type])
    ui.events_table(ev.recent(n))


def main_menu() -> None:
    ui.menu_panel([
        ("1", "Init bus"),
        ("2", "Status"),
        ("3", "Ping Grafana (all endpoints)"),
        ("4", "Collect once"),
        ("5", "Collect loop (daemon)"),
        ("6", "Recent points"),
        ("7", "Recent events"),
        ("0", "Exit"),
    ])
    choice = input("  Select: ").strip()
    actions = {
        "1": cmd_init,
        "2": cmd_status,
        "3": cmd_ping,
        "4": cmd_once,
        "5": cmd_loop,
        "6": cmd_recent,
        "7": cmd_events,
    }
    if choice in actions:
        actions[choice]()
    elif choice in ("0", "q", "Q"):
        ui.dim("Bye.")
    else:
        ui.error("Invalid option.")
