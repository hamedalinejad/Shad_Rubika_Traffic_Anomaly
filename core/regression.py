"""Regression suite for Core detectors (Phase 7b).

Workflow:
  1. python run_core.py snapshot [--limit N] [--tag gold]
        → writes data/reports/core/regression/snapshot_<tag>.json
  2. (change thresholds / code)
  3. python run_core.py regress [--tag gold] [--limit N]
        → re-runs dry replay, diffs against snapshot, writes report

Config: core.json → regression
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import load_core_config, resolve_path
from core.replay import replay_recent


def _reg_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("regression") if isinstance(cfg.get("regression"), dict) else {}
    return {
        "enabled": bool(root.get("enabled", True)),
        "dir": str(root.get("dir") or "data/reports/core/regression"),
        "default_tag": str(root.get("default_tag") or "gold"),
        "default_limit": int(root.get("default_limit") or 200),
        "fail_on_new_ops_actions": bool(root.get("fail_on_new_ops_actions", False)),
        "max_new_ops_actions": int(root.get("max_new_ops_actions") or 0),
    }


def _dir(cfg: dict[str, Any]) -> Path:
    d = resolve_path(_reg_cfg(cfg)["dir"])
    d.mkdir(parents=True, exist_ok=True)
    return d


def snapshot_path(cfg: dict[str, Any], tag: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in tag) or "gold"
    return _dir(cfg) / f"snapshot_{safe}.json"


def take_snapshot(
    cfg: dict[str, Any] | None = None,
    *,
    tag: str | None = None,
    limit: int | None = None,
    series_id: str | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    rc = _reg_cfg(cfg)
    if not rc["enabled"]:
        raise RuntimeError("regression.enabled is false in core.json")
    tag = tag or rc["default_tag"]
    limit = int(limit if limit is not None else rc["default_limit"])
    report = replay_recent(cfg, series_id=series_id, limit=limit)
    payload = {
        "kind": "core_regression_snapshot",
        "tag": tag,
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit": limit,
        "series_filter": series_id,
        "replay": report,
    }
    path = snapshot_path(cfg, tag)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    payload["_path"] = str(path)
    return payload


def _count_ops(report: dict[str, Any]) -> int:
    total = 0
    for meta in (report.get("by_series") or {}).values():
        total += int(meta.get("ops_open_actions") or 0)
    return total


def _label_hist(report: dict[str, Any]) -> dict[str, int]:
    hist: dict[str, int] = {}
    for meta in (report.get("by_series") or {}).values():
        for lab, n in (meta.get("baseline_labels") or {}).items():
            hist[str(lab)] = hist.get(str(lab), 0) + int(n)
    return hist


def compare_to_snapshot(
    cfg: dict[str, Any] | None = None,
    *,
    tag: str | None = None,
    limit: int | None = None,
    series_id: str | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    rc = _reg_cfg(cfg)
    tag = tag or rc["default_tag"]
    path = snapshot_path(cfg, tag)
    if not path.is_file():
        raise FileNotFoundError(
            f"No snapshot for tag={tag!r} at {path}. Run: python run_core.py snapshot --tag {tag}"
        )
    gold = json.loads(path.read_text(encoding="utf-8"))
    gold_replay = gold.get("replay") or {}
    # Prefer gold limit unless caller overrides
    use_limit = int(limit if limit is not None else gold.get("limit") or rc["default_limit"])
    use_series = series_id if series_id is not None else gold.get("series_filter")
    snapshot_points = gold_replay.get("input_points")
    if isinstance(snapshot_points, list):
        current = replay_recent(
            cfg,
            series_id=use_series,
            limit=use_limit,
            points_override=snapshot_points,
        )
        comparison_input_source = "snapshot"
    else:
        # Backward compatibility for older snapshots created before raw bus rows
        # were embedded. Their comparison necessarily uses the current bus window.
        current = replay_recent(cfg, series_id=use_series, limit=use_limit)
        comparison_input_source = "live_bus_legacy_snapshot"

    gold_ops = _count_ops(gold_replay)
    cur_ops = _count_ops(current)
    gold_labels = _label_hist(gold_replay)
    cur_labels = _label_hist(current)

    # per-series ops delta
    series_delta: list[dict[str, Any]] = []
    all_sids = sorted(set(list((gold_replay.get("by_series") or {}).keys()) + list((current.get("by_series") or {}).keys())))
    for sid in all_sids:
        g = int(((gold_replay.get("by_series") or {}).get(sid) or {}).get("ops_open_actions") or 0)
        c = int(((current.get("by_series") or {}).get(sid) or {}).get("ops_open_actions") or 0)
        if g != c:
            series_delta.append({"series_id": sid, "gold_ops": g, "current_ops": c, "delta": c - g})

    new_samples = current.get("ops_action_samples") or []
    gold_titles = {
        (s.get("series_id"), s.get("direction"), s.get("title"))
        for s in (gold_replay.get("ops_action_samples") or [])
    }
    emergent = [
        s for s in new_samples
        if (s.get("series_id"), s.get("direction"), s.get("title")) not in gold_titles
    ][:20]

    delta_ops = cur_ops - gold_ops
    fail = False
    fail_reasons: list[str] = []
    if rc["fail_on_new_ops_actions"] and delta_ops > rc["max_new_ops_actions"]:
        fail = True
        fail_reasons.append(
            f"ops_actions increased by {delta_ops} (max allowed {rc['max_new_ops_actions']})"
        )


    # Optional: persist current ops samples into shadow DB for audit
    try:
        from core.shadow import ShadowStore, shadow_cfg
        from core.config import resolve_path
        from datetime import datetime, timezone as _tz
        sc = shadow_cfg(cfg)
        if sc.get("enabled"):
            run_id = f"regress_{tag}_{datetime.now(_tz.utc).strftime('%Y%m%dT%H%M%SZ')}"
            store = ShadowStore(resolve_path(sc["path"]))
            rows = []
            for s in (current.get("ops_action_samples") or []):
                rows.append({
                    "series_id": s.get("series_id"),
                    "timestamp_ms": s.get("timestamp_ms"),
                    "direction": s.get("direction"),
                    "severity": s.get("severity"),
                    "rule": "ops_replay",
                    "title": s.get("title"),
                    "detail": s,
                })
            n = store.record_many(run_id, rows)
            result_shadow = {"run_id": run_id, "rows": n, "path": sc["path"]}
        else:
            result_shadow = {"enabled": False}
    except Exception as exc:
        result_shadow = {"error": f"{type(exc).__name__}: {exc}"}

    result = {
        "kind": "core_regression_report",
        "tag": tag,
        "snapshot_path": str(path),
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit": use_limit,
        "series_filter": use_series,
        "comparison_input_source": comparison_input_source,
        "gold_points": gold_replay.get("points_scanned"),
        "current_points": current.get("points_scanned"),
        "gold_ops_actions": gold_ops,
        "current_ops_actions": cur_ops,
        "delta_ops_actions": delta_ops,
        "gold_baseline_labels": gold_labels,
        "current_baseline_labels": cur_labels,
        "series_ops_delta": series_delta,
        "emergent_ops_samples": emergent,
        "fail": fail,
        "fail_reasons": fail_reasons,
        "pass": not fail,
        "shadow": result_shadow,
    }

    out_path = _dir(cfg) / f"regress_{tag}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    result["_path"] = str(out_path)
    return result
