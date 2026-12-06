"""Core worker loop — consume Bus points and persist canonical rule evaluations."""

from __future__ import annotations

import errno
from copy import deepcopy
import hashlib
import json
import math
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, get_ident
from typing import Any, Iterator

from core.baseline_store import BaselineStore
from core.bus_consumer import BusConsumer
from core.catalog import build_series_catalog
from core.config import (
    CONFIG_PATH, COLLECTOR_CONFIG_PATH, collector_bus_settings, effective_series_config,
    load_collector_config_required, load_core_config_snapshot, resolve_path,
)
from core.logging_util import get_logger
from core.system_status import SeriesHealthTracker

from core.pipeline import process_point
from core.features import OFF_GRID_TIMESTAMP_REASONS, grid_timestamp_error
from core.stores import CoreStateStore, EvaluationStore
from process_utils import is_process_alive

log = get_logger("core.worker")

# OS-released lock: the persistent file is metadata only; ownership is the
# byte-range lock/flock held by the process handle.
CORE_WRITER_LOCK_PATH = Path(__file__).resolve().parents[1] / "data" / "runtime" / "core-writer.lock"
_CORE_WRITER_LOCK_MARKER = "CORE_WRITER_OS_LOCK_V2"
_PROCESS_CORE_WRITER_GUARD = Lock()



