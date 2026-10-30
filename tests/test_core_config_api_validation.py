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
