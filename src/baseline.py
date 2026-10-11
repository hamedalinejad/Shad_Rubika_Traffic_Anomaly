"""
Baseline Builder — precise statistical reference table.

Key: series_id + year + month + weekday_index + slot_index
All pure numeric statistics. No ML.
Large traffic values (12–14 digits) use float64 carefully.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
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
from src.colors import info, ok, warn, err, title, dim

logger = setup_logger("baseline")

DEFAULT_WINDOW_DAYS = 120
MIN_SAMPLES_READY = 7

# Column order in output (stable, documented)
BASELINE_COLUMNS = [
    "series_id",
    "year",
    "month",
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


def _fmt_num(x: float, digits: int = 0) -> str:
    """Format large traffic numbers without scientific noise when possible."""
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "n/a"
    if digits == 0:
        return f"{x:,.0f}"
    return f"{x:,.{digits}f}"


def _mad(values: np.ndarray) -> float:
    """
    Median Absolute Deviation.
    MAD = median(|x_i - median(x)|)
    """
    n = values.size
    if n == 0:
        return float("nan")
    med = float(np.median(values))
    return float(np.median(np.abs(values - med)))


def _percentile(values: np.ndarray, q: float) -> float:
    """Linear percentile; q in [0, 100]."""
    if values.size == 0:
        return float("nan")
    return float(np.percentile(values, q, method="linear"))


def _group_stats(values: np.ndarray, min_samples: int) -> dict[str, Any]:
    """
    Compute one group's statistics with careful handling of edge cases.
    values must be finite float64 1-D array.
    """
    n = int(values.size)
    if n == 0:
        return {}

    # Sort once for median/percentiles consistency on large ints-as-float
    # np.median/percentile already sort internally; keep explicit clean array
    v = np.sort(values, kind="mergesort")

    med = float(np.median(v))
    mad_val = float(np.median(np.abs(v - med)))

    mean_val = float(np.mean(v))
    # Sample std (ddof=1); defined only for n > 1
    if n > 1:
        std_val = float(np.std(v, ddof=1))
    else:
        std_val = 0.0

    p10 = float(np.percentile(v, 10, method="linear"))
    p25 = float(np.percentile(v, 25, method="linear"))
    p75 = float(np.percentile(v, 75, method="linear"))
    p90 = float(np.percentile(v, 90, method="linear"))
    iqr = p75 - p25

    vmin = float(v[0])
    vmax = float(v[-1])

    status = "READY" if n >= min_samples else "INSUFFICIENT"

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
        "iqr": iqr,
        "min": vmin,
        "max": vmax,
        "status": status,
    }


class BaselineBuilder:
    """
    Build baseline table from prepared historical traffic data.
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
        self.meta: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # CLI helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _step(num: int, total: int, msg: str) -> None:
        print(f"  {info(f'[{num}/{total}]')} {msg}")

    @staticmethod
    def _line() -> None:
        print(dim("  " + "─" * 56))

    # ------------------------------------------------------------------
    # Load
    # ------------------------------------------------------------------
    def load_historical(self) -> pd.DataFrame:
        path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical file not found: {short_path(path)}\n"
                "  Run menu option 1 first."
            )

        df = pd.read_parquet(path)

        required = {
            "series_id",
            "timestamp_ms",
            "value",
            "year",
            "month",
            "weekday_index",
            "slot_index",
            "date",
        }
        missing = sorted(required - set(df.columns))
        if missing:
            raise ValueError(
                f"Historical file missing columns: {missing}\n"
                "  Re-run menu option 1 to rebuild history."
            )

        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="coerce")
        df["year"] = pd.to_numeric(df["year"], errors="coerce")
        df["month"] = pd.to_numeric(df["month"], errors="coerce")
        df["weekday_index"] = pd.to_numeric(df["weekday_index"], errors="coerce")
        df["slot_index"] = pd.to_numeric(df["slot_index"], errors="coerce")

        before = len(df)
        df = df.dropna(
            subset=[
                "timestamp_ms",
                "value",
                "year",
                "month",
                "weekday_index",
                "slot_index",
            ]
        )
        # Keep only finite positive-scale traffic if needed; do not drop zeros blindly
        df = df[np.isfinite(df["value"].to_numpy(dtype=np.float64))]
        df = df.sort_values("timestamp_ms").reset_index(drop=True)

        # Enforce dtypes
        df["timestamp_ms"] = df["timestamp_ms"].astype("int64")
        df["value"] = df["value"].astype("float64")
        df["year"] = df["year"].astype("int64")
        df["month"] = df["month"].astype("int64")
        df["weekday_index"] = df["weekday_index"].astype("int64")
        df["slot_index"] = df["slot_index"].astype("int64")

        # Basic range checks
        bad_month = int((~df["month"].between(1, 12)).sum())
        bad_slot = int((~df["slot_index"].between(0, 719)).sum())
        bad_wd = int((~df["weekday_index"].between(0, 6)).sum())

        self.meta["rows_loaded"] = before
        self.meta["rows_after_clean"] = len(df)
        self.meta["dropped_rows"] = before - len(df)
        self.meta["bad_month_rows"] = bad_month
        self.meta["bad_slot_rows"] = bad_slot
        self.meta["bad_weekday_rows"] = bad_wd
        self.meta["value_min"] = float(df["value"].min()) if len(df) else None
        self.meta["value_max"] = float(df["value"].max()) if len(df) else None

        if df.empty:
            raise RuntimeError("No valid rows left after cleaning historical data.")

        self.df = df
        return df

    # ------------------------------------------------------------------
    # Rolling window
    # ------------------------------------------------------------------
    def apply_window(self) -> pd.DataFrame:
        if self.df is None or self.df.empty:
            raise RuntimeError("No data loaded.")

        df = self.df
        max_ts = int(df["timestamp_ms"].max())
        max_dt = datetime.fromtimestamp(max_ts / 1000.0, tz=timezone.utc)
        min_dt = max_dt - timedelta(days=int(self.window_days))
        min_ts = int(min_dt.timestamp() * 1000)

        windowed = df.loc[df["timestamp_ms"] >= min_ts].copy()
        windowed = windowed.reset_index(drop=True)

        if windowed.empty:
            raise RuntimeError(
                f"No rows inside the last {self.window_days} days window."
            )

        self.meta["window_days"] = int(self.window_days)
        self.meta["window_start_ts"] = min_ts
        self.meta["window_end_ts"] = max_ts
        self.meta["window_start"] = str(windowed["date"].min())
        self.meta["window_end"] = str(windowed["date"].max())
        self.meta["rows_in_window"] = len(windowed)
        self.meta["rows_total_clean"] = len(df)

        self.df = windowed
        return windowed

    # ------------------------------------------------------------------
    # Compute baseline
    # ------------------------------------------------------------------
    def compute_baseline(self) -> pd.DataFrame:
        if self.df is None or self.df.empty:
            raise RuntimeError("No data after window filter.")

        df = self.df
        group_cols = ["series_id", "year", "month", "weekday_index", "slot_index"]

        records: list[dict[str, Any]] = []
        grouped = df.groupby(group_cols, sort=True, observed=True)
        n_groups = grouped.ngroups
        done = 0
        t0 = time.perf_counter()

        for key, grp in grouped:
            series_id, year, month, weekday_index, slot_index = key
            values = grp["value"].to_numpy(dtype=np.float64, copy=False)
            values = values[np.isfinite(values)]
            if values.size == 0:
                continue

            stats = _group_stats(values, self.min_samples)
            if not stats:
                continue

            records.append(
                {
                    "series_id": series_id,
                    "year": int(year),
                    "month": int(month),
                    "weekday_index": int(weekday_index),
                    "slot_index": int(slot_index),
                    **stats,
                }
            )
            done += 1

        elapsed = time.perf_counter() - t0
        baseline = pd.DataFrame.from_records(records)

        if not baseline.empty:
            baseline = baseline[BASELINE_COLUMNS]
            baseline = baseline.sort_values(
                ["series_id", "year", "month", "weekday_index", "slot_index"]
            ).reset_index(drop=True)

            # Final dtype safety for large numbers
            for col in [
                "median", "mad", "mean", "std",
                "p10", "p25", "p75", "p90", "iqr", "min", "max",
            ]:
                baseline[col] = baseline[col].astype("float64")
            baseline["count"] = baseline["count"].astype("int64")

        ready = int((baseline["status"] == "READY").sum()) if len(baseline) else 0
        insuf = int((baseline["status"] == "INSUFFICIENT").sum()) if len(baseline) else 0

        self.meta["groups_seen"] = int(n_groups)
        self.meta["total_slots"] = len(baseline)
        self.meta["ready_slots"] = ready
        self.meta["insufficient_slots"] = insuf
        self.meta["min_samples"] = int(self.min_samples)
        self.meta["compute_seconds"] = round(elapsed, 3)
        self.meta["built_at_utc"] = datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

        # Distribution helpers for report
        if len(baseline):
            self.meta["count_min"] = int(baseline["count"].min())
            self.meta["count_max"] = int(baseline["count"].max())
            self.meta["count_median"] = float(baseline["count"].median())
            self.meta["median_of_medians"] = float(baseline["median"].median())
            self.meta["ready_ratio"] = round(ready / len(baseline), 4)
        else:
            self.meta["count_min"] = 0
            self.meta["count_max"] = 0
            self.meta["count_median"] = 0.0
            self.meta["median_of_medians"] = None
            self.meta["ready_ratio"] = 0.0

        self.baseline = baseline
        return baseline

    # ------------------------------------------------------------------
    # Save
    # ------------------------------------------------------------------
    def save(self) -> Path:
        if self.baseline is None:
            raise RuntimeError("Baseline not computed.")

        DATA_BASELINE.mkdir(parents=True, exist_ok=True)
        DATA_REPORTS.mkdir(parents=True, exist_ok=True)

        version = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.meta["baseline_version"] = version
        self.meta["series_id"] = self.series_id
        self.meta["group_key"] = [
            "series_id", "year", "month", "weekday_index", "slot_index"
        ]
        self.meta["columns"] = list(BASELINE_COLUMNS)

        parquet_path = DATA_BASELINE / "baseline_current.parquet"
        csv_path = DATA_BASELINE / "baseline_current.csv"
        ver_path = DATA_BASELINE / f"baseline_{version}.parquet"
        report_path = DATA_REPORTS / "baseline_report.json"

        self.baseline.to_parquet(parquet_path, index=False)
        self.baseline.to_csv(csv_path, index=False)
        self.baseline.to_parquet(ver_path, index=False)

        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(self.meta, f, ensure_ascii=False, indent=2)

        self.meta["files"] = {
            "parquet": short_path(parquet_path),
            "csv": short_path(csv_path),
            "versioned": short_path(ver_path),
            "report": short_path(report_path),
        }
        return parquet_path

    # ------------------------------------------------------------------
    # Final report (CLI)
    # ------------------------------------------------------------------
    def print_report(self) -> None:
        b = self.baseline
        m = self.meta

        print()
        print(title("  BASELINE REPORT"))
        self._line()
        print(f"  Series        : {self.series_id}")
        print(f"  Group key     : year + month + weekday + slot")
        print(f"  Window        : last {m.get('window_days')} days")
        print(f"  Range         : {m.get('window_start')}  →  {m.get('window_end')}")
        print(f"  Rows in window: {m.get('rows_in_window', 0):,}")
        self._line()
        print(f"  Slots total   : {m.get('total_slots', 0):,}")
        print(f"  READY         : {ok(str(m.get('ready_slots', 0)))}")
        print(f"  INSUFFICIENT  : {warn(str(m.get('insufficient_slots', 0)))}")
        print(f"  READY ratio   : {m.get('ready_ratio', 0):.1%}")
        print(f"  Min samples   : {m.get('min_samples')}")
        print(f"  Count range   : {m.get('count_min')} … {m.get('count_max')}  "
              f"(median {m.get('count_median')})")
        self._line()

        mom = m.get("median_of_medians")
        if mom is not None:
            print(f"  Median of medians : {_fmt_num(mom)}")
        vmin = m.get("value_min")
        vmax = m.get("value_max")
        if vmin is not None and vmax is not None:
            print(f"  Raw value range   : {_fmt_num(vmin)} … {_fmt_num(vmax)}")
        print(f"  Compute time      : {m.get('compute_seconds')} s")
        self._line()

        if b is not None and not b.empty:
            ready = b[b["status"] == "READY"].head(5)
            if len(ready):
                print(title("  Sample READY slots"))
                for _, r in ready.iterrows():
                    print(
                        f"    {int(r['year'])}-{int(r['month']):02d} "
                        f"wd={int(r['weekday_index'])} "
                        f"slot={int(r['slot_index']):03d}  "
                        f"n={int(r['count']):2d}  "
                        f"med={_fmt_num(r['median'])}  "
                        f"mad={_fmt_num(r['mad'])}"
                    )
                self._line()

        print(ok(f"  Version : {m.get('baseline_version')}"))
        files = m.get("files") or {}
        print(dim(f"  Output  : {files.get('parquet', 'data/baseline/baseline_current.parquet')}"))
        print(dim(f"           {files.get('csv', 'data/baseline/baseline_current.csv')}"))
        print(dim(f"           {files.get('report', 'data/reports/baseline_report.json')}"))
        print()

    # ------------------------------------------------------------------
    # Pipeline
    # ------------------------------------------------------------------
    def run(
        self,
        window_days: Optional[int] = None,
        interactive_window: bool = True,
    ) -> Path:
        total_steps = 5
        print()
        print(title("  BUILD BASELINE"))
        print(dim("  Statistics only — year + month in key"))
        print()

        # Step 1 — load
        self._step(1, total_steps, "Loading historical data...")
        self.load_historical()
        print(dim(
            f"         rows={self.meta['rows_after_clean']:,}  "
            f"dropped={self.meta['dropped_rows']:,}"
        ))

        # Step 2 — window
        self._step(2, total_steps, "Selecting rolling window...")
        if window_days is not None:
            self.window_days = int(window_days)
        elif interactive_window:
            print(dim(f"         Default: {DEFAULT_WINDOW_DAYS} days"))
            raw = input("         Window days [Enter=default]: ").strip()
            if raw:
                try:
                    self.window_days = max(7, int(raw))
                except ValueError:
                    print(warn("         Invalid input — using default."))
                    self.window_days = DEFAULT_WINDOW_DAYS

        self.apply_window()
        print(dim(
            f"         {self.meta['window_start']} → {self.meta['window_end']}  "
            f"({self.meta['rows_in_window']:,} rows)"
        ))

        # Step 3 — compute
        self._step(3, total_steps, "Computing group statistics...")
        self.compute_baseline()
        print(dim(
            f"         slots={self.meta['total_slots']:,}  "
            f"READY={self.meta['ready_slots']:,}  "
            f"INSUFFICIENT={self.meta['insufficient_slots']:,}  "
            f"({self.meta['compute_seconds']}s)"
        ))

        # Step 4 — save
        self._step(4, total_steps, "Saving baseline files...")
        path = self.save()
        print(dim(f"         {short_path(path)}"))

        # Step 5 — report
        self._step(5, total_steps, "Done.")
        self.print_report()
        return path
