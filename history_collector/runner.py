"""CLI runner for the standalone History Collector."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import traceback
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import ConfigurationError, CollectorConfig, PROJECT_ROOT, load_config
from .extract import ResponseExtractionError, extract_points
from .grafana_client import GrafanaClient, GrafanaRequestError
from .query_loader import (
    PanelQueryFile,
    QueryConfigurationError,
    build_request_body,
    discover_panel_files,
    load_panel_query,
)
from .storage import RAW_EXTRACT_SCHEMA_VERSION, StorageError, epoch_ms_to_datetime, file_sha256, make_output_paths, safe_name, write_csv, write_metadata, write_json_atomic


def _series_catalog(cfg: CollectorConfig) -> dict[str, dict[str, Any]]:
    """Map query filename / stem -> series metadata from Collector Registry only.

    A4.2.2: history_collector must not maintain a parallel series_catalog.
    """
    from collector.config_loader import load_collector_config

    registry = load_collector_config()
    mapping: dict[str, dict[str, Any]] = {}
    for item in registry.get("series") or []:
        if not isinstance(item, dict):
            continue
        qf = str(item.get("query_file") or "").strip().replace(chr(92), "/")
        if not qf:
            continue
        name = Path(qf).name
        stem = Path(qf).stem
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
        poll = registry.get("poll") if isinstance(registry.get("poll"), dict) else {}
        source_interval = (
            schedule.get("source_interval_seconds")
            or item.get("source_interval_seconds")
            or item.get("interval_seconds")
            or poll.get("interval_seconds")
            or 120
        )
        meta = {
            "series_id": str(item.get("series_id") or "").strip(),
            "enabled": item.get("enabled", True) is True,
            "panel_title": str(item.get("panel_title") or ""),
            "axis_name": str(item.get("axis_name") or ""),
            "query_file": qf,
            "query_identity": str(item.get("source_query_key") or name).strip(),
            "dashboard_uid": str(item.get("dashboard_uid") or ""),
            "baseline_folder": str(item.get("baseline_folder") or ""),
            "source_interval_seconds": int(source_interval),
        }
        mapping[name.casefold()] = meta
        mapping[stem.casefold()] = meta
    return mapping


def _utc_iso(value: datetime | None = None) -> str:
    value = value or datetime.now(timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Use the shared Windows-lock-tolerant durable JSON publisher."""
    write_json_atomic(path, payload)


def _prompt_duration_days(attempts: int = 3) -> int:
    """Interactive CLI fallback; web/API callers pass --days explicitly."""
    for attempt in range(1, max(1, attempts) + 1):
        try:
            raw = input("How many days of history should be collected (1–3650)? ").strip()
        except EOFError as exc:
            raise ConfigurationError(
                "A duration is required in non-interactive mode; pass --days N."
            ) from exc
        try:
            days = int(raw)
            if 1 <= days <= 3650:
                return days
        except ValueError:
            pass
        print("Enter a whole number between 1 and 3650.")
    raise ConfigurationError("No valid collection duration was provided.")


def _stop_requested(path: Path | None) -> bool:
    return bool(path and path.is_file())


def _discover_requested_panel_paths(cfg: CollectorConfig) -> tuple[list[Path], list[str]]:
    """Resolve every requested file independently so one missing selector cannot abort intake."""
    if cfg.panel_files == ("*",):
        return discover_panel_files(cfg), []

    available = sorted(
        (path for path in cfg.query_dir.glob("*.json") if path.is_file()),
        key=lambda path: path.name.casefold(),
    )
    if not available:
        raise ConfigurationError(f"No *.json query files found in {cfg.query_dir}")

    by_name = {path.name.casefold(): path for path in available}
    by_stem = {path.stem.casefold(): path for path in available}
    selected: list[Path] = []
    missing: list[str] = []
    seen: set[Path] = set()
    for raw_selector in cfg.panel_files:
        selector = str(raw_selector)
        path = by_name.get(selector.casefold())
        if path is None and not selector.lower().endswith(".json"):
            path = by_stem.get(selector.casefold())
        if path is None:
            missing.append(selector)
        elif path not in seen:
            selected.append(path)
            seen.add(path)
    if not selected and not missing:
        raise ConfigurationError("Panel selection resolved to zero query files")
    return sorted(selected, key=lambda path: path.name.casefold()), missing


def _panel_failure_is_retryable(exc: Exception) -> bool:
    """Classify the first request failure for the run manifest; every panel still gets one final check."""
    # Grafana can return HTTP 200 while embedding SQL/table/query errors in
    # results[refId].error. This flag is diagnostic only: the fixed second pass
    # still checks every approved panel exactly once, regardless of classification.
    if isinstance(exc, ResponseExtractionError):
        # An empty Grafana result gets one second-pass verification; malformed
        # frames and datasource/schema errors remain deterministic failures.
        return _is_empty_extraction_error(exc)
    if isinstance(exc, GrafanaRequestError):
        if exc.status in {400, 401, 403, 404, 405, 422}:
            return False
        if exc.kind in {"config", "auth", "http", "response_too_large"}:
            return False
        # HTTP 500 often represents a deterministic datasource/SQL failure.
        # Keep its classification for diagnostics; it does not skip pass 2.
        return (
            exc.kind in {"network", "timeout", "rate_limit", "json"}
            or exc.status in {408, 425, 429, 502, 503, 504}
        )
    return False


