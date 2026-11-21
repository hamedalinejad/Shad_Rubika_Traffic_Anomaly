"""Management endpoints for immutable History archives and merged History runs."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from history_collector.merge import (
    HistoryMergeError, delete_history, inspect_history, merge_histories,
)
from dashboard_api.history import _json_body, _load_history_settings, _iter_runs, _read_json, _history_start_lock


def _root() -> Path:
    _config, root, _timezone, _count = _load_history_settings()
    return root


def _list(root: Path) -> dict[str, Any]:
    items = []
    for folder in _iter_runs(root):
        manifest = _read_json(folder / "collection_manifest.json")
        if not manifest:
            continue
        requested = manifest.get("requested_range") or {}
        summary = manifest.get("summary") or {}
        merge = manifest.get("merge") or {}
        items.append({
            "date": folder.parent.name,
            "run_id": folder.name,
            "name": merge.get("name") or folder.name,
            "kind": "merged" if merge else "download",
            "status": manifest.get("status", "unknown"),
            "started_at_local": manifest.get("started_at_local"),
            "started_at_utc": manifest.get("started_at_utc"),
            "completed_at_utc": manifest.get("completed_at_utc"),
            "start_local": requested.get("start_local"),
            "end_local": requested.get("end_local"),
            "timezone": requested.get("timezone"),
            "total_panels": summary.get("total_panels", len(manifest.get("panels") or [])),
            "successful_panels": summary.get("successful_panels", 0),
            "failed_panels": summary.get("failed_panels", 0),
            "total_rows": summary.get("total_rows", 0),
            "source_histories": merge.get("source_histories") or requested.get("source_histories") or [],
        })
    items.sort(key=lambda item: (item["date"], item.get("started_at_utc") or "", item["run_id"]), reverse=True)
    return {"ok": True, "items": items, "total": len(items)}


def handle_history_management_get(handler, path: str, parsed) -> bool:
    if path == "/api/history/manage":
        try:
            handler.send_json(200, _list(_root()))
        except Exception as exc:
            handler.send_json(503, {"ok": False, "error": str(exc)})
        return True
    if path == "/api/history/manage/detail":
        try:
            query = parse_qs(parsed.query)
            date = (query.get("date") or [""])[0]
            run_id = (query.get("run_id") or [""])[0]
            result = inspect_history(_root(), date, run_id)
            handler.send_json(200, result)
        except HistoryMergeError as exc:
            handler.send_json(404, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    return False


def handle_history_management_post(handler, path: str, parsed) -> bool:
    if path not in {"/api/history/manage/merge", "/api/history/manage/delete"}:
        return False
    try:
        payload = _json_body(handler)
        root = _root()
        if path.endswith("/merge"):
            with _history_start_lock(root):
                result = merge_histories(
                    root,
                    str(payload.get("date_a") or ""),
                    str(payload.get("run_a") or ""),
                    str(payload.get("date_b") or ""),
                    str(payload.get("run_b") or ""),
                    str(payload.get("name") or ""),
                )
            handler.send_json(201, result)
        else:
            date = str(payload.get("date") or "")
            run_id = str(payload.get("run_id") or "")
            with _history_start_lock(root):
                delete_history(root, date, run_id)
            handler.send_json(200, {"ok": True, "date": date, "run_id": run_id, "deleted": True})
    except HistoryMergeError as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
    except Exception as exc:
        handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return True
