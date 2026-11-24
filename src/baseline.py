"""
Build versioned per-series Baseline artifacts from prepared historical data.

Grouping key: series_id + Saturday-based weekday_index + two-minute slot_index.
Raw historical inputs remain immutable. Only valid, non-interpolated observations
contribute to slot statistics. The Core product Rule currently consumes median,
count and READY/INSUFFICIENT status; other stored statistics are descriptive
metadata and must not be presented as active detectors.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd

from core.features import (
    IRAN,
    OFF_GRID_TIMESTAMP_REASONS,
    grid_timestamp_error,
    weekday_slot_from_components,
)
from src.panel_context import PanelContext
from src.utils import (
    DATA_BASELINE,
    DATA_HISTORICAL,
    DATA_REPORTS,
    ROOT_DIR,
    SERIES_ID,
    setup_logger,
    short_path,
)
from src.colors import info, ok, warn, title, dim

from src.config import (
    DEFAULT_WINDOW_DAYS,
    MIN_SAMPLES_READY,
    GROUP_COLS,
    BASELINE_COLUMNS,
    ROUND_STATS_TO_INT,
    PERCENTILE_METHOD,
)

logger = setup_logger("baseline")


def short_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


def _fmt_num(x: float, digits: int = 0) -> str:
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "n/a"
    if digits == 0:
        return f"{x:,.0f}"
    return f"{x:,.{digits}f}"


def _stable_median(sorted_values: np.ndarray) -> float:
    """Median for sorted finite values without adding two large middle values."""
    count = int(sorted_values.size)
    if count == 0:
        return float("nan")
    if count % 2:
        return float(sorted_values[count // 2])
    return float(sorted_values[count // 2 - 1] / 2.0 + sorted_values[count // 2] / 2.0)


def _stable_percentile(
    sorted_values: np.ndarray,
    percentile: float,
    method: str,
) -> float:
    """Percentile calculation with overflow-safe interpolation for linear/midpoint."""
    count = int(sorted_values.size)
    if count == 0:
        return float("nan")
    if method in {"linear", "midpoint"}:
        position = (count - 1) * (float(percentile) / 100.0)
        lower_index = int(np.floor(position))
        upper_index = int(np.ceil(position))
        lower = float(sorted_values[lower_index])
        upper = float(sorted_values[upper_index])
        if lower_index == upper_index:
            return lower
        if method == "midpoint":
            return lower / 2.0 + upper / 2.0
        fraction = position - lower_index
        # Difference-form interpolation preserves monotonicity more reliably
        # than summing two independently rounded weighted operands. Historical
        # inputs are constrained to the exact float64 integer range, so the
        # subtraction remains finite for all accepted source values.
        return lower + (upper - lower) * fraction
    return float(np.percentile(sorted_values, percentile, method=method))


def _group_stats(
    values: np.ndarray,
    min_samples: int,
    *,
    round_to_integer: bool = False,
) -> dict[str, Any]:
    """Build finite, overflow-aware Baseline statistics from observed values."""
    raw = np.asarray(values, dtype=np.float64).reshape(-1)
    raw = raw[np.isfinite(raw)]
    n = int(raw.size)
    if n == 0:
        return {}
    v = np.sort(raw, kind="mergesort")
    med_f = _stable_median(v)
    with np.errstate(over="ignore", invalid="ignore"):
        deviations = np.abs(v - med_f)
    if np.any(~np.isfinite(deviations)):
        return {}
    mad_f = _stable_median(np.sort(deviations, kind="mergesort"))
    p10_f = _stable_percentile(v, 10, PERCENTILE_METHOD)
    p25_f = _stable_percentile(v, 25, PERCENTILE_METHOD)
    p75_f = _stable_percentile(v, 75, PERCENTILE_METHOD)
    p90_f = _stable_percentile(v, 90, PERCENTILE_METHOD)
    if not all(np.isfinite(x) for x in (med_f, mad_f, p10_f, p25_f, p75_f, p90_f)):
        return {}

    def _store(x: float):
        if not round_to_integer:
            return float(x)
        rounded = round(x)
        if abs(rounded) > 9_223_372_036_854_775_807:
            raise OverflowError("rounded Baseline statistic exceeds signed 64-bit range")
        return int(rounded)

    return {
        "count": n,
        "median": _store(med_f),
        "mad": _store(mad_f),
        "p10": _store(p10_f),
        "p25": _store(p25_f),
        "p75": _store(p75_f),
        "p90": _store(p90_f),
        "status": "READY" if n >= min_samples else "INSUFFICIENT",
    }


class BaselineBuilder:
    """Build rolling baseline from prepared historical traffic data."""

    def __init__(
        self,
        series_id: str = SERIES_ID,
        window_days: Optional[int] = DEFAULT_WINDOW_DAYS,
        min_samples: int = MIN_SAMPLES_READY,
        panel: PanelContext | None = None,
        stop_file: Path | None = None,
    ):
        resolved_series_id = panel.series_id if panel is not None else series_id
        if not isinstance(resolved_series_id, str) or not resolved_series_id.strip():
            raise ValueError("series_id must be a non-empty string")
        if window_days is not None and (
            isinstance(window_days, bool)
            or not isinstance(window_days, int)
            or window_days < 1
        ):
            raise ValueError("window_days must be None or a positive integer")
        if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
            raise ValueError("min_samples must be a positive integer")

        self.panel = panel
        self.stop_file = Path(stop_file).resolve() if stop_file is not None else None
        self.series_id = resolved_series_id.strip()
        self.source_interval_seconds = self._resolve_source_interval_seconds(self.series_id)
        self.window_days = window_days
        self.min_samples = min_samples
        try:
            from src.config import load_baseline_config
            baseline_config = load_baseline_config()
            vp = baseline_config.get("value_policy") if isinstance(baseline_config.get("value_policy"), dict) else {}
            window_cfg = baseline_config.get("window") if isinstance(baseline_config.get("window"), dict) else {}
            self._round_to_integer = bool(vp.get("round_to_integer", False))
            self.minimum_window_coverage_ratio = float(window_cfg.get("minimum_coverage_ratio", 0.95))
        except Exception as exc:
            raise RuntimeError(f"Cannot load Baseline quality configuration: {exc}") from exc
        if (
            not np.isfinite(self.minimum_window_coverage_ratio)
            or not 0 < self.minimum_window_coverage_ratio <= 1
        ):
            raise ValueError("baseline.window.minimum_coverage_ratio must be in (0, 1].")
        self.df: Optional[pd.DataFrame] = None
        self.baseline: Optional[pd.DataFrame] = None
        self.meta: dict[str, Any] = {}
        if panel is not None:
            panel.ensure_output_dirs()
            self.historical_dir = panel.historical_dir
            self.baseline_dir = panel.baseline_dir
            self.reports_dir = panel.reports_dir
        else:
            self.historical_dir = DATA_HISTORICAL
            self.baseline_dir = DATA_BASELINE
            self.reports_dir = DATA_REPORTS

    def _check_stop(self) -> None:
        """Cooperatively stop large Baseline operations at bounded checkpoints."""
        if self.stop_file is not None and self.stop_file.is_file():
            raise KeyboardInterrupt(
                f"Baseline stop requested while calculating {self.series_id}."
            )

    @staticmethod
    def _resolve_source_interval_seconds(series_id: str) -> int:
        """Resolve the series' actual cadence from the validated Collector Registry."""
        from collector.config_loader import load_collector_config

        registry = load_collector_config()
        series_rows = registry.get("series")
        if not isinstance(series_rows, list):
            raise RuntimeError("Collector Registry series must be an array.")

        matches = [
            item for item in series_rows
            if isinstance(item, dict)
            and str(item.get("series_id") or "").strip() == series_id
        ]
        if len(matches) != 1:
            raise RuntimeError(
                f"Expected exactly one Collector Registry entry for {series_id!r}; "
                f"found {len(matches)}."
            )

        item = matches[0]
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
        raw = schedule.get("source_interval_seconds")
        if raw is None:
            raw = item.get("source_interval_seconds")
        if raw is None:
            raw = item.get("interval_seconds")
        if raw is None:
            poll = registry.get("poll") if isinstance(registry.get("poll"), dict) else {}
            raw = poll.get("interval_seconds", 120)

        if isinstance(raw, bool):
            raise ValueError(
                f"Collector Registry source interval for {series_id} must be a positive integer."
            )
        try:
            interval = int(raw)
            numeric = float(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"Collector Registry source interval for {series_id} is invalid: {raw!r}"
            ) from exc
        if numeric != interval or interval <= 0:
            raise ValueError(
                f"Collector Registry source interval for {series_id} must be a positive integer; "
                f"got {raw!r}."
            )
        return interval

    @staticmethod
    def _step(num: int, total: int, msg: str) -> None:
        print(f"  {info(f'[{num}/{total}]')} {msg}")

    @staticmethod
    def _line() -> None:
        print(dim("  " + "─" * 56))

    # ------------------------------------------------------------------
    def load_historical(self, path: Path | None = None) -> pd.DataFrame:
        self._check_stop()
        path = Path(path) if path is not None else self.historical_dir / f"{self.series_id.lower()}_historical.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"Historical file not found: {short_path(path)}\n"
                "  Run menu option 1 first."
            )

        df = pd.read_parquet(path)
        self._check_stop()

        # Raw timestamp/value are authoritative. Calendar and Baseline-slot
        # columns are rebuilt below so stale or corrupt cached features cannot
        # silently move observations into the wrong weekday/slot bucket.
        required = {"series_id", "timestamp_ms", "value"}
        missing = sorted(required - set(df.columns))
        if missing:
            raise ValueError(
                f"Historical file missing columns: {missing}\n"
                "  Re-run menu option 1 to rebuild history."
            )

        # Boolean values are numerically coercible by pandas (True -> 1,
        # False -> 0), but they are never valid source timestamps or metrics.
        # Reject them before numeric conversion so malformed Parquet inputs
        # cannot silently become plausible Baseline observations.
        for col in ("timestamp_ms", "value"):
            boolean_mask = df[col].map(
                lambda value: isinstance(value, (bool, np.bool_))
            )
            if bool(boolean_mask.any()):
                raise ValueError(
                    f"Historical column {col!r} contains boolean values; "
                    "Baseline inputs must contain numeric source data."
                )
            df[col] = pd.to_numeric(df[col], errors="coerce")

        # All Baseline statistics and Core's median comparison currently use
        # IEEE-754 float64. Beyond 2**53, not every integer is exactly
        # representable. Conservatively reject the entire unsafe range rather
        # than risk silently changing source measurements during conversion.
        max_exact_float64_integer = 2**53
        finite_value_mask = np.isfinite(
            df["value"].to_numpy(dtype=np.float64, na_value=np.nan)
        )
        outside_exact_float64_range = finite_value_mask & (
            (df["value"] > max_exact_float64_integer)
            | (df["value"] < -max_exact_float64_integer)
        )
        if bool(outside_exact_float64_range.any()):
            examples = [
                str(value)
                for value in df.loc[outside_exact_float64_range, "value"].head(5).tolist()
            ]
            raise ValueError(
                "Historical values exceed the float64 safe-integer range "
                f"(+/-{max_exact_float64_integer}). Baseline statistics may "
                f"lose source precision; examples: {examples}. "
                "Use a precision-safe numeric pipeline before building this series."
            )

        before = len(df)
        numeric = df[["timestamp_ms", "value"]].to_numpy(dtype=np.float64, copy=False)
        finite_mask = np.isfinite(numeric).all(axis=1)
        timestamp_values = df["timestamp_ms"].to_numpy(dtype=np.float64, copy=False)
        integral_timestamp_mask = (
            (timestamp_values == np.floor(timestamp_values))
            & (timestamp_values > 0)
        )

        # Every positive integral millisecond timestamp inside pandas' datetime
        # range is either on-grid or one of the explicitly allowed off-grid
        # reasons. Avoid calling Decimal + datetime.fromtimestamp once per row.
        # Keep the exact scalar validator as a rare fallback for out-of-range
        # timestamps so malformed/legacy inputs retain the old rejection path.
        pandas_min_ms = pd.Timestamp.min.value // 1_000_000
        pandas_max_ms = pd.Timestamp.max.value // 1_000_000
        outside_vector_range = (
            integral_timestamp_mask
            & (
                (timestamp_values < pandas_min_ms)
                | (timestamp_values > pandas_max_ms)
            )
        )
        if np.any(outside_vector_range):
            timestamp_reasons = df["timestamp_ms"].map(grid_timestamp_error)
            valid_timestamp_mask = (
                timestamp_reasons.isna()
                | timestamp_reasons.isin(OFF_GRID_TIMESTAMP_REASONS)
            ).to_numpy(dtype=bool)
        else:
            valid_timestamp_mask = integral_timestamp_mask

        df = df.loc[finite_mask & valid_timestamp_mask].copy()
        self.meta["rows_excluded_invalid_numeric_or_timestamp"] = before - len(df)
        if df.empty:
            raise RuntimeError("No valid finite source timestamps and values remain in historical data.")

        df["timestamp_ms"] = df["timestamp_ms"].astype("int64")
        df["value"] = df["value"].astype("float64")
        series_values = df["series_id"].astype(str).str.strip()
        unexpected_series = sorted(set(series_values) - {self.series_id})
        if unexpected_series:
            raise ValueError(
                f"Historical file for {self.series_id!r} contains unexpected series_id values: "
                f"{unexpected_series[:5]}"
            )
        df["series_id"] = self.series_id

        raw_dt = pd.to_datetime(df["timestamp_ms"], unit="ms", utc=True).dt.tz_convert(IRAN)
        slot_offset = (df["timestamp_ms"].to_numpy(dtype=np.int64) - 60_000) % 120_000
        signed_offset = np.where(
            slot_offset <= 60_000, slot_offset, slot_offset - 120_000
        )
        slot_ts = df["timestamp_ms"].to_numpy(dtype=np.int64) - signed_offset
        slot_dt = pd.to_datetime(slot_ts, unit="ms", utc=True).tz_convert(IRAN)
        weekday_index, slot_index = weekday_slot_from_components(
            slot_dt.dayofweek.to_numpy(dtype=np.int64),
            slot_dt.hour.to_numpy(dtype=np.int64),
            slot_dt.minute.to_numpy(dtype=np.int64),
        )
        df["year"] = raw_dt.dt.year.astype("int64")
        df["month"] = raw_dt.dt.month.astype("int64")
        df["date"] = raw_dt.dt.strftime("%Y-%m-%d")
        df["weekday_index"] = np.asarray(weekday_index, dtype=np.int64)
        df["slot_index"] = np.asarray(slot_index, dtype=np.int64)
        df["baseline_date"] = slot_dt.strftime("%Y-%m-%d")
        df["baseline_slot_timestamp_ms"] = slot_ts.astype("int64")
        df["baseline_slot_offset_ms"] = np.abs(signed_offset).astype("int64")
        df["is_valid"] = True

        # Provenance: default unknown if column missing (legacy files).
        # Production baseline uses observed-only; interpolated points are excluded.
        if "point_source" not in df.columns:
            df["point_source"] = "unknown"
            self.meta["point_source_policy"] = "legacy_missing_column_treated_as_unknown"
        else:
            df["point_source"] = (
                df["point_source"].fillna("unknown").astype(str).str.strip().str.lower()
            )
            df.loc[~df["point_source"].isin(
                ["observed", "interpolated", "repaired", "conflict", "unknown"]
            ), "point_source"] = "unknown"
            self.meta["point_source_policy"] = "column_present"

        rows_before_source = len(df)
        counts = df["point_source"].value_counts().to_dict()
        self.meta["point_source_counts_raw"] = {str(k): int(v) for k, v in counts.items()}

        # Exclude interpolated (fill bias) and conflict (ambiguous raw values) from stats.
        # unknown/repaired kept: unknown is legacy observed-or-not; repaired is intentional.
        inter_mask = df["point_source"].eq("interpolated")
        conflict_mask = df["point_source"].eq("conflict")
        exclude_mask = inter_mask | conflict_mask
        excluded_inter = int(inter_mask.sum())
        excluded_conflict = int(conflict_mask.sum())
        if int(exclude_mask.sum()):
            df = df.loc[~exclude_mask].copy()
        self.meta["rows_excluded_interpolated"] = excluded_inter
        self.meta["rows_excluded_conflict"] = excluded_conflict
        self.meta["rows_after_source_filter"] = len(df)
        self.meta["rows_before_source_filter"] = rows_before_source

        # Several raw samples can legitimately map to one 2-minute Baseline slot.
        # Preserve every raw point, but count only the latest observed point per
        # series/day/slot when building the historical distribution.
        slot_date_col = "baseline_date" if "baseline_date" in df.columns else "date"
        dedupe_keys = [
            key for key in ("series_id", slot_date_col, "weekday_index", "slot_index")
            if key in df.columns
        ]
        if len(dedupe_keys) >= 3:
            before_slot_dedupe = len(df)
            df = (
                df.sort_values("timestamp_ms")
                .drop_duplicates(subset=dedupe_keys, keep="last")
                .copy()
            )
            self.meta["rows_collapsed_same_baseline_slot"] = before_slot_dedupe - len(df)
        else:
            self.meta["rows_collapsed_same_baseline_slot"] = 0

        df = df.sort_values("timestamp_ms").reset_index(drop=True)

        df["timestamp_ms"] = df["timestamp_ms"].astype("int64")
        df["value"] = df["value"].astype("float64")
        df["year"] = df["year"].astype("int64")
        df["month"] = df["month"].astype("int64")
        df["weekday_index"] = df["weekday_index"].astype("int64")
        df["slot_index"] = df["slot_index"].astype("int64")

        self.meta["rows_loaded"] = before
        self.meta["rows_after_clean"] = len(df)
        self.meta["dropped_rows"] = before - len(df)
        self.meta["bad_month_rows"] = int((~df["month"].between(1, 12)).sum())
        self.meta["bad_slot_rows"] = int((~df["slot_index"].between(0, 719)).sum())
        self.meta["bad_weekday_rows"] = int((~df["weekday_index"].between(0, 6)).sum())
        self.meta["value_min"] = float(df["value"].min()) if len(df) else None
        self.meta["value_max"] = float(df["value"].max()) if len(df) else None
        self.meta["history_date_min"] = str(df["date"].min()) if len(df) else None
        self.meta["history_date_max"] = str(df["date"].max()) if len(df) else None
        self.meta["history_years"] = sorted({int(x) for x in df["year"].unique()})
        self.meta["history_months"] = sorted({int(x) for x in df["month"].unique()})

        if df.empty:
            raise RuntimeError("No valid rows left after cleaning historical data.")

        self.df = df
        return df

    # ------------------------------------------------------------------
    def apply_window(self) -> pd.DataFrame:
        self._check_stop()
        if self.df is None or self.df.empty:
            raise RuntimeError("No data loaded.")

        df = self.df
        max_ts = int(df["timestamp_ms"].max())
        min_ts_full = int(df["timestamp_ms"].min())
        expected_slots_per_day = min(
            720,
            max(1, (86400 + self.source_interval_seconds - 1) // self.source_interval_seconds),
        )
        source_interval_ms = max(1, int(self.source_interval_seconds)) * 1000

        # The requested window is a maximum lookback. A shorter available
        # source span can still produce READY weekday/slot groups when it has
        # enough weekly recurrences for the selected per-group threshold.
        if self.window_days is None:
            windowed = df.copy().reset_index(drop=True)
            min_ts = min_ts_full
            window_label: int | str = "all"
            requested_days: int | None = None
            requested_span_ms: int | None = None
        else:
            if isinstance(self.window_days, bool) or not isinstance(self.window_days, int) or self.window_days < 1:
                raise ValueError("window_days must be None or a positive integer.")
            requested_days = int(self.window_days)
            requested_span_ms = requested_days * 86400000
            min_ts = max(0, max_ts - requested_span_ms)
            windowed = df.loc[df["timestamp_ms"] >= min_ts].copy().reset_index(drop=True)
            window_label = requested_days
            if windowed.empty:
                raise RuntimeError(f"No rows inside the last {requested_days} days window.")

        if windowed.empty:
            raise RuntimeError("No valid historical rows remain in the selected Baseline window.")

        actual_start_ts = int(windowed["timestamp_ms"].min())
        actual_end_ts = int(windowed["timestamp_ms"].max())
        # Count the final source interval so timestamps exactly one week apart
        # represent a complete 7-day recurrence.
        effective_span_ms = max(0, actual_end_ts - actual_start_ts) + source_interval_ms
        coverage_days = effective_span_ms / 86400000
        minimum_required_days = 7 * int(self.min_samples)
        if coverage_days + 1e-9 < minimum_required_days:
            raise RuntimeError(
                f"Insufficient actual historical span for min_samples_ready={self.min_samples}: "
                f"{coverage_days:.2f} days are available, but at least {minimum_required_days} "
                "days are needed to observe each weekday/slot group that many times. "
                "Collect more History or lower the READY sample threshold."
            )

        effective_expected_samples = max(
            1,
            (effective_span_ms * expected_slots_per_day + 86400000 - 1) // 86400000,
        )
        effective_sample_coverage_ratio = min(1.0, len(windowed) / effective_expected_samples)

        if requested_days is not None and requested_span_ms is not None:
            requested_expected_samples = expected_slots_per_day * requested_days
            coverage_ratio = min(1.0, effective_span_ms / requested_span_ms)
            sample_coverage_ratio = min(1.0, len(windowed) / requested_expected_samples)
            effective_coverage_ratio = min(coverage_ratio, sample_coverage_ratio)
            self.meta["window_expected_start_ts"] = int(min_ts)
            self.meta["window_coverage_ratio"] = round(coverage_ratio, 4)
            self.meta["window_sample_coverage_ratio"] = round(sample_coverage_ratio, 4)
            self.meta["window_effective_coverage_ratio"] = round(effective_coverage_ratio, 4)
            self.meta["window_expected_samples"] = int(requested_expected_samples)
        else:
            coverage_ratio = None
            sample_coverage_ratio = None
            effective_coverage_ratio = effective_sample_coverage_ratio

        coverage_target = float(self.minimum_window_coverage_ratio)
        coverage_warning = bool(
            (coverage_ratio is not None and coverage_ratio < coverage_target)
            or effective_sample_coverage_ratio < coverage_target
        )
        self.meta["window_requested_days"] = requested_days
        self.meta["window_effective_days"] = round(coverage_days, 3)
        self.meta["window_coverage_days"] = round(coverage_days, 3)
        self.meta["window_effective_sample_coverage_ratio"] = round(effective_sample_coverage_ratio, 4)
        self.meta["window_effective_expected_samples"] = int(effective_expected_samples)
        self.meta["window_minimum_samples_ready_days"] = int(minimum_required_days)
        self.meta["window_coverage_warning"] = coverage_warning
        self.meta["window_minimum_coverage_ratio"] = coverage_target

        # Coverage target is a quality warning, not a second all-or-nothing
        # READY gate. Each group still requires count >= min_samples_ready.
        self.meta["window_days"] = window_label
        self.meta["window_start_ts"] = actual_start_ts
        self.meta["window_end_ts"] = max_ts
        self.meta["window_start"] = str(windowed["date"].min())
        self.meta["window_end"] = str(windowed["date"].max())
        self.meta["rows_in_window"] = len(windowed)
        self.meta["rows_total_clean"] = len(df)
        self.meta["window_years"] = sorted({int(x) for x in windowed["year"].unique()})
        self.meta["window_months"] = sorted({int(x) for x in windowed["month"].unique()})

        self._check_stop()
        self.df = windowed
        return windowed

    def compute_baseline(self) -> pd.DataFrame:
        self._check_stop()
        if self.df is None or self.df.empty:
            raise RuntimeError("No data after window filter.")

        df = self.df
        t0 = time.perf_counter()

        if PERCENTILE_METHOD in {"linear", "midpoint"}:
            # The former implementation materialized a pandas DataFrame for
            # each of up to 5,040 weekday/slot groups and sorted every group in
            # Python. Factorize the keys once, then sort and calculate each
            # statistic with NumPy array operations. The median, percentile,
            # MAD and overflow rules deliberately mirror _group_stats.
            source_values = df["value"].to_numpy(dtype=np.float64, copy=False)
            valid_rows = (
                np.isfinite(source_values)
                & df[GROUP_COLS].notna().all(axis=1).to_numpy(dtype=bool)
            )
            key_frame = df.loc[valid_rows, GROUP_COLS].reset_index(drop=True)
            values = source_values[valid_rows]
            grouped = key_frame.groupby(GROUP_COLS, sort=True, observed=True)
            n_groups = int(grouped.ngroups)

            if n_groups:
                self._check_stop()
                group_codes = grouped.ngroup().to_numpy(dtype=np.int64, copy=False)
                counts = np.bincount(group_codes, minlength=n_groups).astype(np.int64, copy=False)
                starts = np.cumsum(counts, dtype=np.int64) - counts

                order = np.lexsort((values, group_codes))
                sorted_codes = group_codes[order]
                sorted_values = values[order]

                def _medians_from_sorted(sorted_array: np.ndarray) -> np.ndarray:
                    lower_index = starts + (counts - 1) // 2
                    upper_index = starts + counts // 2
                    lower = sorted_array[lower_index]
                    upper = sorted_array[upper_index]
                    even = (counts % 2) == 0
                    result = upper.copy()
                    result[even] = lower[even] / 2.0 + upper[even] / 2.0
                    return result

                def _percentile_from_sorted(percentile: float) -> np.ndarray:
                    # Keep each group's interpolation local to its own sorted
                    # slice. This deliberately uses the same scalar routine as
                    # _group_stats so the optimized path cannot drift from the
                    # canonical percentile semantics at floating-point edges.
                    result = np.empty(n_groups, dtype=np.float64)
                    for group_number in range(n_groups):
                        if group_number % 256 == 0:
                            self._check_stop()
                        start = int(starts[group_number])
                        end = start + int(counts[group_number])
                        result[group_number] = _stable_percentile(
                            sorted_values[start:end],
                            percentile,
                            PERCENTILE_METHOD,
                        )
                    return result

                medians = _medians_from_sorted(sorted_values)
                with np.errstate(over="ignore", invalid="ignore"):
                    deviations = np.abs(sorted_values - medians[sorted_codes])
                invalid_deviation = ~np.isfinite(deviations)
                invalid_groups = (
                    np.bincount(
                        sorted_codes[invalid_deviation], minlength=n_groups
                    ) > 0
                )

                deviation_order = np.lexsort((deviations, sorted_codes))
                sorted_deviations = deviations[deviation_order]
                mad = _medians_from_sorted(sorted_deviations)
                p10 = _percentile_from_sorted(10.0)
                p25 = _percentile_from_sorted(25.0)
                p75 = _percentile_from_sorted(75.0)
                p90 = _percentile_from_sorted(90.0)

                finite_stats = (
                    np.isfinite(medians)
                    & np.isfinite(mad)
                    & np.isfinite(p10)
                    & np.isfinite(p25)
                    & np.isfinite(p75)
                    & np.isfinite(p90)
                )
                # A quantile vector must be monotone for every group.
                # Fail before writing an artifact and include group coordinates
                # and raw values so a bad input or algorithm regression is
                # diagnosable without inspecting an already-published file.
                quantile_ordered = (
                    (p10 <= p25)
                    & (p25 <= medians)
                    & (medians <= p75)
                    & (p75 <= p90)
                )
                invalid_quantiles = ~quantile_ordered
                if np.any(invalid_quantiles):
                    bad_group = int(np.flatnonzero(invalid_quantiles)[0])
                    group_key = grouped.size().index[bad_group]
                    start = int(starts[bad_group])
                    end = start + int(counts[bad_group])
                    sample_values = sorted_values[start:end]
                    raise RuntimeError(
                        "Baseline percentile calculation produced unordered "
                        f"quantiles for {self.series_id} group={group_key}: "
                        f"p10={p10[bad_group]!r}, p25={p25[bad_group]!r}, "
                        f"median={medians[bad_group]!r}, "
                        f"p75={p75[bad_group]!r}, p90={p90[bad_group]!r}; "
                        f"sample_count={counts[bad_group]}, "
                        f"value_min={sample_values[0]!r}, "
                        f"value_max={sample_values[-1]!r}, "
                        f"percentile_method={PERCENTILE_METHOD!r}."
                    )
                valid_groups = (~invalid_groups) & finite_stats
                group_index = grouped.size().index
                baseline = group_index[valid_groups].to_frame(index=False)
                baseline["count"] = counts[valid_groups]
                baseline["median"] = medians[valid_groups]
                baseline["mad"] = mad[valid_groups]
                baseline["p10"] = p10[valid_groups]
                baseline["p25"] = p25[valid_groups]
                baseline["p75"] = p75[valid_groups]
                baseline["p90"] = p90[valid_groups]
                baseline["status"] = np.where(
                    counts[valid_groups] >= self.min_samples,
                    "READY",
                    "INSUFFICIENT",
                )

                if self._round_to_integer and not baseline.empty:
                    int64_max = 9_223_372_036_854_775_807
                    for column in ("median", "mad", "p10", "p25", "p75", "p90"):
                        rounded_values = []
                        for raw_value in baseline[column].to_numpy(dtype=np.float64, copy=False):
                            rounded_value = round(float(raw_value))
                            if abs(rounded_value) > int64_max:
                                raise OverflowError(
                                    "rounded Baseline statistic exceeds signed 64-bit range"
                                )
                            rounded_values.append(rounded_value)
                        baseline[column] = pd.Series(
                            rounded_values, index=baseline.index, dtype="int64"
                        )
            else:
                n_groups = 0
                baseline = pd.DataFrame(columns=BASELINE_COLUMNS)
        else:
            # Preserve support for NumPy percentile methods that pandas does
            # not expose as GroupBy.quantile interpolation modes.
            records: list[dict[str, Any]] = []
            grouped = df.groupby(GROUP_COLS, sort=True, observed=True)
            n_groups = int(grouped.ngroups)
            for group_index, (key, grp) in enumerate(grouped):
                if group_index % 128 == 0:
                    self._check_stop()
                series_id, weekday_index, slot_index = key
                group_values = grp["value"].to_numpy(dtype=np.float64, copy=False)
                stats = _group_stats(
                    group_values,
                    self.min_samples,
                    round_to_integer=self._round_to_integer,
                )
                if not stats:
                    continue
                records.append({
                    "series_id": series_id,
                    "weekday_index": int(weekday_index),
                    "slot_index": int(slot_index),
                    **stats,
                })
            baseline = pd.DataFrame.from_records(records)

        self._check_stop()
        elapsed = time.perf_counter() - t0

        if not baseline.empty:
            baseline = baseline[BASELINE_COLUMNS]
            baseline = baseline.sort_values(
                ["series_id", "weekday_index", "slot_index"]
            ).reset_index(drop=True)

            # Respect the configured output schema. The production contract
            # intentionally omits legacy statistics such as mean/std.
            # Only coerce columns that are actually present in this frame.
            integer_columns = {"count", "weekday_index", "slot_index"}
            for col in integer_columns.intersection(baseline.columns):
                baseline[col] = pd.to_numeric(baseline[col], errors="raise").astype("int64")
            if ROUND_STATS_TO_INT:
                for col in {"median", "mad", "p10", "p25", "p75", "p90", "iqr", "min", "max", "mean", "std"}.intersection(baseline.columns):
                    baseline[col] = pd.to_numeric(baseline[col], errors="raise").round()

        if not baseline.empty:
            quantile_columns = ("p10", "p25", "median", "p75", "p90")
            if all(column in baseline.columns for column in quantile_columns):
                quantile_values = baseline.loc[:, quantile_columns].to_numpy(dtype=np.float64)
                ordered_rows = np.all(
                    quantile_values[:, :-1] <= quantile_values[:, 1:],
                    axis=1,
                )
                if not bool(np.all(ordered_rows)):
                    bad_position = int(np.flatnonzero(~ordered_rows)[0])
                    bad_row = baseline.iloc[bad_position]
                    raise RuntimeError(
                        "Baseline quantiles became unordered after output "
                        "normalization for "
                        f"{self.series_id} weekday_index={int(bad_row['weekday_index'])}, "
                        f"slot_index={int(bad_row['slot_index'])}: "
                        + ", ".join(
                            f"{column}={bad_row[column]!r}"
                            for column in quantile_columns
                        )
                    )

        ready = int((baseline["status"] == "READY").sum()) if len(baseline) else 0
        insuf = int((baseline["status"] == "INSUFFICIENT").sum()) if len(baseline) else 0

        self.meta["group_key"] = list(GROUP_COLS)
        self.meta["groups_seen"] = n_groups
        self.meta["total_slots"] = len(baseline)
        self.meta["ready_slots"] = ready
        self.meta["insufficient_slots"] = insuf
        self.meta["min_samples"] = int(self.min_samples)
        self.meta["compute_seconds"] = round(elapsed, 3)
        self.meta["built_at_utc"] = datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

        # Keep the report aligned with the canonical production Rule set.
        # Only median is consumed by baseline.median_deviation in Core;
        # MAD and percentiles are descriptive metadata, not active detectors.
        self.meta["detection_layers"] = {
            "active_rule": {
                "rule_id": "baseline.median_deviation",
                "uses": ["median", "count", "status"],
                "note": "Core compares each point with the median of its READY weekday/slot group.",
            },
            "diagnostic_statistics": {
                "uses": ["mad", "p10", "p25", "p75", "p90"],
                "note": "Stored for inspection only; they do not trigger production detections.",
            },
        }

        expected_slots_per_day = min(720, max(1, (86400 + self.source_interval_seconds - 1) // self.source_interval_seconds))
        expected_full_week_slots = 7 * expected_slots_per_day
        observed_slots = int(len(baseline))
        ready_slots = ready
        if len(baseline):
            self.meta["count_min"] = int(baseline["count"].min())
            self.meta["count_max"] = int(baseline["count"].max())
            self.meta["count_median"] = float(baseline["count"].median())
            self.meta["median_of_medians"] = float(baseline["median"].median())
            # Backward-compatible ratio: READY among observed weekday/slot groups.
            self.meta["ready_ratio"] = round(ready / observed_slots, 4)
            weekday_coverage = {}
            for weekday in range(7):
                subset = baseline.loc[baseline["weekday_index"] == weekday]
                weekday_coverage[str(weekday)] = {
                    "observed_slots": int(subset["slot_index"].nunique()),
                    "ready_slots": int((subset["status"] == "READY").sum()),
                    "expected_slots": expected_slots_per_day,
                }
        else:
            self.meta["count_min"] = 0
            self.meta["count_max"] = 0
            self.meta["count_median"] = 0.0
            self.meta["median_of_medians"] = None
            self.meta["ready_ratio"] = 0.0
            weekday_coverage = {
                str(weekday): {"observed_slots": 0, "ready_slots": 0, "expected_slots": expected_slots_per_day}
                for weekday in range(7)
            }

        self.meta["source_interval_seconds"] = int(self.source_interval_seconds)
        self.meta["expected_slots_per_day"] = int(expected_slots_per_day)
        self.meta["observed_slots"] = observed_slots
        self.meta["missing_slots"] = max(0, expected_full_week_slots - observed_slots)
        self.meta["expected_full_week_slots"] = expected_full_week_slots
        self.meta["slot_coverage_ratio"] = round(
            min(1.0, observed_slots / expected_full_week_slots), 4
        )
        self.meta["ready_coverage_ratio"] = round(
            ready_slots / expected_full_week_slots, 4
        )
        self.meta["observed_ready_ratio"] = round(
            ready_slots / observed_slots, 4
        ) if observed_slots else 0.0
        self.meta["weekday_coverage"] = weekday_coverage

        self.baseline = baseline
        return baseline

    # ------------------------------------------------------------------
    def save(self) -> Path:
        """Publish a versioned baseline under panel folder and activate it.

        Layout: data/baseline/{panel}/versions/{baseline_id}/baseline.parquet
                + manifest.json, then atomic active.json pointer.
        """
        if self.baseline is None or self.baseline.empty:
            raise RuntimeError("No baseline to save.")
        if int(self.meta.get("ready_slots") or 0) < 1:
            raise RuntimeError("Baseline has no READY slots; refusing to publish an unusable reference.")

        import time
        from core.baseline_contract import build_manifest_identity, build_manifest_quality
        from core.baseline_versions import publish_version_from_dataframe
        from src.utils import DATA_BASELINE, short_path

        version = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
        self.meta["baseline_version"] = version
        self.meta["series_id"] = self.series_id
        self.meta["columns"] = list(BASELINE_COLUMNS)
        self.meta["min_samples_ready"] = int(self.min_samples)

        panel_folder = None
        if self.panel is not None:
            panel_folder = self.panel.panel_key
            baseline_root = self.panel.baseline_dir.parent  # data/baseline
        else:
            # Single-series fallback: use series_id lowercased as folder
            panel_folder = str(self.series_id).lower()
            baseline_root = DATA_BASELINE

        source_provenance = self.meta.get("source_provenance") if isinstance(self.meta.get("source_provenance"), dict) else {}
        if not source_provenance and self.panel is not None:
            # Manual builds can inherit provenance only when the mutable
            # compatibility Parquet is byte-identical to the active history version.
            try:
                from core.baseline_versions import sha256_file
                pointer_path = self.historical_dir / "active.json"
                pointer = json.loads(pointer_path.read_text(encoding="utf-8")) if pointer_path.is_file() else {}
                history_id = str(pointer.get("history_version_id") or "") if isinstance(pointer, dict) else ""
                history_dir = self.historical_dir / "versions" / history_id if history_id else None
                history_manifest_path = history_dir / "manifest.json" if history_dir else None
                history_manifest = json.loads(history_manifest_path.read_text(encoding="utf-8")) if history_manifest_path and history_manifest_path.is_file() else {}
                active_history_artifact = history_dir / "historical.parquet" if history_dir else None
                current_history_artifact = self.historical_dir / f"{self.series_id.lower()}_historical.parquet"
                prepared = history_manifest.get("prepared_artifacts") if isinstance(history_manifest.get("prepared_artifacts"), dict) else {}
                if (
                    str(history_manifest.get("series_id") or "") == self.series_id
                    and active_history_artifact is not None
                    and active_history_artifact.is_file()
                    and current_history_artifact.is_file()
                    and sha256_file(active_history_artifact) == sha256_file(current_history_artifact)
                ):
                    collection = history_manifest.get("collection") if isinstance(history_manifest.get("collection"), dict) else {}
                    query_definition = dict(
                        history_manifest.get("query_definition")
                        if isinstance(history_manifest.get("query_definition"), dict) else {}
                    )
                    if query_definition.get("snapshot"):
                        query_definition["snapshot"] = short_path(history_dir / str(query_definition["snapshot"]))
                    source_provenance = {
                        "history_version_id": history_id,
                        "history_manifest": short_path(history_manifest_path),
                        "history_manifest_sha256": sha256_file(history_manifest_path),
                        "historical_parquet": short_path(active_history_artifact),
                        "historical_parquet_sha256": str(prepared.get("parquet_sha256") or ""),
                        "raw_csv": str(collection.get("raw_csv") or ""),
                        "raw_csv_sha256": str(collection.get("raw_csv_sha256") or ""),
                        "raw_metadata": str(collection.get("raw_metadata") or ""),
                        "raw_metadata_sha256": str(collection.get("raw_metadata_sha256") or ""),
                        "query_identity": str(history_manifest.get("query_identity") or ""),
                        "query_hash": str(query_definition.get("sha256") or ""),
                        "query_definition": query_definition,
                        "source_context": history_manifest.get("source_context") or {},
                    }
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                source_provenance = {}
        identity = build_manifest_identity(
            baseline_id=str(version),
            series_id=str(self.series_id),
            query_identity=str(source_provenance.get("query_identity") or ""),
            query_hash=str(source_provenance.get("query_hash") or (source_provenance.get("query_definition") or {}).get("sha256") or ""),
            window_start=str(self.meta.get("window_start") or ""),
            window_end=str(self.meta.get("window_end") or ""),
            min_samples_ready=int(self.min_samples),
            pipeline_mode=str(self.meta.get("pipeline_mode") or "manual"),
        )
        quality = build_manifest_quality(
            ready_slots=int(self.meta.get("ready_slots") or 0),
            total_slots=int(self.meta.get("total_slots") or 0),
            rows_in_window=int(self.meta.get("rows_in_window") or 0),
            rows_excluded_interpolated=int(self.meta.get("rows_excluded_interpolated") or 0),
            rows_excluded_conflict=int(self.meta.get("rows_excluded_conflict") or 0),
        )
        manifest = {**identity, **quality, **{k: self.meta.get(k) for k in (
            "window_days", "window_requested_days", "window_effective_days",
            "window_start", "window_end",
            "window_expected_start_ts", "window_coverage_days",
            "window_coverage_ratio", "window_sample_coverage_ratio",
            "window_effective_coverage_ratio", "window_expected_samples",
            "window_effective_sample_coverage_ratio", "window_effective_expected_samples",
            "window_minimum_samples_ready_days", "window_coverage_warning",
            "window_minimum_coverage_ratio", "source_interval_seconds",
            "expected_slots_per_day",
            "slot_coverage_ratio", "ready_coverage_ratio",
            "group_key", "columns",
        )}}
        if source_provenance:
            manifest["source_provenance"] = source_provenance
        manifest["quality_summary"] = {
            "rows_loaded": int(self.meta.get("rows_loaded") or 0),
            "rows_after_clean": int(self.meta.get("rows_after_clean") or 0),
            "rows_in_window": int(self.meta.get("rows_in_window") or 0),
            "rows_excluded_invalid_numeric_or_timestamp": int(self.meta.get("rows_excluded_invalid_numeric_or_timestamp") or 0),
            "rows_excluded_interpolated": int(self.meta.get("rows_excluded_interpolated") or 0),
            "rows_excluded_conflict": int(self.meta.get("rows_excluded_conflict") or 0),
            "rows_collapsed_same_baseline_slot": int(self.meta.get("rows_collapsed_same_baseline_slot") or 0),
            "ready_slots": int(self.meta.get("ready_slots") or 0),
            "insufficient_slots": int(self.meta.get("insufficient_slots") or 0),
            "ready_ratio": float(self.meta.get("ready_ratio") or 0.0),
            "observed_slots": int(self.meta.get("observed_slots") or 0),
            "missing_slots": int(self.meta.get("missing_slots") or 0),
            "expected_full_week_slots": int(self.meta.get("expected_full_week_slots") or 5040),
            "source_interval_seconds": int(self.meta.get("source_interval_seconds") or 120),
            "expected_slots_per_day": int(self.meta.get("expected_slots_per_day") or 720),
            "slot_coverage_ratio": float(self.meta.get("slot_coverage_ratio") or 0.0),
            "ready_coverage_ratio": float(self.meta.get("ready_coverage_ratio") or 0.0),
            "observed_ready_ratio": float(self.meta.get("observed_ready_ratio") or 0.0),
            "weekday_coverage": self.meta.get("weekday_coverage") or {},
        }
        self.meta["manifest"] = manifest

        result = publish_version_from_dataframe(
            root=baseline_root,
            panel_folder=panel_folder,
            baseline_id=str(version),
            frame=self.baseline,
            manifest=manifest,
            activate_after=True,
            expected_series_id=str(self.series_id),
            export_current_mirror=True,
        )
        if not result.get("published"):
            raise RuntimeError(f"Baseline publish failed: {result.get('errors') or result}")
        if not result.get("activated"):
            activation = result.get("activation") or {}
            raise RuntimeError(
                "Baseline version was written and validated but was not activated; "
                "Core will continue using the previous active version. "
                f"Activation details: {activation.get('errors') or activation}"
            )

        art = (
            baseline_root / panel_folder / "versions" / str(version) / "baseline.parquet"
        )
        self.meta["files"] = {
            "parquet": short_path(art),
            "manifest": short_path(
                baseline_root / panel_folder / "versions" / str(version) / "manifest.json"
            ),
            "active": short_path(baseline_root / panel_folder / "active.json"),
            "publish": result,
        }
        # Also write report under panel reports if available
        try:
            report_path = self.reports_dir / "baseline_report.json"
            versioned_report_path = self.reports_dir / f"baseline_report_{version}.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            import json
            report_payload = json.dumps(self.meta, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            for target in (versioned_report_path, report_path):
                temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
                try:
                    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                        handle.write(report_payload)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, target)
                finally:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
            self.meta["files"]["report"] = short_path(report_path)
            self.meta["files"]["versioned_report"] = short_path(versioned_report_path)
        except OSError:
            pass
        return art


    def print_report(self) -> None:
        b = self.baseline
        m = self.meta

        print()
        print(title("  BASELINE REPORT"))
        self._line()
        print(f"  Series        : {self.series_id}")
        print(f"  Group key     : series + weekday_index + slot_index")
        print(f"  Window        : {m.get('window_days')} days  ('all' = full historical range)")
        print(f"  Range         : {m.get('window_start')}  →  {m.get('window_end')}")
        print(f"  Rows in window: {m.get('rows_in_window', 0):,}")
        if m.get("rows_excluded_interpolated"):
            print(f"  Excluded interpolated: {m.get('rows_excluded_interpolated', 0):,}")
        if m.get("point_source_counts_raw"):
            print(f"  Source mix (pre-filter): {m.get('point_source_counts_raw')}")
        years = m.get("window_years") or []
        months = m.get("window_months") or []
        print(f"  Years in window : {years}")
        print(f"  Months in window: {months}")
        self._line()
        print(f"  Slots total   : {m.get('total_slots', 0):,}  "
              f"(full week = {m.get('expected_full_week_slots', 5040):,})")
        print(f"  READY         : {ok(str(m.get('ready_slots', 0)))}")
        print(f"  INSUFFICIENT  : {warn(str(m.get('insufficient_slots', 0)))}")
        print(f"  READY ratio   : {m.get('ready_ratio', 0):.1%}")
        print(f"  Min samples   : {m.get('min_samples')}")
        print(
            f"  Count range   : {m.get('count_min')} … {m.get('count_max')}  "
            f"(median {m.get('count_median')})"
        )
        self._line()

        mom = m.get("median_of_medians")
        if mom is not None:
            print(f"  Median of medians : {_fmt_num(mom)}")
        vmin, vmax = m.get("value_min"), m.get("value_max")
        if vmin is not None and vmax is not None:
            print(f"  Raw value range   : {_fmt_num(vmin)} … {_fmt_num(vmax)}")
        print(f"  Compute time      : {m.get('compute_seconds')} s")
        self._line()
        print(title("  Production Baseline usage"))
        print(dim("  Active Core rule: baseline.median_deviation (median + READY status)"))
        print(dim("  Diagnostic only: MAD, p10, p25, p75 and p90 (not independent detectors)"))
        self._line()

        if b is not None and not b.empty:
            ready = b[b["status"] == "READY"].head(5)
            if len(ready):
                print(title("  Sample READY slots"))
                for _, r in ready.iterrows():
                    print(
                        f"    wd={int(r['weekday_index'])} "
                        f"slot={int(r['slot_index']):03d}  "
                        f"n={int(r['count']):2d}  "
                        f"med={_fmt_num(r['median'])}  "
                        f"mad={_fmt_num(r['mad'])}  "
                        f"p10={_fmt_num(r['p10'])}  "
                        f"p90={_fmt_num(r['p90'])}"
                    )
                self._line()

        print(ok(f"  Version : {m.get('baseline_version')}"))
        files = m.get("files") or {}
        print(dim(f"  Output  : {files.get('parquet', '')}"))
        print(dim(f"           {files.get('csv', '')}"))
        print(dim(f"           {files.get('report', '')}"))
        print()

    # ------------------------------------------------------------------
    def run(
        self,
        window_days: Optional[int] = None,
        interactive_window: bool = True,
    ) -> Path:
        total_steps = 5
        print()
        print(title("  BUILD BASELINE (production)"))
        print(dim("  Config: config/baseline.json | single table | weekday + slot"))
        print()

        self._step(1, total_steps, "Loading historical data...")
        self.load_historical()
        print(dim(
            f"         rows={self.meta['rows_after_clean']:,}  "
            f"dropped={self.meta['dropped_rows']:,}  "
            f"years={self.meta.get('history_years')}"
        ))

        self._step(2, total_steps, "Selecting data window...")
        if window_days is not None:
            self.window_days = None if window_days <= 0 else int(window_days)
        elif interactive_window:
            default = DEFAULT_WINDOW_DAYS
            default_label = "all" if default is None else str(default)
            print(dim(f"         Default: {default_label} days (Enter = default)"))
            print(dim("         Type days e.g. 60 | 90 | 0 or all = full history"))
            raw = input("         Window days [Enter=default]: ").strip().lower()
            if not raw:
                self.window_days = default
            elif raw in ("all", "0"):
                self.window_days = None
            else:
                try:
                    val = int(raw)
                    self.window_days = None if val <= 0 else max(7, val)
                except ValueError:
                    print(warn("         Invalid input — using default."))
                    self.window_days = default

        self.apply_window()
        print(dim(
            f"         {self.meta['window_start']} → {self.meta['window_end']}  "
            f"({self.meta['rows_in_window']:,} rows)"
        ))

        self._step(3, total_steps, "Computing group statistics...")
        self.compute_baseline()
        print(dim(
            f"         slots={self.meta['total_slots']:,}  "
            f"READY={self.meta['ready_slots']:,}  "
            f"INSUFFICIENT={self.meta['insufficient_slots']:,}  "
            f"({self.meta['compute_seconds']}s)"
        ))

        self._step(4, total_steps, "Saving baseline files...")
        path = self.save()
        print(dim(f"         {short_path(path)}"))

        self._step(5, total_steps, "Done.")
        self.print_report()
        return path


def build_baseline_pipeline(
    *,
    panel,
    window_days,
    min_samples=None,
    interactive_window: bool = False,
    mode: str = "manual",
):
    """Shared Manual/Automatic baseline path (B2.1)."""
    from src.config import MIN_SAMPLES_READY
    ms = int(min_samples) if min_samples is not None else int(MIN_SAMPLES_READY)
    builder = BaselineBuilder(panel=panel, window_days=window_days, min_samples=ms)
    builder.meta["pipeline_mode"] = str(mode)
    builder.meta["min_samples_ready"] = ms
    return builder.run(window_days=window_days, interactive_window=interactive_window)
