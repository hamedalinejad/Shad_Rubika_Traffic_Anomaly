"""Apply suggested profile thresholds into config/core.json (Phase 9).

Safety:
  - Never runs unless explicitly invoked via CLI
  - Always writes a timestamped backup of core.json
  - Supports --dry-run and --series filter
  - auto_apply_suggestions in config is only a gate for *allowing* CLI apply,
    not for silent background apply

Maps suggestion_policy fields →:
  ops_monitor.series_overrides[SID].point_change.{high_pct,low_pct,critical_pct,hits}
  series[SID].detectors.l1_pct / l2_robust_z / l3 / alert_policy
"""

from __future__ import annotations

import json
import shutil
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import CONFIG_PATH, load_core_config, resolve_path


def _load_profile_report(cfg: dict[str, Any], path: str | Path | None = None) -> dict[str, Any]:
    sp = cfg.get("series_profiles") if isinstance(cfg.get("series_profiles"), dict) else {}
    report_path = Path(path) if path else resolve_path(str(sp.get("report_path") or "data/reports/core/series_profiles.json"))
    if not report_path.is_file():
        raise FileNotFoundError(
            f"Profile report missing: {report_path}. Run: python run_core.py profiles"
        )
    return json.loads(report_path.read_text(encoding="utf-8"))


