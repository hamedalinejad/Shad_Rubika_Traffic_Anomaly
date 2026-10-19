#!/usr/bin/env python3
"""
Standalone historical traffic check: Monday minimum/maximum between 18:30 and 19:00.

No imports from this repository's application code. CSV input uses only Python's
standard library. Parquet input is supported when pandas + a parquet engine are
installed.

Examples (run from repository root):
    python tests/check_historical_1830_1900.py
    python tests/check_historical_1830_1900.py --input data/raw/traffic.csv
    python tests/check_historical_1830_1900.py --input data/historical/history.parquet
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IRAN_TZ = ZoneInfo("Asia/Tehran")
START_TIME = time(18, 30)
END_TIME = time(19, 0)  # exclusive: 18:30:00 <= local time < 19:00:00
DEFAULT_SEARCH_DIRS = (Path("data/historical"), Path("data/raw"))


def parse_number(value: object) -> float | None:
    """Convert a CSV/dataframe value to a finite float; reject blanks/NaN/inf."""
    if value is None:
        return None
    try:
        number = float(str(value).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_timestamp(value: object) -> datetime | None:
    """Accept epoch milliseconds, epoch seconds, or an ISO datetime string."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    number = parse_number(text)
    if number is not None:
        try:
            if abs(number) >= 100_000_000_000:
                dt = datetime.fromtimestamp(number / 1000.0, tz=timezone.utc)
            else:
                dt = datetime.fromtimestamp(number, tz=timezone.utc)
            return dt.astimezone(IRAN_TZ)
        except (OverflowError, OSError, ValueError):
            return None

    try:
        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IRAN_TZ)
        return dt.astimezone(IRAN_TZ)
    except ValueError:
        return None


def find_input_file(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Input file does not exist: {path}")
        return path

    candidates: list[Path] = []
    for directory in DEFAULT_SEARCH_DIRS:
        if directory.is_dir():
            for pattern in ("*.csv", "*.parquet", "*.pq"):
                candidates.extend(directory.rglob(pattern))

    if not candidates:
        raise FileNotFoundError(
            "No CSV/Parquet file found under data/historical or data/raw. "
            "Pass the file explicitly with --input PATH."
        )
    return max(candidates, key=lambda p: p.stat().st_mtime)


def load_csv(path: Path) -> list[tuple[datetime, float]]:
    rows: list[tuple[datetime, float]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        first_row = True
        timestamp_index = 0
        value_index = 1

        for row in reader:
            if not row or len(row) < 2:
                continue

            if first_row:
                first_row = False
                normalized = [cell.strip().lower() for cell in row]
                ts_names = ("timestamp_ms", "timestamp", "datetime", "datetime_iran", "time")
                val_names = ("value", "traffic", "bytes", "traffic_value")
                ts_match = next((i for i, name in enumerate(normalized) if name in ts_names), None)
                val_match = next((i for i, name in enumerate(normalized) if name in val_names), None)
                if ts_match is not None and val_match is not None:
                    timestamp_index, value_index = ts_match, val_match
                    continue
                if parse_timestamp(row[0]) is None or parse_number(row[1]) is None:
                    continue

            if max(timestamp_index, value_index) >= len(row):
                continue
            dt = parse_timestamp(row[timestamp_index])
            value = parse_number(row[value_index])
            if dt is not None and value is not None:
                rows.append((dt, value))
    return rows


def load_parquet(path: Path) -> list[tuple[datetime, float]]:
    try:
        import pandas as pd
    except ImportError as exc:
        raise RuntimeError(
            "Parquet input needs pandas and a parquet engine. Install pandas + pyarrow, "
            "or export the history as CSV."
        ) from exc

    frame = pd.read_parquet(path)
    columns = {str(column).strip().lower(): column for column in frame.columns}
    ts_column = next(
        (columns[name] for name in ("timestamp_ms", "timestamp", "datetime", "datetime_iran", "time")
         if name in columns),
        None,
    )
    value_column = next(
        (columns[name] for name in ("value", "traffic", "bytes", "traffic_value")
         if name in columns),
        None,
    )
    if ts_column is None or value_column is None:
        if len(frame.columns) < 2:
            raise ValueError("Parquet must contain timestamp and value columns.")
        ts_column, value_column = frame.columns[0], frame.columns[1]

    rows: list[tuple[datetime, float]] = []
    for raw_ts, raw_value in zip(frame[ts_column], frame[value_column]):
        dt = parse_timestamp(raw_ts)
        value = parse_number(raw_value)
        if dt is not None and value is not None:
            rows.append((dt, value))
    return rows


def format_value(value: float) -> str:
    return f"{value:,.6f}".rstrip("0").rstrip(".")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find minimum and maximum traffic on Mondays from 18:30 to 19:00 Iran time."
    )
    parser.add_argument(
        "--input", "-i",
        help="CSV/Parquet history file. If omitted, newest file under data/historical or data/raw is used.",
    )
    args = parser.parse_args()

    try:
        path = find_input_file(args.input)
        if path.suffix.lower() == ".csv":
            rows = load_csv(path)
        elif path.suffix.lower() in (".parquet", ".pq"):
            rows = load_parquet(path)
        else:
            raise ValueError(f"Unsupported file type: {path.suffix}. Use CSV or Parquet.")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if not rows:
        print(f"ERROR: No valid timestamp/value rows could be read from: {path}", file=sys.stderr)
        print("Expected columns: timestamp_ms,value (or timestamp/datetime and value/traffic).", file=sys.stderr)
        return 2

    selected = [
        (dt, value) for dt, value in rows
        if dt.weekday() == 0  # Monday, using the Iran-local timestamp
        and START_TIME <= dt.time().replace(tzinfo=None) < END_TIME
    ]

    print("=" * 72)
    print("HISTORICAL TRAFFIC CHECK — MONDAYS, 18:30 to 19:00 (Asia/Tehran)")
    print("=" * 72)
    print(f"Input file             : {path.resolve()}")
    print(f"Valid historical rows  : {len(rows):,}")
    print(f"Rows in time window    : {len(selected):,}")
    print("Day                    : Monday only")
    print("Window                 : 18:30:00 <= local time < 19:00:00")
    print("Values                 : raw values; no scaling or unit conversion")
    print("-" * 72)

    if not selected:
        print("No historical points fall inside this time window.")
        return 1

    minimum = min(selected, key=lambda item: item[1])
    maximum = max(selected, key=lambda item: item[1])
    first_dt = min(dt for dt, _ in rows)
    last_dt = max(dt for dt, _ in rows)

    print(f"History coverage       : {first_dt:%Y-%m-%d %H:%M:%S %Z}  ->  {last_dt:%Y-%m-%d %H:%M:%S %Z}")
    print()
    print("ALL-TIME MINIMUM")
    print(f"  Value                : {format_value(minimum[1])}")
    print(f"  Timestamp (Iran)     : {minimum[0]:%Y-%m-%d %H:%M:%S %Z}")
    print()
    print("ALL-TIME MAXIMUM")
    print(f"  Value                : {format_value(maximum[1])}")
    print(f"  Timestamp (Iran)     : {maximum[0]:%Y-%m-%d %H:%M:%S %Z}")
    print()
    print(f"Distinct Mondays covered: {len({dt.date() for dt, _ in selected}):,}")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
