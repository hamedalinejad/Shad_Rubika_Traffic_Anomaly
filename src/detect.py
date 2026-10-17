"""
Quick multi-method detection test against baseline.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from src.utils import (
    DATA_BASELINE,
    DATA_HISTORICAL,
    ROOT_DIR,
    SERIES_ID,
    setup_logger,
)
from src.colors import info, ok, warn, err, title, dim

logger = setup_logger("detect")

from src.config import (
    THRESH_HIGH_PCT,
    THRESH_LOW_PCT,
    THRESH_ROBUST_Z,
    MAD_SCALE,
    NEIGHBOR_RADIUS,
)

# Alternate sets for comparison
THRESHOLD_SETS = [
    {"name": "tight",  "high": 12.0, "low": -15.0, "z": 2.0},
    {"name": "mid",    "high": 15.0, "low": -20.0, "z": 2.5},
    {"name": "loose",  "high": 20.0, "low": -30.0, "z": 3.0},
]


def short_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


def _dev_pct(value: float, median: float) -> float:
    if median == 0:
        return 0.0 if value == 0 else 100.0
    return (value - median) / median * 100.0


def _robust_z(value: float, median: float, mad: float) -> float:
    """Return robust z-score; zero MAD must not hide a real deviation."""
    if mad is None or not np.isfinite(mad) or mad < 0:
        return float("nan")

    deviation = abs(value - median)
    if mad == 0:
        return 0.0 if deviation == 0 else float("inf")

    scale = MAD_SCALE * mad
    if not np.isfinite(scale) or scale <= 0:
        return 0.0 if deviation == 0 else float("inf")
    return deviation / scale


def _baseline_ready(ref) -> bool:
    """Do not classify points against a baseline explicitly marked insufficient."""
    if ref is None:
        return False
    return str(getattr(ref, "status", "READY") or "READY").upper() == "READY"


def _label_pct(dev: float, high: float, low: float) -> str:
    if dev >= high:
        return "HIGH"
    if dev <= low:
        return "LOW"
    return "OK"


def _label_z(value: float, median: float, z: float, zmax: float) -> str:
    if np.isnan(z):
        return "INSUFFICIENT"
    if z >= zmax:
        return "HIGH" if value >= median else "LOW"
    return "OK"


def _label_quantile(value: float, p10: float, p90: float) -> str:
    if value > p90:
        return "HIGH"
    if value < p10:
        return "LOW"
    return "OK"


def _color_label(lab: str) -> str:
    if lab in ("OK", "NORMAL"):
        return ok(lab)
    if lab in ("HIGH", "LOW", "ANOMALY_HIGH", "ANOMALY_LOW"):
        return err(lab)
    return dim(lab)


class QuickDetector:
    def __init__(self, series_id: str = SERIES_ID):
        self.series_id = series_id
        self.baseline: Optional[pd.DataFrame] = None
        self.lookup: dict = {}

    def load_baseline(self) -> pd.DataFrame:
        path = DATA_BASELINE / "baseline_current.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Baseline not found: {short_path(path)}\n  Run option 6 first."
            )
        b = pd.read_parquet(path)
        self.baseline = b
        self.lookup = {
            (
                str(getattr(r, "series_id", self.series_id)),
                int(r.weekday_index),
                int(r.slot_index),
            ): r
            for r in b.itertuples(index=False)
        }
        return b

    def load_last_points(self, n: int = 30) -> pd.DataFrame:
        path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical not found: {short_path(path)}\n  Run option 1 first."
            )
        df = pd.read_parquet(path)
        return df.sort_values("timestamp_ms").tail(n).reset_index(drop=True)

    def _ref(self, row):
        series_id = str(row.get("series_id", self.series_id))
        return self.lookup.get(
            (series_id, int(row["weekday_index"]), int(row["slot_index"]))
        )

    def run_quick_test(self, n: int = 30) -> None:
        print()
        print(title("  QUICK TEST"))
        print(dim("  Last N points vs baseline | multi-method comparison"))
        print()

        self.load_baseline()
        df = self.load_last_points(n)

        # ---- Table: mid thresholds + all 3 methods ----
        print(dim("  Methods:"))
        print(dim("    L1 = % vs median     (mid: +15% / -20%)"))
        print(dim("    L2 = robust z (MAD)  (mid: z>=2.5)"))
        print(dim("    L3 = outside p10–p90"))
        print(dim("  " + "─" * 78))
        print(
            f"  {'TIME':<6} {'VALUE':>14} {'MED':>14} "
            f"{'DEV%':>6} {'L1':>4} {'Z':>5} {'L2':>4} {'L3':>4}"
        )
        print(dim("  " + "─" * 78))

        counts = {
            "L1": {"OK": 0, "HIGH": 0, "LOW": 0},
            "L2": {"OK": 0, "HIGH": 0, "LOW": 0},
            "L3": {"OK": 0, "HIGH": 0, "LOW": 0},
        }

        for _, row in df.iterrows():
            ref = self._ref(row)
            value = float(row["value"])
            if ref is None:
                print(f"  {row.get('time','?'):<6}  NO_BASELINE")
                continue
            if not _baseline_ready(ref):
                print(
                    f"  {row.get('time','?'):<6}  INSUFFICIENT_BASELINE "
                    f"(count={getattr(ref, 'count', '?')})"
                )
                continue

            med = float(ref.median)
            mad = float(ref.mad)
            p10 = float(ref.p10)
            p90 = float(ref.p90)
            dev = _dev_pct(value, med)
            z = _robust_z(value, med, mad)

            l1 = _label_pct(dev, THRESH_HIGH_PCT, THRESH_LOW_PCT)
            l2 = _label_z(value, med, z, THRESH_ROBUST_Z)
            l3 = _label_quantile(value, p10, p90)

            for k, lab in (("L1", l1), ("L2", l2), ("L3", l3)):
                counts[k][lab] = counts[k].get(lab, 0) + 1

            print(
                f"  {str(row.get('time','')):<6} "
                f"{int(round(value)):>14,} {int(med):>14,} "
                f"{dev:>5.1f}% {_color_label(l1):>12} "
                f"{z:>5.2f} {_color_label(l2):>12} {_color_label(l3):>12}"
            )

        print(dim("  " + "─" * 78))
        print(title("  Counts on these points (mid thresholds)"))
        for method in ("L1", "L2", "L3"):
            c = counts[method]
            print(
                f"  {method}:  OK={c.get('OK',0)}  "
                f"HIGH={c.get('HIGH',0)}  LOW={c.get('LOW',0)}  "
                f"INSUFFICIENT={c.get('INSUFFICIENT',0)}"
            )
        print()

        # ---- Threshold sensitivity on same points ----
        print(title("  Threshold sets (L1 % only) on same points"))
        print(dim("  " + "─" * 50))
        for ts in THRESHOLD_SETS:
            h = l = ok_n = 0
            for _, row in df.iterrows():
                ref = self._ref(row)
                if not _baseline_ready(ref):
                    continue
                dev = _dev_pct(float(row["value"]), float(ref.median))
                lab = _label_pct(dev, ts["high"], ts["low"])
                if lab == "HIGH":
                    h += 1
                elif lab == "LOW":
                    l += 1
                else:
                    ok_n += 1
            print(
                f"  {ts['name']:<6}  +{ts['high']:.0f}% / {ts['low']:.0f}%  →  "
                f"OK={ok_n}  HIGH={h}  LOW={l}"
            )
        print()

        # ---- Stress scenarios on last point ----
        if not len(df):
            return
        last = df.iloc[-1]
        ref = self._ref(last)
        if not _baseline_ready(ref):
            return

        med = float(ref.median)
        mad = float(ref.mad)
        p10 = float(ref.p10)
        p90 = float(ref.p90)

        print(title("  Stress on last point (synthetic)"))
        print(dim(f"  base value={int(round(float(last['value']))):,}  median={int(med):,}"))
        print(dim("  " + "─" * 70))
        print(f"  {'CASE':<8} {'VALUE':>14} {'DEV%':>7} {'L1':>5} {'Z':>5} {'L2':>5} {'L3':>5}")
        print(dim("  " + "─" * 70))

        cases = [
            ("-40%", 0.60),
            ("-25%", 0.75),
            ("-15%", 0.85),
            ("real", 1.00),
            ("+15%", 1.15),
            ("+25%", 1.25),
            ("+40%", 1.40),
        ]
        for tag, factor in cases:
            value = float(last["value"]) * factor
            dev = _dev_pct(value, med)
            z = _robust_z(value, med, mad)
            l1 = _label_pct(dev, THRESH_HIGH_PCT, THRESH_LOW_PCT)
            l2 = _label_z(value, med, z, THRESH_ROBUST_Z)
            l3 = _label_quantile(value, p10, p90)
            print(
                f"  {tag:<8} {int(round(value)):>14,} {dev:>6.1f}% "
                f"{_color_label(l1):>12} {z:>5.2f} "
                f"{_color_label(l2):>12} {_color_label(l3):>12}"
            )

        print(dim("  " + "─" * 70))
        print()
        print(title("  How to read"))
        print(dim("  L1 (%): simple, explainable to manager"))
        print(dim("  L2 (MAD z): less fooled by a few extreme history points"))
        print(dim("  L3 (p10-p90): flags outside usual band; can be noisier"))
        print(dim("  Agreement of 2+ methods = higher confidence"))
        print()



class SmoothQuickDetector(QuickDetector):
    """Quick test against smooth-N baseline; points smoothed the same way."""

    def __init__(self, series_id: str = SERIES_ID, smooth_window: int = 5):
        super().__init__(series_id=series_id)
        self.smooth_window = int(smooth_window) if smooth_window and smooth_window > 0 else 5
        if self.smooth_window % 2 == 0:
            self.smooth_window += 1
        self.baseline_name = f"baseline_smooth{self.smooth_window}_current.parquet"

    def load_baseline(self) -> pd.DataFrame:
        path = DATA_BASELINE / self.baseline_name
        if not path.exists():
            raise FileNotFoundError(
                f"Smooth-{self.smooth_window} baseline not found: {short_path(path)}\n"
                f"  Run menu option 8 first (smooth-{self.smooth_window})."
            )
        b = pd.read_parquet(path)
        self.baseline = b
        self.lookup = {
            (int(r.weekday_index), int(r.slot_index)): r
            for r in b.itertuples(index=False)
        }
        return b

    def load_last_points(self, n: int = 30) -> pd.DataFrame:
        path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical not found: {short_path(path)}\n  Run option 1 first."
            )
        df = pd.read_parquet(path)
        df = df.sort_values("timestamp_ms").reset_index(drop=True)
        pad = self.smooth_window + 2
        take = min(len(df), n + pad)
        chunk = df.tail(take).copy()
        chunk["value"] = (
            chunk["value"]
            .rolling(window=self.smooth_window, center=True, min_periods=1)
            .median()
            .round()
        )
        return chunk.tail(n).reset_index(drop=True)

    def run_quick_test(self, n: int = 30) -> None:
        print()
        print(title(f"  QUICK TEST (smooth-{self.smooth_window})  [TEST ONLY]"))
        print(dim(f"  Baseline + points use {self.smooth_window}-point median smooth"))
        print()
        self.load_baseline()
        df = self.load_last_points(n)

        print(dim("  Methods: L1 mid +15/-20 | L2 z>=2.5 | L3 p10-p90"))
        print(dim("  " + "─" * 78))
        print(
            f"  {'TIME':<6} {'VALUE':>14} {'MED':>14} "
            f"{'DEV%':>6} {'L1':>4} {'Z':>5} {'L2':>4} {'L3':>4}"
        )
        print(dim("  " + "─" * 78))

        counts = {
            "L1": {"OK": 0, "HIGH": 0, "LOW": 0},
            "L2": {"OK": 0, "HIGH": 0, "LOW": 0},
            "L3": {"OK": 0, "HIGH": 0, "LOW": 0},
        }

        for _, row in df.iterrows():
            ref = self._ref(row)
            value = float(row["value"])
            if ref is None:
                print(f"  {row.get('time','?'):<6}  NO_BASELINE")
                continue
            if not _baseline_ready(ref):
                print(
                    f"  {row.get('time','?'):<6}  INSUFFICIENT_BASELINE "
                    f"(count={getattr(ref, 'count', '?')})"
                )
                continue

            med = float(ref.median)
            mad = float(ref.mad)
            p10 = float(ref.p10)
            p90 = float(ref.p90)
            dev = _dev_pct(value, med)
            z = _robust_z(value, med, mad)
            l1 = _label_pct(dev, THRESH_HIGH_PCT, THRESH_LOW_PCT)
            l2 = _label_z(value, med, z, THRESH_ROBUST_Z)
            l3 = _label_quantile(value, p10, p90)
            for k, lab in (("L1", l1), ("L2", l2), ("L3", l3)):
                counts[k][lab] = counts[k].get(lab, 0) + 1
            print(
                f"  {str(row.get('time','')):<6} "
                f"{int(round(value)):>14,} {int(med):>14,} "
                f"{dev:>5.1f}% {_color_label(l1):>12} "
                f"{z:>5.2f} {_color_label(l2):>12} {_color_label(l3):>12}"
            )

        print(dim("  " + "─" * 78))
        for method in ("L1", "L2", "L3"):
            c = counts[method]
            print(
                f"  {method}:  OK={c.get('OK',0)}  "
                f"HIGH={c.get('HIGH',0)}  LOW={c.get('LOW',0)}  "
                f"INSUFFICIENT={c.get('INSUFFICIENT',0)}"
            )
        print()

        if not len(df):
            return
        last = df.iloc[-1]
        ref = self._ref(last)
        if ref is None:
            return
        med = float(ref.median)
        mad = float(ref.mad)
        p10 = float(ref.p10)
        p90 = float(ref.p90)
        print(title(f"  Stress on last smooth-{self.smooth_window} point"))
        print(dim("  " + "─" * 70))
        for tag, factor in [
            ("-40%", 0.60), ("-25%", 0.75), ("-15%", 0.85),
            ("real", 1.00), ("+15%", 1.15), ("+25%", 1.25), ("+40%", 1.40),
        ]:
            value = float(last["value"]) * factor
            dev = _dev_pct(value, med)
            z = _robust_z(value, med, mad)
            l1 = _label_pct(dev, THRESH_HIGH_PCT, THRESH_LOW_PCT)
            l2 = _label_z(value, med, z, THRESH_ROBUST_Z)
            l3 = _label_quantile(value, p10, p90)
            print(
                f"  {tag:<8} {int(round(value)):>14,} {dev:>6.1f}% "
                f"{_color_label(l1):>12} {z:>5.2f} "
                f"{_color_label(l2):>12} {_color_label(l3):>12}"
            )
        print(dim("  " + "─" * 70))
        print(dim("  Compare with option 7 (raw). This path is TEST ONLY."))
        print()



class NeighborhoodQuickDetector(QuickDetector):
    """
    Raw baseline test with ±N slot temporal neighborhood.
    Supports last-N points and noon-band sampling.
    TEST ONLY.
    """

    def _score_window(self, window: pd.DataFrame, centers: list[int], radius: int, title_suffix: str) -> dict:
        print()
        print(title(f"  {title_suffix}"))
        print(dim(f"  Window: center ±{radius}  =>  {2*radius+1} slots | points={len(centers)}"))
        print(dim("  " + "─" * 82))
        print(
            f"  {'DATE':<12} {'TIME':<6} {'DEV%':>6} {'L1':>4} {'L2':>4} "
            f"{'N_L1':>4} {'N_L2':>4}  NOTE"
        )
        print(dim("  " + "─" * 82))

        stats = {
            "total": 0,
            "alert_alone": 0,
            "alert_neighbors": 0,
            "neighbors_only": 0,
            "ok": 0,
            "l1_low": 0,
            "l1_high": 0,
            "l2_low": 0,
            "l2_high": 0,
        }

        for ci in centers:
            row = window.iloc[ci]
            ref = self._ref(row)
            if ref is None:
                print(f"  {str(row.get('date','')):<12} {str(row.get('time','?')):<6}  NO_BASELINE")
                continue
            if not _baseline_ready(ref):
                print(
                    f"  {str(row.get('date','')):<12} {str(row.get('time','?')):<6}  "
                    f"INSUFFICIENT_BASELINE (count={getattr(ref, 'count', '?')})"
                )
                continue

            value = float(row["value"])
            med = float(ref.median)
            mad = float(ref.mad)
            dev = _dev_pct(value, med)
            z = _robust_z(value, med, mad)
            l1 = _label_pct(dev, THRESH_HIGH_PCT, THRESH_LOW_PCT)
            l2 = _label_z(value, med, z, THRESH_ROBUST_Z)

            n_l1_flags = 0
            n_l2_flags = 0
            for d in range(-radius, radius + 1):
                if d == 0:
                    continue
                j = ci + d
                if j < 0 or j >= len(window):
                    continue
                nrow = window.iloc[j]
                nref = self._ref(nrow)
                if not _baseline_ready(nref):
                    continue
                nv = float(nrow["value"])
                ndev = _dev_pct(nv, float(nref.median))
                nz = _robust_z(nv, float(nref.median), float(nref.mad))
                nl1 = _label_pct(ndev, THRESH_HIGH_PCT, THRESH_LOW_PCT)
                nl2 = _label_z(nv, float(nref.median), nz, THRESH_ROBUST_Z)
                if nl1 != "OK":
                    n_l1_flags += 1
                if nl2 != "OK":
                    n_l2_flags += 1

            c1 = l1 != "OK"
            c2 = l2 != "OK"
            if c1 or c2:
                if n_l1_flags >= 1 or n_l2_flags >= 1:
                    note = "ALERT+neighbors"
                    stats["alert_neighbors"] += 1
                else:
                    note = "ALERT alone"
                    stats["alert_alone"] += 1
            else:
                if n_l1_flags >= 2 or n_l2_flags >= 2:
                    note = "neighbors only"
                    stats["neighbors_only"] += 1
                else:
                    note = "ok"
                    stats["ok"] += 1

            stats["total"] += 1
            if l1 == "LOW":
                stats["l1_low"] += 1
            elif l1 == "HIGH":
                stats["l1_high"] += 1
            if l2 == "LOW":
                stats["l2_low"] += 1
            elif l2 == "HIGH":
                stats["l2_high"] += 1

            note_s = (
                err(note) if note.startswith("ALERT")
                else (warn(note) if note == "neighbors only" else dim(note))
            )
            print(
                f"  {str(row.get('date','')):<12} {str(row.get('time','')):<6} "
                f"{dev:>5.1f}% {_color_label(l1):>12} {_color_label(l2):>12} "
                f"{n_l1_flags:>4} {n_l2_flags:>4}  {note_s}"
            )

        print(dim("  " + "─" * 82))
        print(title("  Summary"))
        print(
            f"  points={stats['total']}  ok={stats['ok']}  "
            f"ALERT+neighbors={stats['alert_neighbors']}  "
            f"ALERT alone={stats['alert_alone']}  "
            f"neighbors_only={stats['neighbors_only']}"
        )
        print(
            f"  L1 HIGH/LOW={stats['l1_high']}/{stats['l1_low']}  "
            f"L2 HIGH/LOW={stats['l2_high']}/{stats['l2_low']}"
        )
        print()
        return stats

    def run_neighborhood_test(
        self,
        n: int = 60,
        radius: int = 3,
        mode: str = "both",
    ) -> None:
        print()
        print(title(f"  QUICK TEST (raw ±{radius} slots)  [TEST ONLY]"))
        print(dim("  Modes: last points | noon band 11:00-14:00 | both"))
        print(dim("  L1 mid +15/-20 | L2 z>=2.5"))
        print()

        self.load_baseline()
        path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(f"Historical not found: {short_path(path)}")
        full = pd.read_parquet(path).sort_values("timestamp_ms").reset_index(drop=True)

        # ensure hour column
        if "hour" not in full.columns:
            if "time" in full.columns:
                full["hour"] = full["time"].astype(str).str.slice(0, 2).astype(int)
            else:
                raise RuntimeError("Need hour or time column in historical data.")

        def run_last():
            nn = min(n, len(full))
            start = len(full) - nn
            lo = max(0, start - radius)
            window = full.iloc[lo:].reset_index(drop=True)
            centers = list(range(start - lo, len(window)))
            return self._score_window(
                window, centers, radius,
                f"LAST {nn} POINTS (end of series)",
            )

        def run_noon():
            noon = full[(full["hour"] >= 11) & (full["hour"] < 14)].copy()
            if noon.empty:
                print(warn("  No points in noon band 11:00-14:00."))
                return {}
            noon = noon.reset_index(drop=True)
            nn = min(n, len(noon))
            # take last nn noon-band points (most recent noons)
            start = len(noon) - nn
            lo = max(0, start - radius)
            window = noon.iloc[lo:].reset_index(drop=True)
            centers = list(range(start - lo, len(window)))
            # note: neighbor indices are within noon-filtered series (not wall-clock adjacent if gaps between days)
            # For true temporal neighbors across full series, map back — better use full series mask
            return self._score_window(
                window, centers, radius,
                f"NOON BAND 11:00-14:00  (last {nn} noon-slot points)",
            )

        def run_noon_temporal():
            """Noon points scored with neighbors from full timeline (true ±3 slots)."""
            mask = (full["hour"] >= 11) & (full["hour"] < 14)
            idxs = full.index[mask].tolist()
            if not idxs:
                print(warn("  No points in noon band 11:00-14:00."))
                return {}
            idxs = idxs[-n:] if len(idxs) > n else idxs
            # window = full with pad
            lo = max(0, idxs[0] - radius)
            hi = min(len(full), idxs[-1] + radius + 1)
            window = full.iloc[lo:hi].reset_index(drop=True)
            # centers: positions in window
            centers = [i - lo for i in idxs]
            return self._score_window(
                window, centers, radius,
                f"NOON 11:00-14:00  (last {len(idxs)} points, true ±{radius} timeline)",
            )

        mode = (mode or "both").lower().strip()
        if mode in ("1", "last"):
            run_last()
        elif mode in ("2", "noon"):
            run_noon_temporal()
        else:
            run_last()
            run_noon_temporal()

        print(title("  Legend"))
        print(dim("  N_L1 / N_L2 = neighbors in ±radius that flag on L1 / L2"))
        print(dim("  ALERT alone     = center anomaly, neighbors calm"))
        print(dim("  ALERT+neighbors = center + >=1 neighbor flag (more credible)"))
        print(dim("  neighbors only  = center OK, several neighbors flag"))
        print()
