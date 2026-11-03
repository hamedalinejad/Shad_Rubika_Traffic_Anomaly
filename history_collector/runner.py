"""CLI runner for the standalone History Collector."""
from __future__ import annotations

import hashlib
import math
import sys
import time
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
from .storage import file_sha256, make_output_paths, safe_name, write_csv, write_metadata


def _series_catalog(cfg: CollectorConfig) -> dict[str, dict[str, Any]]:
    """Map query filename / stem → series metadata from Collector Registry only.

    A4.2.2: history_collector must not maintain a parallel series_catalog.
    """
    from collector.config_loader import load_collector_config

    registry = load_collector_config()
    mapping: dict[str, dict[str, Any]] = {}
    for item in registry.get("series") or []:
        if not isinstance(item, dict):
            continue
        if item.get("enabled") is False:
            continue
        qf = str(item.get("query_file") or "").strip().replace(chr(92), "/")
        if not qf:
            continue
        name = Path(qf).name
        stem = Path(qf).stem
        meta = {
            "series_id": str(item.get("series_id") or "").strip(),
            "panel_title": str(item.get("panel_title") or ""),
            "axis_name": str(item.get("axis_name") or ""),
            "query_file": qf,
            "dashboard_uid": str(item.get("dashboard_uid") or ""),
            "baseline_folder": str(item.get("baseline_folder") or ""),
        }
        mapping[name.casefold()] = meta
        mapping[stem.casefold()] = meta
    return mapping


def _panel_label(panel: PanelQueryFile, catalog: dict[str, dict[str, Any]], index: int, total: int) -> str:
    meta = catalog.get(panel.name.casefold()) or catalog.get(panel.panel_id.casefold()) or {}
    series_id = meta.get("series_id") or panel.panel_id
    title = meta.get("panel_title") or series_id
    axis = meta.get("axis_name") or ""
    axis_bit = f" · axis={axis}" if axis else ""
    return f"[{index}/{total}] {series_id} — {title}{axis_bit}\n    file={panel.name}"


def _epochs_from_bounds(start: datetime, end: datetime, end_inclusive: bool) -> tuple[int, int, int, int]:
    """Convert aware datetimes to inclusive epoch-second and epoch-ms bounds."""
    start_seconds = math.ceil(start.timestamp())
    end_timestamp = end.timestamp()
    end_seconds = math.floor(end_timestamp) if end_inclusive else math.ceil(end_timestamp) - 1
    if end_seconds < start_seconds:
        raise ConfigurationError("The effective end timestamp is before the start timestamp")
    return start_seconds, end_seconds, start_seconds * 1000, end_seconds * 1000


def _epochs(cfg: CollectorConfig) -> tuple[int, int, int, int]:
    end_inclusive = bool(cfg.raw.get("range", {}).get("end_inclusive", True))
    return _epochs_from_bounds(cfg.start, cfg.end, end_inclusive)


