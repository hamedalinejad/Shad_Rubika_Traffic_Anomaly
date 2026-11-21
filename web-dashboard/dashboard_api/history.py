"""Web API for starting, monitoring, stopping, and browsing History Collector runs.

The dashboard is only a control plane. All Grafana queries, extraction, CSV writing,
ten-second request deadlines, the initial pass, one full verification pass and
manifest generation run in the Python History Collector.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

PROJECT_ROOT = Path(__file__).resolve().parents[2]
HISTORY_CONFIG = PROJECT_ROOT / "history_collector" / "config.json"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RUN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ACTIVE_LOCK = threading.RLock()
_ACTIVE_JOB: dict[str, Any] | None = None
MAX_BODY_BYTES = 16 * 1024
MAX_DURATION_DAYS = 3650

# The dashboard API runs from the repository root in normal deployment, but
# keep the helper import reliable for direct/importlib-based server startup.
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from process_utils import is_process_alive


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class HistoryApiError(RuntimeError):
    """Expected, user-safe History Collector API error."""


def _load_history_settings() -> tuple[dict[str, Any], Path, str, int]:
    try:
        config = json.loads(HISTORY_CONFIG.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise HistoryApiError(f"History Collector config not found: {HISTORY_CONFIG}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise HistoryApiError(f"Cannot read History Collector config: {exc}") from exc
    if not isinstance(config, dict):
        raise HistoryApiError("history_collector/config.json must contain a JSON object")
    output = config.get("output") or {}
    source = config.get("source") or {}
    if not isinstance(output, dict) or not isinstance(source, dict):
        raise HistoryApiError("History Collector output and source sections must be JSON objects.")
    output_value = output.get("directory") or "raw_collector"
    output_root = Path(str(output_value)).expanduser()
    if not output_root.is_absolute():
        output_root = (PROJECT_ROOT / output_root).resolve()
    else:
        output_root = output_root.resolve()
    canonical_history_root = (PROJECT_ROOT / "raw_collector").resolve()
    if output_root != canonical_history_root:
        raise HistoryApiError(
            "History Collector output.directory must resolve to the single storage root: "
            f"{canonical_history_root}"
        )
    timezone_name = str(config.get("timezone") or "Asia/Tehran")
    selected = source.get("panel_files") or []
    if not isinstance(selected, list) or not selected:
        raise HistoryApiError("source.panel_files must be a non-empty array.")
    query_dir = Path(str(source.get("queries_dir") or "config/queries"))
    if not query_dir.is_absolute():
        query_dir = (PROJECT_ROOT / query_dir).resolve()
    available_files = sorted((item for item in query_dir.glob("*.json") if item.is_file()), key=lambda item: item.name.casefold())
    available_by_name = {item.name.casefold(): item for item in available_files}
    available_by_stem = {item.stem.casefold(): item for item in available_files}
    if selected == ["*"]:
        selected_files = list(available_files)
    else:
        selected_files = []
        seen_files = set()
        unknown_selectors = []
        for selector in selected:
            if not isinstance(selector, str) or not selector.strip():
                unknown_selectors.append(str(selector))
                continue
            path_match = available_by_name.get(selector.casefold())
            if path_match is None and not selector.casefold().endswith(".json"):
                path_match = available_by_stem.get(Path(selector).stem.casefold())
            if path_match is None:
                unknown_selectors.append(selector)
            elif path_match.name.casefold() not in seen_files:
                selected_files.append(path_match)
                seen_files.add(path_match.name.casefold())
        if unknown_selectors:
            raise HistoryApiError("History Collector query file(s) are missing: " + ", ".join(unknown_selectors[:20]))
    # The shared Collector Registry is authoritative for which query files remain active.
    registry_path = PROJECT_ROOT / "config" / "collector.json"
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HistoryApiError(f"Cannot read Collector Registry for History Collector: {exc}") from exc
    if not isinstance(registry, dict):
        raise HistoryApiError("Collector Registry must be a JSON object.")
    enabled_query_files = {
        Path(str(row.get("query_file") or "").replace(chr(92), "/")).name.casefold()
        for row in (registry.get("series") or [])
        if isinstance(row, dict) and row.get("enabled") is True and row.get("query_file")
    }
    panel_count = sum(1 for item in selected_files if item.name.casefold() in enabled_query_files)
    if panel_count < 1:
        raise HistoryApiError("No configured History Collector query files were found.")
    return config, output_root, timezone_name, panel_count


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        return payload if isinstance(payload, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _manifest_path(run_dir: Path) -> Path:
    return run_dir / "collection_manifest.json"


def _read_run(run_dir: Path, *, include_log: bool = False) -> dict[str, Any] | None:
    manifest = _read_json(_manifest_path(run_dir))
    if manifest is None:
        return None
    result: dict[str, Any] = {
        "manifest": manifest,
        "progress": _read_json(run_dir / "progress.json"),
        "date": run_dir.parent.name,
        "run_id": run_dir.name,
        "stop_requested": (run_dir / "stop.request").is_file(),
    }
    if include_log:
        log_path = run_dir / "collector.log"
        try:
            with log_path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 24000))
                result["log_tail"] = handle.read().decode("utf-8", errors="replace")
        except OSError:
            result["log_tail"] = ""
    return result


_RUN_LIST_CACHE_LOCK = threading.Lock()
_RUN_LIST_CACHE: dict[str, tuple[float, list[Path]]] = {}
_RUN_LIST_CACHE_TTL_SECONDS = 5.0


def _iter_runs(output_root: Path) -> list[Path]:
    runs: list[Path] = []
    if not output_root.is_dir():
        return runs
    try:
        with os.scandir(output_root) as entries:
            day_dirs = sorted(
                (
                    Path(entry.path) for entry in entries
                    if entry.is_dir() and _DATE_RE.fullmatch(entry.name)
                ),
                key=lambda item: item.name,
                reverse=True,
            )
    except OSError:
        return runs
    for day_dir in day_dirs:
        try:
            with os.scandir(day_dir) as entries:
                children = sorted(
                    (
                        Path(entry.path) for entry in entries
                        if entry.is_dir() and _RUN_RE.fullmatch(entry.name)
                    ),
                    key=lambda item: item.name,
                    reverse=True,
                )
        except OSError:
            continue
        runs.extend(children)
    return runs


def _iter_runs_for_listing(output_root: Path) -> list[Path]:
    """Cache directory names for the frequently polled history-list endpoint only.

    Active-run detection and start-lock checks continue to use the uncached
    _iter_runs() path, so a new run is never hidden from lifecycle decisions.
    """
    cache_key = str(output_root.resolve())
    now = time.monotonic()
    with _RUN_LIST_CACHE_LOCK:
        cached = _RUN_LIST_CACHE.get(cache_key)
        if cached and now - cached[0] < _RUN_LIST_CACHE_TTL_SECONDS:
            return list(cached[1])
        runs = _iter_runs(output_root)
        _RUN_LIST_CACHE[cache_key] = (now, runs)
        return list(runs)


def _latest_run(output_root: Path) -> dict[str, Any] | None:
    for run_dir in _iter_runs(output_root):
        result = _read_run(run_dir, include_log=True)
        if result is not None:
            return result
    return None


def _pid_alive(pid: Any, expected_started_at: Any = None) -> bool:
    """Use the shared cross-platform liveness check; tolerate Windows SystemError."""
    return is_process_alive(pid, expected_started_at=expected_started_at)


@contextmanager
def _history_start_lock(output_root: Path):
    """Cross-process guard for the short check-and-spawn critical section."""
    output_root.mkdir(parents=True, exist_ok=True)
    lock_path = output_root / ".history-collector-start.lock"
    descriptor: int | None = None
    for _attempt in range(2):
        try:
            descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                descriptor = None
                json.dump({"pid": os.getpid(), "created_at_utc": _utc_now()}, handle)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            break
        except FileExistsError:
            lock_owner = _read_json(lock_path) or {}
            if lock_owner and _pid_alive(lock_owner.get("pid"), lock_owner.get("created_at_utc")):
                raise HistoryApiError("A history collection is already running or being initialized.")
            try:
                lock_age = max(0.0, time.time() - lock_path.stat().st_mtime)
            except FileNotFoundError:
                continue
            if not lock_owner and lock_age < 15:
                # Another process created the exclusive lock but has not
                # finished writing its owner record yet.
                raise HistoryApiError("A history collection is already running or being initialized.")
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass
    else:
        raise HistoryApiError("Unable to acquire the History Collector startup lock.")
    try:
        yield
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def _started_age_seconds(manifest: dict[str, Any]) -> float | None:
    raw = manifest.get("started_at_utc")
    if not raw:
        return None
    try:
        normalized = str(raw).strip()
        parsed = datetime.fromisoformat(normalized[:-1] + "+00:00" if normalized.endswith("Z") else normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _live_run_from_disk(output_root: Path) -> dict[str, Any] | None:
    active_statuses = {"starting", "running", "stopping"}
    for run_dir in _iter_runs(output_root):
        result = _read_run(run_dir)
        if not result:
            continue
        manifest = result["manifest"]
        if manifest.get("status") not in active_statuses:
            continue

        # The parent publishes process identity in a separate atomic file.
        # Reading it independently avoids racing the child, which owns and
        # continuously updates collection_manifest.json.
        identity = _read_json(run_dir / "worker_identity.json") or {}
        pid = identity.get("pid") or manifest.get("process_id")
        age = _started_age_seconds(manifest)
        if pid is None and age is not None and age <= 120:
            # Allow the short hand-off window before either process identity
            # record becomes visible on disk.
            result = _read_run(run_dir, include_log=True) or result
            result["active"] = True
            result["run_dir"] = run_dir
            return result
        expected_started_at = (
            identity.get("launch_observed_at_utc")
            or manifest.get("process_launch_observed_at_utc")
            or manifest.get("started_at_utc")
        )
        if pid is not None and _pid_alive(pid, expected_started_at):
            result = _read_run(run_dir, include_log=True) or result
            result["active"] = True
            result["run_dir"] = run_dir
            return result

        # The API server may have restarted while its child was killed, or it
        # may have died between the initial manifest and PID publication. Do
        # not leave a phantom "running" collection that blocks future runs.
        manifest["status"] = "failed"
        manifest["fatal_error"] = (
            "History Collector worker process was not found after server recovery."
            if pid is not None else
            "History Collector startup did not publish a worker process ID."
        )
        manifest["interrupted_during_server_restart"] = True
        manifest["completed_at_utc"] = _utc_now()
        try:
            _write_json_atomic(_manifest_path(run_dir), manifest)
            result["manifest"] = manifest
            result["active"] = False
        except OSError:
            result["active"] = False
            result["recovery_error"] = "Could not persist interrupted-run reconciliation."
    return None


def _current_run(output_root: Path) -> dict[str, Any] | None:
    global _ACTIVE_JOB
    with _ACTIVE_LOCK:
        job = _ACTIVE_JOB
        if job:
            run_dir = Path(job["run_dir"])
            result = _read_run(run_dir, include_log=True)
            process = job.get("process")
            if process is not None:
                return_code = process.poll()
                if return_code is None:
                    if result is not None:
                        result["active"] = True
                    return result
                if result is not None:
                    manifest = result["manifest"]
                    manifest["process_exit_code"] = return_code
                    if manifest.get("status") in {"starting", "running", "stopping"}:
                        manifest["status"] = "failed"
                        manifest["fatal_error"] = "Collector process exited before writing a final state."
                        manifest["completed_at_utc"] = _utc_now()
                    try:
                        _write_json_atomic(_manifest_path(run_dir), manifest)
                    except OSError as exc:
                        result["status_persist_error"] = f"{type(exc).__name__}: {exc}"
                    result["manifest"] = manifest
            if result is not None:
                result["active"] = False
            return result
    live = _live_run_from_disk(output_root)
    if live:
        return live
    latest = _latest_run(output_root)
    if latest:
        latest["active"] = False
    return latest


def _summary_item(run: dict[str, Any]) -> dict[str, Any]:
    manifest = run.get("manifest") or {}
    summary = manifest.get("summary") or {}
    requested = manifest.get("requested_range") or {}
    return {
        "date": run.get("date"),
        "run_id": run.get("run_id"),
        "status": manifest.get("status", "unknown"),
        "started_at_local": manifest.get("started_at_local"),
        "started_at_utc": manifest.get("started_at_utc"),
        "completed_at_utc": manifest.get("completed_at_utc"),
        "duration_days": requested.get("duration_days"),
        "start_local": requested.get("start_local"),
        "end_local": requested.get("end_local"),
        "timezone": requested.get("timezone"),
        "total_panels": summary.get("total_panels", len(manifest.get("panels") or [])),
        "completed_panels": summary.get("completed_panels", 0),
        "successful_panels": summary.get("successful_panels", 0),
        "failed_panels": summary.get("failed_panels", 0),
        "verification_failed_panels": summary.get("verification_failed_panels", manifest.get("verification_failed_panels", 0)),
        "total_rows": summary.get("total_rows", 0),
        "output_directory": (manifest.get("storage") or {}).get("output_directory"),
    }


def _collections_payload(output_root: Path, limit: int) -> dict[str, Any]:
    runs = _iter_runs_for_listing(output_root)
    items: list[dict[str, Any]] = []
    folder_counts: dict[str, int] = {}
    for run_dir in runs:
        folder_counts[run_dir.parent.name] = folder_counts.get(run_dir.parent.name, 0) + 1
    # The list endpoint only needs manifest summaries for the newest page;
    # scanning every historical JSON manifest every 2.5 seconds scales poorly.
    for run_dir in runs[:limit]:
        result = _read_run(run_dir)
        if result is not None:
            items.append(_summary_item(result))
    folders = [
        {"date": date, "collections_count": count}
        for date, count in sorted(folder_counts.items(), reverse=True)
    ]
    return {"items": items, "folders": folders, "total": len(runs)}


def _safe_run_dir(output_root: Path, date: str, run_id: str) -> Path:
    if not _DATE_RE.fullmatch(date) or not _RUN_RE.fullmatch(run_id):
        raise HistoryApiError("Invalid collection date or run identifier.")
    try:
        parsed_date = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HistoryApiError("Invalid calendar date.") from exc
    if parsed_date.isoformat() != date:
        raise HistoryApiError("Invalid calendar date.")

    root = output_root.resolve()
    day_dir = (root / date).resolve()
    try:
        day_dir.relative_to(root)
    except ValueError as exc:
        raise HistoryApiError("Date folder resolves outside the configured storage root.") from exc
    if day_dir.parent != root:
        raise HistoryApiError("Invalid date folder path.")
    candidate = (day_dir / run_id).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise HistoryApiError("Run folder resolves outside the configured storage root.") from exc
    if candidate.parent != day_dir:
        raise HistoryApiError("Invalid run folder path.")
    return candidate


def _json_body(handler) -> dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length") or "0")
    except ValueError as exc:
        raise HistoryApiError("Invalid Content-Length header.") from exc
    if length < 0 or length > MAX_BODY_BYTES:
        raise HistoryApiError(f"Request body must be at most {MAX_BODY_BYTES} bytes.")
    raw = handler.rfile.read(length) if length else b"{}"
    if length and len(raw) != length:
        raise HistoryApiError("Request body ended before Content-Length bytes were received.")
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HistoryApiError("Request body must be valid UTF-8 JSON.") from exc
    if not isinstance(payload, dict):
        raise HistoryApiError("Request body must be a JSON object.")
    return payload


def _start_collection(days: Any, series_ids: Any = None) -> dict[str, Any]:
    global _ACTIVE_JOB
    if isinstance(days, bool):
        raise HistoryApiError("days must be an integer between 1 and 3650.")
    try:
        duration = int(days)
    except (TypeError, ValueError) as exc:
        raise HistoryApiError("days must be an integer between 1 and 3650.") from exc
    if str(duration) != str(days).strip() or not 1 <= duration <= MAX_DURATION_DAYS:
        raise HistoryApiError("days must be a whole number between 1 and 3650.")

    config, output_root, timezone_name, panel_count = _load_history_settings()
    selected_series_ids: list[str] = []
    selected_query_files: list[str] = []
    if series_ids is not None:
        if not isinstance(series_ids, list) or not series_ids:
            raise HistoryApiError("series_ids must be a non-empty array when supplied.")
        normalized_ids: list[str] = []
        for value in series_ids:
            if not isinstance(value, str) or not value.strip():
                raise HistoryApiError("Each selected Series ID must be a non-empty string.")
            sid = value.strip()
            if sid in normalized_ids:
                raise HistoryApiError(f"Duplicate Series ID selected: {sid}")
            normalized_ids.append(sid)
        registry_path = PROJECT_ROOT / "config" / "collector.json"
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HistoryApiError(f"Cannot read Collector Registry: {exc}") from exc
        available = {
            str(row.get("series_id") or "").strip(): str(row.get("query_file") or "").replace(chr(92), "/").rsplit("/", 1)[-1]
            for row in (registry.get("series") or [])
            if isinstance(row, dict) and row.get("enabled") is True
        }
        unknown = [sid for sid in normalized_ids if sid not in available or not available[sid]]
        if unknown:
            raise HistoryApiError("Selected Series ID(s) are disabled or missing a query file: " + ", ".join(unknown[:20]))
        query_dir = Path(str((config.get("source") or {}).get("queries_dir") or "config/queries"))
        if not query_dir.is_absolute():
            query_dir = (PROJECT_ROOT / query_dir).resolve()
        seen_query_files: dict[str, str] = {}
        for sid in normalized_ids:
            query_file = available[sid]
            query_key = query_file.casefold()
            previous_series = seen_query_files.get(query_key)
            if previous_series is not None:
                raise HistoryApiError(
                    f"Selected Series IDs {previous_series} and {sid} resolve to the same query file {query_file}; "
                    "one query file must map to exactly one selected Series."
                )
            seen_query_files[query_key] = sid
            query_path = (query_dir / query_file).resolve()
            try:
                query_path.relative_to(query_dir.resolve())
            except ValueError as exc:
                raise HistoryApiError(f"Query file path for {sid} escapes the configured queries directory.") from exc
            if not query_path.is_file():
                raise HistoryApiError(f"Query file for {sid} was not found: {query_file}")
            selected_query_files.append(query_file)
        selected_series_ids = normalized_ids
        panel_count = len(selected_query_files)
    else:
        registry_path = PROJECT_ROOT / "config" / "collector.json"
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HistoryApiError(f"Cannot read Collector Registry: {exc}") from exc
        configured_names: set[str] = set()
        for value in ((config.get("source") or {}).get("panel_files") or []):
            if isinstance(value, str) and value.strip() and value != "*":
                configured_names.add(Path(value).name.casefold())
                configured_names.add(Path(value).stem.casefold())
        selected_series_ids = [
            str(row.get("series_id") or "").strip()
            for row in (registry.get("series") or [])
            if isinstance(row, dict) and row.get("enabled") is True and row.get("query_file")
            and (
                not configured_names
                or Path(str(row.get("query_file"))).name.casefold() in configured_names
                or Path(str(row.get("query_file"))).stem.casefold() in configured_names
            )
        ]
    try:
        from history_collector.config import resolve_timezone
        local_tz = resolve_timezone(timezone_name)
    except Exception as exc:
        raise HistoryApiError(f"Configured timezone is unavailable: {exc}") from exc
    now = datetime.now(local_tz)
    date_token = now.strftime("%Y-%m-%d")
    run_id = now.strftime("%H%M%S") + "_" + uuid.uuid4().hex[:8]
    run_dir = _safe_run_dir(output_root, date_token, run_id)
    manifest_path = _manifest_path(run_dir)
    progress_path = run_dir / "progress.json"
    stop_path = run_dir / "stop.request"
    log_path = run_dir / "collector.log"

    with _history_start_lock(output_root), _ACTIVE_LOCK:
        if _ACTIVE_JOB:
            active_process = _ACTIVE_JOB.get("process")
            if active_process is not None and active_process.poll() is None:
                raise HistoryApiError("A history collection is already running.")
        disk_active = _live_run_from_disk(output_root)
        if disk_active:
            raise HistoryApiError("A history collection is already running; stop or wait for it to finish.")

        run_dir.mkdir(parents=True, exist_ok=False)
        start_time = now.isoformat()
        initial = {
            "schema_version": 1,
            "run_id": run_id,
            "status": "starting",
            "started_at_local": start_time,
            "started_at_utc": _utc_now(),
            "process_id": None,
            "requested_range": {
                "duration_days": duration,
                "timezone": timezone_name,
                "series_ids": selected_series_ids,
            },
            "source": {
                "configured_panel_count": panel_count,
                "selected_series_ids": selected_series_ids,
                "selected_query_files": selected_query_files or None,
            },
            "storage": {
                "daily_folder": date_token,
                "run_folder": run_id,
                "output_directory": str(run_dir),
            },
            "summary": {
                "total_panels": panel_count,
                "completed_panels": 0,
                "successful_panels": 0,
                "failed_panels": 0,
                "total_rows": 0,
                "progress_percent": 0,
            },
            "panels": [],
            "errors": [],
        }
        _write_json_atomic(manifest_path, initial)
        _write_json_atomic(progress_path, {
            "schema_version": 1,
            "run_id": run_id,
            "status": "starting",
            "current_panel": None,
            "total_panels": panel_count,
            "completed_panels": 0,
            "progress_percent": 0,
            "updated_at_utc": _utc_now(),
        })

        command = [
            sys.executable,
            str(PROJECT_ROOT / "history_collector" / "run.py"),
            "--days", str(duration),
            "--yes",
            "--run-id", run_id,
            "--output-dir", str(run_dir),
            "--manifest-path", str(manifest_path),
            "--progress-file", str(progress_path),
            "--stop-file", str(stop_path),
        ]
        for query_file in selected_query_files:
            command.extend(["--panel", query_file])
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        with log_path.open("ab") as log_handle:
            try:
                process = subprocess.Popen(
                    command,
                    cwd=str(PROJECT_ROOT),
                    stdin=subprocess.DEVNULL,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    env=environment,
                    creationflags=creation_flags,
                    close_fds=True,
                )
            except OSError as exc:
                initial["status"] = "failed"
                initial["fatal_error"] = f"Unable to start Python worker: {exc}"
                initial["completed_at_utc"] = _utc_now()
                _write_json_atomic(manifest_path, initial)
                raise HistoryApiError(f"Cannot launch the History Collector: {exc}") from exc

        # Keep the parent's process identity separate from the child's live
        # manifest updates. A read/modify/replace of the manifest here can race
        # with the child and overwrite a fresh startup failure or progress state.
        try:
            _write_json_atomic(run_dir / "worker_identity.json", {
                "pid": process.pid,
                # Record immediately after Popen returns so Windows PID-reuse
                # checks can distinguish this worker from a recycled PID.
                "launch_observed_at_utc": _utc_now(),
            })
        except Exception as exc:
            # If the run cannot be made discoverable on disk, stop the child
            # instead of leaving an unmanaged History Collector process behind.
            try:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        try:
                            process.wait(timeout=5)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
            except OSError:
                pass
            failed = _read_json(manifest_path) or initial
            failed["status"] = "failed"
            failed["fatal_error"] = f"Unable to persist History Collector process identity; worker was stopped: {exc}"
            failed["completed_at_utc"] = _utc_now()
            try:
                _write_json_atomic(manifest_path, failed)
            except Exception:
                pass
            raise HistoryApiError(
                f"Cannot record History Collector process identity; worker was stopped: {exc}"
            ) from exc
        _ACTIVE_JOB = {
            "process": process,
            "run_dir": str(run_dir),
            "run_id": run_id,
            "date": date_token,
            "stop_path": str(stop_path),
        }

    return {
        "ok": True,
        "active": True,
        "date": date_token,
        "run_id": run_id,
        "days": duration,
        "configured_panels": panel_count,
        "output_directory": str(run_dir),
        "message": "History collection process started.",
    }


def _stop_collection(output_root: Path) -> dict[str, Any]:
    global _ACTIVE_JOB
    with _ACTIVE_LOCK:
        job = _ACTIVE_JOB
        if job:
            process = job.get("process")
            if process is not None and process.poll() is None:
                stop_path = Path(job["stop_path"])
                stop_path.touch(exist_ok=True)
                return {
                    "ok": True,
                    "stop_requested": True,
                    "run_id": job.get("run_id"),
                    "message": "Stop requested. The current panel request will finish before the worker stops.",
                }
        live = _live_run_from_disk(output_root)
        if live:
            run_dir = Path(live["run_dir"])
            (run_dir / "stop.request").touch(exist_ok=True)
            return {
                "ok": True,
                "stop_requested": True,
                "run_id": live.get("run_id"),
                "message": "Stop requested for the active collection.",
            }
    raise HistoryApiError("There is no active history collection to stop.")


def handle_history_get(handler, path: str, parsed, services: dict | None = None) -> bool:
    if path == "/api/history/info":
        try:
            _config, output_root, timezone_name, panel_count = _load_history_settings()
            handler.send_json(200, {
                "ok": True,
                "timezone": timezone_name,
                "configured_panels": panel_count,
                "output_root": str(output_root),
                "selection_mode": "per-series",
                "max_duration_days": MAX_DURATION_DAYS,
            })
        except HistoryApiError as exc:
            handler.send_json(503, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/history/status":
        try:
            _config, output_root, _timezone_name, _panel_count = _load_history_settings()
            current = _current_run(output_root)
            handler.send_json(200, {
                "ok": True,
                "active": bool(current and current.get("active")),
                "current": current,
            })
        except HistoryApiError as exc:
            handler.send_json(503, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/history/collections":
        try:
            _config, output_root, _timezone_name, _panel_count = _load_history_settings()
            query = parse_qs(parsed.query)
            try:
                limit = int((query.get("limit") or ["100"])[0])
            except ValueError:
                limit = 100
            limit = max(1, min(limit, 500))
            handler.send_json(200, _collections_payload(output_root, limit))
        except HistoryApiError as exc:
            handler.send_json(503, {"ok": False, "error": str(exc)})
        return True

    prefix = "/api/history/collections/"
    if path.startswith(prefix):
        try:
            parts = path[len(prefix):].split("/")
            if len(parts) != 2:
                raise HistoryApiError("Collection route must include date and run ID.")
            _config, output_root, _timezone_name, _panel_count = _load_history_settings()
            run_dir = _safe_run_dir(output_root, parts[0], parts[1])
            result = _read_run(run_dir, include_log=True)
            if result is None:
                handler.send_json(404, {"ok": False, "error": "Collection manifest not found."})
            else:
                handler.send_json(200, result)
        except HistoryApiError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        return True
    return False


def handle_history_post(handler, path: str, parsed, services: dict | None = None) -> bool:
    if path == "/api/history/start":
        try:
            payload = _json_body(handler)
            result = _start_collection(payload.get("days"), payload.get("series_ids"))
            handler.send_json(202, result)
        except HistoryApiError as exc:
            status = 409 if "already running" in str(exc).casefold() else 400
            handler.send_json(status, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/history/stop":
        try:
            _json_body(handler)
            _config, output_root, _timezone_name, _panel_count = _load_history_settings()
            handler.send_json(202, _stop_collection(output_root))
        except HistoryApiError as exc:
            status = 409 if "no active" in str(exc).casefold() else 400
            handler.send_json(status, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    return False
