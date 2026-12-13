#!/usr/bin/env python3
"""Time-blocked empirical calibration report for Formula V3 outer bands.

This script reads walk-forward CSVs only. It never changes source data or config.
The recommendation is fit on earlier timestamps and reported on a later holdout.
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

_GRID_MS = 120_000
_DAY_MS = 86_400_000


def _higher_quantile(values: np.ndarray, quantile: float) -> float:
    finite = np.asarray(values, dtype=np.float64)
    finite = finite[~np.isnan(finite)]
    if not finite.size:
        raise ValueError("No usable fit scores are available.")
    finite.sort()
    index = min(finite.size - 1, max(0, int(math.ceil(quantile * (finite.size - 1)))))
    return float(finite[index])


def _run_summary(outside: np.ndarray, timestamps: np.ndarray) -> tuple[int, int]:
    """Count runs of at least three consecutive outside samples; gaps break runs."""
    runs: list[int] = []
    current = 0
    previous: int | None = None
    for is_outside, raw_timestamp in zip(outside, timestamps):
        timestamp = int(raw_timestamp)
        contiguous = previous is not None and timestamp - previous <= int(_GRID_MS * 1.5)
        if is_outside:
            if current and not contiguous:
                runs.append(current)
                current = 1
            else:
                current = current + 1 if contiguous else 1
        elif current:
            runs.append(current)
            current = 0
        previous = timestamp
    if current:
        runs.append(current)
    long_runs = [length for length in runs if length >= 3]
    return len(long_runs), max(runs, default=0)


def _load_inputs(pattern: str) -> pd.DataFrame:
    matches = sorted(set(glob.glob(pattern)))
    if not matches and Path(pattern).is_file():
        matches = [pattern]
    if not matches:
        raise FileNotFoundError(f"No CSV matched: {pattern}")
    frames: list[pd.DataFrame] = []
    for filename in matches:
        path = Path(filename)
        frame = pd.read_csv(path)
        if frame.empty:
            continue
        if "series_id" not in frame.columns:
            frame["series_id"] = path.stem
        else:
            ids = frame["series_id"].astype("string").str.strip()
            frame["series_id"] = ids.mask(ids.isna() | ids.eq(""), path.stem)
        frames.append(frame)
    if not frames:
        raise ValueError("All matching CSV files are empty.")
    return pd.concat(frames, ignore_index=True, sort=False)


def _prepare(frame: pd.DataFrame, days: float) -> pd.DataFrame:
    timestamp_column = next(
        (name for name in ("timestamp_ms", "baseline_slot_timestamp_ms") if name in frame.columns),
        None,
    )
    if timestamp_column is None:
        raise ValueError("CSV must contain timestamp_ms or baseline_slot_timestamp_ms.")
    for required in ("z", "m80"):
        if required not in frame.columns:
            raise ValueError(f"CSV is missing required Formula V3 column: {required}")

    selected = frame.copy()
    selected["timestamp_ms"] = pd.to_numeric(selected[timestamp_column], errors="coerce")
    selected["z"] = pd.to_numeric(selected["z"], errors="coerce")
    selected["m80"] = pd.to_numeric(selected["m80"], errors="coerce")
    if "outer_band_multiplier" in selected.columns:
        selected["outer_band_multiplier"] = pd.to_numeric(
            selected["outer_band_multiplier"], errors="coerce"
        )
    else:
        selected["outer_band_multiplier"] = 1.0
    selected["outer_band_multiplier"] = selected["outer_band_multiplier"].fillna(1.0)
    if "status" in selected.columns:
        selected = selected[selected["status"].astype(str).str.strip().str.upper().eq("READY")]

    valid = (
        np.isfinite(selected["timestamp_ms"])
        & np.isfinite(selected["z"])
        & np.isfinite(selected["m80"])
        & np.isfinite(selected["outer_band_multiplier"])
        & (selected["m80"] >= 0)
        & selected["outer_band_multiplier"].between(1.0, 3.0)
    )
    selected = selected[valid].copy()
    if selected.empty:
        return selected
    selected["timestamp_ms"] = selected["timestamp_ms"].astype("int64")
    # m80 in the current model is already effective (base q80 × k); recover
    # the unscaled base q80 score so one stable coefficient can be fit per Series.
    # A zero-width band with non-zero Z is an infinite-score exit, not a row to drop.
    numerator = selected["z"].abs().to_numpy(dtype=np.float64) * selected[
        "outer_band_multiplier"
    ].to_numpy(dtype=np.float64)
    denominator = selected["m80"].to_numpy(dtype=np.float64)
    base_score = np.zeros(len(selected), dtype=np.float64)
    np.divide(numerator, denominator, out=base_score, where=denominator > 0)
    base_score[(denominator == 0) & (numerator > 0)] = np.inf
    selected["base_score"] = base_score
    selected = selected[~np.isnan(selected["base_score"])].copy()
    selected = selected.sort_values(["series_id", "timestamp_ms"])
    selected = selected.drop_duplicates(["series_id", "timestamp_ms"], keep="last")

    recent: list[pd.DataFrame] = []
    for _, group in selected.groupby("series_id", sort=True):
        cutoff = int(group["timestamp_ms"].max() - days * _DAY_MS)
        window = group[group["timestamp_ms"] >= cutoff]
        if not window.empty:
            recent.append(window)
    return pd.concat(recent, ignore_index=True) if recent else selected.iloc[0:0]


def _analyse_series(
    series_id: str,
    frame: pd.DataFrame,
    *,
    target_percent: float,
    fit_ratio: float,
    minimum_fit_samples: int,
    max_multiplier: float,
    timezone_name: str,
) -> dict[str, Any] | None:
    frame = frame.sort_values("timestamp_ms").reset_index(drop=True)
    split = int(math.floor(len(frame) * fit_ratio))
    fit = frame.iloc[:split].copy()
    holdout = frame.iloc[split:].copy()
    if len(fit) < minimum_fit_samples or len(holdout) < 300:
        print(
            f"{series_id}: skipped; needs at least {minimum_fit_samples} fit and 300 holdout rows "
            f"(got {len(fit)} and {len(holdout)})."
        )
        return None

    factors = frame["outer_band_multiplier"].to_numpy(dtype=np.float64)
    zero_width_rows = int((frame["m80"] <= 0).sum())
    current_multiplier = float(np.max(factors))
    if not math.isfinite(current_multiplier) or not 1.0 <= current_multiplier <= max_multiplier:
        raise ValueError(f"{series_id}: current coefficient is outside 1.0..{max_multiplier:g}.")
    if np.unique(factors).size > 1:
        print(
            f"{series_id}: note: the file contains more than one historical coefficient; "
            f"the no-narrowing reference is the maximum ({current_multiplier:.3f}x)."
        )

    fit_score = fit["base_score"].to_numpy(dtype=np.float64)
    holdout_score = holdout["base_score"].to_numpy(dtype=np.float64)
    fit_current = fit_score > fit["outer_band_multiplier"].to_numpy(dtype=np.float64)
    holdout_current = holdout_score > holdout["outer_band_multiplier"].to_numpy(dtype=np.float64)

    quantile = 1.0 - target_percent / 100.0
    fitted_quantile = _higher_quantile(fit_score, quantile)
    recommended = min(max_multiplier, max(1.0, current_multiplier, fitted_quantile))
    capped = fitted_quantile > max_multiplier
    fit_proposed = fit_score > recommended
    holdout_proposed = holdout_score > recommended

    holdout_timestamps = holdout["timestamp_ms"].to_numpy(dtype=np.int64)
    current_runs, current_longest = _run_summary(holdout_current, holdout_timestamps)
    proposed_runs, proposed_longest = _run_summary(holdout_proposed, holdout_timestamps)

    local_hours = pd.to_datetime(
        holdout["timestamp_ms"], unit="ms", utc=True
    ).dt.tz_convert(timezone_name).dt.hour
    hourly_frame = pd.DataFrame({
        "hour": local_hours.to_numpy(),
        "outside": holdout_proposed,
    })
    hourly = hourly_frame.groupby("hour").agg(
        samples=("outside", "size"), outside_rate=("outside", "mean")
    )
    hourly_rows = [
        {
            "hour": int(hour),
            "samples": int(row["samples"]),
            "outside_percent": round(float(row["outside_rate"]) * 100.0, 2),
        }
        for hour, row in hourly.iterrows()
        if int(row["samples"]) >= 30
    ]

    print(f"\nSeries: {series_id}")
    print(f"  READY rows in selected window       : {len(frame):,}")
    print(f"  Chronological fit / holdout         : {len(fit):,} / {len(holdout):,}")
    print(f"  Existing coefficient (max observed) : {current_multiplier:.3f}x")
    print(f"  Zero-width m80 rows                  : {zero_width_rows:,} (non-zero Z is treated as an exit)")
    print(f"  Fit exits at existing coefficient   : {fit_current.mean() * 100:.2f}%")
    print(f"  Fit exits at proposed coefficient   : {fit_proposed.mean() * 100:.2f}%")
    print(f"  Holdout exits at existing coefficient: {holdout_current.mean() * 100:.2f}%")
    print(f"  Target fit exit rate                 : {target_percent:.2f}%")
    print(f"  Recommended total coefficient       : {recommended:.3f}x")
    print(f"  Holdout exits at recommendation     : {holdout_proposed.mean() * 100:.2f}%")
    if capped:
        print(
            f"  WARNING: fitted q{100-target_percent:g} coefficient ({fitted_quantile:.3f}x) "
            f"exceeded the configured safety cap ({max_multiplier:.2f}x)."
        )
    print(
        "  Holdout consecutive exits           : "
        f"{current_runs} runs >=3 / longest {current_longest} at current band; "
        f"{proposed_runs} runs >=3 / longest {proposed_longest} at recommendation"
    )
    if hourly_rows:
        hours = ", ".join(
            f"{row['hour']:02d}:00={row['outside_percent']:.1f}% (n={row['samples']})"
            for row in hourly_rows
        )
        print(f"  Holdout proposed exits by hour      : {hours}")

    return {
        "series_id": series_id,
        "current_multiplier": current_multiplier,
        "zero_width_m80_rows": zero_width_rows,
        "recommended_multiplier": recommended,
        "fit_samples": len(fit),
        "holdout_samples": len(holdout),
        "fit_exit_percent_at_current": round(float(fit_current.mean() * 100), 4),
        "fit_exit_percent_at_recommendation": round(float(fit_proposed.mean() * 100), 4),
        "holdout_exit_percent_at_current": round(float(holdout_current.mean() * 100), 4),
        "holdout_exit_percent_at_recommendation": round(float(holdout_proposed.mean() * 100), 4),
        "target_fit_exit_percent": target_percent,
        "holdout_current_runs_ge_3": current_runs,
        "holdout_current_longest_run": current_longest,
        "holdout_recommended_runs_ge_3": proposed_runs,
        "holdout_recommended_longest_run": proposed_longest,
        "holdout_hourly": hourly_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fit per-Series outer-band coefficients on past rows and report later holdout exits."
    )
    parser.add_argument("csv_path", help="CSV path or wildcard, e.g. baseline_v3_walk_forward_*.csv")
    parser.add_argument("--days", type=float, default=14.0, help="Most recent days per Series (default: 14)")
    parser.add_argument("--target", type=float, default=1.0, help="Fit-period target outside rate in percent (default: 1)")
    parser.add_argument("--fit-ratio", type=float, default=0.70, help="Earlier chronological fit fraction (default: 0.70)")
    parser.add_argument("--minimum-fit-samples", type=int, default=1000, help="Minimum READY fit samples per Series")
    parser.add_argument("--max-multiplier", type=float, default=3.0, help="Maximum total coefficient (default: 3)")
    parser.add_argument("--timezone", default="Asia/Tehran", help="Timezone used for hourly diagnostics")
    args = parser.parse_args()

    if not math.isfinite(args.days) or args.days <= 0:
        parser.error("--days must be positive.")
    if not math.isfinite(args.target) or not 0 < args.target < 50:
        parser.error("--target must be between 0 and 50 percent.")
    if not 0.5 <= args.fit_ratio < 1.0:
        parser.error("--fit-ratio must be in [0.5, 1).")
    if args.minimum_fit_samples < 100:
        parser.error("--minimum-fit-samples must be at least 100.")
    if not 1.0 <= args.max_multiplier <= 3.0:
        parser.error("--max-multiplier must be in [1, 3].")

    try:
        raw = _load_inputs(args.csv_path)
        prepared = _prepare(raw, args.days)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if prepared.empty:
        print("No READY rows with finite Z and positive m80 were found in the selected period.")
        return 2

    reports = []
    for series_id, group in prepared.groupby("series_id", sort=True):
        report = _analyse_series(
            str(series_id),
            group,
            target_percent=args.target,
            fit_ratio=args.fit_ratio,
            minimum_fit_samples=args.minimum_fit_samples,
            max_multiplier=args.max_multiplier,
            timezone_name=args.timezone,
        )
        if report is not None:
            reports.append(report)

    if not reports:
        print("No coefficient recommended: the available Series lack sufficient fit/holdout samples.")
        return 2

    overrides = {
        item["series_id"]: {
            "outer_band_multiplier": round(item["recommended_multiplier"], 4)
        }
        for item in reports
    }
    print("\nSuggested config fragment (merge with existing series_overrides; not auto-applied):")
    print(json.dumps({"series_overrides": overrides}, indent=2, ensure_ascii=False))
    print("\nReview holdout exits, time clustering and missed meaningful changes before applying any coefficient.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
