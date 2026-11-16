"""Semi-automatic multi-panel Baseline Creator.

Downloads active panels from 2026-01-01 through the current local time, prepares
each panel independently, fixes its 2-minute grid, fills only 1–2-point gaps,
validates the history, and builds a baseline from the last 120 days of actual
data. Folder names come from Core's explicit baseline.panel_map.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from history_collector.config import (
    DEFAULT_CONFIG as HISTORY_CONFIG_PATH,
    load_config as load_history_config,
    resolve_timezone,
)
from history_collector.query_loader import discover_panel_files
from history_collector.runner import main as run_history_collector
from history_collector.storage import file_sha256
from process_utils import is_process_alive

from src.baseline import BaselineBuilder
from src.panel_context import PanelContext
from src.prepare_historical import HistoricalDataPreparer
from src.utils import (
    CONFIG_DIR,
    DATA_BASELINE,
    DATA_HISTORICAL,
    DATA_RAW,
    DATA_REPORTS,
    ROOT_DIR,
    setup_logger,
)

logger = setup_logger("baseline_creator")

START_DATE = "2026-01-01"
START_DATETIME = "2026-01-01T00:00:00"
AUTO_BASELINE_WINDOW_DAYS = 120
MAX_FILL_MISSING_POINTS = 2
_PANEL_FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}$")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Required configuration was not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read JSON configuration {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Configuration must be a JSON object: {path}")
    return payload


def _relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT_DIR.resolve()))
    except (OSError, ValueError):
        return str(path)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    body = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    temporary.write_text(body, encoding="utf-8")
    temporary.replace(path)



def _load_creator_settings() -> dict[str, Any]:
    """Load strictly validated operator overrides; never silently ignore bad settings."""
    settings = {
        "start_date": START_DATE,
        "start_datetime": START_DATETIME,
        "baseline_window_days": AUTO_BASELINE_WINDOW_DAYS,
        "max_fill_missing_points": MAX_FILL_MISSING_POINTS,
    }
    path = CONFIG_DIR / "baseline_creator.json"
    if not path.is_file():
        return settings
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read baseline creator settings {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Baseline creator settings must be a JSON object: {path}")

    start_date = payload.get("start_date", settings["start_date"])
    if not isinstance(start_date, str) or not start_date.strip():
        raise RuntimeError("baseline_creator.start_date must be an ISO YYYY-MM-DD date.")
    try:
        parsed_date = datetime.strptime(start_date.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise RuntimeError("baseline_creator.start_date must use YYYY-MM-DD.") from exc
    if parsed_date.isoformat() != start_date.strip():
        raise RuntimeError("baseline_creator.start_date must use zero-padded YYYY-MM-DD.")

    start_datetime = payload.get(
        "start_datetime", f"{parsed_date.isoformat()}T00:00:00"
    )
    if not isinstance(start_datetime, str) or not start_datetime.strip():
        raise RuntimeError("baseline_creator.start_datetime must be a non-empty ISO datetime.")
    normalized_start = start_datetime.strip()
    if normalized_start.endswith(("Z", "z")):
        normalized_start = normalized_start[:-1] + "+00:00"
    try:
        datetime.fromisoformat(normalized_start)
    except ValueError as exc:
        raise RuntimeError(
            "baseline_creator.start_datetime must be a valid ISO-8601 datetime."
        ) from exc

    baseline_cfg = _read_json(CONFIG_DIR / "baseline.json")
    min_window = int((baseline_cfg.get("window") or {}).get("min_days") or 1)
    if isinstance(min_window, bool) or min_window < 1:
        raise RuntimeError("baseline.window.min_days must be a positive integer.")
    days = payload.get("baseline_window_days", settings["baseline_window_days"])
    if isinstance(days, bool) or not isinstance(days, int):
        raise RuntimeError("baseline_creator.baseline_window_days must be an integer.")
    if not min_window <= days <= 3650:
        raise RuntimeError(
            f"baseline_creator.baseline_window_days must be between {min_window} and 3650."
        )
    max_fill = payload.get(
        "max_fill_missing_points", settings["max_fill_missing_points"]
    )
    if isinstance(max_fill, bool) or not isinstance(max_fill, int):
        raise RuntimeError("baseline_creator.max_fill_missing_points must be an integer.")
    if not 0 <= max_fill <= 720:
        raise RuntimeError(
            "baseline_creator.max_fill_missing_points must be between 0 and 720."
        )

    settings.update({
        "start_date": parsed_date.isoformat(),
        "start_datetime": start_datetime.strip(),
        "baseline_window_days": days,
        "max_fill_missing_points": max_fill,
    })
    return settings


def _build_panel_specs(
    history_config: dict[str, Any],
    core_config: dict[str, Any],
) -> list[dict[str, str]]:
    """Join active collector queries to Core's explicit panel_map.

    Folder names are never inferred from query filenames. This preserves the
    special Shad/Rubika aliases and guarantees Core-compatible output paths.
    """
    source = history_config.get("source") or {}
    baseline_cfg = core_config.get("baseline") or {}
    panel_map = baseline_cfg.get("panel_map") or {}
    catalog_rows = source.get("series_catalog") or []
    selected_files = source.get("panel_files") or []

    # The Collector Registry is the single source of truth for enabled series.
    # Older configurations may not yet contain the redundant panel_map/catalog
    # projections; derive those mappings without maintaining a second registry.
    try:
        from collector.config_loader import load_collector_config
        registry_config = load_collector_config()
        registry_rows = registry_config.get("series") or []
        registry_poll = registry_config.get("poll") if isinstance(registry_config.get("poll"), dict) else {}
    except Exception as exc:
        raise RuntimeError(f"Cannot load Collector Registry for baseline mapping: {exc}") from exc
    enabled_registry = [
        row for row in registry_rows
        if isinstance(row, dict) and row.get("enabled") is True
    ]
    registry_by_series = {
        str(row.get("series_id") or "").strip(): row
        for row in enabled_registry
        if str(row.get("series_id") or "").strip()
    }
    if not catalog_rows:
        catalog_rows = [
            {
                "series_id": row.get("series_id"),
                "query_file": Path(str(row.get("query_file") or "")).name,
                "panel_title": row.get("panel_title") or row.get("series_id"),
            }
            for row in enabled_registry
        ]
    if not panel_map:
        panel_map = {
            str(row.get("series_id") or "").strip(): str(row.get("baseline_folder") or "").strip()
            for row in enabled_registry
            if row.get("series_id") and row.get("baseline_folder")
        }
    if not selected_files:
        selected_files = [
            Path(str(row.get("query_file") or "")).name
            for row in enabled_registry if row.get("query_file")
        ]

    if not isinstance(panel_map, dict) or not panel_map:
        raise RuntimeError("No baseline folder mappings found in core.json or Collector Registry.")
    if not isinstance(catalog_rows, list) or not isinstance(selected_files, list):
        raise RuntimeError("History Collector source.panel_files / series_catalog is invalid.")

    catalog: dict[str, dict[str, Any]] = {}
    for row in catalog_rows:
        if not isinstance(row, dict):
            continue
        query_file = str(row.get("query_file") or "").strip()
        if query_file:
            if query_file in catalog:
                raise RuntimeError(f"Duplicate series_catalog entry for {query_file}.")
            catalog[query_file] = row

    specs: list[dict[str, str]] = []
    seen_series: set[str] = set()
    seen_folders: set[str] = set()
    queries_dir = (ROOT_DIR / str(source.get("queries_dir", "config/queries"))).resolve()

    for query_file in selected_files:
        if query_file == "*":
            raise RuntimeError(
                "Automatic Baseline Creator requires an explicit panel_files list; "
                "wildcard collection could include panels that Core does not load."
            )
        if not isinstance(query_file, str) or not query_file:
            raise RuntimeError(f"Invalid query filename in panel_files: {query_file!r}")
        meta = catalog.get(query_file)
        if not meta:
            raise RuntimeError(f"No series_catalog metadata exists for active query {query_file}.")
        series_id = str(meta.get("series_id") or "").strip()
        folder = str(panel_map.get(series_id) or "").strip()
        if not series_id:
            raise RuntimeError(f"series_id is missing from series_catalog for {query_file}.")
        if not folder:
            raise RuntimeError(
                f"Core baseline.panel_map has no folder mapping for active series {series_id}."
            )
        if not _PANEL_FOLDER_RE.fullmatch(folder):
            raise RuntimeError(f"Unsafe Core panel folder name for {series_id}: {folder!r}")
        if series_id in seen_series:
            raise RuntimeError(f"Duplicate active Core series_id: {series_id}.")
        if folder.casefold() in seen_folders:
            raise RuntimeError(f"Core panel folder is mapped more than once: {folder}.")
        # Missing query files are deliberately passed to History Collector.
        # Its per-panel manifest records them as failures while the remaining
        # valid panels continue through collection and Baseline publication.

        seen_series.add(series_id)
        seen_folders.add(folder.casefold())
        registry_row = registry_by_series.get(series_id) or {}
        schedule = registry_row.get("schedule") if isinstance(registry_row.get("schedule"), dict) else {}
        source_interval = (
            schedule.get("source_interval_seconds")
            or registry_row.get("source_interval_seconds")
            or registry_row.get("interval_seconds")
            or registry_poll.get("interval_seconds")
            or 120
        )
        specs.append({
            "query_file": query_file,
            "series_id": series_id,
            "panel_folder": folder,
            "panel_title": str(meta.get("panel_title") or series_id),
            "source_interval_seconds": str(source_interval),
            "query_identity": str(registry_row.get("source_query_key") or query_file),
            "dashboard_uid": str(registry_row.get("dashboard_uid") or ""),
            "dashboard_url": str(registry_row.get("dashboard_url") or ""),
            "panel_id": str(registry_row.get("panel_id") or ""),
            "itemid": str(registry_row.get("itemid") or ""),
            "datasource_uid": str(registry_row.get("datasource_uid") or ""),
            "datasource_type": str(registry_row.get("datasource_type") or ""),
            "source_dataset": str(registry_row.get("source_dataset") or ""),
            "source_table": str(registry_row.get("source_table") or ""),
        })

    if not specs:
        raise RuntimeError("No active panels were configured for automatic baseline creation.")
    return specs


def _make_panel_context(spec: dict[str, str]) -> PanelContext:
    folder = spec["panel_folder"]
    return PanelContext(
        panel_key=folder,
        series_id=spec["series_id"],
        raw_dir=DATA_RAW / folder,
        historical_dir=DATA_HISTORICAL / folder,
        baseline_dir=DATA_BASELINE / folder,
        reports_dir=DATA_REPORTS / folder,
    )


def _save_run_report(
    report: dict[str, Any],
    versioned_path: Path,
    latest_path: Path,
) -> None:
    report["updated_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write_json_atomic(versioned_path, report)
    _write_json_atomic(latest_path, report)


@contextmanager
def _exclusive_creator_lock():
    """Prevent overlapping Baseline builds, including stale/recycled PID locks."""
    lock_path = ROOT_DIR / "data" / "runtime" / "baseline_creator.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    hostname = socket.gethostname()
    payload = {
        "pid": os.getpid(),
        "hostname": hostname,
        "token": token,
        "started_at_utc": started_at,
    }

    def _read_lock() -> tuple[dict[str, Any], str]:
        try:
            raw = lock_path.read_text(encoding="utf-8")
            value = json.loads(raw)
            return (value if isinstance(value, dict) else {}), raw
        except (OSError, json.JSONDecodeError):
            return {}, ""

    try:
        descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        existing, observed_raw = _read_lock()
        existing_host = str(existing.get("hostname") or "").strip()
        if existing_host and existing_host != hostname:
            raise RuntimeError(
                "A Baseline Creator lock belongs to another host; refusing to remove it. "
                f"Lock: {lock_path}; host: {existing_host}."
            ) from exc

        existing_pid = existing.get("pid")
        owner_alive = is_process_alive(
            existing_pid,
            expected_started_at=existing.get("started_at_utc"),
        ) if existing_pid is not None else False
        try:
            lock_age = max(0.0, time.time() - lock_path.stat().st_mtime)
        except FileNotFoundError:
            lock_age = 0.0

        if owner_alive:
            raise RuntimeError(
                "Another Baseline Creator run is active. "
                f"Lock: {lock_path}; PID: {existing_pid}."
            ) from exc
        if lock_age < 15:
            raise RuntimeError(
                "A Baseline Creator lock is incomplete or too recent to recover safely. "
                f"Lock: {lock_path}; age={lock_age:.1f}s. Retry after startup recovery."
            ) from exc

        # Re-read before removal: another process may already have replaced the
        # stale lock with a new owner's token.
        _current, current_raw = _read_lock()
        if current_raw != observed_raw:
            raise RuntimeError(
                "Baseline Creator lock changed during stale-lock recovery; retry the run."
            ) from exc
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass
        try:
            descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc2:
            raise RuntimeError(
                "Another Baseline Creator run started while recovering a stale lock. "
                f"Lock: {lock_path}"
            ) from exc2

    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        os.write(descriptor, body)
        os.fsync(descriptor)
    except Exception:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        os.close(descriptor)

    try:
        yield
    finally:
        current, _raw = _read_lock()
        if current.get("token") == token:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "Automatic Baseline Creator lock could not be safely removed: %s",
                    lock_path,
                )


def _resolve_collected_panel_artifact(
    spec: dict[str, str],
    record: dict[str, Any] | None,
    raw_root: Path,
) -> tuple[Path, Path, dict[str, Any]]:
    """Resolve only a successful, hash-verified artifact from this Collector run."""
    if not isinstance(record, dict) or record.get("status") != "downloaded":
        status = record.get("status") if isinstance(record, dict) else "missing"
        detail = record.get("error") if isinstance(record, dict) else None
        raise RuntimeError(
            f"Raw Collector did not complete {spec['query_file']} "
            f"(status={status}{'; ' + str(detail) if detail else ''})."
        )

    allowed_root = (raw_root / spec["panel_folder"]).resolve()

    def _inside_panel(value: Any, label: str) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise RuntimeError(f"Collector manifest has no {label} path for {spec['query_file']}.")
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = (ROOT_DIR / candidate).resolve()
        else:
            candidate = candidate.resolve()
        try:
            candidate.relative_to(allowed_root)
        except ValueError as exc:
            raise RuntimeError(
                f"Collector {label} path escapes the target panel folder: {candidate}"
            ) from exc
        return candidate

    csv_path = _inside_panel(record.get("csv"), "CSV")
    metadata_path = _inside_panel(record.get("metadata_file"), "metadata")
    if not csv_path.is_file() or csv_path.stat().st_size <= 0:
        raise RuntimeError(f"Collector CSV is missing or empty: {csv_path}")
    expected_sidecar = csv_path.with_name(csv_path.stem + ".metadata.json")
    if metadata_path != expected_sidecar or not metadata_path.is_file():
        raise RuntimeError(
            f"Collector metadata sidecar is missing or does not match its CSV: {metadata_path}"
        )
    metadata = _read_json(metadata_path)
    panel_context = metadata.get("panel_context") if isinstance(metadata, dict) else None
    metadata_range = metadata.get("range") if isinstance(metadata, dict) else None
    actual_hash = file_sha256(csv_path)
    expected_panel_hash = str(record.get("panel_file_sha256") or "")
    expected_content_hash = str(record.get("content_sha256") or "")
    row_count = metadata.get("row_count") if isinstance(metadata, dict) else None

    checks = {
        "panel_file": metadata.get("panel_file") == spec["query_file"],
        "panel_definition_hash": bool(expected_panel_hash)
            and metadata.get("panel_sha256") == expected_panel_hash,
        "series_id": isinstance(panel_context, dict)
            and str(panel_context.get("series_id") or "").strip() == spec["series_id"],
        "source interval": isinstance(panel_context, dict)
            and int(panel_context.get("source_interval_seconds") or spec.get("source_interval_seconds") or 120)
            == int(spec.get("source_interval_seconds") or 120),
        "CSV content hash": bool(expected_content_hash)
            and expected_content_hash == actual_hash
            and metadata.get("content_sha256") == actual_hash,
        "row count": isinstance(row_count, int)
            and not isinstance(row_count, bool)
            and row_count > 0
            and row_count == record.get("rows"),
        "request provenance": isinstance(metadata.get("request_sql_sha256"), list)
            and bool(metadata.get("request_sql_sha256")),
        "current extractor schema": metadata.get("extractor_schema_version") == 2,
        # One Registry series must map to one Grafana query ref and one output
        # series. Flattening multiple refs/labels would mix unrelated metrics.
        "single query ref": isinstance(panel_context, dict)
            and int(panel_context.get("query_count") or 1) == 1,
        "single output series": isinstance(metadata.get("series_names"), list)
            and len({str(value).strip() for value in metadata.get("series_names") if str(value).strip()}) == 1,
        "time range": isinstance(metadata_range, dict)
            and bool(metadata_range.get("start_local"))
            and bool(metadata_range.get("end_local"))
            and bool(metadata_range.get("timezone")),
        "immutable artifact": metadata.get("immutable") is True,
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise RuntimeError(
            f"Collector artifact validation failed for {spec['query_file']}: "
            + ", ".join(failed)
        )
    return csv_path, metadata_path, metadata




def _atomic_copy_file(source: Path, destination: Path) -> str:
    """Copy one immutable artifact atomically and return its SHA-256."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copy2(source, temporary)
        with temporary.open("rb+") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return file_sha256(destination)


