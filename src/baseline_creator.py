"""Semi-automatic multi-panel Baseline Creator.

Downloads active panels from 2026-01-01 through the current local time, prepares
each panel independently, fixes its 2-minute grid, fills only 1–2-point gaps,
validates the history, and builds a baseline from the last 120 days of actual
data. Folder names come from Core's explicit baseline.panel_map.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from history_collector.config import (
    DEFAULT_CONFIG as HISTORY_CONFIG_PATH,
    load_config as load_history_config,
    resolve_timezone,
)
from history_collector.query_loader import discover_panel_files
from history_collector.runner import main as run_history_collector
from history_collector.storage import make_output_paths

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

    if not isinstance(panel_map, dict) or not panel_map:
        raise RuntimeError("core.json baseline.panel_map is missing or empty.")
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
        if not (queries_dir / query_file).is_file():
            raise FileNotFoundError(f"Panel query file not found: {queries_dir / query_file}")

        seen_series.add(series_id)
        seen_folders.add(folder.casefold())
        specs.append({
            "query_file": query_file,
            "series_id": series_id,
            "panel_folder": folder,
            "panel_title": str(meta.get("panel_title") or series_id),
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
    """Prevent overlapping automatic runs from racing on shared panel files."""
    lock_path = ROOT_DIR / "data" / "runtime" / "baseline_creator.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    payload = {
        "pid": os.getpid(),
        "token": token,
        "started_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        try:
            existing = json.loads(lock_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
        raise RuntimeError(
            "Another automatic Baseline Creator run is active, or a stale lock remains. "
            f"Lock: {lock_path}; PID: {existing.get('pid', 'unknown')}. "
            "Verify that this process is no longer running before removing the lock file manually."
        ) from exc

    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        os.write(descriptor, body)
        os.fsync(descriptor)
    except Exception:
        try:
            os.unlink(lock_path)
        except OSError:
            pass
        raise
    finally:
        os.close(descriptor)

    try:
        yield
    finally:
        try:
            current = json.loads(lock_path.read_text(encoding="utf-8"))
            if current.get("token") == token:
                lock_path.unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError, AttributeError):
            logger.warning("Automatic Baseline Creator lock could not be safely removed: %s", lock_path)

def _run_automatic_baseline_creator_locked() -> dict[str, Any]:
    """Run the complete automatic download → prepare → baseline workflow."""
    started_utc = datetime.now(timezone.utc)
    run_id = started_utc.strftime("%Y%m%d_%H%M%S")
    report_dir = DATA_REPORTS / "baseline_creator"
    versioned_report = report_dir / f"run_{run_id}.json"
    latest_report = report_dir / "latest.json"

    history_raw = _read_json(HISTORY_CONFIG_PATH)
    core_raw = _read_json(CONFIG_DIR / "core.json")
    specs = _build_panel_specs(history_raw, core_raw)

    timezone_name = str(history_raw.get("timezone") or "Asia/Tehran")
    local_timezone = resolve_timezone(timezone_name)
    requested_end = datetime.now(local_timezone).isoformat(timespec="seconds")

    # Use an ephemeral config so a manual Historical Collector configuration is
    # never overwritten by an automatic run.
    automatic_config = json.loads(json.dumps(history_raw))
    automatic_config.setdefault("range", {})
    automatic_config["range"].update({
        "start": START_DATETIME,
        "end": requested_end,
        "end_inclusive": True,
    })
    automatic_config.setdefault("source", {})
    automatic_config["source"]["panel_files"] = [item["query_file"] for item in specs]
    automatic_config.setdefault("output", {})
    automatic_config["output"]["directory"] = "data/raw"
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
            "start": START_DATETIME,
            "requested_end": requested_end,
            "end_semantics": "inclusive; actual coverage ends at the latest timestamp returned by Grafana",
        },
        "baseline_window": {
            "days": AUTO_BASELINE_WINDOW_DAYS,
            "semantics": "last 120 x 24 hours ending at each panel's latest valid historical timestamp",
        },
        "expected_panels": len(specs),
        "collector_exit_code": None,
        "completed_panels": 0,
        "failed_panels": 0,
        "panels": [],
    }
    _save_run_report(report, versioned_report, latest_report)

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
        expected_outputs: dict[str, tuple[Path, Path]] = {}
        for spec in specs:
            query_file = spec["query_file"]
            panel = discovered.get(query_file)
            if panel is None:
                raise RuntimeError(f"Collector did not resolve active query {query_file}.")
            raw_panel_dir = (
                collector_cfg.output_dir / automatic_config["output"]["panel_subdirectories"][query_file]
            )
            expected_outputs[query_file] = make_output_paths(
                raw_panel_dir, query_file, collector_cfg.start, collector_cfg.end
            )

        print("=" * 78)
        print("AUTOMATIC BASELINE CREATOR")
        print("=" * 78)
        print(f"Panels             : {len(specs)}")
        print(f"Raw history start  : {START_DATETIME} ({timezone_name})")
        print(f"Requested end      : {requested_end}")
        print(f"Baseline window    : last {AUTO_BASELINE_WINDOW_DAYS} days per panel")
        print("Output folders     : data/raw/{Core panel_map folder}")
        print("=" * 78)
        print("[1/4] Downloading all active panels from Grafana...")

        collector_exit_code = run_history_collector([
            "--config", str(temp_config_path),
            "--yes",
        ])
        report["collector_exit_code"] = int(collector_exit_code)

        print()
        print("[2/4] Preparing, fixing the time grid, and applying bounded gap fill...")
        for index, spec in enumerate(specs, start=1):
            query_file = spec["query_file"]
            csv_path, metadata_path = expected_outputs[query_file]
            panel_result: dict[str, Any] = {
                "series_id": spec["series_id"],
                "panel_title": spec["panel_title"],
                "panel_folder": spec["panel_folder"],
                "query_file": query_file,
                "raw_csv": _relative(csv_path),
                "metadata_file": _relative(metadata_path),
                "status": "FAILED",
            }

            try:
                if not csv_path.is_file() or csv_path.stat().st_size <= 0:
                    panel_result["stage"] = "collection"
                    panel_result["error"] = (
                        "Historical Collector did not produce a non-empty CSV for this panel."
                    )
                    report["panels"].append(panel_result)
                    report["failed_panels"] = sum(
                        item["status"] != "COMPLETED" for item in report["panels"]
                    )
                    _save_run_report(report, versioned_report, latest_report)
                    print(f"  [{index}/{len(specs)}] FAILED collection: {spec['series_id']}")
                    continue

                metadata: dict[str, Any] = {}
                if metadata_path.is_file():
                    try:
                        metadata = _read_json(metadata_path)
                    except Exception as exc:
                        panel_result["metadata_warning"] = str(exc)
                panel_result["downloaded_rows"] = int(metadata.get("row_count") or 0)

                context = _make_panel_context(spec)
                context.ensure_output_dirs()
                preparer = HistoricalDataPreparer(panel=context)

                # Option 1 — all collected data from Jan 1 through this panel's
                # own latest timestamp, without asking for dates.
                historical_path = preparer.run_full_pipeline(
                    input_files=[csv_path],
                    start_date=START_DATE,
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
                preparer.fill_gaps(method="linear", max_missing_points=2)

                # Validation is a guard before writing/replacing the baseline.
                # Large gaps are informational and remain intentionally untouched.
                validation = preparer.validate_for_baseline()
                panel_result["validation_status"] = validation.get("status")
                panel_result["remaining_gaps"] = len(validation.get("remaining_gaps") or [])
                if validation.get("status") == "NOT_READY":
                    raise RuntimeError(
                        "Historical validation returned NOT_READY; baseline was not replaced."
                    )

                print(
                    f"  [{index}/{len(specs)}] Building {AUTO_BASELINE_WINDOW_DAYS}-day baseline: "
                    f"{spec['series_id']}"
                )
                builder = BaselineBuilder(
                    panel=context,
                    window_days=AUTO_BASELINE_WINDOW_DAYS,
                )
                # Preflight the table before replacing the active production
                # baseline. An empty or all-INSUFFICIENT table must not displace
                # an existing usable baseline.
                builder.load_historical()
                builder.apply_window()
                baseline_frame = builder.compute_baseline()
                if baseline_frame.empty:
                    raise RuntimeError(
                        "The 120-day window produced an empty baseline; existing baseline was preserved."
                    )
                if int(builder.meta.get("ready_slots") or 0) <= 0:
                    raise RuntimeError(
                        "The 120-day window has no READY weekday/slot groups; existing baseline was preserved."
                    )
                baseline_path = builder.save()
                builder.print_report()
                panel_result["baseline_file"] = _relative(baseline_path)
                panel_result["baseline_rows"] = int(builder.meta.get("total_slots") or 0)
                panel_result["baseline_ready_slots"] = int(builder.meta.get("ready_slots") or 0)
                panel_result["baseline_insufficient_slots"] = int(
                    builder.meta.get("insufficient_slots") or 0
                )
                panel_result["baseline_window_start"] = builder.meta.get("window_start")
                panel_result["baseline_window_end"] = builder.meta.get("window_end")
                panel_result["baseline_version"] = builder.meta.get("baseline_version")
                panel_result["status"] = "COMPLETED"
                report["completed_panels"] += 1
                print(f"  [{index}/{len(specs)}] COMPLETED: {spec['series_id']}")
            except Exception as exc:
                panel_result["stage"] = panel_result.get("stage") or "prepare_or_baseline"
                panel_result["error"] = f"{type(exc).__name__}: {exc}"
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

        print()
        print("[3/4] Writing final run summary...")
        report["status"] = (
            "COMPLETED" if report["completed_panels"] == report["expected_panels"]
            else ("PARTIAL" if report["completed_panels"] else "FAILED")
        )
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        report["summary"] = {
            "expected_panels": report["expected_panels"],
            "completed_panels": report["completed_panels"],
            "failed_panels": report["failed_panels"],
            "collector_exit_code": report["collector_exit_code"],
        }
        _save_run_report(report, versioned_report, latest_report)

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

def run_automatic_baseline_creator() -> dict[str, Any]:
    """Run the automatic workflow under an exclusive process-level lock."""
    with _exclusive_creator_lock():
        return _run_automatic_baseline_creator_locked()
