"""Core worker loop — consume bus, operational monitor, optional baseline detect."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import get_ident
from typing import Any, Iterator

from core.baseline_store import BaselineStore
from core.bus_consumer import BusConsumer
from core.catalog import build_series_catalog
from core.config import (
    CONFIG_PATH, baseline_detect_enabled, collector_bus_settings,
    effective_series_config, load_collector_config_required,
    load_core_config, load_core_config_snapshot, resolve_path, series_config,
)
from core.logging_util import get_logger
from core.ops_monitor import OpsMonitor, apply_ops_actions
from core.rules.hard import HardRulesEngine
from core.rules.drift import DriftEngine
from core.rules.multi_window import MultiWindowGate
from core.pipeline import BaselineDecisionError, BaselinePersistenceError, process_point
from core.features import grid_timestamp_error
from core.stores import AlertStore, DetectionStore

log = get_logger("core.worker")

ROOT = Path(__file__).resolve().parent.parent



def _monitored_catalog(
    core_cfg: dict[str, Any],
    collector_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Series list and per-series Bus tables resolved from the shared Registry."""
    catalog = build_series_catalog(core_cfg, collector_cfg)
    return sorted(
        catalog.values(),
        key=lambda item: (int(item.get("priority") or 100), str(item.get("series_id") or "")),
    )



