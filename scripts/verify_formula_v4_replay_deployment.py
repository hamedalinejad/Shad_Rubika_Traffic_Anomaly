#!/usr/bin/env python3
"""Read-only deployment check for the Formula V4 Replay launcher.

Run from any working directory with the project's Python interpreter:
    python scripts/verify_formula_v4_replay_deployment.py

The check does not read or modify SQLite, Baseline artifacts, checkpoints,
Parquet snapshots, configuration, or live Collector data.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def run_check(name: str, command: list[str]) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
        output = (completed.stdout or "") + (completed.stderr or "")
        return {
            "name": name,
            "ok": completed.returncode == 0,
            "return_code": int(completed.returncode),
            "output_tail": output[-2500:],
        }
    except Exception as exc:  # deployment diagnostic must report, not hide, failures
        return {
            "name": name,
            "ok": False,
            "return_code": None,
            "output_tail": f"{type(exc).__name__}: {exc}",
        }


def main() -> int:
    worker = ROOT / "src" / "baseline_worker.py"
    replay = ROOT / "scripts" / "replay_formula_v4.py"
    scripts_init = ROOT / "scripts" / "__init__.py"
    src_init = ROOT / "src" / "__init__.py"
    baseline_builder = ROOT / "web-dashboard" / "dashboard_api" / "baseline_builder.py"
    live_formula = ROOT / "web-dashboard" / "dashboard_api" / "web_dashboard_live_formula_v3.py"
    baseline_source = ROOT / "collector_v4" / "baseline_source.py"
    runtime_diagnostic = ROOT / "scripts" / "diagnose_v4_runtime.py"

    worker_text = worker.read_text(encoding="utf-8") if worker.is_file() else ""
    replay_text = replay.read_text(encoding="utf-8") if replay.is_file() else ""
    live_formula_text = live_formula.read_text(encoding="utf-8") if live_formula.is_file() else ""
    baseline_source_text = baseline_source.read_text(encoding="utf-8") if baseline_source.is_file() else ""
    checks: list[dict[str, Any]] = []

    checks.append({
        "name": "worker_uses_absolute_replay_script",
        "ok": (
            'replay_script = (ROOT / "scripts" / "replay_formula_v4.py").resolve()' in worker_text
            and 'sys.executable, "-m", "scripts.replay_formula_v4"' not in worker_text
        ),
        "return_code": 0 if worker_text else 1,
        "output_tail": "Worker launcher source inspected.",
    })
    for name, path in (
        ("baseline_worker_exists", worker),
        ("replay_entrypoint_exists", replay),
        ("scripts_package_marker_exists", scripts_init),
        ("src_package_marker_exists", src_init),
        ("dashboard_builder_exists", baseline_builder),
        ("live_formula_engine_exists", live_formula),
        ("collector_v4_source_exists", baseline_source),
        ("runtime_diagnostic_exists", runtime_diagnostic),
    ):
        checks.append({
            "name": name,
            "ok": path.is_file(),
            "return_code": 0 if path.is_file() else 1,
            "output_tail": str(path),
        })

    checks.append({
        "name": "paired_replay_runs_two_series_children_and_applies_as_a_pair",
        "ok": (
            '"parallel_per_series_absolute_script_path"' in worker_text
            and "ThreadPoolExecutor(max_workers=2" in worker_text
            and "validate_profile_apply_readiness" in worker_text
        ),
        "return_code": 0 if worker_text else 1,
        "output_tail": "Paired Replay orchestration source inspected.",
    })
    checks.append({
        "name": "persistent_guardrails_only_run_for_selected_profile",
        "ok": "evaluate_selected_persistent_scenarios" in replay_text,
        "return_code": 0 if replay_text else 1,
        "output_tail": "Selected-profile persistent guardrail source inspected.",
    })
    checks.append({
        "name": "live_formula_uses_cross_process_build_lock",
        "ok": (
            "_formula_v4_live_process_lock" in live_formula_text
            and '".formula-live.lock"' in live_formula_text
        ),
        "return_code": 0 if live_formula_text else 1,
        "output_tail": "Live build lock source inspected.",
    })
    checks.append({
        "name": "sqlite_permission_diagnostics_are_detailed_and_bounded",
        "ok": (
            "retryable_sharing_violation" in baseline_source_text
            and "winerror=" in baseline_source_text
            and runtime_diagnostic.is_file()
        ),
        "return_code": 0 if baseline_source_text and runtime_diagnostic.is_file() else 1,
        "output_tail": "SQLite read-only permission handling and diagnostic entrypoint inspected.",
    })

    checks.append(run_check(
        "module_import_and_help",
        [sys.executable, "-m", "scripts.replay_formula_v4", "--help"],
    ))
    checks.append(run_check(
        "absolute_script_execution_and_help",
        [sys.executable, str(replay), "--help"],
    ))
    checks.append(run_check(
        "python_compile",
        [
            sys.executable,
            "-m",
            "py_compile",
            str(worker),
            str(replay),
            str(baseline_source),
            str(baseline_builder),
            str(live_formula),
            str(runtime_diagnostic),
        ],
    ))

    report = {
        "schema_version": 1,
        "project_root": str(ROOT),
        "python_executable": sys.executable,
        "python_version": sys.version,
        "files": {
            "baseline_worker": {"path": str(worker), "sha256": sha256(worker)},
            "replay_script": {"path": str(replay), "sha256": sha256(replay)},
            "scripts_init": {"path": str(scripts_init), "sha256": sha256(scripts_init)},
            "src_init": {"path": str(src_init), "sha256": sha256(src_init)},
            "live_formula": {"path": str(live_formula), "sha256": sha256(live_formula)},
            "baseline_source": {"path": str(baseline_source), "sha256": sha256(baseline_source)},
            "runtime_diagnostic": {"path": str(runtime_diagnostic), "sha256": sha256(runtime_diagnostic)},
        },
        "checks": checks,
        "passed": sum(1 for item in checks if item.get("ok")),
        "failed": sum(1 for item in checks if not item.get("ok")),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
