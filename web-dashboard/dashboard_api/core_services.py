"""Core dashboard services — product scope only.

Retired engines (feedback, ops_monitor, hard/drift, notify, maintenance)
are not imported. Formal APIs live in phase_d_api.py.
"""

from __future__ import annotations

from typing import Any


class DashboardError(RuntimeError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def invoke(services: dict[str, Any], function_name: str, *args, **kwargs):
    fn = globals().get(function_name)
    if not callable(fn):
        raise DashboardError(f"Unknown service: {function_name}", status=404)
    return fn(*args, **kwargs)


def _retired(name: str) -> dict:
    return {
        "ok": False,
        "error": "endpoint_retired",
        "service": name,
        "note": "Use /api/core/evaluations, /api/core/baselines, /api/core/rules-config, /api/core/monitor-status",
    }


def read_core_alert_history(limit: int) -> dict:
    return _retired("read_core_alert_history")


def post_core_feedback(payload: dict) -> dict:
    return _retired("post_core_feedback")


def list_core_feedback(limit: int = 50, series_id: str | None = None) -> dict:
    return _retired("list_core_feedback")


def feedback_stats_api() -> dict:
    return _retired("feedback_stats_api")


def apply_tune_api(payload: dict) -> dict:
    return _retired("apply_tune_api")


def webhook_test_api() -> dict:
    return _retired("webhook_test_api")


def notify_log_api(*args, **kwargs) -> dict:
    return _retired("notify_log_api")


def resolve_core_alert_api(payload: dict) -> dict:
    return _retired("resolve_core_alert_api")


def maintenance_api(payload: dict | None = None) -> dict:
    return _retired("maintenance_api")


def read_core_detections(limit: int) -> dict:
    return _retired("read_core_detections")


def read_core_alerts(limit: int = 100, open_only: bool = False) -> dict:
    return _retired("read_core_alerts")


def read_core_config_api() -> dict:
    """Thin wrapper — prefer phase_d_api.api_rule_config_get."""
    try:
        from dashboard_api.phase_d_api import api_rule_config_get
        return api_rule_config_get()
    except Exception as exc:
        raise DashboardError(f"{type(exc).__name__}: {exc}", status=500) from exc


def save_core_config_api(payload: dict) -> dict:
    try:
        from dashboard_api.phase_d_api import api_rule_config_post
        return api_rule_config_post(payload if isinstance(payload, dict) else {})
    except Exception as exc:
        raise DashboardError(f"{type(exc).__name__}: {exc}", status=500) from exc


def core_store_paths() -> dict:
    return {"ok": True, "note": "paths resolved inside Core; use monitor-status"}
