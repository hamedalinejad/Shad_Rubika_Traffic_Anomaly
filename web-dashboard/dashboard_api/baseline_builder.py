"""Control-plane API for the Python Baseline Studio worker."""
from __future__ import annotations

import csv
import hashlib
from concurrent.futures import Future, ThreadPoolExecutor
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BASELINE_CONFIG_PATH = PROJECT_ROOT / "config" / "baseline.json"
CREATOR_CONFIG_PATH = PROJECT_ROOT / "config" / "baseline_creator.json"
COLLECTOR_CONFIG_PATH = PROJECT_ROOT / "config" / "collector.json"
CORE_CONFIG_PATH = PROJECT_ROOT / "config" / "core.json"
_RUN_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}$")
_ACTIVE_LOCK = threading.RLock()
_ACTIVE_JOB: dict[str, Any] | None = None
_SHADOW_CACHE_LOCK = threading.RLock()
_SHADOW_ARTIFACT_CACHE: OrderedDict[str, tuple[int, int, str, dict[int, dict[str, Any]]]] = OrderedDict()
_SHADOW_ARTIFACT_CACHE_MAX = 256
_SHADOW_ARTIFACT_CACHE_ROWS = 5_040  # seven days at the canonical two-minute cadence
# Formula V4's first 91-day walk-forward build is CPU-heavy. Keep it off the
# HTTP request thread; subsequent identical requests poll this process-local job.
_SHADOW_BACKGROUND_LOCK = threading.RLock()
_SHADOW_BACKGROUND_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="formula-v4-shadow")
_SHADOW_BACKGROUND_JOBS: dict[str, dict[str, Any]] = {}
# Waiting jobs retain the latest requested payload and are rechecked through the
# status endpoint. They do not occupy the single CPU-bound Formula executor.
_SHADOW_WAITING_JOBS: dict[str, dict[str, Any]] = {}
_SHADOW_READINESS_RECHECK_SECONDS = 25.0
MAX_BODY_BYTES = 16 * 1024
MAX_WINDOW_DAYS = 3650


def _utc_now() -> str:
    """Return a consistent UTC timestamp for API-managed Baseline run records."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

# Make the shared process identity helper available for both script and imported startup.
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from process_utils import is_process_alive
from dashboard_api.web_dashboard_live_formula_v3 import (
    build_live_formula_v3_shadow,
    _FORMULA_ALGORITHM_REVISION,
    _FORMULA_ARTIFACT_SCHEMA_VERSION,
)
from collector_v4.baseline_source import (
    load_v4_registry, read_graph_revision_token,
    read_paired_model_window_health, formula_v4_minimum_history_days,
    formula_v4_minimum_source_coverage_ratio, formula_v4_model_config_sha256,
    _initial_backfill_not_ready_message,
)


class BaselineStudioError(RuntimeError):
    """Expected, user-safe Baseline Studio API error."""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise BaselineStudioError(f"Required configuration is missing: {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise BaselineStudioError(f"Cannot read configuration {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise BaselineStudioError(f"Configuration must be a JSON object: {path}")
    return value


def _current_formula_artifact_identity() -> tuple[str, str, int]:
    """Return the exact Formula config/algorithm identity required for display.

    Historical CSVs are immutable run artifacts. They may only be presented as
    the current Baseline when their model config, algorithm revision and schema
    match the code/config currently loaded by the dashboard process.
    """
    baseline_config = _read_json(BASELINE_CONFIG_PATH)
    algorithm = baseline_config.get("algorithm")
    algorithm = algorithm if isinstance(algorithm, dict) else {}
    formula_config = algorithm.get("formula_v3")
    if not isinstance(formula_config, dict):
        raise BaselineStudioError("Current Formula V4 configuration is unavailable.")
    return (
        formula_v4_model_config_sha256(formula_config),
        str(_FORMULA_ALGORITHM_REVISION),
        int(_FORMULA_ARTIFACT_SCHEMA_VERSION),
    )


def _read_optional_json(path: Path) -> dict[str, Any] | None:
    """Read a runtime snapshot that may not exist yet or may not apply to this run.

    Progress snapshots are not configuration: Manual runs never create
    history_progress.json, and Automatic runs create it only after History
    Collector starts. Missing snapshots therefore must not make the Baseline
    status or run catalog endpoints fail.
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BaselineStudioError(f"Cannot read runtime status snapshot {path}: {exc}") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BaselineStudioError(f"Runtime status snapshot is invalid JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise BaselineStudioError(f"Runtime status snapshot must be a JSON object: {path}")
    return value


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, default=str)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _resolve_path(value: Any, default: str) -> Path:
    raw = str(value or default)
    path = Path(raw).expanduser()
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _is_new_dcn(series_id: str, query_file: str) -> bool:
    return str(series_id).upper().startswith("DCN_") or Path(query_file).name.casefold().startswith("dcn_")

_RAW_HISTORY_CACHE: tuple[float, dict[str, list[dict[str, Any]]]] | None = None


def _discover_raw_history_runs() -> dict[str, list[dict[str, Any]]]:
    """Index completed immutable History Collector runs by canonical Series ID."""
    global _RAW_HISTORY_CACHE
    now = time.monotonic()
    if _RAW_HISTORY_CACHE and now - _RAW_HISTORY_CACHE[0] < 5:
        return _RAW_HISTORY_CACHE[1]

    config = _read_json(PROJECT_ROOT / "history_collector" / "config.json")
    output_value = str((config.get("output") or {}).get("directory") or "raw_collector")
    configured_root = Path(output_value).expanduser()
    configured_root = (
        (PROJECT_ROOT / configured_root).resolve()
        if not configured_root.is_absolute()
        else configured_root.resolve()
    )
    indexed: dict[str, list[dict[str, Any]]] = {}

    # Baseline may consume only runs owned by the History Collector's
    # canonical storage root. data/raw is a separate legacy preparation area,
    # not a History download source and must never enter this catalog.
    canonical_history_root = (PROJECT_ROOT / "raw_collector").resolve()
    if configured_root != canonical_history_root:
        raise BaselineStudioError(
            "History Collector output.directory must resolve to the canonical "
            f"raw_collector folder: {canonical_history_root}"
        )
    candidate_roots = [canonical_history_root]
    output_roots: list[Path] = []
    seen_roots: set[str] = set()
    for candidate in candidate_roots:
        key = os.path.normcase(str(candidate))
        if key not in seen_roots and candidate.is_dir():
            seen_roots.add(key)
            output_roots.append(candidate)
    if not output_roots:
        _RAW_HISTORY_CACHE = (now, indexed)
        return indexed

    run_dirs_by_path: dict[str, Path] = {}
    for output_root in output_roots:
        try:
            with os.scandir(output_root) as day_entries:
                for day_entry in day_entries:
                    if not day_entry.is_dir(follow_symlinks=False) or not _RUN_DATE_RE.fullmatch(day_entry.name):
                        continue
                    day_dir = Path(day_entry.path)
                    try:
                        with os.scandir(day_dir) as run_entries:
                            for run_entry in run_entries:
                                if run_entry.is_dir(follow_symlinks=False) and _RUN_ID_RE.fullmatch(run_entry.name):
                                    run_dir = Path(run_entry.path).resolve()
                                    run_dirs_by_path[os.path.normcase(str(run_dir))] = run_dir
                    except OSError:
                        continue
        except OSError:
            continue

    run_dirs = sorted(
        run_dirs_by_path.values(),
        key=lambda path: (path.parent.name, path.name),
        reverse=True,
    )
    for run_dir in run_dirs:
        try:
            manifest = _read_optional_json(run_dir / "collection_manifest.json")
        except BaselineStudioError:
            # A stale/incomplete/corrupt historical run is isolated to that run;
            # it must not take down the entire Baseline catalog.
            continue
        if (
            not manifest
            or str(manifest.get("run_id") or "") != run_dir.name
            or str(manifest.get("status") or "").casefold() not in {
                "completed", "completed_with_errors"
            }
        ):
            continue
        for panel in manifest.get("panels") or []:
            if not isinstance(panel, dict) or str(panel.get("status") or "").casefold() != "downloaded":
                continue
            series_id = str(panel.get("series_id") or "").strip()
            if not series_id:
                continue
            try:
                csv_value = Path(str(panel.get("csv") or "")).expanduser()
                csv_path = (
                    (run_dir / csv_value).resolve()
                    if not csv_value.is_absolute()
                    else csv_value.resolve()
                )
                csv_path.relative_to(run_dir.resolve())
            except (OSError, ValueError):
                continue
            try:
                if not csv_path.is_file() or csv_path.stat().st_size <= 0:
                    continue
            except OSError:
                continue
            metadata_path = None
            metadata_value = panel.get("metadata_file")
            if metadata_value:
                try:
                    metadata_candidate = Path(str(metadata_value)).expanduser()
                    candidate = (
                        (run_dir / metadata_candidate).resolve()
                        if not metadata_candidate.is_absolute()
                        else metadata_candidate.resolve()
                    )
                    candidate.relative_to(run_dir.resolve())
                    if candidate.is_file():
                        metadata_path = candidate
                except (OSError, ValueError):
                    metadata_path = None
            # Do not advertise raw CSVs that cannot be provenance-checked
            # by the manual Baseline worker. Integrity is re-hashed at selection time.
            if metadata_path is None or metadata_path != csv_path.with_name(csv_path.stem + ".metadata.json"):
                continue
            try:
                metadata = _read_optional_json(metadata_path)
            except BaselineStudioError:
                # One broken sidecar only disqualifies its own raw-history item.
                continue
            if metadata is None:
                continue
            panel_context = metadata.get("panel_context") if isinstance(metadata.get("panel_context"), dict) else {}
            raw_rows = metadata.get("row_count") if isinstance(metadata, dict) else None
            record_rows = panel.get("rows")
            if (
                not isinstance(metadata, dict)
                or metadata.get("immutable") is not True
                or str(metadata.get("panel_file") or "").casefold() != str(panel.get("panel_file") or "").casefold()
                or str(panel_context.get("series_id") or "").casefold() != series_id.casefold()
                or not str(panel.get("content_sha256") or "").strip()
                or str(metadata.get("content_sha256") or "").casefold() != str(panel.get("content_sha256") or "").casefold()
                or isinstance(raw_rows, bool)
                or not isinstance(raw_rows, int)
                or isinstance(record_rows, bool)
                or not isinstance(record_rows, int)
                or raw_rows <= 0
                or raw_rows != record_rows
            ):
                continue
            merge_info = manifest.get("merge") if isinstance(manifest.get("merge"), dict) else {}
            source_info = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
            requested_range = manifest.get("requested_range") if isinstance(manifest.get("requested_range"), dict) else {}
            summary_info = manifest.get("summary") if isinstance(manifest.get("summary"), dict) else {}
            entry = {
                "date": run_dir.parent.name,
                "run_id": run_dir.name,
                "id": run_dir.parent.name + "/" + run_dir.name,
                "status": "downloaded",
                "created_at_utc": manifest.get("started_at_utc"),
                "completed_at_utc": manifest.get("completed_at_utc"),
                "collection_type": "merged" if merge_info or source_info.get("type") == "history_merge" else "download",
                "collection_name": str(merge_info.get("name") or "").strip(),
                "collection_total_panels": int(summary_info.get("total_panels") or len(manifest.get("panels") or [])),
                "collection_start": requested_range.get("start_local"),
                "collection_end": requested_range.get("end_local"),
                "collection_timezone": requested_range.get("timezone") or "Asia/Tehran",
                "rows": panel.get("rows"),
                "start": panel.get("data_start_local") or panel.get("effective_start_local"),
                "end": panel.get("data_end_local") or panel.get("effective_end_local"),
                "csv": str(csv_path),
                "metadata_file": str(metadata_path) if metadata_path else None,
                "manifest": str((run_dir / "collection_manifest.json").resolve()),
                "panel_file": panel.get("panel_file"),
                "panel_file_sha256": panel.get("panel_file_sha256"),
                "query_sql_sha256": panel.get("query_sql_sha256") or [],
                "content_sha256": panel.get("content_sha256"),
            }
            indexed.setdefault(series_id.casefold(), []).append(entry)

    for entries in indexed.values():
        entries.sort(
            key=lambda item: (
                str(item.get("created_at_utc") or ""),
                str(item.get("date") or ""),
                str(item.get("run_id") or ""),
            ),
            reverse=True,
        )
        # The Baseline selector consumes whole History collections. Do not truncate
        # each Series independently: older/merged runs must remain selectable.
    _RAW_HISTORY_CACHE = (now, indexed)
    return indexed


