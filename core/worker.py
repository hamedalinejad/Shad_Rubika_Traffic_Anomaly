"""Core worker loop — consume bus, operational monitor, optional baseline detect."""

from __future__ import annotations

import errno
import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import get_ident
from typing import Any, Iterator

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
        with open(path, "r", encoding="utf-8") as handle:
            cfg = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Collector configuration is not valid JSON ({path}): {exc}") from exc
    except OSError as exc:
        raise RuntimeError(f"Collector configuration could not be read ({path}): {exc}") from exc
    if not isinstance(cfg, dict):
        raise ValueError(f"Collector configuration must be an object: {path}")
    raw_series = cfg.get("series") or []
    if not isinstance(raw_series, list):
        raise ValueError(f"Collector configuration series must be a list: {path}")
    out = []
    for item in raw_series:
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

        self.batch_size = max(1, int(worker.get("batch_size") or bus.get("batch_size") or 200))
        self.poll_seconds = max(0.5, float(worker.get("poll_seconds") or 30))
        self.max_processing_attempts = max(1, int(worker.get("max_processing_attempts") or 5))
        self._cycle_lock_depth = 0
        self._cycle_lock_owner_thread: int | None = None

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

    @staticmethod
    def _pid_is_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError as exc:
            return exc.errno != errno.ESRCH

    @contextmanager
    def _exclusive_cycle_lock(self) -> Iterator[None]:
        """Enforce one active writer for this database, with same-thread nesting."""
        owner_thread = get_ident()
        if self._cycle_lock_depth:
            if self._cycle_lock_owner_thread != owner_thread:
                raise RuntimeError(
                    "Concurrent threads may not call CoreWorker on the same instance."
                )
            self._cycle_lock_depth += 1
            try:
                yield
            finally:
                self._cycle_lock_depth -= 1
            return

        lock_path = self.alerts.db_path.with_name(self.alerts.db_path.name + ".cycle.lock")
        token = f"{os.getpid()}\\t{uuid.uuid4().hex}\\t{time.time():.6f}\\n"
        fd: int | None = None

        for _attempt in range(2):
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                try:
                    existing = lock_path.read_text(encoding="utf-8")
                    owner_pid = int(existing.split("\\t", 1)[0])
                except (OSError, ValueError, IndexError) as exc:
                    raise RuntimeError(
                        f"Core cycle lock is unreadable at {lock_path}; "
                        "inspect the file and remove it only after confirming no Core process is running"
                    ) from exc

                if self._pid_is_alive(owner_pid):
                    raise RuntimeError(
                        f"Another Core process is already active (PID {owner_pid}; lock {lock_path}). "
                        "Run only one Core loop against a given alerts database."
                    )

                try:
                    if lock_path.read_text(encoding="utf-8") == existing:
                        lock_path.unlink()
                except FileNotFoundError:
                    pass
        if fd is None:
            raise RuntimeError(f"Could not acquire Core writer lock: {lock_path}")

        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(token)
                handle.flush()
                os.fsync(handle.fileno())
            self._cycle_lock_depth = 1
            self._cycle_lock_owner_thread = owner_thread
            yield
        finally:
            self._cycle_lock_depth = 0
            self._cycle_lock_owner_thread = None
            try:
                if lock_path.read_text(encoding="utf-8") == token:
                    lock_path.unlink()
            except FileNotFoundError:
                pass

    @contextmanager
    def exclusive_service_lock(self) -> Iterator[None]:
        """Hold the writer lock for a long-running loop, not just one cycle."""
        with self._exclusive_cycle_lock():
            yield

    def run_once(self) -> dict[str, Any]:
        with self._exclusive_cycle_lock():
            return self._run_once_unlocked()

    def _run_once_unlocked(self) -> dict[str, Any]:
        cycle_started = time.monotonic()
        catalog_error: Exception | None = None
        try:
            # Collector config is refreshed each cycle, but an invalid transient
            # edit must not erase the last known-good monitoring catalog.
            self._catalog = _monitored_catalog(self.cfg)
        except Exception as exc:
            catalog_error = exc
        tables = self._tables()
        pending = self.bus.fetch_pending(self.batch_size, tables=tables)
        stats = {
            "fetched": len(pending),
            "processed": 0,
            "ops_actions": 0,
            "baseline_anomalies": 0,
            "skipped_series": 0,
            "errors": 0,
            "retrying_points": 0,
            "quarantined_points": 0,
            "baseline_errors": 0,
            "silence_checks": 0,
            "silence_errors": 0,
            "monitored_series": len(self._catalog),
        }
        if catalog_error is not None:
            stats["errors"] += 1
            stats["catalog_errors"] = 1
            print(
                "WARN: Collector/Core catalog refresh failed; continuing with last known-good catalog: "
                f"{type(catalog_error).__name__}: {catalog_error}"
            )

        try:
            if self.baseline.reload_if_changed():
                print("INFO: baseline file changed; refreshed indexed baseline.")
        except Exception as exc:
            stats["baseline_errors"] += 1
            print(
                f"WARN: baseline refresh failed; the last good index will be retained: "
                f"{type(exc).__name__}: {exc}"
            )

        catalog_by_id = {str(item["series_id"]): item for item in self._catalog}
        done: list[tuple[str, int]] = []
        recovered_points: list[tuple[str, int]] = []
        point_candidates: list[dict[str, Any]] = []
        ops_actions: list[dict[str, Any]] = []
        ops_state_updates: dict[str, dict[str, Any]] = {}
        initial_states: dict[str, dict[str, Any] | None] = {}

        def persist_failure(point: dict[str, Any], sid: str, table: str, error_text: str) -> None:
            try:
                failure = self.alerts.record_processing_failure(
                    table,
                    int(point["id"]),
                    sid,
                    error_text,
                    max_attempts=self.max_processing_attempts,
                )
                if failure["quarantined"]:
                    done.append((table, int(point["id"])))
                    stats["quarantined_points"] += 1
                    print(
                        f"ERROR: quarantined Core point table={table} id={point.get('id')} "
                        f"series={sid} attempts={failure['attempts']}: {error_text}"
                    )
                else:
                    stats["retrying_points"] += 1
                    print(
                        f"WARN: Core point processing failed for {sid} "
                        f"(attempt {failure['attempts']}/{failure['max_attempts']}): {error_text}"
                    )
            except Exception as ledger_exc:
                # If the retry ledger itself is unavailable, leave the source
                # point unacknowledged so the failure cannot be silently lost.
                print(
                    f"ERROR: point failure could not be persisted for table={table} "
                    f"id={point.get('id')}: {error_text}; retry-ledger error: {ledger_exc}"
                )

        # First pass: evaluate point rules in memory. Persist all resulting
        # transitions and final per-series states in one SQLite transaction below.
        # This prevents a batch of N points from causing N database connections
        # and commits for the primary all-series monitor.
        for point in pending:
            sid = str(point.get("series_id") or "")
            table = str(point.get("_table") or self.bus.table)
            row_snapshot = self.ops.snapshot(sid) if sid else None
            if sid:
                initial_states.setdefault(sid, row_snapshot)
            try:
                if not sid:
                    raise ValueError("point has no series_id")
                meta = catalog_by_id.get(sid, {"series_id": sid, "panel_title": sid})
                actions = self.ops.on_point(
                    sid,
                    int(point["timestamp_ms"]),
                    float(point["value"]),
                    interval_seconds=float(meta.get("interval_seconds") or 120),
                    context=meta,
                )
                payload = self.ops.state_payload(sid)
                ops_actions.extend(actions)
                ops_state_updates[sid] = payload
                point_candidates.append(point)
            except Exception as exc:
                if sid:
                    self.ops.restore(sid, row_snapshot)
                    if sid in ops_state_updates:
                        # Keep the successful earlier points of this series in the
                        # batch state; undo only the failed current row.
                        ops_state_updates[sid] = self.ops.state_payload(sid)
                stats["errors"] += 1
                persist_failure(point, sid or "<missing-series>", table, f"{type(exc).__name__}: {exc}")

        # Read latest observed point for every monitored series with one query per
        # bus table, then evaluate missing-data state without per-series DB reads.
        series_by_table: dict[str, list[str]] = {}
        for item in self._catalog:
            series_by_table.setdefault(
                str(item.get("bus_table") or "points"), []
            ).append(str(item["series_id"]))
        batch_latest_ok = True
        try:
            latest_by_key = self.bus.latest_points_by_table(series_by_table)
        except Exception as exc:
            batch_latest_ok = False
            latest_by_key = {}
            stats["errors"] += 1
            print(f"WARN: batched latest-point lookup failed; using per-series fallback: {exc}")

        now_ms = int(time.time() * 1000)
        for item in self._catalog:
            sid = str(item["series_id"])
            table = str(item.get("bus_table") or "points")
            interval = float(item.get("interval_seconds") or 120)
            series_snapshot = self.ops.snapshot(sid)
            initial_states.setdefault(sid, series_snapshot)
            try:
                latest = latest_by_key.get((table, sid))
                if not batch_latest_ok:
                    latest = self.bus.latest_point(table, sid)
                last_ts = int(latest["timestamp_ms"]) if latest else None
                actions = self.ops.evaluate_silence(
                    sid,
                    last_ts,
                    now_ms=now_ms,
                    interval_seconds=interval,
                    expected_lag_seconds=float(item.get("expected_lag_seconds") or 0),
                    context=item,
                )
                payload = self.ops.state_payload(sid)
                ops_actions.extend(actions)
                # Avoid writing unchanged monitor state on every idle poll.
                if payload != series_snapshot or actions:
                    ops_state_updates[sid] = payload
                stats["silence_checks"] += 1
            except Exception as exc:
                self.ops.restore(sid, series_snapshot)
                if sid in ops_state_updates:
                    ops_state_updates[sid] = self.ops.state_payload(sid)
                stats["silence_errors"] += 1
                stats["errors"] += 1
                print(f"WARN: silence monitor failed for {sid}: {type(exc).__name__}: {exc}")

        # One commit makes all operational alert transitions and their matching
        # monitor state snapshots atomic for this cycle.
        ops_commit_ok = True
        try:
            if ops_actions or ops_state_updates:
                counts = apply_ops_actions(
                    self.alerts,
                    ops_actions,
                    state_updates=ops_state_updates,
                )
                stats["ops_actions"] += sum(counts.values())
        except Exception as exc:
            ops_commit_ok = False
            stats["errors"] += 1
            for sid, snapshot in initial_states.items():
                self.ops.restore(sid, snapshot)
            error_text = f"OpsBatchPersistenceError: {type(exc).__name__}: {exc}"
            print(f"ERROR: operational alert/state batch could not be committed: {error_text}")
            # Do not acknowledge point candidates when their primary rule state
            # could not be saved. They are retried, or durably quarantined.
            for point in point_candidates:
                sid = str(point.get("series_id") or "<missing-series>")
                table = str(point.get("_table") or self.bus.table)
                persist_failure(point, sid, table, error_text)
            point_candidates = []

        if ops_commit_ok:
            # Second pass: supplementary baseline detection runs only after the
            # primary monitor transaction succeeded. Baseline errors remain isolated
            # and cannot prevent the primary operational state from being durable.
            for point in point_candidates:
                sid = str(point["series_id"])
                table = str(point.get("_table") or self.bus.table)
                try:
                    series_cfg = series_config(self.cfg, sid)
                    if series_cfg is not None and (self.cfg.get("baseline_detect") or {}).get("enabled", True):
                        if series_cfg.get("alert_policy", {}).get("enabled", True):
                            try:
                                result = process_point(
                                    point, series_cfg, self.baseline, self.detections, self.alerts
                                )
                                if str(result.get("label", "")).startswith("ANOMALY"):
                                    stats["baseline_anomalies"] += 1
                            except Exception as exc:
                                stats["baseline_errors"] += 1
                                # A broken/missing baseline can affect every point in
                                # this batch. Emit one detailed log line per cycle and
                                # keep the aggregate counter for the remaining failures.
                                if stats["baseline_errors"] <= 2:
                                    print(
                                        f"WARN: baseline detector failed for {sid}; "
                                        f"operational monitor completed: {exc}"
                                    )
                    else:
                        stats["skipped_series"] += 1

                    key = (table, int(point["id"]))
                    done.append(key)
                    recovered_points.append(key)
                    stats["processed"] += 1
                except Exception as exc:
                    stats["errors"] += 1
                    persist_failure(point, sid, table, f"{type(exc).__name__}: {exc}")

        self.bus.mark_processed_grouped(done)
        if recovered_points:
            try:
                self.alerts.mark_processing_recovered(recovered_points)
            except Exception as exc:
                # Processing succeeded; stale recovery metadata is non-fatal.
                print(f"WARN: could not update Core retry recovery status: {type(exc).__name__}: {exc}")

        try:
            stats["bus"] = self.bus.stats_many(tables, exact_total=False)
        except Exception as exc:
            stats["bus"] = {"pending": -1, "total": -1, "processed": -1}
            stats["errors"] += 1
            print(f"WARN: Core bus statistics unavailable: {exc}")
        try:
            counts = self.alerts.alert_counts()
            stats["open_alerts"] = counts["open"]
            stats["open_critical"] = counts["critical"]
            stats["open_warning"] = counts["warning"]
            stats["critical_signals"] = counts["critical_signals"]
        except Exception as exc:
            # Compatibility fallback for custom alert-store adapters.
            open_rows = self.alerts.open_alerts(5000)
            stats["open_alerts"] = len(open_rows)
            stats["open_critical"] = sum(
                1 for row in open_rows if str(row.get("severity") or "").lower() == "critical"
            )
            stats["open_warning"] = sum(
                1 for row in open_rows if str(row.get("severity") or "").lower() == "warning"
            )
            stats["critical_signals"] = sum(
                1 for row in open_rows
                if str(row.get("severity") or "").lower() == "critical"
                or str(row.get("direction") or "").upper() in ("SPIKE_UP", "SPIKE_DOWN", "MISSING")
            )
            print(f"WARN: aggregate alert counts unavailable: {exc}")
        # Keep capacity metrics on every cycle so operators can see when the
        # batch limit is being hit before the pending queue grows uncontrollably.
        stats["processing_seconds"] = round(max(0.0, time.monotonic() - cycle_started), 4)
        stats["throughput_points_per_second"] = round(
            stats["processed"] / max(stats["processing_seconds"], 0.001), 2
        )
        stats["batch_capacity_utilization"] = round(
            min(1.0, stats["fetched"] / max(1, self.batch_size)), 3
        )
        stats["batch_full"] = bool(stats["fetched"] >= self.batch_size)
        # Back-compat key used by older CLI printers.
        stats["anomalies"] = int(stats.get("baseline_anomalies") or 0) + int(stats.get("ops_actions") or 0)
        report_started = time.monotonic()
        try:
            from core.reports import write_core_cycle_report
            stats["report_path"] = str(write_core_cycle_report(self.cfg, self.alerts, stats) or "")
        except Exception as exc:
            stats["report_path"] = None
            print(f"WARN: core report write failed: {type(exc).__name__}: {exc}")
        finally:
            stats["report_write_seconds"] = round(max(0.0, time.monotonic() - report_started), 4)
            stats["cycle_seconds"] = round(max(0.0, time.monotonic() - cycle_started), 4)

        return stats

    def run_loop(self) -> None:
        """Long-running loop that owns the Core writer lock for its lifetime."""
        with self.exclusive_service_lock():
            while True:
                started = time.monotonic()
                try:
                    self.run_once()
                except KeyboardInterrupt:
                    print("\\nCore loop stopped.")
                    return
                except Exception as exc:
                    print(f"CORE CYCLE ERROR: {type(exc).__name__}: {exc}")
                elapsed = time.monotonic() - started
                time.sleep(max(0.5, self.poll_seconds - elapsed))
