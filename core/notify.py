"""Outbound notifications (Phase 13+) — webhook + delivery log.

Config: core.json → notify.webhook
  enabled, url, method, timeout_seconds, min_severity, headers, include_detail

Delivery attempts are appended to data/core/notify_log.sqlite (best-effort).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

log = logging.getLogger("core.notify")

_SEV_RANK = {"none": 0, "info": 1, "warning": 2, "critical": 3}


def _webhook_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    wh = root.get("webhook") if isinstance(root.get("webhook"), dict) else {}
    return {
        "enabled": bool(wh.get("enabled", False)),
        "url": str(wh.get("url") or "").strip(),
        "method": str(wh.get("method") or "POST").upper(),
        "timeout_seconds": float(wh.get("timeout_seconds") or 5.0),
        "min_severity": str(wh.get("min_severity") or "critical").lower(),
        "headers": wh.get("headers") if isinstance(wh.get("headers"), dict) else {},
        "include_detail": bool(wh.get("include_detail", True)),
        "log_path": str(
            (root.get("log_path") if isinstance(root, dict) else None)
            or "data/core/notify_log.sqlite"
        ),
    }


def should_notify(severity: str, min_severity: str) -> bool:
    return _SEV_RANK.get(str(severity or "").lower(), 0) >= _SEV_RANK.get(
        str(min_severity or "critical").lower(), 3
    )


def _log_delivery(log_path: str | Path, row: dict[str, Any]) -> None:
    try:
        from core.config import resolve_path
        path = resolve_path(str(log_path))
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notify_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event TEXT,
                series_id TEXT,
                direction TEXT,
                severity TEXT,
                ok INTEGER,
                status_code INTEGER,
                detail TEXT,
                created_at_utc TEXT NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            )
            """
        )
        conn.execute(
            """
            INSERT INTO notify_log (event, series_id, direction, severity, ok, status_code, detail)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.get("event"),
                row.get("series_id"),
                row.get("direction"),
                row.get("severity"),
                1 if row.get("ok") else 0,
                row.get("status"),
                json.dumps({k: row.get(k) for k in ("error", "skipped", "url") if row.get(k) is not None}, ensure_ascii=False),
            ),
        )
        conn.commit()
        conn.close()
    except Exception as exc:
        log.debug("notify log failed: %s", exc)


def send_webhook(cfg: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    wc = _webhook_cfg(cfg)
    if not wc["enabled"]:
        return {"ok": False, "skipped": "disabled"}
    if not wc["url"]:
        return {"ok": False, "skipped": "no_url"}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "ShadRubika-Core/1.0"}
    headers.update({str(k): str(v) for k, v in (wc["headers"] or {}).items()})
    req = urllib.request.Request(wc["url"], data=body, headers=headers, method=wc["method"])
    try:
        with urllib.request.urlopen(req, timeout=wc["timeout_seconds"]) as resp:
            result = {"ok": True, "status": int(getattr(resp, "status", 200) or 200), "url": wc["url"]}
    except urllib.error.HTTPError as exc:
        log.warning("webhook HTTPError %s: %s", exc.code, exc.reason)
        result = {"ok": False, "error": f"HTTP {exc.code}", "status": int(exc.code), "url": wc["url"]}
    except Exception as exc:
        log.warning("webhook failed: %s: %s", type(exc).__name__, exc)
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "url": wc["url"]}

    _log_delivery(
        wc["log_path"],
        {
            "event": payload.get("event"),
            "series_id": payload.get("series_id"),
            "direction": payload.get("direction"),
            "severity": payload.get("severity"),
            **result,
        },
    )
    return result


def notify_alert_event(
    cfg: dict[str, Any],
    *,
    event: str,
    series_id: str,
    direction: str,
    severity: str,
    title: str,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    wc = _webhook_cfg(cfg)
    if not should_notify(severity, wc["min_severity"]):
        return {"ok": False, "skipped": "below_min_severity"}
    payload = {
        "source": "shad_rubika_core",
        "event": event,
        "series_id": series_id,
        "direction": direction,
        "severity": severity,
        "title": title,
    }
    if wc["include_detail"] and detail:
        payload["detail"] = detail
    return send_webhook(cfg, payload)


def test_webhook(cfg: dict[str, Any]) -> dict[str, Any]:
    """Send a synthetic test payload (ignores min_severity; respects enabled+url)."""
    wc = _webhook_cfg(cfg)
    if not wc["url"]:
        return {"ok": False, "error": "Webhook URL is empty"}
    # Temporarily force enabled for test if URL present
    cfg2 = json.loads(json.dumps(cfg))  # shallow-safe copy via json
    notify = cfg2.setdefault("notify", {})
    wh = notify.setdefault("webhook", {})
    wh["enabled"] = True
    payload = {
        "source": "shad_rubika_core",
        "event": "test",
        "series_id": "WEBHOOK_TEST",
        "direction": "TEST",
        "severity": "critical",
        "title": "Shad/Rubika Core webhook test",
        "detail": {"message": "Manual test from dashboard / API"},
    }
    return send_webhook(cfg2, payload)