def _load_registry() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], dict[str, Any]]:
    collector = _read_json(COLLECTOR_CONFIG_PATH)
    baseline = _read_json(BASELINE_CONFIG_PATH)
    creator = _read_json(CREATOR_CONFIG_PATH)
    core = _read_json(CORE_CONFIG_PATH)
    history = _read_json(PROJECT_ROOT / "history_collector" / "config.json")
    configured_queries = {
        Path(str(value)).name.casefold()
        for value in ((history.get("source") or {}).get("panel_files") or [])
        if isinstance(value, str)
    }
    root = _resolve_path((core.get("baseline") or {}).get("root"), "data/baseline")
    raw_history_runs = _discover_raw_history_runs()
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in collector.get("series") or []:
        if not isinstance(row, dict) or row.get("enabled") is not True:
            continue
        series_id = str(row.get("series_id") or "").strip()
        folder_value = str(row.get("baseline_folder") or "").strip().replace("\\", "/")
        folder = folder_value.rsplit("/", 1)[-1]
        query_value = str(row.get("query_file") or "").strip().replace("\\", "/")
        query_file = query_value.rsplit("/", 1)[-1]
        if not series_id or not folder or not _FOLDER_RE.fullmatch(folder) or not query_file:
            continue
        if folder.casefold() in seen:
            raise BaselineStudioError(f"Collector Registry has a duplicate baseline folder: {folder}")
        seen.add(folder.casefold())

        historical_dir = PROJECT_ROOT / "data" / "historical" / folder
        historical = historical_dir / f"{series_id.lower()}_historical.parquet"
        history_versions: list[dict[str, Any]] = []
        versions_root = historical_dir / "versions"
        if versions_root.is_dir():
            for version_dir in (
                item for item in versions_root.iterdir()
                if item.is_dir() and _RUN_ID_RE.fullmatch(item.name)
            ):
                version_manifest = _read_json(version_dir / "manifest.json")
                version_file = version_dir / "historical.parquet"
                if not version_manifest or not version_file.is_file() or version_file.stat().st_size <= 0:
                    continue
                prepared = version_manifest.get("prepared_artifacts") if isinstance(version_manifest.get("prepared_artifacts"), dict) else {}
                history_versions.append({
                    "id": version_dir.name,
                    "created_at_utc": version_manifest.get("created_at_utc"),
                    "status": (version_manifest.get("quality") or {}).get("validation_status") or "prepared",
                    "rows": prepared.get("rows"),
                    "start": prepared.get("timestamp_min_ms"),
                    "end": prepared.get("timestamp_max_ms"),
                    "file": str(version_file.relative_to(PROJECT_ROOT)),
                })
            history_versions.sort(
                key=lambda item: (
                    str(item.get("created_at_utc") or ""),
                    str(item.get("id") or ""),
                ),
                reverse=True,
            )
        active_path = root / folder / "active.json"
        active = None
        active_manifest = None
        active_error = None
        if active_path.is_file():
            try:
                active = _read_json(active_path)
                baseline_id = str(active.get("baseline_id") or "") if active else ""
                if baseline_id:
                    if not _RUN_ID_RE.fullmatch(baseline_id):
                        active_error = "active pointer contains an unsafe baseline_id"
                    else:
                        manifest_path = root / folder / "versions" / baseline_id / "manifest.json"
                        if manifest_path.is_file():
                            active_manifest = _read_json(manifest_path)
                        else:
                            active_error = "active manifest is missing"
                else:
                    active_error = "active pointer is malformed"
            except (BaselineStudioError, OSError, ValueError, TypeError) as exc:
                active_error = f"{type(exc).__name__}: {exc}"
        schedule = row.get("schedule") if isinstance(row.get("schedule"), dict) else {}
        source_interval = schedule.get("source_interval_seconds")
        if source_interval is None:
            source_interval = row.get("source_interval_seconds", row.get("interval_seconds"))
        if source_interval is None:
            source_interval = (collector.get("poll") or {}).get("interval_seconds", 120)
        try:
            source_interval_seconds = int(source_interval)
            if isinstance(source_interval, bool) or float(source_interval) != source_interval_seconds or source_interval_seconds <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise BaselineStudioError(
                f"Collector Registry cadence is invalid for Series {series_id}: {source_interval!r}."
            )

        items.append({
            "series_id": series_id,
            "source_interval_seconds": source_interval_seconds,
            "panel_folder": folder,
            "panel_title": str(row.get("panel_title") or series_id),
            "axis_name": str(row.get("axis_name") or ""),
            "query_file": query_file,
            "enabled": True,
            "history_configured": query_file.casefold() in configured_queries,
            "is_new_dcn": _is_new_dcn(series_id, query_file),
            "historical_ready": historical.is_file() and historical.stat().st_size > 0,
            "historical_file": str(historical.relative_to(PROJECT_ROOT)) if historical.exists() else None,
            "history_versions": history_versions,
            "raw_history_runs": raw_history_runs.get(series_id.casefold(), []),
            "raw_ready": bool(raw_history_runs.get(series_id.casefold())),
            "active_baseline_id": str(active.get("baseline_id") or "") if active else None,
            "active_baseline": active_manifest,
            "active_baseline_error": active_error,
            "baseline_root": str(root / folder),
        })
    items.sort(key=lambda item: (not item["is_new_dcn"], item["panel_title"].casefold(), item["axis_name"].casefold()))
    return items, baseline, creator, core


