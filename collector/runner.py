"""
Collector runner — Grafana Basic Auth → extract last point → SQLite bus.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collector.bus import PointBus
from collector.config_loader import load_collector_config, resolve_bus_path
from collector.extract import ExtractError, extract_last_point
from collector.grafana_client import GrafanaClient, GrafanaClientError
from collector.schema import TrafficPoint
from src.colors import info, ok, warn, err, title, dim
from src.utils import setup_logger

logger = setup_logger("collector")


def _enabled_series(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (cfg.get("series") or []) if s.get("enabled")]


def _bus(cfg: dict[str, Any]) -> PointBus:
    return PointBus(
        resolve_bus_path(cfg),
        table=cfg.get("bus", {}).get("table", "points"),
    )


def _client(cfg: dict[str, Any]) -> GrafanaClient:
    return GrafanaClient.from_config(cfg.get("grafana") or {})


def _print_status(bus: PointBus, cfg: dict[str, Any]) -> None:
    st = bus.stats()
    g = cfg.get("grafana") or {}
    print()
    print(title("  COLLECTOR STATUS"))
    print(dim("  " + "─" * 52))
    print(f"  Grafana URL     : {g.get('base_url')}")
    print(f"  Auth mode       : {g.get('auth_mode', 'basic')}")
    print(f"  Bus total       : {st['total']}")
    print(f"  Bus pending     : {st['pending']}")
    print(f"  Bus processed   : {st['processed']}")
    series = _enabled_series(cfg)
    print(f"  Series enabled  : {len(series)}")
    for s in series:
        print(dim(f"    - {s.get('series_id')}  query={s.get('query_file')}"))
    poll = cfg.get("poll") or {}
    print(dim("  " + "─" * 52))
    print(f"  Interval        : {poll.get('interval_seconds', 120)}s")
    print(f"  Slot offset     : {poll.get('slot_offset_seconds', 45)}s")
    print(f"  Retry           : {poll.get('retry_count', 4)} x {poll.get('retry_delay_seconds', 15)}s")
    print()


def cmd_init() -> None:
    cfg = load_collector_config()
    path = resolve_bus_path(cfg)
    bus = PointBus(path, table=cfg.get("bus", {}).get("table", "points"))
    print(ok(f"  Bus ready: {path}"))
    _print_status(bus, cfg)


def cmd_status() -> None:
    cfg = load_collector_config()
    bus = _bus(cfg)
    _print_status(bus, cfg)
    recent = bus.recent(8)
    if recent:
        print(title("  RECENT POINTS (newest first)"))
        print(dim("  " + "─" * 72))
        for r in recent:
            flag = "PEND" if not r.get("processed") else "DONE"
            print(
                f"  [{flag}] {r.get('series_id')}  ts={r.get('timestamp_ms')}  "
                f"value={r.get('value')}  id={r.get('id')}"
            )
        print()


def cmd_ping() -> None:
    cfg = load_collector_config()
    try:
        client = _client(cfg)
        org = client.ping()
        print(ok(f"  Auth OK — org: {org.get('name')} (id={org.get('id')})"))
    except GrafanaClientError as e:
        print(err(f"  Auth/ping failed: {e}"))
        logger.error("ping failed: %s", e)


def _collect_series_once(
    client: GrafanaClient,
    bus: PointBus,
    series: dict[str, Any],
) -> dict[str, Any]:
    series_id = series["series_id"]
    query_file = series.get("query_file")
    if not query_file:
        raise GrafanaClientError(f"{series_id}: query_file missing")

    body = GrafanaClient.load_query_file(Path(query_file))
    payload = client.query(body)
    ts, val = extract_last_point(
        payload,
        time_field_names=series.get("time_field_names") or ["clock*1000", "time"],
        value_field_names=series.get("value_field_names") or ["value"],
    )
    point = TrafficPoint(
        series_id=series_id,
        timestamp_ms=ts,
        value=val,
        source="grafana_ds_query",
    )
    inserted = bus.publish(point)
    return {
        "series_id": series_id,
        "timestamp_ms": ts,
        "value": val,
        "inserted": inserted,
    }


def cmd_once(with_retry: bool = True) -> None:
    cfg = load_collector_config()
    poll = cfg.get("poll") or {}
    retries = int(poll.get("retry_count") or 1) if with_retry else 1
    delay = float(poll.get("retry_delay_seconds") or 15)
    series_list = _enabled_series(cfg)
    if not series_list:
        print(err("  No enabled series in config/collector.json"))
        return

    print(title("  COLLECT ONCE"))
    try:
        client = _client(cfg)
    except GrafanaClientError as e:
        print(err(f"  {e}"))
        return

    bus = _bus(cfg)
    any_ok = False

    for series in series_list:
        sid = series.get("series_id")
        last_err = None
        for attempt in range(1, retries + 1):
            try:
                result = _collect_series_once(client, bus, series)
                any_ok = True
                tag = "NEW" if result["inserted"] else "DUP"
                print(
                    ok(
                        f"  [{tag}] {result['series_id']}  "
                        f"ts={result['timestamp_ms']}  value={result['value']}"
                    )
                )
                logger.info(
                    "collect %s ts=%s value=%s inserted=%s",
                    result["series_id"],
                    result["timestamp_ms"],
                    result["value"],
                    result["inserted"],
                )
                last_err = None
                break
            except (GrafanaClientError, ExtractError) as e:
                last_err = e
                print(warn(f"  attempt {attempt}/{retries} {sid}: {e}"))
                logger.warning("collect attempt failed %s: %s", sid, e)
                if attempt < retries:
                    time.sleep(delay)
        if last_err is not None:
            print(err(f"  FAILED {sid}: {last_err}"))

    st = bus.stats()
    print(dim(f"  bus pending={st['pending']} total={st['total']}"))
    if not any_ok:
        raise SystemExit(1)


def _seconds_until_next_slot(offset_seconds: int, interval_seconds: int) -> float:
    """Sleep until next aligned boundary + offset (UTC-based wall clock)."""
    now = time.time()
    interval = max(1, int(interval_seconds))
    offset = max(0, int(offset_seconds))
    # next multiple of interval from epoch, then + offset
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

    print(title("  COLLECTOR LOOP"))
    print(dim(f"  interval={interval}s  offset={offset}s  Ctrl+C to stop"))
    print()

    while True:
        started = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(info(f"  ── cycle {started} ──"))
        try:
            cmd_once(with_retry=True)
        except SystemExit:
            pass
        except Exception as e:
            print(err(f"  cycle error: {e}"))
            logger.exception("cycle error")
        sleep_for = _seconds_until_next_slot(offset, interval)
        print(dim(f"  sleep {sleep_for:.0f}s until next slot"))
        time.sleep(sleep_for)


def cmd_recent(n: int = 15) -> None:
    cfg = load_collector_config()
    bus = _bus(cfg)
    rows = bus.recent(n)
    if not rows:
        print(warn("  Bus is empty."))
        return
    print(title(f"  LAST {len(rows)} POINTS"))
    print(dim("  " + "─" * 72))
    for r in rows:
        flag = "PEND" if not r.get("processed") else "DONE"
        print(
            f"  [{flag}] id={r.get('id')}  {r.get('series_id')}  "
            f"ts={r.get('timestamp_ms')}  value={r.get('value')}"
        )
    print()


def main_menu() -> None:
    print()
    print(title("  COLLECTOR"))
    print(dim("  " + "-" * 42))
    print(f"  {info('1.')} Init bus")
    print(f"  {info('2.')} Status")
    print(f"  {info('3.')} Ping Grafana (auth check)")
    print(f"  {info('4.')} Collect once")
    print(f"  {info('5.')} Collect loop (every ~2 min)")
    print(f"  {info('6.')} Show recent points")
    print(f"  {info('0.')} Exit")
    print(dim("  " + "-" * 42))
    choice = input("  Select: ").strip()
    if choice == "1":
        cmd_init()
    elif choice == "2":
        cmd_status()
    elif choice == "3":
        cmd_ping()
    elif choice == "4":
        cmd_once()
    elif choice == "5":
        cmd_loop()
    elif choice == "6":
        cmd_recent()
    elif choice in ("0", "q", "Q"):
        print(dim("  Bye."))
    else:
        print(err("  Invalid option."))