def _panel_manifest_entry(
    panel: PanelQueryFile, catalog: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    meta = catalog.get(panel.name.casefold()) or catalog.get(panel.panel_id.casefold()) or {}
    queries = panel.definition.get("queries") or []
    datasources = sorted({
        str((query.get("datasource") or {}).get("uid") or "")
        for query in queries if isinstance(query, dict)
    } - {""})
    return {
        "panel_file": panel.name,
        "panel_id": panel.panel_id,
        "panel_file_sha256": panel.sha256,
        "series_id": meta.get("series_id") or None,
        "query_identity": meta.get("query_identity") or panel.name,
        "panel_title": meta.get("panel_title") or panel.panel_id,
        "axis_name": meta.get("axis_name") or None,
        "dashboard_uid": meta.get("dashboard_uid") or None,
        "baseline_folder": meta.get("baseline_folder") or None,
        "source_interval_seconds": meta.get("source_interval_seconds") or 120,
        "query_count": len(queries),
        "query_ref_ids": [
            str(query.get("refId") or "") for query in queries if isinstance(query, dict)
        ],
        "datasource_uids": datasources,
        "query_sql_sha256": [
            hashlib.sha256(str(query.get("rawSql") or "").encode("utf-8")).hexdigest()
            for query in queries if isinstance(query, dict)
        ],
        "status": "pending",
        "rows": 0,
    }


def _persist_run_state(
    manifest: dict[str, Any], manifest_path: Path, progress_path: Path
) -> None:
    panels = manifest.get("panels") or []
    statuses = [str(item.get("status") or "pending") for item in panels]
    completed = sum(status in {"downloaded", "failed", "skipped", "dry_run"} for status in statuses)
    succeeded = sum(status == "downloaded" for status in statuses)
    failed = sum(status == "failed" for status in statuses)
    skipped = sum(status == "skipped" for status in statuses)
    not_started = sum(status == "not_started" for status in statuses)
    reused_existing = sum(1 for item in panels if item.get("reused_existing_file"))
    rows = sum(int(item.get("rows") or 0) for item in panels)
    current = next((item.get("panel_file") for item in panels if item.get("status") in {"running", "verifying"}), None)
    total = len(panels)
    verification_stage = str(manifest.get("stage") or "").casefold() == "verification"
    if verification_stage and total:
        verification_completed = sum(
            1 for item in panels
            if item.get("status") in {"downloaded", "failed"}
            and (
                isinstance(item.get("verification"), dict)
                or item.get("last_attempt_phase") == "verification"
            )
        )
        progress_percent = 90.0 + (verification_completed / total) * 10.0
    else:
        # Pass 1 occupies 0–90%; the complete second Grafana pass occupies 90–100%.
        progress_percent = (completed / total) * 90.0 if total else 100.0

    manifest["summary"] = {
        "total_panels": total,
        "completed_panels": completed,
        "successful_panels": succeeded,
        "failed_panels": failed,
        "skipped_panels": skipped,
        "not_started_panels": not_started,
        "reused_existing_files": reused_existing,
        "total_rows": rows,
        "verification_failed_panels": int(manifest.get("verification_failed_panels") or 0),
        "progress_percent": round(min(100.0, progress_percent), 1),
    }
    progress = {
        "schema_version": 1,
        "run_id": manifest.get("run_id"),
        "status": manifest.get("status"),
        "stage": manifest.get("stage"),
        "current_panel": current,
        "updated_at_utc": _utc_iso(),
        **manifest["summary"],
    }
    # The manifest is authoritative. Publish it first so a non-critical progress
    # sidecar problem cannot abort collection after valid CSVs have been saved.
    _write_json_atomic(manifest_path, manifest)
    try:
        _write_json_atomic(progress_path, progress)
    except OSError as exc:
        print(
            f"WARNING: manifest was saved, but progress.json could not be updated: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )


def _panel_label(panel: PanelQueryFile, catalog: dict[str, dict[str, Any]], index: int, total: int) -> str:
    meta = catalog.get(panel.name.casefold()) or catalog.get(panel.panel_id.casefold()) or {}
    series_id = meta.get("series_id") or panel.panel_id
    title = meta.get("panel_title") or series_id
    axis = meta.get("axis_name") or ""
    axis_bit = f" · axis={axis}" if axis else ""
    return f"[{index}/{total}] {series_id} — {title}{axis_bit}\n    file={panel.name}"


def _epochs_from_bounds(start: datetime, end: datetime, end_inclusive: bool) -> tuple[int, int, int, int]:
    """Convert aware datetimes to inclusive epoch-second/ms bounds without floats."""
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def exact_epoch_microseconds(value: datetime) -> int:
        delta = value.astimezone(timezone.utc) - epoch
        return (
            (delta.days * 86400 + delta.seconds) * 1_000_000
            + delta.microseconds
        )

    start_us = exact_epoch_microseconds(start)
    end_us = exact_epoch_microseconds(end)
    start_seconds = -(-start_us // 1_000_000)
    end_seconds = (
        end_us // 1_000_000
        if end_inclusive
        else -(-end_us // 1_000_000) - 1
    )
    if end_seconds < start_seconds:
        raise ConfigurationError("The effective end timestamp is before the start timestamp")
    return start_seconds, end_seconds, start_seconds * 1000, end_seconds * 1000


def _epochs(cfg: CollectorConfig) -> tuple[int, int, int, int]:
    end_inclusive = bool(cfg.raw.get("range", {}).get("end_inclusive", True))
    return _epochs_from_bounds(cfg.start, cfg.end, end_inclusive)


def _is_confirmed(prompt: str, attempts: int) -> bool:
    for attempt in range(1, attempts + 1):
        try:
            answer = input(prompt).strip().casefold()
        except EOFError:
            print("\nNo interactive input available; panel skipped for safety.", file=sys.stderr)
            return False
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no", ""}:
            return False
        remaining = attempts - attempt
        if remaining:
            print(f"Please enter y/yes to download or n/no to skip ({remaining} attempt(s) left).")
    print("Too many invalid answers; panel skipped.")
    return False


def _panel_request(
    panel: PanelQueryFile,
    cfg: CollectorConfig,
    epochs: tuple[int, int, int, int],
) -> dict[str, Any]:
    start_s, end_s, start_ms, end_ms = epochs
    output_cfg = cfg.raw.get("output", {})
    interval = int(output_cfg.get("interval_seconds", 120))
    cap = int(output_cfg.get("max_data_points_cap", 2_000_000))
    return build_request_body(
        panel,
        start_epoch_ms=start_ms,
        end_epoch_ms=end_ms,
        start_epoch_seconds=start_s,
        end_epoch_seconds=end_s,
        expected_step_seconds=interval,
        max_data_points_cap=cap,
    )


def _print_sql_preview(body: dict[str, Any]) -> None:
    for query in body.get("queries", []):
        print(f"    SQL [{query.get('refId', '?')}]: {query.get('rawSql', '').strip()}")


def _panel_output_directory(
    panel: PanelQueryFile,
    cfg: CollectorConfig,
    panel_info: dict[str, Any] | None = None,
) -> Path:
    """Keep raw exports grouped by canonical Series ID inside each immutable run."""
    output_cfg = cfg.raw.get("output", {})
    mapping = output_cfg.get("panel_subdirectories") or {}
    if not isinstance(mapping, dict):
        raise ConfigurationError("output.panel_subdirectories must be an object")
    folder = mapping.get(panel.name, mapping.get(panel.panel_id))
    if folder is None and isinstance(panel_info, dict):
        folder = panel_info.get("series_id") or panel_info.get("baseline_folder")
    if folder is None:
        folder = panel.panel_id or Path(panel.name).stem
    if (
        not isinstance(folder, str)
        or not folder
        or folder in {".", ".."}
        or safe_name(folder) != folder
        or "/" in folder
        or "\\" in folder
    ):
        raise ConfigurationError(
            f"Invalid panel output folder for {panel.name}: {folder!r}"
        )
    return cfg.output_dir / folder


def _is_empty_extraction_error(exc: BaseException) -> bool:
    """True when Grafana answered but the requested clock window had no usable rows."""
    if not isinstance(exc, ResponseExtractionError):
        return False
    text = str(exc).casefold()
    # Only an empty frame set with no Grafana error status is retryable
    # on the one full verification pass. Grafana may encode datasource/query
    # failures as a non-200 result status without a separate error string.
    return "returned no data frames" in text and "status=" not in text


def collect_panel(
    panel: PanelQueryFile,
    body: dict[str, Any],
    cfg: CollectorConfig,
    client: GrafanaClient,
    epochs: tuple[int, int, int, int],
    *,
    effective_start: datetime | None = None,
    effective_end: datetime | None = None,
    range_label: str = "configured",
    panel_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    panel_output_dir = _panel_output_directory(panel, cfg, panel_info)
    out_start = effective_start if effective_start is not None else cfg.start
    out_end = effective_end if effective_end is not None else cfg.end
    csv_path, metadata_path = make_output_paths(
        panel_output_dir, panel.name, out_start, out_end
    )
    overwrite = bool(cfg.raw.get("output", {}).get("overwrite_existing", False))
    # B1.1: raw history is immutable once written. Check before contacting
    # Grafana so a valid existing artifact can be reused while the source is
    # offline, and never issue unnecessary history requests on a rerun.
    if csv_path.exists() and not overwrite:
        # A CSV is reusable only when its sidecar proves that it was produced
        # from this exact query definition and this exact requested range.
        # A missing/old sidecar may be the residue of a crash after CSV commit;
        # never silently treat that partial artifact as a successful download.
        existing_hash = file_sha256(csv_path)
        if not metadata_path.is_file():
            raise StorageError(
                "An immutable raw CSV already exists but its metadata sidecar is missing. "
                f"Refusing unsafe reuse: {csv_path}. Preserve the file; use a new run/output "
                "directory or explicitly enable overwrite after review."
            )
        try:
            existing_metadata = json.loads(
                metadata_path.read_text(encoding="utf-8-sig")
            )
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise StorageError(
                f"Existing raw CSV metadata is unreadable; refusing unsafe reuse: {metadata_path}"
            ) from exc
        if not isinstance(existing_metadata, dict):
            raise StorageError(
                f"Existing raw CSV metadata is not an object; refusing unsafe reuse: {metadata_path}"
            )

        metadata_range = existing_metadata.get("range")
        metadata_context = existing_metadata.get("panel_context")
        expected_sql_hashes = [
            hashlib.sha256(str(query.get("rawSql", "")).encode("utf-8")).hexdigest()
            for query in body.get("queries", [])
        ]
        expected_series_id = (
            str((panel_info or {}).get("series_id") or "").strip()
        )
        expected_source_interval = (panel_info or {}).get("source_interval_seconds")
        checks = {
            "content_sha256": existing_metadata.get("content_sha256") == existing_hash,
            "panel_file": existing_metadata.get("panel_file") == panel.name,
            "panel_sha256": existing_metadata.get("panel_sha256") == panel.sha256,
            "request_sql_sha256": existing_metadata.get("request_sql_sha256") == expected_sql_hashes,
            "range_start": isinstance(metadata_range, dict)
                and metadata_range.get("start_local") == out_start.isoformat(),
            "range_end": isinstance(metadata_range, dict)
                and metadata_range.get("end_local") == out_end.isoformat(),
            "range_end_inclusive": isinstance(metadata_range, dict)
                and metadata_range.get("end_inclusive") is bool(
                    cfg.raw.get("range", {}).get("end_inclusive", True)
                ),
            "range_timezone": isinstance(metadata_range, dict)
                and metadata_range.get("timezone") == cfg.timezone_name,
            "csv_file": existing_metadata.get("csv_file") == csv_path.name,
            "immutable": existing_metadata.get("immutable") is True,
            "extractor_schema_version": existing_metadata.get("extractor_schema_version") == RAW_EXTRACT_SCHEMA_VERSION,
        }
        if expected_series_id:
            checks["series_id"] = (
                isinstance(metadata_context, dict)
                and str(metadata_context.get("series_id") or "").strip() == expected_series_id
            )
        if expected_source_interval is not None:
            checks["source_interval_seconds"] = (
                isinstance(metadata_context, dict)
                and str(metadata_context.get("source_interval_seconds") or "") == str(expected_source_interval)
            )
        row_count = existing_metadata.get("row_count")
        checks["row_count"] = (
            isinstance(row_count, int)
            and not isinstance(row_count, bool)
            and row_count > 0
        )
        failed_checks = [name for name, passed in checks.items() if not passed]
        if failed_checks:
            raise StorageError(
                "An immutable raw CSV exists, but its metadata does not match the current "
                f"query/range/content ({', '.join(failed_checks)}). Refusing to reuse or "
                f"overwrite it: {csv_path}. Preserve the artifact and use a new output "
                "directory, or explicitly enable overwrite after review."
            )
        return {
            "panel": panel.name,
            "status": "downloaded",
            "rows": row_count,
            "csv": str(csv_path),
            "skipped_existing": True,
            "reused_existing_file": True,
            "existing_row_count_known": True,
            "metadata_matches_content": True,
            "content_sha256": existing_hash,
            "metadata_file": str(metadata_path),
            "immutable": True,
            "range_label": str(metadata_range.get("label") or range_label),
            "invalid": int(existing_metadata.get("invalid_pairs_skipped") or 0),
            "first_timestamp_ms": existing_metadata.get("first_timestamp_ms"),
            "last_timestamp_ms": existing_metadata.get("last_timestamp_ms"),
        }
    # Reaching this point means there is no immutable CSV to reuse.
    payload = client.query(body)
    rows, invalid_count = extract_points(payload, cfg.timezone)
    csv_sha = write_csv(csv_path, rows, timezone_obj=cfg.timezone, overwrite=overwrite)

    start_s, end_s, _start_ms, _end_ms = epochs
    metadata = {
        "schema_version": 1,
        "panel_file": panel.name,
        "panel_sha256": panel.sha256,
        "panel_context": panel_info or {},
        "collected_at_utc": _utc_iso(),
        "grafana_url": str(cfg.raw["grafana"]["base_url"]).rstrip("/"),
        "range": {
            "start_local": out_start.isoformat(),
            "end_local": out_end.isoformat(),
            "end_inclusive": bool(cfg.raw.get("range", {}).get("end_inclusive", True)),
            "start_epoch_seconds": start_s,
            "end_epoch_seconds": end_s,
            "timezone": cfg.timezone_name,
            "label": range_label,
            "configured_start_local": cfg.start.isoformat(),
            "configured_end_local": cfg.end.isoformat(),
        },
        "row_count": len(rows),
        "invalid_pairs_skipped": invalid_count,
        "first_timestamp_ms": rows[0]["timestamp_ms"],
        "last_timestamp_ms": rows[-1]["timestamp_ms"],
        "first_value": rows[0]["value"],
        "last_value": rows[-1]["value"],
        "series_names": sorted({str(row.get("series_name", "value")) for row in rows}),
        "request_sql_sha256": [
            hashlib.sha256(str(query.get("rawSql", "")).encode("utf-8")).hexdigest()
            for query in body.get("queries", [])
        ],
        "duration_seconds": round(time.monotonic() - started, 3),
        "csv_file": csv_path.name,
        "panel_output_dir": str(panel_output_dir),
        "content_sha256": csv_sha,
        "immutable": True,
        "extractor_schema_version": RAW_EXTRACT_SCHEMA_VERSION,
    }
    metadata_warning: str | None = None
    if bool(cfg.raw.get("output", {}).get("write_metadata", True)):
        try:
            write_metadata(metadata_path, metadata, overwrite=overwrite)
        except Exception as exc:
            # CSV remains complete and immutable; preserve the sidecar failure in
            # the run manifest so operators can distinguish data from metadata.
            metadata_warning = f"{type(exc).__name__}: {exc}"
            print(f"WARNING: CSV was saved, but metadata could not be written: {metadata_warning}", file=sys.stderr)
    return {
        "panel": panel.name,
        "status": "downloaded",
        "csv": str(csv_path),
        "rows": len(rows),
        "invalid": invalid_count,
        "range_label": range_label,
        "metadata_file": str(metadata_path) if metadata_path.is_file() else None,
        "metadata_warning": metadata_warning,
        "content_sha256": csv_sha,
        "effective_start_local": out_start.isoformat(),
        "effective_end_local": out_end.isoformat(),
        "first_timestamp_ms": int(rows[0]["timestamp_ms"]),
        "last_timestamp_ms": int(rows[-1]["timestamp_ms"]),
        "data_start_utc": epoch_ms_to_datetime(rows[0]["timestamp_ms"], timezone.utc).isoformat(),
        "data_end_utc": epoch_ms_to_datetime(rows[-1]["timestamp_ms"], timezone.utc).isoformat(),
        "data_start_local": epoch_ms_to_datetime(rows[0]["timestamp_ms"], cfg.timezone).isoformat(),
        "data_end_local": epoch_ms_to_datetime(rows[-1]["timestamp_ms"], cfg.timezone).isoformat(),
    }


def collect_panel_once(
    panel: PanelQueryFile,
    cfg: CollectorConfig,
    client: GrafanaClient,
    panel_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Issue exactly one configured-range Grafana request for this panel attempt."""
    end_inclusive = bool(cfg.raw.get("range", {}).get("end_inclusive", True))
    epochs = _epochs_from_bounds(cfg.start, cfg.end, end_inclusive)
    body = _panel_request(panel, cfg, epochs)
    return collect_panel(
        panel,
        body,
        cfg,
        client,
        epochs,
        effective_start=cfg.start,
        effective_end=cfg.end,
        range_label="configured",
        panel_info=panel_info,
    )


def verify_panel_once(
    panel: PanelQueryFile,
    cfg: CollectorConfig,
    client: GrafanaClient,
) -> dict[str, Any]:
    """Issue the second real Grafana request without altering the immutable first-pass CSV."""
    end_inclusive = bool(cfg.raw.get("range", {}).get("end_inclusive", True))
    epochs = _epochs_from_bounds(cfg.start, cfg.end, end_inclusive)
    body = _panel_request(panel, cfg, epochs)
    payload = client.query(body)
    rows, invalid_count = extract_points(payload, cfg.timezone)
    if not rows:
        raise ResponseExtractionError("Verification query returned no usable time/value pairs.")
    return {
        "status": "verified",
        "rows": len(rows),
        "invalid_pairs_skipped": int(invalid_count),
        "first_timestamp_ms": int(rows[0]["timestamp_ms"]),
        "last_timestamp_ms": int(rows[-1]["timestamp_ms"]),
        "checked_at_utc": _utc_iso(),
    }

def build_parser() -> Any:
    import argparse

    parser = argparse.ArgumentParser(
        description="Independently download historical data from Grafana query JSON files."
    )
    parser.add_argument(
        "--config", "-c", default=None,
        help="Path to module config JSON (default: history_collector/config.json).",
    )
    parser.add_argument(
        "--panel", action="append", dest="panels",
        help="Only process this query filename or stem. May be specified more than once; overrides config selection.",
    )
    parser.add_argument("--yes", action="store_true", help="Approve panels without prompting (legacy compatibility).")
    parser.add_argument("--confirm-panels", action="store_true", help="Ask before each panel; default is to collect all valid selected panels.")
    parser.add_argument("--days", type=int, default=None, help="Collect the last N days ending at the run-start time (1–3650).")
    parser.add_argument("--use-configured-range", action="store_true", help="Use range.start/range.end from config without prompting for days (internal automation).")
    parser.add_argument("--output-dir", default=None, help="Explicit run output directory; default is raw history/YYYY-MM-DD/<run-id>.")
    parser.add_argument("--run-id", default=None, help="Stable run identifier supplied by the dashboard controller.")
    parser.add_argument("--manifest-path", default=None, help="Path for the live-updated collection_manifest.json.")
    parser.add_argument("--progress-file", default=None, help="Path for live progress JSON.")
    parser.add_argument("--stop-file", default=None, help="Stop marker checked between panels.")
    parser.add_argument("--dry-run", action="store_true", help="Validate selection and print SQL/range without contacting Grafana.")
    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows consoles may use legacy code pages (for example cp1252). Prevent
    # diagnostic output from aborting a collection on non-representable glyphs.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="backslashreplace")
            except (OSError, ValueError):
                pass
    args = build_parser().parse_args(argv)
    manifest: dict[str, Any] | None = None
    manifest_path: Path | None = Path(args.manifest_path).expanduser().resolve() if args.manifest_path else None
    progress_path: Path | None = Path(args.progress_file).expanduser().resolve() if args.progress_file else None
    stop_file: Path | None = Path(args.stop_file).expanduser().resolve() if args.stop_file else None
    # The dashboard creates an initial manifest before spawning this worker.
    # Load it before config/query validation so startup failures can be reported
    # in the same run record instead of leaving a phantom 'starting' status.
    if manifest_path is not None and manifest_path.is_file():
        try:
            initial_manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if isinstance(initial_manifest, dict):
                manifest = initial_manifest
                # Publish the real worker PID before any slow config/query preflight.
                manifest["process_id"] = os.getpid()
                manifest["worker_started_at_utc"] = _utc_iso()
                _write_json_atomic(manifest_path, manifest)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            manifest = None

    try:
        cfg = load_config(args.config)
        attempts = int(cfg.raw.get("runtime", {}).get("prompt_attempts", 3))
        use_configured_range = bool(args.use_configured_range)
        days: int | None = args.days
        if use_configured_range and days is not None:
            raise ConfigurationError("--use-configured-range cannot be combined with --days")
        if not use_configured_range:
            days = days if days is not None else _prompt_duration_days(attempts)
            if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
                raise ConfigurationError("--days must be a whole number between 1 and 3650")

        # Capture one fixed end instant for the entire run, or preserve the
        # explicit range supplied by an internal automation workflow.
        run_started_local = datetime.now(cfg.timezone)
        if use_configured_range:
            range_start = cfg.start
            range_end = cfg.end
            duration_days = round((range_end - range_start).total_seconds() / 86400, 3)
        else:
            range_end = run_started_local
            range_start = range_end - timedelta(days=int(days))
            duration_days = int(days)
        raw = json.loads(json.dumps(cfg.raw, allow_nan=False))
        raw.setdefault("range", {})
        raw["range"]["start"] = range_start.isoformat()
        raw["range"]["end"] = range_end.isoformat()
        raw["range"]["end_inclusive"] = bool(raw["range"].get("end_inclusive", True))

        run_id = str(args.run_id or (
            run_started_local.strftime("%H%M%S") + "_" + uuid.uuid4().hex[:8]
        ))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
            raise ConfigurationError("--run-id contains unsupported characters")

        if args.output_dir:
            output_dir = Path(args.output_dir).expanduser()
            if not output_dir.is_absolute():
                output_dir = (PROJECT_ROOT / output_dir).resolve()
        else:
            daily_folder = run_started_local.strftime("%Y-%m-%d")
            output_dir = cfg.output_dir / daily_folder / run_id
        output_dir = output_dir.resolve()
        configured_history_root = cfg.output_dir.resolve()
        try:
            relative_output = output_dir.relative_to(configured_history_root)
        except ValueError as exc:
            raise ConfigurationError(
                "History Collector output must remain under the configured raw_collector root: "
                f"{configured_history_root}"
            ) from exc
        if not relative_output.parts:
            raise ConfigurationError(
                "A History run must use its own child folder under raw_collector; "
                "the storage root itself cannot be used as a run directory."
            )
        raw.setdefault("output", {})
        raw["output"]["directory"] = str(output_dir)
        cfg = replace(cfg, raw=raw, start=range_start, end=range_end, output_dir=output_dir)

        manifest_path = Path(args.manifest_path).expanduser().resolve() if args.manifest_path else output_dir / "collection_manifest.json"
        progress_path = Path(args.progress_file).expanduser().resolve() if args.progress_file else output_dir / "progress.json"
        stop_file = Path(args.stop_file).expanduser().resolve() if args.stop_file else None
        output_dir.mkdir(parents=True, exist_ok=True)

        if args.panels:
            if "*" in args.panels and len(args.panels) != 1:
                raise ConfigurationError('Use --panel "*" alone to select every panel')
            cfg = replace(cfg, panel_files=tuple(args.panels))

        paths, missing_query_files = _discover_requested_panel_paths(cfg)
        panels: list[PanelQueryFile] = []
        invalid_panel_count = 0
        invalid_query_records: list[dict[str, str]] = []
        for path in paths:
            try:
                panels.append(load_panel_query(path))
            except QueryConfigurationError as exc:
                invalid_panel_count += 1
                invalid_query_records.append({
                    "panel_file": path.name,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                })
                print(f"INVALID PANEL (will be reported): {exc}", file=sys.stderr)
        if not panels and not missing_query_files and not invalid_query_records:
            raise ConfigurationError("No valid panel query files remain after validation")

        epochs = _epochs(cfg)
        start_s, end_s, _start_ms, _end_ms = epochs
        catalog = _series_catalog(cfg)
        disabled_panel_files = []
        unregistered_panel_files = []
        enabled_panels = []
        for panel in panels:
            meta = catalog.get(panel.name.casefold()) or catalog.get(panel.panel_id.casefold())
            if meta is None:
                # Registry is the single source of truth; do not collect orphan query files.
                unregistered_panel_files.append(panel.name)
            elif meta.get("enabled") is False:
                disabled_panel_files.append(panel.name)
            else:
                enabled_panels.append(panel)
        panels = enabled_panels
        if not panels and not missing_query_files and not invalid_query_records:
            raise ConfigurationError("No enabled, registered panel query files remain after applying config/collector.json Registry switches.")
        panel_entries = [_panel_manifest_entry(panel, catalog) for panel in panels]
        preflight_failed_entries = [
            {
                "panel_file": selector,
                "panel_id": Path(selector).stem,
                "status": "failed",
                "rows": 0,
                "attempt_count": 0,
                "attempt_history": [],
                "error_type": "MissingQueryFileError",
                "error": f"Requested query file was not found in {cfg.query_dir}: {selector}",
            }
            for selector in missing_query_files
        ] + [
            {
                **item,
                "panel_id": Path(item["panel_file"]).stem,
                "status": "failed",
                "rows": 0,
                "attempt_count": 0,
                "attempt_history": [],
            }
            for item in invalid_query_records
        ]
        panel_entries.extend(preflight_failed_entries)
        manifest = {
            "schema_version": 1,
            "run_id": run_id,
            "process_id": os.getpid(),
            "status": "starting",
            "started_at_utc": _utc_iso(),
            "started_at_local": run_started_local.isoformat(),
            "completed_at_utc": None,
            "requested_range": {
                "duration_days": duration_days,
                "start_local": cfg.start.isoformat(),
                "end_local": cfg.end.isoformat(),
                "start_utc": cfg.start.astimezone(timezone.utc).isoformat(),
                "end_utc": cfg.end.astimezone(timezone.utc).isoformat(),
                "start_epoch_seconds": start_s,
                "end_epoch_seconds": end_s,
                "timezone": cfg.timezone_name,
                "end_inclusive": bool(cfg.raw.get("range", {}).get("end_inclusive", True)),
            },
            "source": {
                "queries_directory": str(cfg.query_dir),
                "configured_panel_count": len(cfg.panel_files),
                "valid_panel_count": len(panels),
                "invalid_panel_files_skipped": invalid_panel_count,
                "missing_query_files": missing_query_files,
                "disabled_panel_files_skipped": disabled_panel_files,
                "unregistered_panel_files_skipped": unregistered_panel_files,
                "selected_panel_files": [panel.name for panel in panels],
            },
            "grafana": {
                "base_url": str(cfg.raw.get("grafana", {}).get("base_url") or "").rstrip("/"),
                "timeout_seconds": cfg.raw.get("grafana", {}).get("timeout_seconds", 90),
                "retries": cfg.raw.get("grafana", {}).get("retries", 2),
                "verify_tls": cfg.raw.get("grafana", {}).get("verify_tls", True),
            },
            "storage": {
                "output_directory": str(output_dir),
                "daily_folder": run_started_local.strftime("%Y-%m-%d"),
                "run_folder": run_id,
                "csv_format": "UTF-8 CSV; raw value preserved as text",
                "write_panel_metadata": bool(cfg.raw.get("output", {}).get("write_metadata", True)),
                "immutable_files": not bool(cfg.raw.get("output", {}).get("overwrite_existing", False)),
            },
            "runtime": {
                "max_concurrent_panels": int(cfg.raw.get("runtime", {}).get("max_concurrent_panels", 50)),
                "request_policy": {
                    "timeout_seconds_per_request": 10,
                    "maximum_attempts_per_panel": 2,
                    "passes": ["initial_full_pass", "full_verification_pass"],
                    "every_selected_panel_gets_two_grafana_requests": True,
                    "first_pass_successful_artifacts_are_immutable": True,
                    "second_pass_success_does_not_overwrite_first_pass": True,
                    "adaptive_range_fallbacks": False,
                    "internal_http_retries": 0,
                },
                "interval_seconds": int(cfg.raw.get("output", {}).get("interval_seconds", 120)),
                "max_data_points_cap": int(cfg.raw.get("output", {}).get("max_data_points_cap", 2_000_000)),
                "python_version": sys.version.split()[0],
            },
            "panels": panel_entries,
            "summary": {},
            "errors": [
                {
                    "panel_file": item["panel_file"],
                    "type": item["error_type"],
                    "message": item["error"],
                    "phase": "preflight",
                }
                for item in preflight_failed_entries
            ],
        }
        _persist_run_state(manifest, manifest_path, progress_path)

        print("=" * 78)
        print("STANDALONE HISTORY COLLECTOR")
        print("=" * 78)
        print(f"Project root : {PROJECT_ROOT}")
        print(f"Queries dir  : {cfg.query_dir}")
        print(f"Output dir   : {cfg.output_dir}")
        print(f"Run ID       : {run_id}")
        print(f"Duration     : {'configured interval' if use_configured_range else f'last {days} day(s)'}")
        print(f"Timezone     : {cfg.timezone_name}")
        print(f"Start        : {cfg.start.isoformat()}")
        print(f"End          : {cfg.end.isoformat()} (captured at run start)")
        print(f"Effective SQL clock range: {start_s} .. {end_s} (epoch seconds)")
        print(f"Valid panels : {len(panels)}")
        if invalid_panel_count:
            print(f"Invalid files skipped: {invalid_panel_count}")
        print("-" * 78)

        accepted: list[PanelQueryFile] = []
        total_panels = len(panels)
        print("=" * 78)
        print("HISTORY COLLECTOR — panel confirmation")
        print(f"Range : {cfg.start.isoformat()}  ->  {cfg.end.isoformat()}  ({cfg.timezone_name})")
        print(f"Panels configured: {total_panels}")
        if args.confirm_panels:
            print("Per-panel confirmation is enabled. Nothing downloads without approval.")
        else:
            print("All valid selected panels will be collected automatically after this preflight.")
        print("=" * 78)

        panel_by_name = {item["panel_file"]: item for item in manifest["panels"]}
        for index, panel in enumerate(panels, start=1):
            if _stop_requested(stop_file):
                manifest["status"] = "stopping"
                break
            try:
                body = _panel_request(panel, cfg, epochs)
            except (QueryConfigurationError, ConfigurationError, ValueError) as exc:
                record = panel_by_name[panel.name]
                record.update({
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "attempt_count": 0,
                    "attempt_history": [],
                })
                manifest.setdefault("errors", []).append({
                    "panel_file": panel.name,
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "phase": "preflight",
                })
                print(f"\nSKIP (cannot build request): {panel.name}: {exc}", file=sys.stderr)
                _persist_run_state(manifest, manifest_path, progress_path)
                continue

            print()
            print(_panel_label(panel, catalog, index, total_panels))
            if args.confirm_panels:
                _print_sql_preview(body)
                confirmed = args.yes or _is_confirmed(
                    "  Download this panel history? [y/N]: ", attempts
                )
            else:
                confirmed = True
            if confirmed:
                accepted.append(panel)
                panel_by_name[panel.name]["status"] = "queued"
                print("  -> queued")
            else:
                panel_by_name[panel.name]["status"] = "skipped"
                print("  -> skipped")
            _persist_run_state(manifest, manifest_path, progress_path)

        if not accepted:
            stopped_without_download = _stop_requested(stop_file)
            if stopped_without_download:
                for record in manifest["panels"]:
                    if record.get("status") in {"pending", "queued", "retry_pending"}:
                        record["status"] = "not_started"
            preflight_failed = sum(record.get("status") == "failed" for record in manifest["panels"])
            manifest["status"] = (
                "cancelled" if stopped_without_download
                else ("completed_with_errors" if preflight_failed else "no_panels_approved")
            )
            manifest["completed_at_utc"] = _utc_iso()
            manifest["process_exit_code"] = 130 if stopped_without_download else (1 if preflight_failed else 0)
            _persist_run_state(manifest, manifest_path, progress_path)
            if preflight_failed:
                print(f"No downloadable panels remained; {preflight_failed} query file(s) failed preflight.", file=sys.stderr)
                for record in manifest["panels"]:
                    if record.get("status") == "failed":
                        print(f"  FAILED {record.get('panel_file')}: {record.get('error', 'unknown error')}", file=sys.stderr)
                print(f"Manifest: {manifest_path}")
            else:
                print("No panels were approved; nothing was downloaded.")
            return int(manifest["process_exit_code"])

        if args.dry_run:
            for panel in accepted:
                panel_by_name[panel.name]["status"] = "dry_run"
            manifest["status"] = "dry_run"
            manifest["completed_at_utc"] = _utc_iso()
            manifest["process_exit_code"] = 0
            _persist_run_state(manifest, manifest_path, progress_path)
            print("\nDry-run only; no Grafana requests were sent.")
            for panel in accepted:
                print(f"  would download: {panel.name}")
            return 0

        grafana_cfg = dict(cfg.raw.get("grafana", {}))
        client = GrafanaClient(grafana_cfg)
        manifest["status"] = "running"
        _persist_run_state(manifest, manifest_path, progress_path)

        stopped = False
        state_lock = threading.RLock()
        max_concurrent_panels = int(
            cfg.raw.get("runtime", {}).get("max_concurrent_panels", 50)
        )
        if not 1 <= max_concurrent_panels <= 50:
            raise ConfigurationError("runtime.max_concurrent_panels must be from 1 to 50")
        manifest["runtime"]["max_concurrent_panels"] = max_concurrent_panels

        def attempt_panel(panel: PanelQueryFile, phase: str, *, terminal: bool = False) -> bool:
            """Run one request and serialize only shared-manifest updates."""
            with state_lock:
                if _stop_requested(stop_file):
                    return False
                record = panel_by_name[panel.name]
                operational_fields = {
                    "status", "rows", "attempt_history", "attempt_count",
                    "error", "error_type", "last_error", "last_error_retryable",
                    "started_at_utc", "completed_at_utc", "last_attempt_phase",
                    "last_attempt_started_at_utc", "last_successful_phase",
                }
                panel_info = {
                    key: value for key, value in record.items()
                    if key not in operational_fields
                }
                attempt_number = int(record.get("attempt_count") or 0) + 1
                record["attempt_count"] = attempt_number
                record["grafana_request_count"] = attempt_number
                record.setdefault("attempt_history", [])
                record.update({
                    "status": "running",
                    "last_attempt_phase": phase,
                    "last_attempt_started_at_utc": _utc_iso(),
                })
                record.setdefault("started_at_utc", _utc_iso())
                _persist_run_state(manifest, manifest_path, progress_path)

            print(f"\n{phase.upper()}: {panel.name} (attempt {attempt_number})")
            try:
                result = collect_panel_once(panel, cfg, client, panel_info=panel_info)
            except Exception as exc:
                retryable = _panel_failure_is_retryable(exc)
                message = f"{type(exc).__name__}: {exc}"
                with state_lock:
                    record["attempt_history"].append({
                        "attempt": attempt_number,
                        "phase": phase,
                        "at_utc": _utc_iso(),
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "retryable": retryable,
                    })
                    record.update({
                        "status": "retry_pending" if retryable and not terminal else "failed",
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "last_error": message,
                        "last_error_retryable": retryable,
                        "completed_at_utc": _utc_iso() if terminal or not retryable else None,
                    })
                    manifest.setdefault("errors", []).append({
                        "panel_file": panel.name,
                        "type": type(exc).__name__,
                        "message": str(exc),
                        "phase": phase,
                        "attempt": attempt_number,
                        "retryable": retryable,
                    })
                    _persist_run_state(manifest, manifest_path, progress_path)
                print(f"  ERROR ({phase}, attempt {attempt_number}): {exc}", file=sys.stderr)
                if not isinstance(exc, (GrafanaRequestError, ResponseExtractionError, QueryConfigurationError, OSError, ValueError)):
                    traceback.print_exc(file=sys.stderr)
                return False

            with state_lock:
                record.update(result)
                record.setdefault("attempt_history", []).append({
                    "attempt": attempt_number,
                    "phase": phase,
                    "at_utc": _utc_iso(),
                    "success": True,
                    "rows": int(result.get("rows") or 0),
                    "range_label": result.get("range_label") or "configured",
                    "reused_existing_file": bool(result.get("reused_existing_file")),
                })
                for key in ("error", "error_type", "last_error", "last_error_retryable"):
                    record.pop(key, None)
                record.update({
                    "status": "downloaded",
                    "completed_at_utc": _utc_iso(),
                    "last_successful_phase": phase,
                })
                _persist_run_state(manifest, manifest_path, progress_path)

            label = result.get("range_label") or "configured"
            if result.get("reused_existing_file"):
                print(f"  REUSED immutable CSV [{label}]: {result['rows']:,} known rows at {result['csv']}")
                if not result.get("existing_row_count_known"):
                    print("  Note: sidecar row count was unavailable or did not match the CSV hash.")
            else:
                print(f"  OK [{label}]: {result['rows']:,} rows saved to {result['csv']}")
            if result.get("metadata_warning"):
                print(f"  WARNING: CSV is saved, but its metadata sidecar is missing: {result['metadata_warning']}", file=sys.stderr)
            if result.get("invalid"):
                print(f"  Note: {result['invalid']:,} invalid time/value pair(s) were skipped.")
            return True

        print(
            f"\nINITIAL PASS: {len(accepted)} selected panel(s), "
            f"up to {max_concurrent_panels} concurrent Grafana requests."
        )
        with ThreadPoolExecutor(
            max_workers=max_concurrent_panels,
            thread_name_prefix="history-initial",
        ) as executor:
            initial_futures = {
                executor.submit(attempt_panel, panel, "initial"): panel
                for panel in accepted
            }
            for future in as_completed(initial_futures):
                future.result()

        if _stop_requested(stop_file):
            stopped = True

        # Pass 2 keeps the existing contract: exactly one second request per
        # selected panel, either a verification-only request for a successful
        # first artifact or the final download attempt for a first-pass failure.
        rechecked_panels = 0
        verified_panels = 0
        verification_failed_panels = 0

        if not stopped and not _stop_requested(stop_file):
            manifest["status"] = "running"
            manifest["stage"] = "verification"
            manifest["retry_round"] = 1
            manifest["retry_pending_panels"] = [panel.name for panel in accepted]
            _persist_run_state(manifest, manifest_path, progress_path)
            print(
                f"\nVERIFICATION PASS 2/2: issuing one final request for all "
                f"{len(accepted)} approved panel(s), up to {max_concurrent_panels} at once."
            )

            def verify_or_retry_panel(panel: PanelQueryFile) -> str:
                if _stop_requested(stop_file):
                    return "stopped"
                record = panel_by_name[panel.name]
                with state_lock:
                    if _stop_requested(stop_file):
                        return "stopped"
                    first_pass_downloaded = record.get("status") == "downloaded"
                    if not first_pass_downloaded:
                        pass
                    else:
                        verification_attempt = int(record.get("attempt_count") or 0) + 1
                        verification_started_at = _utc_iso()
                        record["status"] = "verifying"
                        record["attempt_count"] = verification_attempt
                        record["grafana_request_count"] = verification_attempt
                        record["last_attempt_phase"] = "verification"
                        record["last_attempt_started_at_utc"] = verification_started_at
                        verification_attempt_record = {
                            "attempt": verification_attempt,
                            "phase": "verification",
                            "at_utc": verification_started_at,
                            "status": "running",
                            "verification_only": True,
                        }
                        record.setdefault("attempt_history", []).append(verification_attempt_record)
                        record["verification"] = {
                            "status": "running",
                            "started_at_utc": verification_started_at,
                        }
                        _persist_run_state(manifest, manifest_path, progress_path)

                if not first_pass_downloaded:
                    attempt_panel(panel, "verification", terminal=True)
                    return "retry"

                try:
                    verification = verify_panel_once(panel, cfg, client)
                except Exception as exc:
                    checked_at = _utc_iso()
                    with state_lock:
                        record["verification"] = {
                            "status": "failed",
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                            "checked_at_utc": checked_at,
                        }
                        verification_attempt_record.update({
                            "at_utc": checked_at,
                            "status": "failed",
                            "success": False,
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                        })
                        manifest.setdefault("verification_errors", []).append({
                            "panel_file": panel.name,
                            "type": type(exc).__name__,
                            "message": str(exc),
                        })
                        record["status"] = "downloaded"
                        _persist_run_state(manifest, manifest_path, progress_path)
                    print(
                        f"  VERIFICATION WARNING: {panel.name}: {exc}; "
                        "retaining the valid first-pass artifact.",
                        file=sys.stderr,
                    )
                    return "warning"

                with state_lock:
                    record["verification"] = verification
                    verification_attempt_record.update({
                        "at_utc": verification["checked_at_utc"],
                        "status": "verified",
                        "success": True,
                        "rows": verification["rows"],
                    })
                    record["status"] = "downloaded"
                    _persist_run_state(manifest, manifest_path, progress_path)
                print(
                    f"  VERIFIED: {panel.name} · {verification['rows']:,} rows "
                    "(first-pass immutable CSV retained)"
                )
                return "verified"

            with ThreadPoolExecutor(
                max_workers=max_concurrent_panels,
                thread_name_prefix="history-verify",
            ) as executor:
                verification_futures = {
                    executor.submit(verify_or_retry_panel, panel): panel
                    for panel in accepted
                }
                for future in as_completed(verification_futures):
                    outcome = future.result()
                    if outcome == "stopped":
                        stopped = True
                        continue
                    rechecked_panels += 1
                    if outcome == "verified":
                        verified_panels += 1
                    elif outcome == "warning":
                        verification_failed_panels += 1

            if _stop_requested(stop_file):
                stopped = True

            print(
                f"Verification summary: {verified_panels} confirmed, "
                f"{verification_failed_panels} second-pass warnings, "
                f"{max(0, rechecked_panels - verified_panels - verification_failed_panels)} "
                "download retries."
            )

        manifest["retry_pending_panels"] = []
        for record in manifest["panels"]:
            if record.get("status") in {"pending", "queued"}:
                record["status"] = "not_started"
            elif record.get("status") == "retry_pending":
                if stopped or _stop_requested(stop_file):
                    record["status"] = "not_started"
                else:
                    record["status"] = "failed"
                    record["completed_at_utc"] = _utc_iso()

        succeeded = sum(record.get("status") == "downloaded" for record in manifest["panels"])
        failed = sum(record.get("status") == "failed" for record in manifest["panels"])
        skipped = sum(record.get("status") == "skipped" for record in manifest["panels"])
        manifest["verification_failed_panels"] = int(verification_failed_panels)
        manifest["status"] = (
            "cancelled" if stopped or _stop_requested(stop_file)
            else (
                "completed_with_errors"
                if failed or verification_failed_panels
                else "completed"
            )
        )
        manifest["completed_at_utc"] = _utc_iso()
        manifest["process_exit_code"] = (
            130 if manifest["status"] == "cancelled"
            else (1 if failed or verification_failed_panels else 0)
        )
        manifest.setdefault("summary", {})["verification_failed_panels"] = int(
            verification_failed_panels
        )
        _persist_run_state(manifest, manifest_path, progress_path)

        print("\n" + "=" * 78)
        print("COLLECTION SUMMARY")
        print("=" * 78)
        for record in manifest["panels"]:
            if record.get("status") == "downloaded":
                label = record.get("range_label") or "configured"
                prefix = "REUSED  " if record.get("reused_existing_file") else "SUCCESS "
                print(f"{prefix} {record['panel_file']}: {record.get('rows', 0):,} rows [{label}]")
                if record.get("metadata_warning"):
                    print(f"WARNING  {record['panel_file']}: metadata sidecar issue: {record['metadata_warning']}")
            elif record.get("status") == "failed":
                print(f"FAILED   {record['panel_file']}: {record.get('error', 'unknown error')}")
            elif record.get("status") == "skipped":
                print(f"SKIPPED  {record['panel_file']}")
        print(
            f"Succeeded: {succeeded} | Failed: {failed} | Skipped: {skipped} "
            f"| Output: {cfg.output_dir}"
        )
        attempted = sum(int(record.get("attempt_count") or 0) for record in manifest["panels"])
        print(
            f"Panel attempts: {attempted} | Maximum Grafana requests per panel: 2 "
            f"| Second-pass requests: {rechecked_panels} | Verified: {verified_panels} "
            f"| Verification warnings: {verification_failed_panels}"
        )
        print(f"Manifest: {manifest_path}")
        if manifest["status"] == "cancelled":
            print("Stop requested; in-flight requests were allowed to finish and queued requests were not started.")
            return 130
        return 1 if failed or verification_failed_panels else 0
    except KeyboardInterrupt:
        print("\nInterrupted by user. In-flight requests will finish; no queued panels will be started.", file=sys.stderr)
        if manifest is not None and manifest_path is not None and progress_path is not None:
            manifest["status"] = "cancelled"
            manifest["completed_at_utc"] = _utc_iso()
            manifest["process_exit_code"] = 130
            _persist_run_state(manifest, manifest_path, progress_path)
        return 130
    except (ConfigurationError, GrafanaRequestError) as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        if manifest is not None and manifest_path is not None and progress_path is not None:
            manifest["status"] = "failed"
            manifest["fatal_error"] = str(exc)
            manifest["completed_at_utc"] = _utc_iso()
            manifest["process_exit_code"] = 2
            _persist_run_state(manifest, manifest_path, progress_path)
        return 2
    except Exception as exc:
        print(f"FATAL: unexpected {type(exc).__name__}: {exc}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        if manifest is not None and manifest_path is not None and progress_path is not None:
            manifest["status"] = "failed"
            manifest["fatal_error"] = f"{type(exc).__name__}: {exc}"
            manifest["completed_at_utc"] = _utc_iso()
            manifest["process_exit_code"] = 2
            _persist_run_state(manifest, manifest_path, progress_path)
        return 2
