"""
Historical Data Preparation Module
Stages 1 to 6 - Full Professional Implementation
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
import pandas as pd

from src.utils import (
    DATA_RAW,
    DATA_HISTORICAL,
    DATA_REPORTS,
    SERIES_ID,
    TIMEZONE_IRAN,
    WEEKDAY_MAP,
    WEEKDAY_NAMES,
    setup_logger,
)

logger = setup_logger("prepare_historical")


class HistoricalDataPreparer:
    """
    Professional pipeline for preparing historical traffic data.
    """

    def __init__(self, series_id: str = SERIES_ID):
        self.series_id = series_id
        self.df: Optional[pd.DataFrame] = None
        self.quality_report: dict = {}

    # ------------------------------------------------------------------
    # Stage 1: Load, Clean, Merge
    # ------------------------------------------------------------------
    def stage1_load_and_clean(self, input_files: list[Path] | None = None) -> pd.DataFrame:
        """
        - Read one or multiple raw CSV files
        - Keep only first two columns
        - Convert to numeric
        - Remove nulls and duplicates
        - Sort by timestamp
        """
        logger.info("Stage 1 | Loading and cleaning raw files...")

        if input_files is None:
            input_files = sorted(DATA_RAW.glob("*.csv"))

        if not input_files:
            raise FileNotFoundError(f"No CSV files found in {DATA_RAW}")

        frames = []
        for file_path in input_files:
            logger.info(f"  Reading: {file_path.name}")
            df = pd.read_csv(file_path, header=None)

            # Only first two columns
            df = df.iloc[:, :2].copy()
            df.columns = ["timestamp_ms", "value"]

            df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="coerce")
            df["value"] = pd.to_numeric(df["value"], errors="coerce")

            df = df.dropna(subset=["timestamp_ms", "value"])
            frames.append(df)

        df = pd.concat(frames, ignore_index=True)

        # Remove duplicate timestamps (keep last)
        before = len(df)
        df = df.drop_duplicates(subset=["timestamp_ms"], keep="last")
        removed = before - len(df)

        # Sort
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
        """
        Convert timestamp_ms to Iran timezone and extract basic time parts.
        """
        logger.info("Stage 2 | Converting timestamps to Asia/Tehran...")

        if self.df is None:
            raise RuntimeError("DataFrame is empty. Run stage1 first.")

        df = self.df

        df["datetime_iran"] = (
            pd.to_datetime(df["timestamp_ms"], unit="ms", utc=True)
            .dt.tz_convert(TIMEZONE_IRAN)
        )

        df["year"] = df["datetime_iran"].dt.year
        df["date"] = df["datetime_iran"].dt.strftime("%Y-%m-%d")
        df["time"] = df["datetime_iran"].dt.strftime("%H:%M")
        df["hour"] = df["datetime_iran"].dt.hour
        df["minute"] = df["datetime_iran"].dt.minute
        df["second"] = df["datetime_iran"].dt.second

        self.df = df
        logger.info("  Time conversion completed.")
        return df

    # ------------------------------------------------------------------
    # Stage 3: Time Features (weekday + slot)
    # ------------------------------------------------------------------
    def stage3_build_time_features(self) -> pd.DataFrame:
        """
        - weekday_index: Saturday=0 ... Friday=6
        - slot_index: 0..719
        """
        logger.info("Stage 3 | Building time features...")

        if self.df is None:
            raise RuntimeError("DataFrame is empty.")

        df = self.df

        # Python weekday(): Monday=0 ... Sunday=6
        # We map to Saturday=0 ... Friday=6
        py_weekday = df["datetime_iran"].dt.weekday
        df["weekday_index"] = py_weekday.map(WEEKDAY_MAP)
        df["weekday"] = df["weekday_index"].map(WEEKDAY_NAMES)

        # Slot index (00:01→0, 00:03→1, ..., 23:59→719)
        df["slot_index"] = (df["hour"] * 60 + df["minute"]) // 2

        # Validation
        invalid_slots = df[~df["slot_index"].between(0, 719)]
        if len(invalid_slots) > 0:
            logger.warning(f"  Found {len(invalid_slots)} rows with invalid slot_index")

        self.df = df
        logger.info("  Time features created.")
        return df

    # ------------------------------------------------------------------
    # Stage 4: Filter by Date Range (interactive)
    # ------------------------------------------------------------------
    def stage4_filter_range(self) -> pd.DataFrame:
        """
        Show available date-time range and ask user for start/end dates.
        """
        logger.info("Stage 4 | Filtering date range...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        df = self.df

        # Full datetime range (date + time)
        min_dt = df["datetime_iran"].min()
        max_dt = df["datetime_iran"].max()
        min_date = df["date"].min()
        max_date = df["date"].max()

        print("\n" + "=" * 65)
        print("Available data range in historical file:")
        print(f"  From : {min_dt.strftime('%Y-%m-%d %H:%M:%S')}  ({min_date})")
        print(f"  To   : {max_dt.strftime('%Y-%m-%d %H:%M:%S')}  ({max_date})")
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

        # Filter (end date inclusive for the whole day)
        mask = (df["date"] >= start_date) & (df["date"] <= end_date)
        df_filtered = df.loc[mask].copy().reset_index(drop=True)

        logger.info(f"  Filtered rows: {len(df_filtered):,}  (from {start_date} to {end_date})")

        self.df = df_filtered
        self.quality_report["filter_start"] = start_date
        self.quality_report["filter_end"] = end_date
        return df_filtered

    # ------------------------------------------------------------------
    # Stage 5: Data Quality & Missing Detection
    # ------------------------------------------------------------------
    def stage5_data_quality(self) -> dict:
        """
        Full quality checks + missing data detection.
        """
        logger.info("Stage 5 | Running data quality checks...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        df = self.df

        # Basic stats
        total_rows = len(df)
        null_ts = int(df["timestamp_ms"].isna().sum())
        null_val = int(df["value"].isna().sum())
        duplicates = int(df.duplicated(subset=["timestamp_ms"]).sum())

        # Cadence check
        deltas = df["timestamp_ms"].diff().dropna()
        expected_delta = 120_000  # 2 minutes in ms
        bad_intervals = int((deltas != expected_delta).sum())
        missing_intervals = int((deltas > expected_delta).sum())

        # Date coverage
        date_counts = df.groupby("date").size()
        days_present = len(date_counts)
        expected_per_day = 720
        incomplete_days = int((date_counts < expected_per_day * 0.95).sum())

        # Slot coverage
        slot_coverage = df.groupby(["year", "weekday_index", "slot_index"]).size()
        total_possible_slots = df["year"].nunique() * 7 * 720
        unique_slots = len(slot_coverage)
        low_sample_slots = int((slot_coverage < 7).sum())

        report = {
            "series_id": self.series_id,
            "total_rows": total_rows,
            "null_timestamp": null_ts,
            "null_value": null_val,
            "duplicate_timestamps": duplicates,
            "bad_intervals": bad_intervals,
            "missing_intervals": missing_intervals,
            "days_present": days_present,
            "incomplete_days": incomplete_days,
            "unique_slots": unique_slots,
            "low_sample_slots_lt_7": low_sample_slots,
            "date_min": str(df["date"].min()),
            "date_max": str(df["date"].max()),
            "status": "PASS" if null_ts == 0 and null_val == 0 else "WARNING",
        }

        self.quality_report.update(report)

        # Mark valid rows
        df["is_valid"] = True
        self.df = df

        logger.info(f"  Quality Status: {report['status']}")
        logger.info(f"  Total rows     : {total_rows:,}")
        logger.info(f"  Missing gaps   : {missing_intervals:,}")
        logger.info(f"  Incomplete days: {incomplete_days:,}")

        return report

    # ------------------------------------------------------------------
    # Stage 6: Save Final Historical File
    # ------------------------------------------------------------------
    def stage6_save(self) -> Path:
        """
        Save final clean historical dataset (Parquet + CSV sample).
        """
        logger.info("Stage 6 | Saving final historical dataset...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        DATA_HISTORICAL.mkdir(parents=True, exist_ok=True)
        DATA_REPORTS.mkdir(parents=True, exist_ok=True)

        # Final column order (datetime_iran is used only internally)
        columns = [
            "series_id",
            "timestamp_ms",
            "value",
            "year",
            "date",
            "time",
            "weekday",
            "weekday_index",
            "hour",
            "minute",
            "slot_index",
            "is_valid",
        ]

        df_final = self.df[columns].copy()

        # Parquet (main)
        parquet_path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.parquet"
        df_final.to_parquet(parquet_path, index=False)

        # CSV (for easy inspection)
        csv_path = DATA_HISTORICAL / f"{self.series_id.lower()}_historical.csv"
        df_final.to_csv(csv_path, index=False)

        # Quality report
        report_path = DATA_REPORTS / "historical_quality_report.json"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(self.quality_report, f, ensure_ascii=False, indent=2)

        logger.info(f"  Parquet saved : {parquet_path}")
        logger.info(f"  CSV saved     : {csv_path}")
        logger.info(f"  Report saved  : {report_path}")

        return parquet_path

    # ------------------------------------------------------------------
    # Full Pipeline
    # ------------------------------------------------------------------
    def run_full_pipeline(self, input_files: list[Path] | None = None) -> Path:
        """
        Execute all 6 stages in order.
        """
        self.stage1_load_and_clean(input_files)
        self.stage2_convert_time()
        self.stage3_build_time_features()
        self.stage4_filter_range()
        self.stage5_data_quality()
        output_path = self.stage6_save()
        logger.info("Historical data preparation finished successfully.")
        return output_path