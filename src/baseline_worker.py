"""Background worker for the interactive Baseline Studio dashboard.

All data processing stays in Python. The web dashboard launches this module as a
child process and reads atomically updated manifest/progress JSON files.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import shutil
import subprocess
import sys
import traceback
import threading
import time
import uuid
from contextlib import closing, nullcontext
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _configure_stdio_utf8() -> None:
    """Make worker logs safe for Unicode text on Windows and redirected streams."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except (OSError, ValueError):
                # Keep the worker operational if a non-standard stream cannot
                # be reconfigured; the launcher also sets PYTHONIOENCODING.
                pass


_configure_stdio_utf8()

ROOT = Path(__file__).resolve().parents[1]
_MANIFEST_LOCK = threading.RLock()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.baseline import BaselineBuilder
from src.baseline_creator import (
    _exclusive_creator_lock,
    _publish_historical_version,
    _load_creator_settings,
)
from src.panel_context import PanelContext, list_registered_baseline_folders
from src.utils import DATA_HISTORICAL, DATA_REPORTS


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Atomically publish worker state, tolerating transient Windows file locks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # A PID-only name collides when separate worker processes publish the same
    # state file. A UUID also makes stale temporary files harmless.
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, default=str, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        # Windows can temporarily deny replacement while antivirus, indexing,
        # or a concurrent reader has the destination open without delete-share.
        # Retry only the replace operation; the fully flushed temp file remains
        # intact and readers never observe a partially written JSON document.
        last_error: PermissionError | None = None
        for attempt in range(8):
            try:
                os.replace(temporary, path)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                if attempt == 7:
                    break
                time.sleep(min(0.05 * (2 ** attempt), 0.8))
        if last_error is not None:
            raise PermissionError(
                f"Could not publish {path.name} after 8 attempts; the destination "
                "is still locked by another process. Close tools that may hold "
                "the report file open and retry."
            ) from last_error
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


def _formula_v4_minimum_history_days() -> int:
    """Return the shared minimum derived from reference, calibration and replay windows."""
    from collector_v4.baseline_source import formula_v4_minimum_history_days

    baseline = _read_json(ROOT / "config" / "baseline.json") or {}
    formula = ((baseline.get("algorithm") or {}).get("formula_v3") or {})
    return formula_v4_minimum_history_days(formula)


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


def _history_output_root() -> Path:
    """Resolve the one canonical raw-History store configured for History Collector."""
    config = _read_json(ROOT / "history_collector" / "config.json")
    if not isinstance(config, dict):
        raise RuntimeError("History Collector configuration is unavailable.")
    output = config.get("output") if isinstance(config.get("output"), dict) else {}
    raw = Path(str(output.get("directory") or "raw_collector")).expanduser()
    return raw.resolve() if raw.is_absolute() else (ROOT / raw).resolve()