def _publish_historical_version(
    *,
    context: PanelContext,
    run_id: str,
    spec: dict[str, str],
    historical_path: Path,
    raw_csv: Path,
    raw_metadata_path: Path,
    raw_metadata: dict[str, Any],
    collection_manifest: dict[str, Any],
    collection_manifest_path: Path,
    validation: dict[str, Any],
    preparer: HistoricalDataPreparer,
    settings: dict[str, Any],
    query_hash: str,
    query_file_path: Path,
    historical_csv_path: Path | None = None,
    activate_history: bool = True,
) -> dict[str, Any]:
    """Publish an immutable, checksummed prepared-history snapshot per panel/run."""
    history_root = context.historical_dir
    versions_root = history_root / "versions"
    versions_root.mkdir(parents=True, exist_ok=True)
    final_dir = versions_root / run_id
    if final_dir.exists():
        raise FileExistsError(f"Historical version already exists: {final_dir}")
    temporary_dir = Path(tempfile.mkdtemp(prefix=f".history_{run_id}_", dir=str(versions_root)))
    try:
        parquet_source = historical_path
        csv_source = Path(historical_csv_path) if historical_csv_path is not None else context.historical_csv()
        if not parquet_source.is_file() or parquet_source.stat().st_size <= 0:
            raise FileNotFoundError(f"Prepared historical Parquet is missing: {parquet_source}")
        parquet_target = temporary_dir / "historical.parquet"
        parquet_hash = _atomic_copy_file(parquet_source, parquet_target)
        query_snapshot = temporary_dir / "query_definition.json"
        query_snapshot_hash = _atomic_copy_file(query_file_path, query_snapshot)
        if query_snapshot_hash != query_hash:
            raise RuntimeError("Query definition changed while the historical version snapshot was being published.")
        csv_hash = None
        if csv_source.is_file() and csv_source.stat().st_size > 0:
            csv_target = temporary_dir / "historical.csv"
            csv_hash = _atomic_copy_file(csv_source, csv_target)
        raw_hash = file_sha256(raw_csv)
        metadata_hash = file_sha256(raw_metadata_path)
        history_manifest_hash = file_sha256(collection_manifest_path)
        query_context = raw_metadata.get("panel_context") if isinstance(raw_metadata.get("panel_context"), dict) else {}
        manifest = {
            "schema_version": 2,
            "history_version_id": run_id,
            "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "series_id": spec["series_id"],
            "panel_folder": spec["panel_folder"],
            "panel_title": spec["panel_title"],
            "source_interval_seconds": int(spec.get("source_interval_seconds") or raw_metadata.get("panel_context", {}).get("source_interval_seconds") or 120),
            "query_identity": spec.get("query_identity") or spec["query_file"],
            "query_definition": {
                "file": spec["query_file"],
                "sha256": query_hash,
                "snapshot": "query_definition.json",
                "snapshot_sha256": query_snapshot_hash,
                "request_sql_sha256": list(raw_metadata.get("request_sql_sha256") or []),
                "panel_definition_sha256": str(raw_metadata.get("panel_sha256") or ""),
            },
            "source_context": {
                "dashboard_uid": spec.get("dashboard_uid") or query_context.get("dashboard_uid"),
                "dashboard_url": spec.get("dashboard_url") or "",
                "panel_id": spec.get("panel_id") or query_context.get("panel_id"),
                "itemid": spec.get("itemid") or "",
                "datasource_uid": spec.get("datasource_uid") or "",
                "datasource_type": spec.get("datasource_type") or "",
                "source_dataset": spec.get("source_dataset") or "",
                "source_table": spec.get("source_table") or "",
            },
            "collection": {
                "run_id": collection_manifest.get("run_id"),
                "status": collection_manifest.get("status"),
                "manifest_path": _relative(collection_manifest_path),
                "manifest_sha256": history_manifest_hash,
                "requested_range": collection_manifest.get("requested_range"),
                "raw_csv": _relative(raw_csv),
                "raw_csv_sha256": raw_hash,
                "raw_metadata": _relative(raw_metadata_path),
                "raw_metadata_sha256": metadata_hash,
                "raw_rows": int(raw_metadata.get("row_count") or 0),
                "extractor_schema_version": int(raw_metadata.get("extractor_schema_version") or 0),
                "output_series_names": list(raw_metadata.get("series_names") or []),
                "grafana_query_ref_ids": list(query_context.get("query_ref_ids") or []),
            },
            "prepared_artifacts": {
                "parquet": "historical.parquet",
                "parquet_sha256": parquet_hash,
                "csv": "historical.csv" if csv_hash else None,
                "csv_sha256": csv_hash,
                "rows": int(len(preparer.df)) if preparer.df is not None else 0,
                "timestamp_min_ms": int(preparer.df["timestamp_ms"].min()) if preparer.df is not None and len(preparer.df) else None,
                "timestamp_max_ms": int(preparer.df["timestamp_ms"].max()) if preparer.df is not None and len(preparer.df) else None,
                "raw_timestamps_modified": False,
            },
            "quality": {
                "validation_status": validation.get("status"),
                "validation": validation,
                "duplicate_rows_collapsed": int(getattr(preparer, "duplicate_collapsed", 0)),
                "conflict_rows": len(getattr(preparer, "conflicts", []) or []),
                "gap_fill_method": "linear",
                "max_fill_missing_points": int(settings["max_fill_missing_points"]),
                "interpolated_excluded_from_baseline": True,
                "timezone": str(raw_metadata.get("range", {}).get("timezone") or "Asia/Tehran"),
                "source_interval_seconds": int(spec.get("source_interval_seconds") or 120),
            },
            "configuration_sha256": {
                "collector_registry": file_sha256(CONFIG_DIR / "collector.json"),
                "core": file_sha256(CONFIG_DIR / "core.json"),
                "baseline": file_sha256(CONFIG_DIR / "baseline.json"),
                "baseline_creator": file_sha256(CONFIG_DIR / "baseline_creator.json"),
            },
        }
        _write_json_atomic(temporary_dir / "manifest.json", manifest)
        os.replace(temporary_dir, final_dir)
        temporary_dir = None
        if activate_history:
            pointer_path = history_root / "active.json"
            previous_id = None
            try:
                previous = json.loads(pointer_path.read_text(encoding="utf-8"))
                previous_id = previous.get("history_version_id") if isinstance(previous, dict) else None
            except (OSError, json.JSONDecodeError):
                pass
            _write_json_atomic(pointer_path, {
                "history_version_id": run_id,
                "previous_history_version_id": previous_id,
                "series_id": spec["series_id"],
                "activated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            })
        return {
            "history_version_id": run_id,
            "history_version_dir": _relative(final_dir),
            "history_manifest": _relative(final_dir / "manifest.json"),
            "history_manifest_sha256": file_sha256(final_dir / "manifest.json"),
            "historical_parquet": _relative(final_dir / "historical.parquet"),
            "historical_parquet_sha256": parquet_hash,
            "historical_csv": _relative(final_dir / "historical.csv") if csv_hash else None,
            "historical_csv_sha256": csv_hash,
            "raw_csv": _relative(raw_csv),
            "raw_csv_sha256": raw_hash,
            "raw_metadata": _relative(raw_metadata_path),
            "raw_metadata_sha256": metadata_hash,
            "query_hash": query_hash,
            "query_definition_snapshot": _relative(final_dir / "query_definition.json"),
            "query_definition_snapshot_sha256": query_snapshot_hash,
            "query_identity": spec.get("query_identity") or spec["query_file"],
            "source_interval_seconds": int(spec.get("source_interval_seconds") or 120),
        }
    finally:
        if temporary_dir is not None and temporary_dir.exists():
            shutil.rmtree(temporary_dir, ignore_errors=True)

def _run_automatic_baseline_creator_locked(
    *,
    selected_folders: list[str] | None = None,
    baseline_window_days: int | None = None,
    history_progress_path: Path | None = None,
    history_manifest_path: Path | None = None,
    stop_file: Path | None = None,
    progress_callback: Callable[[dict[str, Any], str, str | None], None] | None = None,
) -> dict[str, Any]:
    """Download, prepare, validate and publish baselines for selected Core folders."""
    started_utc = datetime.now(timezone.utc)
    run_id = started_utc.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
    report_dir = DATA_REPORTS / "baseline_creator"
    versioned_report = report_dir / f"run_{run_id}.json"
    latest_report = report_dir / "latest.json"

    history_raw = _read_json(HISTORY_CONFIG_PATH)
    core_raw = _read_json(CONFIG_DIR / "core.json")
    settings = _load_creator_settings()
    all_specs = _build_panel_specs(history_raw, core_raw)
    available_by_folder = {item["panel_folder"]: item for item in all_specs}
    if selected_folders is None:
        specs = all_specs
        scope = "all_enabled_registry_panels"
    else:
        normalized_folders = list(dict.fromkeys(str(item).strip() for item in selected_folders))
        invalid = [
            folder for folder in normalized_folders
            if not _PANEL_FOLDER_RE.fullmatch(folder) or folder not in available_by_folder
        ]
        if invalid:
            raise RuntimeError(
                "Unknown or unsafe baseline target folder(s): " + ", ".join(invalid)
            )
        specs = [available_by_folder[folder] for folder in normalized_folders]
        scope = "selected_registry_folders"
    if not specs:
        raise RuntimeError("No Baseline target folders were selected.")

    if baseline_window_days is not None:
        try:
            selected_window = int(baseline_window_days)
        except (TypeError, ValueError) as exc:
            raise ValueError("baseline_window_days must be an integer.") from exc
        baseline_config = _read_json(CONFIG_DIR / "baseline.json")
        minimum_window = int((baseline_config.get("window") or {}).get("min_days") or 7)
        if not minimum_window <= selected_window <= 3650:
            raise ValueError(
                f"Baseline window must be between {minimum_window} and 3650 days."
            )
        settings["baseline_window_days"] = selected_window

    timezone_name = str(history_raw.get("timezone") or "Asia/Tehran")
    local_timezone = resolve_timezone(timezone_name)
    start_text = str(settings["start_datetime"]).strip()
    normalized_start = start_text[:-1] + "+00:00" if start_text.endswith(("Z", "z")) else start_text
    parsed_start = datetime.fromisoformat(normalized_start)
    parsed_start_local = (
        parsed_start.replace(tzinfo=local_timezone)
        if parsed_start.tzinfo is None
        else parsed_start.astimezone(local_timezone)
    )
    if parsed_start_local.date().isoformat() != settings["start_date"]:
        raise RuntimeError(
            "baseline_creator.start_date must match the local calendar date of start_datetime."
        )
    now_local = datetime.now(local_timezone)
    if parsed_start_local > now_local:
        raise RuntimeError("Baseline Creator start_datetime cannot be in the future.")
    requested_end = now_local.isoformat(timespec="seconds")

    # Use an ephemeral config so a manual Historical Collector configuration is
    # never overwritten by an automatic run.
    automatic_config = json.loads(json.dumps(history_raw))
    automatic_config.setdefault("range", {})
    automatic_config["range"].update({
        "start": settings["start_datetime"],
        "end": requested_end,
        "end_inclusive": True,
    })
    automatic_config.setdefault("source", {})
    automatic_config["source"]["panel_files"] = [item["query_file"] for item in specs]
    # Automatic and standalone History Collector runs share the same immutable
    # data/raw/YYYY-MM-DD/<run_id>/ layout so Baseline discovery and consumption
    # use one manifest/path contract.
    started_local = started_utc.astimezone(local_timezone)
    if history_manifest_path is not None:
        effective_history_manifest_path = Path(history_manifest_path).expanduser().resolve()
        raw_history_run_dir = effective_history_manifest_path.parent
    else:
        history_run_id = f"{run_id}_history"
        raw_history_run_dir = (
            DATA_RAW / started_local.strftime("%Y-%m-%d") / history_run_id
        ).resolve()
        effective_history_manifest_path = raw_history_run_dir / "collection_manifest.json"

    automatic_config.setdefault("output", {})
    automatic_config["output"]["directory"] = str(raw_history_run_dir)
    automatic_config["output"]["overwrite_existing"] = False
    automatic_config["output"]["panel_subdirectories"] = {
        item["query_file"]: item["panel_folder"] for item in specs
    }
    automatic_config.setdefault("runtime", {})
    automatic_config["runtime"]["continue_on_panel_error"] = True

    report: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "status": "RUNNING",
        "started_at_utc": started_utc.isoformat(timespec="seconds"),
        "timezone": timezone_name,
        "download_range": {
            "start": settings["start_datetime"],
            "requested_end": requested_end,
            "end_semantics": "inclusive; actual coverage ends at the latest timestamp returned by Grafana",
        },
        "baseline_window": {
            "days": settings["baseline_window_days"],
            "semantics": (
                f"last {settings['baseline_window_days']} x 24 hours ending at each "
                "panel's latest valid historical timestamp"
            ),
        },
        "creator_settings": settings,
        "gap_fill": {
            "max_missing_points": settings["max_fill_missing_points"],
            "method": "linear",
            "interpolated_excluded_from_baseline": True,
        },
        "scope": scope,
        "selected_folders": [item["panel_folder"] for item in specs],
        "available_registry_panels": len(all_specs),
        "expected_panels": len(specs),
        "collector_exit_code": None,
        "current_stage": "starting",
        "current_panel": None,
        "completed_panels": 0,
        "failed_panels": 0,
        "panels": [],
    }
    _save_run_report(report, versioned_report, latest_report)
    if progress_callback:
        progress_callback(report, "starting", None)

    temp_config_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".json",
            prefix="baseline_creator_",
            delete=False,
        ) as handle:
            json.dump(automatic_config, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            temp_config_path = Path(handle.name)

        collector_cfg = load_history_config(temp_config_path)
        discovered = {
            panel.name: panel for panel in discover_panel_files(collector_cfg)
        }
        missing_query_files = [
            spec["query_file"] for spec in specs
            if spec["query_file"] not in discovered
        ]
        if missing_query_files:
            # Do not abort the whole Baseline run before History Collector gets a
            # chance to record missing selectors and download every available panel.
            # The collector's manifest is the authoritative per-query result.
            logger.warning(
                "Baseline collection has %d missing query file(s); continuing with "
                "the remaining panels: %s",
                len(missing_query_files),
                ", ".join(missing_query_files),
            )
            print(
                "WARNING: missing query file(s) will be reported individually; "
                "continuing with all available queries: "
                + ", ".join(missing_query_files),
                file=sys.stderr,
            )

        print("=" * 78)
        print("AUTOMATIC BASELINE CREATOR")
        print("=" * 78)
        print(f"Panels             : {len(specs)}")
        print(f"Raw history start  : {settings['start_datetime']} ({timezone_name})")
        print(f"Requested end      : {requested_end}")
        print(f"Baseline window    : last {settings['baseline_window_days']} days per panel")
        print(f"Max fill gap       : {settings['max_fill_missing_points']} point(s)")
        print("Interpolated pts   : excluded from baseline stats")
        print(f"Raw run directory  : {raw_history_run_dir}")
        print("=" * 78)
        print(f"[1/4] Downloading {len(specs)} selected panel(s) from Grafana...")
        report["current_stage"] = "collecting"
        if progress_callback:
            progress_callback(report, "collecting", None)
        collector_args = [
            "--config", str(temp_config_path),
            "--yes",
            "--use-configured-range",
            "--run-id", effective_history_manifest_path.parent.name,
            "--output-dir", str(raw_history_run_dir),
            "--manifest-path", str(effective_history_manifest_path),
        ]
        if history_progress_path is not None:
            collector_args.extend(["--progress-file", str(history_progress_path)])
        if stop_file is not None:
            collector_args.extend(["--stop-file", str(stop_file)])
        collector_exit_code = int(run_history_collector(collector_args))
        report["collector_exit_code"] = collector_exit_code
        report["history_collection_manifest"] = _relative(effective_history_manifest_path)
        collection_manifest = _read_json(effective_history_manifest_path)
        if collection_manifest is None:
            raise RuntimeError(
                "Raw Collector did not produce a readable collection_manifest.json; "
                "Baseline publication is blocked."
            )
        expected_history_run_id = effective_history_manifest_path.parent.name
        if collection_manifest.get("run_id") != expected_history_run_id:
            raise RuntimeError(
                "Raw Collector manifest run_id does not match this Baseline Creator history run; "
                "refusing to consume potentially stale results."
            )
        if collector_exit_code not in {0, 1, 130}:
            raise RuntimeError(
                f"Raw Collector failed with exit code {collector_exit_code}; "
                "no Baseline will be published from leftover files."
            )
        collection_records: dict[str, dict[str, Any]] = {}
        for item in collection_manifest.get("panels") or []:
            if not isinstance(item, dict):
                continue
            panel_file = str(item.get("panel_file") or "")
            if panel_file in collection_records:
                raise RuntimeError(
                    f"Raw Collector manifest contains duplicate panel entry: {panel_file}"
                )
            collection_records[panel_file] = item
        report["history_collection_status"] = collection_manifest.get("status")
        report["history_collection_summary"] = collection_manifest.get("summary") or {}
        # Exit 130 means the operator stopped Grafana collection. Only artifacts
        # explicitly marked downloaded in this exact run may continue to Baseline.
        collection_stopped = collector_exit_code == 130

        print()
        print("[2/4] Preparing, fixing the time grid, and applying bounded gap fill...")
        report["current_stage"] = "preparing_and_building"
        if progress_callback:
            progress_callback(report, "preparing_and_building", None)
        for index, spec in enumerate(specs, start=1):
            query_file = spec["query_file"]
            collection_record = collection_records.get(query_file)
            csv_path: Path | None = None
            metadata_path: Path | None = None
            collection_metadata: dict[str, Any] = {}
            artifact_error: str | None = None
            try:
                csv_path, metadata_path, collection_metadata = _resolve_collected_panel_artifact(
                    spec, collection_record, raw_history_run_dir
                )
            except Exception as exc:
                artifact_error = f"{type(exc).__name__}: {exc}"
            stop_requested = bool(stop_file is not None and stop_file.is_file())
            csv_available = csv_path is not None
            should_skip = (
                (stop_requested and not collection_stopped)
                or (collection_stopped and not csv_available)
            )
            if should_skip:
                stopped_result = {
                    "series_id": spec["series_id"],
                    "panel_title": spec["panel_title"],
                    "panel_folder": spec["panel_folder"],
                    "query_file": query_file,
                    "status": "NOT_STARTED",
                    "stage": "stop_requested",
                    "error": (
                        "Not processed after a stop request during Baseline building."
                        if stop_requested and not collection_stopped
                        else "Not processed because its Grafana collection did not complete."
                    ),
                }
                report["panels"].append(stopped_result)
                report["failed_panels"] = sum(
                    item["status"] != "COMPLETED" for item in report["panels"]
                )
                _save_run_report(report, versioned_report, latest_report)
                if progress_callback:
                    progress_callback(report, "stopped", spec["series_id"])
                continue
            report["current_panel"] = spec["series_id"]
            if progress_callback:
                progress_callback(report, "preparing_and_building", spec["series_id"])
            panel_result: dict[str, Any] = {
                "series_id": spec["series_id"],
                "panel_title": spec["panel_title"],
                "panel_folder": spec["panel_folder"],
                "query_file": query_file,
                "raw_csv": _relative(csv_path) if csv_path is not None else None,
                "metadata_file": _relative(metadata_path) if metadata_path is not None else None,
                "status": "FAILED",
            }

            try:
                if csv_path is None or metadata_path is None:
                    panel_result["stage"] = "collection"
                    raise RuntimeError(
                        artifact_error or "Raw Collector did not return a verified CSV artifact."
                    )
                metadata = collection_metadata
                panel_result["downloaded_rows"] = int(metadata.get("row_count") or 0)

                context = _make_panel_context(spec)
                context.ensure_output_dirs()
                preparer = HistoricalDataPreparer(panel=context)

                # Option 1 — all collected data from Jan 1 through this panel's
                # own latest timestamp, without asking for dates.
                historical_path = preparer.run_full_pipeline(
                    input_files=[csv_path],
                    start_date=str(settings["start_date"]),
                    end_date=None,
                    interactive_range=False,
                )
                panel_result["prepared_rows"] = int(len(preparer.df))
                panel_result["actual_data_start_timestamp_ms"] = int(
                    preparer.df["timestamp_ms"].min()
                )
                panel_result["actual_data_end_timestamp_ms"] = int(
                    preparer.df["timestamp_ms"].max()
                )
                panel_result["actual_data_start_date"] = str(preparer.df["date"].min())
                panel_result["actual_data_end_date"] = str(preparer.df["date"].max())
                panel_result["historical_file"] = _relative(historical_path)

                # Option 3 — fix each panel's own dominant 2-minute grid.
                preparer.fix_time_anomalies()
                # Option 4 — only 1 or 2 missing points are eligible for fill.
                preparer.fill_gaps(
                    method="linear",
                    max_missing_points=int(settings["max_fill_missing_points"]),
                )

                # Validation is a guard before writing/replacing the baseline.
                # Large gaps are informational and remain intentionally untouched.
                validation = preparer.validate_for_baseline()
                panel_result["validation_status"] = validation.get("status")
                panel_result["remaining_gaps"] = len(validation.get("remaining_gaps") or [])
                if validation.get("status") == "NOT_READY":
                    raise RuntimeError(
                        "Historical validation returned NOT_READY; baseline was not replaced."
                    )

                query_path = (ROOT_DIR / str((history_raw.get("source") or {}).get("queries_dir", "config/queries")) / query_file).resolve()
                query_hash = file_sha256(query_path)
                collected_query_hash = str(collection_metadata.get("panel_sha256") or "")
                if not collected_query_hash or collected_query_hash != query_hash:
                    raise RuntimeError(
                        "Query definition changed between History collection and Baseline preparation; "
                        f"refusing to attach mismatched provenance for {query_file}."
                    )
                history_version = _publish_historical_version(
                    context=context,
                    run_id=run_id,
                    spec=spec,
                    historical_path=historical_path,
                    raw_csv=csv_path,
                    raw_metadata_path=metadata_path,
                    raw_metadata=collection_metadata,
                    collection_manifest=collection_manifest,
                    collection_manifest_path=effective_history_manifest_path,
                    validation=validation,
                    preparer=preparer,
                    settings=settings,
                    query_hash=query_hash,
                    query_file_path=query_path,
                )
                panel_result["history_version"] = history_version
                print(
                    f"  [{index}/{len(specs)}] Building {settings['baseline_window_days']}-day baseline: "
                    f"{spec['series_id']}"
                )
                window_days = int(settings["baseline_window_days"])
                # B2.2: fixed min_samples from config — never lowered automatically.
                from src.config import MIN_SAMPLES_READY
                configured_min = int(MIN_SAMPLES_READY)

                builder = BaselineBuilder(
                    panel=context,
                    window_days=window_days,
                    min_samples=configured_min,
                )
                # Preflight: empty / all-INSUFFICIENT must not replace a good file.
                # load_historical excludes point_source=interpolated by default.
                builder.load_historical()
                builder.apply_window()
                baseline_frame = builder.compute_baseline()
                builder.meta["source_provenance"] = {
                    **history_version,
                    "query_definition": {
                        "file": query_file,
                        "sha256": query_hash,
                        "snapshot": history_version["query_definition_snapshot"],
                        "snapshot_sha256": history_version["query_definition_snapshot_sha256"],
                        "request_sql_sha256": list(collection_metadata.get("request_sql_sha256") or []),
                        "panel_definition_sha256": str(collection_metadata.get("panel_sha256") or ""),
                    },
                    "source_context": {
                        "dashboard_uid": spec.get("dashboard_uid") or "",
                        "dashboard_url": spec.get("dashboard_url") or "",
                        "panel_id": spec.get("panel_id") or "",
                        "itemid": spec.get("itemid") or "",
                        "datasource_uid": spec.get("datasource_uid") or "",
                        "datasource_type": spec.get("datasource_type") or "",
                        "source_dataset": spec.get("source_dataset") or "",
                        "source_table": spec.get("source_table") or "",
                    },
                    "baseline_window_days": window_days,
                    "baseline_timezone": timezone_name,
                }
                panel_result["rows_excluded_interpolated"] = int(
                    builder.meta.get("rows_excluded_interpolated") or 0
                )
                panel_result["rows_excluded_invalid_timestamp"] = int(
                    builder.meta.get("rows_excluded_invalid_timestamp") or 0
                )
                panel_result["rows_collapsed_same_baseline_slot"] = int(
                    builder.meta.get("rows_collapsed_same_baseline_slot") or 0
                )
                panel_result["point_source_counts"] = builder.meta.get(
                    "point_source_counts_raw"
                )
                panel_result["min_samples_configured"] = configured_min
                panel_result["min_samples_used"] = configured_min

                if baseline_frame.empty:
                    raise RuntimeError(
                        f"The {window_days}-day window produced an empty baseline; "
                        "existing baseline was preserved."
                    )

                ready = int(builder.meta.get("ready_slots") or 0)
                panel_result["min_samples_ready"] = configured_min
                if ready <= 0:
                    raise RuntimeError(
                        f"Not enough history for READY slots "
                        f"(window={window_days}d, min_samples="
                        f"{panel_result.get('min_samples_used', configured_min)}). "
                        "Need more weeks of the same weekday+slot; existing baseline preserved."
                    )
                baseline_path = builder.save()
                builder.print_report()
                panel_result["baseline_file"] = _relative(baseline_path)
                panel_result["baseline_rows"] = int(builder.meta.get("total_slots") or 0)
                panel_result["baseline_ready_slots"] = int(builder.meta.get("ready_slots") or 0)
                panel_result["baseline_insufficient_slots"] = int(
                    builder.meta.get("insufficient_slots") or 0
                )
                panel_result["baseline_observed_slots"] = int(builder.meta.get("observed_slots") or 0)
                panel_result["baseline_missing_slots"] = int(builder.meta.get("missing_slots") or 0)
                panel_result["baseline_slot_coverage_ratio"] = float(builder.meta.get("slot_coverage_ratio") or 0.0)
                panel_result["baseline_ready_coverage_ratio"] = float(builder.meta.get("ready_coverage_ratio") or 0.0)
                panel_result["baseline_observed_ready_ratio"] = float(builder.meta.get("observed_ready_ratio") or 0.0)
                panel_result["baseline_source_interval_seconds"] = int(builder.meta.get("source_interval_seconds") or 120)
                panel_result["baseline_expected_slots_per_day"] = int(builder.meta.get("expected_slots_per_day") or 720)
                panel_result["baseline_weekday_coverage"] = builder.meta.get("weekday_coverage") or {}
                panel_result["baseline_window_start"] = builder.meta.get("window_start")
                panel_result["baseline_window_end"] = builder.meta.get("window_end")
                panel_result["baseline_window_days"] = builder.meta.get("window_days")
                panel_result["baseline_window_coverage_days"] = builder.meta.get("window_coverage_days")
                panel_result["baseline_window_coverage_ratio"] = builder.meta.get("window_coverage_ratio")
                panel_result["baseline_window_minimum_coverage_ratio"] = builder.meta.get("window_minimum_coverage_ratio")
                panel_result["baseline_version"] = builder.meta.get("baseline_version")
                panel_result["status"] = "COMPLETED"
                report["completed_panels"] += 1
                print(f"  [{index}/{len(specs)}] COMPLETED: {spec['series_id']}")
            except Exception as exc:
                panel_result["stage"] = panel_result.get("stage") or "prepare_or_baseline"
                panel_result["error"] = f"{type(exc).__name__}: {exc}"
                msg = str(exc)
                if "Not enough history for READY" in msg or "no READY" in msg:
                    logger.warning(
                        "Baseline skipped (short history) series=%s: %s",
                        spec["series_id"], msg,
                    )
                else:
                    logger.exception(
                        "Automatic baseline failed for series=%s folder=%s",
                        spec["series_id"], spec["panel_folder"],
                    )
                print(f"  [{index}/{len(specs)}] FAILED: {spec['series_id']} — {exc}")

            report["panels"].append(panel_result)
            report["failed_panels"] = sum(
                item["status"] != "COMPLETED" for item in report["panels"]
            )
            _save_run_report(report, versioned_report, latest_report)
            if progress_callback:
                progress_callback(report, "preparing_and_building", spec["series_id"])

        print()
        print("[3/4] Writing final run summary...")
        stopped = bool(stop_file is not None and stop_file.is_file())
        report["current_stage"] = "finalizing"
        report["current_panel"] = None
        report["status"] = (
            "INTERRUPTED" if stopped
            else ("COMPLETED" if report["completed_panels"] == report["expected_panels"]
                  else ("PARTIAL" if report["completed_panels"] else "FAILED"))
        )
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        report["summary"] = {
            "expected_panels": report["expected_panels"],
            "completed_panels": report["completed_panels"],
            "failed_panels": report["failed_panels"],
            "collector_exit_code": report["collector_exit_code"],
        }
        _save_run_report(report, versioned_report, latest_report)
        if progress_callback:
            progress_callback(report, "completed" if not stopped else "stopped", None)

        print("=" * 78)
        print("BASELINE CREATOR SUMMARY")
        print(f"Status    : {report['status']}")
        print(f"Completed : {report['completed_panels']} / {report['expected_panels']}")
        print(f"Failed    : {report['failed_panels']}")
        print(f"Report    : {_relative(latest_report)}")
        print("=" * 78)
        return report
    except KeyboardInterrupt:
        report["status"] = "INTERRUPTED"
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _save_run_report(report, versioned_report, latest_report)
        raise
    except Exception as exc:
        report["status"] = "FAILED"
        report["fatal_error"] = f"{type(exc).__name__}: {exc}"
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _save_run_report(report, versioned_report, latest_report)
        raise
    finally:
        if temp_config_path is not None:
            try:
                temp_config_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove temporary Baseline Creator config: %s", temp_config_path)

def run_automatic_baseline_creator(
    *,
    selected_folders: list[str] | None = None,
    baseline_window_days: int | None = None,
    history_progress_path: Path | None = None,
    history_manifest_path: Path | None = None,
    stop_file: Path | None = None,
    progress_callback: Callable[[dict[str, Any], str, str | None], None] | None = None,
) -> dict[str, Any]:
    """Run the automatic workflow under an exclusive process-level lock."""
    with _exclusive_creator_lock():
        return _run_automatic_baseline_creator_locked(
            selected_folders=selected_folders,
            baseline_window_days=baseline_window_days,
            history_progress_path=history_progress_path,
            history_manifest_path=history_manifest_path,
            stop_file=stop_file,
            progress_callback=progress_callback,
        )