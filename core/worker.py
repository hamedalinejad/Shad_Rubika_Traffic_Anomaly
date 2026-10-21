"""Core worker loop — consume bus, operational monitor, optional baseline detect."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core.baseline_store import BaselineStore
from core.bus_consumer import BusConsumer
from core.config import load_core_config, resolve_path, series_config
from core.ops_monitor import OpsMonitor, apply_ops_actions
from core.pipeline import process_point
from core.stores import AlertStore, DetectionStore

ROOT = Path(__file__).resolve().parent.parent


def _load_collector_series() -> list[dict[str, Any]]:
    path = ROOT / "config" / "collector.json"
    if not path.is_file():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return []
    out = []
    for item in cfg.get("series") or []:
        if isinstance(item, dict) and item.get("enabled", True):
            out.append(item)
    return out


def _monitored_catalog(core_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Build series catalog: collector enabled series + core series map."""
    ops = core_cfg.get("ops_monitor") or {}
    auto = bool(ops.get("auto_discover_collector_series", True))
    catalog: dict[str, dict[str, Any]] = {}
    if auto:
        for item in _load_collector_series():
            sid = str(item.get("series_id") or "").strip()
            if not sid:
                continue
            catalog[sid] = {
                "series_id": sid,
                "bus_table": item.get("bus_table") or (core_cfg.get("bus") or {}).get("table") or "points",
                "interval_seconds": int(
                    (item.get("schedule") or {}).get("slot_seconds")
                    or (core_cfg.get("time") or {}).get("slot_minutes", 2) * 60
                    or 120
                ),
            }
    # explicit core series always included
    for sid, sc in (core_cfg.get("series") or {}).items():
        if not isinstance(sc, dict):
            continue
        if sc.get("enabled", True) is False and sid not in catalog:
            continue
        catalog.setdefault(
            sid,
            {
                "series_id": sid,
                "bus_table": sc.get("bus_table")
                or (core_cfg.get("bus") or {}).get("table")
                or "points",
                "interval_seconds": int(sc.get("interval_seconds") or 120),
            },
        )
    return list(catalog.values())


class CoreWorker:
    def __init__(self, cfg: dict[str, Any] | None = None):
        self.cfg = cfg or load_core_config()
        bus = self.cfg.get("bus") or {}
        bl = self.cfg.get("baseline") or {}
        stores = self.cfg.get("stores") or {}
        worker = self.cfg.get("worker") or {}

        self.batch_size = int(worker.get("batch_size") or bus.get("batch_size") or 200)
        self.poll_seconds = float(worker.get("poll_seconds") or 30)

        self.bus = BusConsumer(
            resolve_path(bus.get("sqlite_path", "data/bus/points.sqlite")),
            table=str(bus.get("table") or "points"),
        )
        self.baseline = BaselineStore(
            bl.get("path", "data/baseline/baseline_current.parquet"),
            bl.get("csv_fallback"),
        )
        self.detections = DetectionStore(
            resolve_path(stores.get("detections_sqlite", "data/core/detections.sqlite"))
        )
        self.alerts = AlertStore(
            resolve_path(stores.get("alerts_sqlite", "data/core/alerts.sqlite"))
        )
        self.ops = OpsMonitor.from_core_config(self.cfg)
        self._catalog = _monitored_catalog(self.cfg)

    def _tables(self) -> list[str]:
        tables = sorted({str(item.get("bus_table") or "points") for item in self._catalog})
        if not tables:
            tables = [self.bus.table]
        return tables

    def run_once(self) -> dict[str, Any]:
        self._catalog = _monitored_catalog(self.cfg)
        tables = self._tables()
        pending = self.bus.fetch_pending(self.batch_size, tables=tables)
        stats = {
            "fetched": len(pending),
            "processed": 0,
            "ops_actions": 0,
            "baseline_anomalies": 0,
            "skipped_series": 0,
            "errors": 0,
            "silence_checks": 0,
        }
        done: list[tuple[str, int]] = []

        for point in pending:
            sid = str(point["series_id"])
            table = str(point.get("_table") or self.bus.table)
            try:
                # 1) Operational rules (all series)
                actions = self.ops.on_point(sid, int(point["timestamp_ms"]), float(point["value"]))
                counts = apply_ops_actions(self.alerts, actions)
                stats["ops_actions"] += sum(counts.values())

                # 2) Optional baseline detectors (only if series configured in core.json)
                sc = series_config(self.cfg, sid)
                if sc is not None and (self.cfg.get("baseline_detect") or {}).get("enabled", True):
                    if sc.get("alert_policy", {}).get("enabled", True):
                        result = process_point(
                            point, sc, self.baseline, self.detections, self.alerts
                        )
                        if str(result.get("label", "")).startswith("ANOMALY"):
                            stats["baseline_anomalies"] += 1
                else:
                    stats["skipped_series"] += 1

                done.append((table, int(point["id"])))
                stats["processed"] += 1
            except Exception:
                stats["errors"] += 1
                continue

        self.bus.mark_processed_grouped(done)

        # 3) Silence / missing-data sweep across catalog
        now_ms = int(time.time() * 1000)
        for item in self._catalog:
            sid = str(item["series_id"])
            table = str(item.get("bus_table") or "points")
            interval = float(item.get("interval_seconds") or 120)
            latest = self.bus.latest_point(table, sid)
            last_ts = int(latest["timestamp_ms"]) if latest else None
            actions = self.ops.evaluate_silence(
                sid,
                last_ts,
                now_ms=now_ms,
                interval_seconds=interval,
            )
            counts = apply_ops_actions(self.alerts, actions)
            stats["ops_actions"] += sum(counts.values())
            stats["silence_checks"] += 1

        stats["bus"] = self.bus.stats()
        stats["open_alerts"] = len(self.alerts.open_alerts(50))
        stats["monitored_series"] = len(self._catalog)
        # Back-compat key used by older CLI printers
        stats["anomalies"] = int(stats.get("baseline_anomalies") or 0) + int(stats.get("ops_actions") or 0)
        return stats

    def run_loop(self) -> None:
        while True:
            self.run_once()
            time.sleep(self.poll_seconds)
