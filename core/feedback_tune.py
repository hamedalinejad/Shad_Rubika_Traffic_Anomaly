"""Tune thresholds from operator feedback (Phase 12).

Reads the complete alert_feedback SQLite ledger and proposes per-series
threshold changes. Widening pressure uses FP + expected labels (non-actionable
noise); the reported FP share is false_positive / classified labels. Unknown
labels are excluded from the rate denominator and minimum sample count.

Rules (all configurable under feedback_tune in core.json):
  - Need min_labels samples for a series
  - If noise_rate (FP + expected) >= fp_rate_widen → widen thresholds
  - If FP share <= fp_rate_tighten and TP share is high → tighten thresholds
  - Caps: min/max absolute thresholds
  - Never writes unless apply=True (CLI --write)

Does NOT change code paths at runtime; produces a plan compatible with
profiles/apply style ops overrides.
"""

from __future__ import annotations

import json
import math
import os
import stat
import tempfile
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import CONFIG_PATH, load_core_config, resolve_path
from core.feedback import open_feedback_store


def _tune_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("feedback_tune") if isinstance(cfg.get("feedback_tune"), dict) else {}

    def value(name: str, default: Any) -> Any:
        return root[name] if name in root and root[name] is not None else default

    out = {
        "enabled": bool(root.get("enabled", True)),
        "min_labels": int(value("min_labels", 5)),
        "fp_rate_widen": float(value("fp_rate_widen", 0.40)),
        "fp_rate_tighten": float(value("fp_rate_tighten", 0.10)),
        "tp_rate_tighten_min": float(value("tp_rate_tighten_min", 0.70)),
        "widen_factor": float(value("widen_factor", 1.25)),
        "tighten_factor": float(value("tighten_factor", 0.90)),
        "min_high_pct": float(value("min_high_pct", 10.0)),
        "max_high_pct": float(value("max_high_pct", 200.0)),
        "min_low_pct": float(value("min_low_pct", -80.0)),
        "max_low_pct": float(value("max_low_pct", -10.0)),
        "min_critical_pct": float(value("min_critical_pct", 15.0)),
        "max_critical_pct": float(value("max_critical_pct", 300.0)),
        "also_bump_warn_hits_on_widen": bool(root.get("also_bump_warn_hits_on_widen", True)),
        "report_path": str(root.get("report_path") or "data/reports/core/feedback_tune_report.json"),
    }
    numeric = (
        "fp_rate_widen", "fp_rate_tighten", "tp_rate_tighten_min",
        "widen_factor", "tighten_factor", "min_high_pct", "max_high_pct",
        "min_low_pct", "max_low_pct", "min_critical_pct", "max_critical_pct",
    )
    if out["min_labels"] < 1:
        raise ValueError("feedback_tune.min_labels must be at least 1")
    if any(not math.isfinite(out[key]) for key in numeric):
        raise ValueError("feedback_tune numeric settings must be finite numbers")
    for key in ("fp_rate_widen", "fp_rate_tighten", "tp_rate_tighten_min"):
        if not 0.0 <= out[key] <= 1.0:
            raise ValueError(f"feedback_tune.{key} must be between 0 and 1")
    if out["fp_rate_tighten"] > out["fp_rate_widen"]:
        raise ValueError("feedback_tune.fp_rate_tighten must not exceed fp_rate_widen")
    if out["widen_factor"] <= 1.0:
        raise ValueError("feedback_tune.widen_factor must be greater than 1")
    if not 0.0 < out["tighten_factor"] < 1.0:
        raise ValueError("feedback_tune.tighten_factor must be between 0 and 1")
    if out["min_high_pct"] <= 0 or out["min_high_pct"] > out["max_high_pct"]:
        raise ValueError("feedback_tune high-percent bounds must be positive and ordered")
    if out["min_low_pct"] > out["max_low_pct"] or out["max_low_pct"] >= 0:
        raise ValueError("feedback_tune low-percent bounds must be negative and ordered")
    if out["min_critical_pct"] <= 0 or out["min_critical_pct"] > out["max_critical_pct"]:
        raise ValueError("feedback_tune critical-percent bounds must be positive and ordered")
    return out


def _series_label_counts(store) -> dict[str, dict[str, int]]:
    rows = store.counts_by_series_and_label()
    out: dict[str, dict[str, int]] = {}
    for row in rows:
        sid = str(row.get("series_id") or "")
        label = str(row.get("label") or "")
        if not sid or not label:
            continue
        bucket = out.setdefault(sid, {})
        bucket[label] = bucket.get(label, 0) + max(0, int(row.get("n") or 0))
    return out


def _clamp(value: float, lower: float, upper: float) -> float:
    return min(upper, max(lower, value))

