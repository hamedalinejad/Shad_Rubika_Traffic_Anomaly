from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web-dashboard"))
import dashboard_api.core_services as core_services


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"ops_monitor": []}, "ops_monitor must be an object"),
        ({"ops_monitor": {"series_overrides": []}}, "ops_monitor.series_overrides must be an object"),
        ({"hard_rules": []}, "hard_rules must be an object"),
        ({"document": []}, "document must be an object"),
        ({"series": []}, "series must be an object"),
    ],
)
def test_core_config_api_rejects_malformed_partial_sections_before_reading_or_writing(
    monkeypatch, payload, message
):
    monkeypatch.setattr(
        core_services,
        "load_core_config",
        lambda: (_ for _ in ()).throw(AssertionError("must validate request before loading config")),
        raising=False,
    )
    monkeypatch.setattr(core_services, "DashboardError", ValueError, raising=False)

    with pytest.raises(ValueError, match=message.replace(".", r"\.")):
        core_services.save_core_config_api(payload)


def test_dashboard_config_snapshot_revision_is_hash_of_exact_parsed_bytes(tmp_path, monkeypatch):
    import hashlib
    import json

    monkeypatch.setattr(core_services, "PROJECT_ROOT", tmp_path, raising=False)
    path = tmp_path / "config" / "core.json"
    path.parent.mkdir(parents=True)
    raw = json.dumps(
        {"version": "snapshot-api", "worker": {"poll_seconds": 15}},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    path.write_bytes(raw)

    config, revision, mtime_ns = core_services._load_valid_core_config_snapshot(path)

    assert config["version"] == "snapshot-api"
    assert revision == hashlib.sha256(raw).hexdigest()
    assert mtime_ns == path.stat().st_mtime_ns


def test_dashboard_config_save_rejects_stale_snapshot_without_creating_backup(tmp_path, monkeypatch):
    import hashlib
    import json

    monkeypatch.setattr(core_services, "PROJECT_ROOT", tmp_path, raising=False)
    monkeypatch.setattr(core_services, "CORE_CONFIG_PATH", tmp_path / "config" / "core.json", raising=False)
    monkeypatch.setattr(core_services, "DashboardError", ValueError, raising=False)
    monkeypatch.setattr(core_services, "ConfigConflictError", RuntimeError, raising=False)

    path = core_services.CORE_CONFIG_PATH
    path.parent.mkdir(parents=True)
    raw = json.dumps({"version": "snapshot-api", "series": {}}, separators=(",", ":")).encode("utf-8")
    path.write_bytes(raw)

    with pytest.raises(RuntimeError, match="changed after this page was loaded"):
        core_services._save_core_config_api_locked({
            "expected_revision": hashlib.sha256(b"older config").hexdigest(),
            "series": {},
        })

    assert path.read_bytes() == raw
    assert not list(path.parent.glob("core.json.bak.*"))