def _context_for_folder(folder: str) -> tuple[PanelContext, dict[str, str]]:
    panel = _panel_for_folder(folder)
    core_config_path = ROOT / "config" / "core.json"
    try:
        core_config = json.loads(core_config_path.read_text(encoding="utf-8-sig"))
        baseline_config = core_config.get("baseline") if isinstance(core_config, dict) else None
        baseline_root_value = baseline_config.get("root") if isinstance(baseline_config, dict) else None
        if not isinstance(baseline_root_value, str) or not baseline_root_value.strip():
            raise ValueError("core.baseline.root must be a non-empty path")
        baseline_root = Path(baseline_root_value).expanduser()
        if not baseline_root.is_absolute():
            baseline_root = ROOT / baseline_root
        baseline_root = baseline_root.resolve()
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"Cannot resolve configured Core Baseline root: {exc}") from exc

    context = PanelContext(
        panel_key=panel["panel_folder"],
        series_id=panel["series_id"],
        # Raw files are resolved by _raw_history_source from the selected
        # History run manifest; this is only the canonical History store root.
        raw_dir=_history_output_root(),
        historical_dir=DATA_HISTORICAL / panel["panel_folder"],
        baseline_dir=baseline_root / panel["panel_folder"],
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
    with _MANIFEST_LOCK:
        terminal_statuses = {
            "completed": "completed",
            "completed_with_errors": "completed_with_errors",
            "stopped": "stopped",
            "cancelled": "cancelled",
            "failed": "failed",
            "waiting_for_initial_backfill": "waiting_for_initial_backfill",
        }
        manifest["status"] = terminal_statuses.get(stage, "running")
        manifest["stage"] = stage
        manifest["current_panel"] = current_panel
        manifest["updated_at_utc"] = _utc_now()
        panels = manifest.get("panels") or []
        completed = sum(1 for p in panels if p.get("status") == "COMPLETED")
        failed = sum(1 for p in panels if p.get("status") not in {"COMPLETED", "RUNNING", "NOT_STARTED", "STOPPED"})
        total = int(manifest.get("expected_panels") or len(panels) or 1)
        manifest["summary"] = {
            "total_panels": total,
            "completed_panels": completed,
            "failed_panels": failed,
            "progress_percent": round((min(total, completed + failed) / total) * 100, 1) if total else 0.0,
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
        # Keep a compact, separate analysis trail for Baseline/Replay lifecycle
        # decisions. This is diagnostic only and never participates in readiness
        # or publication decisions.
        stage_key = str(stage or "").casefold()
        if (
            stage in terminal_statuses
            or "baseline" in stage_key
            or "snapshot" in stage_key
            or "formula_v4" in stage_key
            or "failed" in stage_key
            or "error" in stage_key
        ):
            try:
                from core.model_analysis_telemetry import get_model_analysis_telemetry
                get_model_analysis_telemetry(ROOT).record_baseline_event(
                    stage,
                    manifest,
                    current_panel=current_panel,
                )
            except Exception:
                pass


def _provenance_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return str(resolved.relative_to(ROOT))
    except ValueError:
        return str(resolved)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _formula_v4_replay_launcher_identity(
    replay_script: Path,
    command: list[str],
) -> dict[str, Any]:
    """Describe the exact deployed worker and Replay entrypoint for each run.

    This is deliberately recorded in the run diagnostics. It makes a stale
    dashboard process or a deployment to the wrong project root distinguishable
    from a genuine Formula V4 Replay failure.
    """
    worker_path = Path(__file__).resolve()
    replay_exists = replay_script.is_file()
    try:
        worker_sha256 = _sha256_file(worker_path)
    except OSError:
        worker_sha256 = None
    try:
        replay_sha256 = _sha256_file(replay_script) if replay_exists else None
    except OSError:
        replay_sha256 = None
    return {
        "launcher_strategy": "absolute_script_path",
        "project_root": str(ROOT),
        "working_directory": str(ROOT),
        "baseline_worker_path": str(worker_path),
        "baseline_worker_sha256": worker_sha256,
        "python_executable": sys.executable,
        "python_version": sys.version,
        "command": command,
        "replay_script_path": str(replay_script),
        "replay_script_exists": replay_exists,
        "replay_script_sha256": replay_sha256,
        "scripts_package_init_exists": (ROOT / "scripts" / "__init__.py").is_file(),
        "src_package_init_exists": (ROOT / "src" / "__init__.py").is_file(),
    }


def _run_formula_v4_profile_replay(
    run_dir: Path,
    stop_file: Path,
    snapshots_by_series: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Run paired profile selection in two isolated series processes.

    Replay is CPU-bound and the two series are independent until the final
    paired acceptance/apply gate. Running one child process per series uses two
    CPU cores without changing the paired decision or allowing a partial config
    update. Each child is read-only with respect to config and source data.
    """
    required_series = ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC")
    minimum_history_days = _formula_v4_minimum_history_days()
    output_dir = (run_dir / "formula_v4_replay").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshot_index_path = run_dir / "formula_v4_snapshot_index.json"
    snapshot_index: dict[str, Any] = {"schema_version": 1, "series": {}}
    for series_id in required_series:
        snapshot = snapshots_by_series.get(series_id)
        if not isinstance(snapshot, dict):
            raise RuntimeError(f"Baseline Studio immutable snapshot is missing for {series_id}.")
        manifest_path = Path(str(snapshot.get("manifest_path") or "")).resolve()
        parquet_path = Path(str(snapshot.get("parquet_path") or "")).resolve()
        manifest_path.relative_to(run_dir.resolve())
        parquet_path.relative_to(run_dir.resolve())
        snapshot_manifest = _read_json(manifest_path)
        if not isinstance(snapshot_manifest, dict):
            raise RuntimeError(f"{series_id} snapshot manifest is missing or invalid.")
        if (
            snapshot_manifest.get("artifact_type") != "collector_v4_read_only_snapshot"
            or str(snapshot_manifest.get("series_id") or "") != series_id
            or str(snapshot_manifest.get("snapshot_parquet_sha256") or "").casefold()
                != _sha256_file(parquet_path).casefold()
        ):
            raise RuntimeError(f"{series_id} snapshot identity or Parquet checksum is invalid.")
        snapshot_index["series"][series_id] = {
            "manifest_file": _provenance_path(manifest_path),
            "manifest_sha256": _sha256_file(manifest_path),
            "parquet_file": _provenance_path(parquet_path),
            "parquet_sha256": str(snapshot_manifest["snapshot_parquet_sha256"]),
        }
    _write_json_atomic(snapshot_index_path, snapshot_index)
    snapshot_index_argument = os.path.relpath(snapshot_index_path, ROOT).replace(os.sep, "/")
    replay_script = (ROOT / "scripts" / "replay_formula_v4.py").resolve()
    replay_started_at = _utc_now()
    replay_started_monotonic = time.monotonic()
    diagnostics_path = output_dir / "formula_v4_replay_launcher_diagnostics.json"

    if not replay_script.is_file():
        error = (
            "Formula V4 Replay entrypoint is missing from this deployment: "
            f"{replay_script}. Deploy scripts/replay_formula_v4.py into the "
            "same project root as src/baseline_worker.py."
        )
        _write_json_atomic(diagnostics_path, {
            **_formula_v4_replay_launcher_identity(replay_script, []),
            "status": "ERROR",
            "started_at_utc": replay_started_at,
            "finished_at_utc": _utc_now(),
            "duration_seconds": round(time.monotonic() - replay_started_monotonic, 3),
            "error": error,
        })
        return {
            "status": "ERROR",
            "selection_applied": False,
            "minimum_history_days": minimum_history_days,
            "diagnostics_file": _provenance_path(diagnostics_path),
            "error": error,
        }

    child_specs: dict[str, dict[str, Any]] = {}
    for series_id in required_series:
        child_dir = output_dir / "workers" / series_id.casefold()
        child_dir.mkdir(parents=True, exist_ok=True)
        child_output_argument = os.path.relpath(child_dir, ROOT).replace(os.sep, "/")
        command = [
            sys.executable,
            str(replay_script),
            "--series-id", series_id,
            "--output-dir", child_output_argument,
            "--snapshot-manifest", snapshot_index_argument,
        ]
        child_specs[series_id] = {
            "output_dir": child_dir,
            "command": command,
        }

    if stop_file.is_file():
        raise KeyboardInterrupt("Stop requested before Formula V4 profile Replay.")

    def run_child(series_id: str) -> dict[str, Any]:
        spec = child_specs[series_id]
        started = time.monotonic()
        try:
            completed = subprocess.run(
                spec["command"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except OSError as exc:
            return {
                "series_id": series_id,
                "command": spec["command"],
                "process_exit_code": -1,
                "duration_seconds": round(time.monotonic() - started, 3),
                "report_path": None,
                "report": None,
                "csv_path": None,
                "stdout_tail": "",
                "stderr_tail": f"Could not start Replay child: {type(exc).__name__}: {exc}",
            }
        child_dir: Path = spec["output_dir"]
        reports = sorted(
            child_dir.glob("formula_v4_replay_*.json"),
            key=lambda item: item.stat().st_mtime_ns,
            reverse=True,
        )
        report_path = reports[0] if reports else None
        child_report = _read_json(report_path) if report_path else None
        csv_files = sorted(
            child_dir.glob("formula_v4_replay_*.csv"),
            key=lambda item: item.stat().st_mtime_ns,
            reverse=True,
        )
        return {
            "series_id": series_id,
            "command": spec["command"],
            "process_exit_code": int(completed.returncode),
            "duration_seconds": round(time.monotonic() - started, 3),
            "report_path": report_path,
            "report": child_report,
            "csv_path": csv_files[0] if csv_files else None,
            "stdout_tail": completed.stdout[-6000:] if completed.stdout else "",
            "stderr_tail": completed.stderr[-6000:] if completed.stderr else "",
        }

    child_results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="formula-v4-replay-series") as executor:
        futures = {
            executor.submit(run_child, series_id): series_id
            for series_id in required_series
        }
        for future in as_completed(futures):
            series_id = futures[future]
            child_results[series_id] = future.result()

    child_runs = [child_results[series_id] for series_id in required_series]
    if stop_file.is_file():
        # Never apply profiles after the operator requested Stop, even if both
        # read-only child replays happened to finish at nearly the same time.
        raise KeyboardInterrupt("Stop requested after Formula V4 paired profile Replay.")
    child_failures: list[str] = []
    for result in child_runs:
        series_id = result["series_id"]
        child_report = result.get("report")
        if result["process_exit_code"] != 0:
            child_failures.append(
                f"{series_id}: Replay process exited with code {result['process_exit_code']}."
            )
        if not isinstance(child_report, dict):
            child_failures.append(
                f"{series_id}: Replay did not produce a readable JSON report."
            )
        elif not isinstance((child_report.get("series") or {}).get(series_id), dict):
            child_failures.append(
                f"{series_id}: Replay JSON does not contain its requested series result."
            )

    launcher_diagnostics = {
        **_formula_v4_replay_launcher_identity(
            replay_script, child_specs[required_series[0]]["command"]
        ),
        "launcher_strategy": "parallel_per_series_absolute_script_path",
        "status": "PROCESS_ERROR" if child_failures else "COMPLETED",
        "started_at_utc": replay_started_at,
        "finished_at_utc": _utc_now(),
        "duration_seconds": round(time.monotonic() - replay_started_monotonic, 3),
        "snapshot_index": _provenance_path(snapshot_index_path),
        "max_parallel_series": 2,
        "process_exit_code": next(
            (item["process_exit_code"] for item in child_runs if item["process_exit_code"] != 0),
            0,
        ),
        "stdout_tail": "\n".join(
            f"[{item['series_id']}]\n{item['stdout_tail']}" for item in child_runs
        )[-12000:],
        "stderr_tail": "\n".join(
            f"[{item['series_id']}]\n{item['stderr_tail']}" for item in child_runs
        )[-12000:],
        "child_runs": [
            {
                "series_id": result["series_id"],
                "command": result["command"],
                "process_exit_code": result["process_exit_code"],
                "duration_seconds": result["duration_seconds"],
                "report_file": (
                    _provenance_path(result["report_path"])
                    if result.get("report_path") else None
                ),
                "csv_file": (
                    _provenance_path(result["csv_path"])
                    if result.get("csv_path") else None
                ),
                "stdout_tail": result["stdout_tail"],
                "stderr_tail": result["stderr_tail"],
            }
            for result in child_runs
        ],
        "errors": child_failures,
    }

    if child_failures:
        _write_json_atomic(diagnostics_path, launcher_diagnostics)
        stdout_tail = "\n".join(
            f"[{item['series_id']}]\n{item['stdout_tail']}" for item in child_runs
        )
        stderr_tail = "\n".join(
            f"[{item['series_id']}]\n{item['stderr_tail']}" for item in child_runs
        )
        error = "Formula V4 paired Replay failed: " + " ".join(child_failures)
        return {
            "status": "ERROR",
            "selection_applied": False,
            "minimum_history_days": minimum_history_days,
            "process_exit_code": next(
                (item["process_exit_code"] for item in child_runs if item["process_exit_code"] != 0),
                1,
            ),
            "duration_seconds": launcher_diagnostics["duration_seconds"],
            "diagnostics_file": _provenance_path(diagnostics_path),
            "stdout_tail": stdout_tail[-12000:],
            "stderr_tail": stderr_tail[-12000:],
            "error": error + ("\n" + stderr_tail[-4000:] if stderr_tail else ""),
        }

    first_report = child_results[required_series[0]]["report"]
    report: dict[str, Any] = {
        **first_report,
        "series": {
            series_id: child_results[series_id]["report"]["series"][series_id]
            for series_id in required_series
        },
        "selection_applied": False,
        "applied_series": [],
        "parallel_execution": {
            "strategy": "one_process_per_series",
            "max_workers": 2,
            "child_runs": [
                {
                    "series_id": result["series_id"],
                    "duration_seconds": result["duration_seconds"],
                    "report_file": (
                        _provenance_path(result["report_path"])
                        if result.get("report_path") else None
                    ),
                }
                for result in child_runs
            ],
        },
    }
    report["generated_at_utc"] = _utc_now()

    # Merge the two per-series CSVs for the existing report/catalog contract.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    merged_csv_path = output_dir / f"formula_v4_replay_{stamp}.csv"
    wrote_header = False
    merged_header: list[str] | None = None
    with merged_csv_path.open("w", encoding="utf-8-sig", newline="") as output_handle:
        writer = csv.writer(output_handle)
        for result in child_runs:
            csv_path = result.get("csv_path")
            if not isinstance(csv_path, Path) or not csv_path.is_file():
                continue
            with csv_path.open("r", encoding="utf-8-sig", newline="") as input_handle:
                reader = csv.reader(input_handle)
                header = next(reader, None)
                if header is None:
                    continue
                if merged_header is None:
                    merged_header = header
                    writer.writerow(header)
                    wrote_header = True
                elif header != merged_header:
                    raise RuntimeError(
                        f"Formula V4 per-series Replay CSV schemas differ for {result['series_id']}."
                    )
                writer.writerows(reader)
    if not wrote_header:
        merged_csv_path.unlink(missing_ok=True)
        merged_csv_value = None
    else:
        merged_csv_value = _provenance_path(merged_csv_path)
    report["csv_file"] = merged_csv_value

    # Keep the paired apply gate in the parent. Neither child can update only
    # one profile while the other series is still running or has failed.
    from collector_v4.baseline_source import load_v4_registry
    from scripts.replay_formula_v4 import validate_profile_apply_readiness

    registry = load_v4_registry(ROOT)
    apply_failures = validate_profile_apply_readiness(
        list(required_series), set(registry), report["series"]
    )
    if apply_failures:
        report["selection_applied"] = False
        report["apply_blocked"] = True
        report["apply_blocked_reasons"] = apply_failures
    else:
        baseline_path = ROOT / "config" / "baseline.json"
        baseline_cfg = _read_json(baseline_path)
        if not isinstance(baseline_cfg, dict):
            raise RuntimeError("Cannot re-read config/baseline.json for paired profile apply.")
        algorithm_cfg = baseline_cfg.setdefault("algorithm", {})
        formula_cfg = algorithm_cfg.setdefault("formula_v3", {})
        current_profiles = dict(formula_cfg.get("level_profiles") or {})
        profiles_to_apply = {
            series_id: report["series"][series_id]["selected_profile"]
            for series_id in required_series
        }
        formula_cfg["level_profiles"] = {**current_profiles, **profiles_to_apply}
        backup = baseline_path.with_suffix(".json.bak")
        shutil.copy2(baseline_path, backup)
        _write_json_atomic(baseline_path, baseline_cfg)
        report["selection_applied"] = True
        report["backup_config"] = str(backup)
        report["applied_series"] = sorted(profiles_to_apply)

    json_path = output_dir / f"formula_v4_replay_{stamp}.json"
    _write_json_atomic(json_path, report)
    launcher_diagnostics["report_file"] = _provenance_path(json_path)
    launcher_diagnostics["csv_file"] = merged_csv_value
    _write_json_atomic(diagnostics_path, launcher_diagnostics)

    summaries: dict[str, dict[str, Any]] = {}
    for series_id in required_series:
        item = report["series"].get(series_id) or {}
        profile = item.get("selected_profile") if isinstance(item.get("selected_profile"), dict) else {}
        acceptance = item.get("replay_acceptance") if isinstance(item.get("replay_acceptance"), dict) else {}
        validation = profile.get("validation_score") if isinstance(profile.get("validation_score"), dict) else {}
        reference_basis = item.get("active_core_baseline") if isinstance(item.get("active_core_baseline"), dict) else {}
        summaries[series_id] = {
            "status": item.get("status"),
            "reference_basis": reference_basis.get("reference_source") or reference_basis.get("status"),
            "reference_coverage_ratio": reference_basis.get("coverage_ratio"),
            "selection_reference_coverage_ratio": reference_basis.get("selection_reference_coverage_ratio"),
            "holdout_reference_coverage_ratio": reference_basis.get("holdout_reference_coverage_ratio"),
            "decision": item.get("decision"),
            "selected_level_window_hours": profile.get("level_window_hours"),
            "stress_guardrails_passed": acceptance.get("passed") is True,
            "selection_score_28d": validation.get("selection_score_28d"),
            "holdout_score_7d": validation.get("holdout_score_7d"),
            "history_span_days": item.get("history_span_days"),
            "required_context_days": item.get("required_context_days"),
            "replay_failures": acceptance.get("failures") or [],
        }

    applied_series = set(report.get("applied_series") or [])
    all_series_passed = all(
        summaries[series_id]["status"] == "REPLAY_COMPLETED"
        and summaries[series_id]["stress_guardrails_passed"] is True
        and summaries[series_id]["selected_level_window_hours"] is not None
        for series_id in required_series
    )
    selection_applied = (
        report.get("selection_applied") is True
        and set(required_series).issubset(applied_series)
        and all_series_passed
    )
    replay_duration_seconds = round(time.monotonic() - replay_started_monotonic, 3)
    stdout_tail = "\n".join(
        f"[{item['series_id']}]\n{item['stdout_tail']}" for item in child_runs
    )
    stderr_tail = "\n".join(
        f"[{item['series_id']}]\n{item['stderr_tail']}" for item in child_runs
    )
    return {
        "status": "APPLIED" if selection_applied else "BLOCKED",
        "selection_applied": selection_applied,
        "minimum_history_days": minimum_history_days,
        "history_context_days": int(report.get("history_days") or 100),
        "selection_days": int(report.get("selection_days") or 28),
        "holdout_days": int(report.get("holdout_days") or 7),
        "report_file": _provenance_path(json_path),
        "csv_file": merged_csv_value,
        "applied_series": sorted(applied_series),
        "series": summaries,
        "apply_blocked_reasons": report.get("apply_blocked_reasons") or [],
        "process_exit_code": 0,
        "duration_seconds": replay_duration_seconds,
        "diagnostics_file": _provenance_path(diagnostics_path),
        "stdout_tail": stdout_tail[-12000:],
        "stderr_tail": stderr_tail[-12000:],
        "reason": None if selection_applied else (
            "The paired profile Replay completed, but at least one series did not pass all acceptance gates. "
            "The existing profile configuration was preserved."
        ),
    }


def _prepare_formula_v4_live_checkpoints(
    candidate_artifacts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Warm and verify Formula V4 Live, reusing verified just-built artifacts when possible."""
    import sys as _sys

    dashboard_path = str(ROOT / "web-dashboard")
    if dashboard_path not in _sys.path:
        _sys.path.insert(0, dashboard_path)

    from collector_v4.baseline_source import (
        load_v4_registry,
        read_graph_points,
        read_graph_revision_token,
        formula_v4_model_config_sha256,
    )
    from dashboard_api import web_dashboard_live_formula_v3 as live_engine

    required_series = ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC")
    registry = load_v4_registry(ROOT)
    baseline_config = _read_json(ROOT / "config" / "baseline.json") or {}
    formula_cfg = (
        (baseline_config.get("algorithm") or {}).get("formula_v3") or {}
    )
    formula_config_sha256 = formula_v4_model_config_sha256(formula_cfg)

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    requested: dict[str, list[int]] = {}
    requested_last_slots: dict[str, int] = {}
    current_revision_tokens: dict[str, str | None] = {}
    source_audits: dict[str, dict[str, Any]] = {}
    for series_id in required_series:
        graph = registry.get(series_id)
        if graph is None:
            raise RuntimeError(f"{series_id} is missing from Collector V4 Registry.")
        rows, audit = read_graph_points(
            graph,
            project_root=ROOT,
            lower_ms=now_ms - 6 * 60 * 60 * 1000,
            upper_ms=now_ms,
            now_ms=now_ms,
        )
        latest_by_slot: dict[int, dict[str, Any]] = {}
        for point in rows:
            slot = int(point["baseline_slot_timestamp_ms"])
            previous = latest_by_slot.get(slot)
            if previous is None or int(point["timestamp_ms"]) >= int(previous["timestamp_ms"]):
                latest_by_slot[slot] = point
        selected = sorted(
            latest_by_slot.values(),
            key=lambda item: int(item["timestamp_ms"]),
        )[-180:]
        if not selected:
            raise RuntimeError(
                f"{series_id} has no model-eligible observations in the latest six-hour window; "
                "a Live Checkpoint cannot be prepared from an empty or stale view."
            )
        requested[series_id] = [int(point["timestamp_ms"]) for point in selected]
        requested_last_slots[series_id] = max(
            int(point["baseline_slot_timestamp_ms"]) for point in selected
        )
        current_revision_tokens[series_id] = read_graph_revision_token(
            graph, project_root=ROOT
        )
        source_audits[series_id] = audit

    if candidate_artifacts:
        live_items = live_engine.build_live_formula_v3_shadow(
            requested, ROOT, candidate_artifacts=candidate_artifacts
        )
    else:
        live_items = live_engine.build_live_formula_v3_shadow(requested, ROOT)
    cache_path = ROOT / "data" / "baseline" / "formula_v3_live_cache.sqlite"
    if not cache_path.is_file():
        raise RuntimeError("Formula V4 Live evaluator returned without creating its derived cache.")

    summaries: dict[str, dict[str, Any]] = {}
    for series_id in required_series:
        item = live_items.get(series_id) if isinstance(live_items, dict) else None
        if not isinstance(item, dict):
            item = {}
        points = item.get("points") if isinstance(item.get("points"), list) else []
        ready_points = sum(
            1 for point in points
            if isinstance(point, dict) and str(point.get("status") or "").upper() == "READY"
        )
        visual_points = sum(
            1 for point in points
            if isinstance(point, dict)
            and _finite_number(point.get("base"))
            and _finite_number(point.get("expected"))
        )
        calibrated_band_points = sum(
            1 for point in points
            if isinstance(point, dict)
            and all(_finite_number(point.get(key)) for key in (
                "lower_50", "upper_50", "lower_80", "upper_80", "lower_95", "upper_95"
            ))
        )
        requested_points = len(requested[series_id])
        matched_points = len(points)
        formula_meta = item.get("formula_v3") if isinstance(item.get("formula_v3"), dict) else {}
        diagnostics = formula_meta.get("diagnostics") if isinstance(formula_meta.get("diagnostics"), dict) else {}
        source_feed_status = str(diagnostics.get("source_feed_status") or "UNKNOWN").upper()
        requested_view_feed_scope = str(diagnostics.get("requested_view_feed_scope") or "UNKNOWN").upper()
        # Refresh the cheap revision token after the model build. The model's
        # own snapshot revision remains authoritative for checkpoint integrity;
        # this second token only tells us whether Collector appended afterward.
        try:
            current_revision = read_graph_revision_token(
                registry[series_id], project_root=ROOT
            )
        except Exception:
            current_revision = current_revision_tokens.get(series_id)
        model_source_audit = (
            item.get("collector_v4_source_audit")
            if isinstance(item.get("collector_v4_source_audit"), dict)
            else source_audits[series_id]
        )
        try:
            with closing(sqlite3.connect(str(cache_path), timeout=30.0)) as connection:
                checkpoint = connection.execute(
                    """SELECT schema_version,model_revision,config_signature,
                              source_revision,last_timestamp_ms,diagnostics_json,updated_at_utc
                       FROM formula_v4_live_checkpoint WHERE series_id=?""",
                    (series_id,),
                ).fetchone()
                cached = connection.execute(
                    """SELECT fingerprint,diagnostics_json,updated_at_utc
                       FROM formula_v3_live_cache WHERE series_id=?""",
                    (series_id,),
                ).fetchone()
        except sqlite3.Error as exc:
            raise RuntimeError(
                f"Cannot inspect persisted Formula V4 state for {series_id}: {exc}"
            ) from exc

        checkpoint_diagnostics: dict[str, Any] = {}
        cache_diagnostics: dict[str, Any] = {}
        try:
            if checkpoint:
                parsed = json.loads(checkpoint[5] or "{}")
                checkpoint_diagnostics = parsed if isinstance(parsed, dict) else {}
            if cached:
                parsed = json.loads(cached[1] or "{}")
                cache_diagnostics = parsed if isinstance(parsed, dict) else {}
        except (TypeError, json.JSONDecodeError):
            checkpoint_diagnostics = {}
            cache_diagnostics = {}

        expected_config_signature = diagnostics.get("checkpoint_config_signature")
        # The Collector can append rows while the 91-day causal model is being built.
        # The pre-build token above is therefore not necessarily the revision
        # that the engine actually read and persisted. Validate against the
        # exact immutable source snapshot recorded by the engine/checkpoint.
        model_source_revision = str(
            diagnostics.get("checkpoint_source_revision")
            or diagnostics.get("collector_v4_revision_token")
            or ""
        )
        checkpoint_source_revision = str(checkpoint[3]) if checkpoint else ""
        expected_model_revision = getattr(live_engine, "_CACHE_MODEL_REVISION", None)
        expected_checkpoint_schema = getattr(live_engine, "_CHECKPOINT_SCHEMA_VERSION", None)
        expected_latest_slot = requested_last_slots[series_id]
        expected_algorithm_revision = getattr(
            live_engine, "_FORMULA_ALGORITHM_REVISION", None
        )

        checkpoint_signature_valid = bool(
            checkpoint
            and model_source_revision
            and expected_config_signature
            and str(checkpoint[2]) == str(expected_config_signature)
            and checkpoint_source_revision == model_source_revision
            and str(diagnostics.get("collector_v4_revision_token") or model_source_revision) == model_source_revision
            and int(checkpoint[0]) == int(expected_checkpoint_schema)
            and int(checkpoint[1]) == int(expected_model_revision)
            and int(checkpoint[4]) == int(expected_latest_slot)
            and str(diagnostics.get("formula_config_sha256") or "") == formula_config_sha256
            and str(diagnostics.get("algorithm_revision") or "") == str(expected_algorithm_revision)
            and str(checkpoint_diagnostics.get("checkpoint_config_signature") or "") == str(expected_config_signature)
            and str(checkpoint_diagnostics.get("checkpoint_source_revision") or "") == model_source_revision
            and int(checkpoint_diagnostics.get("checkpoint_model_revision") or -1) == int(expected_model_revision)
            and int(checkpoint_diagnostics.get("checkpoint_schema_version") or -1) == int(expected_checkpoint_schema)
            and int(checkpoint_diagnostics.get("latest_input_timestamp_ms") or 0) == int(expected_latest_slot)
        )
        cache_signature_valid = bool(
            cached
            and checkpoint_signature_valid
            and str(cache_diagnostics.get("live_cache_fingerprint") or "") == str(cached[0])
            and str(cache_diagnostics.get("checkpoint_config_signature") or "") == str(expected_config_signature)
            and str(cache_diagnostics.get("checkpoint_source_revision") or "") == model_source_revision
            and str(cache_diagnostics.get("formula_config_sha256") or "") == formula_config_sha256
            and str(cache_diagnostics.get("algorithm_revision") or "") == str(expected_algorithm_revision)
        )

        checkpoint_persisted = checkpoint_signature_valid
        cache_persisted = cache_signature_valid
        current_slot_match = bool(
            checkpoint and int(checkpoint[4]) == int(expected_latest_slot)
        )
        # The Shad/Rubika operator view is a visual comparison of observed
        # telemetry against the historical seasonal curve. It must not be
        # blocked by optional alert/calibration readiness: a point is visually
        # usable when both its causal seasonal Base and Expected are finite.
        # Feed freshness remains a separate dashboard status and never changes
        # the historical curve itself.
        complete_visual = (
            visual_points == requested_points
            and matched_points == requested_points
            and current_slot_match
            and checkpoint_persisted
            and cache_persisted
            and model_source_revision
        )
        summaries[series_id] = {
            "status": (
                "VISUAL_READY" if complete_visual
                else "SOURCE_REVISION_UNAVAILABLE" if not model_source_revision
                else "CHECKPOINT_SIGNATURE_MISMATCH" if not checkpoint_signature_valid
                else "CACHE_SIGNATURE_MISMATCH" if not cache_signature_valid
                else "PARTIAL_VISUAL" if visual_points > 0
                else "WARMUP" if matched_points > 0
                else "FAILED"
            ),
            "engine_status": item.get("status"),
            "source": item.get("source"),
            "source_feed_status": source_feed_status,
            "source_feed_age_seconds": diagnostics.get("source_feed_age_seconds"),
            "source_feed_limit_seconds": diagnostics.get("source_feed_limit_seconds"),
            "requested_view_feed_scope": requested_view_feed_scope,
            "ready_points": ready_points,
            "visual_points": visual_points,
            "calibrated_band_points": calibrated_band_points,
            "rows_with_reference": diagnostics.get("rows_with_reference"),
            "rows_with_level": diagnostics.get("rows_with_level"),
            "rows_calibration_warmup": diagnostics.get("rows_calibration_warmup"),
            "rows_insufficient_reference": diagnostics.get("rows_insufficient_reference"),
            "rows_insufficient_level": diagnostics.get("rows_insufficient_level"),
            "level_candidates": diagnostics.get("level_candidates"),
            "level_admission_rejected": diagnostics.get("level_admission_rejected"),
            "level_staleness_ms_max": diagnostics.get("level_staleness_ms_max"),
            "level_staleness_limit_ms": diagnostics.get("level_staleness_limit_ms"),
            "last_level_update_timestamp_ms": diagnostics.get("last_level_update_timestamp_ms"),
            "calibration_effective_n_median": diagnostics.get("calibration_effective_n_median"),
            "calibration_primary_count_median": diagnostics.get("calibration_primary_count_median"),
            "calibration_secondary_count_median": diagnostics.get("calibration_secondary_count_median"),
            "calibration_sample_count_median": diagnostics.get("calibration_sample_count_median"),
            "calibration_source_counts": diagnostics.get("calibration_source_counts"),
            "effective_level_parameters": diagnostics.get("effective_level_parameters"),
            "matched_points": matched_points,
            "requested_points": requested_points,
            "requested_latest_slot_ms": expected_latest_slot,
            "checkpoint_persisted": checkpoint_persisted,
            "checkpoint_signature_valid": checkpoint_signature_valid,
            "checkpoint_schema_version": int(checkpoint[0]) if checkpoint else None,
            "checkpoint_model_revision": int(checkpoint[1]) if checkpoint else None,
            "checkpoint_config_signature": checkpoint[2] if checkpoint else None,
            "checkpoint_source_revision": checkpoint[3] if checkpoint else None,
            "model_source_revision": model_source_revision or None,
            "source_revision_advanced_during_build": bool(
                current_revision and model_source_revision and current_revision != model_source_revision
            ),
            "checkpoint_last_timestamp_ms": int(checkpoint[4]) if checkpoint else None,
            "checkpoint_updated_at_utc": checkpoint[6] if checkpoint else None,
            "cache_persisted": cache_persisted,
            "cache_signature_valid": cache_signature_valid,
            "cache_fingerprint": cached[0] if cached else None,
            "cache_updated_at_utc": cached[2] if cached else None,
            "algorithm_revision": diagnostics.get("algorithm_revision"),
            "formula_config_sha256": diagnostics.get("formula_config_sha256"),
            "current_source_revision": current_revision,
            "history_context_rows": item.get("historical_context_rows") or item.get("collector_v4_rows"),
            "source_audit": model_source_audit,
            "reason": (
                item.get("reason")
                or (
                    "The Collector logical source revision is unavailable."
                    if not model_source_revision
                    else "The persisted Checkpoint does not match the exact model input snapshot, Config, model version or latest slot."
                    if not checkpoint_signature_valid
                    else "The persisted Live Cache does not match the current Checkpoint fingerprint and signatures."
                    if not cache_signature_valid
                    else "The full visible window does not yet have finite seasonal Base and Expected values."
                    if visual_points != requested_points or matched_points != requested_points
                    else None
                )
            ),
        }

    prepared = all(item.get("status") == "VISUAL_READY" for item in summaries.values())
    checkpoints_exist = all(
        item.get("checkpoint_persisted") and item.get("cache_persisted")
        for item in summaries.values()
    )
    return {
        "status": "PREPARED_FOR_VISUALS" if prepared else ("PARTIALLY_PREPARED" if checkpoints_exist else "FAILED"),
        "readiness_scope": "VISUAL_BASELINE_ONLY",
        "prepared_at_utc": _utc_now(),
        "cache_file": str(cache_path.relative_to(ROOT)),
        "window": "latest 180 canonical observations per graph (up to six hours)",
        "formula_config_sha256": formula_config_sha256,
        "series": summaries,
    }


def _raw_history_source(
    *,
    folder: str,
    panel: dict[str, str],
    date: str,
    run_id: str,
) -> dict[str, Any]:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise ValueError("Invalid raw History Collector run identifier.")
    try:
        parsed_date = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("Invalid raw History Collector calendar date.") from exc
    if parsed_date.isoformat() != date:
        raise ValueError("Invalid raw History Collector calendar date.")

    history_config_path = ROOT / "history_collector" / "config.json"
    history_config = _read_json(history_config_path)
    if not isinstance(history_config, dict):
        raise ValueError("History Collector configuration is unreadable.")
    output_value = str((history_config.get("output") or {}).get("directory") or "raw_collector")
    configured_root = Path(output_value).expanduser()
    configured_root = (
        (ROOT / configured_root).resolve()
        if not configured_root.is_absolute()
        else configured_root.resolve()
    )
    canonical_history_root = (ROOT / "raw_collector").resolve()
    if configured_root != canonical_history_root:
        raise ValueError(
            "History Collector output.directory must resolve to the canonical "
            f"raw_collector folder: {canonical_history_root}"
        )
    candidate_roots = [canonical_history_root]
    seen_roots: set[str] = set()
    run_dir: Path | None = None
    manifest_path: Path | None = None
    collection_manifest: dict[str, Any] | None = None
    for output_root in candidate_roots:
        root_key = os.path.normcase(str(output_root))
        if root_key in seen_roots:
            continue
        seen_roots.add(root_key)
        candidate_run = (output_root / date / run_id).resolve()
        try:
            candidate_run.relative_to(output_root)
        except ValueError:
            continue
        candidate_manifest = candidate_run / "collection_manifest.json"
        candidate_data = _read_json(candidate_manifest)
        if candidate_data and str(candidate_data.get("run_id") or "") == run_id:
            run_dir = candidate_run
            manifest_path = candidate_manifest
            collection_manifest = candidate_data
            break
    if run_dir is None or manifest_path is None or collection_manifest is None:
        raise FileNotFoundError(
            "Selected Raw History run was not found under the configured or supported "
            f"legacy storage roots ({date}/{run_id})."
        )
    if str(collection_manifest.get("run_id") or "") != run_id:
        raise ValueError("History Collector manifest run_id does not match the selected run.")
    if str(collection_manifest.get("status") or "").casefold() not in {"completed", "completed_with_errors"}:
        raise ValueError("Only completed History Collector runs can be used to build a Baseline.")

    matches = [
        item for item in (collection_manifest.get("panels") or [])
        if isinstance(item, dict)
        and str(item.get("series_id") or "").casefold() == str(panel["series_id"]).casefold()
        and str(item.get("panel_file") or "").casefold() == str(panel["query_file"]).casefold()
        and str(item.get("status") or "").casefold() == "downloaded"
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Selected History run must contain exactly one successfully downloaded entry for "
            f"{panel['series_id']} ({panel['query_file']}); found {len(matches)}."
        )
    record = matches[0]
    csv_value = Path(str(record.get("csv") or "")).expanduser()
    csv_path = (
        (run_dir / csv_value).resolve()
        if not csv_value.is_absolute()
        else csv_value.resolve()
    )
    try:
        csv_path.relative_to(run_dir)
    except ValueError as exc:
        raise ValueError("The selected raw CSV path is outside its immutable History run.") from exc
    if not csv_path.is_file() or csv_path.stat().st_size <= 0:
        raise FileNotFoundError(f"Raw History CSV is missing or empty: {csv_path}")

    # Raw CSV alone is not a trusted source. Require the immutable sidecar and
    # cross-check it against both the run manifest and the actual bytes before
    # allowing the manual Baseline path to consume the file.
    expected_sidecar = csv_path.with_name(csv_path.stem + ".metadata.json")
    metadata_value = record.get("metadata_file")
    if not isinstance(metadata_value, str) or not metadata_value.strip():
        raise ValueError("The selected History record has no metadata sidecar; it cannot be used for Baseline creation.")
    metadata_value_path = Path(metadata_value).expanduser()
    metadata_path = (
        (run_dir / metadata_value_path).resolve()
        if not metadata_value_path.is_absolute()
        else metadata_value_path.resolve()
    )
    try:
        metadata_path.relative_to(run_dir)
    except ValueError as exc:
        raise ValueError("The selected raw metadata path is outside its immutable History run.") from exc
    if metadata_path != expected_sidecar or not metadata_path.is_file() or metadata_path.stat().st_size <= 0:
        raise FileNotFoundError("The selected History metadata sidecar is missing or does not match its CSV.")

    metadata = _read_json(metadata_path)
    if not metadata:
        raise ValueError("Raw History metadata sidecar is unreadable or is not a JSON object.")
    actual_csv_hash = _sha256_file(csv_path)
    expected_csv_hash = str(record.get("content_sha256") or "").strip()
    expected_panel_hash = str(record.get("panel_file_sha256") or "").strip()
    source_config = history_config.get("source") if isinstance(history_config.get("source"), dict) else {}
    query_dir = Path(str(source_config.get("queries_dir") or "config/queries")).expanduser()
    query_dir = (ROOT / query_dir).resolve() if not query_dir.is_absolute() else query_dir.resolve()
    query_path = (query_dir / str(panel["query_file"])).resolve()
    try:
        query_path.relative_to(query_dir)
    except ValueError as exc:
        raise ValueError("Current query definition resolves outside the configured queries directory.") from exc
    if not query_path.is_file():
        raise FileNotFoundError(f"Current query definition is missing: {query_path}")
    current_query_hash = _sha256_file(query_path)
    # Older History manifests hashed decoded UTF-8 text (BOM removed and
    # platform newlines normalized). Accept that legacy identity only when
    # the current query's normalized content is otherwise unchanged.
    try:
        legacy_query_hash = hashlib.sha256(
            query_path.read_text(encoding="utf-8-sig").encode("utf-8")
        ).hexdigest()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Cannot read current query definition: {exc}") from exc
    query_definition_matches = expected_panel_hash.casefold() in {
        current_query_hash.casefold(),
        legacy_query_hash.casefold(),
    }
    panel_context = metadata.get("panel_context") if isinstance(metadata.get("panel_context"), dict) else {}
    expected_source_interval = int(panel.get("source_interval_seconds") or 120)
    metadata_source_interval = panel_context.get("source_interval_seconds")
    metadata_range = metadata.get("range") if isinstance(metadata.get("range"), dict) else {}
    raw_row_count = metadata.get("row_count")
    raw_record_rows = record.get("rows")
    if (
        isinstance(raw_row_count, bool)
        or not isinstance(raw_row_count, int)
        or isinstance(raw_record_rows, bool)
        or not isinstance(raw_record_rows, int)
    ):
        raise ValueError("Raw History row count is missing or invalid.")
    row_count = raw_row_count
    record_rows = raw_record_rows
    try:
        from history_collector.storage import RAW_EXTRACT_SCHEMA_VERSION
        expected_schema = int(RAW_EXTRACT_SCHEMA_VERSION)
    except Exception as exc:
        raise RuntimeError(f"Cannot resolve the current raw History schema version: {exc}") from exc

    checks = {
        "manifest CSV checksum": bool(expected_csv_hash) and expected_csv_hash.casefold() == actual_csv_hash.casefold(),
        "metadata CSV checksum": str(metadata.get("content_sha256") or "").casefold() == actual_csv_hash.casefold(),
        "manifest query checksum": bool(expected_panel_hash) and str(metadata.get("panel_sha256") or "").casefold() == expected_panel_hash.casefold(),
        "current query definition": bool(expected_panel_hash) and query_definition_matches,
        "query filename": str(metadata.get("panel_file") or "").casefold() == str(panel["query_file"]).casefold(),
        "series identity": str(panel_context.get("series_id") or "").casefold() == str(panel["series_id"]).casefold(),
        "query identity": (
            (not str(record.get("query_identity") or "").strip()
             or str(record.get("query_identity") or "").strip() == str(panel.get("query_identity") or panel["query_file"]).strip())
            and (not str(panel_context.get("query_identity") or "").strip()
                 or str(panel_context.get("query_identity") or "").strip() == str(panel.get("query_identity") or panel["query_file"]).strip())
        ),
        "source interval": (
            expected_source_interval > 0
            and (metadata_source_interval is None or int(metadata_source_interval) == expected_source_interval)
        ),
        "CSV filename": str(metadata.get("csv_file") or "") == csv_path.name,
        "row count": row_count > 0 and row_count == record_rows,
        "immutable marker": metadata.get("immutable") is True,
        "extractor schema": metadata.get("extractor_schema_version") == expected_schema,
        "request provenance": isinstance(metadata.get("request_sql_sha256"), list) and bool(metadata.get("request_sql_sha256")),
        "time range": (
            bool(metadata_range.get("start_local"))
            and bool(metadata_range.get("end_local"))
            and bool(metadata_range.get("timezone"))
            and str(metadata_range.get("timezone")) == str(history_config.get("timezone") or "Asia/Tehran")
        ),
        "single query ref": (
            isinstance(panel_context.get("query_ref_ids"), list)
            and len([value for value in panel_context.get("query_ref_ids") if str(value).strip()]) == 1
        ),
        "single output series": len({str(value).strip() for value in (metadata.get("series_names") or []) if str(value).strip()}) == 1,
    }
    failed_checks = [name for name, passed in checks.items() if not passed]
    if failed_checks:
        raise ValueError(
            "Selected raw History artifact failed integrity/provenance validation: "
            + ", ".join(failed_checks)
        )

    return {
        "date": date,
        "run_id": run_id,
        "run_directory": str(run_dir),
        "collection_manifest": str(manifest_path),
        "collection_manifest_sha256": _sha256_file(manifest_path),
        "collection_manifest_data": collection_manifest,
        "record": record,
        "raw_metadata_data": metadata,
        "query_path": str(query_path),
        "query_sha256": current_query_hash,
        "source_interval_seconds": expected_source_interval,
        "raw_csv": str(csv_path),
        "raw_csv_sha256": actual_csv_hash,
        "raw_metadata": str(metadata_path),
        "raw_metadata_sha256": _sha256_file(metadata_path),
        "collection_started_at_utc": collection_manifest.get("started_at_utc"),
        "collection_completed_at_utc": collection_manifest.get("completed_at_utc"),
    }

def _run_manual(
    *,
    folder: str,
    window_days: int,
    manifest: dict[str, Any],
    manifest_path: Path,
    progress_path: Path,
    stop_file: Path,
    history_version_id: str | None = None,
    raw_history_date: str | None = None,
    raw_history_run_id: str | None = None,
    total_panels: int = 1,
    pipeline_mode: str = "manual",
    min_samples_ready: int = 3,
    creator_lock_held: bool = False,
    collector_v4_source: bool = False,
    collector_v4_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    panel_started = time.perf_counter()
    if isinstance(total_panels, bool) or not isinstance(total_panels, int) or total_panels < 1:
        raise ValueError("total_panels must be a positive integer.")
    if stop_file.is_file():
        raise KeyboardInterrupt("Stop requested before the current Baseline panel started.")
    context, panel = _context_for_folder(folder)
    history_version_dir: Path | None = None
    history_version_manifest: dict[str, Any] | None = None
    raw_source: dict[str, Any] | None = None
    source_provenance: dict[str, Any] | None = None
    published_history_version_id: str | None = None

    if collector_v4_source:
        if not isinstance(collector_v4_snapshot, dict):
            raise RuntimeError(
                "Collector V4 Baseline build requires the immutable snapshot captured "
                "before profile Replay; an independent post-Replay read is not permitted."
            )
        manifest_file = Path(str(collector_v4_snapshot.get("manifest_path") or "")).resolve()
        parquet_file = Path(str(collector_v4_snapshot.get("parquet_path") or "")).resolve()
        manifest_file.relative_to(ROOT)
        parquet_file.relative_to(ROOT)
        snapshot_manifest = _read_json(manifest_file)
        if (
            not isinstance(snapshot_manifest, dict)
            or snapshot_manifest.get("artifact_type") != "collector_v4_read_only_snapshot"
            or str(snapshot_manifest.get("series_id") or "").casefold() != str(panel["series_id"]).casefold()
            or str(snapshot_manifest.get("snapshot_parquet_sha256") or "").casefold()
                != _sha256_file(parquet_file).casefold()
        ):
            raise RuntimeError(
                f"Collector V4 snapshot identity or integrity validation failed for {panel['series_id']}."
            )
        historical_path = parquet_file
        source_provenance = {
            "source_type": "collector_v4_sqlite_snapshot",
            "data_version_id": snapshot_manifest["data_version_id"],
            "snapshot_manifest": str(manifest_file.relative_to(ROOT)),
            "snapshot_manifest_sha256": _sha256_file(manifest_file),
            "snapshot_parquet": str(historical_path.relative_to(ROOT)),
            "snapshot_parquet_sha256": snapshot_manifest["snapshot_parquet_sha256"],
            "source_audit": snapshot_manifest,
            "raw_sqlite_unchanged": True,
            "shared_with_formula_v4_profile_replay": True,
        }
    elif raw_history_date or raw_history_run_id:
        if history_version_id:
            raise ValueError("Select either a prepared-history snapshot or a raw History Collector run, not both.")
        if not raw_history_date or not raw_history_run_id:
            raise ValueError("Both raw History run date and run ID are required.")
        raw_source = _raw_history_source(
            folder=folder,
            panel=panel,
            date=raw_history_date,
            run_id=raw_history_run_id,
        )
        run_preparation_root = manifest_path.parent / "raw_history_preparation" / folder
        preparation_context = PanelContext(
            panel_key=panel["panel_folder"],
            series_id=panel["series_id"],
            raw_dir=run_preparation_root / "source",
            historical_dir=run_preparation_root / "historical",
            baseline_dir=run_preparation_root / "baseline",
            reports_dir=run_preparation_root / "reports",
        )
        preparation_context.ensure_output_dirs()
        from src.prepare_historical import HistoricalDataPreparer

        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage="preparing_selected_raw_history",
            current_panel=panel["series_id"],
        )
        preparer = HistoricalDataPreparer(
            panel=preparation_context,
            stop_file=stop_file,
        )
        prepared_path = preparer.run_full_pipeline(
            input_files=[Path(raw_source["raw_csv"])],
            interactive_range=False,
        )
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after raw-history preparation.")
        creator_settings = _load_creator_settings()
        preparer.fix_time_anomalies()
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after Baseline slot mapping.")
        preparer.fill_gaps(
            method="linear",
            max_missing_points=int(creator_settings["max_fill_missing_points"]),
        )
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after historical gap processing.")
        validation = preparer.validate_for_baseline()
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after historical validation.")
        failed_critical = [
            check for check in (validation.get("checks") or [])
            if isinstance(check, dict) and check.get("critical") and not check.get("ok")
        ]
        if failed_critical:
            names = ", ".join(str(check.get("name") or "unknown") for check in failed_critical[:8])
            raise RuntimeError(
                "Selected raw History data failed critical Baseline validation: " + names
            )
        if not prepared_path.is_file() or prepared_path.stat().st_size <= 0:
            raise RuntimeError("Historical preparation did not produce a non-empty Parquet snapshot.")
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested before prepared-history snapshot publication.")
        history_version = _publish_historical_version(
            context=context,
            run_id=str(manifest.get("run_id") or ""),
            spec=panel,
            historical_path=prepared_path,
            historical_csv_path=preparation_context.historical_csv(),
            raw_csv=Path(raw_source["raw_csv"]),
            raw_metadata_path=Path(raw_source["raw_metadata"]),
            raw_metadata=raw_source["raw_metadata_data"],
            collection_manifest=raw_source["collection_manifest_data"],
            collection_manifest_path=Path(raw_source["collection_manifest"]),
            validation=validation,
            preparer=preparer,
            settings=creator_settings,
            query_hash=str(raw_source["query_sha256"]),
            query_file_path=Path(raw_source["query_path"]),
            activate_history=False,
            stop_file=stop_file,
        )
        published_history_version_id = str(history_version["history_version_id"])
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after prepared-history snapshot publication.")
        historical_path = (
            context.historical_dir
            / "versions"
            / published_history_version_id
            / "historical.parquet"
        )
        source_provenance = {
            **history_version,
            "source_type": "raw_history_collector_run",
            "query_definition": {
                "file": panel["query_file"],
                "sha256": str(raw_source["query_sha256"]),
                "snapshot": history_version["query_definition_snapshot"],
                "snapshot_sha256": history_version["query_definition_snapshot_sha256"],
                "request_sql_sha256": list(raw_source["raw_metadata_data"].get("request_sql_sha256") or []),
                "panel_definition_sha256": str(raw_source["raw_metadata_data"].get("panel_sha256") or ""),
            },
            "source_context": {
                "dashboard_uid": panel.get("dashboard_uid") or "",
                "dashboard_url": panel.get("dashboard_url") or "",
                "panel_id": panel.get("panel_id") or "",
                "itemid": panel.get("itemid") or "",
                "datasource_uid": panel.get("datasource_uid") or "",
                "datasource_type": panel.get("datasource_type") or "",
                "source_dataset": panel.get("source_dataset") or "",
                "source_table": panel.get("source_table") or "",
            },
            "baseline_window_days": window_days,
            "baseline_timezone": str(
                (raw_source["raw_metadata_data"].get("range") or {}).get("timezone") or "Asia/Tehran"
            ),
        }
    elif history_version_id:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", history_version_id):
            raise ValueError("Invalid selected history version identifier.")
        versions_root = (context.historical_dir / "versions").resolve()
        try:
            versions_root.relative_to(context.historical_dir.resolve())
        except ValueError as exc:
            raise ValueError("Prepared-history versions directory resolves outside its panel folder.") from exc
        history_version_dir = (versions_root / history_version_id).resolve()
        try:
            history_version_dir.relative_to(versions_root)
        except ValueError as exc:
            raise ValueError("Selected prepared-history version resolves outside the versions directory.") from exc
        historical_path = history_version_dir / "historical.parquet"
        history_version_manifest = _read_json(history_version_dir / "manifest.json")
        if not history_version_manifest:
            raise FileNotFoundError(f"Selected history version manifest is missing: {history_version_dir}")
        if str(history_version_manifest.get("history_version_id") or "") != history_version_id:
            raise ValueError("Selected history version manifest ID does not match the requested version.")
        if str(history_version_manifest.get("series_id") or "").casefold() != str(panel["series_id"]).casefold():
            raise ValueError("Selected history version belongs to a different Series ID.")
        if str(history_version_manifest.get("panel_folder") or "").casefold() != str(panel["panel_folder"]).casefold():
            raise ValueError("Selected history version belongs to a different Baseline folder.")
        quality_manifest = history_version_manifest.get("quality") if isinstance(history_version_manifest.get("quality"), dict) else {}
        validation_status = str(quality_manifest.get("validation_status") or "").upper()
        if validation_status and validation_status not in {"READY_FOR_BASELINE", "READY_WITH_WARNINGS"}:
            raise ValueError(f"Selected prepared-history version is not Baseline-ready: {validation_status}.")
        manifest_schema = int(history_version_manifest.get("schema_version") or 1)
        version_source_interval = history_version_manifest.get("source_interval_seconds")
        if (
            version_source_interval is not None
            and int(version_source_interval) != int(panel.get("source_interval_seconds") or 120)
        ):
            raise ValueError("Selected prepared-history version was created with a different source sampling cadence.")

        historical_path = historical_path.resolve()
        try:
            historical_path.relative_to(history_version_dir.resolve())
        except ValueError as exc:
            raise ValueError("Selected prepared-history artifact resolves outside its immutable version directory.") from exc
        prepared = history_version_manifest.get("prepared_artifacts") if isinstance(history_version_manifest.get("prepared_artifacts"), dict) else {}
        expected_parquet_hash = str(prepared.get("parquet_sha256") or "").strip()
        if not historical_path.is_file() or historical_path.stat().st_size <= 0:
            raise FileNotFoundError(f"Selected prepared-history Parquet is missing or empty: {historical_path}")
        if not expected_parquet_hash or _sha256_file(historical_path).casefold() != expected_parquet_hash.casefold():
            raise ValueError("Selected prepared-history Parquet failed its SHA-256 integrity check.")

        query_definition = dict(history_version_manifest.get("query_definition") or {})
        snapshot_value = str(query_definition.get("snapshot") or "").strip()
        if manifest_schema >= 2 and not snapshot_value:
            raise ValueError("Schema-v2 prepared-history manifest is missing its query-definition snapshot.")
        if snapshot_value:
            snapshot_path = (history_version_dir / snapshot_value).resolve()
            try:
                snapshot_path.relative_to(history_version_dir.resolve())
            except ValueError as exc:
                raise ValueError("Selected history query snapshot resolves outside its immutable version directory.") from exc
            expected_snapshot_hash = str(query_definition.get("snapshot_sha256") or "").strip()
            expected_query_hash = str(query_definition.get("sha256") or "").strip()
            if (
                not snapshot_path.is_file()
                or not expected_snapshot_hash
                or not expected_query_hash
                or _sha256_file(snapshot_path).casefold() != expected_snapshot_hash.casefold()
                or (expected_query_hash and expected_snapshot_hash.casefold() != expected_query_hash.casefold())
            ):
                raise ValueError("Selected history query-definition snapshot failed its integrity check.")
            query_definition["snapshot"] = _provenance_path(snapshot_path)
        collection = history_version_manifest.get("collection") if isinstance(history_version_manifest.get("collection"), dict) else {}
        source_provenance = {
            "source_type": "prepared_history_version",
            "history_version_id": history_version_id,
            "source_interval_seconds": int(version_source_interval or panel.get("source_interval_seconds") or 120),
            "history_manifest": str((history_version_dir / "manifest.json").relative_to(ROOT)),
            "history_manifest_sha256": _sha256_file(history_version_dir / "manifest.json"),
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
    else:
        historical_path = context.historical_parquet()
        if historical_path.is_file() and historical_path.stat().st_size > 0:
            # The compatibility/current-history path is mutable and may have
            # been left behind by an interrupted preparation. Validate it
            # before allowing a manual Baseline to consume it.
            from src.prepare_historical import HistoricalDataPreparer

            current_preparer = HistoricalDataPreparer(panel=context)
            current_validation = current_preparer.validate_for_baseline()
            failed_critical = [
                check for check in (current_validation.get("checks") or [])
                if isinstance(check, dict) and check.get("critical") and not check.get("ok")
            ]
            if failed_critical:
                names = ", ".join(
                    str(check.get("name") or "unknown") for check in failed_critical[:8]
                )
                raise RuntimeError(
                    "Current prepared History failed critical Baseline validation: " + names
                )

    if not historical_path.is_file() or historical_path.stat().st_size <= 0:
        raise FileNotFoundError(
            f"Prepared historical data not found for {folder}: {historical_path}. "
            "Select a completed raw History run, a prepared snapshot, or use automatic mode."
        )

    if isinstance(min_samples_ready, bool) or not isinstance(min_samples_ready, int) or min_samples_ready < 1:
        raise ValueError("min_samples_ready must be a positive integer.")
    with _MANIFEST_LOCK:
        manifest["expected_panels"] = total_panels
        if not manifest.get("selected_folders"):
            manifest["selected_folders"] = [folder]
        existing_source = (
            manifest.get("source")
            if isinstance(manifest.get("source"), dict) else {}
        )
        panel_source = source_provenance or {"source_type": "current_prepared_history"}
        if total_panels == 1 or not existing_source:
            manifest["source"] = {**existing_source, **panel_source}
            if existing_source.get("history_collection"):
                manifest["source"]["source_type"] = "selected_history_collection"
            elif existing_source.get("history_sources"):
                manifest["source"]["source_type"] = "raw_history_collector_runs"
        else:
            # Multi-panel Automatic runs keep their complete per-Series source map
            # at run level; each panel carries its own detailed provenance below.
            manifest["source"] = existing_source
        manifest["source"]["grafana_download_during_baseline"] = False

        running_panel = {
            "panel_folder": panel["panel_folder"],
            "series_id": panel["series_id"],
            "panel_title": panel["panel_title"],
            "query_file": panel["query_file"],
            "status": "RUNNING",
            "historical_file": str(historical_path.relative_to(ROOT)),
            "history_version_id": history_version_id or published_history_version_id,
            "raw_history_date": raw_history_date,
            "raw_history_run_id": raw_history_run_id,
            "source_provenance": source_provenance,
        }
        previous_panels = [
            item for item in (manifest.get("panels") or [])
            if not isinstance(item, dict)
            or str(item.get("panel_folder") or "").casefold() != folder.casefold()
        ]
        manifest["panels"] = [*previous_panels, running_panel]
        manifest["completed_panels"] = sum(
            1 for item in manifest["panels"] if item.get("status") == "COMPLETED"
        )
        manifest["failed_panels"] = sum(
            1 for item in manifest["panels"]
            if item.get("status") not in {"COMPLETED", "RUNNING", "NOT_STARTED", "STOPPED"}
        )
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage="loading_historical",
            current_panel=panel["series_id"],
        )

    if stop_file.is_file():
        raise KeyboardInterrupt("Stop requested before manual Baseline build.")

    lock_context = nullcontext() if creator_lock_held else _exclusive_creator_lock()
    with lock_context:
        builder = BaselineBuilder(
            panel=context,
            window_days=window_days,
            min_samples=min_samples_ready,
            stop_file=stop_file,
        )
        if collector_v4_source:
            builder.meta["formula_v4_profile_replay"] = manifest.get("formula_v4_profile_replay") or {}
        builder.meta["pipeline_mode"] = pipeline_mode
        builder.meta["min_samples_ready"] = min_samples_ready
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested before Baseline calculation.")
        builder.load_historical(path=historical_path)
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after loading historical data.")
        if source_provenance:
            builder.meta["source_provenance"] = source_provenance
        builder.apply_window()
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after applying the Baseline window.")
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage="computing_baseline",
            current_panel=panel["series_id"],
        )
        frame = builder.compute_baseline()
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested after Baseline calculation.")
        if frame.empty:
            raise RuntimeError("The selected historical window produced an empty Baseline.")
        preview_cfg = builder.algorithm_config.get("formula_v3")
        preview_only = (
            isinstance(preview_cfg, dict)
            and preview_cfg.get("enabled") is True
            and preview_cfg.get("preview_only") is True
        )
        if preview_only:
            preview_meta = builder.meta.get("experimental_v3_preview") or {}
            preview_diagnostics = preview_meta.get("diagnostics") or {}
            ready = int(preview_diagnostics.get("ready_slots") or 0)
        else:
            ready = int(builder.meta.get("ready_slots") or 0)
        if ready <= 0 and (collector_v4_source or not preview_only):
            raise RuntimeError(
                f"{panel['series_id']}: no READY Formula V4/Baseline slots were produced "
                f"with min_samples_ready={min_samples_ready}. "
                "A zero-READY candidate is rejected and no artifact is published."
            )
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested before Baseline publication.")
        artifact = builder.save()
        builder.print_report()

    # Publish an immutable integrity manifest beside the CSV. This candidate
    # store is intentionally separate from Core active.json / Parquet.
    artifact_sha256 = _sha256_file(artifact)
    artifact_manifest_path = artifact.with_name(artifact.name + ".manifest.json")
    candidate_version_id = (
        str(manifest.get("run_id") or "run") + "-" + str(panel.get("panel_folder") or folder)
    )
    preview_result = builder.meta.get("experimental_v3_preview") or {}
    formula_meta = builder.meta.get("formula_v3") or {}
    formula_config = (
        builder.algorithm_config.get("formula_v3")
        if isinstance(builder.algorithm_config, dict) else {}
    )
    from collector_v4.baseline_source import formula_v4_model_config_sha256

    formula_config_sha256 = formula_v4_model_config_sha256(
        formula_config if isinstance(formula_config, dict) else {}
    )
    source_audit = (
        source_provenance.get("source_audit")
        if isinstance(source_provenance, dict)
        and isinstance(source_provenance.get("source_audit"), dict)
        else {}
    )
    artifact_manifest = {
        "schema_version": 1,
        "artifact_type": "formula_v3_candidate",
        "candidate_version_id": candidate_version_id,
        "run_id": str(manifest.get("run_id") or ""),
        "series_id": str(panel.get("series_id") or ""),
        "panel_folder": str(panel.get("panel_folder") or ""),
        "panel_title": str(panel.get("panel_title") or ""),
        "artifact_file": str(artifact.relative_to(ROOT)),
        "artifact_sha256": artifact_sha256,
        "artifact_size_bytes": int(artifact.stat().st_size),
        "algorithm": builder.meta.get("algorithm"),
        "algorithm_version": formula_meta.get("algorithm_version", builder.meta.get("algorithm_version")),
        "algorithm_revision": formula_meta.get("algorithm_revision"),
        "artifact_schema_version": formula_meta.get("artifact_schema_version"),
        "formula_config_sha256": formula_config_sha256,
        "minimum_source_coverage_ratio": float(
            formula_config.get("minimum_source_coverage_ratio", 0.90)
            if isinstance(formula_config, dict) else 0.90
        ),
        "source_data_version_id": (
            source_provenance.get("data_version_id")
            if isinstance(source_provenance, dict) else None
        ),
        "source_window_start_ms": source_audit.get("requested_window_start_ms"),
        "source_window_end_ms": source_audit.get("requested_window_end_ms"),
        "source_window_coverage_ratio": source_audit.get("requested_window_slot_coverage_ratio"),
        "created_at_utc": _utc_now(),
        "source_provenance": source_provenance or {},
        "window_start": builder.meta.get("window_start"),
        "window_end": builder.meta.get("window_end"),
        "ready_slots": int(ready),
        "observed_slots": int(preview_result.get("rows") or len(frame)),
        "formula_v3": builder.meta.get("formula_v3") or {},
        "formula_v4_profile_replay": builder.meta.get("formula_v4_profile_replay"),
        "report_files": builder.meta.get("files") or {},
    }
    _write_json_atomic(artifact_manifest_path, artifact_manifest)

    preview_diagnostics = preview_result.get("diagnostics") or {}
    preview_expected_slots = int(preview_diagnostics.get("slots_expected") or 0)
    expected_history_samples = int(
        builder.meta.get("window_effective_expected_samples") or preview_expected_slots
    )
    result = {
        "panel_folder": panel["panel_folder"],
        "series_id": panel["series_id"],
        "panel_title": panel["panel_title"],
        "query_file": panel["query_file"],
        "status": "COMPLETED",
        "baseline_file": str(artifact.relative_to(ROOT)),
        "baseline_version": candidate_version_id,
        "baseline_artifact_sha256": artifact_sha256,
        "baseline_artifact_size_bytes": int(artifact.stat().st_size),
        "baseline_artifact_manifest": str(artifact_manifest_path.relative_to(ROOT)),
        "baseline_report_file": str((builder.meta.get("files") or {}).get("report") or ""),
        "baseline_rows": (
            int(preview_result.get("rows") or 0)
            if preview_only else int(builder.meta.get("total_slots") or len(frame))
        ),
        "baseline_compute_seconds": builder.meta.get("compute_seconds"),
        "baseline_total_seconds": round(time.perf_counter() - panel_started, 3),
        "baseline_ready_slots": ready,
        "baseline_insufficient_slots": (
            int(preview_diagnostics.get("insufficient_slots") or 0)
            if preview_only else int(builder.meta.get("insufficient_slots") or 0)
        ),
        "baseline_observed_slots": (
            int(preview_result.get("rows") or 0)
            if preview_only else int(builder.meta.get("observed_slots") or 0)
        ),
        "baseline_missing_slots": (
            max(0, expected_history_samples - int(builder.meta.get("rows_in_window") or 0))
            if preview_only else int(builder.meta.get("missing_slots") or 0)
        ),
        "baseline_slot_coverage_ratio": (
            float(builder.meta.get("window_effective_sample_coverage_ratio") or 0.0)
            if preview_only else float(builder.meta.get("slot_coverage_ratio") or 0.0)
        ),
        "baseline_ready_coverage_ratio": (
            round(ready / max(1, expected_history_samples), 4)
            if preview_only else float(builder.meta.get("ready_coverage_ratio") or 0.0)
        ),
        "baseline_observed_ready_ratio": (
            round(ready / max(1, int(preview_result.get("rows") or 0)), 4)
            if preview_only else float(builder.meta.get("observed_ready_ratio") or 0.0)
        ),
        "baseline_source_interval_seconds": int(builder.meta.get("source_interval_seconds") or 120),
        "baseline_expected_slots_per_day": int(builder.meta.get("expected_slots_per_day") or 720),
        "baseline_weekday_coverage": builder.meta.get("weekday_coverage") or {},
        "baseline_window_start": builder.meta.get("window_start"),
        "baseline_window_end": builder.meta.get("window_end"),
        "baseline_window_days": builder.meta.get("window_days"),
        "baseline_window_coverage_days": builder.meta.get("window_coverage_days"),
        "baseline_window_requested_days": builder.meta.get("window_requested_days"),
        "baseline_window_effective_days": builder.meta.get("window_effective_days"),
        "baseline_window_coverage_ratio": builder.meta.get("window_coverage_ratio"),
        "baseline_window_sample_coverage_ratio": builder.meta.get("window_sample_coverage_ratio"),
        "baseline_window_effective_coverage_ratio": builder.meta.get("window_effective_coverage_ratio"),
        "baseline_window_effective_sample_coverage_ratio": builder.meta.get("window_effective_sample_coverage_ratio"),
        "baseline_window_expected_samples": builder.meta.get("window_expected_samples"),
        "baseline_window_effective_expected_samples": builder.meta.get("window_effective_expected_samples"),
        "baseline_window_minimum_samples_ready_days": builder.meta.get("window_minimum_samples_ready_days"),
        "baseline_window_coverage_warning": bool(builder.meta.get("window_coverage_warning")),
        "baseline_window_minimum_coverage_ratio": builder.meta.get("window_minimum_coverage_ratio"),
        "min_samples_ready": min_samples_ready,
        "algorithm": builder.meta.get("algorithm"),
        "algorithm_version": builder.meta.get("algorithm_version"),
        "selected_period": builder.meta.get("selected_period"),
        "period_samples": builder.meta.get("period_samples"),
        "minimum_independent_cycles": builder.meta.get("minimum_independent_cycles"),
        "value_transform": builder.meta.get("value_transform"),
        "window_radius_minutes": builder.meta.get("window_radius_minutes"),
        "display_band_sigma": builder.meta.get("display_band_sigma"),
        "model_diagnostics": builder.meta.get("model_diagnostics"),
        "experimental_v3_preview": builder.meta.get("experimental_v3_preview"),
        "formula_v3": builder.meta.get("formula_v3"),
        "formula_v4_profile_replay": builder.meta.get("formula_v4_profile_replay"),
        "rows_in_window": int(builder.meta.get("rows_in_window") or 0),
        "source_provenance": source_provenance,
    }
    with _MANIFEST_LOCK:
        existing_panels = [
            item for item in (manifest.get("panels") or [])
            if not isinstance(item, dict)
            or str(item.get("panel_folder") or "").casefold() != folder.casefold()
        ]
        manifest["panels"] = [*existing_panels, result]
        manifest["expected_panels"] = total_panels
        manifest["completed_panels"] = sum(
            1 for item in manifest["panels"] if item.get("status") == "COMPLETED"
        )
        manifest["failed_panels"] = sum(
            1 for item in manifest["panels"]
            if item.get("status") not in {"COMPLETED", "RUNNING", "NOT_STARTED", "STOPPED"}
        )
        if total_panels == 1:
            manifest["baseline_report"] = builder.meta.get("files")
        else:
            manifest.setdefault("baseline_reports", {})[folder] = builder.meta.get("files")
        return {
            "status": "COMPLETED",
            "completed_panels": manifest["completed_panels"],
            "expected_panels": total_panels,
            "panels": list(manifest["panels"]),
        }



def _wait_for_collector_v4_readiness(
    *,
    expected_panels: list[dict[str, Any]],
    registry: dict[str, dict[str, Any]],
    project_root: Path,
    history_context_days: int,
    minimum_source_coverage: float,
    manifest: dict[str, Any],
    manifest_path: Path,
    progress_path: Path,
    stop_file: Path,
    poll_interval_seconds: int = 30,
    selected_baseline_window_days: int | None = None,
) -> tuple[dict[str, dict[str, Any]], int, int, int]:
    """Wait cheaply for the paired rolling source window, then return its exact bounds.

    The wait is cancellable, re-reads both graph health records on every pass,
    and recalculates the rolling window each time. It does not hold SQLite
    connections or locks while sleeping and never starts Replay on incomplete data.
    """
    from collector_v4.baseline_source import (
        read_paired_model_window_health,
        _initial_backfill_not_ready_message,
    )

    poll_seconds = max(15, min(300, int(poll_interval_seconds)))
    wait_started = manifest.get("readiness_wait_started_at_utc") or _utc_now()
    manifest["readiness_wait_started_at_utc"] = wait_started
    check_count = int(manifest.get("readiness_check_count") or 0)
    last_signature: tuple[Any, ...] | None = None

    while True:
        if stop_file.is_file():
            raise KeyboardInterrupt("Stop requested while waiting for Collector V4 source history.")

        # Recompute the rolling window on every check. A fixed window captured
        # before a multi-day wait would eventually become stale and misstate coverage.
        window_upper_ms = int(time.time() * 1000)
        minimum_history_days = _formula_v4_minimum_history_days()
        available_graphs = {
            str(panel.get("series_id") or ""): registry[str(panel.get("series_id") or "")]
            for panel in expected_panels
            if str(panel.get("series_id") or "") in registry
        }
        try:
            readiness, window_lower_ms, window_upper_ms, effective_window_days = (
                read_paired_model_window_health(
                    available_graphs,
                    project_root=project_root,
                    target_days=int(history_context_days),
                    minimum_days=minimum_history_days,
                    minimum_coverage_ratio=minimum_source_coverage,
                    upper_ms=window_upper_ms,
                )
            )
        except Exception as exc:
            readiness = {}
            window_lower_ms = window_upper_ms - minimum_history_days * 86_400_000
            effective_window_days = minimum_history_days
            for panel in expected_panels:
                series_id = str(panel.get("series_id") or "")
                readiness[series_id] = {
                    "ready": False,
                    "metadata_available": False,
                    "recovery_state": "health_check_error",
                    "window_coverage_error": f"{type(exc).__name__}: {exc}",
                    "next_action": "The paired source readiness check failed temporarily; it will be retried.",
                }
        for panel in expected_panels:
            series_id = str(panel.get("series_id") or "")
            if series_id not in readiness:
                readiness[series_id] = {
                    "ready": False,
                    "metadata_available": False,
                    "recovery_state": "series_unregistered",
                    "next_action": "Register the selected Collector V4 graph before building its Baseline.",
                }

        check_count += 1
        not_ready = [
            _initial_backfill_not_ready_message(series_id, health)
            for series_id, health in readiness.items()
            if health.get("ready") is not True
        ]
        manifest["collector_v4_initial_backfill_readiness"] = readiness
        manifest["readiness_check_count"] = check_count
        manifest["last_readiness_check_at_utc"] = _utc_now()
        manifest["readiness_window"] = {
            "days": int(effective_window_days),
            "target_days": int(history_context_days),
            "minimum_days": int(minimum_history_days),
            "fallback_used": bool(effective_window_days < history_context_days),
            "selected_baseline_window_days": (
                int(selected_baseline_window_days)
                if selected_baseline_window_days is not None else None
            ),
            "from_ms": int(window_lower_ms),
            "to_ms": int(window_upper_ms),
            "minimum_source_coverage_ratio": float(minimum_source_coverage),
        }

        if not not_ready:
            if check_count > 1:
                manifest["readiness_wait_completed_at_utc"] = _utc_now()
            manifest.pop("waiting_reason", None)
            manifest.pop("next_action", None)
            manifest.pop("next_readiness_check_at_utc", None)
            manifest["current_stage"] = "snapshotting_collector_v4"
            return readiness, window_lower_ms, window_upper_ms, effective_window_days

        manifest["waiting_reason"] = " | ".join(not_ready)
        manifest["readiness_window"]["minimum_policy"] = (
            "42-day seasonal reference warm-up + 14-day fallback calibration "
            "+ 28-day selection + 7-day holdout = 91 days"
        )
        manifest["next_action"] = " | ".join(
            f"{series_id}: {health.get('next_action') or 'Waiting for source history.'}"
            for series_id, health in readiness.items()
            if health.get("ready") is not True
        )
        manifest["next_readiness_check_at_utc"] = (
            datetime.fromtimestamp(
                time.time() + poll_seconds, timezone.utc
            ).isoformat(timespec="seconds").replace("+00:00", "Z")
        )
        manifest["current_stage"] = "waiting_for_initial_backfill"
        manifest.pop("finished_at_utc", None)
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage="waiting_for_initial_backfill",
        )

        signature = tuple(
            (
                series_id,
                health.get("recovery_state"),
                health.get("required_window_coverage_ratio"),
                health.get("required_window_missing_slots"),
                health.get("required_window_retry_due_chunks"),
                health.get("required_window_retry_backoff_chunks"),
                health.get("required_window_blocked_chunks"),
                health.get("required_window_next_retry_at_utc"),
                health.get("collector_activity_state"),
            )
            for series_id, health in sorted(readiness.items())
        )
        if signature != last_signature:
            print(
                "Baseline Studio waiting for Collector V4 history: "
                + " | ".join(
                    f"{series_id}={health.get('recovery_state', 'unknown')} "
                    f"coverage={float(health.get('required_window_coverage_ratio') or 0.0):.2%} "
                    f"missing_slots={health.get('required_window_missing_slots', 'unknown')} "
                    f"retry_due={health.get('required_window_retry_due_chunks', 0)} "
                    f"retry_backoff={health.get('required_window_retry_backoff_chunks', 0)} "
                    f"blocked={health.get('required_window_blocked_chunks', 0)}"
                    for series_id, health in sorted(readiness.items())
                ),
                flush=True,
            )
            last_signature = signature

        # Sleep in one-second increments so Request Stop is responsive. No DB
        # connection, file lock, worker thread, or Grafana request is held here.
        for _ in range(poll_seconds):
            if stop_file.is_file():
                raise KeyboardInterrupt("Stop requested while waiting for Collector V4 source history.")
            time.sleep(1)


def run_worker(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = run_dir / "manifest.json"
    progress_path = run_dir / "progress.json"
    stop_file = Path(args.stop_file).resolve() if args.stop_file else run_dir / "stop.request"

    # The API writes the immutable selected History source map before spawning
    # this process. Preserve it; never synthesize a second History run here.
    initial_manifest = _read_json(manifest_path) or {}
    history_sources = (
        initial_manifest.get("history_sources")
        if isinstance(initial_manifest.get("history_sources"), dict) else {}
    )
    source_manifest = initial_manifest.get("source") if isinstance(initial_manifest.get("source"), dict) else {}
    collector_v4_mode = bool(getattr(args, "source_collector_v4", False)) or str(source_manifest.get("source_type") or "").casefold() == "collector_v4_sqlite"
    selected_folders = initial_manifest.get("selected_folders")
    if not isinstance(selected_folders, list):
        selected_folders = []

    manifest: dict[str, Any] = {
        **initial_manifest,
        "schema_version": 1,
        "run_id": run_dir.name,
        "status": "starting",
        "mode": args.mode,
        "target_folder": args.folder,
        "window_days": args.window_days,
        "min_samples_ready": args.min_samples_ready,
        "started_at_utc": initial_manifest.get("started_at_utc") or _utc_now(),
        "process_id": os.getpid(),
        "expected_panels": int(initial_manifest.get("expected_panels") or 0),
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
        "total_panels": manifest["expected_panels"],
        "completed_panels": 0,
        "progress_percent": 0,
        "updated_at_utc": _utc_now(),
    })

    expected_panels_for_stop: list[dict[str, str]] = []
    try:
        from src.config import MIN_SAMPLES_READY
        if args.min_samples_ready is None:
            args.min_samples_ready = int(MIN_SAMPLES_READY)
        if isinstance(args.min_samples_ready, bool) or args.min_samples_ready < 1:
            raise ValueError("min_samples_ready must be a positive integer.")
        manifest["min_samples_ready"] = int(args.min_samples_ready)
        creator_settings = _load_creator_settings()
        if args.max_parallel_panels is None:
            args.max_parallel_panels = int(creator_settings.get("max_parallel_panels") or 16)
        if isinstance(args.max_parallel_panels, bool) or not isinstance(args.max_parallel_panels, int):
            raise ValueError("max_parallel_panels must be an integer.")
        if not 1 <= args.max_parallel_panels <= 16:
            raise ValueError("max_parallel_panels must be between 1 and 16.")
        manifest["max_parallel_panels"] = args.max_parallel_panels

        if args.mode == "manual":
            if collector_v4_mode:
                raise ValueError(
                    "Collector V4 Formula V4 builds must use the coordinated two-series "
                    "Baseline Studio workflow so Replay and artifacts share the same immutable snapshots."
                )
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
                raw_history_date=args.raw_history_date,
                raw_history_run_id=args.raw_history_run_id,
                total_panels=1,
                pipeline_mode="manual",
                min_samples_ready=args.min_samples_ready,
            )
            manifest["status"] = "stopped" if stop_file.is_file() else "completed"
            manifest["stage"] = manifest["status"]
            manifest["panels"] = result["panels"]
            manifest["expected_panels"] = result["expected_panels"]
            manifest["completed_panels"] = result["completed_panels"]
            manifest["failed_panels"] = 0
        else:
            registry = _configured_registry()
            registry_by_folder = {item["panel_folder"]: item for item in registry}
            requested = [str(value) for value in selected_folders]
            if not requested:
                raise RuntimeError(
                    "No downloaded History sources were selected. Run History Collector first."
                )
            if len(set(requested)) != len(requested):
                raise RuntimeError("Baseline selection contains duplicate panel folders.")

            expected: list[dict[str, str]] = []
            for folder in requested:
                if folder not in registry_by_folder:
                    raise RuntimeError(
                        f"Baseline folder {folder!r} is not an enabled History Collector Registry entry."
                    )
                source = history_sources.get(folder)
                if collector_v4_mode:
                    if not isinstance(source, dict) or source.get("source_type") != "collector_v4_sqlite":
                        raise RuntimeError(f"Collector V4 source mapping is missing for {folder}.")
                else:
                    if not isinstance(source, dict):
                        raise RuntimeError(
                            f"No existing Raw History run was assigned to {folder}. "
                            "Download the History from the History Collector page first."
                        )
                    date = str(source.get("date") or "")
                    source_run_id = str(source.get("run_id") or "")
                    if (
                        not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source_run_id)
                    ):
                        raise RuntimeError(f"Invalid selected History run for {folder}.")
                expected.append(registry_by_folder[folder])

            profile_replay_applied = False
            profile_replay_skipped = False
            collector_v4_snapshots: dict[str, dict[str, Any]] = {}
            effective_baseline_window_days = int(args.window_days)
            effective_history_days = None
            if collector_v4_mode:
                minimum_history_days = _formula_v4_minimum_history_days()
                if args.window_days < minimum_history_days:
                    raise ValueError(
                        f"Collector V4 Baseline build requires at least {minimum_history_days} days; "
                        f"requested {args.window_days}. A shorter candidate cannot be marked Live-ready."
                    )
                required_series = {"SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"}
                selected_series = {str(item.get("series_id") or "") for item in expected}
                if selected_series != required_series:
                    raise ValueError(
                        "Collector V4 Baseline and Formula V4 Replay require both "
                        "SHAD_RUBIKA_TRAFFIC and SHAD_RUBIKA_SESSIONS in the same run."
                    )

            expected_panels_for_stop = expected
            manifest["selected_folders"] = requested
            manifest["expected_panels"] = len(expected)
            existing_source = (
                manifest.get("source")
                if isinstance(manifest.get("source"), dict) else {}
            )
            manifest["source"] = {
                **existing_source,
                "source_type": "collector_v4_sqlite" if collector_v4_mode else "selected_history_collection",
                "grafana_download_during_baseline": False,
                "history_sources": history_sources,
            }
            _emit(
                manifest_path=manifest_path,
                progress_path=progress_path,
                manifest=manifest,
                stage="building_from_selected_history",
            )

            # Pre-create the selected panel list so progress always accounts for every
            # Series, including panels that have not started when Stop is requested.
            with _MANIFEST_LOCK:
                manifest["panels"] = [
                    {
                        "panel_folder": panel["panel_folder"],
                        "series_id": panel["series_id"],
                        "panel_title": panel["panel_title"],
                        "query_file": panel["query_file"],
                        "status": "NOT_STARTED",
                    }
                    for panel in expected
                ]
                _emit(
                    manifest_path=manifest_path,
                    progress_path=progress_path,
                    manifest=manifest,
                    stage="building_from_selected_history",
                )

            if collector_v4_mode:
                from collector_v4.baseline_source import (
                    create_graph_snapshot,
                    load_v4_registry,
                    formula_v4_minimum_source_coverage_ratio,
                )

                baseline_cfg = _read_json(ROOT / "config" / "baseline.json") or {}
                formula_cfg = ((baseline_cfg.get("algorithm") or {}).get("formula_v3") or {})
                history_context_days = int(formula_cfg.get("history_context_days") or 100)
                if history_context_days < minimum_history_days:
                    raise ValueError(
                        f"Formula V4 history_context_days={history_context_days} is below "
                        f"the {minimum_history_days}-day Replay minimum."
                    )
                minimum_source_coverage = formula_v4_minimum_source_coverage_ratio(
                    formula_cfg
                )
                snapshot_upper_ms = int(time.time() * 1000)
                snapshot_lower_ms = snapshot_upper_ms - history_context_days * 86_400_000

                # Wait for the paired current rolling window to become valid.
                # This is a lightweight, cancellable readiness loop, not a model
                # calculation. It automatically resumes the same run when the
                # Collector fills the required history.
                v4_registry = load_v4_registry(ROOT)
                readiness, snapshot_lower_ms, snapshot_upper_ms, effective_history_days = (
                    _wait_for_collector_v4_readiness(
                        expected_panels=expected,
                        registry=v4_registry,
                        project_root=ROOT,
                        history_context_days=history_context_days,
                        minimum_source_coverage=minimum_source_coverage,
                        manifest=manifest,
                        manifest_path=manifest_path,
                        progress_path=progress_path,
                        stop_file=stop_file,
                        poll_interval_seconds=30,
                        selected_baseline_window_days=int(args.window_days),
                    )
                )
                manifest["collector_v4_initial_backfill_readiness"] = readiness
                effective_baseline_window_days = min(
                    int(args.window_days), int(effective_history_days)
                )
                manifest["readiness_window"] = {
                    "days": int(effective_history_days),
                    "target_days": int(history_context_days),
                    "minimum_days": int(minimum_history_days),
                    "fallback_used": bool(effective_history_days < history_context_days),
                    "selected_baseline_window_days": int(args.window_days),
                    "effective_baseline_window_days": int(effective_baseline_window_days),
                    "from_ms": snapshot_lower_ms,
                    "to_ms": snapshot_upper_ms,
                    "minimum_source_coverage_ratio": minimum_source_coverage,
                    "minimum_policy": (
                        "42-day seasonal reference warm-up + 14-day fallback calibration "
                        "+ 28-day selection + 7-day holdout = 91 days"
                    ),
                }
                manifest["current_stage"] = "snapshotting_collector_v4"
                _emit(
                    manifest_path=manifest_path,
                    progress_path=progress_path,
                    manifest=manifest,
                    stage="snapshotting_collector_v4",
                )
                max_source_lag_ms = max(
                    30 * 60_000,
                    int(
                        (_read_json(ROOT / "collector_v4" / "registry.json") or {}).get(
                            "max_source_lag_seconds", 1800
                        )
                    ) * 1000,
                )
                snapshot_summaries: dict[str, dict[str, Any]] = {}
                for panel in expected:
                    if stop_file.is_file():
                        raise KeyboardInterrupt("Stop requested while capturing the shared Collector V4 snapshots.")
                    series_id = str(panel["series_id"])
                    _emit(
                        manifest_path=manifest_path,
                        progress_path=progress_path,
                        manifest=manifest,
                        stage="snapshotting_collector_v4",
                        current_panel=series_id,
                    )
                    snapshot = create_graph_snapshot(
                        series_id,
                        run_dir / "collector_v4_snapshots",
                        project_root=ROOT,
                        lower_ms=snapshot_lower_ms,
                        upper_ms=snapshot_upper_ms,
                    )
                    snapshot_manifest = snapshot["manifest"]
                    source_audit = snapshot_manifest
                    collection_health = (
                        source_audit.get("collection_health")
                        if isinstance(source_audit.get("collection_health"), dict) else {}
                    )
                    coverage_ratio = source_audit.get("requested_window_slot_coverage_ratio")
                    try:
                        coverage_ratio = float(coverage_ratio)
                    except (TypeError, ValueError, OverflowError):
                        coverage_ratio = 0.0
                    first_source_ms = source_audit.get("source_timestamp_min_ms")
                    last_source_ms = source_audit.get("source_timestamp_max_ms")
                    try:
                        first_source_ms = int(first_source_ms)
                        last_source_ms = int(last_source_ms)
                    except (TypeError, ValueError, OverflowError):
                        raise RuntimeError(
                            f"{series_id}: Collector V4 snapshot has no valid first/last source timestamp."
                        )

                    if collection_health.get("metadata_available") is not True:
                        raise RuntimeError(
                            f"{series_id}: Collector V4 metadata is unavailable; snapshot cannot be trusted."
                        )
                    if collection_health.get("collection_ledger_available") is not True:
                        raise RuntimeError(
                            f"{series_id}: Collector V4 collection ledger is unavailable; "
                            "snapshot cannot be trusted."
                        )
                    if coverage_ratio < minimum_source_coverage:
                        raise RuntimeError(
                            f"{series_id}: model-eligible source coverage is "
                            f"{coverage_ratio:.2%}; minimum is {minimum_source_coverage:.2%}. "
                            "The Baseline and Replay were not started."
                        )
                    if (
                        first_source_ms > snapshot_lower_ms + max_source_lag_ms
                        or last_source_ms < snapshot_upper_ms - max_source_lag_ms
                    ):
                        raise RuntimeError(
                            f"{series_id}: source history does not span the requested "
                            f"{int((snapshot_upper_ms - snapshot_lower_ms) / 86_400_000)}-day Baseline window "
                            f"(first={first_source_ms}, last={last_source_ms})."
                        )

                    # Preserve the exact immutable snapshot for Replay and the
                    # candidate CSV only after source completeness is verified.
                    collector_v4_snapshots[series_id] = snapshot
                    snapshot_summaries[series_id] = {
                        "data_version_id": snapshot_manifest.get("data_version_id"),
                        "rows": snapshot_manifest.get("snapshot_rows"),
                        "source_timestamp_min_ms": first_source_ms,
                        "source_timestamp_max_ms": last_source_ms,
                        "requested_window_slot_coverage_ratio": coverage_ratio,
                        "initial_chunk_status_counts": collection_health.get("initial_chunk_status_counts"),
                        "chunk_status_counts": collection_health.get("chunk_status_counts"),
                        "snapshot_manifest": _provenance_path(Path(snapshot["manifest_path"])),
                        "snapshot_parquet": _provenance_path(Path(snapshot["parquet_path"])),
                        "snapshot_parquet_sha256": snapshot_manifest.get("snapshot_parquet_sha256"),
                    }
                    manifest["collector_v4_snapshots"] = snapshot_summaries
                    _emit(
                        manifest_path=manifest_path,
                        progress_path=progress_path,
                        manifest=manifest,
                        stage="snapshotting_collector_v4",
                        current_panel=series_id,
                    )

                # Baseline publication and the six-hour operator view do not
                # require an expensive 28-day selection + 7-day holdout profile
                # replay. Keep the currently configured Level profile, build the
                # historical artifact, then seed the live checkpoint from that
                # exact artifact. Profile optimization remains a separate task.
                profile_replay_skipped = True
                replay_summary = {
                    "status": "SKIPPED_FOR_BASELINE_PUBLICATION",
                    "selection_applied": False,
                    "reason": (
                        "Automatic profile Replay is skipped in the Baseline publication workflow. "
                        "The existing per-series Level profile is retained; the immutable historical "
                        "artifact is built and used to seed the six-hour Live checkpoint."
                    ),
                    "selection_days": 28,
                    "holdout_days": 7,
                    "minimum_history_days": minimum_history_days,
                }
                manifest["formula_v4_profile_replay"] = replay_summary
                _emit(
                    manifest_path=manifest_path,
                    progress_path=progress_path,
                    manifest=manifest,
                    stage="formula_v4_profile_replay_skipped",
                    current_panel=None,
                )

            def process_selected_panel(panel: dict[str, str]) -> None:
                folder = panel["panel_folder"]
                source = history_sources[folder]
                if stop_file.is_file():
                    raise KeyboardInterrupt("Stop requested before a queued Baseline panel started.")
                try:
                    _run_manual(
                        folder=folder,
                        window_days=effective_baseline_window_days,
                        manifest=manifest,
                        manifest_path=manifest_path,
                        progress_path=progress_path,
                        stop_file=stop_file,
                        raw_history_date=None if collector_v4_mode else str(source["date"]),
                        raw_history_run_id=None if collector_v4_mode else str(source["run_id"]),
                        collector_v4_source=collector_v4_mode,
                        collector_v4_snapshot=(
                            collector_v4_snapshots.get(str(panel["series_id"]))
                            if collector_v4_mode else None
                        ),
                        total_panels=len(expected),
                        pipeline_mode=args.mode,
                        min_samples_ready=args.min_samples_ready,
                        creator_lock_held=True,
                    )
                    with _MANIFEST_LOCK:
                        _emit(
                            manifest_path=manifest_path,
                            progress_path=progress_path,
                            manifest=manifest,
                            stage="building_from_selected_history",
                            current_panel=panel["series_id"],
                        )
                except KeyboardInterrupt:
                    raise
                except Exception as exc:
                    failed_item = {
                        "panel_folder": panel["panel_folder"],
                        "series_id": panel["series_id"],
                        "panel_title": panel["panel_title"],
                        "query_file": panel["query_file"],
                        "status": "FAILED",
                        "stage": "raw_history_prepare_or_baseline",
                        "raw_history_date": source.get("date"),
                        "raw_history_run_id": source.get("run_id"),
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                    with _MANIFEST_LOCK:
                        retained = [
                            item for item in (manifest.get("panels") or [])
                            if not isinstance(item, dict)
                            or str(item.get("panel_folder") or "").casefold() != folder.casefold()
                        ]
                        manifest["panels"] = [*retained, failed_item]
                        manifest.setdefault("errors", []).append({
                            "panel_folder": folder,
                            "series_id": panel["series_id"],
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        })
                        manifest["failed_panels"] = sum(
                            1 for item in manifest["panels"]
                            if item.get("status") not in {"COMPLETED", "RUNNING", "NOT_STARTED", "STOPPED"}
                        )
                        _emit(
                            manifest_path=manifest_path,
                            progress_path=progress_path,
                            manifest=manifest,
                            stage="building_from_selected_history",
                            current_panel=panel["series_id"],
                        )

            # A single process-wide lock prevents another CLI/worker build from
            # overlapping this run; its independent panel folders can run concurrently.
            with _exclusive_creator_lock():
                with ThreadPoolExecutor(
                    max_workers=args.max_parallel_panels,
                    thread_name_prefix="baseline-panel",
                ) as executor:
                    panel_futures = {
                        executor.submit(process_selected_panel, panel): panel
                        for panel in expected
                    }
                    for future in as_completed(panel_futures):
                        future.result()

            manifest["completed_panels"] = sum(
                1 for item in manifest["panels"] if item.get("status") == "COMPLETED"
            )
            manifest["failed_panels"] = sum(
                1 for item in manifest["panels"]
                if item.get("status") not in {"COMPLETED", "NOT_STARTED", "STOPPED"}
            )
            if collector_v4_mode and manifest["completed_panels"] == len(expected):
                _emit(
                    manifest_path=manifest_path,
                    progress_path=progress_path,
                    manifest=manifest,
                    stage="preparing_formula_v4_visual_baselines",
                    current_panel="SHAD_RUBIKA_TRAFFIC + SHAD_RUBIKA_SESSIONS",
                )
                try:
                    # The graph baseline is the causal seasonal reference and
                    # remains useful even when the optional Level-profile
                    # stress/alert Replay does not approve a new profile.
                    # Always warm and persist both visual curves; keep Replay
                    # approval as separate metadata and never silently apply a
                    # profile that failed its own guardrails.
                    candidate_artifacts: dict[str, dict[str, Any]] = {}
                    for panel_result in manifest.get("panels") or []:
                        if not isinstance(panel_result, dict) or str(panel_result.get("status") or "") != "COMPLETED":
                            continue
                        series_id = str(panel_result.get("series_id") or "").strip()
                        artifact_file = str(panel_result.get("baseline_file") or "").strip()
                        artifact_manifest = str(panel_result.get("baseline_artifact_manifest") or "").strip()
                        if series_id and artifact_file and artifact_manifest:
                            candidate_artifacts[series_id] = {
                                "artifact_path": artifact_file,
                                "manifest_path": artifact_manifest,
                            }
                    live_preparation = _prepare_formula_v4_live_checkpoints(
                        candidate_artifacts or None
                    )
                except Exception as exc:
                    live_preparation = {
                        "status": "FAILED",
                        "error": f"{type(exc).__name__}: {exc}",
                        "series": {},
                    }
                manifest["formula_v4_live_preparation"] = live_preparation
                if live_preparation.get("status") == "PREPARED_FOR_VISUALS":
                    manifest["formula_v4_preparation_status"] = "READY_FOR_VISUALS"
                    if not profile_replay_applied and not profile_replay_skipped:
                        manifest.setdefault("warnings", []).append({
                            "stage": "formula_v4_profile_replay",
                            "message": (
                                "Profile Replay did not approve a new Level profile. "
                                "The existing safe profile was retained; both historical "
                                "visual Baseline curves and durable Live Checkpoints are ready."
                            ),
                        })
                else:
                    manifest["formula_v4_preparation_status"] = "PARTIALLY_PREPARED"
                    manifest.setdefault("errors", []).append({
                        "stage": "preparing_formula_v4_visual_baselines",
                        "error_type": "LivePreparationIncomplete",
                        "message": live_preparation.get("error")
                            or "Both graph Checkpoints and complete visual Baseline curves were not confirmed.",
                    })
            if manifest.get("status") != "stopped":
                build_completed = manifest["completed_panels"] == len(expected)
                if collector_v4_mode and build_completed:
                    manifest["status"] = (
                        "completed"
                        if manifest.get("formula_v4_preparation_status") == "READY_FOR_VISUALS"
                        else "completed_with_errors"
                    )
                else:
                    manifest["status"] = (
                        "completed" if build_completed
                        else ("completed_with_errors" if manifest["completed_panels"] else "failed")
                    )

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
        return (
            0 if manifest["status"] == "completed"
            else (130 if manifest["status"] == "stopped" else 1)
        )
    except KeyboardInterrupt:
        if stop_file.is_file():
            current_series = str(manifest.get("current_panel") or "").casefold()
            existing_by_folder = {
                str(item.get("panel_folder") or "").casefold(): item
                for item in (manifest.get("panels") or [])
                if isinstance(item, dict)
            }
            for item in manifest.get("panels") or []:
                if isinstance(item, dict) and item.get("status") == "RUNNING":
                    item["status"] = "STOPPED"
                    item["reason"] = "Stop requested before this panel could be published."
            for panel in expected_panels_for_stop:
                folder_key = str(panel.get("panel_folder") or "").casefold()
                if folder_key in existing_by_folder:
                    continue
                is_current = str(panel.get("series_id") or "").casefold() == current_series
                manifest.setdefault("panels", []).append({
                    "panel_folder": panel.get("panel_folder"),
                    "series_id": panel.get("series_id"),
                    "panel_title": panel.get("panel_title"),
                    "query_file": panel.get("query_file"),
                    "status": "STOPPED" if is_current else "NOT_STARTED",
                    "reason": (
                        "Stop requested while this panel was being prepared; no Baseline was published."
                        if is_current else
                        "Baseline build stopped before this panel started."
                    ),
                })
            if args.mode == "manual" and args.folder and not manifest.get("panels"):
                try:
                    _context, panel = _context_for_folder(args.folder)
                    manifest["panels"] = [{
                        "panel_folder": panel["panel_folder"],
                        "series_id": panel["series_id"],
                        "panel_title": panel["panel_title"],
                        "query_file": panel["query_file"],
                        "status": "STOPPED",
                        "reason": "Stop requested; no Baseline was published for this panel.",
                    }]
                except Exception:
                    pass
            manifest["status"] = "stopped"
            manifest["stop_requested"] = True
            manifest["stop_reason"] = "Worker stopped at a safe processing checkpoint."
            terminal_stage = "stopped"
        else:
            manifest["status"] = "cancelled"
            manifest["fatal_error"] = "Worker interrupted by operator."
            terminal_stage = "cancelled"

        manifest["completed_panels"] = sum(
            1 for item in manifest.get("panels") or [] if item.get("status") == "COMPLETED"
        )
        manifest["failed_panels"] = sum(
            1 for item in manifest.get("panels") or []
            if item.get("status") not in {"COMPLETED", "RUNNING", "NOT_STARTED", "STOPPED"}
        )
        manifest["finished_at_utc"] = _utc_now()
        manifest["current_panel"] = None
        _emit(
            manifest_path=manifest_path,
            progress_path=progress_path,
            manifest=manifest,
            stage=terminal_stage,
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
        "manual", "automatic_selected", "automatic_all", "automatic_new", "selected_history"
    ])
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--folder", default=None)
    parser.add_argument("--history-version", dest="history_version_id", default=None)
    parser.add_argument("--raw-history-date", default=None)
    parser.add_argument("--raw-history-run-id", default=None)
    parser.add_argument("--window-days", type=int, required=True)
    parser.add_argument("--min-samples-ready", type=int, default=None)
    parser.add_argument("--max-parallel-panels", type=int, default=None)
    parser.add_argument("--stop-file", default=None)
    parser.add_argument("--source-collector-v4", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    return run_worker(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
