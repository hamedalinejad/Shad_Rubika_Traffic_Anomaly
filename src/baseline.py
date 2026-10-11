"""
Baseline Builder Module
Rolling seasonal statistics for SHAD/RUBIKA traffic.
All pure statistical computations — no ML.
Handles very large traffic values (12–14 digits) via float64.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from src.utils import (
    DATA_HISTORICAL,
    DATA_BASELINE,
    DATA_REPORTS,
    ROOT_DIR,
    SERIES_ID,
    setup_logger,
)
from src.colors import C, info, ok, warn, err, title, dim

logger = setup_logger("baseline")

# ---------------------------------------------------------------------------
# Config defaults (can later move to YAML)
# ---------------------------------------------------------------------------
DEFAULT_WINDOW_DAYS = 120
MIN_SAMPLES_READY = 7
MAD_SCALE = 1.4826  # consistency constant with normal std


def short_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


def _mad(x: np.ndarray) -> float:
    """Median Absolute Deviation — robust scale estimator."""
    if len(x) == 0:
        return np.nan
    med = np.median(x)
    return float(np.median(np.abs(x - med)))


def _safe_percentile(x: np.ndarray, q: float) -> float:
    if len(x) == 0:
        return np.nan
    return float(np.percentile(x, q))


class BaselineBuilder:
    """
    Build rolling seasonal baseline from prepared historical data.

    Key: series_id + year + month + weekday_index + slot_index
    Window: last N days (default 120)
    """

    def __init__(
        self,
        series_id: str = SERIES_ID,
        window_days: int = DEFAULT_WINDOW_DAYS,
        min_samples: int = MIN_SAMPLES_READY,
    ):
        self.series_id = series_id
        self.window_days = window_days
        self.min_samples = min_samples
        self.df: Optional[pd.DataFrame] = None
        self.baseline: Optional[pd.DataFrame] = None
        self.meta: dict = {}

    # ------------------------------------------------------------------
    # Load historical
    # ------------------------------------------------------------------
    def load_historical(self) -> pd.DataFrame:
        path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical file not found: {short_path(path)}\n"
                "Run option 1 (Prepare Historical Data) first."
            )

        df = pd.read_parquet(path)

        required = {
            "series_id", "timestamp_ms", "value",
            "year", "month", "weekday_index", "slot_index", "date",
        }
        missing = required - set(df.columns)
        if missing:
            raise ValueError(
                f"Historical file missing columns: {missing}\n"
                "Re-run option 1 (Prepare Historical Data) to refresh the file."
            )

        # Ensure numeric precision for large traffic values
        df["value"] = pd.to_numeric(df["value"], errors="coerce").astype("float64")
        df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="coerce").astype("int64")
        df["year"] = pd.to_numeric(df["year"], errors="coerce").astype("int64")
        df["month"] = pd.to_numeric(df["month"], errors="coerce").astype("int64")
        df = df.dropna(subset=["timestamp_ms", "value", "year", "month"])
        df = df.sort_values("timestamp_ms").reset_index(drop=True)

        self.df = df
        logger.info(f"Loaded historical rows: {len(df):,}")
        return df

    # ------------------------------------------------------------------
    # Apply rolling window
    # ------------------------------------------------------------------
    def apply_window(self) -> pd.DataFrame:
        if self.df is None or self.df.empty:
            raise RuntimeError("No data loaded.")

        df = self.df
        max_ts = int(df["timestamp_ms"].max())
        max_dt = pd.to_datetime(max_ts, unit="ms", utc=True)
        min_dt = max_dt - timedelta(days=self.window_days)
        min_ts = int(min_dt.timestamp() * 1000)

        windowed = df[df["timestamp_ms"] >= min_ts].copy()

        self.meta["window_days"] = self.window_days
        self.meta["window_start_ts"] = min_ts
        self.meta["window_end_ts"] = max_ts
        self.meta["window_start"] = str(windowed["date"].min()) if len(windowed) else None
        self.meta["window_end"] = str(windowed["date"].max()) if len(windowed) else None
        self.meta["rows_in_window"] = len(windowed)
        self.meta["rows_total"] = len(df)

        self.df = windowed.reset_index(drop=True)
        logger.info(
            f"Rolling window: last {self.window_days} days → "
            f"{len(windowed):,} rows ({self.meta['window_start']} → {self.meta['window_end']})"
        )
        return self.df

    # ------------------------------------------------------------------
    # Compute all statistics per group
    # ------------------------------------------------------------------
    def compute_baseline(self) -> pd.DataFrame:
        if self.df is None or self.df.empty:
            raise RuntimeError("No data after window filter.")

        df = self.df
        # Full calendar key: year + month keep periods separate and avoid boundary mix
        group_cols = ["series_id", "year", "month", "weekday_index", "slot_index"]

        records = []
        grouped = df.groupby(group_cols, sort=True)

        for key, grp in grouped:
            series_id, year, month, weekday_index, slot_index = key
            values = grp["value"].to_numpy(dtype=np.float64)
            values = values[np.isfinite(values)]
            n = len(values)

            if n == 0:
                continue

            med = float(np.median(values))
            mad_val = _mad(values)
            mean_val = float(np.mean(values))
            std_val = float(np.std(values, ddof=1)) if n > 1 else 0.0

            p10 = _safe_percentile(values, 10)
            p25 = _safe_percentile(values, 25)
            p75 = _safe_percentile(values, 75)
            p90 = _safe_percentile(values, 90)
            iqr = p75 - p25 if np.isfinite(p75) and np.isfinite(p25) else np.nan

            vmin = float(np.min(values))
            vmax = float(np.max(values))

            status = "READY" if n >= self.min_samples else "INSUFFICIENT"

            records.append({
                "series_id": series_id,
                "year": int(year),
                "month": int(month),
                "weekday_index": int(weekday_index),
                "slot_index": int(slot_index),
                "count": int(n),
                "median": med,
                "mad": mad_val,
                "mean": mean_val,
                "std": std_val,
                "p10": p10,
                "p25": p25,
                "p75": p75,
                "p90": p90,
                "iqr": iqr,
                "min": vmin,
                "max": vmax,
                "status": status,
            })

        baseline = pd.DataFrame.from_records(records)

        # Stable sort
        if not baseline.empty:
            baseline = baseline.sort_values(
                ["series_id", "year", "month", "weekday_index", "slot_index"]
            ).reset_index(drop=True)

        self.baseline = baseline

        ready = int((baseline["status"] == "READY").sum()) if len(baseline) else 0
        insuf = int((baseline["status"] == "INSUFFICIENT").sum()) if len(baseline) else 0

        self.meta["total_slots"] = len(baseline)
        self.meta["ready_slots"] = ready
        self.meta["insufficient_slots"] = insuf
        self.meta["min_samples"] = self.min_samples
        self.meta["built_at"] = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

        logger.info(f"Baseline slots: {len(baseline):,}  READY={ready:,}  INSUFFICIENT={insuf:,}")
        return baseline

    # ------------------------------------------------------------------
    # Save outputs
    # ------------------------------------------------------------------
    def save(self) -> Path:
        if self.baseline is None:
            raise RuntimeError("Baseline not computed.")

        DATA_BASELINE.mkdir(parents=True, exist_ok=True)
        DATA_REPORTS.mkdir(parents=True, exist_ok=True)

        version = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        self.meta["baseline_version"] = version

        # Current (active)
        parquet_path = DATA_BASELINE / "baseline_current.parquet"
        csv_path = DATA_BASELINE / "baseline_current.csv"
        self.baseline.to_parquet(parquet_path, index=False)
        self.baseline.to_csv(csv_path, index=False)

        # Versioned copy
        ver_path = DATA_BASELINE / f"baseline_{version}.parquet"
        self.baseline.to_parquet(ver_path, index=False)

        # Report
        report = {
            **self.meta,
            "series_id": self.series_id,
            "columns": list(self.baseline.columns),
        }
        report_path = DATA_REPORTS / "baseline_report.json"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

        logger.info(f"Saved: {short_path(parquet_path)}")
        logger.info(f"Saved: {short_path(csv_path)}")
        logger.info(f"Versioned: {short_path(ver_path)}")

        return parquet_path

    # ------------------------------------------------------------------
    # Pretty CLI summary
    # ------------------------------------------------------------------
    def print_summary(self) -> None:
        b = self.baseline
        m = self.meta

        print()
        print(title("  BASELINE BUILD SUMMARY"))
        print(dim("  " + "─" * 58))
        print(f"  Series           : {info(self.series_id)}")
        print(f"  Window           : last {m.get('window_days')} days")
        print(f"  Window range     : {m.get('window_start')}  →  {m.get('window_end')}")
        print(f"  Rows in window   : {m.get('rows_in_window', 0):,}")
        print(dim("  " + "─" * 58))
        print(f"  Total slots      : {m.get('total_slots', 0):,}")
        print(f"  READY            : {ok(str(m.get('ready_slots', 0)))}")
        print(f"  INSUFFICIENT     : {warn(str(m.get('insufficient_slots', 0)))}")
        print(f"  Min samples      : {m.get('min_samples')}")
        print(dim("  " + "─" * 58))

        if b is not None and not b.empty:
            # Sample stats for readability (use scientific for huge numbers)
            med_sample = b["median"].median()
            print(f"  Median of medians: {med_sample:,.0f}")
            print(f"  Columns stored   : count, median, mad, mean, std,")
            print(f"                     p10, p25, p75, p90, iqr, min, max, status")
            print(dim("  " + "─" * 58))

            # Show a few READY examples
            ready = b[b["status"] == "READY"].head(3)
            if len(ready):
                print(title("  Sample READY slots:"))
                for _, r in ready.iterrows():
                    print(
                        f"    {int(r['year'])}-{int(r['month']):02d} "
                        f"wd={int(r['weekday_index'])} slot={int(r['slot_index']):3d}  "
                        f"n={int(r['count']):2d}  median={r['median']:,.0f}  "
                        f"mad={r['mad']:,.0f}"
                    )

        print(dim("  " + "─" * 58))
        print(ok(f"  Version: {m.get('baseline_version')}"))
        print(dim(f"  Files  : data/baseline/baseline_current.parquet"))
        print(dim(f"           data/baseline/baseline_current.csv"))
        print(dim(f"           data/reports/baseline_report.json"))
        print()

    # ------------------------------------------------------------------
    # Full pipeline
    # ------------------------------------------------------------------
    def run(
        self,
        window_days: Optional[int] = None,
        interactive_window: bool = True,
    ) -> Path:
        print()
        print(title("  [3] Build Baseline"))
        print(dim("  Pure statistics — no ML"))
        print()

        self.load_historical()

        if window_days is not None:
            self.window_days = window_days
        elif interactive_window:
            print(f"  Default rolling window: {DEFAULT_WINDOW_DAYS} days")
            raw = input("  Enter window days (or press Enter for default): ").strip()
            if raw:
                try:
                    self.window_days = max(7, int(raw))
                except ValueError:
                    print(warn("  Invalid number — using default."))
                    self.window_days = DEFAULT_WINDOW_DAYS

        self.apply_window()
        self.compute_baseline()
        path = self.save()
        self.print_summary()
        return path
