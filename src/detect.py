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

MAD_SCALE = 1.4826

# Primary thresholds (slightly tighter than first version)
THRESH_HIGH_PCT = 15.0
THRESH_LOW_PCT = -20.0
THRESH_ROBUST_Z = 2.5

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
    if mad is None or mad == 0 or (isinstance(mad, float) and np.isnan(mad)):
        return 0.0
    return abs(value - median) / (MAD_SCALE * mad)


def _label_pct(dev: float, high: float, low: float) -> str:
    if dev >= high:
        return "HIGH"
    if dev <= low:
        return "LOW"
    return "OK"


def _label_z(value: float, median: float, z: float, zmax: float) -> str:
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
        return df.sort_values("timestamp_ms").tail(n).reset_index(drop=True)

    def _ref(self, row):
        return self.lookup.get((int(row["weekday_index"]), int(row["slot_index"])))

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
                f"HIGH={c.get('HIGH',0)}  LOW={c.get('LOW',0)}"
            )
        print()

        # ---- Threshold sensitivity on same points ----
        print(title("  Threshold sets (L1 % only) on same points"))
        print(dim("  " + "─" * 50))
        for ts in THRESHOLD_SETS:
            h = l = ok_n = 0
            for _, row in df.iterrows():
                ref = self._ref(row)
                if ref is None:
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
        if ref is None:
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
                f"HIGH={c.get('HIGH',0)}  LOW={c.get('LOW',0)}"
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
