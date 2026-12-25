"""
Build causal formula-v3 walk-forward artifacts from prepared historical data.

This branch does not call the legacy weighted-seasonal Baseline models and does
not publish an active Baseline. It writes an isolated timestamp-level artifact
for review; Core and active Baseline pointers remain unchanged.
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

from core.baseline_contract import BASELINE_SCHEMA_VERSION, GRID_CONTRACT_VERSION
from core.baseline_versions import publish_version_from_dataframe
from core.config import resolve_path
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
from src.baseline_v3_model import build_formula_v3_walk_forward

from src.config import DEFAULT_WINDOW_DAYS, MIN_SAMPLES_READY

logger = setup_logger("baseline")


def short_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT_DIR))
    except ValueError:
        return str(path)


def _group_stats(values: np.ndarray, min_samples: int) -> dict[str, Any]:
    """Legacy descriptive group summary retained for compatibility only.

    Formula V3 builds timestamp-level causal predictions in src.baseline_v3_model
    and does not call this helper.
    """
    if isinstance(min_samples, bool) or int(min_samples) < 1:
        raise ValueError("min_samples must be a positive integer.")
    array = np.asarray(values, dtype=np.float64).reshape(-1)
    array = array[np.isfinite(array)]
    count = int(array.size)
    if count < int(min_samples):
        return {
            "count": count,
            "median": None,
            "mad": None,
            "p10": None,
            "p90": None,
            "status": "INSUFFICIENT",
        }
    center = float(np.median(array))
    mad = float(np.median(np.abs(array - center)))
    p10, p90 = np.quantile(array, [0.10, 0.90], method="linear")
    return {
        "count": count,
        "median": center,
        "mad": mad,
        "p10": float(p10),
        "p90": float(p90),
        "status": "READY",
    }


class BaselineBuilder:
    """Build the formula-v3 offline walk-forward artifact for one Series."""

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
            self.algorithm_config = baseline_config.get("algorithm") if isinstance(baseline_config.get("algorithm"), dict) else {}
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

        # The requested window is a maximum lookback. Formula v3 reports
        # insufficient reference/level/calibration rows when causal history
        # or warm-up windows are not fully available.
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
        # Formula v3 readiness is determined by causal reference and calibration
        # coverage, not by a per-weekday recurrence threshold.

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
        self.meta["window_minimum_samples_ready_days"] = None
        self.meta["window_coverage_warning"] = coverage_warning
        self.meta["window_minimum_coverage_ratio"] = coverage_target

        # History-window coverage is descriptive metadata; Formula v3 applies
        # its separate 95% calibration coverage gate per timestamp.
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
        """Build the causal formula-v3 walk-forward artifact; legacy models are not called."""
        self._check_stop()
        if self.df is None or self.df.empty:
            raise RuntimeError("No data after window filter.")

        if self.source_interval_seconds != 120:
            raise ValueError(
                "Formula v3 currently supports only 120-second Series cadence; "
                f"{self.series_id} is configured for {self.source_interval_seconds} seconds."
            )

        started = time.perf_counter()
        formula_cfg = self.algorithm_config.get("formula_v3")
        if not isinstance(formula_cfg, dict) or formula_cfg.get("enabled") is not True:
            raise RuntimeError("baseline.algorithm.formula_v3 must be explicitly enabled.")
        if formula_cfg.get("preview_only") is not True:
            raise RuntimeError("Formula v3 is offline-preview-only; publication to the active Baseline is disabled.")

        frame, model_meta = build_formula_v3_walk_forward(
            self.df,
            config=formula_cfg,
            check_stop=self._check_stop,
        )
        self._check_stop()

        diagnostics = dict(model_meta.get("diagnostics") or {})
        rows_ready = int(diagnostics.get("rows_ready") or 0)

        self.reports_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = self.reports_dir / (
            "baseline_v3_walk_forward_" + uuid.uuid4().hex[:10] + ".csv"
        )
        temporary_path = artifact_path.with_name(artifact_path.name + ".tmp")
        try:
            frame.to_csv(
                temporary_path,
                index=False,
                encoding="utf-8",
                lineterminator="\n",
            )
            self._check_stop()
            os.replace(temporary_path, artifact_path)
        finally:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass

        rows_total = int(len(frame))
        ready_ratio = rows_ready / rows_total if rows_total else 0.0
        diagnostics.update({
            "ready_slots": rows_ready,
            "insufficient_slots": max(0, rows_total - rows_ready),
            "slots_expected": rows_total,
            "ready_ratio": round(ready_ratio, 6),
        })
        model_meta["diagnostics"] = diagnostics
        model_meta["artifact_csv"] = short_path(artifact_path)
        model_meta["rows"] = rows_total

        elapsed = time.perf_counter() - started
        self.meta["algorithm"] = model_meta["algorithm"]
        self.meta["algorithm_version"] = int(model_meta["algorithm_version"])
        self.meta["selected_period"] = "weekly"
        self.meta["period_samples"] = 5040
        self.meta["minimum_independent_cycles"] = 6
        self.meta["value_transform"] = "log1p"
        self.meta["window_radius_minutes"] = 6.0
        self.meta["display_band_sigma"] = None
        self.meta["model_diagnostics"] = diagnostics
        self.meta["formula_v3"] = model_meta
        self.meta["experimental_v3_preview"] = {
            **model_meta,
            "activation": "offline_preview_only",
            "diagnostics": diagnostics,
        }
        self.meta["publication_mode"] = "offline_preview_only"
        self.meta["active_baseline_changed"] = False
        self.meta["compute_seconds"] = round(elapsed, 3)
        self.meta["rows_in_formula_artifact"] = rows_total
        self.meta["ready_slots"] = rows_ready
        self.meta["insufficient_slots"] = rows_total - rows_ready
        self.meta["total_slots"] = rows_total
        self.meta["ready_ratio"] = ready_ratio
        self.meta["observed_slots"] = rows_total
        self.meta["slot_coverage_ratio"] = float(self.meta.get("window_effective_sample_coverage_ratio") or 0.0)
        expected_history_samples = int(self.meta.get("window_effective_expected_samples") or rows_total)
        self.meta["ready_coverage_ratio"] = round(rows_ready / max(1, expected_history_samples), 6)
        self.meta["observed_ready_ratio"] = ready_ratio
        self.baseline = frame
        return frame

    # ------------------------------------------------------------------
    def save(self) -> Path:
        """Persist the formula-v3 CSV/report and, when production promotion is
        enabled in config, publish an active Baseline version keyed by
        (series_id, weekday_index, slot_index) so Core live detection can use
        the same same-weekday / same-clock-bin recurrence the model trained on.
        """
        if self.baseline is None or self.baseline.empty:
            raise RuntimeError("No formula-v3 artifact is available to report.")
        formula_cfg = self.algorithm_config.get("formula_v3")
        if (
            not isinstance(formula_cfg, dict)
            or formula_cfg.get("enabled") is not True
        ):
            raise RuntimeError(
                "baseline.algorithm.formula_v3 must be explicitly enabled."
            )

        preview = self.meta.get("experimental_v3_preview")
        if not isinstance(preview, dict) or not preview.get("artifact_csv"):
            raise RuntimeError("Formula-v3 CSV artifact is missing from builder metadata.")
        preview_path = self.reports_dir / Path(str(preview["artifact_csv"])).name
        if not preview_path.is_file() or preview_path.stat().st_size <= 0:
            raise RuntimeError(f"Formula-v3 CSV artifact is missing or empty: {preview_path}")

        report_path = self.reports_dir / (
            "baseline_v3_walk_forward_report_" + uuid.uuid4().hex[:10] + ".json"
        )
        self.meta["publication_mode"] = (
            "production" if bool(formula_cfg.get("production_promote")) else "offline_preview_only"
        )
        self.meta["active_baseline_changed"] = False
        self.meta["files"] = {
            "formula_v3_csv": short_path(preview_path),
            "report": short_path(report_path),
        }
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        temporary = report_path.with_name(report_path.name + ".tmp")
        try:
            temporary.write_text(
                json.dumps(self.meta, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, report_path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

        # Promote READY slots to an active, versioned Baseline when configured.
        if bool(formula_cfg.get("production_promote")) and self.panel is not None:
            self._publish_active_baseline(preview_path)
            self.meta["active_baseline_changed"] = True
        elif bool(formula_cfg.get("production_promote")) and self.panel is None:
            self.meta["active_baseline_changed"] = False
            self.meta["active_baseline_skip_reason"] = "no_panel_context"

        return preview_path

    # ------------------------------------------------------------------
    def _publish_active_baseline(self, artifact_csv_path: Path) -> None:
        """Convert the Formula V4 timestamp-level artifact into an active,
        versioned Baseline table keyed by (series_id, weekday_index,
        slot_index).

        Only READY slots are published. A slot is READY when Formula V4 found
        enough same-weekday, same-clock-bin weekly recurrences (6 prior weeks
        ± radius slots) and a fresh adaptive Level. Because slot identity is
        preserved in the artifact, Friday 09:30 is always judged against
        Friday 09:30 — never against Saturday 09:30 or any other weekday.
        """
        import pandas as pd

        formula_cfg = self.algorithm_config.get("formula_v3") or {}
        # PanelContext.panel_key is the canonical baseline folder (Registry
        # baseline_folder), e.g. shad_traffic.
        panel_folder = getattr(self.panel, "baseline_folder", None) or self.panel.panel_key
        root = resolve_path("data/baseline")
        baseline_id = f"v4_{self.series_id}_{int(time.time())}"

        artifact = pd.read_csv(artifact_csv_path)
        if artifact.empty:
            raise RuntimeError("Formula-v3 artifact is empty; cannot publish active Baseline.")
        if "weekday_index" not in artifact.columns or "slot_index" not in artifact.columns:
            raise RuntimeError("Formula-v3 artifact missing weekday_index / slot_index keys.")

        status_in = (
            artifact["status"].astype(str).str.strip().str.upper()
            if "status" in artifact.columns
            else pd.Series(["INSUFFICIENT"] * len(artifact))
        )
        ready_mask = status_in.eq("READY")
        if not np.any(ready_mask):
            raise RuntimeError("No READY slots in Formula-v3 artifact; refusing to publish an empty Baseline.")

        median_col = (
            "expected"
            if "expected" in artifact.columns
            else ("base" if "base" in artifact.columns else None)
        )
        if median_col is None:
            raise RuntimeError("Formula-v3 artifact has no expected/base column for Baseline median.")

        decision = pd.DataFrame(
            {
                "series_id": artifact.loc[ready_mask, "series_id"].astype(str).fillna(self.series_id),
                "weekday_index": artifact.loc[ready_mask, "weekday_index"].astype("int64"),
                "slot_index": artifact.loc[ready_mask, "slot_index"].astype("int64"),
                "count": pd.to_numeric(
                    artifact.loc[ready_mask, "reference_count"], errors="coerce"
                )
                .fillna(1)
                .astype("int64"),
                "median": pd.to_numeric(artifact.loc[ready_mask, median_col], errors="coerce"),
                "sigma": pd.to_numeric(
                    artifact.loc[ready_mask, "reference_sigma"], errors="coerce"
                ),
                "status": np.full(int(ready_mask.sum()), "READY", dtype=object),
            }
        )
        # Lower/upper 95% bands when available (decision path does not require them,
        # but they make the active artifact self-describing for dashboards).
        for band_col in ("lower_95", "upper_95"):
            if band_col in artifact.columns:
                decision[band_col] = pd.to_numeric(artifact.loc[ready_mask, band_col], errors="coerce")

        # Drop any rows whose median could not be resolved; a READY slot without
        # a usable center must not sit in the active decision index.
        before_drop = len(decision)
        decision = decision.dropna(subset=["median"]).reset_index(drop=True)
        if decision.empty:
            raise RuntimeError("No READY slots with a resolvable median; refusing to publish.")
        self.meta["active_baseline_dropped_no_median"] = int(before_drop - len(decision))

        manifest = {
            "baseline_id": baseline_id,
            "series_id": self.series_id,
            "schema_version": int(BASELINE_SCHEMA_VERSION),
            "grid_contract_version": GRID_CONTRACT_VERSION,
            "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
            "algorithm_version": 4,
            "panel_folder": panel_folder,
            "source": "formula_v4_walk_forward",
            "history_weeks": int(formula_cfg.get("history_weeks", 6)),
            "window_radius_slots": int(formula_cfg.get("window_radius_slots", 3)),
            "min_samples_ready": int(self.min_samples),
            "ready_slots": int(len(decision)),
            "total_slots": int(len(decision)),
            "ready_ratio": 1.0,
            "query_identity": self.series_id,
            "query_hash": "",
            "timezone": "Asia/Tehran",
            "published_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
                "+00:00", "Z"
            ),
            "input_range": {
                "window_start": self.meta.get("window_start"),
                "window_end": self.meta.get("window_end"),
            },
        }

        result = publish_version_from_dataframe(
            root=root,
            panel_folder=panel_folder,
            baseline_id=baseline_id,
            frame=decision,
            manifest=manifest,
            activate_after=True,
            expected_series_id=self.series_id,
            export_current_mirror=True,
        )
        if not result.get("published"):
            raise RuntimeError(
                "Active Baseline publication failed: "
                f"{result.get('errors') or result.get('validation')}"
            )
        self.meta["active_baseline_id"] = baseline_id
        self.meta["active_baseline_version_dir"] = result.get("version_dir")
        self.meta["active_baseline_activated"] = bool(result.get("activated"))
        self.meta["active_baseline_published_slots"] = int(len(decision))

    # ------------------------------------------------------------------
    def print_report(self) -> None:
        """Print the formula-v3 offline artifact summary."""
        formula = self.meta.get("formula_v3")
        if not isinstance(formula, dict):
            raise RuntimeError("Formula-v3 report metadata is unavailable.")
        diagnostics = formula.get("diagnostics") or {}
        print()
        print(title("  FORMULA V3 WALK-FORWARD REPORT"))
        self._line()
        print(f"  Series              : {self.series_id}")
        print(f"  Algorithm           : {formula.get('algorithm')}")
        print("  Mode                : OFFLINE PREVIEW — active Baseline unchanged")
        print(f"  Transform           : {formula.get('transform')}")
        print(f"  Weekly reference    : {formula.get('history_weeks')} weeks × "
              f"{2 * int(formula.get('window_radius_slots') or 0) + 1} slots "
              f"(max {formula.get('reference_max_samples')} samples)")
        print(f"  Scale floor         : {formula.get('sigma_formula')}")
        print(f"  Adaptive Level      : {formula.get('level_window')} · mask {formula.get('level_mask')}")
        print(f"  Calibration         : {formula.get('calibration_window')} · "
              f"m50/m80={formula.get('calibration_quantiles')}")
        self._line()
        print(f"  Input rows          : {diagnostics.get('rows_input', 0):,}")
        print(f"  Reference available : {diagnostics.get('rows_with_reference', 0):,}")
        print(f"  Level available     : {diagnostics.get('rows_with_level', 0):,}")
        print(f"  READY               : {diagnostics.get('rows_ready', 0):,}")
        print(f"  Calibration warmup  : {diagnostics.get('rows_calibration_warmup', 0):,}")
        print(f"  Invalid band range  : {diagnostics.get('rows_invalid_band_range', 0):,}")
        print(f"  Insufficient ref    : {diagnostics.get('rows_insufficient_reference', 0):,}")
        print(f"  Min calibration n   : {diagnostics.get('minimum_calibration_samples', 0):,}")
        print(f"  Future samples used : {diagnostics.get('future_samples_used', 0)}")
        self._line()
        print(f"  Artifact            : {formula.get('artifact_csv', '')}")
        print(f"  Compute time        : {self.meta.get('compute_seconds')} s")
        print("  Active Baseline     : NOT CHANGED")
        print()

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    def run(
        self,
        window_days: Optional[int] = None,
        interactive_window: bool = True,
    ) -> Path:
        total_steps = 5
        print()
        print(title("  BUILD FORMULA V3 WALK-FORWARD (offline preview)"))
        print(dim("  Config: config/baseline.json | causal timestamp-level Formula v3"))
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

        self._step(3, total_steps, "Computing causal formula-v3 walk-forward statistics...")
        self.compute_baseline()
        print(dim(
            f"         rows={self.meta['total_slots']:,}  "
            f"READY={self.meta['ready_slots']:,}  "
            f"INSUFFICIENT={self.meta['insufficient_slots']:,}  "
            f"({self.meta['compute_seconds']}s)"
        ))

        self._step(4, total_steps, "Saving formula-v3 offline preview artifacts...")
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
    """Shared single-panel Formula v3 offline-preview pipeline."""
    from src.config import MIN_SAMPLES_READY
    ms = int(min_samples) if min_samples is not None else int(MIN_SAMPLES_READY)
    builder = BaselineBuilder(panel=panel, window_days=window_days, min_samples=ms)
    builder.meta["pipeline_mode"] = str(mode)
    builder.meta["min_samples_ready"] = ms
    return builder.run(window_days=window_days, interactive_window=interactive_window)
