
"""Core worker loop — consume bus, detect, alert, mark processed."""

from __future__ import annotations

import time
from typing import Any

from core.baseline_store import BaselineStore
from core.bus_consumer import BusConsumer
from core.config import load_core_config, resolve_path, series_config
from core.pipeline import process_point
from core.stores import AlertStore, DetectionStore


class CoreWorker:
    def __init__(self, cfg: dict[str, Any] | None = None):
        self.cfg = cfg or load_core_config()
        bus = self.cfg.get("bus") or {}
        bl = self.cfg.get("baseline") or {}
        stores = self.cfg.get("stores") or {}
        worker = self.cfg.get("worker") or {}

        self.batch_size = int(worker.get("batch_size") or bus.get("batch_size") or 50)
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

    def run_once(self) -> dict[str, Any]:
        pending = self.bus.fetch_pending(self.batch_size)
        stats = {
            "fetched": len(pending),
            "processed": 0,
            "skipped_series": 0,
            "anomalies": 0,
            "errors": 0,
        }
        done_ids: list[int] = []

        for point in pending:
            sid = str(point["series_id"])
            sc = series_config(self.cfg, sid)
            if sc is None:
                # unknown/disabled series — still mark processed to avoid queue jam
                done_ids.append(int(point["id"]))
                stats["skipped_series"] += 1
                continue
            try:
                result = process_point(
                    point, sc, self.baseline, self.detections, self.alerts
                )
                done_ids.append(int(point["id"]))
                stats["processed"] += 1
                if str(result.get("label", "")).startswith("ANOMALY"):
                    stats["anomalies"] += 1
            except Exception:
                stats["errors"] += 1
                # leave unprocessed for retry
                continue

        self.bus.mark_processed(done_ids)
        stats["bus"] = self.bus.stats()
        stats["open_alerts"] = len(self.alerts.open_alerts(20))
        return stats

    def run_loop(self) -> None:
        while True:
            self.run_once()
            time.sleep(self.poll_seconds)