class CoreWorker:
    def __init__(self, cfg: dict[str, Any] | None = None):
        self._config_path = CONFIG_PATH
        self._config_mtime_ns = 0
        if cfg is None:
            self.cfg, self._loaded_config_revision, self._config_mtime_ns = load_core_config_snapshot(self._config_path)
        else:
            # An explicit config is useful for controlled integrations/tests.
            self.cfg = cfg
            try:
                with self._config_path.open("rb") as handle:
                    raw = handle.read()
                    self._config_mtime_ns = int(os.fstat(handle.fileno()).st_mtime_ns)
                self._loaded_config_revision = hashlib.sha256(raw).hexdigest()
            except OSError:
                self._loaded_config_revision = None
        self._config_mtime = self._config_mtime_ns / 1_000_000_000 if self._config_mtime_ns else 0.0
        self._config_loaded_at_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
        bus = self.cfg.get("bus") or {}
        stores = self.cfg.get("stores") or {}
        self._collector_cfg = load_collector_config_required()
        collector_db_path, collector_tables = collector_bus_settings(self._collector_cfg)
        self._collector_tables = collector_tables
        worker = self.cfg.get("worker") or {}
        bl = self.cfg.get("baseline") or {}
        self._worker_started_at_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._baseline_runtime_status_path = resolve_path(str(
            bl.get("runtime_status_path") or "data/reports/core/baseline_runtime_status.json"
        ))

        self.bus = BusConsumer(
            collector_db_path,
            table=next(iter(collector_tables.values())),
        )
        self.batch_size = max(1, int(worker.get("batch_size") or bus.get("batch_size") or 50))
        self.poll_seconds = max(1.0, float(worker.get("poll_seconds") or 30))
        self.max_processing_attempts = max(1, min(int(worker.get("max_processing_attempts") or 5), 100))
        self._cycle_lock_depth = 0
        self._cycle_lock_owner_thread: int | None = None

        self._catalog = _monitored_catalog(self.cfg, self._collector_cfg)
        panel_map = {
            str(item["series_id"]): str(item["baseline_folder"])
            for item in self._catalog
            if item.get("series_id") and item.get("baseline_folder")
        }
        self.baseline = BaselineStore(
            bl.get("path"),
            bl.get("csv_fallback"),
            root=str(bl.get("root") or "data/baseline"),
            auto_discover=bool(bl.get("auto_discover", True)),
            panel_map=panel_map,
        )
        try:
            self.baseline.load()
        except Exception as exc:
            log.warning("baseline initial load: %s", exc)

        self.detections = DetectionStore(
            resolve_path(str(stores.get("detections_sqlite") or "data/core/detections.sqlite"))
        )
        self.alerts = AlertStore(
            resolve_path(str(stores.get("alerts_sqlite") or "data/core/alerts.sqlite"))
        )
        self.ops = OpsMonitor.from_core_config(self.cfg)
        self.hard = HardRulesEngine(self.cfg, baseline=self.baseline)
        self.drift = DriftEngine(self.cfg, baseline=self.baseline)
        self.multi_window = MultiWindowGate(self.cfg)
        try:
            self.ops.load_states(self.alerts.load_ops_states())
        except Exception as exc:
            # Persisted monitor state is helpful, but corrupt state must not prevent Core startup.
            log.warning(f"operational monitor state could not be restored: {exc}")
        self._bl_states: dict[str, dict] = {}
        self._restore_engine_states()
        self._baseline_signature = self._baseline_file_signature()
        self._write_baseline_runtime_status("startup")
        # Config mtime_ns belongs to the same file snapshot as the loaded SHA-256.

    def _write_baseline_runtime_status(self, phase: str) -> None:
        """Atomically publish the baseline rows currently indexed in memory."""
        try:
            diagnostics = self.baseline.runtime_status()
            series = diagnostics.get("series") or {}
            series_ids = sorted(
                set((self.cfg.get("series") or {}).keys())
                | set((self.cfg.get("baseline_detect") or {}).get("series", {}).keys())
                | {
                    str(item.get("series_id"))
                    for item in getattr(self, "_catalog", [])
                    if item.get("series_id")
                }
            )
            catalog_by_id = {
                str(item.get("series_id")): item
                for item in getattr(self, "_catalog", [])
                if item.get("series_id")
            }
            effective_engines: dict[str, Any] = {}
            for sid in series_ids:
                catalog_item = catalog_by_id.get(sid) or {}
                try:
                    ops_rules = {
                        name: self.ops._rule_config(sid, name)
                        for name in ("point_change", "missing_data", "flatline")
                    }
                    ops_snapshot = {
                        "enabled": self.ops.enabled(),
                        "expected_lag_seconds": catalog_item.get("expected_lag_seconds"),
                        "interval_seconds": catalog_item.get("interval_seconds"),
                        **ops_rules,
                    }
                    hard_snapshot = {
                        "enabled": bool(self.hard.enabled),
                        **self.hard._series_cfg(sid),
                    }
                    drift_snapshot = {
                        "enabled": bool(self.drift.enabled),
                        "params": self.drift._series_params(sid),
                    }
                    mw_severity, mw_directions = self.multi_window._policy_for(sid)
                    multi_window_snapshot = {
                        "enabled": bool(self.multi_window.enabled),
                        "params": self.multi_window._params_for(sid),
                        "apply_to_severity": mw_severity,
                        "apply_to_directions": sorted(mw_directions) if mw_directions is not None else None,
                    }
                    effective_engines[sid] = {
                        "ops": ops_snapshot,
                        "hard": hard_snapshot,
                        "drift": drift_snapshot,
                        "multi_window": multi_window_snapshot,
                    }
                except Exception as exc:
                    log.warning("could not snapshot effective engine config for %s: %s", sid, exc)
                    effective_engines[sid] = {"snapshot_error": f"{type(exc).__name__}: {exc}"}

            # These SQLite handles and the bus table are opened once in __init__.
            # A config revision can hot-reload thresholds while these resources
            # remain bound to their original locations; publish the actual opened
            # resources so the dashboard can distinguish "revision loaded" from
            # "all runtime resources applied".
            opened_resources = {
                "bus.sqlite_path": str(self.bus.db_path.resolve()),
                "bus.tables": sorted({str(item.get("bus_table")) for item in getattr(self, "_catalog", []) if item.get("bus_table")}),
                "stores.detections_sqlite": str(self.detections.db_path.resolve()),
                "stores.alerts_sqlite": str(self.alerts.db_path.resolve()),
            }

            payload = {
                "schema_version": 1,
                "opened_resources": opened_resources,
                "pid": os.getpid(),
                "phase": str(phase),
                "worker_started_at_utc": self._worker_started_at_utc,
                "config_revision": self._loaded_config_revision,
                "config_loaded_at_utc": self._config_loaded_at_utc,
                "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "baseline_root": str(self.baseline.root),
                "loaded_file_signature": [
                    [path, size, mtime_ns]
                    for path, size, mtime_ns in getattr(self, "_baseline_signature", ())
                ],
                "load_errors": int(diagnostics.get("load_errors") or 0),
                "indexed_series_count": int(diagnostics.get("indexed_series_count") or 0),
                "indexed_slots_total": int(diagnostics.get("indexed_slots_total") or 0),
                "series": {
                    str(series_id): {
                        "slots_total": int(stats.get("slots_total") or 0),
                        "ready_slots": int(stats.get("ready_slots") or 0),
                        "insufficient_slots": int(stats.get("insufficient_slots") or 0),
                        "total_samples": int(stats.get("total_samples") or 0),
                    }
                    for series_id, stats in series.items()
                },
                "effective_series": {
                    sid: effective_series_config(self.cfg, sid)
                    for sid in series_ids
                },
                "effective_engines": effective_engines,
            }
            path = self._baseline_runtime_status_path
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except Exception as exc:
            log.warning("baseline runtime status could not be published: %s", exc)

    def _restore_engine_states(self) -> None:
        """Restore stateful detector histories after startup/config reload."""
        try:
            self.drift.load_state(self.alerts.load_engine_state("drift"))
            self.multi_window.load_state(self.alerts.load_engine_state("multi_window"))
            baseline_state = self.alerts.load_engine_state("baseline_detector")
            if isinstance(baseline_state, dict):
                self._bl_states = {
                    str(series_id): dict(state)
                    for series_id, state in baseline_state.items()
                    if isinstance(state, dict)
                }
        except Exception as exc:
            log.warning("stateful detector checkpoint could not be restored: %s", exc)

    def _baseline_file_signature(self) -> tuple[tuple[str, int, int], ...]:
        """Fingerprint all candidate baseline files, including files added after startup."""
        bl = self.cfg.get("baseline") if isinstance(self.cfg.get("baseline"), dict) else {}
        root = resolve_path(str(bl.get("root") or "data/baseline"))
        candidates: set[Path] = {
            root / "baseline_current.parquet",
            root / "baseline_current.csv",
        }
        for key in ("path", "csv_fallback"):
            configured = bl.get(key)
            if configured:
                candidates.add(resolve_path(str(configured)))
        if root.is_dir():
            try:
                for pattern in ("baseline_current.parquet", "baseline_current.csv"):
                    candidates.update(root.rglob(pattern))
            except OSError as exc:
                log.warning("baseline file scan failed under %s: %s", root, exc)

        signature = []
        for path in candidates:
            try:
                stat = path.stat()
                signature.append((str(path), int(stat.st_size), int(stat.st_mtime_ns)))
            except OSError:
                signature.append((str(path), -1, -1))
        return tuple(sorted(signature))

    def reload_baseline_if_changed(self) -> bool:
        """Reload the baseline index when files change, without requiring core.json edits."""
        current = self._baseline_file_signature()
        if current == getattr(self, "_baseline_signature", None):
            return False
        try:
            accepted = self.baseline.reload()
        except Exception as exc:
            log.warning("baseline file refresh failed; keeping previous index: %s", exc)
            return False
        if accepted is False:
            # Keep the old signature so the invalid replacement is retried next cycle.
            return False
        self._baseline_signature = current
        log.info("baseline index refreshed because a configured/discovered baseline file changed")
        return True

    def reload_config_if_changed(self) -> bool:
        """Hot-reload config/core.json when file mtime changes. Keeps bus + alert DB open."""
        try:
            disk_mtime_ns = int(self._config_path.stat().st_mtime_ns) if self._config_path.is_file() else 0
        except OSError:
            return False
        if disk_mtime_ns <= int(getattr(self, "_config_mtime_ns", 0) or 0):
            return False

        try:
            new_cfg, new_revision, loaded_mtime_ns = load_core_config_snapshot(self._config_path)
        except Exception as exc:
            log.warning("config reload skipped (invalid core.json): %s", exc)
            # Suppress repeated logs for this invalid file version. A corrected
            # atomic replace gets a new mtime_ns and is retried automatically.
            self._config_mtime_ns = disk_mtime_ns
            self._config_mtime = disk_mtime_ns / 1_000_000_000
            return False

        old_states = {}
        try:
            old_states = {sid: self.ops.snapshot(sid) for sid in list(getattr(self.ops, "_states", {}) or {})}
        except Exception:
            try:
                # OpsMonitor may expose state via public API
                if hasattr(self.ops, "export_states"):
                    old_states = self.ops.export_states()  # type: ignore[attr-defined]
            except Exception:
                old_states = {}

        self.cfg = new_cfg
        self._loaded_config_revision = new_revision
        self._config_mtime_ns = loaded_mtime_ns
        self._config_mtime = loaded_mtime_ns / 1_000_000_000
        self._config_loaded_at_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
        worker = self.cfg.get("worker") or {}
        bus = self.cfg.get("bus") or {}
        try:
            self.batch_size = max(1, int(worker.get("batch_size") or bus.get("batch_size") or self.batch_size))
        except (TypeError, ValueError):
            pass
        try:
            self.poll_seconds = max(1.0, float(worker.get("poll_seconds") or self.poll_seconds))
        except (TypeError, ValueError):
            pass
        try:
            self.max_processing_attempts = max(
                1, min(int(worker.get("max_processing_attempts") or self.max_processing_attempts), 100)
            )
        except (TypeError, ValueError, OverflowError):
            pass

        # Rebuild ops monitor with new thresholds; restore in-memory streaks if possible
        prev_ops = self.ops
        self.ops = OpsMonitor.from_core_config(self.cfg)
        try:
            # Prefer persisted SQLite state (authoritative across restarts)
            self.ops.load_states(self.alerts.load_ops_states())
        except Exception as exc:
            log.warning("ops state restore after config reload: %s", exc)
            # Fallback: re-apply previous memory snapshots
            for sid, snap in (old_states or {}).items():
                try:
                    if hasattr(self.ops, "restore"):
                        self.ops.restore(sid, snap)
                except Exception:
                    continue

        # Reload baseline index (panel_map / new files)
        bl = self.cfg.get("baseline") or {}
        self._baseline_runtime_status_path = resolve_path(str(
            bl.get("runtime_status_path") or "data/reports/core/baseline_runtime_status.json"
        ))
        new_catalog = _monitored_catalog(self.cfg, self._collector_cfg)
        panel_map = {
            str(item["series_id"]): str(item["baseline_folder"])
            for item in new_catalog
            if item.get("series_id") and item.get("baseline_folder")
        }
        self.baseline = BaselineStore(
            bl.get("path"),
            bl.get("csv_fallback"),
            root=str(bl.get("root") or "data/baseline"),
            auto_discover=bool(bl.get("auto_discover", True)),
            panel_map=panel_map,
        )
        try:
            self.baseline.load()
        except Exception as exc:
            log.warning("baseline reload after config change: %s", exc)

        self.hard = HardRulesEngine(self.cfg, baseline=self.baseline)
        self.drift = DriftEngine(self.cfg, baseline=self.baseline)
        self.multi_window = MultiWindowGate(self.cfg)
        self._restore_engine_states()

        self._catalog = new_catalog
        self._baseline_signature = self._baseline_file_signature()
        log.info(
            "config hot-reloaded from %s (ops+baseline+series thresholds active; no process restart)",
            self._config_path.name,
        )
        del prev_ops
        return True

    def _tables(self) -> list[str]:
        tables = sorted({str(item["bus_table"]) for item in self._catalog})
        if not tables:
            raise RuntimeError("Collector Registry has no enabled series tables for Core")
        return tables

    def run_scheduled_maintenance(self) -> dict[str, Any]:
        """Run opt-in retention maintenance at most once per configured interval."""
        cfg = self.cfg.get("maintenance") if isinstance(self.cfg.get("maintenance"), dict) else {}
        if not bool(cfg.get("enabled", True)) or not bool(cfg.get("auto_run", False)):
            return {"ran": False, "reason": "automatic maintenance disabled"}

        raw_interval = cfg.get("interval_hours", 24)
        if raw_interval is None:
            raw_interval = 24
        try:
            interval_hours = max(1, int(raw_interval))
        except (TypeError, ValueError, OverflowError):
            interval_hours = 24
        state_path = resolve_path(str(cfg.get("state_path") or "data/core/maintenance_state.json"))
        try:
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
            last_run = state.get("last_run_utc") if isinstance(state, dict) else None
            now = datetime.now(timezone.utc)
            from core.maintenance import maintenance_due, run_maintenance
            if not maintenance_due(last_run, now, interval_hours):
                return {"ran": False, "reason": "interval not elapsed", "last_run_utc": last_run}

            result = run_maintenance(self.cfg, dry_run=False)
            if not result.get("ok") or result.get("skipped"):
                return {"ran": False, "reason": result.get("skipped") or "maintenance did not complete", "result": result}

            actions = result.get("actions") if isinstance(result.get("actions"), list) else []
            deleted = sum(int(item.get("deleted") or 0) for item in actions if isinstance(item, dict))
            completed_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = state_path.with_suffix(state_path.suffix + ".tmp")
            temporary.write_text(
                json.dumps(
                    {"last_run_utc": completed_at, "interval_hours": interval_hours, "deleted_rows": deleted},
                    indent=2,
                    ensure_ascii=False,
                ) + "\n",
                encoding="utf-8",
            )
            temporary.replace(state_path)
            return {"ran": True, "last_run_utc": completed_at, "deleted_rows": deleted, "result": result}
        except Exception as exc:
            log.warning("scheduled maintenance failed: %s: %s", type(exc).__name__, exc)
            return {"ran": False, "error": f"{type(exc).__name__}: {exc}"}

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
        """Enforce one active Core writer per alerts database, including nested calls."""
        owner_thread = get_ident()
        depth = int(getattr(self, "_cycle_lock_depth", 0) or 0)
        if depth:
            if getattr(self, "_cycle_lock_owner_thread", None) != owner_thread:
                raise RuntimeError("Concurrent threads may not call CoreWorker on the same instance.")
            self._cycle_lock_depth = depth + 1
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
                        f"Core writer lock is unreadable at {lock_path}; inspect it and remove it only after confirming no Core process is active."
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
            try:
                return self._run_once_unlocked()
            finally:
                self._write_baseline_runtime_status("cycle")

    def _run_once_unlocked(self) -> dict[str, Any]:
        cycle_started = time.monotonic()
        reloaded = self.reload_config_if_changed()
        baseline_reloaded = self.reload_baseline_if_changed()
        self._catalog = _monitored_catalog(self.cfg, self._collector_cfg)
        tables = self._tables()
        pending = self.bus.fetch_pending(self.batch_size, tables=tables)
        processing_started = time.monotonic()
        stats = {
            "fetched": len(pending),
            "processed": 0,
            "ops_actions": 0,
            "baseline_anomalies": 0,
            "skipped_series": 0,
            "errors": 0,
            "retrying_points": 0,
            "quarantined_points": 0,
            "invalid_samples": 0,
            "baseline_errors": 0,
            "silence_checks": 0,
            "silence_errors": 0,
            "monitored_series": len(self._catalog),
            "config_reloaded": bool(reloaded),
            "baseline_reloaded": bool(baseline_reloaded),
        }
        catalog_by_id = {str(item["series_id"]): item for item in self._catalog}
        done: list[tuple[str, int]] = []
        recovered_points: list[tuple[str, int]] = []

        for point in pending:
            sid = str(point.get("series_id") or "<missing-series>")
            table_value = point.get("_table")
            if not isinstance(table_value, str) or not table_value:
                raise RuntimeError(f"Bus row {point.get('id')} has no resolved Registry table")
            table = table_value
            # A4.6.3: series must be in Registry catalog and table must match Registry binding
            expected_table = self._collector_tables.get(sid)
            if expected_table is None:
                raise RuntimeError(
                    f"Bus row series_id={sid!r} is not an enabled Registry series; isolated reject"
                )
            if expected_table != table:
                raise RuntimeError(
                    f"Bus table mismatch for {sid}: row_table={table!r} registry_table={expected_table!r}"
                )
            point_id = int(point["id"])
            try:
                point_value = float(point["value"])
            except (KeyError, TypeError, ValueError, OverflowError):
                point_value = math.nan
            if not math.isfinite(point_value):
                # A malformed observation is acknowledged after validation, but
                # never allowed to mutate Ops/HARD/DRIFT/baseline state.
                stats["invalid_samples"] += 1
                log.warning(
                    "Core invalid sample skipped table=%s id=%s series=%s value=%r",
                    table, point_id, sid, point.get("value"),
                )
                done.append((table, point_id))
                stats["processed"] += 1
                continue

            # Reject invalid source time before any Ops/HARD/DRIFT/Baseline path
            # can derive a weekday or slot from it.
            grid_reason = grid_timestamp_error(point.get("timestamp_ms"))
            if grid_reason:
                invalid_ts = int(point["timestamp_ms"])
                bl_state = self._bl_states.setdefault(sid, {})
                state_after = dict(bl_state)
                state_after["anom_streak"] = 0
                state_after["direction"] = None
                state_after["ok_streak"] = 0
                state_after["last_timestamp_ms"] = invalid_ts
                export_window = getattr(self.multi_window, "export_series_state", None)
                skip_detail = {
                    "skip_reason": "off_grid_timestamp",
                    "grid_reason": grid_reason,
                    "timestamp_ms": invalid_ts,
                    "grid": "Asia/Tehran odd-minute :00, fixed 120-second cadence",
                    "baseline_state_after": state_after,
                    "multi_window_state_after": (
                        export_window(sid) if callable(export_window) else None
                    ),
                    "pipeline_completed": True,
                    "pipeline_completion_version": 4,
                }
                self.detections.save({
                    "bus_id": point_id,
                    "series_id": sid,
                    "timestamp_ms": invalid_ts,
                    "value": point_value,
                    "weekday_index": None,
                    "slot_index": None,
                    "label": "SKIPPED",
                    "severity": "none",
                    "agree": 0,
                    "baseline_status": "INVALID_GRID",
                    "detail": skip_detail,
                })
                bl_state.clear()
                bl_state.update(state_after)
                self.alerts.save_engine_states({
                    "drift": self.drift.export_state(),
                    "multi_window": self.multi_window.export_state(),
                    "baseline_detector": self._bl_states,
                })
                stats["invalid_samples"] += 1
                log.warning(
                    "Core off-grid point skipped before slot calculation table=%s id=%s series=%s ts=%r reason=%s",
                    table, point_id, sid, point.get("timestamp_ms"), grid_reason,
                )
                done.append((table, point_id))
                stats["processed"] += 1
                continue
            try:
                # Operational monitoring is primary and baseline-independent.
                meta = catalog_by_id.get(sid, {"series_id": sid, "panel_title": sid})
                state_before = self.ops.snapshot(sid)
                multi_window_before = self.multi_window.export_state()
                try:
                    # Seed only the baseline-independent operational rule
                    # families here. Baseline and Drift have their own validity
                    # checks; HARD is an absolute guard and bypasses this gate.
                    self.multi_window.begin_observation(
                        sid, int(point["timestamp_ms"])
                    )
                    actions = self.ops.on_point(
                        sid,
                        int(point["timestamp_ms"]),
                        point_value,
                        interval_seconds=float(meta.get("interval_seconds") or 120),
                        context=meta,
                    )
                    # Feed detector breaches to the window even before the
                    # configured warning warm-up emits an alert action.
                    for signal_direction in self.ops.window_signals(sid):
                        self.multi_window.record(
                            sid, signal_direction, True,
                            timestamp_ms=int(point["timestamp_ms"]),
                        )
                    actions = self.multi_window.filter_actions(
                        actions, timestamp_ms=int(point["timestamp_ms"])
                    )
                    counts = apply_ops_actions(
                        self.alerts,
                        actions,
                        state_updates={sid: self.ops.state_payload(sid)},
                        core_cfg=self.cfg,
                    )
                except Exception:
                    self.ops.restore(sid, state_before)
                    self.multi_window.load_state(multi_window_before)
                    raise
                stats["ops_actions"] += sum(counts.values())

                # HARD rules (zero / clip) — detector failures are isolated, but
                # alert-store/action failures must reach the point retry handler.
                try:
                    from core.features import features_from_timestamp_ms
                    feat_h = features_from_timestamp_ms(int(point["timestamp_ms"]))
                    hard_actions = self.hard.evaluate_point(
                        series_id=sid,
                        value=point_value,
                        weekday_index=int(feat_h["weekday_index"]),
                        slot_index=int(feat_h["slot_index"]),
                        timestamp_ms=int(point["timestamp_ms"]),
                        context=meta,
                    )
                except Exception as exc:
                    hard_actions = []
                    stats["hard_errors"] = stats.get("hard_errors", 0) + 1
                    log.warning(f"hard detector failed for {sid}: {type(exc).__name__}: {exc}")
                if hard_actions:
                    hc = apply_ops_actions(self.alerts, hard_actions, core_cfg=self.cfg)
                    stats["ops_actions"] += sum(hc.values())
                    stats["hard_actions"] = stats.get("hard_actions", 0) + sum(hc.values())

                # DRIFT (slow trend) — stateful detector. Roll back its and the
                # multi-window checkpoint if evaluation/routing/persistence fails.
                drift_before = self.drift.export_state()
                drift_multi_before = self.multi_window.export_state()
                drift_actions = []
                try:
                    from core.features import features_from_timestamp_ms as _feat_ms
                    feat_d = _feat_ms(int(point["timestamp_ms"]))
                    drift_actions = self.drift.evaluate_point(
                        series_id=sid,
                        value=point_value,
                        weekday_index=int(feat_d["weekday_index"]),
                        slot_index=int(feat_d["slot_index"]),
                        timestamp_ms=int(point["timestamp_ms"]),
                        context=meta,
                    )
                    # Only a genuinely evaluated observation backed by a
                    # READY Baseline may occupy the Drift confirmation windows.
                    # A missing/insufficient reference or conflicting EWMA/CUSUM
                    # direction is unknown evidence, not a normal vote.
                    drift_timestamp = int(point["timestamp_ms"])
                    if self.drift.window_observation_valid(sid):
                        for drift_direction in ("DRIFT_UP", "DRIFT_DOWN"):
                            self.multi_window.record(
                                sid, drift_direction, False,
                                timestamp_ms=drift_timestamp,
                            )
                        # Raw signals count during warn_after_hits warm-up.
                        for signal_direction in self.drift.window_signals(sid):
                            self.multi_window.record(
                                sid, signal_direction, True,
                                timestamp_ms=drift_timestamp,
                            )
                except Exception as exc:
                    self.drift.load_state(drift_before)
                    self.multi_window.load_state(drift_multi_before)
                    stats["drift_errors"] = stats.get("drift_errors", 0) + 1
                    log.warning(f"drift detector failed for {sid}: {type(exc).__name__}: {exc}")
                if drift_actions:
                    try:
                        drift_actions = self.multi_window.filter_actions(
                            drift_actions, timestamp_ms=int(point["timestamp_ms"])
                        )
                        dc = apply_ops_actions(self.alerts, drift_actions, core_cfg=self.cfg)
                    except Exception:
                        self.drift.load_state(drift_before)
                        self.multi_window.load_state(drift_multi_before)
                        raise
                    stats["drift_actions"] = stats.get("drift_actions", 0) + sum(dc.values())


                # Baseline detectors remain optional and isolated. A missing or
                # temporarily unreadable baseline must not block primary ops checks
                # or starve the oldest row in its Collector table.
                sc = series_config(self.cfg, sid) if baseline_detect_enabled(self.cfg) else None
                if sc is not None and (self.cfg.get("baseline_detect") or {}).get("enabled", True):
                    if sc.get("alert_policy", {}).get("enabled", True):
                        bl_state = self._bl_states.setdefault(sid, {})
                        bl_state_before = dict(bl_state)
                        baseline_multi_before = self.multi_window.export_state()
                        try:
                            result = process_point(
                                point, sc, self.baseline, self.detections, self.alerts,
                                bl_state=bl_state, multi_window=self.multi_window,
                                core_cfg=self.cfg,
                            )
                            if isinstance(result.get("bl_state"), dict):
                                self._bl_states[sid] = result["bl_state"]
                            if str(result.get("label", "")).startswith("ANOMALY"):
                                stats["baseline_anomalies"] += 1
                        except (BaselinePersistenceError, BaselineDecisionError):
                            bl_state.clear()
                            bl_state.update(bl_state_before)
                            self.multi_window.load_state(baseline_multi_before)
                            raise
                        except Exception as exc:
                            bl_state.clear()
                            bl_state.update(bl_state_before)
                            self.multi_window.load_state(baseline_multi_before)
                            stats["baseline_errors"] += 1
                            log.warning(f"baseline detector failed for {sid}; operational monitor completed: {exc}")
                else:
                    stats["skipped_series"] += 1

                # Persist state checkpoints before acknowledging the bus row. If the
                # process restarts and receives the same row again, timestamp guards
                # prevent drift streaks and multi-window histories from counting it twice.
                self.alerts.save_engine_states({
                    "drift": self.drift.export_state(),
                    "multi_window": self.multi_window.export_state(),
                    "baseline_detector": self._bl_states,
                })
                done.append((table, point_id))
                recovered_points.append((table, point_id))
                stats["processed"] += 1
            except Exception as exc:
                stats["errors"] += 1
                error_text = f"{type(exc).__name__}: {exc}"
                try:
                    failure = self.alerts.record_processing_failure(
                        table,
                        point_id,
                        sid,
                        error_text,
                        max_attempts=self.max_processing_attempts,
                    )
                    if failure["quarantined"]:
                        # A permanently bad row must not hold the head of a source
                        # table forever. Its complete error history remains durable.
                        done.append((table, point_id))
                        stats["quarantined_points"] += 1
                        log.error(
                            "Core point quarantined table=%s id=%s series=%s attempts=%s: %s",
                            table, point_id, sid, failure["attempts"], error_text,
                        )
                    else:
                        stats["retrying_points"] += 1
                        log.warning(
                            "Core point retry table=%s id=%s series=%s attempt=%s/%s: %s",
                            table, point_id, sid, failure["attempts"],
                            failure["max_attempts"], error_text,
                        )
                except Exception as ledger_exc:
                    # Never acknowledge a failed point if its retry ledger cannot
                    # be written; otherwise the failure would disappear silently.
                    log.error(
                        "Core point failure ledger unavailable; leaving row pending "
                        "table=%s id=%s series=%s: %s (ledger: %s)",
                        table, point_id, sid, error_text, ledger_exc,
                    )
                continue

        processing_seconds = max(0.0, time.monotonic() - processing_started)
        stats["processing_seconds"] = round(processing_seconds, 6)
        stats["throughput_points_per_second"] = round(
            stats["processed"] / processing_seconds, 3
        ) if processing_seconds > 0 else 0.0
        stats["batch_capacity_utilization"] = round(
            min(1.0, stats["fetched"] / max(1, self.batch_size)), 4
        )
        stats["batch_full"] = stats["fetched"] >= self.batch_size

        self.bus.mark_processed_grouped(done)
        if recovered_points:
            try:
                self.alerts.mark_processing_recovered(recovered_points)
            except Exception as exc:
                log.warning(
                    "Core points processed but retry recovery history could not be updated: %s: %s",
                    type(exc).__name__, exc,
                )
        stats["maintenance"] = self.run_scheduled_maintenance()

        # 3) Sweep every monitored series. Resolve latest values in bounded
        # per-table queries instead of opening one SQLite connection per series.
        series_by_table: dict[str, list[str]] = {}
        for item in self._catalog:
            series_by_table.setdefault(
                str(item["bus_table"]), []
            ).append(str(item["series_id"]))
        batch_latest_ok = True
        try:
            latest_by_key = self.bus.latest_points_by_table(series_by_table)
        except Exception as exc:
            batch_latest_ok = False
            latest_by_key = {}
            log.warning("batched latest-point lookup failed; using per-series fallback: %s", exc)

        now_ms = int(time.time() * 1000)
        for item in self._catalog:
            sid = str(item["series_id"])
            table = str(item["bus_table"])
            interval = float(item.get("interval_seconds") or 120)
            state_before = self.ops.snapshot(sid)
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

                # Missing-data decisions are based on elapsed age, configured
                # upstream publication lag and missed source intervals. They do
                # not enter Multi-window: repeated polling is not a new source
                # observation. When Multi-window is enabled, its action filter
                # annotates MISSING with the explicit bypass reason.
                actions = self.multi_window.filter_actions(actions)
                counts = apply_ops_actions(
                    self.alerts,
                    actions,
                    state_updates={sid: self.ops.state_payload(sid)},
                    core_cfg=self.cfg,
                )
                stats["ops_actions"] += sum(counts.values())
                stats["silence_checks"] += 1
            except Exception as exc:
                self.ops.restore(sid, state_before)
                stats["silence_errors"] += 1
                stats["errors"] += 1
                log.warning(f"silence monitor failed for {sid}: {type(exc).__name__}: {exc}")
                continue

        try:
            stats["bus"] = self.bus.stats_many(tables, exact_total=False)
        except Exception as exc:
            stats["bus"] = {"pending": -1, "total": -1, "processed": -1}
            stats["errors"] += 1
            log.warning(f"Core bus statistics unavailable: {exc}")
        try:
            counts = self.alerts.alert_counts()
            stats["open_alerts"] = counts["open"]
            stats["open_critical"] = counts["critical"]
            stats["open_warning"] = counts["warning"]
            stats["critical_signals"] = counts["critical_signals"]
        except Exception as exc:
            # Compatibility fallback for custom AlertStore adapters.
            open_rows = self.alerts.open_alerts(5000)
            stats["open_alerts"] = len(open_rows)
            stats["open_critical"] = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "critical")
            stats["open_warning"] = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "warning")
            stats["critical_signals"] = sum(
                1 for row in open_rows
                if str(row.get("severity") or "").lower() == "critical"
                or str(row.get("direction") or "").upper() in {"SPIKE_UP", "SPIKE_DOWN", "MISSING"}
            )
            log.warning("aggregate alert counts unavailable; using bounded fallback: %s", exc)
        stats["cycle_seconds"] = round(max(0.0, time.monotonic() - cycle_started), 6)
        # Back-compat key used by older CLI printers
        stats["anomalies"] = int(stats.get("baseline_anomalies") or 0) + int(stats.get("ops_actions") or 0)
        try:
            from core.reports import write_core_cycle_report
            stats["report_path"] = str(write_core_cycle_report(self.cfg, self.alerts, stats) or "")
        except Exception as exc:
            stats["report_path"] = None
            log.warning(f"core report write failed: {type(exc).__name__}: {exc}")

        return stats

    def run_loop(self) -> None:
        """Simple loop that owns the Core writer lock for its lifetime."""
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
