from __future__ import annotations

import json
from pathlib import Path

import src.baseline_worker as worker


def test_configured_registry_includes_only_queries_selected_by_history_collector(
    tmp_path: Path, monkeypatch
):
    history = tmp_path / "history_collector"
    history.mkdir()
    (history / "config.json").write_text(json.dumps({
        "source": {
            "panel_files": [
                "shad_traffic_query.json",
                "dcn_819452_public_601.json",
            ]
        }
    }), encoding="utf-8")
    registry = [
        {
            "panel_folder": "shad_traffic",
            "series_id": "SHAD_RUBIKA_TRAFFIC",
            "query_file": "shad_traffic_query.json",
        },
        {
            "panel_folder": "dcn_819452_public_601",
            "series_id": "DCN_819452_PUBLIC_601",
            "query_file": "dcn_819452_public_601.json",
        },
        {
            "panel_folder": "not_configured",
            "series_id": "NOT_CONFIGURED",
            "query_file": "not_configured.json",
        },
    ]
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(
        worker,
        "list_registered_baseline_folders",
        lambda enabled_only=True: registry,
    )

    result = worker._configured_registry()

    assert [item["panel_folder"] for item in result] == [
        "shad_traffic",
        "dcn_819452_public_601",
    ]


def test_terminal_completed_with_errors_state_is_not_overwritten_to_running(tmp_path: Path):
    manifest_path = tmp_path / "manifest.json"
    progress_path = tmp_path / "progress.json"
    manifest = {
        "schema_version": 1,
        "run_id": "test-run",
        "status": "running",
        "expected_panels": 2,
        "panels": [
            {"status": "COMPLETED"},
            {"status": "FAILED"},
        ],
    }

    worker._emit(
        manifest_path=manifest_path,
        progress_path=progress_path,
        manifest=manifest,
        stage="completed_with_errors",
    )

    saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    saved_progress = json.loads(progress_path.read_text(encoding="utf-8"))
    assert saved_manifest["status"] == "completed_with_errors"
    assert saved_progress["status"] == "completed_with_errors"
    assert saved_progress["completed_panels"] == 1
    assert saved_progress["failed_panels"] == 1
