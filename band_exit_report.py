#!/usr/bin/env python3
"""Read-only empirical report for Formula V4 95% band exits.

This tool estimates a per-series *display-envelope candidate* from a saved
walk-forward CSV. It never edits model configuration or model artifacts.
The official S95/anomaly thresholds must not be changed from this report alone.
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

DAY_MS = 86_400_000
GRID_MS = 120_000
TEHRAN_OFFSET_SECONDS = 3 * 3600 + 30 * 60


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _score_ratio(row: dict[str, Any]) -> float | None:
    """Return the actual distance as a multiple of its applicable 95% side."""
    score = _number(row.get("s95"))
    if score is not None:
        return abs(score)

    error = _number(row.get("forecast_error"))
    lower_q = _number(row.get("calibration_q025"))
    upper_q = _number(row.get("calibration_q975"))
    if error is not None and lower_q is not None and upper_q is not None:
        side_width = upper_q if error >= 0 else abs(lower_q)
        return abs(error / side_width) if side_width > 1e-12 else None

    actual = _number(row.get("value_raw"))
    if actual is None:
        actual = _number(row.get("value"))
    expected = _number(row.get("expected"))
    lower = _number(row.get("lower_95"))
    upper = _number(row.get("upper_95"))
    if None in (actual, expected, lower, upper) or min(actual, expected, lower, upper) < 0:
        return None
    error_log = math.log1p(actual) - math.log1p(expected)
    side_width = (
        math.log1p(upper) - math.log1p(expected)
        if error_log >= 0
        else math.log1p(expected) - math.log1p(lower)
    )
    return abs(error_log / side_width) if side_width > 1e-12 else None


def _nearest_rank(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(quantile * len(ordered))))
    return ordered[rank - 1]


def _streak_stats(points: list[dict[str, Any]], threshold: float) -> tuple[int, int, int]:
    runs_ge_3 = 0
    longest = 0
    current = 0
    previous_ts: int | None = None
    for point in points:
        contiguous = previous_ts is None or point["timestamp_ms"] - previous_ts <= GRID_MS * 1.5
        outside = point["score_ratio"] > threshold
        if not contiguous or not outside:
            if current >= 3:
                runs_ge_3 += 1
            longest = max(longest, current)
            current = 0
        if outside:
            current += 1
        else:
            current = 0
        previous_ts = point["timestamp_ms"]
    if current >= 3:
        runs_ge_3 += 1
    longest = max(longest, current)
    return runs_ge_3, longest, longest * 2


def band_episodes(points: list[dict[str, Any]], threshold: float = 1.0) -> list[dict[str, Any]]:
    """Observed excursions; missing slots never imply recovery."""
    episodes = []
    active = None
    previous = None
    for point in sorted(points, key=lambda p: p["timestamp_ms"]):
        ts = point["timestamp_ms"]
        if previous is not None and ts == previous:
            raise ValueError("Duplicate timestamp in band episode input")
        direction = ("above" if point["actual"] >= point["expected"] else "below") if point["score_ratio"] > threshold else None
        contiguous = previous is not None and ts - previous == GRID_MS
        if active is not None and (not contiguous or direction != active["direction"]):
            active["end_reason"] = "gap" if not contiguous else ("returned_inside" if direction is None else "direction_changed")
            active["return_timestamp_ms"] = ts if active["end_reason"] == "returned_inside" else None
            episodes.append(active)
            active = None
        if direction is not None:
            if active is None:
                active = {"start_timestamp_ms": ts, "direction": direction, "points": 0, "peak_score": 0.0, "end_reason": "open", "return_timestamp_ms": None}
            active["last_outside_timestamp_ms"] = ts
            active["points"] += 1
            active["peak_score"] = max(active["peak_score"], point["score_ratio"])
            active["observed_span_ms"] = ts - active["start_timestamp_ms"]
        previous = ts
    if active is not None:
        episodes.append(active)
    return episodes


def analyse_points(
    points: list[dict[str, Any]],
    target_pct: float,
    *,
    candidate_factor: float | None = None,
) -> dict[str, Any]:
    """Analyse already-normalized points; exported for a focused regression test."""
    if not points:
        raise ValueError("No eligible READY rows with a valid 95% band score were found.")
    if not 0 < target_pct < 50:
        raise ValueError("Target exit percentage must be greater than 0 and below 50.")

    ordered = sorted(points, key=lambda item: item["timestamp_ms"])
    ratios = [point["score_ratio"] for point in ordered]
    current_exits = sum(ratio > 1.0 for ratio in ratios)
    if candidate_factor is None:
        candidate_factor = max(1.0, _nearest_rank(ratios, 1.0 - target_pct / 100.0))
    elif not math.isfinite(candidate_factor) or candidate_factor < 1.0:
        raise ValueError("Candidate display-envelope multiplier must be finite and at least one.")
    candidate_exits = sum(ratio > candidate_factor for ratio in ratios)

    large_deviations = [
        point for point in ordered
        if point["expected"] > 0
        and abs(point["actual"] - point["expected"]) / point["expected"] >= 0.20
    ]
    large_inside = sum(point["score_ratio"] <= candidate_factor for point in large_deviations)

    current_runs, current_longest, current_minutes = _streak_stats(ordered, 1.0)
    candidate_runs, candidate_longest, candidate_minutes = _streak_stats(ordered, candidate_factor)

    by_hour: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for point in ordered:
        local_hour = (
            point["timestamp_ms"] // 1000 + TEHRAN_OFFSET_SECONDS
        ) // 3600 % 24
        by_hour[int(local_hour)].append(point)

    hourly = []
    for hour in sorted(by_hour):
        rows = by_hour[hour]
        count = len(rows)
        exits = sum(row["score_ratio"] > 1.0 for row in rows)
        candidate = sum(row["score_ratio"] > candidate_factor for row in rows)
        hourly.append({
            "hour": hour,
            "count": count,
            "current_exit_pct": 100.0 * exits / count,
            "candidate_exit_pct": 100.0 * candidate / count,
        })

    return {
        "sample_count": len(ordered),
        "current_exits": current_exits,
        "current_exit_pct": 100.0 * current_exits / len(ordered),
        "candidate_factor": candidate_factor,
        "candidate_exits": candidate_exits,
        "candidate_exit_pct": 100.0 * candidate_exits / len(ordered),
        "large_deviation_count": len(large_deviations),
        "large_deviation_covered": large_inside,
        "large_deviation_covered_pct": (
            100.0 * large_inside / len(large_deviations) if large_deviations else None
        ),
        "current_runs_ge_3": current_runs,
        "current_longest_run": current_longest,
        "current_longest_minutes": current_minutes,
        "candidate_runs_ge_3": candidate_runs,
        "candidate_longest_run": candidate_longest,
        "candidate_longest_minutes": candidate_minutes,
        "hourly": hourly,
        "episodes": band_episodes(ordered),
    }


def load_points(path: Path, days: int, series_id_override: str | None = None) -> tuple[dict[str, list[dict[str, Any]]], int, int]:
    if days < 1:
        raise ValueError("--days must be at least 1.")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped_status = 0
    skipped_invalid = 0
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        required = {"timestamp_ms", "expected"}
        missing = sorted(required - columns)
        if missing:
            raise ValueError("CSV is missing required columns: " + ", ".join(missing))
        if not ({"value_raw", "value"} & columns):
            raise ValueError("CSV must contain value_raw or value.")
        if "s95" not in columns and not (
            {"forecast_error", "calibration_q025", "calibration_q975"} <= columns
            or {"lower_95", "upper_95"} <= columns
        ):
            raise ValueError("CSV must contain s95, calibrated quantiles, or lower_95/upper_95.")

        for raw in reader:
            status = str(raw.get("status") or "").strip().upper()
            if status and status != "READY":
                skipped_status += 1
                continue
            timestamp = _number(raw.get("timestamp_ms"))
            actual = _number(raw.get("value_raw"))
            if actual is None:
                actual = _number(raw.get("value"))
            expected = _number(raw.get("expected"))
            ratio = _score_ratio(raw)
            if (
                timestamp is None or timestamp <= 0 or timestamp != math.floor(timestamp)
                or actual is None or expected is None or actual < 0 or expected < 0
                or ratio is None or ratio < 0
            ):
                skipped_invalid += 1
                continue
            series_id = (
                str(series_id_override or raw.get("series_id") or path.stem).strip()
                or path.stem
            )
            grouped[series_id].append({
                "timestamp_ms": int(timestamp),
                "actual": actual,
                "expected": expected,
                "score_ratio": ratio,
            })

    for series_id, rows in list(grouped.items()):
        latest = max(row["timestamp_ms"] for row in rows)
        cutoff = latest - days * DAY_MS
        grouped[series_id] = sorted(
            (row for row in rows if row["timestamp_ms"] >= cutoff),
            key=lambda item: item["timestamp_ms"],
        )
    return grouped, skipped_status, skipped_invalid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only empirical 95% band-exit report; does not edit model settings."
    )
    parser.add_argument("csv_path", type=Path, help="Formula V4 walk-forward CSV artifact")
    parser.add_argument("--days", type=int, default=14, help="Trailing days relative to the newest CSV timestamp (default: 14)")
    parser.add_argument("--target", type=float, default=1.0, help="Candidate outer-envelope exit target in percent (default: 1)")
    parser.add_argument("--holdout-days", type=int, default=3, help="Most recent days reserved for out-of-sample validation (default: 3)")
    parser.add_argument("--episodes-json", type=Path, default=None, help="Export observed holdout excursions as JSON")
    parser.add_argument("--series-id", default=None, help="Override series_id when the CSV does not contain it")
    parser.add_argument("--min-samples", type=int, default=None, help="Minimum READY rows for a tail-factor estimate (default: max(200, 1000/target%%))")
    args = parser.parse_args(argv)

    try:
        if not 0 < args.target < 50:
            raise ValueError("--target must be greater than 0 and below 50.")
        if args.holdout_days < 1 or args.holdout_days >= args.days:
            raise ValueError("--holdout-days must be at least 1 and smaller than --days.")
        if args.min_samples is not None and args.min_samples < 1:
            raise ValueError("--min-samples must be positive.")
        grouped, skipped_status, skipped_invalid = load_points(
            args.csv_path, args.days, args.series_id
        )
        print(f"File: {args.csv_path}")
        print(f"Window: trailing {args.days} days from newest eligible timestamp")
        print(f"Skipped non-READY rows: {skipped_status:,}; invalid rows: {skipped_invalid:,}")
        if not grouped:
            raise ValueError("No eligible READY rows were found in the CSV.")

        minimum = args.min_samples or max(200, math.ceil(1000.0 / args.target))
        calibration_days = args.days - args.holdout_days
        print(f"Calibration: oldest {calibration_days} days; holdout: newest {args.holdout_days} days")
        episode_export = {}
        for series_id, points in sorted(grouped.items()):
            print()
            print(f"[{series_id}]")
            latest_timestamp = max(point["timestamp_ms"] for point in points)
            holdout_cutoff = latest_timestamp - args.holdout_days * DAY_MS
            calibration_points = [point for point in points if point["timestamp_ms"] < holdout_cutoff]
            holdout_points = [point for point in points if point["timestamp_ms"] >= holdout_cutoff]
            if not calibration_points or not holdout_points:
                print("  REPORT: not enough rows to create separate calibration and holdout windows.")
                continue
            calibration = analyse_points(calibration_points, args.target)
            factor_is_valid = calibration["sample_count"] >= minimum
            applied_factor = calibration["candidate_factor"] if factor_is_valid else 1.0
            holdout = analyse_points(
                holdout_points, args.target, candidate_factor=applied_factor
            )
            print(f"  Calibration READY samples: {calibration['sample_count']:,} (minimum: {minimum:,})")
            print(f"  Calibration current 95% exits: {calibration['current_exit_pct']:.2f}%")
            if factor_is_valid:
                print(f"  Candidate display-envelope multiplier: x{applied_factor:.4f} (fit target: {args.target:.2f}%)")
                print(f"  Calibration exits after candidate: {calibration['candidate_exit_pct']:.2f}%")
            else:
                print("  Candidate multiplier: NOT ESTIMATED (insufficient calibration tail sample)")
            episode_export[series_id] = holdout["episodes"]
            print(f"  Holdout READY samples: {holdout['sample_count']:,}")
            print(f"  Holdout current 95% exits: {holdout['current_exits']:,} / {holdout['sample_count']:,} ({holdout['current_exit_pct']:.2f}%)")
            print(f"  Holdout current runs >=3 points: {holdout['current_runs_ge_3']:,}; longest: {holdout['current_longest_run']} points ({holdout['current_longest_minutes']} min)")
            if factor_is_valid:
                print(f"  Holdout exits with calibrated display envelope: {holdout['candidate_exits']:,} / {holdout['sample_count']:,} ({holdout['candidate_exit_pct']:.2f}%)")
                print(f"  Holdout runs >=3 after display expansion: {holdout['candidate_runs_ge_3']:,}; longest: {holdout['candidate_longest_run']} points ({holdout['candidate_longest_minutes']} min)")
                covered_pct = holdout["large_deviation_covered_pct"]
                print(f"  Holdout actual-vs-Expected deviations >=20%: {holdout['large_deviation_count']:,}; covered by candidate envelope: {holdout['large_deviation_covered']:,} ({covered_pct if covered_pct is not None else 0.0:.2f}%)")
            print("  Tehran-hour exit breakdown (current -> calibrated candidate):")
            for hour in holdout["hourly"]:
                print(
                    f"    {hour['hour']:02d}:00  n={hour['count']:>5,}  "
                    f"{hour['current_exit_pct']:>6.2f}% -> {hour['candidate_exit_pct']:>6.2f}%"
                )
        print()
        if args.episodes_json is not None:
            import json
            args.episodes_json.write_text(json.dumps(episode_export, indent=2), encoding="utf-8")
        print("IMPORTANT: the multiplier is calibrated on earlier data and evaluated on a separate holdout. It is a display-envelope candidate only; S95, alert thresholds, model config and CSV files are not changed.")
        print("Note: adjacent two-minute points are autocorrelated; inspect the reported exit streaks and holdout results, not only the marginal exit percentage.")
        return 0
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
