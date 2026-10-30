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

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import COLLECTOR_CONFIG_PATH, load_core_config, resolve_path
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
        "fail_on_environment_change": bool(root.get("fail_on_environment_change", False)),
    }



_SECRET_CONFIG_KEY_PARTS = (
    "token", "secret", "password", "credential", "authorization",
    "api_key", "webhook_url", "webhook_secret",
)


def _redact_config(value: Any, key: str = "") -> Any:
    """Remove secrets before hashing config for reproducible regression metadata."""
    lowered = str(key).lower()
    if any(part in lowered for part in _SECRET_CONFIG_KEY_PARTS):
        return "[redacted]"
    if isinstance(value, dict):
        return {
            str(child_key): _redact_config(child_value, str(child_key))
            for child_key, child_value in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_redact_config(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _environment_fingerprint(cfg: dict[str, Any]) -> dict[str, Any]:
    """Capture safe config and baseline identity without storing config secrets/data."""
    safe_config = _redact_config(cfg)
    config_payload = json.dumps(
        safe_config, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    baseline_cfg = cfg.get("baseline") if isinstance(cfg.get("baseline"), dict) else {}
    configured = [
        str(baseline_cfg.get("path") or ""),
        str(baseline_cfg.get("csv_fallback") or ""),
        str(baseline_cfg.get("root") or "data/baseline"),
    ]
    candidates: dict[str, Path] = {}
    for raw in configured[:2]:
        if raw:
            path = resolve_path(raw)
            candidates[str(path)] = path
    root = resolve_path(configured[2])
    if root.is_file():
        candidates[str(root)] = root
    elif root.is_dir():
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix.lower() in {".parquet", ".csv"}:
                candidates[str(path)] = path

    files: list[dict[str, Any]] = []
    for label, path in sorted(candidates.items()):
        try:
            if not path.is_file():
                files.append({"path": label, "exists": False})
                continue
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            files.append({
                "path": label, "exists": True, "size_bytes": path.stat().st_size,
                "sha256": digest.hexdigest(),
            })
        except OSError as exc:
            files.append({"path": label, "exists": None, "error": type(exc).__name__})

    manifest = {"configured": configured, "files": files}
    manifest_payload = json.dumps(
        manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    collector_path = Path(COLLECTOR_CONFIG_PATH)
    collector_manifest: dict[str, Any] = {
        "path": str(collector_path),
        "exists": collector_path.is_file(),
    }
    if collector_path.is_file():
        try:
            collector_data = json.loads(collector_path.read_text(encoding="utf-8"))
            collector_payload = json.dumps(
                _redact_config(collector_data),
                sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
            )
            collector_sha256 = _sha256_text(collector_payload)
        except (OSError, json.JSONDecodeError) as exc:
            # Hash malformed bytes for change detection without storing the file contents.
            try:
                collector_sha256 = hashlib.sha256(collector_path.read_bytes()).hexdigest()
            except OSError:
                collector_sha256 = _sha256_text("collector-unreadable")
            collector_manifest["read_error"] = type(exc).__name__
    else:
        collector_sha256 = _sha256_text("collector-config-missing")

    return {
        "config_sha256": _sha256_text(config_payload),
        "collector_config_sha256": collector_sha256,
        "collector_config_manifest": collector_manifest,
        "baseline_manifest_sha256": _sha256_text(manifest_payload),
        "baseline_manifest": manifest,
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
        "environment": _environment_fingerprint(cfg),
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
    snapshot_ops_state = gold_replay.get("initial_ops_state")
    comparison_state_source = "snapshot" if isinstance(snapshot_ops_state, dict) else "current_live_state"
    if isinstance(snapshot_points, list):
        current = replay_recent(
            cfg,
            series_id=use_series,
            limit=use_limit,
            points_override=snapshot_points,
            state_override=snapshot_ops_state if isinstance(snapshot_ops_state, dict) else None,
        )
        comparison_input_source = "snapshot"
    else:
        # Backward compatibility for older snapshots created before raw bus rows
        # were embedded. Their comparison necessarily uses the current bus window.
        current = replay_recent(cfg, series_id=use_series, limit=use_limit)
        comparison_input_source = "live_bus_legacy_snapshot"

    gold_environment = gold.get("environment")
    current_environment = _environment_fingerprint(cfg)
    environment_changes: list[str] = []
    if isinstance(gold_environment, dict):
        if gold_environment.get("config_sha256") != current_environment.get("config_sha256"):
            environment_changes.append("Core configuration changed since snapshot")
        if gold_environment.get("baseline_manifest_sha256") != current_environment.get("baseline_manifest_sha256"):
            environment_changes.append("Baseline files or baseline paths changed since snapshot")
        if gold_environment.get("collector_config_sha256") != current_environment.get("collector_config_sha256"):
            environment_changes.append("Collector configuration changed since snapshot")
    else:
        environment_changes.append("Snapshot predates environment fingerprinting")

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
    if rc["fail_on_environment_change"] and environment_changes:
        fail = True
        fail_reasons.extend(environment_changes)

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
        "comparison_state_source": comparison_state_source,
        "environment_match": not environment_changes,
        "environment_changes": environment_changes,
        "gold_environment": gold_environment,
        "current_environment": current_environment,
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
