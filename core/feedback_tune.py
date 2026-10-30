"""Tune thresholds from operator feedback (Phase 12).

Reads alert_feedback SQLite, computes per-series FP rate, and proposes
widening (or tightening) of ops point_change thresholds.

Rules (all configurable under feedback_tune in core.json):
  - Need min_labels samples for a series
  - If fp_rate >= fp_rate_widen  → multiply high/low/critical pct by widen_factor
  - If fp_rate <= fp_rate_tighten and tp_rate high → multiply by tighten_factor
  - Caps: min/max absolute thresholds
  - Never writes unless apply=True (CLI --write)

Does NOT change code paths at runtime; produces a plan compatible with
profiles/apply style ops overrides.
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import CONFIG_PATH, load_core_config, resolve_path
from core.feedback import open_feedback_store


def _tune_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("feedback_tune") if isinstance(cfg.get("feedback_tune"), dict) else {}
    return {
        "enabled": bool(root.get("enabled", True)),
        "min_labels": int(root.get("min_labels") or 5),
        "fp_rate_widen": float(root.get("fp_rate_widen") or 0.40),
        "fp_rate_tighten": float(root.get("fp_rate_tighten") or 0.10),
        "tp_rate_tighten_min": float(root.get("tp_rate_tighten_min") or 0.70),
        "widen_factor": float(root.get("widen_factor") or 1.25),
        "tighten_factor": float(root.get("tighten_factor") or 0.90),
        "min_high_pct": float(root.get("min_high_pct") or 10.0),
        "max_high_pct": float(root.get("max_high_pct") or 200.0),
        "min_low_pct": float(root.get("min_low_pct") or -80.0),
        "max_low_pct": float(root.get("max_low_pct") or -10.0),
        "min_critical_pct": float(root.get("min_critical_pct") or 15.0),
        "max_critical_pct": float(root.get("max_critical_pct") or 300.0),
        "also_bump_warn_hits_on_widen": bool(root.get("also_bump_warn_hits_on_widen", True)),
        "report_path": str(root.get("report_path") or "data/reports/core/feedback_tune_report.json"),
    }


def _series_label_counts(store) -> dict[str, dict[str, int]]:
    rows = store.list_recent(10_000)
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        sid = str(r.get("series_id") or "")
        lab = str(r.get("label") or "")
        if not sid or not lab:
            continue
        bucket = out.setdefault(sid, {})
        bucket[lab] = bucket.get(lab, 0) + 1
    return out


def _get_ops_pc(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    ops = (cfg.get("ops_monitor") or {}).get("series_overrides") or {}
    row = ops.get(series_id) if isinstance(ops, dict) else None
    pc = (row or {}).get("point_change") if isinstance(row, dict) else None
    global_pc = ((cfg.get("ops_monitor") or {}).get("point_change") or {})
    base = {
        "high_pct": float(global_pc.get("high_pct") or 20.0),
        "low_pct": float(global_pc.get("low_pct") or -20.0),
        "critical_pct": float(global_pc.get("critical_pct") or 30.0),
        "warn_after_hits": int(global_pc.get("warn_after_hits") or 1),
        "critical_after_hits": int(global_pc.get("critical_after_hits") or 2),
    }
    if isinstance(pc, dict):
        for k in base:
            if pc.get(k) is not None:
                try:
                    base[k] = type(base[k])(pc[k])
                except (TypeError, ValueError):
                    pass
    return base


def build_tune_plan(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    tc = _tune_cfg(cfg)
    if not tc["enabled"]:
        return {"enabled": False, "changes": [], "skipped": [], "message": "feedback_tune.enabled=false"}

    store = open_feedback_store(cfg)
    counts = _series_label_counts(store)
    changes: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for sid, labs in sorted(counts.items()):
        total = sum(int(v) for v in labs.values())
        if total < tc["min_labels"]:
            skipped.append({"series_id": sid, "reason": f"samples={total}<min_labels={tc['min_labels']}", "labels": labs})
            continue
        fp = int(labs.get("false_positive") or 0)
        tp = int(labs.get("true_positive") or 0)
        exp = int(labs.get("expected") or 0)
        # expected counts toward non-actionable noise for widen pressure
        noise = fp + exp
        fp_rate = noise / total
        tp_rate = tp / total if total else 0.0
        current = _get_ops_pc(cfg, sid)
        proposed = dict(current)
        action = "none"

        if fp_rate >= tc["fp_rate_widen"]:
            action = "widen"
            proposed["high_pct"] = min(tc["max_high_pct"], max(tc["min_high_pct"], current["high_pct"] * tc["widen_factor"]))
            proposed["low_pct"] = max(tc["min_low_pct"], min(tc["max_low_pct"], current["low_pct"] * tc["widen_factor"]))
            # low_pct is negative; widening magnitude means more negative
            if current["low_pct"] < 0:
                proposed["low_pct"] = max(tc["min_low_pct"], current["low_pct"] * tc["widen_factor"])
            proposed["critical_pct"] = min(tc["max_critical_pct"], max(tc["min_critical_pct"], current["critical_pct"] * tc["widen_factor"]))
            if tc["also_bump_warn_hits_on_widen"]:
                proposed["warn_after_hits"] = min(5, int(current["warn_after_hits"]) + 1)
                proposed["critical_after_hits"] = max(proposed["warn_after_hits"], min(8, int(current["critical_after_hits"]) + 1))
        elif fp_rate <= tc["fp_rate_tighten"] and tp_rate >= tc["tp_rate_tighten_min"]:
            action = "tighten"
            proposed["high_pct"] = min(tc["max_high_pct"], max(tc["min_high_pct"], current["high_pct"] * tc["tighten_factor"]))
            if current["low_pct"] < 0:
                proposed["low_pct"] = min(tc["max_low_pct"], max(tc["min_low_pct"], current["low_pct"] * tc["tighten_factor"]))
            proposed["critical_pct"] = min(tc["max_critical_pct"], max(tc["min_critical_pct"], current["critical_pct"] * tc["tighten_factor"]))

        # Round for readability
        for k in ("high_pct", "low_pct", "critical_pct"):
            proposed[k] = round(float(proposed[k]), 2)

        if action == "none" or proposed == current:
            skipped.append({
                "series_id": sid,
                "reason": f"no_change action={action} fp_rate={fp_rate:.2f} tp_rate={tp_rate:.2f}",
                "labels": labs,
            })
            continue

        changes.append({
            "series_id": sid,
            "action": action,
            "samples": total,
            "fp_rate": round(fp_rate, 3),
            "tp_rate": round(tp_rate, 3),
            "labels": labs,
            "from": current,
            "to": proposed,
        })

    plan = {
        "kind": "feedback_tune_plan",
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "params": tc,
        "change_count": len(changes),
        "skip_count": len(skipped),
        "changes": changes,
        "skipped": skipped,
    }
    return plan


def apply_tune_plan(plan: dict[str, Any], cfg: dict[str, Any] | None = None, *, dry_run: bool = True) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    if dry_run:
        plan = dict(plan)
        plan["written"] = False
        plan["dry_run"] = True
        return plan

    new_cfg = deepcopy(cfg)
    ops = new_cfg.setdefault("ops_monitor", {})
    overrides = ops.setdefault("series_overrides", {})
    if not isinstance(overrides, dict):
        overrides = {}
        ops["series_overrides"] = overrides

    for ch in plan.get("changes") or []:
        sid = ch["series_id"]
        to = ch["to"]
        row = overrides.get(sid)
        if not isinstance(row, dict):
            row = {}
            overrides[sid] = row
        pc = row.get("point_change")
        if not isinstance(pc, dict):
            pc = {"enabled": True}
            row["point_change"] = pc
        pc["enabled"] = True
        pc["high_pct"] = float(to["high_pct"])
        pc["low_pct"] = float(to["low_pct"])
        pc["critical_pct"] = float(to["critical_pct"])
        pc["warn_after_hits"] = int(to["warn_after_hits"])
        pc["critical_after_hits"] = int(to["critical_after_hits"])

    cfg_path = Path(CONFIG_PATH)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = cfg_path.with_name(f"core.json.bak_tune_{ts}")
    if cfg_path.is_file():
        backup.write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8")
    cfg_path.write_text(json.dumps(new_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    out = dict(plan)
    out["written"] = True
    out["dry_run"] = False
    out["backup_path"] = str(backup)
    out["config_path"] = str(cfg_path)
    return out


def save_tune_report(plan: dict[str, Any], cfg: dict[str, Any] | None = None) -> Path:
    cfg = cfg or load_core_config()
    tc = _tune_cfg(cfg)
    path = resolve_path(tc["report_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path