def _adaptive_windows(cfg: CollectorConfig) -> list[tuple[str, datetime, datetime]]:
    """Build ordered (label, start, end) windows: full range first, then shorter.

    Order:
      1) configured [start, end]
      2) end-anchored shorter windows from configured end (30d, 14d, ...)
      3) if configured end is already in the past relative to now, also try
         now-anchored windows so recent retention still yields data

    Tables are never switched — only the clock filter shrinks.
    """
    end_inclusive = bool(cfg.raw.get("range", {}).get("end_inclusive", True))
    windows: list[tuple[str, datetime, datetime]] = [
        ("configured", cfg.start, cfg.end),
    ]
    runtime = cfg.raw.get("runtime") or {}
    if not bool(runtime.get("adaptive_range_enabled", True)):
        return windows

    day_list = runtime.get("adaptive_range_fallback_days")
    if not isinstance(day_list, list) or not day_list:
        day_list = [30, 14, 7, 3, 1]
    hour_list = runtime.get("adaptive_range_fallback_hours")
    if not isinstance(hour_list, list):
        hour_list = [12]

    seen: set[tuple[int, int]] = set()
    primary = _epochs_from_bounds(cfg.start, cfg.end, end_inclusive)
    seen.add((primary[0], primary[1]))

    def _add(label: str, start: datetime, end: datetime) -> None:
        try:
            epochs = _epochs_from_bounds(start, end, end_inclusive)
        except ConfigurationError:
            return
        key = (epochs[0], epochs[1])
        if key in seen:
            return
        seen.add(key)
        windows.append((label, start, end))

    for days in day_list:
        try:
            days_i = int(days)
        except (TypeError, ValueError):
            continue
        if days_i <= 0:
            continue
        start = cfg.end - timedelta(days=days_i)
        if start < cfg.start:
            start = cfg.start
        _add(f"last_{days_i}d", start, cfg.end)

    for hours in hour_list:
        try:
            hours_i = int(hours)
        except (TypeError, ValueError):
            continue
        if hours_i <= 0:
            continue
        start = cfg.end - timedelta(hours=hours_i)
        if start < cfg.start:
            start = cfg.start
        _add(f"last_{hours_i}h", start, cfg.end)

    # Last resort: configured end may be outside Zabbix history retention while
    # Grafana still shows recent (now-12h) graphs. Pull whatever still exists near now.
    now_local = datetime.now(cfg.timezone)
    if now_local > cfg.end + timedelta(hours=1):
        for days in day_list:
            try:
                days_i = int(days)
            except (TypeError, ValueError):
                continue
            if days_i <= 0:
                continue
            start = now_local - timedelta(days=days_i)
            _add(f"now_last_{days_i}d", start, now_local)
        for hours in hour_list:
            try:
                hours_i = int(hours)
            except (TypeError, ValueError):
                continue
            if hours_i <= 0:
                continue
            start = now_local - timedelta(hours=hours_i)
            _add(f"now_last_{hours_i}h", start, now_local)

    return windows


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


def _panel_output_directory(panel: PanelQueryFile, cfg: CollectorConfig) -> Path:
    """Resolve an optional per-query subfolder without allowing path traversal.

    Existing History Collector runs keep their flat output layout unless
    output.panel_subdirectories explicitly maps a query filename or stem.
    """
    output_cfg = cfg.raw.get("output", {})
    mapping = output_cfg.get("panel_subdirectories") or {}
    if not isinstance(mapping, dict):
        raise ConfigurationError("output.panel_subdirectories must be an object")
    folder = mapping.get(panel.name, mapping.get(panel.panel_id))
    if folder is None:
        return cfg.output_dir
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
    return (
        "no usable timestamp/value rows" in text
        or "returned no data frames" in text
    )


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
) -> dict[str, Any]:
    started = time.monotonic()
    payload = client.query(body)
    rows, invalid_count = extract_points(payload, cfg.timezone)
    panel_output_dir = _panel_output_directory(panel, cfg)
    out_start = effective_start if effective_start is not None else cfg.start
    out_end = effective_end if effective_end is not None else cfg.end
    csv_path, metadata_path = make_output_paths(
        panel_output_dir, panel.name, out_start, out_end
    )
    overwrite = bool(cfg.raw.get("output", {}).get("overwrite_existing", False))
    # B1.1: raw history is immutable once written; default is refuse overwrite.
    if csv_path.exists() and not overwrite:
        existing_hash = file_sha256(csv_path)
        return {
            "panel": panel.name,
            "status": "downloaded",
            "rows": 0,
            "csv": str(csv_path),
            "skipped_existing": True,
            "content_sha256": existing_hash,
            "immutable": True,
            "range_label": range_label,
            "invalid": 0,
        }
    csv_sha = write_csv(csv_path, rows, timezone_obj=cfg.timezone, overwrite=overwrite)

    start_s, end_s, _start_ms, _end_ms = epochs
    metadata = {
        "schema_version": 1,
        "panel_file": panel.name,
        "panel_sha256": panel.sha256,
        "collected_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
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
    }
    if bool(cfg.raw.get("output", {}).get("write_metadata", True)):
        try:
            write_metadata(metadata_path, metadata, overwrite=overwrite)
        except Exception as exc:
            # CSV remains complete; metadata failures should be visible but not discard it.
            print(f"WARNING: CSV was saved, but metadata could not be written: {exc}", file=sys.stderr)
    return {
        "panel": panel.name,
        "status": "downloaded",
        "csv": str(csv_path),
        "rows": len(rows),
        "invalid": invalid_count,
        "range_label": range_label,
    }


