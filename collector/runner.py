"""
Collector runner — Grafana Basic Auth -> normalize ts -> SQLite bus + events.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collector.bus import PointBus
from collector.config_loader import load_collector_config, resolve_bus_path
from collector.events import EventStore
from collector.extract import ExtractError, extract_last_point
from collector.grafana_client import GrafanaClient, GrafanaClientError
from collector.schema import TrafficPoint
from collector.time_normalize import normalize_timestamp_ms
from collector import ui
from src.utils import setup_logger

logger = setup_logger("collector")


def _enabled_series(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (cfg.get("series") or []) if s.get("enabled")]


def _bus(cfg: dict[str, Any]) -> PointBus:
    return PointBus(
        resolve_bus_path(cfg),
        table=cfg.get("bus", {}).get("table", "points"),
    )


def _events(cfg: dict[str, Any]) -> EventStore:
    return EventStore(resolve_bus_path(cfg))


def _client(cfg: dict[str, Any]) -> GrafanaClient:
    return GrafanaClient.from_config(cfg.get("grafana") or {})


def cmd_init() -> None:
    cfg = load_collector_config()
    path = resolve_bus_path(cfg)
    bus = PointBus(path, table=cfg.get("bus", {}).get("table", "points"))
    ev = EventStore(path)
    ui.ok(f"Bus ready: {path}")
    ev.emit("info", "init", "Collector bus and event store initialized")
    cmd_status()


def cmd_status() -> None:
    cfg = load_collector_config()
    bus = _bus(cfg)
    ev = _events(cfg)
    st = bus.stats()
    g = cfg.get("grafana") or {}
    poll = cfg.get("poll") or {}
    series = _enabled_series(cfg)
    levels = ev.count_by_level()
    ui.header("COLLECTOR STATUS")
    ui.kv_table("Runtime", [
        ("Grafana URL", g.get("base_url")),
        ("Auth", g.get("auth_mode", "basic")),
        ("UI", "rich" if ui.has_rich() else "plain"),
        ("Bus total", st["total"]),
        ("Bus pending", st["pending"]),
        ("Bus processed", st["processed"]),
        ("Events error", levels.get("error", 0)),
        ("Events warn", levels.get("warn", 0)),
        ("Series on", len(series)),
        ("Interval", f"{poll.get('interval_seconds', 120)}s"),
        ("Offset", f"{poll.get('slot_offset_seconds', 45)}s"),
    ])
    for s in series:
        ui.dim(f"  series: {s.get('series_id')}  query={s.get('query_file')}")
    ui.points_table(bus.recent(5))


def cmd_ping() -> None:
    cfg = load_collector_config()
    ev = _events(cfg)
    try:
        client = _client(cfg)
        org = client.ping()
        msg = f"Auth OK - org={org.get('name')} id={org.get('id')}"
        ui.ok(msg)
        ev.emit("info", "ping_ok", msg)
    except GrafanaClientError as e:
        ui.error(str(e))
        ev.emit("error", "ping_fail", str(e))
        logger.error("ping failed: %s", e)


def _collect_series_once(
    client: GrafanaClient,
    bus: PointBus,
    events: EventStore,
    series: dict[str, Any],
    phase_sec: int,
) -> dict[str, Any]:
    series_id = series["series_id"]
    query_file = series.get("query_file")
    if not query_file:
        raise GrafanaClientError(f"{series_id}: query_file missing")

    body = GrafanaClient.load_query_file(Path(query_file))
    try:
        payload = client.query(body)
    except GrafanaClientError as e:
        events.emit("error", "query_fail", str(e), series_id=series_id)
        raise

    try:
        ts_raw, val = extract_last_point(
            payload,
            time_field_names=series.get("time_field_names") or ["clock*1000", "time"],
            value_field_names=series.get("value_field_names") or ["value"],
        )
    except ExtractError as e:
        events.emit("error", "extract_fail", str(e), series_id=series_id)
        raise

    norm = normalize_timestamp_ms(ts_raw, phase_sec=phase_sec)
    if norm.snapped:
        events.emit(
            "warn" if norm.offset_sec >= 5 else "info",
            "ts_snapped",
            f"timestamp snapped by {norm.offset_sec:.1f}s",
            series_id=series_id,
            detail={
                "original_ms": norm.original_ms,
                "normalized_ms": norm.normalized_ms,
                "offset_sec": norm.offset_sec,
            },
        )

    point = TrafficPoint(
        series_id=series_id,
        timestamp_ms=norm.normalized_ms,
        value=val,
        source="grafana_ds_query",
        original_timestamp_ms=norm.original_ms if norm.snapped else None,
        snapped=norm.snapped,
    )
    inserted = bus.publish(point)
    if not inserted:
        events.emit(
            "info",
            "duplicate_point",
            f"duplicate ts={point.timestamp_ms}",
            series_id=series_id,
            detail={"timestamp_ms": point.timestamp_ms, "value": point.value},
        )
    else:
        events.emit(
            "info",
            "point_collected",
            f"ts={point.timestamp_ms} value={point.value}",
            series_id=series_id,
            detail={
                "timestamp_ms": point.timestamp_ms,
                "value": point.value,
                "snapped": point.snapped,
            },
        )
    return {
        "series_id": series_id,
        "timestamp_ms": point.timestamp_ms,
        "value": point.value,
        "inserted": inserted,
        "snapped": point.snapped,
        "offset_sec": norm.offset_sec,
    }


def cmd_once(with_retry: bool = True) -> None:
    cfg = load_collector_config()
    poll = cfg.get("poll") or {}
    retries = int(poll.get("retry_count") or 1) if with_retry else 1
    delay = float(poll.get("retry_delay_seconds") or 15)
    phase_sec = int((cfg.get("time_grid") or {}).get("phase_sec", 60))
    series_list = _enabled_series(cfg)
    if not series_list:
        ui.error("No enabled series in config/collector.json")
        return

    ui.header("COLLECT ONCE")
    events = _events(cfg)
    try:
        client = _client(cfg)
    except GrafanaClientError as e:
        ui.error(str(e))
        events.emit("error", "auth_config", str(e))
        return

    bus = _bus(cfg)
    any_ok = False

    for series in series_list:
        sid = series.get("series_id")
        last_err = None
        for attempt in range(1, retries + 1):
            try:
                result = _collect_series_once(client, bus, events, series, phase_sec)
                any_ok = True
                tag = "NEW" if result["inserted"] else "DUP"
                snap = f"  snapped={result['offset_sec']:.1f}s" if result["snapped"] else ""
                ui.ok(
                    f"[{tag}] {result['series_id']}  ts={result['timestamp_ms']}  "
                    f"value={result['value']:,}{snap}"
                )
                logger.info(
                    "collect %s ts=%s value=%s inserted=%s snapped=%s",
                    result["series_id"],
                    result["timestamp_ms"],
                    result["value"],
                    result["inserted"],
                    result["snapped"],
                )
                last_err = None
                break
            except (GrafanaClientError, ExtractError) as e:
                last_err = e
                ui.warn(f"attempt {attempt}/{retries} {sid}: {e}")
                logger.warning("collect attempt failed %s: %s", sid, e)
                if attempt < retries:
                    time.sleep(delay)
            except Exception as e:
                last_err = e
                events.emit("error", "collect_exception", str(e), series_id=str(sid))
                ui.error(f"unexpected: {e}")
                logger.exception("unexpected collect error")
                break
        if last_err is not None:
            ui.error(f"FAILED {sid}: {last_err}")
            events.emit("error", "collect_failed", str(last_err), series_id=str(sid))

    st = bus.stats()
    ui.dim(f"bus pending={st['pending']} total={st['total']}")
    if not any_ok:
        raise SystemExit(1)


def _seconds_until_next_slot(offset_seconds: int, interval_seconds: int) -> float:
    now = time.time()
    interval = max(1, int(interval_seconds))
    offset = max(0, int(offset_seconds))
    slot = (int(now) // interval) * interval
    target = slot + offset
    if target <= now:
        target += interval
    return max(0.5, target - now)


def cmd_loop() -> None:
    cfg = load_collector_config()
    poll = cfg.get("poll") or {}
    interval = int(poll.get("interval_seconds") or 120)
    offset = int(poll.get("slot_offset_seconds") or 45)
    events = _events(cfg)
    events.emit("info", "loop_start", f"interval={interval}s offset={offset}s")

    ui.header("COLLECTOR LOOP")
    ui.dim(f"interval={interval}s  offset={offset}s  Ctrl+C to stop")
    ui.dim(f"UI engine: {'rich' if ui.has_rich() else 'plain'}")

    while True:
        started = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        ui.rule(f"cycle {started}")
        try:
            cmd_once(with_retry=True)
        except SystemExit:
            pass
        except Exception as e:
            ui.error(f"cycle error: {e}")
            events.emit("error", "cycle_error", str(e))
            logger.exception("cycle error")
        sleep_for = _seconds_until_next_slot(offset, interval)
        ui.dim(f"sleep {sleep_for:.0f}s until next slot")
        time.sleep(sleep_for)


def cmd_recent(n: int = 15) -> None:
    cfg = load_collector_config()
    ui.points_table(_bus(cfg).recent(n))


def cmd_events(n: int = 30) -> None:
    cfg = load_collector_config()
    ui.header("COLLECTOR EVENTS")
    ui.events_table(_events(cfg).recent(n))


def main_menu() -> None:
    ui.menu_panel([
        ("1", "Init bus"),
        ("2", "Status"),
        ("3", "Ping Grafana"),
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
