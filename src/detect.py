"""
Simple point detection against baseline.
Quick test: replay last N historical points.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from src.utils import (
    DATA_BASELINE,
    DATA_HISTORICAL,
    DATA_REPORTS,
    ROOT_DIR,
    SERIES_ID,
    setup_logger,
)
from src.colors import info, ok, warn, err, title, dim

logger = setup_logger("detect")

MAD_SCALE = 1.4826
THRESH_HIGH_PCT = 20.0   # +20%
THRESH_LOW_PCT = -30.0   # -30%
THRESH_ROBUST_Z = 3.0


def short_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


def _classify(value: float, median: float, mad: float) -> tuple[str, float, float]:
    """Return (label, deviation_percent, robust_z)."""
    if median is None or (isinstance(median, float) and np.isnan(median)):
        return "NO_BASELINE", float("nan"), float("nan")

    if median == 0:
        dev = 0.0 if value == 0 else 100.0
    else:
        dev = (value - median) / median * 100.0

    if mad is None or mad == 0 or (isinstance(mad, float) and np.isnan(mad)):
        rz = 0.0
    else:
        rz = abs(value - median) / (MAD_SCALE * mad)

    if dev >= THRESH_HIGH_PCT or rz >= THRESH_ROBUST_Z:
        # prefer direction from percent when possible
        if dev >= THRESH_HIGH_PCT:
            return "ANOMALY_HIGH", dev, rz
        if value >= median:
            return "ANOMALY_HIGH", dev, rz
        return "ANOMALY_LOW", dev, rz

    if dev <= THRESH_LOW_PCT:
        return "ANOMALY_LOW", dev, rz

    return "NORMAL", dev, rz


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
        # key: (weekday_index, slot_index)
        self.lookup = {
            (int(r.weekday_index), int(r.slot_index)): r
            for r in b.itertuples(index=False)
        }
        return b

    def load_last_points(self, n: int = 20) -> pd.DataFrame:
        path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical not found: {short_path(path)}\n  Run option 1 first."
            )
        df = pd.read_parquet(path)
        df = df.sort_values("timestamp_ms").tail(n).reset_index(drop=True)
        return df

    def score_row(self, row) -> dict:
        key = (int(row["weekday_index"]), int(row["slot_index"]))
        ref = self.lookup.get(key)
        value = float(row["value"])

        if ref is None:
            return {
                "date": str(row.get("date", "")),
                "time": str(row.get("time", "")),
                "value": int(round(value)),
                "median": None,
                "dev_pct": None,
                "robust_z": None,
                "label": "NO_BASELINE",
            }

        label, dev, rz = _classify(value, float(ref.median), float(ref.mad))
        return {
            "date": str(row.get("date", "")),
            "time": str(row.get("time", "")),
            "wd": int(row["weekday_index"]),
            "slot": int(row["slot_index"]),
            "value": int(round(value)),
            "median": int(ref.median),
            "mad": int(ref.mad),
            "dev_pct": round(dev, 1),
            "robust_z": round(rz, 2),
            "label": label,
            "status_bl": str(ref.status),
        }

    def run_quick_test(self, n: int = 20) -> list[dict]:
        print()
        print(title("  QUICK DETECTION TEST"))
        print(dim("  Compare last N historical points vs baseline"))
        print(dim(f"  Thresholds: HIGH +{THRESH_HIGH_PCT:.0f}% | LOW {THRESH_LOW_PCT:.0f}% | robust_z>={THRESH_ROBUST_Z}"))
        print()

        self.load_baseline()
        df = self.load_last_points(n)

        results = []
        counts = {"NORMAL": 0, "ANOMALY_HIGH": 0, "ANOMALY_LOW": 0, "NO_BASELINE": 0}

        print(dim("  " + "─" * 72))
        print(
            f"  {'DATE':<12} {'TIME':<6} {'VALUE':>16} {'MEDIAN':>16} "
            f"{'DEV%':>7} {'Z':>5}  LABEL"
        )
        print(dim("  " + "─" * 72))

        for _, row in df.iterrows():
            r = self.score_row(row)
            results.append(r)
            counts[r["label"]] = counts.get(r["label"], 0) + 1

            lab = r["label"]
            if lab == "NORMAL":
                lab_s = ok(lab)
            elif lab == "NO_BASELINE":
                lab_s = dim(lab)
            else:
                lab_s = err(lab)

            med = r["median"] if r["median"] is not None else 0
            dev = r["dev_pct"] if r["dev_pct"] is not None else 0.0
            rz = r["robust_z"] if r["robust_z"] is not None else 0.0
            print(
                f"  {r['date']:<12} {r['time']:<6} "
                f"{r['value']:>16,} {med:>16,} "
                f"{dev:>6.1f}% {rz:>5.2f}  {lab_s}"
            )

        print(dim("  " + "─" * 72))
        print(
            f"  {ok('NORMAL')}: {counts.get('NORMAL', 0)}   "
            f"{err('HIGH')}: {counts.get('ANOMALY_HIGH', 0)}   "
            f"{err('LOW')}: {counts.get('ANOMALY_LOW', 0)}   "
            f"none: {counts.get('NO_BASELINE', 0)}"
        )
        print(dim("  Note: points from history often look NORMAL (they built the baseline)."))
        print(dim("  To stress-test, we also inject +30% and -40% on the last point."))
        print()

        # Synthetic stress on last real point
        if len(df):
            last = df.iloc[-1]
            base = self.score_row(last)
            if base["median"] is not None:
                print(title("  Stress check on last point"))
                for factor, tag in ((1.30, "+30%"), (0.60, "-40%")):
                    fake = last.copy()
                    fake["value"] = float(last["value"]) * factor
                    r = self.score_row(fake)
                    lab = r["label"]
                    lab_s = ok(lab) if lab == "NORMAL" else err(lab)
                    print(
                        f"  {tag:<6} value={r['value']:>16,}  "
                        f"dev={r['dev_pct']:>6.1f}%  z={r['robust_z']:>5.2f}  {lab_s}"
                    )
                print()

        return results
