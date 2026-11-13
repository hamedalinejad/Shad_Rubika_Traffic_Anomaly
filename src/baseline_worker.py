"""Background worker for the interactive Baseline Studio dashboard.

All data processing stays in Python. The web dashboard launches this module as a
child process and reads atomically updated manifest/progress JSON files.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.baseline import BaselineBuilder
from src.baseline_creator import run_automatic_baseline_creator, _exclusive_creator_lock
from src.panel_context import PanelContext, list_registered_baseline_folders
from src.utils import DATA_BASELINE, DATA_HISTORICAL, DATA_RAW, DATA_REPORTS


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, default=str, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _panel_for_folder(folder: str) -> dict[str, str]:
    matches = [
        item for item in list_registered_baseline_folders(enabled_only=True)
        if item["panel_folder"].casefold() == str(folder).casefold()
    ]
    if len(matches) != 1:
        raise ValueError(f"Baseline folder {folder!r} is not a unique enabled Collector Registry folder.")
    return matches[0]


def _configured_registry() -> list[dict[str, str]]:
    """Restrict enabled Registry panels to queries explicitly selected by History Collector."""
    history_path = ROOT / "history_collector" / "config.json"
    try:
        history = json.loads(history_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read History Collector config: {exc}") from exc
    configured = {
        Path(str(value)).name.casefold()
        for value in ((history.get("source") or {}).get("panel_files") or [])
        if isinstance(value, str) and value.strip() and value != "*"
    }
    return [
        item for item in list_registered_baseline_folders(enabled_only=True)
        if item["query_file"].casefold() in configured
    ]


def _context_for_folder(folder: str) -> tuple[PanelContext, dict[str, str]]:
    panel = _panel_for_folder(folder)
    context = PanelContext(
        panel_key=panel["panel_folder"],
        series_id=panel["series_id"],
        raw_dir=DATA_RAW / panel["panel_folder"],
        historical_dir=DATA_HISTORICAL / panel["panel_folder"],
        baseline_dir=DATA_BASELINE / panel["panel_folder"],
        reports_dir=DATA_REPORTS / panel["panel_folder"],
    )
    context.ensure_output_dirs()
    return context, panel


def _emit(
    *,
    manifest_path: Path,
    progress_path: Path,
    manifest: dict[str, Any],
    stage: str,
    current_panel: str | None = None,
) -> None:
    terminal_statuses = {
        "completed": "completed",
        "completed_with_errors": "completed_with_errors",
        "stopped": "stopped",
        "cancelled": "cancelled",
        "failed": "failed",
    }
    manifest["status"] = terminal_statuses.get(stage, "running")
    manifest["stage"] = stage
    manifest["current_panel"] = current_panel
    manifest["updated_at_utc"] = _utc_now()
    panels = manifest.get("panels") or []
    completed = sum(1 for p in panels if p.get("status") == "COMPLETED")
    failed = sum(1 for p in panels if p.get("status") not in {"COMPLETED", "RUNNING", "NOT_STARTED"})
    total = int(manifest.get("expected_panels") or len(panels) or 1)
    manifest["summary"] = {
        "total_panels": total,
        "completed_panels": completed,
        "failed_panels": failed,
        "progress_percent": round((completed / total) * 100, 1) if total else 0.0,
    }
    progress = {
        "schema_version": 1,
        "run_id": manifest.get("run_id"),
        "status": manifest.get("status"),
        "stage": stage,
        "current_panel": current_panel,
        **manifest["summary"],
        "updated_at_utc": manifest["updated_at_utc"],
    }
    _write_json_atomic(progress_path, progress)
    _write_json_atomic(manifest_path, manifest)


def _run_manual(
    *,
    folder: str,
    window_days: int,
    manifest: dict[str, Any],
    manifest_path: Path,
    progress_path: Path,
    stop_file: Path,
    history_version_id: str | None = None,
) -> dict[str, Any]:
    context, panel = _context_for_folder(folder)
    history_version_dir: Path | None = None
    history_version_manifest: dict[str, Any] | None = None
    if history_version_id:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", history_version_id):
            raise ValueError("Invalid selected history version identifier.")
        history_version_dir = context.historical_dir / "versions" / history_version_id
        historical_path = history_version_dir / "historical.parquet"
        history_version_manifest = _read_json(history_version_dir / "manifest.json")
        if not history_version_manifest:
            raise FileNotFoundError(f"Selected history version manifest is missing: {history_version_dir}")
    else:
        historical_path = context.historical_parquet()
    if not historical_path.is_file() or historical_path.stat().st_size <= 0:
        raise FileNotFoundError(
            f"Prepared historical data not found for {folder}: {historical_path}. "
            "Run the automatic mode or prepare historical data first."
        )

    from src.config import MIN_SAMPLES_READY
    manifest["expected_panels"] = 1
    manifest["selected_folders"] = [folder]
    manifest["panels"] = [{
        "panel_folder": panel["panel_folder"],
        "series_id": panel["series_id"],
        "panel_title": panel["panel_title"],
        "query_file": panel["query_file"],
        "status": "RUNNING",
        "historical_file": str(historical_path.relative_to(ROOT)),
        "history_version_id": history_version_id,
    }]
    _emit(
        manifest_path=manifest_path,
        progress_path=progress_path,
        manifest=manifest,
        stage="loading_historical",
        current_panel=panel["series_id"],
    )
    if stop_file.is_file():
        raise KeyboardInterrupt("Stop requested before manual Baseline build.")

    with _exclusive_creator_lock():
        builder = BaselineBuilder(
            panel=context,
            window_days=window_days,
            min_samples=int(MIN_SAMPLES_READY),
        )
        builder.meta["pipeline_mode"] = "manual"
        builder.meta["min_samples_ready"] = int(MIN_SAMPLES_READY)
        builder.load_historical(path=historical_path)
        if history_version_manifest and history_version_dir:
            query_definition = dict(history_version_manifest.get("query_definition") or {})
            if query_definition.get("snapshot"):
                query_definition["snapshot"] = str((history_version_dir / str(query_definition["snapshot"])).relative_to(ROOT))
            collection = history_version_manifest.get("collection") if isinstance(history_version_manifest.get("collection"), dict) else {}
            prepared = history_version_manifest.get("prepared_artifacts") if isinstance(history_version_manifest.get("prepared_artifacts"), dict) else {}
            builder.meta["source_provenance"] = {
                "history_version_id": history_version_id,
                "history_manifest": str((history_version_dir / "manifest.json").relative_to(ROOT)),
                "historical_parquet": str(historical_path.relative_to(ROOT)),
                "historical_parquet_sha256": str(prepared.get("parquet_sha256") or ""),
                "raw_csv": str(collection.get("raw_csv") or ""),
                "raw_csv_sha256": str(collection.get("raw_csv_sha256") or ""),
                "raw_metadata": str(collection.get("raw_metadata") or ""),
                "raw_metadata_sha256": str(collection.get("raw_metadata_sha256") or ""),
                "query_identity": str(history_version_manifest.get("query_identity") or ""),
                "query_hash": str(query_definition.get("sha256") or ""),
                "query_definition": query_definition,
                "source_context": history_version_manifest.get("source_context") or {},
            }
        builder.apply_window()
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage="computing_baseline",
            current_panel=panel["series_id"],
        )
        frame = builder.compute_baseline()
        if frame.empty:
            raise RuntimeError("The selected historical window produced an empty Baseline.")
        ready = int(builder.meta.get("ready_slots") or 0)
        if ready <= 0:
            raise RuntimeError(
                f"No READY slots were produced with min_samples_ready={MIN_SAMPLES_READY}. "
                "The existing active Baseline was preserved."
            )
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested before Baseline publication.")
        artifact = builder.save()
        builder.print_report()

    result = {
        "panel_folder": panel["panel_folder"],
        "series_id": panel["series_id"],
        "panel_title": panel["panel_title"],
        "query_file": panel["query_file"],
        "status": "COMPLETED",
        "baseline_file": str(artifact.relative_to(ROOT)),
        "baseline_version": builder.meta.get("baseline_version"),
        "baseline_rows": int(builder.meta.get("total_slots") or len(frame)),
        "baseline_ready_slots": ready,
        "baseline_insufficient_slots": int(builder.meta.get("insufficient_slots") or 0),
        "baseline_observed_slots": int(builder.meta.get("observed_slots") or 0),
        "baseline_missing_slots": int(builder.meta.get("missing_slots") or 0),
        "baseline_slot_coverage_ratio": float(builder.meta.get("slot_coverage_ratio") or 0.0),
        "baseline_ready_coverage_ratio": float(builder.meta.get("ready_coverage_ratio") or 0.0),
        "baseline_observed_ready_ratio": float(builder.meta.get("observed_ready_ratio") or 0.0),
        "baseline_source_interval_seconds": int(builder.meta.get("source_interval_seconds") or 120),
        "baseline_expected_slots_per_day": int(builder.meta.get("expected_slots_per_day") or 720),
        "baseline_weekday_coverage": builder.meta.get("weekday_coverage") or {},
        "baseline_window_start": builder.meta.get("window_start"),
        "baseline_window_end": builder.meta.get("window_end"),
        "min_samples_ready": int(MIN_SAMPLES_READY),
        "rows_in_window": int(builder.meta.get("rows_in_window") or 0),
    }
    manifest["panels"] = [result]
    manifest["expected_panels"] = 1
    manifest["completed_panels"] = 1
    manifest["failed_panels"] = 0
    manifest["baseline_report"] = builder.meta.get("files")
    return {"status": "COMPLETED", "completed_panels": 1, "expected_panels": 1, "panels": [result]}


def run_worker(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = run_dir / "manifest.json"
    progress_path = run_dir / "progress.json"
    history_progress_path = run_dir / "history_progress.json"
    history_manifest_path = run_dir / "history_manifest.json"
    stop_file = Path(args.stop_file).resolve() if args.stop_file else run_dir / "stop.request"

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_dir.name,
        "status": "starting",
        "mode": args.mode,
        "target_folder": args.folder,
        "window_days": args.window_days,
        "min_samples_ready": None,
        "started_at_utc": _utc_now(),
        "process_id": os.getpid(),
        "expected_panels": 0,
        "completed_panels": 0,
        "failed_panels": 0,
        "current_stage": "starting",
        "current_panel": None,
        "panels": [],
        "errors": [],
        "storage": {"run_directory": str(run_dir)},
    }
    _write_json_atomic(manifest_path, manifest)
    _write_json_atomic(progress_path, {
        "schema_version": 1,
        "run_id": run_dir.name,
        "status": "starting",
        "stage": "starting",
        "current_panel": None,
        "progress_percent": 0,
        "updated_at_utc": _utc_now(),
    })

    try:
        from src.config import MIN_SAMPLES_READY
        manifest["min_samples_ready"] = int(MIN_SAMPLES_READY)
        _write_json_atomic(manifest_path, manifest)

        if args.mode == "manual":
            if not args.folder:
                raise ValueError("manual mode requires --folder")
            result = _run_manual(
                folder=args.folder,
                window_days=args.window_days,
                manifest=manifest,
                manifest_path=manifest_path,
                progress_path=progress_path,
                stop_file=stop_file,
                history_version_id=args.history_version_id,
            )
            manifest["status"] = result["status"]
            manifest["stage"] = "completed"
            manifest["panels"] = result["panels"]
            manifest["expected_panels"] = result["expected_panels"]
            manifest["completed_panels"] = result["completed_panels"]
            manifest["failed_panels"] = 0
        else:
            registry = _configured_registry()
            if args.mode == "automatic_all":
                selected: list[str] | None = None
                expected = registry
            elif args.mode == "automatic_new":
                expected = [
                    item for item in registry
                    if item["series_id"].upper().startswith("DCN_")
                    or item["query_file"].casefold().startswith("dcn_")
                ]
                selected = [item["panel_folder"] for item in expected]
            elif args.mode == "automatic_selected":
                if not args.folder:
                    raise ValueError("automatic_selected mode requires --folder")
                selected = [args.folder]
                expected = [_panel_for_folder(args.folder)]
            else:
                raise ValueError(f"Unsupported Baseline worker mode: {args.mode}")

            if not expected:
                raise RuntimeError("No enabled Collector Registry panels match the selected automatic mode.")

            manifest["selected_folders"] = [item["panel_folder"] for item in expected]
            manifest["expected_panels"] = len(expected)
            manifest["source"] = {
                "enabled_registry_panels": len(registry),
                "target_panels": len(expected),
                "new_dcn_panels": sum(
                    1 for item in expected
                    if item["series_id"].upper().startswith("DCN_")
                    or item["query_file"].casefold().startswith("dcn_")
                ),
            }
            _emit(
                manifest_path=manifest_path,
                progress_path=progress_path,
                manifest=manifest,
                stage="starting_automatic_creator",
            )

            def progress_callback(report: dict[str, Any], stage: str, current_panel: str | None) -> None:
                manifest["baseline_creator_run_id"] = report.get("run_id")
                manifest["current_stage"] = stage
                manifest["current_panel"] = current_panel
                manifest["expected_panels"] = int(report.get("expected_panels") or len(expected))
                manifest["completed_panels"] = int(report.get("completed_panels") or 0)
                manifest["failed_panels"] = int(report.get("failed_panels") or 0)
                manifest["panels"] = list(report.get("panels") or [])
                manifest["download_range"] = report.get("download_range")
                manifest["baseline_window"] = report.get("baseline_window")
                manifest["collector_exit_code"] = report.get("collector_exit_code")
                manifest["history_progress"] = _read_json(history_progress_path)
                manifest["history_manifest_path"] = str(history_manifest_path)
                _emit(
                    manifest_path=manifest_path,
                    progress_path=progress_path,
                    manifest=manifest,
                    stage=stage,
                    current_panel=current_panel,
                )

            result = run_automatic_baseline_creator(
                selected_folders=selected,
                baseline_window_days=args.window_days,
                history_progress_path=history_progress_path,
                history_manifest_path=history_manifest_path,
                stop_file=stop_file,
                progress_callback=progress_callback,
            )
            result_status = str(result.get("status") or "FAILED").upper()
            manifest["status"] = (
                "completed" if result_status == "COMPLETED"
                else (
                    "stopped" if result_status == "INTERRUPTED"
                    else ("failed" if result_status == "FAILED" else "completed_with_errors")
                )
            )
            manifest["baseline_creator_report"] = result
            manifest["panels"] = list(result.get("panels") or manifest.get("panels") or [])
            manifest["expected_panels"] = int(result.get("expected_panels") or len(expected))
            manifest["completed_panels"] = int(result.get("completed_panels") or 0)
            manifest["failed_panels"] = int(result.get("failed_panels") or 0)

        manifest["finished_at_utc"] = _utc_now()
        terminal_stage = str(manifest.get("status") or "failed")
        manifest["current_stage"] = terminal_stage
        manifest["current_panel"] = None
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage=terminal_stage,
        )
        return 0 if manifest["status"] == "completed" else (130 if manifest["status"] == "stopped" else 1)
    except KeyboardInterrupt:
        manifest["status"] = "cancelled"
        manifest["fatal_error"] = "Worker interrupted by operator."
        manifest["finished_at_utc"] = _utc_now()
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage="cancelled",
        )
        return 130
    except Exception as exc:
        manifest["status"] = "failed"
        manifest["fatal_error"] = f"{type(exc).__name__}: {exc}"
        manifest["traceback"] = traceback.format_exc(limit=12)
        manifest["finished_at_utc"] = _utc_now()
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage="failed",
        )
        print(manifest["fatal_error"], file=sys.stderr)
        traceback.print_exc()
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="TrafficWatch Baseline Studio worker")
    parser.add_argument("--mode", required=True, choices=[
        "manual", "automatic_selected", "automatic_all", "automatic_new"
    ])
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--folder", default=None)
    parser.add_argument("--history-version", dest="history_version_id", default=None)
    parser.add_argument("--window-days", type=int, required=True)
    parser.add_argument("--stop-file", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    return run_worker(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
