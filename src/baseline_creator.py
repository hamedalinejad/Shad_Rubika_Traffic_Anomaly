"""Historical preparation and version publishing for the Baseline Builder.

Grafana collection is owned exclusively by History Collector. This module
prepares, validates and publishes Baselines from already downloaded immutable
History artifacts; its legacy automatic-download entry point now fails fast.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import socket
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from history_collector.config import DEFAULT_CONFIG as HISTORY_CONFIG_PATH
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


def _build_panel_specs(history_config: dict[str, Any]) -> list[dict[str, str]]:
    """Build Baseline targets exclusively from the canonical Collector Registry.

    History Collector's explicit panel_files list controls scope. The Registry
    supplies the one authoritative mapping from query file to Series ID,
    Baseline folder, query identity and source metadata. Legacy catalog and
    Core panel_map projections are intentionally not consulted.
    """
    source = history_config.get("source") or {}
    selected_files = source.get("panel_files")
    if not isinstance(selected_files, list) or not selected_files:
        raise RuntimeError("History Collector source.panel_files must be a non-empty explicit list.")

    try:
        from collector.config_loader import load_collector_config
        registry_config = load_collector_config()
        registry_rows = registry_config.get("series") or []
        registry_poll = (
            registry_config.get("poll")
            if isinstance(registry_config.get("poll"), dict)
            else {}
        )
    except Exception as exc:
        raise RuntimeError(f"Cannot load Collector Registry for Baseline mapping: {exc}") from exc

    registry_by_query: dict[str, dict[str, Any]] = {}
    for row in registry_rows:
        if not isinstance(row, dict):
            continue
        query_value = str(row.get("query_file") or "").strip().replace("\\", "/")
        query_name = Path(query_value).name
        if not query_name:
            continue
        key = query_name.casefold()
        if key in registry_by_query:
            raise RuntimeError(f"Collector Registry maps query file more than once: {query_name}.")
        registry_by_query[key] = row

    specs: list[dict[str, str]] = []
    seen_series: set[str] = set()
    seen_folders: set[str] = set()
    seen_queries: set[str] = set()

    for selector in selected_files:
        if not isinstance(selector, str) or not selector.strip():
            raise RuntimeError(f"Invalid query filename in History Collector panel_files: {selector!r}")
        query_file = selector.strip()
        if query_file == "*":
            raise RuntimeError(
                "Automatic Baseline Creator requires an explicit panel_files list; "
                "wildcard collection could include panels that Core does not load."
            )
        query_name = Path(query_file.replace("\\", "/")).name
        query_key = query_name.casefold()
        if query_key in seen_queries:
            raise RuntimeError(f"Duplicate query file in History Collector panel_files: {query_name}.")
        seen_queries.add(query_key)

        registry_row = registry_by_query.get(query_key)
        if registry_row is None:
            logger.warning(
                "Ignoring History Collector selector without a Collector Registry mapping: %s",
                query_name,
            )
            continue
        if registry_row.get("enabled", True) is not True:
            logger.info("Skipping disabled Collector Registry panel: %s", query_name)
            continue

        canonical_query = Path(
            str(registry_row.get("query_file") or "").replace("\\", "/")
        ).name
        series_id = str(registry_row.get("series_id") or "").strip()
        folder_value = str(registry_row.get("baseline_folder") or "").strip().replace("\\", "/")
        folder = folder_value.rsplit("/", 1)[-1]
        if not series_id:
            raise RuntimeError(f"Collector Registry series_id is missing for {canonical_query}.")
        if not folder:
            raise RuntimeError(f"Collector Registry baseline_folder is missing for {series_id}.")
        if not _PANEL_FOLDER_RE.fullmatch(folder):
            raise RuntimeError(f"Unsafe Collector Registry Baseline folder for {series_id}: {folder!r}")
        if series_id in seen_series:
            raise RuntimeError(f"Duplicate enabled Collector Registry series_id: {series_id}.")
        if folder.casefold() in seen_folders:
            raise RuntimeError(f"Collector Registry Baseline folder is mapped more than once: {folder}.")

        schedule = registry_row.get("schedule") if isinstance(registry_row.get("schedule"), dict) else {}
        source_interval = (
            schedule.get("source_interval_seconds")
            or registry_row.get("source_interval_seconds")
            or registry_row.get("interval_seconds")
            or registry_poll.get("interval_seconds")
            or 120
        )

        seen_series.add(series_id)
        seen_folders.add(folder.casefold())
        specs.append({
            "query_file": canonical_query,
            "series_id": series_id,
            "panel_folder": folder,
            "panel_title": str(registry_row.get("panel_title") or series_id),
            "source_interval_seconds": str(source_interval),
            "query_identity": str(registry_row.get("source_query_key") or canonical_query).strip(),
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
        raise RuntimeError("No enabled Collector Registry panels match History Collector panel_files.")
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
                "query_identity": query_context.get("query_identity"),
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

def run_automatic_baseline_creator(
    *,
    selected_folders: list[str] | None = None,
    baseline_window_days: int | None = None,
    history_progress_path: Path | None = None,
    history_manifest_path: Path | None = None,
    stop_file: Path | None = None,
    progress_callback: Callable[[dict[str, Any], str, str | None], None] | None = None,
) -> dict[str, Any]:
    """Reject the retired downloader path; Baseline never starts History collection."""
    raise RuntimeError(
        "Baseline Creator cannot download History. Start or select a completed run "
        "in the History Collector page, then build the Baseline from that existing run."
    )