def _ensure_series_block(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    series = cfg.setdefault("series", {})
    if not isinstance(series, dict):
        series = {}
        cfg["series"] = series
    block = series.get(series_id)
    if not isinstance(block, dict):
        block = {
            "enabled": True,
            "detectors": {
                "l1_pct": {"enabled": True, "high_pct": 15.0, "low_pct": -20.0},
                "l2_robust_z": {"enabled": True, "z_threshold": 2.5},
                "l3_quantile": {"enabled": True, "low_field": "p10", "high_field": "p90"},
                "l4_iqr": {"enabled": False, "k": 1.5},
            },
            "alert_policy": {
                "enabled": True,
                "min_methods_agree": 2,
                "warn_after_hits": 1,
                "critical_after_hits": 2,
                "resolve_after_ok_hits": 2,
            },
        }
        series[series_id] = block
    block.setdefault("detectors", {})
    block.setdefault("alert_policy", {})
    return block


def _ensure_ops_override(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    ops = cfg.setdefault("ops_monitor", {})
    if not isinstance(ops, dict):
        ops = {}
        cfg["ops_monitor"] = ops
    overrides = ops.setdefault("series_overrides", {})
    if not isinstance(overrides, dict):
        overrides = {}
        ops["series_overrides"] = overrides
    row = overrides.get(series_id)
    if not isinstance(row, dict):
        row = {}
        overrides[series_id] = row
    pc = row.get("point_change")
    if not isinstance(pc, dict):
        pc = {"enabled": True}
        row["point_change"] = pc
    return pc


def plan_apply(
    cfg: dict[str, Any] | None = None,
    *,
    series_ids: list[str] | None = None,
    report_path: str | Path | None = None,
    only_profiles: list[str] | None = None,
) -> dict[str, Any]:
    """Build a change plan without writing."""
    cfg = cfg or load_core_config()
    sp = cfg.get("series_profiles") if isinstance(cfg.get("series_profiles"), dict) else {}
    report = _load_profile_report(cfg, report_path)
    rows = report.get("series") or []
    want = set(series_ids) if series_ids else None
    want_prof = set(only_profiles) if only_profiles else None

    changes: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for row in rows:
        sid = str(row.get("series_id") or "")
        if not sid:
            continue
        if want is not None and sid not in want:
            continue
        prof = str(row.get("profile") or "unknown")
        if want_prof is not None and prof not in want_prof:
            skipped.append({"series_id": sid, "reason": f"profile={prof} filtered"})
            continue
        if prof == "unknown":
            skipped.append({"series_id": sid, "reason": "unknown profile"})
            continue
        suggested = row.get("suggested") if isinstance(row.get("suggested"), dict) else {}
        if not suggested:
            skipped.append({"series_id": sid, "reason": "no suggestions"})
            continue

        # Current values for diff
        series_block = (cfg.get("series") or {}).get(sid) or {}
        det = series_block.get("detectors") or {}
        pol = series_block.get("alert_policy") or {}
        ops_pc = (((cfg.get("ops_monitor") or {}).get("series_overrides") or {}).get(sid) or {}).get("point_change") or {}

        before = {
            "ops_high_pct": ops_pc.get("high_pct"),
            "ops_low_pct": ops_pc.get("low_pct"),
            "ops_critical_pct": ops_pc.get("critical_pct"),
            "ops_warn_after_hits": ops_pc.get("warn_after_hits"),
            "ops_critical_after_hits": ops_pc.get("critical_after_hits"),
            "l1_high_pct": (det.get("l1_pct") or {}).get("high_pct"),
            "l1_low_pct": (det.get("l1_pct") or {}).get("low_pct"),
            "l1_enabled": (det.get("l1_pct") or {}).get("enabled"),
            "l2_enabled": (det.get("l2_robust_z") or {}).get("enabled"),
            "z_threshold": (det.get("l2_robust_z") or {}).get("z_threshold"),
            "l3_enabled": (det.get("l3_quantile") or {}).get("enabled"),
            "min_methods_agree": pol.get("min_methods_agree"),
            "baseline_warn_after_hits": pol.get("warn_after_hits"),
            "baseline_critical_after_hits": pol.get("critical_after_hits"),
        }
        after = {
            "ops_high_pct": suggested.get("ops_high_pct"),
            "ops_low_pct": suggested.get("ops_low_pct"),
            "ops_critical_pct": suggested.get("ops_critical_pct"),
            "ops_warn_after_hits": suggested.get("ops_warn_after_hits"),
            "ops_critical_after_hits": suggested.get("ops_critical_after_hits"),
            "l1_high_pct": suggested.get("l1_high_pct"),
            "l1_low_pct": suggested.get("l1_low_pct"),
            "l1_enabled": suggested.get("l1_enabled"),
            "l2_enabled": suggested.get("l2_enabled"),
            "z_threshold": suggested.get("z_threshold"),
            "l3_enabled": suggested.get("l3_enabled"),
            "min_methods_agree": suggested.get("min_methods_agree"),
            "baseline_warn_after_hits": suggested.get("baseline_warn_after_hits"),
            "baseline_critical_after_hits": suggested.get("baseline_critical_after_hits"),
        }
        # Only include keys that actually change
        diff = {k: {"from": before.get(k), "to": after.get(k)} for k in after if before.get(k) != after.get(k)}
        if not diff:
            skipped.append({"series_id": sid, "reason": "already matches suggestions"})
            continue
        changes.append({
            "series_id": sid,
            "profile": prof,
            "diff": diff,
            "suggested": suggested,
        })

    return {
        "change_count": len(changes),
        "skip_count": len(skipped),
        "changes": changes,
        "skipped": skipped,
        "report_path": str(resolve_path(str(sp.get("report_path") or "data/reports/core/series_profiles.json"))),
    }


def apply_suggestions(
    cfg: dict[str, Any] | None = None,
    *,
    series_ids: list[str] | None = None,
    report_path: str | Path | None = None,
    only_profiles: list[str] | None = None,
    dry_run: bool = True,
    allow_without_auto_flag: bool = True,
) -> dict[str, Any]:
    """Apply plan to core.json. dry_run=True by default."""
    cfg = cfg or load_core_config()
    sp = cfg.get("series_profiles") if isinstance(cfg.get("series_profiles"), dict) else {}
    if not allow_without_auto_flag and not bool(sp.get("auto_apply_suggestions")):
        raise RuntimeError(
            "series_profiles.auto_apply_suggestions is false; "
            "pass explicit CLI confirm or set the flag."
        )

    plan = plan_apply(cfg, series_ids=series_ids, report_path=report_path, only_profiles=only_profiles)
    if dry_run:
        plan["written"] = False
        plan["dry_run"] = True
        return plan

    # Mutate a deep copy then write
    new_cfg = deepcopy(cfg)
    for ch in plan["changes"]:
        sid = ch["series_id"]
        sug = ch["suggested"]
        pc = _ensure_ops_override(new_cfg, sid)
        if sug.get("ops_high_pct") is not None:
            pc["high_pct"] = float(sug["ops_high_pct"])
        if sug.get("ops_low_pct") is not None:
            pc["low_pct"] = float(sug["ops_low_pct"])
        if sug.get("ops_critical_pct") is not None:
            pc["critical_pct"] = float(sug["ops_critical_pct"])
        if sug.get("ops_warn_after_hits") is not None:
            pc["warn_after_hits"] = int(sug["ops_warn_after_hits"])
        if sug.get("ops_critical_after_hits") is not None:
            pc["critical_after_hits"] = int(sug["ops_critical_after_hits"])
        pc["enabled"] = True

        block = _ensure_series_block(new_cfg, sid)
        det = block.setdefault("detectors", {})
        l1 = det.setdefault("l1_pct", {})
        l2 = det.setdefault("l2_robust_z", {})
        l3 = det.setdefault("l3_quantile", {})
        if sug.get("l1_enabled") is not None:
            l1["enabled"] = bool(sug["l1_enabled"])
        if sug.get("l1_high_pct") is not None:
            l1["high_pct"] = float(sug["l1_high_pct"])
        if sug.get("l1_low_pct") is not None:
            l1["low_pct"] = float(sug["l1_low_pct"])
        if sug.get("l2_enabled") is not None:
            l2["enabled"] = bool(sug["l2_enabled"])
        if sug.get("z_threshold") is not None:
            l2["z_threshold"] = float(sug["z_threshold"])
        if sug.get("l3_enabled") is not None:
            l3["enabled"] = bool(sug["l3_enabled"])
        l3.setdefault("low_field", "p10")
        l3.setdefault("high_field", "p90")

        pol = block.setdefault("alert_policy", {})
        pol["enabled"] = True
        if sug.get("min_methods_agree") is not None:
            pol["min_methods_agree"] = int(sug["min_methods_agree"])
        if sug.get("baseline_warn_after_hits") is not None:
            pol["warn_after_hits"] = int(sug["baseline_warn_after_hits"])
        if sug.get("baseline_critical_after_hits") is not None:
            pol["critical_after_hits"] = int(sug["baseline_critical_after_hits"])
        pol.setdefault("resolve_after_ok_hits", 2)

    # Backup + write
    cfg_path = Path(CONFIG_PATH)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = cfg_path.with_name(f"core.json.bak_{ts}")
    if cfg_path.is_file():
        shutil.copy2(cfg_path, backup)
    # Preserve key order roughly via dump
    cfg_path.write_text(json.dumps(new_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    plan["written"] = True
    plan["dry_run"] = False
    plan["backup_path"] = str(backup)
    plan["config_path"] = str(cfg_path)
    return plan
