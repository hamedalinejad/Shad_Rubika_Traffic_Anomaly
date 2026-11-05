from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.baseline_versions import (
    artifact_path,
    manifest_path,
    panel_dir,
    resolve_active_artifact,
    validate_version,
)


def test_baseline_version_paths_reject_traversal_components(tmp_path: Path):
    with pytest.raises(ValueError):
        panel_dir(tmp_path, "../outside")
    with pytest.raises(ValueError):
        artifact_path(tmp_path, "panel_ok", "../../outside")
    with pytest.raises(ValueError):
        manifest_path(tmp_path, "panel_ok", "version/escape")


def test_validate_version_returns_safe_error_for_untrusted_baseline_id(tmp_path: Path):
    result = validate_version(tmp_path, "panel_ok", "../../outside")
    assert result["ok"] is False
    assert "Unsafe baseline ID" in result["errors"][0]


def test_resolve_active_artifact_rejects_traversal_in_active_pointer(tmp_path: Path):
    folder = tmp_path / "panel_ok"
    folder.mkdir(parents=True)
    (folder / "active.json").write_text(
        json.dumps({"baseline_id": "../../outside"}),
        encoding="utf-8",
    )

    result = resolve_active_artifact(tmp_path, "panel_ok", expected_series_id="PANEL_OK")

    assert result["ok"] is False
    assert "Unsafe baseline ID" in result["errors"][0]
