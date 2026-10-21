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
    """Build an operator-friendly catalog from enabled Collector axes plus Core overrides."""
    ops = core_cfg.get("ops_monitor") or {}
    bus_cfg = core_cfg.get("bus") or {}
    default_interval = max(30, int((core_cfg.get("time") or {}).get("slot_minutes", 2) * 60 or 120))
    default_lag = max(0.0, float(ops.get("expected_lag_seconds", 300) or 0))
    auto = bool(ops.get("auto_discover_collector_series", True))
    catalog: dict[str, dict[str, Any]] = {}
    series_overrides = ops.get("series_overrides") or {}
    if auto:
        for item in _load_collector_series():
            sid = str(item.get("series_id") or "").strip()
            if not sid:
                continue
            if "WAF_POLICY" in sid.upper():
                continue
            schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
            override = series_overrides.get(sid) if isinstance(series_overrides, dict) else {}
            override = override if isinstance(override, dict) else {}
            interval = override.get("interval_seconds", schedule.get("slot_seconds") or default_interval)
            expected_lag = override.get("expected_lag_seconds", schedule.get("expected_lag_seconds", default_lag))
            catalog[sid] = {
                "series_id": sid,
                "bus_table": str(item.get("bus_table") or bus_cfg.get("table") or "points"),
                "interval_seconds": max(30, int(interval or default_interval)),
                "expected_lag_seconds": max(0.0, float(expected_lag or 0)),
                "panel_title": str(item.get("panel_title") or item.get("axis_name") or sid),
                "axis_name": str(item.get("axis_name") or ""),
                "panel_id": item.get("panel_id"),
                "itemid": str(item.get("itemid") or ""),
                "dashboard_uid": str(item.get("dashboard_uid") or ""),
                "dashboard_url": str(item.get("dashboard_url") or ""),
                "query_file": str(item.get("query_file") or ""),
                "endpoint": str(item.get("endpoint") or ""),
                "enabled": True,
                "priority": int(item.get("priority") or 100),
            }
    # Explicit Core entries are kept for non-Collector series and may add display metadata.
    for sid, sc in (core_cfg.get("series") or {}).items():
        if not isinstance(sc, dict):
            continue
        if sc.get("enabled", True) is False and sid not in catalog:
            continue
        if sid in catalog:
            for key in (
                "panel_title", "axis_name", "panel_id", "itemid",
                "dashboard_uid", "dashboard_url", "query_file", "endpoint",
            ):
                if sc.get(key) is not None:
                    catalog[sid][key] = sc[key]
            continue
        override = series_overrides.get(sid) if isinstance(series_overrides, dict) else {}
        override = override if isinstance(override, dict) else {}
        interval = override.get("interval_seconds", sc.get("interval_seconds") or default_interval)
        expected_lag = override.get("expected_lag_seconds", sc.get("expected_lag_seconds", default_lag))
        catalog[sid] = {
            "series_id": sid,
            "bus_table": str(sc.get("bus_table") or bus_cfg.get("table") or "points"),
            "interval_seconds": max(30, int(interval or default_interval)),
            "expected_lag_seconds": max(0.0, float(expected_lag or 0)),
            "panel_title": str(sc.get("panel_title") or sc.get("axis_name") or sid),
            "axis_name": str(sc.get("axis_name") or ""),
            "panel_id": sc.get("panel_id"),
            "itemid": str(sc.get("itemid") or ""),
            "dashboard_uid": str(sc.get("dashboard_uid") or ""),
            "dashboard_url": str(sc.get("dashboard_url") or ""),
            "query_file": str(sc.get("query_file") or ""),
            "endpoint": str(sc.get("endpoint") or ""),
            "enabled": True,
            "priority": 100,
        }
    return sorted(catalog.values(), key=lambda item: (int(item.get("priority") or 100), item["series_id"]))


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
        try:
            self.ops.load_states(self.alerts.load_ops_states())
        except Exception as exc:
            # Persisted monitor state is helpful, but corrupt state must not prevent Core startup.
            print(f"WARN: operational monitor state could not be restored: {exc}")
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
            "baseline_errors": 0,
            "silence_checks": 0,
            "silence_errors": 0,
            "monitored_series": len(self._catalog),
        }
        catalog_by_id = {str(item["series_id"]): item for item in self._catalog}
        done: list[tuple[str, int]] = []
        pending_ops_actions: list[dict[str, Any]] = []
        ops_initial_states: dict[str, dict[str, Any] | None] = {}
        ops_touched: set[str] = set()

        for point in pending:
            sid = str(point["series_id"])
            table = str(point.get("_table") or self.bus.table)
            try:
                # Operational monitoring is primary and baseline-independent.
                meta = catalog_by_id.get(sid, {"series_id": sid, "panel_title": sid})
                state_before = self.ops.snapshot(sid)
                actions = self.ops.on_point(
                    sid,
                    int(point["timestamp_ms"]),
                    float(point["value"]),
                    interval_seconds=float(meta.get("interval_seconds") or 120),
                    context=meta,
                )

                # Baseline detectors remain optional and isolated. A missing or
                # temporarily unreadable baseline must not block primary ops checks
                # or starve the oldest row in its Collector table.
                sc = series_config(self.cfg, sid)
                if sc is not None and (self.cfg.get("baseline_detect") or {}).get("enabled", True):
                    if sc.get("alert_policy", {}).get("enabled", True):
                        try:
                            result = process_point(
                                point, sc, self.baseline, self.detections, self.alerts
                            )
                            if str(result.get("label", "")).startswith("ANOMALY"):
                                stats["baseline_anomalies"] += 1
                        except Exception as exc:
                            stats["baseline_errors"] += 1
                            print(f"WARN: baseline detector failed for {sid}; operational monitor completed: {exc}")
                else:
                    stats["skipped_series"] += 1

                # Collect operational transitions for a single atomic DB commit
                # after this bounded batch; this avoids opening SQLite per point.
                ops_initial_states.setdefault(sid, state_before)
                ops_touched.add(sid)
                pending_ops_actions.extend(actions)
                done.append((table, int(point["id"])))
                stats["processed"] += 1
            except Exception as exc:
                self.ops.restore(sid, state_before if "state_before" in locals() else None)
                stats["errors"] += 1
                print(f"WARN: Core point processing failed for {sid}: {type(exc).__name__}: {exc}")
                continue

        if ops_touched:
            try:
                state_updates = {sid: self.ops.state_payload(sid) for sid in ops_touched}
                counts = apply_ops_actions(
                    self.alerts, pending_ops_actions, state_updates=state_updates
                )
                stats["ops_actions"] += sum(counts.values())
            except Exception as exc:
                # Never acknowledge bus rows if operational state/transitions did not
                # persist. Replaying the bounded batch is safe because timestamps and
                # detector keys are idempotent.
                for sid, snapshot in ops_initial_states.items():
                    self.ops.restore(sid, snapshot)
                stats["errors"] += max(1, len(done))
                stats["ops_persist_errors"] = 1
                print(f"WARN: operational batch was not persisted; bus rows will retry: {type(exc).__name__}: {exc}")
                done = []
                stats["processed"] = 0

        self.bus.mark_processed_grouped(done)

        # 3) Sweep every monitored series in one read pass per bus table, then
        # persist all silence transitions and states in one atomic write.
        now_ms = int(time.time() * 1000)
        table_series: dict[str, list[str]] = {}
        for item in self._catalog:
            table_series.setdefault(str(item.get("bus_table") or "points"), []).append(str(item["series_id"]))
        latest_read_ok = True
        try:
            latest_by_series = self.bus.latest_points(table_series)
        except Exception as exc:
            # A database-read failure is not evidence that every series has no
            # data. Skip this sweep rather than emit mass false MISSING alerts.
            latest_by_series = {}
            latest_read_ok = False
            stats["errors"] += 1
            stats["silence_errors"] += len(self._catalog)
            print(f"WARN: latest bus state could not be read for silence sweep: {type(exc).__name__}: {exc}")

        silence_actions: list[dict[str, Any]] = []
        silence_initial_states: dict[str, dict[str, Any] | None] = {}
        silence_touched: set[str] = set()
        for item in (self._catalog if latest_read_ok else []):
            sid = str(item["series_id"])
            table = str(item.get("bus_table") or "points")
            interval = float(item.get("interval_seconds") or 120)
            state_before = self.ops.snapshot(sid)
            try:
                latest = latest_by_series.get((table, sid))
                last_ts = int(latest["timestamp_ms"]) if latest else None
                actions = self.ops.evaluate_silence(
                    sid,
                    last_ts,
                    now_ms=now_ms,
                    interval_seconds=interval,
                    expected_lag_seconds=float(item.get("expected_lag_seconds") or 0),
                    context=item,
                )
                silence_initial_states.setdefault(sid, state_before)
                silence_touched.add(sid)
                silence_actions.extend(actions)
                stats["silence_checks"] += 1
            except Exception as exc:
                self.ops.restore(sid, state_before)
                stats["silence_errors"] += 1
                stats["errors"] += 1
                print(f"WARN: silence monitor failed for {sid}: {type(exc).__name__}: {exc}")
                continue

        if silence_touched:
            try:
                state_updates = {sid: self.ops.state_payload(sid) for sid in silence_touched}
                counts = apply_ops_actions(
                    self.alerts, silence_actions, state_updates=state_updates
                )
                stats["ops_actions"] += sum(counts.values())
            except Exception as exc:
                for sid, snapshot in silence_initial_states.items():
                    self.ops.restore(sid, snapshot)
                stats["silence_errors"] += len(silence_touched)
                stats["errors"] += len(silence_touched)
                print(f"WARN: silence states/transitions were not persisted: {type(exc).__name__}: {exc}")

        try:
            stats["bus"] = self.bus.stats_many(tables)
        except Exception as exc:
            stats["bus"] = {"pending": -1, "total": -1, "processed": -1}
            stats["errors"] += 1
            print(f"WARN: Core bus statistics unavailable: {exc}")
        open_rows = self.alerts.open_alerts(5000)
        stats["open_alerts"] = len(open_rows)
        stats["open_critical"] = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "critical")
        stats["open_warning"] = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "warning")
        # Back-compat key used by older CLI printers
        stats["anomalies"] = int(stats.get("baseline_anomalies") or 0) + int(stats.get("ops_actions") or 0)
        try:
            from core.reports import write_core_cycle_report
            stats["report_path"] = str(write_core_cycle_report(self.cfg, self.alerts, stats) or "")
        except Exception as exc:
            stats["report_path"] = None
            print(f"WARN: core report write failed: {type(exc).__name__}: {exc}")

        return stats

    def run_loop(self) -> None:
        while True:
            started = time.monotonic()
            try:
                stats = self.run_once()
                bus = stats.get("bus") or {}
                print(
                    "CORE CYCLE | "
                    f"fetched={stats.get('fetched', 0)} "
                    f"processed={stats.get('processed', 0)} "
                    f"ops_actions={stats.get('ops_actions', 0)} "
                    f"baseline_anom={stats.get('baseline_anomalies', 0)} "
                    f"baseline_errors={stats.get('baseline_errors', 0)} "
                    f"pending={bus.get('pending', '?')} "
                    f"open_alerts={stats.get('open_alerts', 0)} "
                    f"series={stats.get('monitored_series', 0)} "
                    f"errors={stats.get('errors', 0)}"
                )
            except KeyboardInterrupt:
                print("\nCore loop stopped.")
                return
            except Exception as exc:
                # An unexpected cycle-level exception must not kill the long-running process.
                print(f"CORE CYCLE ERROR: {type(exc).__name__}: {exc}")
            elapsed = time.monotonic() - started
            time.sleep(max(0.5, self.poll_seconds - elapsed))
