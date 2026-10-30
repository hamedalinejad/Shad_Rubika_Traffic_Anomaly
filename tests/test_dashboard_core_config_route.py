from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web-dashboard"))
from dashboard_api.core import handle_core_post


class _DashboardError(Exception):
    pass


class _ConfigConflictError(Exception):
    pass


class _Handler:
    def __init__(self, body: bytes):
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.response = None

    def send_json(self, status, payload):
        self.response = (status, payload)


def test_core_config_post_rejects_non_object_json_without_saving():
    handler = _Handler(b'["not", "a", "config", "object"]')
    called = []
    services = {
        "DashboardError": _DashboardError,
        "ConfigConflictError": _ConfigConflictError,
        "save_core_config_api": lambda payload: called.append(payload),
    }

    handled = handle_core_post(handler, "/api/core/config", SimpleNamespace(query=""), services)

    assert handled is True
    assert handler.response == (400, {"ok": False, "error": "Body must be a JSON object"})
    assert called == []
