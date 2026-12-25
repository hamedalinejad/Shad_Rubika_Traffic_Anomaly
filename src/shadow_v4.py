"""Causal challenger, one-step intervals and separately issued forecasts."""
from contextlib import closing
import sqlite3
import time

import numpy as np
import pandas as pd

from collector_v4.grid import DAY_MS, GRID_MS, MAX_OFFSET_MS
from src.baseline_v4 import DAY, adaptive_candidate

LEVELS = (("normal", .68), ("warning", .90), ("critical", .975))


def compare(values, model, stop, cfg, sid):
    floor = cfg["series"][sid]["minimum_log_width"]
    # Only one-step forecasts are calibrated here. Multi-step errors are
    # evaluated separately at the actual time of issue.
    start = max(0, stop - (cfg["calibration_days"] + 10) * DAY)
    section = slice(start, stop + 1)
    y = values[section]
    ref = model["expected"][section]
    x = np.log1p(y)
    center, weights, frozen = adaptive_candidate(x, np.log1p(ref), floor, diagnostics=True)
    with np.errstate(invalid="ignore"):
        prediction = np.expm1(center)
    # Reference-only fallback is a real prediction. Preserve its errors in
    # evaluation, but avoid training the scale on persistent guarded shifts.
    error = pd.Series(np.abs(x - center)).where(~frozen)
    # Normalize with lagged local scale so calm and volatile hours need
    # different widths even when the long-run error distributions agree.
    past = error.shift(1)
    scale = past.rolling(90, min_periods=30).median().fillna(
        past.rolling(DAY, min_periods=60).median()).clip(lower=floor / 3)
    scores = (error / scale).shift(1).rolling(
        cfg["calibration_days"] * DAY, min_periods=cfg["minimum_calibration_slots"])
    paired = np.isfinite(y) & np.isfinite(prediction) & np.isfinite(ref)
    paired[:-7 * DAY - 1] = False
    paired[-1] = False
    total = y[paired].sum()

    def wape(a):
        return round(float(100 * np.abs(y[paired] - a[paired]).sum() / total), 4) if total else None

    stats = dict(samples=int(paired.sum()), reference_wape=wape(ref),
                 candidate_wape=wape(prediction), mode="shadow_only",
                 latest_weight=float(weights[-2]), guarded=bool(frozen[-1]))
    arrays = {"shadow": prediction}
    for level, q in LEVELS:
        width = (scale * scores.quantile(q)).clip(lower=floor * q).to_numpy()
        with np.errstate(invalid="ignore", over="ignore"):
            lo = np.expm1(np.maximum(0, center - width))
            hi = np.expm1(center + width)
        valid = paired & np.isfinite(lo) & np.isfinite(hi)
        inside = (lo <= y) & (y <= hi)
        stats[level] = dict(target=q, samples=int(valid.sum()),
                            coverage=round(float(100 * inside[valid].mean()), 2) if valid.any() else None)
        arrays[level + "Low"], arrays[level + "High"] = lo, hi
    for name, array in arrays.items():
        output = np.full(len(values), np.nan)
        output[section] = array
        model[name] = output
    return stats


def issue(path, payload):
    """First issue wins. Only match measured slots strictly after issuance."""
    data = payload["data"]
    dates = data["time"]
    now = time.time_ns() // 1_000_000
    origin = payload["info"]["latest"]
    idx = (origin - dates[0]) // GRID_MS
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS forecasts(
            target INTEGER PRIMARY KEY, issued INTEGER, origin INTEGER,
            reference REAL, candidate REAL, actual REAL, source INTEGER)""")
        db.execute("DELETE FROM forecasts WHERE target < ?", (now - 30 * DAY_MS,))
        for target, issued in db.execute(
                "SELECT target,issued FROM forecasts WHERE actual IS NULL AND target<=?", (origin,)).fetchall():
            k = (target - dates[0]) // GRID_MS
            if 0 <= k <= idx and data["value"][k] is not None and data["source"][k] > issued:
                db.execute("UPDATE forecasts SET actual=?,source=? WHERE target=?",
                           (data["value"][k], data["source"][k], target))
        # Source can be a minute earlier than the normalized slot. Leave
        # extra time for commit and skip stale feeds. Never backdate issues.
        issued = time.time_ns() // 1_000_000
        if 0 <= issued - origin <= 8 * 60_000:
            for k in range(idx + 1, len(dates)):
                if dates[k] <= issued + MAX_OFFSET_MS + 5000:
                    continue
                base, first, shadow = data["expected"][k], data["expected"][idx+1], data["shadow"][idx+1]
                if None not in (base, first, shadow):
                    correction = (np.log1p(shadow) - np.log1p(first)) * np.exp(-(k-idx-1)/12)
                    estimate = float(np.expm1(max(0., np.log1p(base) + correction)))
                    if np.isfinite(estimate):
                        db.execute("INSERT OR IGNORE INTO forecasts VALUES(?,?,?,?,?,NULL,NULL)",
                                   (dates[k], issued, origin, base, estimate))
                break
        row = db.execute("""SELECT count(*),100*sum(abs(reference-actual))/nullif(sum(actual),0),
                            100*sum(abs(candidate-actual))/nullif(sum(actual),0),avg(target-issued)/1000
                            FROM forecasts WHERE actual IS NOT NULL AND target>=?""",
                         (now - 7 * DAY_MS,)).fetchone()
        return dict(zip(("samples", "reference", "candidate", "mean_lead_seconds"), row))