def collect_panel_adaptive(
    panel: PanelQueryFile,
    cfg: CollectorConfig,
    client: GrafanaClient,
) -> dict[str, Any]:
    """Try the configured range, then shorter end-anchored windows until data appears.

    Does not switch history tables. Only shrinks the clock filter. Fails only when
    every attempted window is empty or a non-empty-related error occurs.
    """
    end_inclusive = bool(cfg.raw.get("range", {}).get("end_inclusive", True))
    windows = _adaptive_windows(cfg)
    last_empty_error: ResponseExtractionError | None = None

    for index, (label, start, end) in enumerate(windows):
        epochs = _epochs_from_bounds(start, end, end_inclusive)
        body = _panel_request(panel, cfg, epochs)
        if index == 0:
            print(f"  range[{label}]: {start.isoformat()} → {end.isoformat()}")
        else:
            print(f"  adaptive retry[{label}]: {start.isoformat()} → {end.isoformat()}")
        try:
            result = collect_panel(
                panel,
                body,
                cfg,
                client,
                epochs,
                effective_start=start,
                effective_end=end,
                range_label=label,
            )
            if label != "configured":
                print(
                    f"  note: configured range was empty; kept data from window '{label}' "
                    f"({result['rows']:,} rows)"
                )
            return result
        except ResponseExtractionError as exc:
            if not _is_empty_extraction_error(exc):
                raise
            last_empty_error = exc
            print(f"  empty for window '{label}' — trying shorter range if available")
            continue

    if last_empty_error is not None:
        raise last_empty_error
    raise ResponseExtractionError("No adaptive windows produced data")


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
    parser.add_argument("--yes", action="store_true", help="Confirm every selected panel without prompts (explicit opt-in).")
    parser.add_argument("--dry-run", action="store_true", help="Validate selection and print SQL/range without contacting Grafana.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.panels:
            if "*" in args.panels and len(args.panels) != 1:
                raise ConfigurationError('Use --panel "*" alone to select every panel')
            from dataclasses import replace
            cfg = replace(cfg, panel_files=tuple(args.panels))

        paths = discover_panel_files(cfg)
        panels: list[PanelQueryFile] = []
        invalid_panel_count = 0
        for path in paths:
            try:
                panels.append(load_panel_query(path))
            except QueryConfigurationError as exc:
                invalid_panel_count += 1
                print(f"INVALID PANEL (skipped): {exc}", file=sys.stderr)
        if not panels:
            raise ConfigurationError("No valid panel query files remain after validation")

        epochs = _epochs(cfg)
        start_s, end_s, _start_ms, _end_ms = epochs
        adaptive_on = bool((cfg.raw.get("runtime") or {}).get("adaptive_range_enabled", True))
        print("=" * 78)
        print("STANDALONE HISTORY COLLECTOR")
        print("=" * 78)
        print(f"Project root : {PROJECT_ROOT}")
        print(f"Queries dir  : {cfg.query_dir}")
        print(f"Output dir   : {cfg.output_dir}")
        print(f"Timezone     : {cfg.timezone_name}")
        print(f"Start        : {cfg.start.isoformat()}")
        print(f"End          : {cfg.end.isoformat()} ({'inclusive' if cfg.raw.get('range', {}).get('end_inclusive', True) else 'exclusive'})")
        print(f"Effective SQL clock range: {start_s} .. {end_s} (epoch seconds)")
        print(f"Adaptive range fallback: {'ON' if adaptive_on else 'OFF'}")
        print(f"Valid panels : {len(panels)}")
        if invalid_panel_count:
            print(f"Invalid files skipped: {invalid_panel_count}")
        print("-" * 78)

        accepted: list[PanelQueryFile] = []
        attempts = int(cfg.raw.get("runtime", {}).get("prompt_attempts", 3))
        catalog = _series_catalog(cfg)
        total_panels = len(panels)

        print("=" * 78)
        print("HISTORY COLLECTOR — panel confirmation")
        print(f"Range : {cfg.start.isoformat()}  →  {cfg.end.isoformat()}  ({cfg.timezone_name})")
        print(f"Panels configured: {total_panels}")
        print("Each panel below requires explicit approval (y/N). Nothing downloads without your OK.")
        print("=" * 78)

        for index, panel in enumerate(panels, start=1):
            try:
                body = _panel_request(panel, cfg, epochs)
            except (QueryConfigurationError, ConfigurationError, ValueError) as exc:
                print(f"\nSKIP (cannot build request): {panel.name}: {exc}", file=sys.stderr)
                continue

            print()
            print(_panel_label(panel, catalog, index, total_panels))
            _print_sql_preview(body)
            confirmed = True if args.yes else _is_confirmed("  Download this panel history? [y/N]: ", attempts)
            if confirmed:
                accepted.append(panel)
                print("  → queued")
            else:
                print("  → skipped")

        if not accepted:
            print("No panels were approved; nothing was downloaded.")
            return 0

        if args.dry_run:
            print("\nDry-run only; no Grafana requests were sent.")
            for panel in accepted:
                print(f"  would download: {panel.name}")
            return 0

        grafana_cfg = dict(cfg.raw.get("grafana", {}))
        client = GrafanaClient(grafana_cfg)
        results: list[dict[str, Any]] = []
        continue_on_error = bool(cfg.raw.get("runtime", {}).get("continue_on_panel_error", True))
        for panel in accepted:
            print(f"\nDOWNLOADING: {panel.name}")
            try:
                result = collect_panel_adaptive(panel, cfg, client)
                results.append(result)
                label = result.get("range_label") or "configured"
                print(f"  OK [{label}]: {result['rows']:,} rows saved to {result['csv']}")
                if result.get("invalid"):
                    print(f"  Note: {result['invalid']:,} invalid time/value pair(s) were skipped.")
            except (GrafanaRequestError, ResponseExtractionError, QueryConfigurationError, OSError, ValueError) as exc:
                results.append({"panel": panel.name, "status": "failed", "error": str(exc)})
                print(f"  ERROR: {exc}", file=sys.stderr)
                if not continue_on_error:
                    print("Stopped because runtime.continue_on_panel_error is false.", file=sys.stderr)
                    break
            except Exception as exc:
                # Last-resort isolation: one panel must not crash the full batch.
                results.append({"panel": panel.name, "status": "failed", "error": f"Unexpected {type(exc).__name__}: {exc}"})
                print(f"  UNEXPECTED ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
                if not continue_on_error:
                    break

        print("\n" + "=" * 78)
        print("COLLECTION SUMMARY")
        print("=" * 78)
        for result in results:
            if result.get("status") == "downloaded":
                label = result.get("range_label") or "configured"
                print(f"SUCCESS  {result['panel']}: {result['rows']:,} rows [{label}]")
            else:
                print(f"FAILED   {result['panel']}: {result.get('error', 'unknown error')}")
        succeeded = sum(result.get("status") == "downloaded" for result in results)
        failed = sum(result.get("status") == "failed" for result in results)
        print(f"Succeeded: {succeeded} | Failed: {failed} | Output: {cfg.output_dir}")
        return 1 if failed else 0
    except KeyboardInterrupt:
        print("\nInterrupted by user. No further panels will be processed.", file=sys.stderr)
        return 130
    except (ConfigurationError, GrafanaRequestError) as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"FATAL: unexpected {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
