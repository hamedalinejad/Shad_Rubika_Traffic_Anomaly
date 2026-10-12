"""
Historical Data Preparation Module
Stages 1 to 6 + Gap Filling - Professional Implementation
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from src.utils import (
    DATA_RAW,
    DATA_HISTORICAL,
    DATA_REPORTS,
    ROOT_DIR,
    SERIES_ID,
    TIMEZONE_IRAN,
    WEEKDAY_MAP,
    WEEKDAY_NAMES,
    setup_logger,
)

logger = setup_logger("prepare_historical")

EXPECTED_DELTA_MS = 120_000  # 2 minutes


def short_path(path: Path) -> str:
    """Return path relative to project root for cleaner display."""
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


class HistoricalDataPreparer:
    """
    Professional pipeline for preparing historical traffic data.
    """

    def __init__(self, series_id: str = SERIES_ID):
        self.series_id = series_id
        self.df: Optional[pd.DataFrame] = None
        self.quality_report: dict = {}
        self.gaps: list[dict] = []

    # ------------------------------------------------------------------
    # Stage 1: Load, Clean, Merge
    # ------------------------------------------------------------------
    def stage1_load_and_clean(self, input_files: list[Path] | None = None) -> pd.DataFrame:
        logger.info("Stage 1 | Loading and cleaning raw files...")

        if input_files is None:
            input_files = sorted(DATA_RAW.glob("*.csv"))

        if not input_files:
            raise FileNotFoundError(f"No CSV files found in {short_path(DATA_RAW)}")

        frames = []
        for file_path in input_files:
            logger.info(f"  Reading: {file_path.name}")
            df = pd.read_csv(file_path, header=None)
            df = df.iloc[:, :2].copy()
            df.columns = ["timestamp_ms", "value"]
            df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="coerce")
            df["value"] = pd.to_numeric(df["value"], errors="coerce")
            df = df.dropna(subset=["timestamp_ms", "value"])
            frames.append(df)

        df = pd.concat(frames, ignore_index=True)

        before = len(df)
        df = df.drop_duplicates(subset=["timestamp_ms"], keep="last")
        removed = before - len(df)

        df = df.sort_values("timestamp_ms").reset_index(drop=True)
        df["series_id"] = self.series_id

        logger.info(f"  Total rows after clean: {len(df):,}")
        logger.info(f"  Duplicates removed: {removed:,}")

        self.df = df
        return df

    # ------------------------------------------------------------------
    # Stage 2: Time Conversion
    # ------------------------------------------------------------------
    def stage2_convert_time(self) -> pd.DataFrame:
        logger.info("Stage 2 | Converting timestamps to Asia/Tehran...")

        if self.df is None:
            raise RuntimeError("DataFrame is empty. Run stage1 first.")

        df = self.df
        df["datetime_iran"] = (
            pd.to_datetime(df["timestamp_ms"], unit="ms", utc=True)
            .dt.tz_convert(TIMEZONE_IRAN)
        )
        df["year"] = df["datetime_iran"].dt.year
        df["month"] = df["datetime_iran"].dt.month
        df["date"] = df["datetime_iran"].dt.strftime("%Y-%m-%d")
        df["time"] = df["datetime_iran"].dt.strftime("%H:%M")
        df["hour"] = df["datetime_iran"].dt.hour
        df["minute"] = df["datetime_iran"].dt.minute
        df["second"] = df["datetime_iran"].dt.second

        self.df = df
        logger.info("  Time conversion completed.")
        return df

    # ------------------------------------------------------------------
    # Stage 3: Time Features
    # ------------------------------------------------------------------
    def stage3_build_time_features(self) -> pd.DataFrame:
        logger.info("Stage 3 | Building time features...")

        if self.df is None:
            raise RuntimeError("DataFrame is empty.")

        df = self.df
        py_weekday = df["datetime_iran"].dt.weekday
        df["weekday_index"] = py_weekday.map(WEEKDAY_MAP)
        df["weekday"] = df["weekday_index"].map(WEEKDAY_NAMES)
        df["slot_index"] = (df["hour"] * 60 + df["minute"]) // 2

        invalid_slots = df[~df["slot_index"].between(0, 719)]
        if len(invalid_slots) > 0:
            logger.warning(f"  Found {len(invalid_slots)} rows with invalid slot_index")

        self.df = df
        logger.info("  Time features created.")
        return df

    # ------------------------------------------------------------------
    # Stage 4: Filter by Date Range
    # ------------------------------------------------------------------
    def stage4_filter_range(self) -> pd.DataFrame:
        logger.info("Stage 4 | Filtering date range...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        df = self.df
        min_dt = df["datetime_iran"].min()
        max_dt = df["datetime_iran"].max()
        min_date = df["date"].min()
        max_date = df["date"].max()

        min_weekday = WEEKDAY_NAMES[WEEKDAY_MAP[min_dt.weekday()]]
        max_weekday = WEEKDAY_NAMES[WEEKDAY_MAP[max_dt.weekday()]]

        print("\n" + "=" * 65)
        print("Available data range in historical file:")
        print(f"  From : {min_dt.strftime('%Y-%m-%d %H:%M:%S')}  ({min_weekday})")
        print(f"  To   : {max_dt.strftime('%Y-%m-%d %H:%M:%S')}  ({max_weekday})")
        print("=" * 65)

        while True:
            start_input = input("Enter START date (YYYY-MM-DD) or press Enter for earliest: ").strip()
            end_input   = input("Enter END   date (YYYY-MM-DD) or press Enter for latest  : ").strip()

            start_date = start_input if start_input else min_date
            end_date   = end_input   if end_input   else max_date

            try:
                pd.to_datetime(start_date)
                pd.to_datetime(end_date)
                if start_date > end_date:
                    print("START date cannot be after END date. Please try again.")
                    continue
                break
            except Exception:
                print("Invalid date format. Please use YYYY-MM-DD.")

        mask = (df["date"] >= start_date) & (df["date"] <= end_date)
        df_filtered = df.loc[mask].copy().reset_index(drop=True)

        logger.info(f"  Filtered rows: {len(df_filtered):,}  (from {start_date} to {end_date})")

        self.df = df_filtered
        self.quality_report["filter_start"] = start_date
        self.quality_report["filter_end"] = end_date
        return df_filtered

    # ------------------------------------------------------------------
    # Stage 5: Data Quality & Gap Detection (detailed)
    # ------------------------------------------------------------------
    def stage5_data_quality(self) -> dict:
        logger.info("Stage 5 | Running data quality checks...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        df = self.df

        total_rows = len(df)
        null_ts = int(df["timestamp_ms"].isna().sum())
        null_val = int(df["value"].isna().sum())
        duplicates = int(df.duplicated(subset=["timestamp_ms"]).sum())

        # --- Detect real gaps (at least one missing 2-min point) ---
        # Slight jitter above 120s (e.g. 2.1–2.5 min) is NOT a missing point.
        # missing_points = max(0, round(delta / 120s) - 1)
        deltas = df["timestamp_ms"].diff()
        self.gaps = []
        jitter_over_2min = 0

        for idx in df.index[1:]:
            prev_row = df.loc[idx - 1]
            curr_row = df.loc[idx]
            missing_ms = int(curr_row["timestamp_ms"] - prev_row["timestamp_ms"])
            if missing_ms <= 0:
                continue

            steps = missing_ms / EXPECTED_DELTA_MS
            missing_points = max(0, int(round(steps)) - 1)

            if missing_points <= 0:
                # Consecutive samples; interval only slightly irregular
                if missing_ms > EXPECTED_DELTA_MS:
                    jitter_over_2min += 1
                continue

            self.gaps.append({
                "from_ts": int(prev_row["timestamp_ms"]),
                "to_ts": int(curr_row["timestamp_ms"]),
                "from_time": f"{prev_row['date']} {prev_row['time']}",
                "to_time": f"{curr_row['date']} {curr_row['time']}",
                "missing_points": int(missing_points),
                "gap_minutes": round(missing_ms / 60000, 1),
            })

        # Date coverage
        date_counts = df.groupby("date").size()
        days_present = len(date_counts)
        expected_per_day = 720
        incomplete_days = int((date_counts < expected_per_day * 0.95).sum())
        total_missing_points = sum(g["missing_points"] for g in self.gaps)

        report = {
            "series_id": self.series_id,
            "total_rows": total_rows,
            "null_timestamp": null_ts,
            "null_value": null_val,
            "duplicate_timestamps": duplicates,
            "missing_gaps_count": len(self.gaps),
            "total_missing_points": total_missing_points,
            "timing_jitter_intervals": jitter_over_2min,
            "days_present": days_present,
            "incomplete_days": incomplete_days,
            "date_min": str(df["date"].min()),
            "date_max": str(df["date"].max()),
            "status": "PASS" if null_ts == 0 and null_val == 0 else "WARNING",
            "gaps": self.gaps,
        }

        self.quality_report.update(report)

        df["is_valid"] = True
        self.df = df

        # --- Clear quality report ---
        print("\n" + "-" * 65)
        print("DATA QUALITY SUMMARY")
        print("-" * 65)
        print(f"  Total rows              : {total_rows:,}")
        print(f"  Real gaps (missing pts) : {len(self.gaps)}")
        print(f"  Total missing points    : {total_missing_points}")
        print(f"  Timing jitter only      : {jitter_over_2min}  (no point missing)")
        print(f"  Incomplete days         : {incomplete_days}")
        print(f"  Status                  : {report['status']}")

        if self.gaps:
            print("\n  Real gaps (at least 1 missing point):")
            for i, g in enumerate(self.gaps, 1):
                print(
                    f"    {i:2d}. {g['from_time']}  -->  {g['to_time']}   "
                    f"({g['missing_points']} missing, {g['gap_minutes']} min)"
                )
        else:
            print("\n  No real gaps detected.")
        print("-" * 65)

        logger.info(f"  Quality Status: {report['status']}")
        logger.info(f"  Total rows     : {total_rows:,}")
        logger.info(f"  Real gaps      : {len(self.gaps)}")
        logger.info(f"  Missing points : {total_missing_points}")
        logger.info(f"  Incomplete days: {incomplete_days}")

        return report

    # ------------------------------------------------------------------
    # Stage 6: Save Final Historical File
    # ------------------------------------------------------------------
    def stage6_save(self) -> Path:
        logger.info("Stage 6 | Saving final historical dataset...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        DATA_HISTORICAL.mkdir(parents=True, exist_ok=True)
        DATA_REPORTS.mkdir(parents=True, exist_ok=True)

        columns = [
            "series_id",
            "timestamp_ms",
            "value",
            "date",
            "time",
            "year",
            "month",
            "weekday",
            "weekday_index",
            "hour",
            "minute",
            "slot_index",
            "is_valid",
        ]

        df_final = self.df[columns].copy()

        parquet_path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        df_final.to_parquet(parquet_path, index=False)

        csv_path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.csv"
        df_final.to_csv(csv_path, index=False)

        report_path = DATA_REPORTS / "historical_quality_report.json"
        # Make gaps serializable
        report_to_save = {k: v for k, v in self.quality_report.items()}
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report_to_save, f, ensure_ascii=False, indent=2)

        logger.info(f"  Parquet saved : {short_path(parquet_path)}")
        logger.info(f"  CSV saved     : {short_path(csv_path)}")
        logger.info(f"  Report saved  : {short_path(report_path)}")

        print(f"\nFiles saved:")
        print(f"  → {short_path(parquet_path)}")
        print(f"  → {short_path(csv_path)}")
        print(f"  → {short_path(report_path)}")

        return parquet_path

    # ------------------------------------------------------------------
    # Gap Filling (best practical method)
    # ------------------------------------------------------------------
    def fill_gaps(self, method: str = "linear") -> pd.DataFrame:
        """
        Fill missing timestamps using the selected method.
        Best default for traffic: linear interpolation.
        """
        logger.info(f"Gap Filling | method={method}")

        hist_path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        if not hist_path.exists():
            raise FileNotFoundError(
                f"Historical file not found: {short_path(hist_path)}\n"
                "Please run 'Prepare Historical Data' first."
            )

        df = pd.read_parquet(hist_path)
        df = df.sort_values("timestamp_ms").reset_index(drop=True)

        if df.empty:
            raise RuntimeError("Historical file is empty.")

        original_count = len(df)

        # Build complete expected timeline
        min_ts = int(df["timestamp_ms"].min())
        max_ts = int(df["timestamp_ms"].max())
        full_range = np.arange(min_ts, max_ts + EXPECTED_DELTA_MS, EXPECTED_DELTA_MS)

        full_df = pd.DataFrame({"timestamp_ms": full_range})
        merged = full_df.merge(df, on="timestamp_ms", how="left")

        missing_before = int(merged["value"].isna().sum())
        logger.info(f"  Points before fill : {original_count:,}")
        logger.info(f"  Missing points     : {missing_before:,}")

        if missing_before == 0:
            print("\nNo missing points found. Nothing to fill.")
            return df

        # Interpolate value
        if method == "linear":
            merged["value"] = merged["value"].interpolate(method="linear", limit_direction="both")
        elif method == "ffill":
            merged["value"] = merged["value"].ffill().bfill()
        else:
            raise ValueError(f"Unknown method: {method}")

        # Rebuild time features for newly created rows
        merged["datetime_iran"] = (
            pd.to_datetime(merged["timestamp_ms"], unit="ms", utc=True)
            .dt.tz_convert(TIMEZONE_IRAN)
        )
        merged["series_id"] = self.series_id
        merged["year"] = merged["datetime_iran"].dt.year
        merged["month"] = merged["datetime_iran"].dt.month
        merged["date"] = merged["datetime_iran"].dt.strftime("%Y-%m-%d")
        merged["time"] = merged["datetime_iran"].dt.strftime("%H:%M")
        merged["hour"] = merged["datetime_iran"].dt.hour
        merged["minute"] = merged["datetime_iran"].dt.minute

        py_weekday = merged["datetime_iran"].dt.weekday
        merged["weekday_index"] = py_weekday.map(WEEKDAY_MAP)
        merged["weekday"] = merged["weekday_index"].map(WEEKDAY_NAMES)
        merged["slot_index"] = (merged["hour"] * 60 + merged["minute"]) // 2
        merged["is_valid"] = True

        # Keep only required columns
        columns = [
            "series_id", "timestamp_ms", "value",
            "date", "time", "year", "month",
            "weekday", "weekday_index", "hour", "minute",
            "slot_index", "is_valid",
        ]
        result = merged[columns].copy()
        result = result.sort_values("timestamp_ms").reset_index(drop=True)

        # Save
        result.to_parquet(hist_path, index=False)
        csv_path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.csv"
        result.to_csv(csv_path, index=False)

        filled = len(result) - original_count
        print("\n" + "-" * 65)
        print("GAP FILLING COMPLETED")
        print("-" * 65)
        print(f"  Method used        : {method}")
        print(f"  Original rows      : {original_count:,}")
        print(f"  Rows after fill    : {len(result):,}")
        print(f"  Points filled      : {filled:,}")
        print(f"  Saved              : {short_path(hist_path)}")
        print("-" * 65)

        logger.info(f"  Filled {filled:,} points using '{method}'")
        self.df = result
        return result

    # ------------------------------------------------------------------
    # Full Pipeline
    # ------------------------------------------------------------------
    def run_full_pipeline(self, input_files: list[Path] | None = None) -> Path:
        self.stage1_load_and_clean(input_files)
        self.stage2_convert_time()
        self.stage3_build_time_features()
        self.stage4_filter_range()
        self.stage5_data_quality()
        output_path = self.stage6_save()
        logger.info("Historical data preparation finished successfully.")
        return output_path
