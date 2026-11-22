"""
Historical Data Preparation Module
Stages 1 to 6 + Gap Filling - Professional Implementation
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from src.colors import title, dim, ok, warn, info
from src.panel_context import PanelContext
from core.features import (
    OFF_GRID_TIMESTAMP_REASONS,
    grid_timestamp_error,
    weekday_slot_from_components,
)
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
BASELINE_GRID_PHASE_MS = 60_000
BASELINE_GRID_TOLERANCE_MS = 60_000


def _nearest_baseline_slot_mapping(timestamp_values):
    """Return snapped slot timestamps, Tehran datetimes, validity and offsets.

    Source timestamps remain untouched. The nearest slot is used only for
    weekday/slot features. A half-slot tie deterministically maps backward.
    """
    values = pd.to_numeric(pd.Series(timestamp_values), errors="coerce")
    numeric_ok = values.notna() & np.isfinite(values.to_numpy(dtype=np.float64))
    reasons = values.map(grid_timestamp_error)
    valid_epoch = numeric_ok & (reasons.isna() | reasons.isin(OFF_GRID_TIMESTAMP_REASONS))
    safe_values = values.where(valid_epoch, 0).fillna(0)
    safe_ts = safe_values.astype("int64").to_numpy()
    offset = (safe_ts - BASELINE_GRID_PHASE_MS) % EXPECTED_DELTA_MS
    signed_offset = np.where(
        offset <= EXPECTED_DELTA_MS // 2,
        offset,
        offset - EXPECTED_DELTA_MS,
    )
    slot_ts = safe_ts - signed_offset
    distance = np.abs(signed_offset).astype("int64")
    valid = valid_epoch & (distance <= BASELINE_GRID_TOLERANCE_MS)
    slot_dt = pd.Series(
        pd.to_datetime(slot_ts, unit="ms", utc=True),
        index=values.index,
    ).dt.tz_convert(TIMEZONE_IRAN)
    return slot_ts.astype("int64"), slot_dt, valid.astype(bool), distance


def short_path(path: Path) -> str:
    """Return path relative to project root for cleaner display."""
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


def _save_json_report(name: str, payload: dict, reports_dir: Path | None = None) -> Path:
    """
    Write JSON report under reports_dir (default: data/reports/):
      - {name}.json
      - {name}_YYYYMMDD_HHMMSS.json
    """
    out_dir = reports_dir if reports_dir is not None else DATA_REPORTS
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    latest = out_dir / f"{name}.json"
    versioned = out_dir / f"{name}_{ts}.json"

    body = dict(payload)
    body.setdefault(
        "generated_at_utc",
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    body["report_files"] = {
        "latest": short_path(latest),
        "versioned": short_path(versioned),
    }

    for target in (latest, versioned):
        with open(target, "w", encoding="utf-8") as f:
            json.dump(body, f, ensure_ascii=False, indent=2, allow_nan=False)

    logger.info("Report saved: %s", short_path(latest))
    logger.info("Report saved: %s", short_path(versioned))
    return latest


def _banner(text: str) -> None:
    print()
    print(dim("  " + "─" * 56))
    print(title(f"  {text}"))
    print(dim("  " + "─" * 56))


def _kv(label: str, value) -> None:
    print(f"  {label:<22}{value}")


class HistoricalDataPreparer:
    """
    Professional pipeline for preparing historical traffic data.
    """

    def __init__(
        self,
        series_id: str = SERIES_ID,
        panel: PanelContext | None = None,
        stop_file: Path | None = None,
    ):
        self.panel = panel
        self.stop_file = Path(stop_file).resolve() if stop_file is not None else None
        self.series_id = panel.series_id if panel is not None else series_id
        # Sampling cadence is a per-Series Registry property. It is distinct
        # from the fixed 2-minute Baseline feature grid used for slot mapping.
        from src.baseline import BaselineBuilder
        self.source_interval_seconds = BaselineBuilder._resolve_source_interval_seconds(self.series_id)
        self.source_interval_ms = int(self.source_interval_seconds) * 1000
        self.expected_points_per_day = max(
            1,
            (86400 + int(self.source_interval_seconds) - 1) // int(self.source_interval_seconds),
        )
        self.df: Optional[pd.DataFrame] = None
        self.quality_report: dict = {}
        self.gaps: list[dict] = []
        self.conflicts: list[dict] = []
        self.duplicate_collapsed: int = 0
        # Scoped paths (per-panel folders when panel is set)
        if panel is not None:
            panel.ensure_output_dirs()
            self.raw_dir = panel.raw_dir
            self.historical_dir = panel.historical_dir
            self.reports_dir = panel.reports_dir
        else:
            self.raw_dir = DATA_RAW
            self.historical_dir = DATA_HISTORICAL
            self.reports_dir = DATA_REPORTS

    def _check_stop(self) -> None:
        """Abort at safe preparation checkpoints when the Baseline worker is stopped."""
        if self.stop_file is not None and self.stop_file.is_file():
            raise KeyboardInterrupt(
                f"Baseline stop requested while preparing historical data for {self.series_id}."
            )

    # ------------------------------------------------------------------
    # Stage 1: Load, Clean, Merge
    # ------------------------------------------------------------------
    def stage1_load_and_clean(self, input_files: list[Path] | None = None) -> pd.DataFrame:
        self._check_stop()
        logger.info("Stage 1 | Loading and cleaning raw files...")

        if input_files is None:
            input_files = sorted(self.raw_dir.glob("*.csv"))

        if not input_files:
            raise FileNotFoundError(f"No CSV files found in {short_path(self.raw_dir)}")

        frames = []
        self.invalid_input_rows = 0
        for file_path in input_files:
            self._check_stop()
            logger.info(f"  Reading: {file_path.name}")
            # Read as text first and remove the standard CSV header before
            # numeric conversion. Otherwise the header's NaN can force large
            # integer counters into float64 and merge distinct values > 2**53.
            df = pd.read_csv(
                file_path,
                header=None,
                dtype="string",
                keep_default_na=False,
            )
            self._check_stop()
            if df.shape[1] < 2:
                self.invalid_input_rows += len(df)
                continue
            first_cell = str(df.iloc[0, 0]).strip().casefold() if len(df) else ""
            second_cell = str(df.iloc[0, 1]).strip().casefold() if len(df) else ""
            has_header = (
                first_cell in {"timestamp_ms", "timestamp", "time"}
                and second_cell in {"value", "traffic", "bytes"}
            )
            if has_header:
                header = [str(value).strip().casefold() for value in df.iloc[0].tolist()]
                if "series_name" in header:
                    series_index = header.index("series_name")
                    series_names = (
                        df.iloc[1:, series_index]
                        .astype("string")
                        .str.strip()
                    )
                    distinct_series = sorted({
                        str(value).strip()
                        for value in series_names.dropna().tolist()
                        if str(value).strip().casefold() not in {"", "nan", "none"}
                    })
                    if len(distinct_series) > 1:
                        preview = ", ".join(distinct_series[:8])
                        suffix = " ..." if len(distinct_series) > 8 else ""
                        raise RuntimeError(
                            f"{file_path.name} contains {len(distinct_series)} independent Grafana "
                            f"series ({preview}{suffix}). A single Collector Registry entry must "
                            "not merge multiple measurements into one Baseline."
                        )
                df = df.iloc[1:].copy()
            df = df.iloc[:, :2].copy()
            df.columns = ["timestamp_ms", "value"]
            timestamp_text = df["timestamp_ms"].str.strip()
            value_text = df["value"].str.strip()
            timestamp_text_ok = timestamp_text.str.fullmatch(r"[+-]?\d+").fillna(False)
            value_text_ok = value_text.str.fullmatch(
                r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
            ).fillna(False)
            valid_text = (timestamp_text_ok & value_text_ok).to_numpy(dtype=bool)
            self.invalid_input_rows += int((~valid_text).sum())
            df = df.loc[valid_text].copy()
            if df.empty:
                continue
            df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="raise")
            df["value"] = pd.to_numeric(df["value"], errors="raise")
            timestamp_reasons = df["timestamp_ms"].map(grid_timestamp_error)
            valid_timestamp_mask = (
                timestamp_reasons.isna()
                | timestamp_reasons.isin(OFF_GRID_TIMESTAMP_REASONS)
            ).to_numpy(dtype=bool)
            self.invalid_input_rows += int((~valid_timestamp_mask).sum())
            df = df.loc[valid_timestamp_mask].copy()
            frames.append(df)

        if not frames:
            raise RuntimeError(
                "No finite rows with valid source timestamps were found in the selected raw CSV files."
            )
        df = pd.concat(frames, ignore_index=True)
        if df.empty:
            raise RuntimeError(
                "No finite rows with valid source timestamps were found in the selected raw CSV files."
            )
        df = df.sort_values("timestamp_ms", kind="mergesort").reset_index(drop=True)
        if self.invalid_input_rows:
            logger.warning(
                "  Excluded %s rows with non-finite values or invalid source timestamps.",
                self.invalid_input_rows,
            )

        # B1.2.1: raw CSVs are read-only. All collapse / conflict handling is derived-only.
        # B1.2.2: same timestamp + same value → collapse; same timestamp + different value → conflict.
        # Use vectorized group reductions so a History file with millions of unique
        # timestamps does not execute a Python loop once per sample.
        before = len(df)
        conflicts: list[dict] = []
        collapsed = 0
        if not df.empty:
            self._check_stop()
            grouped = df.groupby("timestamp_ms", sort=False)
            group_sizes = grouped.size()
            unique_value_counts = grouped["value"].nunique(dropna=False)
            collapsed = int(
                (group_sizes.loc[unique_value_counts.eq(1)] - 1).clip(lower=0).sum()
            )
            conflict_timestamps = unique_value_counts.index[unique_value_counts.gt(1)]
            conflict_timestamp_set = set(int(value) for value in conflict_timestamps)

            # Keep the first original row for every timestamp, exactly as the
            # previous audit policy did, and mark only groups with conflicting
            # values as excluded from Baseline statistics.
            kept = df.drop_duplicates(subset=["timestamp_ms"], keep="first").copy()
            kept["point_source"] = np.where(
                kept["timestamp_ms"].isin(conflict_timestamp_set),
                "conflict",
                "observed",
            )
            grouped_for_conflicts = df.groupby("timestamp_ms", sort=False)
            for conflict_index, timestamp in enumerate(conflict_timestamps):
                if conflict_index % 256 == 0:
                    self._check_stop()
                values = grouped_for_conflicts.get_group(timestamp)["value"].tolist()
                first_val = values[0].item() if isinstance(values[0], np.generic) else values[0]
                conflicts.append({
                    "timestamp_ms": int(timestamp),
                    "values": [value.item() if isinstance(value, np.generic) else value for value in values],
                    "kept_value": first_val,
                    "policy": "retain_first_exclude_from_baseline",
                })
            df = kept[["timestamp_ms", "value", "point_source"]].reset_index(drop=True)
        else:
            df = pd.DataFrame(columns=["timestamp_ms", "value", "point_source"])

        df["series_id"] = self.series_id
        if "point_source" not in df.columns:
            df["point_source"] = "observed"

        self.conflicts = conflicts
        self.duplicate_collapsed = int(collapsed)

        logger.info(f"  Total rows after clean: {len(df):,}")
        logger.info(f"  Exact duplicates collapsed: {collapsed:,}")
        logger.info(f"  Timestamp value conflicts: {len(conflicts):,}")
        if before != len(df) + collapsed:
            # before = kept + collapsed + (conflict extras beyond first)
            pass

        self.df = df
        return df

    # ------------------------------------------------------------------
    # Stage 2: Time Conversion
    # ------------------------------------------------------------------
    def stage2_convert_time(self) -> pd.DataFrame:
        self._check_stop()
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
        self._check_stop()
        logger.info("Stage 3 | Building time features...")

        if self.df is None:
            raise RuntimeError("DataFrame is empty.")

        df = self.df
        slot_ts, slot_dt, valid_mask, slot_offset = _nearest_baseline_slot_mapping(df["timestamp_ms"])
        weekday_index, slot_index = weekday_slot_from_components(
            slot_dt.dt.weekday.to_numpy(dtype=np.int64),
            slot_dt.dt.hour.to_numpy(dtype=np.int64),
            slot_dt.dt.minute.to_numpy(dtype=np.int64),
        )
        df["baseline_slot_timestamp_ms"] = slot_ts
        df["baseline_slot_offset_ms"] = slot_offset
        df["baseline_date"] = slot_dt.dt.strftime("%Y-%m-%d")
        df["weekday_index"] = weekday_index
        df["weekday"] = pd.Series(weekday_index, index=df.index).map(WEEKDAY_NAMES)
        df["slot_index"] = slot_index
        df["is_valid"] = valid_mask

        invalid_slots = df[~df["slot_index"].between(0, 719)]
        if len(invalid_slots) > 0:
            logger.warning(f"  Found {len(invalid_slots)} rows with invalid slot_index")

        self.df = df
        logger.info("  Time features created.")
        return df

    # ------------------------------------------------------------------
    # Stage 4: Filter by Date Range
    # ------------------------------------------------------------------
    def stage4_filter_range(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        *,
        interactive: bool = True,
    ) -> pd.DataFrame:
        """Filter by an inclusive Iran-local date range.

        Interactive mode preserves the original manual workflow. Automation can
        supply a start date and let end_date=None resolve to the latest date
        actually present in this panel's downloaded data.
        """
        self._check_stop()
        logger.info("Stage 4 | Filtering date range...")
        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        df = self.df
        min_dt = df["datetime_iran"].min()
        max_dt = df["datetime_iran"].max()
        min_date = str(df["date"].min())
        max_date = str(df["date"].max())

        if interactive:
            min_weekday = WEEKDAY_NAMES[WEEKDAY_MAP[min_dt.weekday()]]
            max_weekday = WEEKDAY_NAMES[WEEKDAY_MAP[max_dt.weekday()]]
            print("\n" + "=" * 65)
            print("Available data range in historical file:")
            print(f"  From : {min_dt.strftime('%Y-%m-%d %H:%M:%S')}  ({min_weekday})")
            print(f"  To   : {max_dt.strftime('%Y-%m-%d %H:%M:%S')}  ({max_weekday})")
            print("=" * 65)
            while True:
                start_input = input(
                    "Enter START date (YYYY-MM-DD) or press Enter for earliest: "
                ).strip()
                end_input = input(
                    "Enter END   date (YYYY-MM-DD) or press Enter for latest  : "
                ).strip()
                selected_start = start_input or min_date
                selected_end = end_input or max_date
                try:
                    start_parsed = pd.Timestamp(selected_start).date()
                    end_parsed = pd.Timestamp(selected_end).date()
                    if start_parsed > end_parsed:
                        print("START date cannot be after END date. Please try again.")
                        continue
                    break
                except Exception:
                    print("Invalid date format. Please use YYYY-MM-DD.")
        else:
            selected_start = str(start_date or min_date)
            selected_end = str(end_date or max_date)
            try:
                start_parsed = pd.Timestamp(selected_start).date()
                end_parsed = pd.Timestamp(selected_end).date()
            except Exception as exc:
                raise ValueError("Date range must use valid YYYY-MM-DD dates.") from exc
            if start_parsed > end_parsed:
                raise ValueError(
                    f"START date {selected_start} cannot be after END date {selected_end}."
                )

        selected_start = start_parsed.isoformat()
        selected_end = end_parsed.isoformat()
        mask = (df["date"] >= selected_start) & (df["date"] <= selected_end)
        df_filtered = df.loc[mask].copy().reset_index(drop=True)
        if df_filtered.empty:
            raise ValueError(
                f"No historical rows exist inside {selected_start} → {selected_end}."
            )

        logger.info(
            "  Filtered rows: %s (from %s to %s)",
            f"{len(df_filtered):,}", selected_start, selected_end,
        )
        self.df = df_filtered
        self.quality_report["filter_start"] = selected_start
        self.quality_report["filter_end"] = selected_end
        return df_filtered

    # ------------------------------------------------------------------
    # Stage 5: Data Quality & Gap Detection (detailed)
    # ------------------------------------------------------------------
    def stage5_data_quality(self) -> dict:
        self._check_stop()
        logger.info("Stage 5 | Running data quality checks...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        df = self.df

        total_rows = len(df)
        null_ts = int(df["timestamp_ms"].isna().sum())
        null_val = int(df["value"].isna().sum())
        duplicates = int(df.duplicated(subset=["timestamp_ms"]).sum())

        # --- Detect real gaps using vectorized source-cadence arithmetic ---
        # Pandas row-wise .loc access is expensive for millions of History
        # samples. Only actual gap candidates are materialized into Python dicts.
        self._check_stop()
        self.gaps = []
        timestamps = df["timestamp_ms"].to_numpy(dtype=np.int64, copy=False)
        delta_ms = np.diff(timestamps)
        positive = delta_ms > 0
        expected_steps = np.rint(
            delta_ms.astype(np.float64) / float(self.source_interval_ms)
        ).astype(np.int64)
        residual_ms = np.abs(delta_ms - expected_steps * self.source_interval_ms)
        aligned = residual_ms <= BASELINE_GRID_TOLERANCE_MS
        jitter_over_source_interval = int(
            (positive & ~aligned).sum()
            + (positive & aligned & (expected_steps <= 1) & (delta_ms > self.source_interval_ms)).sum()
        )
        gap_indices = np.flatnonzero(
            positive & aligned & (expected_steps > 1)
        )
        for gap_number, left_index in enumerate(gap_indices):
            if gap_number % 512 == 0:
                self._check_stop()
            left_index = int(left_index)
            right_index = left_index + 1
            missing_ms = int(delta_ms[left_index])
            missing_points = int(expected_steps[left_index] - 1)
            prev_row = df.iloc[left_index]
            curr_row = df.iloc[right_index]
            self.gaps.append({
                "from_ts": int(timestamps[left_index]),
                "to_ts": int(timestamps[right_index]),
                "from_time": f"{prev_row['date']} {prev_row['time']}",
                "to_time": f"{curr_row['date']} {curr_row['time']}",
                "missing_points": missing_points,
                "gap_minutes": round(missing_ms / 60000, 1),
            })

        # Expected daily volume follows the source cadence (120s=720, 300s=288).
        date_counts = df.groupby("date").size()
        days_present = len(date_counts)
        expected_per_day = int(self.expected_points_per_day)
        threshold = (expected_per_day * 95 + 99) // 100
        incomplete = date_counts[date_counts < threshold].sort_index()
        incomplete_days = int(len(incomplete))
        incomplete_list = [
            {
                "date": str(d),
                "points": int(c),
                "missing_vs_full": expected_per_day - int(c),
            }
            for d, c in incomplete.items()
        ]
        total_missing_points = sum(g["missing_points"] for g in self.gaps)
        conflict_count = int(len(getattr(self, "conflicts", []) or []))
        invalid_input_rows = int(getattr(self, "invalid_input_rows", 0))
        off_grid_count = int(
            df["timestamp_ms"].map(grid_timestamp_error).isin(OFF_GRID_TIMESTAMP_REASONS).sum()
        )
        has_quality_warnings = any((
            null_ts > 0,
            null_val > 0,
            bool(self.gaps),
            incomplete_days > 0,
            duplicates > 0,
            conflict_count > 0,
            invalid_input_rows > 0,
            off_grid_count > 0 and self.source_interval_ms % EXPECTED_DELTA_MS == 0,
        ))

        report = {
            "series_id": self.series_id,
            "total_rows": total_rows,
            "null_timestamp": null_ts,
            "null_value": null_val,
            "duplicate_timestamps": duplicates,
            "exact_duplicates_collapsed": int(getattr(self, "duplicate_collapsed", 0)),
            "timestamp_value_conflicts": conflict_count,

            "missing_gaps_count": len(self.gaps),
            "total_missing_points": total_missing_points,
            "timing_jitter_intervals": jitter_over_source_interval,
            "days_present": days_present,
            "incomplete_days": incomplete_days,
            "incomplete_day_details": incomplete_list,
            "source_interval_seconds": int(self.source_interval_seconds),
            "expected_points_per_day": expected_per_day,
            "incomplete_threshold": threshold,
            "date_min": str(df["date"].min()),
            "date_max": str(df["date"].max()),
            "off_grid_timestamps": off_grid_count,
            "invalid_input_rows_excluded": invalid_input_rows,
            "status": "WARNING" if has_quality_warnings else "PASS",
            "gaps": self.gaps,
            "conflicts_sample": list(getattr(self, "conflicts", []) or [])[:50],

        }

        self.quality_report.update(report)

        slot_ts, slot_dt, valid_mask, slot_offset = _nearest_baseline_slot_mapping(df["timestamp_ms"])
        weekday_index, slot_index = weekday_slot_from_components(
            slot_dt.dt.weekday.to_numpy(dtype=np.int64),
            slot_dt.dt.hour.to_numpy(dtype=np.int64),
            slot_dt.dt.minute.to_numpy(dtype=np.int64),
        )
        df["baseline_slot_timestamp_ms"] = slot_ts
        df["baseline_slot_offset_ms"] = slot_offset
        df["baseline_date"] = slot_dt.dt.strftime("%Y-%m-%d")
        df["weekday_index"] = weekday_index
        df["weekday"] = pd.Series(weekday_index, index=df.index).map(WEEKDAY_NAMES)
        df["slot_index"] = slot_index
        df["is_valid"] = valid_mask
        self.df = df

        print()
        print(dim("  " + "─" * 56))
        print(title("  DATA QUALITY"))
        print(dim("  " + "─" * 56))
        print(f"  Rows            : {total_rows:,}")
        print(f"  Real gaps       : {len(self.gaps)}  (missing points: {total_missing_points})")
        print(f"  Value conflicts : {len(getattr(self, "conflicts", []) or [])}")
        print(f"  Exact dups gone : {int(getattr(self, "duplicate_collapsed", 0))}")
        print(f"  Timing jitter   : {jitter_over_source_interval}  (no point missing)")
        print(f"  Incomplete days : {incomplete_days}  (< {threshold}/{expected_per_day} points)")
        print(f"  Status          : {report['status']}")

        if incomplete_list:
            print()
            print(title("  Incomplete day detail"))
            for item in incomplete_list:
                print(
                    f"    {item['date']}  →  {item['points']}/{expected_per_day} points  "
                    f"({item['missing_vs_full']} short of full day)"
                )

        if self.gaps:
            print()
            print(title("  Real gaps"))
            for i, g in enumerate(self.gaps, 1):
                print(
                    f"    {i}. {g['from_time']} → {g['to_time']}  "
                    f"({g['missing_points']} missing, {g['gap_minutes']} min)"
                )
        print(dim("  " + "─" * 56))

        logger.info(
            f"Quality status={report['status']} rows={total_rows} "
            f"gaps={len(self.gaps)} missing_pts={total_missing_points} "
            f"incomplete_days={incomplete_days}"
        )

        return report


    # ------------------------------------------------------------------
    # Time-grid analysis & nearest Baseline-slot mapping
    # ------------------------------------------------------------------
    def _rebuild_time_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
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
        slot_ts, slot_dt, valid_mask, slot_offset = _nearest_baseline_slot_mapping(df["timestamp_ms"])
        weekday_index, slot_index = weekday_slot_from_components(
            slot_dt.dt.weekday.to_numpy(dtype=np.int64),
            slot_dt.dt.hour.to_numpy(dtype=np.int64),
            slot_dt.dt.minute.to_numpy(dtype=np.int64),
        )
        df["baseline_slot_timestamp_ms"] = slot_ts
        df["baseline_slot_offset_ms"] = slot_offset
        df["baseline_date"] = slot_dt.dt.strftime("%Y-%m-%d")
        df["weekday_index"] = weekday_index
        df["weekday"] = pd.Series(weekday_index, index=df.index).map(WEEKDAY_NAMES)
        df["slot_index"] = slot_index
        df["series_id"] = self.series_id
        df["is_valid"] = valid_mask
        return df

    def load_saved_historical(self) -> pd.DataFrame:
        path = self.historical_dir / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical file not found: {short_path(path)}\n"
                "  Run option 1 (Prepare Historical Data) first."
            )
        df = pd.read_parquet(path)
        df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="coerce")
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        numeric = df[["timestamp_ms", "value"]].to_numpy(dtype=np.float64, copy=False)
        finite_mask = np.isfinite(numeric).all(axis=1)
        timestamp_reasons = df["timestamp_ms"].map(grid_timestamp_error)
        valid_timestamp_mask = (
            timestamp_reasons.isna()
            | timestamp_reasons.isin(OFF_GRID_TIMESTAMP_REASONS)
        ).to_numpy(dtype=bool)
        timestamp_values = df["timestamp_ms"].to_numpy(dtype=np.float64, copy=False)
        integral_mask = timestamp_values == np.floor(timestamp_values)
        df = df.loc[finite_mask & valid_timestamp_mask & integral_mask].copy()
        if df.empty:
            raise RuntimeError("No finite historical rows with valid source timestamps remain.")
        df = df.sort_values("timestamp_ms").reset_index(drop=True)
        self.df = df
        return df

    def analyze_time_and_gaps(self) -> dict:
        """
        Standalone report: time-grid anomalies + real gaps.
        """
        df = self.load_saved_historical()
        ts = df["timestamp_ms"].astype("int64")
        phase = 60_000
        offset_ms = ((ts - phase) % EXPECTED_DELTA_MS).to_numpy()
        # distance to nearest grid point on this phase
        dist = np.minimum(offset_ms, EXPECTED_DELTA_MS - offset_ms)

        off_grid = dist > 0  # any ms off exact grid
        off_grid_count = int(off_grid.sum())
        dt = pd.to_datetime(ts, unit="ms", utc=True).dt.tz_convert(TIMEZONE_IRAN)
        sec = dt.dt.second.to_numpy()
        # Points not on exact grid (ms offset > 0)
        # Clock second != 0 is expected if grid phase is not on whole minute
        nonzero_sec = int((sec != 0).sum())
        off_grid_over_1s = int((dist > 1000).sum())

        # Interval stats
        deltas = ts.diff().dropna()
        median_delta = int(deltas.median()) if len(deltas) else 0
        # Real gaps
        self.df = df
        self.gaps = []
        for i in range(1, len(df)):
            missing_ms = int(ts.iloc[i] - ts.iloc[i - 1])
            if missing_ms <= 0:
                continue
            expected_steps = int(round(missing_ms / self.source_interval_ms))
            missing_points = max(0, expected_steps - 1)
            timing_residual = abs(missing_ms - expected_steps * self.source_interval_ms)
            if missing_points <= 0 or timing_residual > BASELINE_GRID_TOLERANCE_MS:
                continue
            prev, curr = df.iloc[i - 1], df.iloc[i]
            self.gaps.append({
                "from_time": f"{prev.get('date', '')} {prev.get('time', '')}",
                "to_time": f"{curr.get('date', '')} {curr.get('time', '')}",
                "missing_points": missing_points,
                "gap_minutes": round(missing_ms / 60000, 1),
                "gap_seconds_extra": int(missing_ms - (missing_points + 1) * self.source_interval_ms),
            })

        # Sample off-grid rows (up to 15)
        samples = []
        if off_grid_count:
            idx = np.where(off_grid)[0][:15]
            for i in idx:
                samples.append({
                    "timestamp_ms": int(ts.iloc[i]),
                    "time": str(df.iloc[i].get("time", "")),
                    "date": str(df.iloc[i].get("date", "")),
                    "second": int(sec[i]),
                    "offset_ms": int(dist[i]),
                    "offset_sec": round(dist[i] / 1000.0, 3),
                })

        _banner("TIME ISSUES & GAPS")
        _kv("Rows", f"{len(df):,}")
        _kv("Baseline grid phase", f"{phase} ms  (2-minute feature grid)")
        _kv("Source interval", f"{self.source_interval_seconds}s")
        _kv("Median interval", f"{median_delta} ms ({median_delta/1000:.1f}s)")
        _kv("Not-exact-grid points (nearest-slot mapped)", f"{off_grid_count:,}")
        _kv("Raw offset > 1s", f"{off_grid_over_1s:,}")
        _kv("Raw source second != 0", f"{nonzero_sec:,}  (mapped to nearest slot)")
        _kv("Real gaps", f"{len(self.gaps)}")
        _kv("Missing points", f"{sum(g['missing_points'] for g in self.gaps)}")

        if samples:
            print("\n  Sample raw timestamps and nearest-slot offsets:")
            for i, s in enumerate(samples, 1):
                print(
                    f"    {i:2d}. {s['date']} {s['time']}  "
                    f"sec={s['second']:02d}  "
                    f"offset={s['offset_sec']}s ({s['offset_ms']} ms)"
                )

        if self.gaps:
            print("\n  Real gaps:")
            for i, g in enumerate(self.gaps, 1):
                print(
                    f"    {i:2d}. {g['from_time']} --> {g['to_time']}  "
                    f"({g['missing_points']} missing, {g['gap_minutes']} min)"
                )

        report = {
            "report_type": "time_issues_and_gaps",
            "series_id": self.series_id,
            "rows": int(len(df)),
            "off_grid_count": off_grid_count,
            "baseline_grid_tolerance_ms": BASELINE_GRID_TOLERANCE_MS,
            "off_grid_over_1s": off_grid_over_1s,
            "nonzero_seconds": nonzero_sec,
            "grid_phase_ms": int(phase),
            "median_interval_ms": int(median_delta),
            "source_interval_seconds": int(self.source_interval_seconds),
            "real_gaps_count": len(self.gaps),
            "total_missing_points": int(sum(g["missing_points"] for g in self.gaps)),
            "gaps": self.gaps,
            "off_grid_samples": samples,
        }
        report_path = _save_json_report("time_issues_and_gaps_report", report, reports_dir=self.reports_dir)

        print("=" * 65)
        print(f"  Report: {short_path(report_path)}")
        print("  Next: option 3 = map Baseline slots | option 4 = fill gaps")
        print("=" * 65)

        return report

    def fix_time_anomalies(self) -> pd.DataFrame:
        """Map each valid raw timestamp to a nearest Baseline slot without changing it."""
        self._check_stop()
        df = self.load_saved_historical()
        self._check_stop()
        df = df.sort_values("timestamp_ms").reset_index(drop=True)
        df = self._rebuild_time_columns(df)
        valid_mask = df["is_valid"].fillna(False).astype(bool)
        valid_ts = pd.to_numeric(df.loc[valid_mask, "timestamp_ms"], errors="coerce").astype("int64").to_numpy()
        exact_offset = (valid_ts - BASELINE_GRID_PHASE_MS) % EXPECTED_DELTA_MS
        exact_distance = np.minimum(exact_offset, EXPECTED_DELTA_MS - exact_offset)
        exact_off_grid = int((exact_distance > 0).sum())
        rejected = int((~valid_mask).sum())
        max_abs_offset = int(df["baseline_slot_offset_ms"].max()) if len(df) else 0
        self.df = df
        self.historical_dir.mkdir(parents=True, exist_ok=True)
        out_cols = [
            "series_id", "timestamp_ms", "value", "date", "time", "year", "month",
            "weekday", "weekday_index", "hour", "minute", "slot_index", "is_valid",
            "baseline_date", "baseline_slot_timestamp_ms", "baseline_slot_offset_ms",
            "point_source",
        ]
        out = df[[col for col in out_cols if col in df.columns]].copy()
        parquet_path = self.historical_dir / f"{self.series_id.lower()}_historical.parquet"
        csv_path = self.historical_dir / f"{self.series_id.lower()}_historical.csv"
        self._check_stop()
        out.to_parquet(parquet_path, index=False)
        self._check_stop()
        out.to_csv(csv_path, index=False)
        self._check_stop()
        report = {
            "report_type": "nearest_baseline_slot_mapping",
            "series_id": self.series_id,
            "grid_phase_ms": BASELINE_GRID_PHASE_MS,
            "grid_tolerance_ms": BASELINE_GRID_TOLERANCE_MS,
            "source_interval_seconds": int(self.source_interval_seconds),
            "timestamps_adjusted": 0,
            "exact_off_grid_count": exact_off_grid,
            "baseline_mapped_rows": int(df["is_valid"].sum()),
            "invalid_rows_rejected": rejected,
            "max_nearest_slot_offset_ms": max_abs_offset,
            "rows_preserved": int(len(out)),
            "files": {"parquet": short_path(parquet_path), "csv": short_path(csv_path)},
        }
        report_path = _save_json_report("fix_time_anomalies_report", report, reports_dir=self.reports_dir)
        print(f"  Baseline grid phase : {BASELINE_GRID_PHASE_MS} ms")
        print(f"  Nearest-slot limit  : ±{BASELINE_GRID_TOLERANCE_MS / 1000:.0f}s")
        print("  Raw timestamps changed: 0")
        print(f"  Exact off-grid rows : {exact_off_grid:,} (mapped, not discarded)")
        print(f"  Invalid rows        : {rejected:,}")
        print(f"  Rows preserved      : {len(out):,}")
        print(f"  Saved               : {short_path(parquet_path)}")
        print(f"  Report              : {short_path(report_path)}")
        logger.info(
            "Nearest-slot mapping: exact_off_grid=%s invalid=%s rows=%s report=%s",
            exact_off_grid, rejected, len(out), short_path(report_path),
        )
        return out

    # ------------------------------------------------------------------
    # Stage 6: Save Final Historical File
    # ------------------------------------------------------------------
    def stage6_save(self) -> Path:
        """Persist derived historical dataset only (never writes into raw_dir)."""
        self._check_stop()
        logger.info("Stage 6 | Saving final historical dataset...")

        if self.df is None or self.df.empty:
            raise RuntimeError("DataFrame is empty.")

        self.historical_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)

        df_to_save = self.df.copy()
        if "point_source" not in df_to_save.columns:
            # Legacy files without provenance are unknown, not proven observed.
            df_to_save["point_source"] = "unknown"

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
            "baseline_date",
            "baseline_slot_timestamp_ms",
            "baseline_slot_offset_ms",
            "point_source",
        ]

        df_final = df_to_save[columns].copy()

        parquet_path = self.historical_dir / f"{self.series_id.lower()}_historical.parquet"
        self._check_stop()
        df_final.to_parquet(parquet_path, index=False)

        self._check_stop()
        csv_path = self.historical_dir / f"{self.series_id.lower()}_historical.csv"
        df_final.to_csv(csv_path, index=False)
        self._check_stop()

        report_path = self.reports_dir / "historical_quality_report.json"
        # Make gaps serializable
        report_to_save = {k: v for k, v in self.quality_report.items()}
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report_to_save, f, ensure_ascii=False, indent=2, allow_nan=False)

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
    def fill_gaps(
        self,
        method: str = "linear",
        max_missing_points: int = 2,
    ) -> pd.DataFrame:
        """Fill only short, fully bounded gaps at this Series' source cadence.

        A gap is filled only when it contains between 1 and max_missing_points
        absent source samples (2 by default). Longer outages and edge gaps remain
        untouched; inserted timestamps are later mapped to Baseline feature slots.
        """
        self._check_stop()
        logger.info(
            "Gap Filling | method=%s | max_missing_points=%s",
            method, max_missing_points,
        )
        if method not in {"linear", "ffill"}:
            raise ValueError(f"Unknown method: {method}")
        if (
            not isinstance(max_missing_points, int)
            or isinstance(max_missing_points, bool)
            or max_missing_points < 0
        ):
            raise ValueError("max_missing_points must be a non-negative integer")

        hist_path = self.historical_dir / f"{self.series_id.lower()}_historical.parquet"
        if not hist_path.exists():
            raise FileNotFoundError(
                f"Historical file not found: {short_path(hist_path)}\n"
                "Please run 'Prepare Historical Data' first."
            )

        df = pd.read_parquet(hist_path)
        self._check_stop()
        if df.empty:
            raise RuntimeError("Historical file is empty.")
        df["timestamp_ms"] = pd.to_numeric(df["timestamp_ms"], errors="coerce")
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        numeric = df[["timestamp_ms", "value"]].to_numpy(dtype=np.float64, copy=False)
        finite_mask = np.isfinite(numeric).all(axis=1)
        timestamp_reasons = df["timestamp_ms"].map(grid_timestamp_error)
        valid_timestamp_mask = (
            timestamp_reasons.isna()
            | timestamp_reasons.isin(OFF_GRID_TIMESTAMP_REASONS)
        ).to_numpy(dtype=bool)
        valid_rows = finite_mask & valid_timestamp_mask
        excluded_invalid_rows = int((~valid_rows).sum())
        df = df.loc[valid_rows].copy()
        if df.empty:
            raise RuntimeError("No finite rows with valid source timestamps remain in the historical file.")
        df["timestamp_ms"] = df["timestamp_ms"].astype("int64")
        # B1.2.2: collapse exact duplicates; surface value conflicts without
        # constructing one DataFrame object per timestamp group.
        df = df.sort_values("timestamp_ms", kind="mergesort").reset_index(drop=True)
        if not df.empty:
            self._check_stop()
            grouped = df.groupby("timestamp_ms", sort=False)
            unique_value_counts = grouped["value"].nunique(dropna=False)
            conflict_timestamps = set(
                int(value) for value in unique_value_counts.index[unique_value_counts.gt(1)]
            )
            if "point_source" in df.columns:
                existing_conflict = (
                    df["point_source"].fillna("unknown").astype(str).str.casefold().eq("conflict")
                    .groupby(df["timestamp_ms"], sort=False)
                    .any()
                )
                conflict_timestamps.update(
                    int(value) for value in existing_conflict.index[existing_conflict]
                )
            else:
                df["point_source"] = "unknown"
            df = df.drop_duplicates(subset=["timestamp_ms"], keep="first").copy()
            df["point_source"] = np.where(
                df["timestamp_ms"].isin(conflict_timestamps),
                "conflict",
                df["point_source"].fillna("unknown").astype(str),
            )
        df = df.sort_values("timestamp_ms").reset_index(drop=True)
        if df.empty:
            raise RuntimeError("No valid rows remain in the historical file.")

        original_count = len(df)
        inserted_rows: list[dict] = []
        gap_segments_detected = 0
        gap_segments_filled = 0
        gap_segments_left_untouched = 0
        conflict_gap_segments = 0
        unfilled_missing_points = 0
        irregular_intervals = 0
        large_gap_samples: list[dict] = []

        # Baseline feature slots stay on the fixed 2-minute grid, but gaps
        # must be measured against the Registry cadence using immutable raw
        # timestamps. Snapped slot deltas are 2/3 slots for a normal 5-minute
        # source and would otherwise be mistaken for missing observations.
        df = self._rebuild_time_columns(df)
        source_rows = df.loc[df["is_valid"].fillna(False).astype(bool)].copy()
        source_rows = (
            source_rows.sort_values("timestamp_ms")
            .drop_duplicates(subset=["timestamp_ms"], keep="last")
            .reset_index(drop=True)
        )
        timestamps = source_rows["timestamp_ms"].to_numpy(dtype=np.int64, copy=False)
        values = source_rows["value"].to_numpy(dtype=np.float64, copy=False)
        point_sources = (
            source_rows["point_source"].to_numpy(dtype=object)
            if "point_source" in source_rows.columns
            else np.full(len(source_rows), "unknown", dtype=object)
        )

        self._check_stop()
        delta_ms = np.diff(timestamps)
        expected_steps = np.rint(
            delta_ms.astype(np.float64) / float(self.source_interval_ms)
        ).astype(np.int64)
        residual_ms = np.abs(delta_ms - expected_steps * self.source_interval_ms)
        candidate_mask = (delta_ms > self.source_interval_ms) & (expected_steps > 1)
        irregular_intervals = int((candidate_mask & (residual_ms > BASELINE_GRID_TOLERANCE_MS)).sum())
        gap_indices = np.flatnonzero(
            candidate_mask & (residual_ms <= BASELINE_GRID_TOLERANCE_MS)
        )

        # Most adjacent samples are complete. Iterate only actual missing-gap
        # candidates rather than making a Python pass over every raw point.
        for gap_number, candidate_index in enumerate(gap_indices):
            if gap_number % 512 == 0:
                self._check_stop()
            index = int(candidate_index)
            left_source_ts = int(timestamps[index])
            right_source_ts = int(timestamps[index + 1])
            missing = int(expected_steps[index] - 1)
            if missing <= 0:
                continue
            gap_segments_detected += 1

            # Never interpolate through a timestamp already known to have
            # conflicting source values. Its representative value is arbitrary.
            endpoint_conflict = (
                str(point_sources[index]).strip().lower() == "conflict"
                or str(point_sources[index + 1]).strip().lower() == "conflict"
            )
            if endpoint_conflict:
                conflict_gap_segments += 1
                gap_segments_left_untouched += 1
                unfilled_missing_points += missing
                if len(large_gap_samples) < 50:
                    large_gap_samples.append({
                        "from_timestamp_ms": left_source_ts,
                        "to_timestamp_ms": right_source_ts,
                        "missing_points": missing,
                        "reason": "conflicting_endpoint",
                    })
                continue

            if missing > max_missing_points:
                gap_segments_left_untouched += 1
                unfilled_missing_points += missing
                if len(large_gap_samples) < 50:
                    large_gap_samples.append({
                        "from_timestamp_ms": left_source_ts,
                        "to_timestamp_ms": right_source_ts,
                        "missing_points": missing,
                    })
                continue

            left_value = float(values[index])
            right_value = float(values[index + 1])
            for step in range(1, missing + 1):
                fraction = step / (missing + 1)
                value = (
                    left_value * (1.0 - fraction) + right_value * fraction
                    if method == "linear" else left_value
                )
                if not np.isfinite(value):
                    raise RuntimeError(
                        f"Gap interpolation produced a non-finite value between {left_source_ts} and {right_source_ts}"
                    )
                inserted_rows.append({
                    "timestamp_ms": left_source_ts + step * self.source_interval_ms,
                    "value": value,
                    "series_id": self.series_id,
                    "point_source": "interpolated",
                })
            gap_segments_filled += 1

        if "point_source" not in df.columns:
            df = df.copy()
            df["point_source"] = "unknown"
        else:
            df = df.copy()
            df["point_source"] = df["point_source"].fillna("unknown").astype(str)
            df.loc[df["point_source"].str.strip() == "", "point_source"] = "unknown"

        if inserted_rows:
            combined = pd.concat(
                [df, pd.DataFrame.from_records(inserted_rows)],
                ignore_index=True,
                sort=False,
            )
        else:
            combined = df.copy()

        combined = (
            combined.drop_duplicates(subset=["timestamp_ms"], keep="last")
            .sort_values("timestamp_ms")
            .reset_index(drop=True)
        )
        rebuilt = self._rebuild_time_columns(combined)

        if "point_source" not in rebuilt.columns:
            rebuilt = rebuilt.copy()
            rebuilt["point_source"] = "unknown"
        rebuilt["point_source"] = (
            rebuilt["point_source"].fillna("unknown").astype(str)
        )
        rebuilt.loc[
            ~rebuilt["point_source"].isin(["observed", "interpolated", "repaired", "conflict", "unknown"]),
            "point_source",
        ] = "unknown"

        # Keep the complete prepared-History contract after gap filling.
        # validate_for_baseline() and Baseline consumers rely on the nearest-slot
        # mapping columns; dropping them here made every raw-History Baseline fail
        # immediately after this stage, even though _rebuild_time_columns()
        # had correctly regenerated them above.
        columns = [
            "series_id", "timestamp_ms", "value",
            "date", "time", "year", "month",
            "weekday", "weekday_index", "hour", "minute",
            "slot_index", "is_valid",
            "baseline_date", "baseline_slot_timestamp_ms",
            "baseline_slot_offset_ms", "point_source",
        ]
        missing_columns = [column for column in columns if column not in rebuilt.columns]
        if missing_columns:
            raise RuntimeError(
                "Gap filling could not produce the complete prepared-History schema; "
                f"missing columns: {missing_columns}"
            )
        result = rebuilt[columns].copy()
        result["timestamp_ms"] = result["timestamp_ms"].astype("int64")
        result = result.sort_values("timestamp_ms").reset_index(drop=True)

        self._check_stop()
        self.historical_dir.mkdir(parents=True, exist_ok=True)
        result.to_parquet(hist_path, index=False)
        self._check_stop()
        csv_path = self.historical_dir / f"{self.series_id.lower()}_historical.csv"
        result.to_csv(csv_path, index=False)
        self._check_stop()

        points_filled = len(result) - original_count
        report = {
            "report_type": "fill_gaps",
            "series_id": self.series_id,
            "source_interval_seconds": int(self.source_interval_seconds),
            "method": method,
            "max_missing_points": max_missing_points,
            "rows_before": int(original_count),
            "excluded_invalid_input_rows": int(excluded_invalid_rows),
            "rows_after": int(len(result)),
            "points_filled": int(points_filled),
            "gap_segments_detected": int(gap_segments_detected),
            "gap_segments_filled": int(gap_segments_filled),
            "gap_segments_left_untouched": int(gap_segments_left_untouched),
            "gap_segments_blocked_by_conflict": int(conflict_gap_segments),
            "unfilled_missing_points": int(unfilled_missing_points),
            "irregular_intervals_not_filled": int(irregular_intervals),
            "large_gap_samples": large_gap_samples,
            "files": {
                "parquet": short_path(hist_path),
                "csv": short_path(csv_path),
            },
        }
        report_path = _save_json_report(
            "fill_gaps_report", report, reports_dir=self.reports_dir
        )

        print()
        print("=" * 65)
        print("  BOUNDED GAP FILLING COMPLETED")
        print("=" * 65)
        print(f"  Method used              : {method}")
        print(f"  Maximum missing points   : {max_missing_points}")
        print(f"  Rows before              : {original_count:,}")
        print(f"  Invalid input rows       : {excluded_invalid_rows:,}")
        print(f"  Rows after               : {len(result):,}")
        print(f"  Points filled            : {points_filled:,}")
        print(f"  Gap segments left intact : {gap_segments_left_untouched:,}")
        print(f"  Missing points untouched : {unfilled_missing_points:,}")
        print(f"  Irregular intervals      : {irregular_intervals:,}")
        print(f"  Saved                    : {short_path(hist_path)}")
        print(f"  Report                   : {short_path(report_path)}")
        print("=" * 65)
        logger.info(
            "Gap fill before=%s after=%s filled=%s long_gaps=%s untouched_points=%s",
            original_count, len(result), points_filled,
            gap_segments_left_untouched, unfilled_missing_points,
        )
        self.df = result
        return result

    # ------------------------------------------------------------------
    # Full Pipeline
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Validate historical file before baseline
    # ------------------------------------------------------------------
    def validate_for_baseline(self) -> dict:
        """
        Deep checks on historical file. READY only if all critical checks pass.
        """
        print()
        print("=" * 65)
        print("  VALIDATE HISTORICAL (pre-baseline)")
        print("=" * 65)

        self._check_stop()
        df = self.load_saved_historical()
        self._check_stop()
        checks = []

        def add(name: str, ok: bool, detail: str, critical: bool = True):
            checks.append({
                "name": name,
                "ok": bool(ok),
                "detail": detail,
                "critical": bool(critical),
            })

        # Required columns
        required = [
            "series_id", "timestamp_ms", "value",
            "date", "time", "year", "month",
            "weekday", "weekday_index", "hour", "minute",
            "slot_index", "is_valid", "baseline_date",
            "baseline_slot_timestamp_ms", "baseline_slot_offset_ms",
        ]
        missing_cols = [c for c in required if c not in df.columns]
        add("required_columns", len(missing_cols) == 0,
            "ok" if not missing_cols else f"missing: {missing_cols}")

        # Nulls
        null_ts = int(df["timestamp_ms"].isna().sum()) if "timestamp_ms" in df.columns else -1
        null_val = int(df["value"].isna().sum()) if "value" in df.columns else -1
        add("no_null_timestamps", null_ts == 0, f"null timestamps={null_ts}")
        add("no_null_values", null_val == 0, f"null values={null_val}")

        # Sorted + unique
        ts = df["timestamp_ms"].astype("int64")
        is_sorted = bool(ts.is_monotonic_increasing)
        dup = int(ts.duplicated().sum())
        add("timestamps_sorted", is_sorted, "monotonic increasing" if is_sorted else "NOT sorted")
        add("no_duplicate_timestamps", dup == 0, f"duplicates={dup}")

        # Raw instants are retained; Baseline features use the nearest fixed 2-minute slot.
        phase = BASELINE_GRID_PHASE_MS
        offset_ms = ((ts.to_numpy() - phase) % EXPECTED_DELTA_MS)
        dist = np.minimum(offset_ms, EXPECTED_DELTA_MS - offset_ms)
        off_grid = int((dist > 0).sum())
        valid_mask = df["is_valid"].fillna(False).astype(bool) if "is_valid" in df.columns else pd.Series(False, index=df.index)
        rejected_rows = int((~valid_mask).sum())
        offset_values = (
            df["baseline_slot_offset_ms"]
            if "baseline_slot_offset_ms" in df.columns
            else pd.Series(np.nan, index=df.index)
        )
        mapped_offsets = pd.to_numeric(offset_values, errors="coerce")
        mapped_ok = (
            mapped_offsets.notna()
            & (mapped_offsets >= 0)
            & (mapped_offsets <= BASELINE_GRID_TOLERANCE_MS)
        )
        mapping_ok = bool((~valid_mask | mapped_ok).all()) and rejected_rows == 0
        max_mapping_offset = int(mapped_offsets.max()) if len(mapped_offsets.dropna()) else -1
        add(
            "nearest_2min_baseline_slot",
            mapping_ok,
            f"mapped_rows={int(valid_mask.sum())}, invalid_rows={rejected_rows}, "
            f"max_nearest_offset_ms={max_mapping_offset}, tolerance_ms={BASELINE_GRID_TOLERANCE_MS}",
        )

        # Real gaps: vectorized candidate detection, then format only gaps.
        self._check_stop()
        timestamp_values = ts.to_numpy(dtype=np.int64, copy=False)
        delta_ms = np.diff(timestamp_values)
        expected_steps = np.rint(
            delta_ms.astype(np.float64) / float(self.source_interval_ms)
        ).astype(np.int64)
        residual_ms = np.abs(delta_ms - expected_steps * self.source_interval_ms)
        gap_indices = np.flatnonzero(
            (delta_ms > 0)
            & (expected_steps > 1)
            & (residual_ms <= BASELINE_GRID_TOLERANCE_MS)
        )
        gaps = []
        for gap_number, left_index in enumerate(gap_indices):
            if gap_number % 1024 == 0:
                self._check_stop()
            left_index = int(left_index)
            right_index = left_index + 1
            missing_ms = int(delta_ms[left_index])
            gaps.append({
                "from_time": f"{df.iloc[left_index].get('date','')} {df.iloc[left_index].get('time','')}",
                "to_time": f"{df.iloc[right_index].get('date','')} {df.iloc[right_index].get('time','')}",
                "missing_points": int(expected_steps[left_index] - 1),
                "gap_minutes": round(missing_ms / 60000, 1),
            })
        total_missing = sum(g["missing_points"] for g in gaps)
        add("no_real_gaps", len(gaps) == 0,
            f"gaps={len(gaps)}, missing_points={total_missing}",
            critical=False)

        # Ranges
        bad_slot = int((~df["slot_index"].between(0, 719)).sum()) if "slot_index" in df.columns else -1
        bad_wd = int((~df["weekday_index"].between(0, 6)).sum()) if "weekday_index" in df.columns else -1
        bad_month = int((~df["month"].between(1, 12)).sum()) if "month" in df.columns else -1
        add("slot_index_range", bad_slot == 0, f"invalid_slots={bad_slot}")
        add("weekday_index_range", bad_wd == 0, f"invalid_weekday={bad_wd}")
        add("month_range", bad_month == 0, f"invalid_month={bad_month}")

        # Incomplete days (informational)
        date_counts = df.groupby("date").size() if "date" in df.columns else pd.Series(dtype=int)
        expected_per_day = int(self.expected_points_per_day)
        threshold = (expected_per_day * 95 + 99) // 100
        incomplete = date_counts[date_counts < threshold].sort_index()
        incomplete_list = [
            {"date": str(d), "points": int(c), "missing_vs_full": expected_per_day - int(c)}
            for d, c in incomplete.items()
        ]
        add("incomplete_days_info", True,
            f"count={len(incomplete_list)} (info only; may remain after edge trim)",
            critical=False)

        critical_ok = all(c["ok"] for c in checks if c["critical"])
        ready = critical_ok  # gaps optional for baseline; warn if gaps remain

        status = "READY_FOR_BASELINE" if ready and len(gaps) == 0 else (
            "READY_WITH_WARNINGS" if ready else "NOT_READY"
        )

        print(f"  Rows              : {len(df):,}")
        print(f"  Date range        : {df['date'].min() if 'date' in df.columns else 'n/a'} → "
              f"{df['date'].max() if 'date' in df.columns else 'n/a'}")
        print("-" * 65)
        for c in checks:
            mark = "OK  " if c["ok"] else "FAIL"
            level = "CRIT" if c["critical"] else "INFO"
            print(f"  [{mark}] [{level}] {c['name']}: {c['detail']}")

        if gaps:
            print("-" * 65)
            print("  Remaining real gaps:")
            for i, g in enumerate(gaps[:20], 1):
                print(f"    {i}. {g['from_time']} → {g['to_time']} "
                      f"({g['missing_points']} missing, {g['gap_minutes']} min)")

        if incomplete_list:
            print("-" * 65)
            print(f"  Incomplete days (<{threshold}/{expected_per_day} points):")
            for item in incomplete_list[:15]:
                print(f"    {item['date']}: {item['points']}/{expected_per_day} "
                      f"({item['missing_vs_full']} short)")

        print("=" * 65)
        print(f"  STATUS: {status}")
        if status == "READY_FOR_BASELINE":
            print("  Historical file is ready. You can run Build Baseline.")
        elif status == "READY_WITH_WARNINGS":
            print("  Critical checks passed, but warnings remain (gaps/incomplete days).")
            print("  Prefer option 4 (fill gaps) before baseline when possible.")
            print("  Note: filled/interpolated points can bias baseline stats.")
            print("        Automatic baseline excludes point_source=interpolated by default.")
        else:
            print("  Not ready. Fix FAIL items (options 3/4) then validate again.")
        print("=" * 65)

        report = {
            "report_type": "validate_historical",
            "series_id": self.series_id,
            "status": status,
            "rows": int(len(df)),
            "date_min": str(df["date"].min()) if "date" in df.columns else None,
            "date_max": str(df["date"].max()) if "date" in df.columns else None,
            "checks": checks,
            "remaining_gaps": gaps,
            "incomplete_days": incomplete_list,
            "grid_phase_ms": int(phase),
            "off_grid_count": off_grid,
            "source_interval_seconds": int(self.source_interval_seconds),
            "expected_points_per_day": expected_per_day,
        }
        report_path = _save_json_report("validate_historical_report", report, reports_dir=self.reports_dir)
        print(f"  Report: {short_path(report_path)}")

        logger.info(f"Validate historical status={status} report={short_path(report_path)}")
        return report

    def run_full_pipeline(
        self,
        input_files: list[Path] | None = None,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        interactive_range: bool = True,
    ) -> Path:
        """Run stages 1–6 with optional non-interactive date bounds and cooperative stop."""
        self._check_stop()
        self.stage1_load_and_clean(input_files)
        self._check_stop()
        self.stage2_convert_time()
        self._check_stop()
        self.stage3_build_time_features()
        self._check_stop()
        self.stage4_filter_range(
            start_date=start_date,
            end_date=end_date,
            interactive=interactive_range,
        )
        self._check_stop()
        self.stage5_data_quality()
        self._check_stop()
        output_path = self.stage6_save()
        logger.info("Historical data preparation finished successfully.")
        return output_path
