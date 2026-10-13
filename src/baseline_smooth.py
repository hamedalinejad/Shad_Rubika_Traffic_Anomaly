"""
Experimental baseline: N-point centered median smooth, then same slot stats.
Default N=5. TEST ONLY — does not replace raw baseline.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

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
from src.colors import info, ok, warn, title, dim

logger = setup_logger("baseline_smooth")

MIN_SAMPLES_READY = 7
GROUP_COLS = ["series_id", "weekday_index", "slot_index"]
DEFAULT_SMOOTH_WINDOW = 5

BASELINE_COLUMNS = [
    "series_id",
    "weekday_index",
    "slot_index",
    "count",
    "median",
    "mad",
    "mean",
    "std",
    "p10",
    "p25",
    "p75",
    "p90",
    "iqr",
    "min",
    "max",
    "status",
]


def short_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


def _group_stats(values: np.ndarray, min_samples: int) -> dict[str, Any]:
    n = int(values.size)
    if n == 0:
        return {}
    v = np.sort(values, kind="mergesort")
    med = int(round(float(np.median(v))))
    mad_val = int(round(float(np.median(np.abs(v - med)))))
    mean_val = int(round(float(np.mean(v))))
    std_val = int(round(float(np.std(v, ddof=1)))) if n > 1 else 0
    p10 = int(round(float(np.percentile(v, 10, method="linear"))))
    p25 = int(round(float(np.percentile(v, 25, method="linear"))))
    p75 = int(round(float(np.percentile(v, 75, method="linear"))))
    p90 = int(round(float(np.percentile(v, 90, method="linear"))))
    return {
        "count": n,
        "median": med,
        "mad": mad_val,
        "mean": mean_val,
        "std": std_val,
        "p10": p10,
        "p25": p25,
        "p75": p75,
        "p90": p90,
        "iqr": int(p75 - p25),
        "min": int(round(float(v[0]))),
        "max": int(round(float(v[-1]))),
        "status": "READY" if n >= min_samples else "INSUFFICIENT",
    }


class SmoothBaselineBuilder:
    """Build experimental baseline from N-point median-smoothed series."""

    def __init__(
        self,
        series_id: str = SERIES_ID,
        min_samples: int = MIN_SAMPLES_READY,
        smooth_window: int = DEFAULT_SMOOTH_WINDOW,
    ):
        self.series_id = series_id
        self.min_samples = min_samples
        self.smooth_window = int(smooth_window) if smooth_window and smooth_window > 0 else DEFAULT_SMOOTH_WINDOW
        if self.smooth_window % 2 == 0:
            self.smooth_window += 1  # force odd window for clean center
        self.df: Optional[pd.DataFrame] = None
        self.baseline: Optional[pd.DataFrame] = None
        self.meta: dict[str, Any] = {}

    def load_and_smooth(self) -> pd.DataFrame:
        path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical not found: {short_path(path)}\n  Run option 1 first."
            )
        df = pd.read_parquet(path)
        df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="coerce")
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df = df.dropna(subset=["timestamp_ms", "value", "weekday_index", "slot_index"])
        df = df.sort_values("timestamp_ms").reset_index(drop=True)

        # Centered 3-point median; edges use min_periods=1
        df["value_smooth"] = (
            df["value"]
            .rolling(window=self.smooth_window, center=True, min_periods=1)
            .median()
        )
        df["value_smooth"] = df["value_smooth"].round().astype("int64")

        self.meta["rows"] = len(df)
        self.meta["smooth_window"] = self.smooth_window
        self.meta["smooth_method"] = "rolling_median_center"
        self.meta["date_min"] = str(df["date"].min()) if "date" in df.columns else None
        self.meta["date_max"] = str(df["date"].max()) if "date" in df.columns else None
        self.df = df
        return df

    def compute(self) -> pd.DataFrame:
        if self.df is None or self.df.empty:
            raise RuntimeError("No data loaded.")

        df = self.df
        records: list[dict[str, Any]] = []
        t0 = time.perf_counter()
        grouped = df.groupby(GROUP_COLS, sort=True, observed=True)

        for key, grp in grouped:
            series_id, weekday_index, slot_index = key
            values = grp["value_smooth"].to_numpy(dtype=np.float64, copy=False)
            values = values[np.isfinite(values)]
            if values.size == 0:
                continue
            stats = _group_stats(values, self.min_samples)
            if not stats:
                continue
            records.append({
                "series_id": series_id,
                "weekday_index": int(weekday_index),
                "slot_index": int(slot_index),
                **stats,
            })

        elapsed = time.perf_counter() - t0
        baseline = pd.DataFrame.from_records(records)
        if not baseline.empty:
            baseline = baseline[BASELINE_COLUMNS]
            baseline = baseline.sort_values(
                ["series_id", "weekday_index", "slot_index"]
            ).reset_index(drop=True)
            for col in BASELINE_COLUMNS:
                if col in ("series_id", "status"):
                    continue
                baseline[col] = baseline[col].round().astype("int64")

        ready = int((baseline["status"] == "READY").sum()) if len(baseline) else 0
        insuf = int((baseline["status"] == "INSUFFICIENT").sum()) if len(baseline) else 0

        self.meta.update({
            "series_id": self.series_id,
            "group_key": list(GROUP_COLS),
            "total_slots": len(baseline),
            "ready_slots": ready,
            "insufficient_slots": insuf,
            "min_samples": self.min_samples,
            "compute_seconds": round(elapsed, 3),
            "built_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "mode": f"smooth{self.smooth_window}_test",
            "count_min": int(baseline["count"].min()) if len(baseline) else 0,
            "count_max": int(baseline["count"].max()) if len(baseline) else 0,
            "median_of_medians": int(baseline["median"].median()) if len(baseline) else None,
        })
        self.baseline = baseline
        return baseline

    def save(self) -> Path:
        if self.baseline is None:
            raise RuntimeError("Baseline not computed.")

        DATA_BASELINE.mkdir(parents=True, exist_ok=True)
        DATA_REPORTS.mkdir(parents=True, exist_ok=True)

        tag = f"smooth{self.smooth_window}"
        parquet_path = DATA_BASELINE / f"baseline_{tag}_current.parquet"
        csv_path = DATA_BASELINE / f"baseline_{tag}_current.csv"
        report_path = DATA_REPORTS / f"baseline_{tag}_report.json"

        self.baseline.to_parquet(parquet_path, index=False)
        self.baseline.to_csv(csv_path, index=False)

        version = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.meta["baseline_version"] = version
        self.meta["columns"] = list(BASELINE_COLUMNS)
        self.meta["files"] = {
            "parquet": short_path(parquet_path),
            "csv": short_path(csv_path),
            "report": short_path(report_path),
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(self.meta, f, ensure_ascii=False, indent=2)

        return parquet_path

    def run(self) -> Path:
        print()
        print(title(f"  BUILD BASELINE (smooth-{self.smooth_window})  [TEST ONLY]"))
        print(dim(f"  value <- median of {self.smooth_window} consecutive points (centered)"))
        print(dim("  Does NOT replace raw baseline"))
        print()

        print(f"  {info('[1/3]')} Load historical + smooth...")
        self.load_and_smooth()
        print(dim(f"         rows={self.meta['rows']:,}  window={self.smooth_window}"))

        print(f"  {info('[2/3]')} Compute slot statistics...")
        self.compute()
        print(dim(
            f"         slots={self.meta['total_slots']:,}  "
            f"READY={self.meta['ready_slots']:,}  "
            f"INSUFFICIENT={self.meta['insufficient_slots']:,}"
        ))

        print(f"  {info('[3/3]')} Save...")
        path = self.save()
        print(dim(f"         {short_path(path)}"))

        print()
        print(title(f"  SMOOTH-{self.smooth_window} BASELINE REPORT"))
        print(dim("  " + "─" * 50))
        print(f"  Mode           : smooth-{self.smooth_window} (TEST)")
        print(f"  Rows           : {self.meta.get('rows', 0):,}")
        print(f"  Range          : {self.meta.get('date_min')} → {self.meta.get('date_max')}")
        print(f"  Slots READY    : {ok(str(self.meta.get('ready_slots', 0)))}")
        print(f"  Count range    : {self.meta.get('count_min')} … {self.meta.get('count_max')}")
        mom = self.meta.get("median_of_medians")
        if mom is not None:
            print(f"  Median of meds : {mom:,}")
        print(dim("  " + "─" * 50))
        print(ok(f"  Version : {self.meta.get('baseline_version')}"))
        print(dim(f"  Output  : data/baseline/baseline_smooth{self.smooth_window}_current.parquet"))
        print(dim(f"           data/reports/baseline_smooth{self.smooth_window}_report.json"))
        print()
        return path


# Backward-compatible alias
Smooth3BaselineBuilder = SmoothBaselineBuilder
