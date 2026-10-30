"""Outbound notifications (Phase 13) — webhook for critical/warning alerts.

Config: core.json → notify.webhook
  enabled, url, method, timeout_seconds, min_severity, headers, include_detail

Called best-effort after alert open/escalate; failures are logged, never raised
into the detection path.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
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
    }


def should_notify(severity: str, min_severity: str) -> bool:
    return _SEV_RANK.get(str(severity or "").lower(), 0) >= _SEV_RANK.get(str(min_severity or "critical").lower(), 3)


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
            return {"ok": True, "status": getattr(resp, "status", 200)}
    except urllib.error.HTTPError as exc:
        log.warning("webhook HTTPError %s: %s", exc.code, exc.reason)
        return {"ok": False, "error": f"HTTP {exc.code}"}
    except Exception as exc:
        log.warning("webhook failed: %s: %s", type(exc).__name__, exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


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