def _get_ops_pc(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    ops = (cfg.get("ops_monitor") or {}).get("series_overrides") or {}
    row = ops.get(series_id) if isinstance(ops, dict) else None
    pc = (row or {}).get("point_change") if isinstance(row, dict) else None
    global_pc = ((cfg.get("ops_monitor") or {}).get("point_change") or {})
    base = {
        "enabled": bool(global_pc.get("enabled", True)),
        "high_pct": float(global_pc.get("high_pct", 20.0) if global_pc.get("high_pct") is not None else 20.0),
        "low_pct": float(global_pc.get("low_pct", -20.0) if global_pc.get("low_pct") is not None else -20.0),
        "critical_pct": float(global_pc.get("critical_pct", 30.0) if global_pc.get("critical_pct") is not None else 30.0),
        "warn_after_hits": int(global_pc.get("warn_after_hits", 1) if global_pc.get("warn_after_hits") is not None else 1),
        "critical_after_hits": int(global_pc.get("critical_after_hits", 2) if global_pc.get("critical_after_hits") is not None else 2),
    }
    if isinstance(pc, dict):
        if "enabled" in pc:
            base["enabled"] = bool(pc["enabled"])
        for key in ("high_pct", "low_pct", "critical_pct", "warn_after_hits", "critical_after_hits"):
            if pc.get(key) is not None:
                try:
                    base[key] = type(base[key])(pc[key])
                except (TypeError, ValueError, OverflowError):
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
        fp = int(labs.get("false_positive") or 0)
        tp = int(labs.get("true_positive") or 0)
        exp = int(labs.get("expected") or 0)
        unknown = int(labs.get("unknown") or 0)
        # Unknown is an unclassified response, not evidence for or against an alert.
        total = fp + tp + exp
        if total < tc["min_labels"]:
            skipped.append({
                "series_id": sid,
                "reason": f"classified_samples={total}<min_labels={tc['min_labels']} (unknown={unknown} excluded)",
                "labels": labs,
            })
            continue
        # Expected is non-actionable noise for widening, but is not a false positive.
        fp_rate = fp / total
        noise_rate = (fp + exp) / total
        tp_rate = tp / total if total else 0.0
        current = _get_ops_pc(cfg, sid)
        if not current["enabled"]:
            skipped.append({"series_id": sid, "reason": "point_change_disabled", "labels": labs})
            continue
        if (
            not all(math.isfinite(float(current[key])) for key in ("high_pct", "low_pct", "critical_pct"))
            or current["high_pct"] <= 0
            or current["low_pct"] >= 0
            or current["critical_pct"] <= 0
        ):
            skipped.append({
                "series_id": sid,
                "reason": "invalid_current_threshold_sign_or_value",
                "labels": labs,
            })
            continue
        proposed = dict(current)
        action = "none"

        if noise_rate >= tc["fp_rate_widen"]:
            action = "widen"
            proposed["high_pct"] = _clamp(current["high_pct"] * tc["widen_factor"], tc["min_high_pct"], tc["max_high_pct"])
            # Negative lower bands widen farther below zero.
            proposed["low_pct"] = _clamp(current["low_pct"] * tc["widen_factor"], tc["min_low_pct"], tc["max_low_pct"])
            proposed["critical_pct"] = _clamp(current["critical_pct"] * tc["widen_factor"], tc["min_critical_pct"], tc["max_critical_pct"])
            if tc["also_bump_warn_hits_on_widen"]:
                proposed["warn_after_hits"] = min(5, int(current["warn_after_hits"]) + 1)
                proposed["critical_after_hits"] = max(proposed["warn_after_hits"], min(8, int(current["critical_after_hits"]) + 1))
        elif fp_rate <= tc["fp_rate_tighten"] and tp_rate >= tc["tp_rate_tighten_min"]:
            action = "tighten"
            proposed["high_pct"] = _clamp(current["high_pct"] * tc["tighten_factor"], tc["min_high_pct"], tc["max_high_pct"])
            proposed["low_pct"] = _clamp(current["low_pct"] * tc["tighten_factor"], tc["min_low_pct"], tc["max_low_pct"])
            proposed["critical_pct"] = _clamp(current["critical_pct"] * tc["tighten_factor"], tc["min_critical_pct"], tc["max_critical_pct"])

        # Round for readability
        for k in ("high_pct", "low_pct", "critical_pct"):
            proposed[k] = round(float(proposed[k]), 2)

        if action == "none" or proposed == current:
            skipped.append({
                "series_id": sid,
                "reason": f"no_change action={action} fp_rate={fp_rate:.2f} noise_rate={noise_rate:.2f} tp_rate={tp_rate:.2f}",
                "labels": labs,
            })
            continue

        changes.append({
            "series_id": sid,
            "action": action,
            "samples": total,
            "fp_rate": round(fp_rate, 3),
            "noise_rate": round(noise_rate, 3),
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
        if not _get_ops_pc(new_cfg, sid)["enabled"]:
            raise ValueError(f"Refusing to enable disabled point_change detector for {sid}")
        row = overrides.get(sid)
        if not isinstance(row, dict):
            row = {}
            overrides[sid] = row
        pc = row.get("point_change")
        if not isinstance(pc, dict):
            pc = {"enabled": True}
            row["point_change"] = pc
        pc.setdefault("enabled", True)
        pc["high_pct"] = float(to["high_pct"])
        pc["low_pct"] = float(to["low_pct"])
        pc["critical_pct"] = float(to["critical_pct"])
        pc["warn_after_hits"] = int(to["warn_after_hits"])
        pc["critical_after_hits"] = int(to["critical_after_hits"])

    cfg_path = Path(CONFIG_PATH)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = cfg_path.with_name(f"{cfg_path.name}.bak_tune_{ts}")
    original_mode = None
    if cfg_path.is_file():
        original_mode = stat.S_IMODE(cfg_path.stat().st_mode)
        backup.write_bytes(cfg_path.read_bytes())

    serialized = json.dumps(new_cfg, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{cfg_path.name}.", suffix=".tmp", dir=str(cfg_path.parent)
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        if original_mode is not None:
            os.chmod(temporary_path, original_mode)
        os.replace(temporary_path, cfg_path)
        if hasattr(os, "O_DIRECTORY"):
            try:
                directory_fd = os.open(str(cfg_path.parent), os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass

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