def _source_intervals_by_series(collector_cfg: dict[str, Any]) -> dict[str, int]:
    """Resolve source cadence per series; poll cadence is only the fallback."""
    poll_cfg = collector_cfg.get("poll") or {}
    try:
        default_interval = int(poll_cfg.get("interval_seconds") or 120)
    except (TypeError, ValueError, OverflowError):
        default_interval = 120
    if default_interval <= 0:
        default_interval = 120

    intervals: dict[str, int] = {}
    for item in collector_cfg.get("series") or []:
        if not isinstance(item, dict) or item.get("enabled") is not True:
            continue
        series_id = str(item.get("series_id") or "").strip()
        if not series_id:
            continue
        schedule = item.get("schedule") or {}
        raw = schedule.get("source_interval_seconds")
        if raw is None:
            raw = item.get("source_interval_seconds")
        if raw is None:
            raw = item.get("interval_seconds")
        if raw is None:
            raw = default_interval
        if isinstance(raw, bool):
            raise ValueError(f"Registry source interval for {series_id} must be a positive integer")
        try:
            numeric = float(raw)
            interval = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Registry source interval for {series_id} must be a positive integer") from exc
        if not math.isfinite(numeric) or numeric != interval or interval <= 0:
            raise ValueError(f"Registry source interval for {series_id} must be a positive integer")
        intervals[series_id] = interval
    return intervals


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
        self._collector_registry_revision = hashlib.sha256(
            COLLECTOR_CONFIG_PATH.read_bytes()
        ).hexdigest()
        self._pending_collector_registry_revision: str | None = None
        self._collector_registry_status = "ok"
        self._collector_registry_error: str | None = None
        self._resource_restart_required: list[str] = []
        self.cfg["_source_interval_seconds_by_series"] = _source_intervals_by_series(
            self._collector_cfg
        )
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
        self._last_missing_bus_tables: tuple[str, ...] = ()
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

        eval_path = stores.get("evaluations_sqlite") or stores.get("detections_sqlite") or "data/core/detections.sqlite"
        self.evaluations = EvaluationStore(resolve_path(str(eval_path)))
        self.state = CoreStateStore(
            resolve_path(str(stores.get("alerts_sqlite") or "data/core/alerts.sqlite"))
        )
        self.health_tracker = SeriesHealthTracker()
        self._bl_states: dict[str, dict] = {}
        self._restore_baseline_state()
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
            # Retired detector families are not part of the canonical runtime.
            effective_engines: dict[str, Any] = {}

            # These SQLite handles and the bus table are opened once in __init__.
            # A config revision can hot-reload thresholds while these resources
            # remain bound to their original locations; publish the actual opened
            # resources so the dashboard can distinguish "revision loaded" from
            # "all runtime resources applied".
            opened_resources = {
                "bus.sqlite_path": str(self.bus.db_path.resolve()),
                "bus.tables": sorted({str(item.get("bus_table")) for item in getattr(self, "_catalog", []) if item.get("bus_table")}),
                "stores.evaluations_sqlite": str(self.evaluations.db_path.resolve()),
                "stores.core_state_sqlite": str(self.state.db_path.resolve()),
            }

            payload = {
                "schema_version": 1,
                "opened_resources": opened_resources,
                "pid": os.getpid(),
                "phase": str(phase),
                "worker_started_at_utc": self._worker_started_at_utc,
                "config_revision": self._loaded_config_revision,
                "collector_registry_revision": self._collector_registry_revision,
                "pending_collector_registry_revision": self._pending_collector_registry_revision,
                "collector_registry_status": self._collector_registry_status,
                "collector_registry_error": self._collector_registry_error,
                "restart_required_resources": list(self._resource_restart_required),
                "pending_config_revision": getattr(self, "_pending_config_revision", None),
                "config_reload_status": getattr(self, "_config_reload_status", "applied"),
                "config_reload_error": getattr(self, "_config_reload_error", None),
                "config_loaded_at_utc": self._config_loaded_at_utc,
                "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "baseline_root": str(self.baseline.root),
                "loaded_file_signature": [
                    list(item) for item in getattr(self, "_baseline_signature", ())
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

    def _restore_baseline_state(self) -> None:
        """Restore the canonical per-series LIVE rule state checkpoint."""
        try:
            baseline_state = self.state.load_engine_state("baseline_detector")
            if not isinstance(baseline_state, dict):
                raise RuntimeError("baseline_detector checkpoint must be a JSON object")
            invalid_series: list[str] = []
            restored: dict[str, dict[str, Any]] = {}
            for raw_series_id, raw_state in baseline_state.items():
                series_id = str(raw_series_id).strip()
                if not series_id or not isinstance(raw_state, dict):
                    invalid_series.append(series_id or repr(raw_series_id))
                    continue

                state = dict(raw_state)
                has_last_ts = "last_timestamp_ms" in state
                has_latest_ts = "latest_accepted_timestamp_ms" in state
                has_last_value = "last_value" in state

                if has_last_ts != has_last_value or (has_latest_ts and not has_last_ts):
                    invalid_series.append(series_id)
                    continue

                state_valid = True
                for field in ("last_timestamp_ms", "latest_accepted_timestamp_ms"):
                    if field not in state:
                        continue
                    raw_timestamp = state[field]
                    if (
                        isinstance(raw_timestamp, bool)
                        or not isinstance(raw_timestamp, (int, float))
                        or not math.isfinite(float(raw_timestamp))
                        or not float(raw_timestamp).is_integer()
                        or int(raw_timestamp) <= 0
                    ):
                        state_valid = False
                        break
                    state[field] = int(raw_timestamp)

                if state_valid and has_last_ts and has_latest_ts:
                    if state["latest_accepted_timestamp_ms"] != state["last_timestamp_ms"]:
                        state_valid = False

                if state_valid and has_last_value:
                    raw_value = state["last_value"]
                    if (
                        isinstance(raw_value, bool)
                        or not isinstance(raw_value, (int, float))
                        or not math.isfinite(float(raw_value))
                    ):
                        state_valid = False
                    else:
                        state["last_value"] = float(raw_value)

                if state_valid and "query_identity" in state:
                    if not isinstance(state["query_identity"], str):
                        state_valid = False
                    else:
                        state["query_identity"] = state["query_identity"].strip()
                        if not state["query_identity"]:
                            state_valid = False

                if state_valid and "query_hash" in state:
                    query_hash = state["query_hash"]
                    if not isinstance(query_hash, str):
                        state_valid = False
                    else:
                        query_hash = query_hash.strip().lower()
                        if query_hash and (
                            len(query_hash) != 64
                            or any(char not in "0123456789abcdef" for char in query_hash)
                        ):
                            state_valid = False
                        else:
                            state["query_hash"] = query_hash

                if not state_valid:
                    invalid_series.append(series_id)
                    continue
                restored[series_id] = state

            if invalid_series:
                raise RuntimeError(
                    "baseline_detector checkpoint contains invalid numeric/cursor state "
                    "for series: " + ", ".join(invalid_series[:20])
                )
            self._bl_states = restored
        except Exception as exc:
            log.exception(
                "Core state checkpoint could not be restored; refusing to start with an empty cursor: %s",
                exc,
            )
            raise RuntimeError("Core startup aborted because its durable engine state is invalid") from exc

    def _baseline_file_signature(self):
        """Fingerprint active.json pointers per series (B4.1/B4.3) — no directory scan."""
        try:
            return self.baseline.active_signature()
        except Exception as exc:
            log.warning("baseline active signature failed: %s", exc)
            return tuple()

    def reload_baseline_if_changed(self) -> bool:
        """Reload when any series active.json pointer changes (B4.3)."""
        previous = getattr(self, "_baseline_signature", None)
        try:
            changed, current = self.baseline.reload_if_active_changed(previous)
        except Exception as exc:
            log.warning("baseline active refresh failed; keeping previous index: %s", exc)
            return False
        self._baseline_signature = current
        if changed:
            log.info("baseline index refreshed from active.json pointers")
        return bool(changed)

    def reload_config_if_changed(self) -> bool:
        """Hot-reload safe Core settings; require restart when the Collector Registry changes."""
        try:
            current_registry_revision = hashlib.sha256(
                COLLECTOR_CONFIG_PATH.read_bytes()
            ).hexdigest()
        except OSError as exc:
            registry_error = f"Cannot read Collector Registry: {type(exc).__name__}: {exc}"[:1200]
            newly_unavailable = (
                self._collector_registry_status != "unavailable"
                or self._collector_registry_error != registry_error
            )
            self._collector_registry_status = "unavailable"
            self._collector_registry_error = registry_error
            if newly_unavailable:
                log.error("Collector Registry became unreadable; retaining the startup snapshot: %s", exc)
                self._write_baseline_runtime_status("collector_registry_unavailable")
            return False

        if current_registry_revision != self._collector_registry_revision:
            newly_pending = (
                self._collector_registry_status != "restart_required"
                or self._pending_collector_registry_revision != current_registry_revision
            )
            self._pending_collector_registry_revision = current_registry_revision
            self._resource_restart_required = sorted(
                set(self._resource_restart_required) | {"collector_registry"}
            )
            self._collector_registry_status = "restart_required"
            self._collector_registry_error = (
                "Collector Registry changed after Core startup; restart Core to apply the new series/table mapping."
            )
            if newly_pending:
                log.warning(
                    "Collector Registry revision changed from %s to %s; Core restart required",
                    self._collector_registry_revision[:12],
                    current_registry_revision[:12],
                )
                self._write_baseline_runtime_status("collector_registry_restart_required")
            return False

        if self._pending_collector_registry_revision is not None:
            self._pending_collector_registry_revision = None
            self._resource_restart_required = [
                item for item in self._resource_restart_required if item != "collector_registry"
            ]
        self._collector_registry_status = "ok"
        self._collector_registry_error = None

        try:
            disk_mtime_ns = int(self._config_path.stat().st_mtime_ns) if self._config_path.is_file() else 0
        except OSError:
            return False
        if disk_mtime_ns <= int(getattr(self, "_config_mtime_ns", 0) or 0):
            return False

        try:
            new_cfg, new_revision, loaded_mtime_ns = load_core_config_snapshot(self._config_path)
        except Exception as exc:
            self._config_reload_status = "invalid"
            self._config_reload_error = f"{type(exc).__name__}: {exc}"[:1200]
            log.warning("config reload skipped (invalid core.json): %s", exc)
            # Suppress repeated logs for this invalid file version. A corrected
            # atomic replace gets a new mtime_ns and is retried automatically.
            self._config_mtime_ns = disk_mtime_ns
            self._config_mtime = disk_mtime_ns / 1_000_000_000
            self._write_baseline_runtime_status("config_reload_invalid")
            return False

        # SQLite resources are opened once during __init__. A config hot reload
        # may safely change rule/freshness thresholds, but changing a DB path
        # cannot silently redirect existing handles; publish an explicit restart
        # requirement instead of claiming every resource was applied.
        new_stores = new_cfg.get("stores") or {}
        configured_eval_path = resolve_path(str(
            new_stores.get("evaluations_sqlite")
            or new_stores.get("detections_sqlite")
            or "data/core/detections.sqlite"
        ))
        configured_state_path = resolve_path(str(
            new_stores.get("alerts_sqlite") or "data/core/alerts.sqlite"
        ))
        restart_required: list[str] = []
        if configured_eval_path != self.evaluations.db_path.resolve():
            restart_required.append("stores.evaluations_sqlite")
        if configured_state_path != self.state.db_path.resolve():
            restart_required.append("stores.alerts_sqlite")
        self._resource_restart_required = restart_required
        if restart_required:
            # Do not half-apply a configuration that points the worker at new
            # SQLite locations while its existing file handles still target
            # the old databases. Keep the entire active runtime snapshot and
            # report the candidate revision as pending until a process restart.
            self._pending_config_revision = new_revision
            self._config_reload_status = "restart_required"
            self._config_reload_error = None
            self._config_mtime_ns = loaded_mtime_ns
            self._config_mtime = loaded_mtime_ns / 1_000_000_000
            log.warning(
                "config revision %s requires Core restart before applying: %s",
                new_revision,
                ", ".join(restart_required),
            )
            self._write_baseline_runtime_status("restart_required")
            return False

        self._pending_config_revision = None
        self._config_reload_status = "applied"
        self._config_reload_error = None
        self.cfg = new_cfg
        self.cfg["_source_interval_seconds_by_series"] = _source_intervals_by_series(
            self._collector_cfg
        )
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

        # ops_monitor removed from runtime (C3.3.3)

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

        self._restore_baseline_state()

        self._catalog = new_catalog
        self._baseline_signature = self._baseline_file_signature()
        log.info(
            "config hot-reloaded from %s (rules, freshness and Baseline settings applied)",
            self._config_path.name,
        )
        return True

    def _tables(self) -> list[str]:
        tables = sorted({str(item["bus_table"]) for item in self._catalog})
        if not tables:
            raise RuntimeError("Collector Registry has no enabled series tables for Core")
        return tables

    @staticmethod
    def _pid_is_alive(pid: int, expected_started_at: Any = None) -> bool:
        return is_process_alive(
            pid,
            expected_started_at=expected_started_at,
            reuse_tolerance_seconds=0.25,
        )

    @contextmanager
    def _exclusive_cycle_lock(self) -> Iterator[None]:
        """Enforce one active Core writer per project using an OS-released lock."""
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

        # Prevent a second CoreWorker instance in this Python process from
        # relying on platform-specific same-process byte-range lock semantics.
        if not _PROCESS_CORE_WRITER_GUARD.acquire(blocking=False):
            raise RuntimeError(
                f"Another Core process is already active (PID {os.getpid()}; "
                "a Core writer is already active in this process)."
            )

        lock_path = Path(CORE_WRITER_LOCK_PATH)
        handle = None
        os_locked = False
        cycle_state_set = False
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                handle = lock_path.open("a+b")
            except PermissionError as exc:
                # A Windows byte-range lock can also deny a second process
                # access to the locked byte while opening the persistent file.
                raise RuntimeError(
                    f"Another Core process is already active (PID unknown; "
                    f"OS writer lock {lock_path} is held). "
                    "Run only one Core loop against a given alerts database."
                ) from exc

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                # msvcrt.locking operates on a byte range.
                handle.write(b" ")
                handle.flush()

            try:
                handle.seek(0)
                existing = handle.read().decode("utf-8", errors="replace").strip()
            except PermissionError as exc:
                # Windows may deny reads while another process owns byte 0.
                raise RuntimeError(
                    f"Another Core process is already active (PID unknown; "
                    f"OS writer lock {lock_path} is held). "
                    "Run only one Core loop against a given alerts database."
                ) from exc

            # Migration guard for lock files written by the previous O_EXCL /
            # PID-only implementation. Those files use tab-delimited metadata.
            # Never steal ownership from an old live Core process.
            if existing and not existing.startswith(_CORE_WRITER_LOCK_MARKER):
                parts = existing.split(chr(9))
                try:
                    legacy_pid = int(parts[0])
                except (ValueError, IndexError):
                    try:
                        lock_age = max(0.0, time.time() - lock_path.stat().st_mtime)
                    except OSError:
                        lock_age = 0.0
                    if lock_age < 15:
                        raise RuntimeError(
                            f"Core writer lock is still being initialized at {lock_path}; retry shortly."
                        )
                else:
                    try:
                        legacy_started_at = (
                            float(parts[2]) if len(parts) >= 3 else lock_path.stat().st_mtime
                        )
                    except (ValueError, OSError):
                        try:
                            legacy_started_at = lock_path.stat().st_mtime
                        except OSError:
                            legacy_started_at = None
                    if self._pid_is_alive(legacy_pid, expected_started_at=legacy_started_at):
                        raise RuntimeError(
                            f"Another Core process is already active (PID {legacy_pid}; "
                            f"legacy lock {lock_path}). Run only one Core loop against a given alerts database."
                        )

            # Windows releases the byte-range lock when the process/handle exits.
            # POSIX flock has the same process-lifetime behavior.
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                os_locked = True
            except OSError as exc:
                handle.seek(0)
                try:
                    owner_text = handle.read().decode("utf-8", errors="replace").strip()
                except PermissionError:
                    owner_text = ""
                owner_parts = owner_text.split(chr(9)) if owner_text else []
                owner_pid = "unknown"
                try:
                    if owner_parts and owner_parts[0] == _CORE_WRITER_LOCK_MARKER:
                        owner_pid = str(int(owner_parts[1]))
                    elif owner_parts:
                        owner_pid = str(int(owner_parts[0]))
                except (ValueError, IndexError):
                    pass
                raise RuntimeError(
                    f"Another Core process is already active (PID {owner_pid}; "
                    f"OS writer lock {lock_path} is held). "
                    "Run only one Core loop against a given alerts database."
                ) from exc

            token = chr(9).join((
                _CORE_WRITER_LOCK_MARKER,
                str(os.getpid()),
                f"{time.time():.6f}",
                uuid.uuid4().hex,
            )) + chr(10)
            handle.seek(0)
            handle.truncate(0)
            handle.write(token.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())

            self._cycle_lock_depth = 1
            self._cycle_lock_owner_thread = owner_thread
            cycle_state_set = True
            yield
        finally:
            if cycle_state_set:
                self._cycle_lock_depth = 0
                self._cycle_lock_owner_thread = None
            if os_locked and handle is not None:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                if handle is not None:
                    handle.close()
            finally:
                _PROCESS_CORE_WRITER_GUARD.release()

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
                reload_status = getattr(self, "_config_reload_status", "applied")
                runtime_phase = (
                    "restart_required" if reload_status == "restart_required"
                    else "config_reload_invalid" if reload_status == "invalid"
                    else "cycle"
                )
                self._write_baseline_runtime_status(runtime_phase)

    def _run_once_unlocked(self) -> dict[str, Any]:
        cycle_started = time.monotonic()
        reloaded = self.reload_config_if_changed()

        # Collector Registry changes alter series/table routing and source
        # cadence. Continuing with the startup snapshot could apply the wrong
        # interval or Baseline to newly collected points, so leave the Bus
        # untouched until the operator restarts Core with the new Registry.
        if self._collector_registry_status in {"restart_required", "unavailable"}:
            tables = self._tables()
            try:
                bus_stats = self.bus.stats_many(tables, exact_total=False)
            except Exception:
                bus_stats = {"pending": -1, "total": -1, "processed": -1}
            return {
                "fetched": 0,
                "processed": 0,
                "errors": 0,
                "evaluation_errors": 0,
                "rule_matches": 0,
                "retrying_points": 0,
                "quarantined_points": 0,
                "invalid_samples": 0,
                "stale_samples": 0,
                "baseline_errors": 0,
                "monitored_series": len(self._catalog),
                "config_reloaded": bool(reloaded),
                "config_reload_status": self._collector_registry_status,
                "baseline_reloaded": False,
                "processing_seconds": 0.0,
                "throughput_points_per_second": 0.0,
                "batch_capacity_utilization": 0.0,
                "batch_full": False,
                "bus": bus_stats,
                "cycle_seconds": round(max(0.0, time.monotonic() - cycle_started), 6),
            }

        baseline_reloaded = self.reload_baseline_if_changed()
        self._catalog = _monitored_catalog(self.cfg, self._collector_cfg)
        tables = self._tables()
        pending = self.bus.fetch_pending(self.batch_size, tables=tables)
        missing_bus_tables = tuple(self.bus.last_missing_tables)
        if missing_bus_tables and missing_bus_tables != self._last_missing_bus_tables:
            preview = ", ".join(missing_bus_tables[:20])
            suffix = "..." if len(missing_bus_tables) > 20 else ""
            log.warning(
                "Collector Bus schema is incomplete; Core is continuing with %d/%d Registry tables "
                "(missing=%d: %s%s). Collector startup must initialize the full Registry.",
                len(tables) - len(missing_bus_tables), len(tables),
                len(missing_bus_tables), preview, suffix,
            )
        elif self._last_missing_bus_tables and not missing_bus_tables:
            log.info(
                "Collector Bus schema recovered; all %d Registry tables are now available.",
                len(tables),
            )
        self._last_missing_bus_tables = missing_bus_tables
        processing_started = time.monotonic()
        stats = {
            "fetched": len(pending),
            "processed": 0,
            "errors": 0,
            "evaluation_errors": 0,
            "retrying_points": 0,
            "quarantined_points": 0,
            "invalid_samples": 0,
            "stale_samples": 0,
            "baseline_errors": 0,
            "monitored_series": len(self._catalog),
            "config_reloaded": bool(reloaded),
            "config_reload_status": (
                "restart_required" if self._collector_registry_status == "restart_required"
                else "registry_unavailable" if self._collector_registry_status == "unavailable"
                else str(getattr(self, "_config_reload_status", "applied"))
            ),
            "baseline_reloaded": bool(baseline_reloaded),
        }
        done: list[tuple[str, int]] = []
        recovered_points: list[tuple[str, int]] = []

        def quarantine_invalid_point(
            table: str, point_id: int, series_id: str, reason: str
        ) -> bool:
            """Durably quarantine non-retryable Bus data before acknowledging it."""
            try:
                failure = self.state.record_processing_failure(
                    table, point_id, series_id, reason, max_attempts=1,
                )
            except Exception as exc:
                stats["errors"] += 1
                log.error(
                    "Could not persist Core quarantine; leaving Bus row pending "
                    "table=%s id=%s series=%s reason=%s ledger_error=%s",
                    table, point_id, series_id, reason, exc,
                )
                return False
            if not failure.get("quarantined"):
                # Defensive: max_attempts=1 must always produce QUARANTINED.
                stats["errors"] += 1
                log.error(
                    "Core quarantine ledger returned non-quarantined status "
                    "table=%s id=%s series=%s result=%s",
                    table, point_id, series_id, failure,
                )
                return False
            done.append((table, point_id))
            stats["quarantined_points"] += 1
            stats["invalid_samples"] += 1
            stats["processed"] += 1
            log.error(
                "Core invalid Bus row quarantined table=%s id=%s series=%s reason=%s",
                table, point_id, series_id, reason,
            )
            return True

        for point in pending:
            sid = str(point.get("series_id") or "<missing-series>")
            table_value = point.get("_table")
            if not isinstance(table_value, str) or not table_value:
                raise RuntimeError(f"Bus row {point.get('id')} has no resolved Registry table")
            table = table_value
            point_id = int(point["id"])
            # A4.6.3: isolate Registry mismatches to the offending Bus row.
            # Raising here used to abort the whole cycle and block healthy series.
            expected_table = self._collector_tables.get(sid)
            if expected_table is None:
                quarantine_invalid_point(
                    table, point_id, sid,
                    f"unregistered_or_disabled_series:{sid}",
                )
                continue
            if expected_table != table:
                quarantine_invalid_point(
                    table, point_id, sid,
                    f"bus_table_mismatch:row={table}:registry={expected_table}",
                )
                continue
            raw_value = point.get("value_raw")
            if raw_value is None:
                raw_value = point.get("value")
            if isinstance(raw_value, bool):
                point_value = math.nan
            else:
                try:
                    point_value = float(raw_value)
                except (TypeError, ValueError, OverflowError):
                    point_value = math.nan
            if not math.isfinite(point_value):
                # Invalid source values are never interpreted as zero/NO_MATCH.
                quarantine_invalid_point(
                    table, point_id, sid,
                    f"invalid_sample_value:{point.get('value_raw', point.get('value'))!r}",
                )
                continue

            # Validate the exact source timestamp before slot calculation.
            source_ts = point.get("source_timestamp_ms")
            if source_ts is None:
                source_ts = point.get("timestamp_ms")
            grid_reason = grid_timestamp_error(source_ts)
            if grid_reason and grid_reason not in OFF_GRID_TIMESTAMP_REASONS:
                quarantine_invalid_point(
                    table, point_id, sid,
                    f"invalid_source_timestamp:{source_ts!r}:{grid_reason}",
                )
                continue
            # A valid off-grid source timestamp is accepted unchanged as raw telemetry.
            # LIVE uses that exact instant; Baseline maps it to the nearest 2-minute slot.
            try:
                # Canonical rule evaluation is the only point-decision path.
                # Every accepted point runs through the canonical Evaluator.
                # LIVE rules must not depend on the presence/readiness of a Baseline.
                bl_state = self._bl_states.setdefault(sid, {})
                bl_state_before = deepcopy(bl_state)
                try:
                    result = process_point(
                        point, self.baseline,
                        bl_state=bl_state,
                        core_cfg=self.cfg,
                        evaluations=self.evaluations,
                        config_revision=getattr(self, "_loaded_config_revision", None),
                    )
                    if result.get("skip_reason") in {
                        "source_data_too_old", "future_source_timestamp"
                    }:
                        # A non-current point is a terminal disposition, not a
                        # transient processing failure. Persist that disposition
                        # in the existing quarantine ledger before ACK so stale
                        # rows cannot remain invisible or be re-evaluated forever.
                        stale_reason = str(result.get("skip_reason"))
                        try:
                            disposition = self.state.record_processing_failure(
                                table,
                                point_id,
                                sid,
                                (
                                    f"non_current_source_sample:{stale_reason}:"
                                    f"source_lag_seconds={result.get('source_lag_seconds')}:"
                                    f"freshness_limit_seconds={result.get('freshness_limit_seconds')}"
                                ),
                                max_attempts=1,
                            )
                        except Exception as ledger_exc:
                            raise RuntimeError(
                                f"could_not_persist_stale_sample_disposition:{ledger_exc}"
                            ) from ledger_exc
                        if not disposition.get("quarantined"):
                            raise RuntimeError(
                                "stale_sample_disposition_not_terminal:"
                                f"{disposition}"
                            )
                        stats["stale_samples"] = stats.get("stale_samples", 0) + 1
                        stats["quarantined_points"] += 1
                        stats["processed"] += 1
                        done.append((table, point_id))
                        log.warning(
                            "Core stale sample durably quarantined series=%s point_id=%s "
                            "reason=%s source_lag_seconds=%s limit_seconds=%s",
                            sid, point_id, stale_reason,
                            result.get("source_lag_seconds"),
                            result.get("freshness_limit_seconds"),
                        )
                        continue
                    candidate_bl_state = (
                        result.get("bl_state")
                        if isinstance(result.get("bl_state"), dict)
                        else bl_state
                    )
                    if result.get("label") == "MATCH":
                        stats["rule_matches"] = stats.get("rule_matches", 0) + 1
                    elif result.get("label") == "ERROR":
                        # process_point persists canonical ERROR decisions as
                        # durable evaluations instead of raising. Surface them
                        # in cycle health so the loop cannot report a false OK.
                        stats["errors"] += 1
                        stats["evaluation_errors"] += 1
                        failed_rules = [
                            f"{item.get('rule_id')}:{item.get('reason') or 'unspecified'}"
                            for item in (result.get("canonical_rules") or [])
                            if isinstance(item, dict) and str(item.get("status") or "").upper() == "ERROR"
                        ]
                        log.error(
                            "Core canonical evaluation produced durable ERROR "
                            "series=%s point_id=%s rules=%s",
                            sid, point_id, "; ".join(failed_rules)[:2000] or "unknown",
                        )
                except Exception:
                    bl_state.clear()
                    bl_state.update(bl_state_before)
                    self._bl_states[sid] = bl_state
                    raise

                # Persist state checkpoints before acknowledging the bus row. The
                # per-series timestamp cursor prevents replay after a process restart.
                candidate_states = dict(self._bl_states)
                candidate_states[sid] = candidate_bl_state
                try:
                    self.state.save_engine_states({
                        "baseline_detector": candidate_states,
                    })
                except Exception:
                    # process_point mutates the in-memory cursor before the
                    # checkpoint write. If durable persistence fails, restore
                    # the prior cursor as well; otherwise a later point could
                    # advance it and make this still-pending Bus row look already
                    # completed during its retry.
                    self._bl_states[sid] = deepcopy(bl_state_before)
                    raise
                # Publish the in-memory cursor only after its durable checkpoint
                # succeeds.
                self._bl_states[sid] = candidate_bl_state
                if result.get("skip_reason") not in {
                    "source_data_too_old", "future_source_timestamp"
                }:
                    try:
                        self.health_tracker.observe(sid, int(source_ts))
                    except Exception as health_exc:
                        # Health bookkeeping is observational; a failure here
                        # must not retry a point whose evaluations and cursor
                        # have already been durably committed.
                        log.warning(
                            "Health tracker update failed after point commit series=%s: %s: %s",
                            sid, type(health_exc).__name__, health_exc,
                        )
                done.append((table, point_id))
                recovered_points.append((table, point_id))
                stats["processed"] += 1
            except Exception as exc:
                stats["errors"] += 1
                error_text = f"{type(exc).__name__}: {exc}"
                try:
                    failure = self.state.record_processing_failure(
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

        if recovered_points:
            try:
                # The Bus row is not acknowledged until its retry ledger is
                # durably moved out of RETRYING. If this commit fails, leave the
                # point pending so a later cycle can retry the recovery update.
                self.state.mark_processing_recovered(recovered_points)
            except Exception as exc:
                raise RuntimeError(
                    f"Could not persist recovered processing ledger rows; Bus acknowledgement deferred: {type(exc).__name__}: {exc}"
                ) from exc
        self.bus.mark_processed_grouped(done)
        try:
            stats["bus"] = self.bus.stats_many(tables, exact_total=False)
        except Exception as exc:
            stats["bus"] = {"pending": -1, "total": -1, "processed": -1}
            stats["errors"] += 1
            log.warning(f"Core bus statistics unavailable: {exc}")
        # Canonical Rule matches are exposed directly; legacy Alert lifecycle
        # tables are intentionally not queried by the product processing path.
        stats["cycle_seconds"] = round(max(0.0, time.monotonic() - cycle_started), 6)

        return stats

    def run_loop(self) -> None:
        """Compatibility service loop with bounded retry and backlog-aware pacing.

        The supported production entrypoint is run_core.py loop, which additionally
        supervises worker reconstruction and is protected by the Windows launcher.
        This method remains safe for integrations that still call it directly.
        """
        consecutive_failures = 0
        with self.exclusive_service_lock():
            while True:
                started = time.monotonic()
                try:
                    stats = self.run_once()
                except KeyboardInterrupt:
                    log.warning("Core compatibility loop stopped by operator after interrupt")
                    return
                except SystemExit as exc:
                    consecutive_failures += 1
                    log.error(
                        "Unexpected SystemExit intercepted in CoreWorker.run_loop code=%r failures=%d",
                        exc.code, consecutive_failures,
                    )
                    time.sleep(float(min(30, 2 ** min(consecutive_failures - 1, 5))))
                    continue
                except BaseException as exc:
                    consecutive_failures += 1
                    log.exception(
                        "Core compatibility loop recovered from throwable type=%s failures=%d",
                        type(exc).__name__, consecutive_failures,
                    )
                    time.sleep(float(min(30, 2 ** min(consecutive_failures - 1, 5))))
                    continue

                consecutive_failures = 0
                elapsed = time.monotonic() - started
                bus_stats = stats.get("bus") if isinstance(stats.get("bus"), dict) else {}
                try:
                    pending = int(bus_stats.get("pending"))
                except (TypeError, ValueError, OverflowError):
                    pending = -1
                if pending > 0:
                    delay = max(1.0, min(5.0, self.poll_seconds / 10.0))
                else:
                    delay = max(1.0, self.poll_seconds - elapsed)
                time.sleep(delay)
