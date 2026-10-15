"""
Collector runner — infrastructure only (no Grafana yet).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from collector.bus import PointBus
from collector.config_loader import load_collector_config, resolve_bus_path
from collector.schema import TrafficPoint
from src.colors import info, ok, warn, err, title, dim
from src.utils import setup_logger

logger = setup_logger("collector")


def _print_status(bus: PointBus, cfg: dict) -> None:
    st = bus.stats()
    grafana_on = bool(cfg.get("grafana", {}).get("enabled"))
    print()
    print(title("  COLLECTOR STATUS"))
    print(dim("  " + "─" * 50))
    print(f"  Grafana enabled : {grafana_on}")
    print(f"  Bus total       : {st['total']}")
    print(f"  Bus pending     : {st['pending']}")
    print(f"  Bus processed   : {st['processed']}")
    series = cfg.get("series") or []
    enabled = [s for s in series if s.get("enabled")]
    print(f"  Series enabled  : {len(enabled)}")
    for s in enabled:
        print(dim(f"    - {s.get('series_id')} ({s.get('source')})"))
    poll = cfg.get("poll") or {}
    print(dim("  " + "─" * 50))
    print(f"  Interval        : {poll.get('interval_seconds', 120)}s")
    print(f"  Slot offset     : {poll.get('slot_offset_seconds', 45)}s")
    print(f"  Retry           : {poll.get('retry_count', 4)} x {poll.get('retry_delay_seconds', 15)}s")
    print()
    if not grafana_on:
        print(warn("  Grafana is disabled. Infrastructure only — no live scrape."))
        print(dim("  Next phase: wire Grafana panel → publish(TrafficPoint)."))
    print()


def cmd_status() -> None:
    cfg = load_collector_config()
    bus = PointBus(resolve_bus_path(cfg), table=cfg.get("bus", {}).get("table", "points"))
    _print_status(bus, cfg)


def cmd_init() -> None:
    """Create bus DB and folders."""
    cfg = load_collector_config()
    path = resolve_bus_path(cfg)
    bus = PointBus(path, table=cfg.get("bus", {}).get("table", "points"))
    print(ok(f"  Bus ready: {path}"))
    _print_status(bus, cfg)


def cmd_smoke() -> None:
    """
    Publish one synthetic point to verify bus write path.
    Does not call Grafana.
    """
    cfg = load_collector_config()
    bus = PointBus(resolve_bus_path(cfg), table=cfg.get("bus", {}).get("table", "points"))
    series = cfg.get("series") or []
    series_id = "SHAD_RUBIKA_TRAFFIC"
    for s in series:
        if s.get("enabled"):
            series_id = s["series_id"]
            break

    # Align to a fake 2-min slot end for smoke only
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    # quantize to 2 minutes
    slot_ms = 120_000
    ts = (now_ms // slot_ms) * slot_ms

    point = TrafficPoint(
        series_id=series_id,
        timestamp_ms=ts,
        value=0,
        source="smoke_test",
    )
    inserted = bus.publish(point)
    if inserted:
        print(ok(f"  Smoke point published: {series_id} ts={ts} value=0"))
    else:
        print(warn(f"  Smoke point already exists (duplicate): ts={ts}"))
    _print_status(bus, cfg)


def cmd_run_once_stub() -> None:
    """
    One collection cycle stub.
    Later: login Grafana → extract → publish.
    """
    cfg = load_collector_config()
    if cfg.get("grafana", {}).get("enabled"):
        print(err("  Grafana enabled in config but adapter is not implemented yet."))
        print(dim("  Set grafana.enabled=false until the next phase."))
        return
    print(title("  COLLECTOR RUN (stub)"))
    print(warn("  No Grafana adapter yet — nothing scraped."))
    print(dim("  Cycle would: wait slot_offset → fetch panel → publish to bus."))
    cmd_status()


def main_menu() -> None:
    print()
    print(title("  COLLECTOR"))
    print(dim("  " + "-" * 40))
    print(f"  {info('1.')} Init bus / folders")
    print(f"  {info('2.')} Status")
    print(f"  {info('3.')} Smoke publish (synthetic point)")
    print(f"  {info('4.')} Run once (stub — no Grafana)")
    print(f"  {info('0.')} Exit")
    print(dim("  " + "-" * 40))
    choice = input("  Select: ").strip()
    if choice == "1":
        cmd_init()
    elif choice == "2":
        cmd_status()
    elif choice == "3":
        cmd_smoke()
    elif choice == "4":
        cmd_run_once_stub()
    elif choice in ("0", "q", "Q"):
        print(dim("  Bye."))
    else:
        print(err("  Invalid option."))