def _history_collection_index(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group integrity-checked per-Series History artifacts into selectable run collections."""
    indexed: dict[str, dict[str, Any]] = {}
    for item in items:
        for source in item.get("raw_history_runs") or []:
            collection_id = str(source.get("id") or "").strip()
            date = str(source.get("date") or "")
            run_id = str(source.get("run_id") or "")
            if (
                not _RUN_DATE_RE.fullmatch(date)
                or not _RUN_ID_RE.fullmatch(run_id)
                or collection_id != date + "/" + run_id
            ):
                continue
            entry = indexed.get(collection_id)
            if entry is None:
                kind = "merged" if source.get("collection_type") == "merged" else "download"
                merge_name = str(source.get("collection_name") or "").strip()
                entry = {
                    "id": collection_id,
                    "date": date,
                    "run_id": run_id,
                    "kind": kind,
                    "name": merge_name or ("Merged History" if kind == "merged" else "History Collector run"),
                    "created_at_utc": source.get("created_at_utc"),
                    "completed_at_utc": source.get("completed_at_utc"),
                    "requested_start": source.get("collection_start"),
                    "requested_end": source.get("collection_end"),
                    "timezone": source.get("collection_timezone") or "Asia/Tehran",
                    "reported_panel_count": int(source.get("collection_total_panels") or 0),
                    "panel_count": 0,
                    "total_rows": 0,
                    "panels": [],
                }
                indexed[collection_id] = entry
            if any(
                str(existing.get("panel_folder") or "").casefold() == str(item["panel_folder"]).casefold()
                for existing in entry["panels"]
            ):
                continue
            panel_rows = int(source.get("rows") or 0)
            entry["panels"].append({
                "panel_folder": item["panel_folder"],
                "series_id": item["series_id"],
                "panel_title": item["panel_title"],
                "query_file": item["query_file"],
                "source_interval_seconds": int(item.get("source_interval_seconds") or 120),
                "rows": panel_rows,
                "start": source.get("start"),
                "end": source.get("end"),
            })
            entry["panel_count"] += 1
            entry["total_rows"] += panel_rows

    collections = list(indexed.values())
    for entry in collections:
        entry["panels"].sort(
            key=lambda panel: (
                str(panel.get("panel_title") or "").casefold(),
                str(panel.get("panel_folder") or "").casefold(),
            )
        )
        entry["label"] = (
            f"MERGED · {entry['name']} · {entry['date']} / {entry['run_id']}"
            if entry["kind"] == "merged"
            else f"HISTORY · {entry['date']} / {entry['run_id']}"
        )
        entry["available_panel_count"] = entry["panel_count"]
    collections.sort(
        key=lambda item: (
            str(item.get("created_at_utc") or ""),
            str(item.get("date") or ""),
            str(item.get("run_id") or ""),
        ),
        reverse=True,
    )
    return collections


def _info_payload() -> dict[str, Any]:
    items, baseline, creator, core = _load_registry()
    history_collections = _history_collection_index(items)
    window = baseline.get("window") or {}
    try:
        from src.config import MIN_SAMPLES_READY
        min_samples = int(MIN_SAMPLES_READY)
    except Exception:
        min_samples = int(baseline.get("min_samples_ready") or 3)
    query_configured = [item for item in items if item["history_configured"]]
    raw_history_ready = [item for item in query_configured if item["raw_history_runs"]]
    new_panels = [item for item in raw_history_ready if item["is_new_dcn"]]
    formula_cfg = ((baseline.get("algorithm") or {}).get("formula_v3") or {})
    return {
        "ok": True,
        "items": items,
        "history_collections": history_collections,
        "counts": {
            "enabled_panels": len(items),
            "configured_history_panels": len(query_configured),
            "new_dcn_panels": len([item for item in query_configured if item["is_new_dcn"]]),
            "raw_history_ready_panels": len(raw_history_ready),
            "raw_history_ready_new_dcn_panels": len(new_panels),
            "historical_ready": sum(1 for item in items if item["historical_ready"]),
            "active_baselines": sum(1 for item in items if item["active_baseline_id"]),
        },
        "settings": {
            "min_samples_ready": min_samples,
            "algorithm": baseline.get("algorithm") or {},
            "manual_default_window_days": int(window.get("default_days") or 84),
            "automatic_default_window_days": int(creator.get("baseline_window_days") or 84),
            "minimum_window_days": int(window.get("min_days") or 7),
            "minimum_window_coverage_ratio": float(window.get("minimum_coverage_ratio", 0.95)),
            "maximum_window_days": MAX_WINDOW_DAYS,
            "max_fill_missing_points": int(creator.get("max_fill_missing_points") or 2),
            "reference_workers": int(formula_cfg.get("reference_workers") or 5),
            "formula_v4_replay_minimum_history_days": formula_v4_minimum_history_days(formula_cfg),
            "formula_v4_history_context_days": int(formula_cfg.get("history_context_days") or 100),
            "formula_v4_minimum_source_coverage_ratio": formula_v4_minimum_source_coverage_ratio(formula_cfg),
            "formula_v3": formula_cfg,
            "timezone": str(_read_json(PROJECT_ROOT / "history_collector" / "config.json").get("timezone") or "Asia/Tehran"),
        },
        "storage": {
            "history_root": str(_resolve_path((_read_json(PROJECT_ROOT / "history_collector" / "config.json").get("output") or {}).get("directory"), "raw_collector")),
            "baseline_root": str(_resolve_path((core.get("baseline") or {}).get("root"), "data/baseline")),
            "reports_root": str(PROJECT_ROOT / "data" / "reports" / "baseline_builder"),
        },
    }


def _read_run(run_dir: Path, *, include_log: bool = False) -> dict[str, Any] | None:
    try:
        manifest = _read_json(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else None
    except BaselineStudioError:
        return None
    if manifest is None:
        return None
    runtime_status_errors: list[str] = []
    runtime_snapshots: dict[str, dict[str, Any] | None] = {}
    for name in ("progress", "history_progress"):
        try:
            runtime_snapshots[name] = _read_optional_json(run_dir / f"{name}.json")
        except BaselineStudioError as exc:
            # Progress is telemetry, not the authoritative run manifest.
            # Keep the status/catalog endpoint usable when a snapshot is damaged.
            runtime_snapshots[name] = None
            runtime_status_errors.append(str(exc))

    result: dict[str, Any] = {
        "date": run_dir.parent.name,
        "run_id": run_dir.name,
        "manifest": manifest,
        **runtime_snapshots,
        "stop_requested": (run_dir / "stop.request").is_file(),
    }
    if runtime_status_errors:
        result["runtime_status_errors"] = runtime_status_errors
    if include_log:
        try:
            log_path = run_dir / "worker.log"
            with log_path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 30000))
                result["log_tail"] = handle.read().decode("utf-8", errors="replace")
        except OSError:
            result["log_tail"] = ""
    return result


def _iter_runs(reports_root: Path) -> list[Path]:
    if not reports_root.is_dir():
        return []
    result: list[Path] = []
    for day in sorted(
        (item for item in reports_root.iterdir() if item.is_dir() and _RUN_DATE_RE.fullmatch(item.name)),
        key=lambda item: item.name,
        reverse=True,
    ):
        result.extend(sorted(
            (item for item in day.iterdir() if item.is_dir() and _RUN_ID_RE.fullmatch(item.name)),
            key=lambda item: item.name,
            reverse=True,
        ))
    return result


def _pid_alive(pid: Any, expected_started_at: Any = None) -> bool:
    """Use shared Windows/POSIX liveness checks and avoid CPython os.kill failures."""
    return is_process_alive(pid, expected_started_at=expected_started_at)


def _active_run(reports_root: Path) -> dict[str, Any] | None:
    for run_dir in _iter_runs(reports_root):
        result = _read_run(run_dir)
        if not result:
            continue
        manifest = result["manifest"]
        if manifest.get("status") in {"starting", "running", "waiting_for_initial_backfill"}:
            try:
                identity = _read_optional_json(run_dir / "worker_identity.json") or {}
            except BaselineStudioError:
                # A missing/corrupt identity sidecar must not break run discovery;
                # fall back to the PID sidecar and manifest process ID.
                identity = {}
            worker_pid = identity.get("pid") or manifest.get("process_id")
            expected_started_at = (
                identity.get("launch_observed_at_utc")
                or (manifest.get("started_at_utc") if manifest.get("process_id") is not None else None)
            )
            if worker_pid is None:
                try:
                    worker_pid = int((run_dir / "worker.pid").read_text(encoding="ascii").strip())
                except (OSError, ValueError):
                    worker_pid = None
            if _pid_alive(worker_pid, expected_started_at):
                result["active"] = True
                result["run_dir"] = run_dir
                return result
            if manifest.get("status") == "waiting_for_initial_backfill":
                # A waiting run is active only while its worker process is alive.
                # If the process disappeared (including across an API restart),
                # close the stale state instead of presenting an eternal wait.
                manifest["status"] = "failed"
                manifest["stage"] = "worker_lost_while_waiting"
                manifest["fatal_error"] = (
                    "Baseline worker exited while waiting for Collector V4 history. "
                    "Start a new Baseline run after installing the automatic readiness-resume fix."
                )
                manifest["finished_at_utc"] = _utc_now()
                _write_json_atomic(run_dir / "manifest.json", manifest)
                result["manifest"] = manifest
                result["active"] = False
                result["run_dir"] = run_dir
                return None
    return None


def _current_run(reports_root: Path) -> dict[str, Any] | None:
    global _ACTIVE_JOB
    with _ACTIVE_LOCK:
        job = _ACTIVE_JOB
        if job:
            run_dir = Path(job["run_dir"])
            result = _read_run(run_dir)
            process = job.get("process")
            if process is not None and process.poll() is None:
                if result:
                    result["active"] = True
                return result
            if result:
                manifest = result["manifest"]
                if manifest.get("status") in {"starting", "running", "waiting_for_initial_backfill"}:
                    manifest["status"] = "failed"
                    manifest["fatal_error"] = "Baseline worker exited before finalizing its report."
                    manifest["process_exit_code"] = process.returncode if process else None
                    manifest["finished_at_utc"] = _utc_now()
                    _write_json_atomic(run_dir / "manifest.json", manifest)
                    result["manifest"] = manifest
                result["active"] = False
                return result
    live = _active_run(reports_root)
    if live:
        return live
    for run_dir in _iter_runs(reports_root):
        result = _read_run(run_dir)
        if result:
            result["active"] = False
            return result
    return None


def _summary(run: dict[str, Any]) -> dict[str, Any]:
    manifest = run.get("manifest") or {}
    progress = run.get("progress") or {}
    return {
        "date": run.get("date"),
        "run_id": run.get("run_id"),
        "mode": manifest.get("mode"),
        "status": manifest.get("status"),
        "stage": manifest.get("stage") or manifest.get("current_stage"),
        "target_folder": manifest.get("target_folder"),
        "window_days": manifest.get("window_days"),
        "started_at_utc": manifest.get("started_at_utc"),
        "finished_at_utc": manifest.get("finished_at_utc"),
        "expected_panels": manifest.get("expected_panels", progress.get("total_panels", 0)),
        "completed_panels": manifest.get("completed_panels", progress.get("completed_panels", 0)),
        "failed_panels": manifest.get("failed_panels", progress.get("failed_panels", 0)),
        "progress_percent": progress.get("progress_percent", manifest.get("summary", {}).get("progress_percent", 0)),
    }


def _body(handler, *, max_bytes: int = MAX_BODY_BYTES) -> dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length") or "0")
    except ValueError as exc:
        raise BaselineStudioError("Invalid Content-Length.") from exc
    if length < 0 or length > max_bytes:
        raise BaselineStudioError(f"Request body must be at most {max_bytes} bytes.")
    raw = handler.rfile.read(length) if length else b"{}"
    if length and len(raw) != length:
        raise BaselineStudioError("Request body ended before Content-Length bytes were received.")
    try:
        value = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BaselineStudioError("Request body must be valid UTF-8 JSON.") from exc
    if not isinstance(value, dict):
        raise BaselineStudioError("Request body must be a JSON object.")
    return value


def _reports_root() -> Path:
    return PROJECT_ROOT / "data" / "reports" / "baseline_builder"


def _safe_run_dir(reports_root: Path, date: str, run_id: str) -> Path:
    if not _RUN_DATE_RE.fullmatch(date) or not _RUN_ID_RE.fullmatch(run_id):
        raise BaselineStudioError("Invalid run date or identifier.")
    try:
        parsed_date = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise BaselineStudioError("Invalid calendar date.") from exc
    if parsed_date.isoformat() != date:
        raise BaselineStudioError("Invalid calendar date.")

    root = reports_root.resolve()
    day_dir = (root / date).resolve()
    try:
        day_dir.relative_to(root)
    except ValueError as exc:
        raise BaselineStudioError("Date folder resolves outside the configured storage root.") from exc
    if day_dir.parent != root:
        raise BaselineStudioError("Invalid date folder path.")
    candidate = (day_dir / run_id).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise BaselineStudioError("Run folder resolves outside the configured storage root.") from exc
    if candidate.parent != day_dir:
        raise BaselineStudioError("Invalid run folder path.")
    return candidate


def _start_run(payload: dict[str, Any]) -> dict[str, Any]:
    global _ACTIVE_JOB
    info = _info_payload()
    panels = info["items"]
    panel_by_folder = {item["panel_folder"]: item for item in panels}
    mode = str(payload.get("mode") or "").strip()
    if mode != "selected_history":
        raise BaselineStudioError(
            "The only supported Baseline workflow is building from one explicitly selected History collection."
        )

    minimum_window = int(info["settings"]["minimum_window_days"])
    try:
        raw_window = payload.get("window_days")
        if raw_window is None or raw_window == "":
            raw_window = info["settings"]["automatic_default_window_days"]
        if isinstance(raw_window, bool):
            raise ValueError("window_days must be a whole number.")
        window_days = int(raw_window)
        if str(window_days) != str(raw_window).strip():
            raise ValueError("window_days must be a whole number.")
    except (TypeError, ValueError) as exc:
        raise BaselineStudioError("window_days must be a whole number.") from exc
    if not minimum_window <= window_days <= MAX_WINDOW_DAYS:
        raise BaselineStudioError(
            f"window_days must be between {minimum_window} and {MAX_WINDOW_DAYS}."
        )
    # Formula V4 readiness is timestamp-level and does not use the legacy
    # per-weekday min-samples argument. Keep 1 only for worker interface compatibility.
    min_samples_ready = 1

    source_type = str(payload.get("source_type") or "history_collection").strip().casefold()
    collector_v4_mode = source_type == "collector_v4"
    if source_type not in {"history_collection", "collector_v4"}:
        raise BaselineStudioError("Unsupported Baseline source_type.")
    if collector_v4_mode:
        minimum_replay_days = int(
            info["settings"].get("formula_v4_replay_minimum_history_days") or 91
        )
        if window_days < minimum_replay_days:
            raise BaselineStudioError(
                f"Collector V4 Formula V4 builds require at least {minimum_replay_days} days "
                "of requested history so the 28-day selection, 7-day holdout and causal "
                "model context are not presented as a complete profile replay."
            )

    history_collection_id = str(payload.get("history_collection_id") or "").strip()
    if collector_v4_mode:
        try:
            v4_registry = json.loads((PROJECT_ROOT / "collector_v4" / "registry.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BaselineStudioError(f"Collector V4 Registry is unavailable: {exc}") from exc
        v4_series = {
            str(graph.get("series_id") or "").casefold(): graph
            for graph in (v4_registry.get("graphs") or []) if isinstance(graph, dict)
        }
        v4_panels = []
        for item in panels:
            graph = v4_series.get(str(item.get("series_id") or "").casefold())
            if graph:
                v4_panels.append({
                    "panel_folder": item["panel_folder"],
                    "series_id": item["series_id"],
                    "rows": None,
                    "start": None,
                    "end": None,
                    "graph_id": graph["graph_id"],
                })
        if not v4_panels:
            raise BaselineStudioError("No Shad/Rubika panels are mapped to Collector V4.")
        now_local = datetime.now()
        selected_collection = {
            "id": "collector_v4_sqlite",
            "date": now_local.strftime("%Y-%m-%d"),
            "run_id": "collector_v4",
            "kind": "collector_v4_sqlite",
            "name": "Collector V4 SQLite (read-only snapshot)",
            "created_at_utc": _utc_now(),
            "panels": v4_panels,
        }
    else:
        selected_collection = next(
            (
                collection for collection in info.get("history_collections") or []
                if collection.get("id") == history_collection_id
            ),
            None,
        )
        if selected_collection is None:
            raise BaselineStudioError(
                "Select one available History collection. The selected download or merged History may have been removed; refresh the catalog."
            )

    raw_folders = payload.get("panel_folders")
    if raw_folders is None:
        raw_folders = [payload.get("panel_folder")] if payload.get("panel_folder") else (
            [item["panel_folder"] for item in selected_collection.get("panels", [])]
            if collector_v4_mode else []
        )
    if not isinstance(raw_folders, list) or not raw_folders:
        raise BaselineStudioError("Select one or more panels, or use Select all.")
    selected_folders: list[str] = []
    seen_folders: set[str] = set()
    collection_panels = {str(item.get("panel_folder") or "").casefold(): item for item in (selected_collection.get("panels") or []) if isinstance(item, dict)}
    selected_history_panels = []
    for raw_folder in raw_folders:
        folder = str(raw_folder or "").strip()
        if not folder or not _FOLDER_RE.fullmatch(folder):
            raise BaselineStudioError("Every selected panel must have a valid panel folder.")
        key = folder.casefold()
        if key in seen_folders:
            raise BaselineStudioError("Panel selection contains duplicate folders.")
        seen_folders.add(key)
        history_panel = collection_panels.get(key)
        if history_panel is None:
            raise BaselineStudioError(f"Selected panel {folder!r} is not part of this History collection.")
        item = panel_by_folder.get(folder)
        if item is None or str(item.get("series_id") or "").casefold() != str(history_panel.get("series_id") or "").casefold():
            raise BaselineStudioError(f"History collection contains an unknown or mismatched Series mapping for {folder!r}.")
        if not collector_v4_mode and not item.get("history_configured"):
            raise BaselineStudioError(f"Selected History panel {item['series_id']} is no longer enabled in the History Collector Registry.")
        if int(item.get("source_interval_seconds") or 120) != 120:
            raise BaselineStudioError(f"Formula v3 requires a 120-second cadence; {item['series_id']} is configured for {item.get('source_interval_seconds')} seconds.")
        selected_folders.append(folder)
        selected_history_panels.append((folder, item, history_panel))

    if collector_v4_mode:
        required_series = {"SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"}
        selected_series = {
            str(item.get("series_id") or "").strip()
            for _folder, item, _history_panel in selected_history_panels
        }
        if selected_series != required_series:
            missing = sorted(required_series - selected_series)
            raise BaselineStudioError(
                "Collector V4 Baseline + Formula V4 profile replay is a coordinated two-series "
                "operation. Select both Shad/Rubika Traffic and Sessions together. "
                + (f"Missing: {', '.join(missing)}." if missing else "Unexpected Series selection.")
            )

    date = str(selected_collection.get("date") or "")
    source_run_id = str(selected_collection.get("run_id") or "")
    if not _RUN_DATE_RE.fullmatch(date) or not _RUN_ID_RE.fullmatch(source_run_id):
        raise BaselineStudioError("The selected History collection has an invalid date/run identifier.")
    history_sources = {
        folder: (
            {
                "source_type": "collector_v4_sqlite",
                "graph_id": history_panel.get("graph_id"),
                "series_id": history_panel.get("series_id"),
            }
            if collector_v4_mode else
            {"date": date, "run_id": source_run_id, "history_id": history_collection_id,
             "rows": history_panel.get("rows"), "start": history_panel.get("start"),
             "end": history_panel.get("end"), "created_at_utc": selected_collection.get("created_at_utc")}
        )
        for folder, _item, history_panel in selected_history_panels
    }
    selected_count = len(selected_folders)
    creator_settings = _read_json(CREATOR_CONFIG_PATH)
    max_parallel_panels = int(creator_settings.get("max_parallel_panels") or 1)
    if not 1 <= max_parallel_panels <= 16:
        raise BaselineStudioError("max_parallel_panels must be between 1 and 16.")
    max_parallel_panels = min(max_parallel_panels, selected_count)
    reference_workers = int(info["settings"].get("reference_workers") or 5)
    if not 1 <= reference_workers <= 6:
        raise BaselineStudioError("algorithm.formula_v3.reference_workers must be between 1 and 6.")
    reports_root = _reports_root()
    with _ACTIVE_LOCK:
        if _ACTIVE_JOB:
            process = _ACTIVE_JOB.get("process")
            if process is not None and process.poll() is None:
                raise BaselineStudioError("A Baseline Creator job is already running.")
        active = _active_run(reports_root)
        if active:
            raise BaselineStudioError("A Baseline Creator job is already running.")

        try:
            from history_collector.config import resolve_timezone
            tz_name = str(info["settings"].get("timezone") or "Asia/Tehran")
            local_now = datetime.now(resolve_timezone(tz_name))
        except Exception:
            local_now = datetime.now()
        date_token = local_now.strftime("%Y-%m-%d")
        run_id = local_now.strftime("%H%M%S") + "_" + uuid.uuid4().hex[:8]
        run_dir = _safe_run_dir(reports_root, date_token, run_id)
        run_dir.mkdir(parents=True, exist_ok=False)
        stop_file = run_dir / "stop.request"
        log_path = run_dir / "worker.log"

        initial = {
            "schema_version": 1,
            "run_id": run_id,
            "status": "starting",
            "mode": mode,
            "target_folder": None,
            "selected_folders": selected_folders,
            "selected_panel_folders": selected_folders,
            "history_sources": history_sources,
            "source": {
                "source_type": "collector_v4_sqlite" if collector_v4_mode else "selected_history_collection",
                **({
                    "collector_v4": {
                        "registry": "collector_v4/registry.json",
                        "graph_ids": [panel.get("graph_id") for _folder, _item, panel in selected_history_panels],
                        "read_only": True,
                        "snapshot_consistency_lock": ".snapshot.lock",
                    }
                } if collector_v4_mode else {
                    "history_root": str(info["storage"]["history_root"]),
                    "history_collection": {
                        "id": selected_collection["id"],
                        "date": selected_collection["date"],
                        "run_id": selected_collection["run_id"],
                        "kind": selected_collection["kind"],
                        "name": selected_collection["name"],
                        "panel_count": selected_count,
                        "selected_panel_folders": selected_folders,
                        "total_rows": sum(int(panel.get("rows") or 0) for _folder, _item, panel in selected_history_panels),
                    },
                }),
                "history_sources": history_sources,
                "grafana_download_during_baseline": False,
            },
            "window_days": window_days,
            "min_samples_ready": min_samples_ready,
            "reference_workers": reference_workers,
            "selected_history_collection": {
                "id": selected_collection["id"],
                "date": selected_collection["date"],
                "run_id": selected_collection["run_id"],
                "kind": selected_collection["kind"],
                "name": selected_collection["name"],
            },
            "started_at_utc": _utc_now(),
            "process_id": None,
            "expected_panels": selected_count,
            "completed_panels": 0,
            "failed_panels": 0,
            "stage": "starting",
            "panels": [],
            "errors": [],
            "storage": {"run_directory": str(run_dir)},
        }
        _write_json_atomic(run_dir / "manifest.json", initial)
        _write_json_atomic(run_dir / "progress.json", {
            "schema_version": 1,
            "run_id": run_id,
            "status": "starting",
            "stage": "starting",
            "current_panel": None,
            "total_panels": selected_count,
            "completed_panels": 0,
            "progress_percent": 0,
            "updated_at_utc": _utc_now(),
        })

        # Execute the worker by its absolute script path rather than module
        # discovery. This avoids "No module named 'src'" on Windows deployments
        # where the process environment or sys.path differs from the dashboard.
        worker_script = (PROJECT_ROOT / "src" / "baseline_worker.py").resolve()
        if not worker_script.is_file():
            error = f"Baseline worker entrypoint is missing from this deployment: {worker_script}"
            initial["status"] = "failed"
            initial["stage"] = "startup_failed"
            initial["fatal_error"] = error
            initial["finished_at_utc"] = _utc_now()
            _write_json_atomic(run_dir / "manifest.json", initial)
            raise BaselineStudioError(error)

        command = [
            sys.executable,
            "-u",
            str(worker_script),
            "--mode",
            mode,
            "--run-dir",
            str(run_dir),
            "--window-days",
            str(window_days),
            "--min-samples-ready",
            str(min_samples_ready),
            "--max-parallel-panels",
            str(max_parallel_panels),
            "--stop-file",
            str(stop_file),
        ]
        if collector_v4_mode:
            command.append("--source-collector-v4")
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        # The worker writes Unicode reports (including non-ASCII symbols) to a
        # redirected log file. Pin its text streams to UTF-8 on Windows too.
        environment["PYTHONIOENCODING"] = "utf-8:backslashreplace"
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
                initial["fatal_error"] = f"Unable to start Baseline worker: {exc}"
                initial["finished_at_utc"] = _utc_now()
                _write_json_atomic(run_dir / "manifest.json", initial)
                raise BaselineStudioError(f"Cannot start Baseline worker: {exc}") from exc
        # Keep PID in its own file. Rewriting manifest after spawn can race
        # with the worker's first atomic progress update and clobber fresh state.
        try:
            _write_json_atomic(run_dir / "worker_identity.json", {
                "pid": process.pid,
                # Popen has returned, so this timestamp is safely after process
                # creation and can be used to detect Windows PID reuse.
                "launch_observed_at_utc": _utc_now(),
            })
            (run_dir / "worker.pid").write_text(str(process.pid), encoding="ascii")
        except OSError as exc:
            # Do not leave an unmanaged worker running when its PID cannot be
            # persisted; the dashboard would otherwise be unable to find/stop it.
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
            failed = _read_json(run_dir / "manifest.json") or initial
            failed["status"] = "failed"
            failed["stage"] = "startup_failed"
            failed["finished_at_utc"] = _utc_now()
            failed["fatal_error"] = f"Unable to persist worker PID; worker was stopped: {exc}"
            try:
                _write_json_atomic(run_dir / "manifest.json", failed)
            except OSError:
                pass
            raise BaselineStudioError(
                f"Cannot record Baseline worker PID; worker was stopped: {exc}"
            ) from exc
        _ACTIVE_JOB = {"process": process, "run_dir": str(run_dir), "run_id": run_id}

    return {
        "ok": True,
        "active": True,
        "mode": mode,
        "run_id": run_id,
        "date": date_token,
        "window_days": window_days,
        "min_samples_ready": min_samples_ready,
        "selected_panels": selected_count,
        "selected_panel_folders": selected_folders,
        "max_parallel_panels": max_parallel_panels,
        "reference_workers": reference_workers,
        "history_collection_id": selected_collection["id"],
        "history_collection_name": selected_collection["name"],
        "history_collection_kind": selected_collection["kind"],
        "run_directory": str(run_dir),
        "message": f"Formula v3 build for {selected_count} selected History panel(s) has been started.",
    }


def _stop_run() -> dict[str, Any]:
    run = _current_run(_reports_root())
    if not run or not run.get("active"):
        raise BaselineStudioError("There is no active Baseline Creator job.")
    run_dir = Path(run["manifest"].get("storage", {}).get("run_directory") or run.get("run_dir") or "")
    if not run_dir.is_dir():
        raise BaselineStudioError("The active Baseline report directory is unavailable.")
    (run_dir / "stop.request").touch(exist_ok=True)
    return {
        "ok": True,
        "stop_requested": True,
        "run_id": run.get("run_id"),
        "message": "Stop requested. The worker will stop at its next safe processing checkpoint and will not start another panel.",
    }


def _preview_payload(run_dir: Path, panel_folder: str) -> dict[str, Any]:
    """Return a bounded tail of one formula-v3 CSV for dashboard visualization."""
    if not _FOLDER_RE.fullmatch(panel_folder):
        raise BaselineStudioError("Invalid panel folder.")
    manifest = _read_json(run_dir / "manifest.json")
    matches = [
        item for item in (manifest.get("panels") or [])
        if isinstance(item, dict)
        and str(item.get("panel_folder") or "").casefold() == panel_folder.casefold()
    ]
    if len(matches) != 1:
        raise BaselineStudioError("The selected panel does not have exactly one result in this Baseline run.")
    panel = matches[0]
    if str(panel.get("status") or "").upper() != "COMPLETED":
        raise BaselineStudioError("The selected panel has no completed Formula v3 artifact yet.")
    artifact_value = str(panel.get("baseline_file") or "").strip()
    if not artifact_value:
        raise BaselineStudioError("The Formula v3 CSV path is missing from this panel result.")
    artifact = _resolve_formula_artifact(panel)

    model_meta = panel.get("formula_v3") or panel.get("experimental_v3_preview") or {}
    try:
        artifact_schema_version = int(model_meta.get("artifact_schema_version") or 1)
        expected_is_log1p = artifact_schema_version < 2
    except (TypeError, ValueError):
        artifact_schema_version = 1
        expected_is_log1p = True

    tail: deque[dict[str, Any]] = deque(maxlen=600)
    try:
        with artifact.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {
                "timestamp_ms", "value_raw", "expected",
                "lower_50", "upper_50", "lower_80", "upper_80", "status",
            }
            if artifact_schema_version >= 3:
                # Schema 3 replaced the legacy Z-score with normalized S95.
                required.update({"lower_95", "upper_95", "s95"})
            else:
                required.add("z")
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                raise BaselineStudioError("The selected CSV does not match the declared Formula V4 chart schema.")
            for row in reader:
                item: dict[str, Any] = {"status": str(row.get("status") or "")}
                for key in required - {"status"}:
                    raw = row.get(key)
                    try:
                        value = float(raw) if raw not in (None, "") else None
                    except (TypeError, ValueError, OverflowError):
                        value = None
                    if key == "expected" and value is not None and math.isfinite(value) and expected_is_log1p:
                        try:
                            value = math.expm1(value)
                        except OverflowError:
                            value = None
                    item[key] = value if value is not None and math.isfinite(value) else None
                tail.append(item)
    except BaselineStudioError:
        raise
    except (OSError, csv.Error, UnicodeError) as exc:
        raise BaselineStudioError(f"Cannot read Formula v3 CSV: {exc}") from exc
    if not tail:
        raise BaselineStudioError("The Formula v3 CSV contains no chartable rows.")

    return {
        "ok": True,
        "panel_folder": panel_folder,
        "series_id": panel.get("series_id"),
        "panel_title": panel.get("panel_title"),
        "artifact": artifact_value,
        "available_rows": int(panel.get("baseline_rows") or len(tail)),
        "returned_rows": len(tail),
        "compute_seconds": panel.get("baseline_compute_seconds"),
        "total_build_seconds": panel.get("baseline_total_seconds"),
        "formula_v3": panel.get("formula_v3") or panel.get("experimental_v3_preview") or {},
        "rows": list(tail),
    }



def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_formula_artifact(panel: dict[str, Any]) -> Path:
    artifact_value = str(panel.get("baseline_file") or "").strip()
    if not artifact_value:
        raise BaselineStudioError("Formula v3 artifact path is missing.")
    artifact = Path(artifact_value).expanduser()
    if not artifact.is_absolute():
        artifact = PROJECT_ROOT / artifact
    try:
        artifact = artifact.resolve()
        artifact.relative_to((PROJECT_ROOT / "data" / "reports").resolve())
    except (OSError, ValueError) as exc:
        raise BaselineStudioError("Formula v3 artifact is outside the permitted reports directory.") from exc
    if not artifact.is_file() or artifact.stat().st_size <= 0:
        raise BaselineStudioError("Formula v3 artifact is missing or empty.")
    expected_sha256 = str(panel.get("baseline_artifact_sha256") or "").strip().casefold()
    if expected_sha256 and _file_sha256(artifact).casefold() != expected_sha256:
        raise BaselineStudioError("Formula v3 CSV failed its recorded SHA-256 integrity check.")
    sidecar_value = str(panel.get("baseline_artifact_manifest") or "").strip()
    if sidecar_value:
        sidecar = Path(sidecar_value).expanduser()
        if not sidecar.is_absolute():
            sidecar = PROJECT_ROOT / sidecar
        try:
            sidecar = sidecar.resolve()
            sidecar.relative_to((PROJECT_ROOT / "data" / "reports").resolve())
        except (OSError, ValueError) as exc:
            raise BaselineStudioError("Formula v3 artifact manifest is outside the permitted reports directory.") from exc
        sidecar_data = _read_json(sidecar)
        if (
            str(sidecar_data.get("artifact_type") or "") != "formula_v3_candidate"
            or str(sidecar_data.get("series_id") or "").casefold() != str(panel.get("series_id") or "").casefold()
            or str(sidecar_data.get("panel_folder") or "").casefold() != str(panel.get("panel_folder") or "").casefold()
            or str(sidecar_data.get("artifact_sha256") or "").casefold() != _file_sha256(artifact).casefold()
        ):
            raise BaselineStudioError("Formula v3 artifact manifest does not match the CSV identity or checksum.")
    return artifact


def _read_formula_candidate_manifest(
    panel: dict[str, Any],
    artifact: Path,
) -> dict[str, Any]:
    """Load the immutable Baseline Studio sidecar for provenance comparisons."""
    sidecar_value = str(panel.get("baseline_artifact_manifest") or "").strip()
    if not sidecar_value:
        raise BaselineStudioError(
            "Formula V4 candidate has no provenance manifest; it cannot be compared with Live."
        )
    sidecar = Path(sidecar_value).expanduser()
    if not sidecar.is_absolute():
        sidecar = PROJECT_ROOT / sidecar
    try:
        sidecar = sidecar.resolve()
        sidecar.relative_to((PROJECT_ROOT / "data" / "reports").resolve())
    except (OSError, ValueError) as exc:
        raise BaselineStudioError(
            "Formula V4 candidate manifest is outside the reports directory."
        ) from exc
    manifest = _read_json(sidecar)
    artifact_digest = _file_sha256(artifact).casefold()
    if (
        str(manifest.get("artifact_type") or "") != "formula_v3_candidate"
        or str(manifest.get("series_id") or "").casefold()
            != str(panel.get("series_id") or "").casefold()
        or str(manifest.get("panel_folder") or "").casefold()
            != str(panel.get("panel_folder") or "").casefold()
        or str(manifest.get("artifact_sha256") or "").casefold() != artifact_digest
    ):
        raise BaselineStudioError(
            "Formula V4 candidate manifest does not match its Series, folder, or CSV checksum."
        )
    return manifest


def _formula_candidate_compatibility(
    manifest: dict[str, Any],
    live_item: dict[str, Any],
    series_id: str,
) -> tuple[bool, str]:
    """Allow gap-fill only when Candidate and Live have identical model inputs."""
    formula = live_item.get("formula_v3") if isinstance(live_item.get("formula_v3"), dict) else {}
    diagnostics = formula.get("diagnostics") if isinstance(formula.get("diagnostics"), dict) else {}
    source_audit = (
        diagnostics.get("collector_v4_source_audit")
        if isinstance(diagnostics.get("collector_v4_source_audit"), dict) else {}
    )
    try:
        candidate_minimum_coverage = float(
            manifest.get("minimum_source_coverage_ratio", 0.98)
        )
    except (TypeError, ValueError, OverflowError):
        candidate_minimum_coverage = 0.98
    if not math.isfinite(candidate_minimum_coverage) or not 0.0 < candidate_minimum_coverage <= 1.0:
        candidate_minimum_coverage = 0.98
    provenance = (
        manifest.get("source_provenance")
        if isinstance(manifest.get("source_provenance"), dict) else {}
    )
    core_baseline = (
        diagnostics.get("active_core_baseline")
        if isinstance(diagnostics.get("active_core_baseline"), dict) else {}
    )
    # A live checkpoint seeded from this exact artifact has already verified
    # the complete overlapping raw prefix row-by-row. Its current source
    # version necessarily advances as new live rows are appended, so exact
    # whole-window data_version_id equality is no longer required in that case.
    artifact_seed_verified = bool(
        diagnostics.get("baseline_artifact_seeded") is True
        and str(diagnostics.get("checkpoint_seed_source") or "") == "baseline_studio_artifact"
        and str(diagnostics.get("baseline_artifact_sha256") or "").casefold()
            == str(manifest.get("artifact_sha256") or "").casefold()
    )
    source_version_matches = (
        bool(manifest.get("source_data_version_id"))
        and str(manifest.get("source_data_version_id"))
            == str(diagnostics.get("source_data_version_id") or source_audit.get("data_version_id") or "")
    )
    checks = (
        (
            str(manifest.get("series_id") or "").casefold() == str(series_id).casefold(),
            "Series identity differs",
        ),
        (
            str(manifest.get("algorithm_version") or "")
                == str(diagnostics.get("algorithm_version") or "")
            and str(manifest.get("artifact_schema_version") or "")
                == str(diagnostics.get("artifact_schema_version") or "")
            and str(manifest.get("algorithm_revision") or "")
                == str(diagnostics.get("algorithm_revision") or ""),
            "Algorithm revision or artifact schema differs",
        ),
        (
            bool(manifest.get("formula_config_sha256"))
            and str(manifest.get("formula_config_sha256"))
                == str(diagnostics.get("formula_config_sha256") or ""),
            "Formula configuration signature differs",
        ),
        (
            source_version_matches or artifact_seed_verified,
            "Collector V4 data_version_id differs and the historical prefix was not verified as this artifact's checkpoint seed",
        ),
        (
            str(provenance.get("source_type") or "") == "collector_v4_sqlite_snapshot",
            "Candidate is not backed by a Collector V4 immutable snapshot",
        ),
        (
            str(core_baseline.get("status") or "") in {"not_activated", "not_used"},
            "Live Formula uses a Core Baseline; Studio Candidate uses its own six-week reference",
        ),
        (
            isinstance(manifest.get("source_window_coverage_ratio"), (int, float))
            and float(manifest["source_window_coverage_ratio"]) >= candidate_minimum_coverage
            and isinstance(source_audit.get("requested_window_slot_coverage_ratio"), (int, float))
            and float(source_audit["requested_window_slot_coverage_ratio"]) >= candidate_minimum_coverage,
            f"Candidate or Live source coverage is below {candidate_minimum_coverage:.0%}",
        ),
    )
    for passed, reason in checks:
        if not passed:
            return False, reason
    return True, (
        "Algorithm, configuration, provenance, and Core Baseline policy match; "
        "the historical raw prefix was verified as the live checkpoint seed."
        if artifact_seed_verified else
        "Algorithm, configuration, Collector data version, and Core Baseline policy match."
    )


def _read_shadow_artifact_tail(
    artifact: Path,
    *,
    expected_is_log1p: bool,
    artifact_schema_version: int = 1,
    artifact_sha256: str = "",
) -> dict[int, dict[str, Any]]:
    """Read/cache the chart tail by immutable artifact content identity."""
    stat = artifact.stat()
    digest = str(artifact_sha256 or "").strip().casefold()
    if not digest:
        digest = _file_sha256(artifact).casefold()
    cache_key = (
        f"{artifact}|sha256={digest}|schema={int(artifact_schema_version)}"
        f"|expected_log1p={bool(expected_is_log1p)}"
    )
    signature = (int(stat.st_mtime_ns), int(stat.st_size), digest)
    with _SHADOW_CACHE_LOCK:
        cached = _SHADOW_ARTIFACT_CACHE.get(cache_key)
        if cached and cached[0:3] == signature:
            _SHADOW_ARTIFACT_CACHE.move_to_end(cache_key)
            return cached[3]

    tail: deque[dict[str, Any]] = deque(maxlen=_SHADOW_ARTIFACT_CACHE_ROWS)
    raw_values_by_timestamp: dict[int, float] = {}
    required = {
        "timestamp_ms", "expected", "lower_50", "upper_50",
        "lower_80", "upper_80", "status",
    }
    if int(artifact_schema_version) >= 3:
        # Schema 3 is S95-based and does not emit the legacy z column.
        required.update({"lower_95", "upper_95", "s95"})
    else:
        required.add("z")
    with artifact.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise BaselineStudioError("Formula V4 artifact does not match its declared chart schema.")
        field_names = set(reader.fieldnames)
        has_raw_values = "value_raw" in field_names
        for row in reader:
            try:
                timestamp = int(float(row.get("timestamp_ms") or ""))
            except (TypeError, ValueError, OverflowError):
                continue
            point: dict[str, Any] = {"timestamp_ms": timestamp, "status": str(row.get("status") or "")}
            for key in (
                "expected", "lower_50", "upper_50", "lower_80", "upper_80",
                "lower_95", "upper_95", "s95", "z",
            ):
                try:
                    number = float(row.get(key)) if row.get(key) not in (None, "") else None
                except (TypeError, ValueError, OverflowError):
                    number = None
                if key == "expected" and number is not None and math.isfinite(number) and expected_is_log1p:
                    try:
                        number = math.expm1(number)
                    except OverflowError:
                        number = None
                point[key] = number if number is not None and math.isfinite(number) else None
            # Preserve optional legacy Z and current S95 fields. Schema 3
            # uses S95 and does not require the legacy Z column.
            for key in (
                "expected_log1p", "value_log1p", "base", "level", "sigma",
                "residual", "clean_residual", "m50", "m80",
                "reference_count", "reference_week_count",
                "level_sample_count", "calibration_sample_count",
            ):
                if key not in field_names:
                    continue
                try:
                    number = float(row.get(key)) if row.get(key) not in (None, "") else None
                except (TypeError, ValueError, OverflowError):
                    number = None
                if number is not None and math.isfinite(number):
                    if key in {
                        "reference_count", "reference_week_count",
                        "level_sample_count", "calibration_sample_count",
                    }:
                        point[key] = int(number)
                    else:
                        point[key] = number
                else:
                    point[key] = None
            if has_raw_values:
                try:
                    raw_value = float(row.get("value_raw")) if row.get("value_raw") not in (None, "") else None
                except (TypeError, ValueError, OverflowError):
                    raw_value = None
                if raw_value is not None and math.isfinite(raw_value):
                    raw_values_by_timestamp[timestamp] = raw_value
                    point["actual"] = raw_value
                else:
                    point["actual"] = None
            else:
                point["actual"] = None
            tail.append(point)

    # The historical artifact can supply the same causal seasonal-naive
    # benchmark as the live engine: exact same slot, one full week earlier.
    for point in tail:
        point["benchmark_last_week"] = raw_values_by_timestamp.get(
            int(point["timestamp_ms"]) - 7 * 86_400_000
        )
    rows_by_timestamp = {int(point["timestamp_ms"]): point for point in tail}
    with _SHADOW_CACHE_LOCK:
        _SHADOW_ARTIFACT_CACHE[cache_key] = (signature[0], signature[1], signature[2], rows_by_timestamp)
        _SHADOW_ARTIFACT_CACHE.move_to_end(cache_key)
        while len(_SHADOW_ARTIFACT_CACHE) > _SHADOW_ARTIFACT_CACHE_MAX:
            _SHADOW_ARTIFACT_CACHE.popitem(last=False)
    return rows_by_timestamp



def _read_shadow_artifact_range(
    artifact: Path,
    *,
    lower_ms: int,
    upper_ms: int,
    expected_is_log1p: bool,
    artifact_schema_version: int = 1,
) -> dict[int, dict[str, Any]]:
    """Read only the requested historical window from a verified CSV artifact.

    Unlike the small in-memory live-tail cache, this reader can retrieve any
    timestamp in the completed 91-day Baseline artifact without truncating the
    result to its newest seven days. It streams the CSV and retains only the
    requested interval plus the preceding-week values needed by the benchmark.
    """
    if upper_ms < lower_ms:
        return {}
    required = {
        "timestamp_ms", "expected", "lower_50", "upper_50",
        "lower_80", "upper_80", "status",
    }
    if int(artifact_schema_version) >= 3:
        required.update({"lower_95", "upper_95", "s95"})
    else:
        required.add("z")

    requested: dict[int, dict[str, Any]] = {}
    raw_values_by_timestamp: dict[int, float] = {}
    previous_week_start = int(lower_ms) - 7 * 86_400_000
    read_upper = int(upper_ms) + 120_000
    with artifact.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise BaselineStudioError("Formula V4 artifact does not match its declared chart schema.")
        field_names = set(reader.fieldnames)
        has_raw_values = "value_raw" in field_names
        for row in reader:
            try:
                timestamp = int(float(row.get("timestamp_ms") or ""))
            except (TypeError, ValueError, OverflowError):
                continue
            if timestamp < previous_week_start or timestamp > read_upper:
                continue

            raw_value: float | None = None
            if has_raw_values:
                try:
                    candidate = float(row.get("value_raw")) if row.get("value_raw") not in (None, "") else None
                except (TypeError, ValueError, OverflowError):
                    candidate = None
                if candidate is not None and math.isfinite(candidate):
                    raw_value = candidate
                    raw_values_by_timestamp[timestamp] = candidate

            if timestamp < int(lower_ms) - 120_000:
                continue
            point: dict[str, Any] = {
                "timestamp_ms": timestamp,
                "status": str(row.get("status") or ""),
                "actual": raw_value,
            }
            for key in (
                "expected", "lower_50", "upper_50", "lower_80", "upper_80",
                "lower_95", "upper_95", "s95", "z",
            ):
                try:
                    number = float(row.get(key)) if row.get(key) not in (None, "") else None
                except (TypeError, ValueError, OverflowError):
                    number = None
                if key == "expected" and number is not None and math.isfinite(number) and expected_is_log1p:
                    try:
                        number = math.expm1(number)
                    except OverflowError:
                        number = None
                point[key] = number if number is not None and math.isfinite(number) else None

            for key in (
                "expected_log1p", "value_log1p", "base", "level", "sigma",
                "residual", "clean_residual", "m50", "m80",
                "reference_count", "reference_week_count",
                "level_sample_count", "calibration_sample_count",
            ):
                if key not in field_names:
                    continue
                try:
                    number = float(row.get(key)) if row.get(key) not in (None, "") else None
                except (TypeError, ValueError, OverflowError):
                    number = None
                if number is not None and math.isfinite(number):
                    point[key] = int(number) if key in {
                        "reference_count", "reference_week_count",
                        "level_sample_count", "calibration_sample_count",
                    } else number
                else:
                    point[key] = None
            requested[timestamp] = point

    for timestamp, point in requested.items():
        point["benchmark_last_week"] = raw_values_by_timestamp.get(
            timestamp - 7 * 86_400_000
        )
    return requested

def _shadow_historical_preview_items(
    payload: dict[str, Any],
    series_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """Load the latest published historical curves without waiting for Live V4.

    This is a read-only display path. These rows are never merged into Live
    points, never mark a Live point READY, and never participate in alerts.
    """
    requested = payload.get("series_timestamps") or {}
    upper_by_series: dict[str, int] = {}
    lower_by_series: dict[str, int] = {}
    for series_id in series_ids:
        values: list[int] = []
        for raw in requested.get(series_id, []) if isinstance(requested, dict) else []:
            try:
                value = int(raw)
            except (TypeError, ValueError, OverflowError):
                continue
            if value > 0:
                values.append(value)
        if values:
            upper_by_series[series_id] = max(values)
            lower_by_series[series_id] = min(values)

    if not upper_by_series:
        return {}

    current_config_sha256, current_algorithm_revision, current_schema_version = (
        _current_formula_artifact_identity()
    )
    registry_config = _read_json(COLLECTOR_CONFIG_PATH)
    registered_folders = {
        str(row.get("series_id") or "").strip(): str(
            row.get("baseline_folder") or ""
        ).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        for row in (registry_config.get("series") or [])
        if isinstance(row, dict) and row.get("series_id") and row.get("baseline_folder")
    }

    previews: dict[str, dict[str, Any]] = {
        series_id: {
            "historical_artifact_points": [],
            "historical_artifact_source": None,
            "historical_artifact_id": None,
            "historical_artifact_reset": True,
            "historical_artifact_state": "unavailable",
            "historical_artifact_compatibility": {
                "compatible": False,
                "display_overlay_allowed": False,
                "used_for_live_gap_fill": False,
                "gap_fill_rows": 0,
                "reason": "No completed historical artifact matches the current Formula configuration.",
            },
        }
        for series_id in upper_by_series
    }
    stale_reasons: dict[str, str] = {}
    for run_dir in _iter_runs(_reports_root()):
        if all(previews[sid].get("historical_artifact_state") in {"current", "current_no_overlap"} for sid in upper_by_series):
            break
        try:
            run_manifest = _read_json(run_dir / "manifest.json")
        except BaselineStudioError:
            continue
        if str(run_manifest.get("status") or "").upper() not in {
            "COMPLETED", "COMPLETED_WITH_ERRORS", "STOPPED"
        }:
            continue

        for panel in run_manifest.get("panels") or []:
            if not isinstance(panel, dict) or str(panel.get("status") or "").upper() != "COMPLETED":
                continue
            series_id = str(panel.get("series_id") or "").strip()
            if series_id not in upper_by_series or previews[series_id].get("historical_artifact_state") in {"current", "current_no_overlap"}:
                continue
            folder = str(panel.get("panel_folder") or "").strip()
            expected_folder = registered_folders.get(series_id)
            if (
                not _FOLDER_RE.fullmatch(folder)
                or not expected_folder
                or folder.casefold() != expected_folder.casefold()
            ):
                continue
            upper_ms = upper_by_series[series_id]
            lower_ms = lower_by_series[series_id]
            try:
                artifact = _resolve_formula_artifact(panel)
                artifact_manifest = _read_formula_candidate_manifest(panel, artifact)
                model_meta = artifact_manifest.get("formula_v3") or {}
                schema_version = int(
                    artifact_manifest.get("artifact_schema_version")
                    or model_meta.get("artifact_schema_version")
                    or 1
                )
                if str(artifact_manifest.get("formula_config_sha256") or "").casefold() != current_config_sha256.casefold():
                    stale_reasons.setdefault(series_id, "Saved Baseline was calculated with a different Formula configuration; rebuild the historical Baseline to display current calculations.")
                    continue
                if str(artifact_manifest.get("algorithm_revision") or "") != current_algorithm_revision:
                    stale_reasons.setdefault(series_id, "Saved Baseline was calculated with a different algorithm revision; rebuild the historical Baseline.")
                    continue
                if schema_version != current_schema_version:
                    stale_reasons.setdefault(series_id, "Saved Baseline uses an older artifact schema; rebuild the historical Baseline.")
                    continue
                rows_by_timestamp = _read_shadow_artifact_range(
                    artifact,
                    lower_ms=lower_ms - 120_000,
                    upper_ms=upper_ms + 120_000,
                    expected_is_log1p=schema_version < 2,
                    artifact_schema_version=schema_version,
                )
            except (BaselineStudioError, OSError, csv.Error, UnicodeError, TypeError, ValueError) as exc:
                stale_reasons.setdefault(series_id, f"Saved Baseline artifact could not be verified: {type(exc).__name__}: {exc}")
                continue

            historical_points = sorted(
                (
                    dict(point)
                    for timestamp, point in rows_by_timestamp.items()
                    if lower_ms - 120_000 <= int(timestamp) <= upper_ms + 120_000
                    and isinstance(point.get("expected"), (int, float))
                    and math.isfinite(float(point["expected"]))
                ),
                key=lambda point: int(point.get("timestamp_ms") or 0),
            )
            if not historical_points:
                previews[series_id] = {
                    "historical_artifact_points": [],
                    "historical_artifact_source": "historical_artifact_preview",
                    "historical_artifact_id": f"{run_dir.parent.name}/{run_dir.name}",
                    "historical_artifact_reset": False,
                    "historical_artifact_state": "current_no_overlap",
                    "historical_artifact": str(artifact.relative_to(PROJECT_ROOT)),
                    "historical_artifact_compatibility": {
                        "compatible": True,
                        "display_overlay_allowed": True,
                        "used_for_live_gap_fill": False,
                        "gap_fill_rows": 0,
                        "reason": "The newest artifact matches the current Formula configuration, but has no points in the requested chart window.",
                    },
                }
                continue

            previews[series_id] = {
                "historical_artifact_points": historical_points,
                "historical_artifact_source": "historical_artifact_preview",
                "historical_artifact_id": f"{run_dir.parent.name}/{run_dir.name}",
                "historical_artifact_reset": False,
                "historical_artifact_state": "current",
                "historical_artifact": str(artifact.relative_to(PROJECT_ROOT)),
                "historical_formula_v3": artifact_manifest.get("formula_v3") or {},
                "historical_build_metrics": {
                    "ready_slots": int(panel.get("baseline_ready_slots") or 0),
                    "observed_slots": int(
                        panel.get("baseline_observed_slots")
                        or panel.get("baseline_rows")
                        or len(historical_points)
                    ),
                    "ready_coverage_ratio": panel.get("baseline_ready_coverage_ratio"),
                    "observed_ready_ratio": panel.get("baseline_observed_ready_ratio"),
                    "source_coverage_ratio": artifact_manifest.get("source_window_coverage_ratio"),
                    "slot_coverage_ratio": panel.get("baseline_slot_coverage_ratio"),
                    "total_build_seconds": panel.get("baseline_total_seconds"),
                    "window_start": panel.get("baseline_window_start"),
                    "window_end": panel.get("baseline_window_end"),
                    "source_data_version_id": artifact_manifest.get("source_data_version_id"),
                    "formula_config_sha256": artifact_manifest.get("formula_config_sha256"),
                },
                "historical_artifact_preview_only": True,
                "historical_artifact_compatibility": {
                    "compatible": True,
                    "reason": "Artifact Formula configuration, algorithm revision and schema match the currently loaded model. Historical preview remains read-only and is not used for alerts.",
                    "display_overlay_allowed": True,
                    "used_for_live_gap_fill": False,
                    "gap_fill_rows": 0,
                },
            }
    for series_id, reason in stale_reasons.items():
        if previews[series_id].get("historical_artifact_state") != "current":
            previews[series_id]["historical_artifact_state"] = "stale"
            previews[series_id]["historical_artifact_compatibility"] = {
                "compatible": False,
                "display_overlay_allowed": False,
                "used_for_live_gap_fill": False,
                "gap_fill_rows": 0,
                "reason": reason,
            }
    return previews



def _shadow_historical_preview_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return saved historical Baseline points without starting Formula V4 Live.

    This endpoint is used when the operator drags the chart into older data.
    It reads immutable, completed walk-forward artifacts only; it never invokes
    the Live evaluator and therefore cannot change the Live checkpoint/cache.
    """
    requested = payload.get("series_timestamps")
    if not isinstance(requested, dict) or not requested:
        raise BaselineStudioError("series_timestamps must be a non-empty object.")
    if len(requested) > 2:
        raise BaselineStudioError("Historical preview accepts only the two Shad/Rubika Formula V4 series.")

    allowed = {"SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"}
    normalized: dict[str, list[int]] = {}
    total = 0
    for raw_series_id, raw_values in requested.items():
        series_id = str(raw_series_id or "").strip()
        if series_id not in allowed:
            raise BaselineStudioError(f"Historical preview does not support Series ID: {series_id or 'missing'}.")
        if not isinstance(raw_values, list):
            raise BaselineStudioError(f"Historical timestamps for {series_id} must be an array.")
        if len(raw_values) > 10_000:
            raise BaselineStudioError(f"Too many historical timestamps requested for {series_id}.")
        values: list[int] = []
        seen: set[int] = set()
        for raw in raw_values:
            if isinstance(raw, bool):
                continue
            try:
                value = int(raw)
            except (TypeError, ValueError, OverflowError):
                continue
            if value <= 0 or value in seen:
                continue
            seen.add(value)
            values.append(value)
        if values:
            normalized[series_id] = sorted(values)
            total += len(values)
    if not normalized:
        raise BaselineStudioError("No valid historical timestamps were supplied.")
    if total > 20_000:
        raise BaselineStudioError("At most 20,000 historical timestamps may be requested per preview.")

    normalized_payload = {"series_timestamps": normalized}
    previews = _shadow_historical_preview_items(
        normalized_payload,
        sorted(normalized),
    )
    items: dict[str, Any] = {}
    for series_id in normalized:
        preview = dict(previews.get(series_id) or {})
        points = preview.get("historical_artifact_points") or []
        items[series_id] = {
            "status": "historical_preview" if points else "historical_preview_unavailable",
            "source": "saved_walk_forward_artifact",
            "points": [],
            **preview,
        }
    return {
        "ok": True,
        "mode": "historical_preview_only",
        "calculation_status": "completed",
        "items": items,
    }

def _attach_shadow_historical_preview(
    response: dict[str, Any],
    previews: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Attach saved historical curves to an immediate processing/warmup response."""
    if not previews:
        return response
    result = dict(response)
    items = dict(result.get("items") or {})
    for series_id, preview in previews.items():
        item = dict(items.get(series_id) or {})
        old_id = item.get("historical_artifact_id")
        new_id = preview.get("historical_artifact_id")
        if preview.get("historical_artifact_reset") or old_id != new_id:
            item.update(preview)
        else:
            # Same immutable artifact: retain earlier visible-window rows and
            # merge only the newly requested timestamps from this response.
            old_points = item.get("historical_artifact_points") or []
            new_points = preview.get("historical_artifact_points") or []
            by_timestamp = {
                int(point["timestamp_ms"]): point
                for point in old_points
                if isinstance(point, dict) and str(point.get("timestamp_ms", "")).isdigit()
            }
            for point in new_points:
                if isinstance(point, dict):
                    try:
                        by_timestamp[int(point["timestamp_ms"])] = point
                    except (KeyError, TypeError, ValueError, OverflowError):
                        continue
            item.update(preview)
            item["historical_artifact_points"] = [by_timestamp[key] for key in sorted(by_timestamp)]
        items[series_id] = item
    result["items"] = items
    return result


def _shadow_curves_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return six-hour live curves, seeded from the newest verified Baseline artifact.

    Candidate discovery happens before the live evaluator so the evaluator can
    reuse the exact historical walk-forward artifact as its durable checkpoint.
    The artifact is never promoted to Live READY; it remains a read-only visual
    reference and only verified live calculations contribute operational status.
    """
    requested = payload.get("series_timestamps")
    if not isinstance(requested, dict) or not requested:
        raise BaselineStudioError("series_timestamps must be a non-empty object.")
    if len(requested) > 250:
        raise BaselineStudioError("At most 250 series may be requested per Shadow refresh.")

    normalized: dict[str, list[int]] = {}
    total_requested_timestamps = 0
    for raw_series_id, raw_timestamps in requested.items():
        series_id = str(raw_series_id or "").strip()
        if not series_id or len(series_id) > 160:
            raise BaselineStudioError("A requested Series ID is invalid.")
        if not isinstance(raw_timestamps, list) or not raw_timestamps:
            continue
        if len(raw_timestamps) > 10000:
            raise BaselineStudioError(
                f"Too many timestamps requested for {series_id}; the maximum is 10,000 per Series."
            )
        total_requested_timestamps += len(raw_timestamps)
        if total_requested_timestamps > 50000:
            raise BaselineStudioError("At most 50,000 timestamps may be requested per Shadow refresh.")
        values: list[int] = []
        seen: set[int] = set()
        for raw in raw_timestamps:
            if isinstance(raw, bool):
                continue
            try:
                value = int(raw)
            except (TypeError, ValueError, OverflowError):
                continue
            if value <= 0 or value > 9_007_199_254_740_991 or value in seen:
                continue
            seen.add(value)
            values.append(value)
        if values:
            normalized[series_id] = sorted(values)
    if not normalized:
        return {"ok": True, "mode": "shadow_only", "calculation_status": "completed", "items": {}}

    # Find the newest complete, checksum-verified artifact first. Passing this
    # artifact into the live engine is essential: otherwise a missing checkpoint
    # causes a redundant 100-day rebuild even though the same 91-day model has
    # just been calculated and published by Baseline Studio.
    current_config_sha256, current_algorithm_revision, current_schema_version = (
        _current_formula_artifact_identity()
    )
    registry_config = _read_json(COLLECTOR_CONFIG_PATH)
    registered_folders = {
        str(row.get("series_id") or "").strip(): str(
            row.get("baseline_folder") or ""
        ).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        for row in (registry_config.get("series") or [])
        if isinstance(row, dict) and row.get("series_id") and row.get("baseline_folder")
    }
    candidates: dict[str, tuple[Path, Path, dict[str, Any], str, str, dict[int, dict[str, Any]], dict[str, Any]]] = {}
    candidate_errors: dict[str, str] = {}

    for run_dir in _iter_runs(_reports_root()):
        if len(candidates) >= len(normalized):
            break
        try:
            run_manifest = _read_json(run_dir / "manifest.json")
        except BaselineStudioError:
            continue
        if str(run_manifest.get("status") or "").upper() not in {
            "COMPLETED", "COMPLETED_WITH_ERRORS", "STOPPED"
        }:
            continue
        for panel in run_manifest.get("panels") or []:
            if not isinstance(panel, dict) or str(panel.get("status") or "").upper() != "COMPLETED":
                continue
            series_id = str(panel.get("series_id") or "").strip()
            if series_id not in normalized or series_id in candidates:
                continue
            folder = str(panel.get("panel_folder") or "").strip()
            expected_folder = registered_folders.get(series_id)
            if (
                not _FOLDER_RE.fullmatch(folder)
                or not expected_folder
                or folder.casefold() != expected_folder.casefold()
            ):
                continue
            try:
                artifact = _resolve_formula_artifact(panel)
                artifact_manifest = _read_formula_candidate_manifest(panel, artifact)
                model_meta = artifact_manifest.get("formula_v3") or {}
                artifact_schema = int(
                    artifact_manifest.get("artifact_schema_version")
                    or model_meta.get("artifact_schema_version")
                    or 1
                )
                if str(artifact_manifest.get("formula_config_sha256") or "").casefold() != current_config_sha256.casefold():
                    candidate_errors.setdefault(series_id, "Saved Baseline uses a different Formula configuration; rebuild required.")
                    continue
                if str(artifact_manifest.get("algorithm_revision") or "") != current_algorithm_revision:
                    candidate_errors.setdefault(series_id, "Saved Baseline uses a different algorithm revision; rebuild required.")
                    continue
                if artifact_schema != current_schema_version:
                    candidate_errors.setdefault(series_id, "Saved Baseline uses an older artifact schema; rebuild required.")
                    continue
                sidecar_value = str(panel.get("baseline_artifact_manifest") or "").strip()
                if not sidecar_value:
                    raise BaselineStudioError("Formula V4 candidate has no provenance manifest.")
                sidecar_path = Path(sidecar_value).expanduser()
                if not sidecar_path.is_absolute():
                    sidecar_path = PROJECT_ROOT / sidecar_path
                sidecar_path = sidecar_path.resolve()
                sidecar_path.relative_to((PROJECT_ROOT / "data" / "reports").resolve())
                model_meta = artifact_manifest.get("formula_v3") or {}
                schema_version = int(
                    artifact_manifest.get("artifact_schema_version")
                    or model_meta.get("artifact_schema_version")
                    or 1
                )
                rows_by_timestamp = _read_shadow_artifact_tail(
                    artifact,
                    expected_is_log1p=schema_version < 2,
                    artifact_schema_version=schema_version,
                    artifact_sha256=str(artifact_manifest.get("artifact_sha256") or ""),
                )
            except (BaselineStudioError, OSError, csv.Error, UnicodeError, TypeError, ValueError) as exc:
                candidate_errors.setdefault(series_id, str(exc))
                continue
            candidates[series_id] = (
                artifact,
                sidecar_path,
                panel,
                run_dir.parent.name,
                run_dir.name,
                rows_by_timestamp,
                artifact_manifest,
            )

    seed_candidates = {
        series_id: {
            "artifact_path": str(candidate[0]),
            "manifest_path": str(candidate[1]),
        }
        for series_id, candidate in candidates.items()
    }

    try:
        live_items = build_live_formula_v3_shadow(
            normalized,
            PROJECT_ROOT,
            candidate_artifacts=seed_candidates or None,
        )
    except Exception as exc:
        live_items = {
            series_id: {
                "status": "live_engine_error",
                "reason": f"{type(exc).__name__}: {exc}",
                "source": "collector_v4_sqlite",
                "points": [],
            }
            for series_id in normalized
        }

    items: dict[str, Any] = {}
    for series_id, timestamps in normalized.items():
        live_item = live_items.get(series_id)
        if not isinstance(live_item, dict):
            live_item = {
                "status": "shadow_unavailable",
                "reason": "Live Formula V4 did not return a result for this Series.",
                "source": "collector_v4_sqlite",
                "points": [],
            }
        else:
            live_item = dict(live_item)

        candidate = candidates.get(series_id)
        if candidate is not None:
            artifact, sidecar_path, panel, run_date, run_id, rows_by_timestamp, artifact_manifest = candidate
            compatible, compatibility_reason = _formula_candidate_compatibility(
                artifact_manifest, live_item, series_id
            )
            requested_lower_ms = min(timestamps) - 120_000
            requested_upper_ms = max(timestamps) + 120_000
            historical_points = sorted(
                (
                    point for point in rows_by_timestamp.values()
                    if requested_lower_ms <= int(point.get("timestamp_ms") or 0) <= requested_upper_ms
                ),
                key=lambda point: int(point.get("timestamp_ms") or 0),
            )
            historical_metrics = {
                "ready_slots": int(panel.get("baseline_ready_slots") or 0),
                "observed_slots": int(
                    panel.get("baseline_observed_slots")
                    or panel.get("baseline_rows")
                    or len(historical_points)
                ),
                "ready_coverage_ratio": panel.get("baseline_ready_coverage_ratio"),
                "observed_ready_ratio": panel.get("baseline_observed_ready_ratio"),
                "source_coverage_ratio": artifact_manifest.get("source_window_coverage_ratio"),
                "slot_coverage_ratio": panel.get("baseline_slot_coverage_ratio"),
                "total_build_seconds": panel.get("baseline_total_seconds"),
                "window_start": panel.get("baseline_window_start"),
                "window_end": panel.get("baseline_window_end"),
                "source_data_version_id": artifact_manifest.get("source_data_version_id"),
                "formula_config_sha256": artifact_manifest.get("formula_config_sha256"),
            }
            live_item.update({
                "historical_artifact_points": historical_points,
                "historical_artifact_source": "historical_artifact",
                "historical_artifact_id": f"{run_date}/{run_id}",
                "historical_artifact_reset": False,
                "historical_artifact_state": "current",
                "historical_artifact": str(artifact.relative_to(PROJECT_ROOT)),
                "historical_artifact_manifest": str(sidecar_path.relative_to(PROJECT_ROOT)),
                "historical_formula_v3": artifact_manifest.get("formula_v3") or {},
                "historical_build_metrics": historical_metrics,
                "historical_artifact_preview_only": True,
                "historical_artifact_compatibility": {
                    "compatible": compatible,
                    "reason": compatibility_reason,
                    "display_overlay_allowed": compatible,
                    "used_for_live_gap_fill": False,
                    "gap_fill_rows": 0,
                },
            })
        else:
            live_item.update({
                "historical_artifact_points": [],
                "historical_artifact_source": None,
                "historical_artifact_id": None,
                "historical_artifact_reset": True,
                "historical_artifact_state": "stale_or_unavailable",
                "historical_artifact_compatibility": {
                    "compatible": False,
                    "reason": candidate_errors.get(
                        series_id,
                        "No completed Baseline artifact matches the current Formula configuration and algorithm.",
                    ),
                    "display_overlay_allowed": False,
                    "used_for_live_gap_fill": False,
                    "gap_fill_rows": 0,
                },
            })
        items[series_id] = live_item

    live_ready = {
        series_id for series_id, item in items.items()
        if isinstance(item, dict) and any(
            isinstance(point, dict)
            and str(point.get("status") or "").upper() == "READY"
            for point in (item.get("points") or [])
        )
    }
    mode = "live_formula_v4" if live_ready else "shadow_only"
    return {
        "ok": True,
        "mode": mode,
        "calculation_status": "completed",
        "items": items,
    }

def _shadow_background_identity(payload: dict[str, Any]) -> tuple[str, str, list[str]]:
    requested = payload.get("series_timestamps")
    if not isinstance(requested, dict):
        raise BaselineStudioError("series_timestamps must be a non-empty object.")
    series_ids = sorted(str(key).strip() for key, value in requested.items() if str(key).strip() and isinstance(value, list) and value)
    if not series_ids:
        raise BaselineStudioError("series_timestamps must be a non-empty object.")
    group_key = hashlib.sha256("|".join(series_ids).encode("utf-8")).hexdigest()
    payload_text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    revision_tokens: dict[str, Any] = {}
    try:
        registry = load_v4_registry(PROJECT_ROOT)
        for series_id in series_ids:
            item = registry.get(series_id)
            revision_tokens[series_id] = (
                read_graph_revision_token(item, project_root=PROJECT_ROOT) if item else None
            )
    except Exception:
        # The worker remains authoritative; a missing fast revision token only
        # reduces request de-duplication, never changes the source data contract.
        revision_tokens = {}
    identity = hashlib.sha256(
        (payload_text + "|" + json.dumps(revision_tokens, sort_keys=True, default=str)).encode("utf-8")
    ).hexdigest()
    return group_key, identity, series_ids


def _shadow_processing_payload(series_ids: list[str]) -> dict[str, Any]:
    return {
        "ok": True,
        "mode": "shadow_only",
        "items": {
            series_id: {
                "status": "shadow_processing",
                "reason": "Formula V4 is calculating in the background from Collector V4 Hot/Cold SQLite. Observed telemetry remains available while the model curve is prepared.",
                "source": "collector_v4_background",
                "points": [],
                "formula_v3": {
                    "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
                    "algorithm_version": 4,
                    "diagnostics": {"calculation_state": "BACKGROUND_RUNNING"},
                },
            }
            for series_id in series_ids
        },
    }


def _shadow_previous_revision_preview(
    completed: dict[str, Any] | None,
    payload: dict[str, Any],
    series_ids: list[str],
) -> dict[str, Any]:
    """Keep the last completed causal curve visible, but never call it READY."""
    response = _shadow_processing_payload(series_ids)
    if not isinstance(completed, dict):
        return response
    requested = payload.get("series_timestamps") or {}
    completed_items = completed.get("items") or {}
    for series_id in series_ids:
        previous = completed_items.get(series_id)
        if not isinstance(previous, dict):
            continue
        allowed: set[int] = set()
        for value in requested.get(series_id, []):
            try:
                allowed.add(int(value))
            except (TypeError, ValueError, OverflowError):
                continue
        points = []
        for raw_point in previous.get("points") or []:
            if not isinstance(raw_point, dict):
                continue
            timestamp = raw_point.get("timestamp_ms")
            try:
                timestamp = int(timestamp)
            except (TypeError, ValueError, OverflowError):
                continue
            if timestamp not in allowed:
                continue
            point = dict(raw_point)
            point["status"] = "STALE_CACHE"
            point["anomaly_status"] = "NO_ALERT"
            point["anomaly_direction"] = "NONE"
            points.append(point)
        item = {
            **previous,
            "status": "shadow_processing",
            "reason": "Showing the last completed causal curve as a provisional preview while the newest Collector revision is recalculated. These points are not READY and cannot issue alerts.",
            "source": "collector_v4_previous_revision_preview",
            "points": points,
        }
        formula = dict(item.get("formula_v3") or {})
        diagnostics = dict(formula.get("diagnostics") or {})
        diagnostics["calculation_state"] = "BACKGROUND_RUNNING_WITH_PREVIOUS_PREVIEW"
        diagnostics["preview_not_ready"] = True
        formula["diagnostics"] = diagnostics
        item["formula_v3"] = formula
        response["items"][series_id] = item
    return response


def _shadow_response_with_calculation_id(
    response: dict[str, Any], calculation_id: str, status: str
) -> dict[str, Any]:
    result = dict(response)
    result["calculation_id"] = calculation_id
    result["calculation_status"] = status
    return result


_SHAD_RUBIKA_LIVE_SERIES = frozenset({
    "SHAD_RUBIKA_TRAFFIC",
    "SHAD_RUBIKA_SESSIONS",
})


def _shadow_initial_backfill_gate(series_ids: list[str]) -> dict[str, Any] | None:
    """Do not launch a costly live model build until the paired source history is complete."""
    requested_ids = {str(value).strip() for value in series_ids if str(value).strip()}
    if not requested_ids or not requested_ids.issubset(_SHAD_RUBIKA_LIVE_SERIES):
        return None

    registry = load_v4_registry(PROJECT_ROOT)
    blocked: dict[str, dict[str, Any]] = {}
    baseline_config = _read_json(BASELINE_CONFIG_PATH)
    formula_config = (
        (baseline_config.get("algorithm") or {}).get("formula_v3") or {}
    )
    minimum_days = formula_v4_minimum_history_days(formula_config)
    target_days = max(minimum_days, int(formula_config.get("history_context_days") or 100))
    minimum_coverage = formula_v4_minimum_source_coverage_ratio(formula_config)

    available_graphs = {
        series_id: registry[series_id]
        for series_id in sorted(requested_ids)
        if series_id in registry
    }
    for series_id in sorted(requested_ids - set(available_graphs)):
        blocked[series_id] = {
            "ready": False,
            "metadata_available": False,
            "initial_collection_status": "series_unregistered",
        }
    if available_graphs:
        try:
            readiness, window_lower_ms, window_upper_ms, effective_days = (
                read_paired_model_window_health(
                    available_graphs,
                    project_root=PROJECT_ROOT,
                    target_days=target_days,
                    minimum_days=minimum_days,
                    minimum_coverage_ratio=minimum_coverage,
                )
            )
            for series_id, health in readiness.items():
                health["paired_window_effective_days"] = effective_days
                health["paired_window_target_days"] = target_days
                if not health.get("ready"):
                    blocked[series_id] = health
        except Exception as exc:
            for series_id in available_graphs:
                blocked[series_id] = {
                    "ready": False,
                    "metadata_available": False,
                    "initial_collection_status": "health_check_error",
                    "metadata_error": f"{type(exc).__name__}: {exc}",
                }

    if not blocked:
        return None

    items: dict[str, Any] = {}
    for series_id in sorted(requested_ids):
        health = blocked.get(series_id)
        if health is None:
            reason = (
                "The paired Shad/Rubika current model windows are not yet sufficiently covered; "
                "Formula V4 is waiting so both operational graphs use the same verified history."
            )
            diagnostics = {"calculation_state": "WAITING_FOR_PAIRED_INITIAL_BACKFILL"}
        else:
            reason = _initial_backfill_not_ready_message(series_id, health)
            diagnostics = {
                "calculation_state": "WAITING_FOR_INITIAL_BACKFILL",
                "initial_backfill_status": health.get("initial_collection_status"),
                "successful_chunks": health.get("successful_initial_chunks", 0),
                "expected_chunks": health.get("expected_initial_chunks", 0),
                "unresolved_chunks": health.get("unresolved_initial_chunk_count"),
                "retry_backoff_chunks": health.get(
                    "retry_backoff_initial_chunks",
                    health.get("retry_exhausted_initial_chunks", 0),
                ),
                "current_window_coverage": health.get("required_window_coverage_ratio"),
                "current_window_missing_slots": health.get("required_window_missing_slots"),
                "minimum_window_coverage": health.get("required_window_minimum_coverage_ratio"),
                "effective_window_days": health.get("effective_window_days"),
                "preferred_window_days": health.get("preferred_window_days"),
                "window_fallback_used": health.get("window_fallback_used"),
                "preferred_window_coverage": health.get("preferred_window_coverage_ratio"),
            }
        items[series_id] = {
            "status": "shadow_warmup",
            "reason": reason,
            "source": "collector_v4_initial_backfill_gate",
            "points": [],
            "formula_v3": {
                "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
                "algorithm_version": 4,
                "diagnostics": diagnostics,
            },
        }
    return {
        "ok": True,
        "mode": "shadow_only",
        "calculation_status": "waiting_for_initial_backfill",
        "items": items,
    }


def _shadow_curves_background(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Start Formula V4 or register a pollable source-readiness wait."""
    group_key, identity, series_ids = _shadow_background_identity(payload)
    try:
        historical_previews = _shadow_historical_preview_items(payload, series_ids)
    except Exception:
        # A missing/invalid saved artifact must not block the authoritative Live
        # calculation. It only means there is no immediate historical preview.
        historical_previews = {}
    waiting_response = _shadow_initial_backfill_gate(series_ids)
    if waiting_response is not None:
        waiting_response = _attach_shadow_historical_preview(
            waiting_response, historical_previews
        )
    if waiting_response is not None:
        with _SHADOW_BACKGROUND_LOCK:
            active_state = _SHADOW_BACKGROUND_JOBS.get(group_key)
            active_future = active_state.get("future") if active_state else None
            if (
                active_state is not None
                and active_state.get("identity") == identity
                and active_future is not None
                and not active_future.done()
            ):
                preview = _shadow_previous_revision_preview(
                    active_state.get("last_completed_result"), payload, series_ids
                )
                preview = _attach_shadow_historical_preview(preview, historical_previews)
                return 202, _shadow_response_with_calculation_id(
                    preview, identity, "shadow_processing"
                )
            _SHADOW_WAITING_JOBS[group_key] = {
                "identity": identity,
                "payload": json.loads(json.dumps(payload, default=str)),
                "series_ids": list(series_ids),
                "last_response": waiting_response,
                "last_checked_monotonic": time.monotonic(),
                "poll_in_flight": False,
            }
        return 200, _shadow_response_with_calculation_id(
            waiting_response, identity, "waiting_for_initial_backfill"
        )

    with _SHADOW_BACKGROUND_LOCK:
        _SHADOW_WAITING_JOBS.pop(group_key, None)
        state = _SHADOW_BACKGROUND_JOBS.get(group_key)
        if state is not None:
            future: Future = state["future"]
            if not future.done():
                if state.get("identity") == identity:
                    preview = _shadow_previous_revision_preview(
                        state.get("last_completed_result"), payload, series_ids
                    )
                    preview = _attach_shadow_historical_preview(preview, historical_previews)
                    return 202, _shadow_response_with_calculation_id(
                        preview, identity, "shadow_processing"
                    )

                # A newer source revision arrived while this group's previous
                # job is still running. Queue only the newest request behind it.
                # If the queued future has not started, replace it rather than
                # allowing an unbounded backlog of stale recalculations.
                future.cancel()
                next_future = _SHADOW_BACKGROUND_EXECUTOR.submit(
                    _shadow_curves_payload, payload
                )
                previous_completed = state.get("last_completed_result")
                _SHADOW_BACKGROUND_JOBS[group_key] = {
                    "identity": identity,
                    "future": next_future,
                    "last_completed_result": previous_completed,
                    "started_at_monotonic": time.monotonic(),
                }
                preview = _shadow_previous_revision_preview(
                    previous_completed, payload, series_ids
                )
                preview = _attach_shadow_historical_preview(preview, historical_previews)
                return 202, _shadow_response_with_calculation_id(
                    preview, identity, "shadow_processing"
                )
            try:
                completed = future.result()
            except Exception as exc:
                _SHADOW_BACKGROUND_JOBS.pop(group_key, None)
                raise BaselineStudioError(
                    f"Background Formula V4 calculation failed: {type(exc).__name__}: {exc}"
                ) from exc
            if not isinstance(completed, dict):
                _SHADOW_BACKGROUND_JOBS.pop(group_key, None)
                raise BaselineStudioError(
                    "Background Formula V4 calculation returned no result payload; "
                    "the job is marked failed instead of remaining in MODEL CALCULATING."
                )
            if state.get("identity") == identity:
                state["last_completed_result"] = completed
                # Preserve the legacy completed-response contract. A job ID
                # is needed only for the status-only polling path while running.
                return 200, completed
            # The source revision/window moved while the previous build was
            # running. Preserve its overlapping causal points as a non-READY
            # preview, then queue one build for the newest request.
            future = _SHADOW_BACKGROUND_EXECUTOR.submit(_shadow_curves_payload, payload)
            _SHADOW_BACKGROUND_JOBS[group_key] = {
                "identity": identity,
                "future": future,
                "last_completed_result": completed,
                "started_at_monotonic": time.monotonic(),
            }
            preview = _shadow_previous_revision_preview(completed, payload, series_ids)
            preview = _attach_shadow_historical_preview(preview, historical_previews)
            return 202, _shadow_response_with_calculation_id(
                preview, identity, "shadow_processing"
            )
        future = _SHADOW_BACKGROUND_EXECUTOR.submit(_shadow_curves_payload, payload)
        _SHADOW_BACKGROUND_JOBS[group_key] = {
            "identity": identity,
            "future": future,
            "last_completed_result": None,
            "started_at_monotonic": time.monotonic(),
        }
        initial_response = _attach_shadow_historical_preview(
            _shadow_processing_payload(series_ids), historical_previews
        )
        return 202, _shadow_response_with_calculation_id(
            initial_response, identity, "shadow_processing"
        )


def _shadow_waiting_status_response(
    response: dict[str, Any], calculation_id: str, status: str
) -> dict[str, Any]:
    """Attach the stable wait/build token to a readiness response."""
    return _shadow_response_with_calculation_id(response, calculation_id, status)


def _shadow_poll_waiting_job(
    group_key: str,
    calculation_id: str,
) -> dict[str, Any]:
    """Recheck readiness and automatically submit the saved request when ready."""
    with _SHADOW_BACKGROUND_LOCK:
        current = _SHADOW_WAITING_JOBS.get(group_key)
        if current is None or str(current.get("identity") or "") != calculation_id:
            return {
                "ok": True,
                "calculation_status": "superseded",
                "calculation_id": calculation_id,
                "current_calculation_id": str(current.get("identity")) if current else None,
                "items": {},
            }
        if current.get("poll_in_flight"):
            return _shadow_waiting_status_response(
                current.get("last_response") or {"ok": True, "items": {}},
                calculation_id,
                "waiting_for_initial_backfill",
            )
        now_mono = time.monotonic()
        last_checked = float(current.get("last_checked_monotonic") or 0.0)
        if now_mono - last_checked < _SHADOW_READINESS_RECHECK_SECONDS:
            return _shadow_waiting_status_response(
                current.get("last_response") or {"ok": True, "items": {}},
                calculation_id,
                "waiting_for_initial_backfill",
            )
        current["poll_in_flight"] = True
        payload = json.loads(json.dumps(current.get("payload") or {}, default=str))
        series_ids = list(current.get("series_ids") or [])

    try:
        waiting_response = _shadow_initial_backfill_gate(series_ids)
    except Exception as exc:
        waiting_response = {
            "ok": True,
            "mode": "shadow_only",
            "items": {
                series_id: {
                    "status": "shadow_warmup",
                    "source": "collector_v4_initial_backfill_gate",
                    "reason": (
                        f"Collector V4 readiness check failed temporarily: "
                        f"{type(exc).__name__}: {exc}. The check will be retried."
                    ),
                    "points": [],
                    "formula_v3": {
                        "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
                        "algorithm_version": 4,
                        "diagnostics": {"calculation_state": "WAITING_FOR_SOURCE_READINESS"},
                    },
                }
                for series_id in series_ids
            },
        }

    if waiting_response is not None:
        with _SHADOW_BACKGROUND_LOCK:
            current = _SHADOW_WAITING_JOBS.get(group_key)
            if current is not None and str(current.get("identity") or "") == calculation_id:
                current["last_response"] = waiting_response
                current["last_checked_monotonic"] = time.monotonic()
                current["poll_in_flight"] = False
        return _shadow_waiting_status_response(
            waiting_response, calculation_id, "waiting_for_initial_backfill"
        )

    with _SHADOW_BACKGROUND_LOCK:
        current = _SHADOW_WAITING_JOBS.get(group_key)
        if current is None or str(current.get("identity") or "") != calculation_id:
            return {
                "ok": True,
                "calculation_status": "superseded",
                "calculation_id": calculation_id,
                "current_calculation_id": str(current.get("identity")) if current else None,
                "items": {},
            }

        active_state = _SHADOW_BACKGROUND_JOBS.get(group_key)
        active_future = active_state.get("future") if active_state else None
        if active_future is not None and not active_future.done():
            wait_again = current.get("last_response") or {"ok": True, "items": {}}
            for item in (wait_again.get("items") or {}).values():
                if isinstance(item, dict):
                    item["reason"] = (
                        "Source history is ready; waiting for the previous Formula V4 "
                        "calculation to release the single background worker."
                    )
            current["last_response"] = wait_again
            current["last_checked_monotonic"] = time.monotonic()
            current["poll_in_flight"] = False
            return _shadow_waiting_status_response(
                wait_again, calculation_id, "waiting_for_initial_backfill"
            )

        last_completed = None
        if active_future is not None and active_future.done():
            try:
                last_completed = active_future.result()
            except Exception:
                last_completed = active_state.get("last_completed_result")
            else:
                last_completed = last_completed or active_state.get("last_completed_result")
        elif active_state is not None:
            last_completed = active_state.get("last_completed_result")

        try:
            future = _SHADOW_BACKGROUND_EXECUTOR.submit(_shadow_curves_payload, payload)
        except Exception as exc:
            wait_again = current.get("last_response") or {"ok": True, "items": {}}
            for item in (wait_again.get("items") or {}).values():
                if isinstance(item, dict):
                    item["reason"] = (
                        f"Source history is ready, but the Formula V4 worker could not be "
                        f"started ({type(exc).__name__}: {exc}). The start will be retried."
                    )
            current["last_response"] = wait_again
            current["last_checked_monotonic"] = time.monotonic()
            current["poll_in_flight"] = False
            return _shadow_waiting_status_response(
                wait_again, calculation_id, "waiting_for_initial_backfill"
            )

        _SHADOW_BACKGROUND_JOBS[group_key] = {
            "identity": calculation_id,
            "future": future,
            "last_completed_result": last_completed,
            "started_at_monotonic": time.monotonic(),
        }
        _SHADOW_WAITING_JOBS.pop(group_key, None)
        preview = _shadow_previous_revision_preview(last_completed, payload, series_ids)
        return _shadow_response_with_calculation_id(
            preview, calculation_id, "shadow_processing"
        )


def _shadow_curves_background_status(
    series_ids: list[str], calculation_id: str
) -> dict[str, Any]:
    """Read job state; waiting jobs recheck source readiness without resending timestamps."""
    normalized_ids = sorted({
        str(series_id).strip()
        for series_id in series_ids
        if str(series_id).strip()
    })
    if not normalized_ids or len(normalized_ids) > 250:
        raise BaselineStudioError("series_ids must contain between 1 and 250 Series IDs.")
    if not calculation_id or len(calculation_id) != 64:
        raise BaselineStudioError("A valid Formula V4 calculation_id is required.")

    group_key = hashlib.sha256("|".join(normalized_ids).encode("utf-8")).hexdigest()
    with _SHADOW_BACKGROUND_LOCK:
        waiting_state = _SHADOW_WAITING_JOBS.get(group_key)
        if waiting_state is not None:
            current_waiting_id = str(waiting_state.get("identity") or "")
            if current_waiting_id != calculation_id:
                return {
                    "ok": True,
                    "calculation_status": "superseded",
                    "calculation_id": calculation_id,
                    "current_calculation_id": current_waiting_id or None,
                    "items": {},
                }
        else:
            waiting_state = None

    if waiting_state is not None:
        return _shadow_poll_waiting_job(group_key, calculation_id)

    with _SHADOW_BACKGROUND_LOCK:
        state = _SHADOW_BACKGROUND_JOBS.get(group_key)
        if state is None:
            return {
                "ok": True,
                "calculation_status": "not_found",
                "calculation_id": calculation_id,
                "items": {},
            }
        current_id = str(state.get("identity") or "")
        if current_id != calculation_id:
            return {
                "ok": True,
                "calculation_status": "superseded",
                "calculation_id": calculation_id,
                "current_calculation_id": current_id or None,
                "items": {},
            }
        future: Future = state["future"]
        if not future.done():
            return {
                "ok": True,
                "calculation_status": "shadow_processing",
                "calculation_id": calculation_id,
                "items": _shadow_processing_payload(normalized_ids)["items"],
            }
        try:
            completed = future.result()
        except Exception as exc:
            _SHADOW_BACKGROUND_JOBS.pop(group_key, None)
            return {
                "ok": False,
                "calculation_status": "failed",
                "calculation_id": calculation_id,
                "error": f"{type(exc).__name__}: {exc}",
                "items": {},
            }
        if not isinstance(completed, dict):
            _SHADOW_BACKGROUND_JOBS.pop(group_key, None)
            return {
                "ok": False,
                "calculation_status": "failed",
                "calculation_id": calculation_id,
                "error": "Formula V4 worker returned no result payload.",
                "items": {},
            }
        state["last_completed_result"] = completed
        return {
            "ok": True,
            "calculation_status": "completed",
            "calculation_id": calculation_id,
            "items": completed.get("items") if isinstance(completed, dict) else {},
            "mode": completed.get("mode") if isinstance(completed, dict) else "shadow_only",
        }


def handle_baseline_builder_get(handler, path: str, parsed, services: dict | None = None) -> bool:
    if path == "/api/baselines/builder/shadow-curves/status":
        query = parse_qs(parsed.query)
        raw_ids = str((query.get("series_ids") or [""])[0]).split(",")
        calculation_id = str((query.get("calculation_id") or [""])[0]).strip()
        try:
            response = _shadow_curves_background_status(raw_ids, calculation_id)
            handler.send_json(200, response)
        except BaselineStudioError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/baselines/builder/info":
        try:
            handler.send_json(200, _info_payload())
        except BaselineStudioError as exc:
            handler.send_json(503, {"ok": False, "error": str(exc)})
        return True

    if path == "/api/baselines/builder/status":
        try:
            current = _current_run(_reports_root())
            handler.send_json(200, {"ok": True, "active": bool(current and current.get("active")), "current": current})
        except Exception as exc:
            handler.send_json(503, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/baselines/builder/runs":
        query = parse_qs(parsed.query)
        try:
            limit = int((query.get("limit") or ["100"])[0])
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 500))
        items = []
        run_dirs = _iter_runs(_reports_root())
        for run_dir in run_dirs:
            result = _read_run(run_dir)
            if result and len(items) < limit:
                items.append(_summary(result))
        handler.send_json(200, {"ok": True, "items": items, "total": len(run_dirs)})
        return True

    prefix = "/api/baselines/builder/preview/"
    if path.startswith(prefix):
        try:
            parts = path[len(prefix):].split("/")
            if len(parts) != 2:
                raise BaselineStudioError("Preview route requires date and run ID.")
            run_dir = _safe_run_dir(_reports_root(), parts[0], parts[1])
            query = parse_qs(parsed.query)
            panel_folder = str((query.get("panel_folder") or [""])[0]).strip()
            handler.send_json(200, _preview_payload(run_dir, panel_folder))
        except BaselineStudioError as exc:
            status = 404 if "not found" in str(exc).casefold() or "no completed" in str(exc).casefold() else 400
            handler.send_json(status, {"ok": False, "error": str(exc)})
        return True

    prefix = "/api/baselines/builder/runs/"
    if path.startswith(prefix):
        try:
            parts = path[len(prefix):].split("/")
            if len(parts) != 2:
                raise BaselineStudioError("Run report route requires date and run ID.")
            run_dir = _safe_run_dir(_reports_root(), parts[0], parts[1])
            result = _read_run(run_dir, include_log=True)
            if result is None:
                handler.send_json(404, {"ok": False, "error": "Baseline run report not found."})
            else:
                handler.send_json(200, result)
        except BaselineStudioError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        return True
    return False


def handle_baseline_builder_post(handler, path: str, parsed, services: dict | None = None) -> bool:
    if path == "/api/baselines/builder/historical-preview":
        try:
            payload = _body(handler, max_bytes=2 * 1024 * 1024)
            handler.send_json(200, _shadow_historical_preview_payload(payload))
        except BaselineStudioError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/baselines/builder/shadow-curves":
        try:
            payload = _body(handler, max_bytes=2 * 1024 * 1024)
            status_code, response = _shadow_curves_background(payload)
            handler.send_json(status_code, response)
        except BaselineStudioError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/baselines/builder/start":
        try:
            payload = _body(handler)
            handler.send_json(202, _start_run(payload))
        except BaselineStudioError as exc:
            status = 409 if "already running" in str(exc).casefold() else 400
            handler.send_json(status, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/baselines/builder/stop":
        try:
            _body(handler)
            handler.send_json(202, _stop_run())
        except BaselineStudioError as exc:
            status = 409 if "no active" in str(exc).casefold() else 400
            handler.send_json(status, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    return False
