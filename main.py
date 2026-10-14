#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
SHAD + RUBIKA | Traffic Anomaly Detection
Main entry — production menu
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from src.prepare_historical import HistoricalDataPreparer
from src.baseline import BaselineBuilder
from src.baseline_smooth import SmoothBaselineBuilder
from src.detect import QuickDetector, SmoothQuickDetector, NeighborhoodQuickDetector
from src.utils import setup_logger, DATA_RAW
from src.colors import C, info, ok, warn, err, title, dim
from src.config import DEFAULT_WINDOW_DAYS, SMOOTH_WINDOW_LAB

logger = setup_logger("main")
C.enable_windows()


def print_header() -> None:
    print()
    print(title("  SHAD + RUBIKA  |  Traffic Anomaly Detection"))
    print(dim("  " + "-" * 55))


def menu() -> str:
    print_header()
    print(dim("  --- Data ---"))
    print(f"  {info('1.')} Prepare Historical Data")
    print(f"  {info('2.')} Detect Time Issues & Gaps")
    print(f"  {info('3.')} Fix Time Anomalies (2-min grid)")
    print(f"  {info('4.')} Fill Missing Gaps")
    print(f"  {info('5.')} Validate Historical (pre-baseline)")
    print(dim("  --- Production baseline ---"))
    print(f"  {info('6.')} Build Baseline")
    print(f"  {info('7.')} Quick Test (point methods)")
    print(f"  {info('8.')} Quick Test (neighbors ±3)")
    print(dim("  --- Lab only (not production) ---"))
    print(f"  {info('9.')} Lab: Build smooth-{SMOOTH_WINDOW_LAB} baseline")
    print(f"  {info('10.')} Lab: Quick Test smooth-{SMOOTH_WINDOW_LAB}")
    print(dim("  ---"))
    print(f"  {info('0.')} Exit")
    print(dim("  " + "-" * 55))
    return input("  Select option: ").strip()


def run_prepare_historical() -> None:
    print()
    print(title("  [1] Prepare Historical Data"))
    print(dim("  Raw folder: data/raw/"))
    print()
    csv_files = list(DATA_RAW.glob("*.csv"))
    if not csv_files:
        print(err("  ERROR: No CSV files found in data/raw/"))
        return
    print(ok(f"  Found {len(csv_files)} CSV file(s). Starting..."))
    print()
    try:
        output = HistoricalDataPreparer().run_full_pipeline()
        print()
        print(ok("  Preparation completed."))
        print(dim(f"  Output: {output.name}"))
    except Exception as e:
        logger.exception("Error during historical data preparation")
        print(err(f"  Error: {e}"))


def run_detect_time_gaps() -> None:
    print()
    print(title("  [2] Detect Time Issues & Gaps"))
    try:
        HistoricalDataPreparer().analyze_time_and_gaps()
    except Exception as e:
        logger.exception("Error during time/gap analysis")
        print(err(f"  Error: {e}"))


def run_fix_time() -> None:
    print()
    print(title("  [3] Fix Time Anomalies"))
    try:
        HistoricalDataPreparer().fix_time_anomalies()
    except Exception as e:
        logger.exception("Error during time fix")
        print(err(f"  Error: {e}"))


def run_fill_gaps() -> None:
    print()
    print(title("  [4] Fill Missing Gaps"))
    try:
        HistoricalDataPreparer().fill_gaps(method="linear")
    except Exception as e:
        logger.exception("Error during gap filling")
        print(err(f"  Error: {e}"))


def run_validate_historical() -> None:
    print()
    print(title("  [5] Validate Historical (pre-baseline)"))
    try:
        HistoricalDataPreparer().validate_for_baseline()
    except Exception as e:
        logger.exception("Error during historical validation")
        print(err(f"  Error: {e}"))


def run_build_baseline() -> None:
    print()
    print(title("  [6] Build Baseline (production)"))
    print(dim("  Single table | weekday + slot | all stats as columns"))
    print(dim(f"  Default window: {DEFAULT_WINDOW_DAYS} days"))
    try:
        BaselineBuilder().run(interactive_window=True)
    except Exception as e:
        logger.exception("Error during baseline build")
        print(err(f"  Error: {e}"))


def run_quick_test_raw() -> None:
    print()
    print(title("  [7] Quick Test — point methods (L1/L2/L3)"))
    try:
        n_raw = input("  How many last points? [Enter=30]: ").strip()
        n = int(n_raw) if n_raw else 30
        n = max(1, min(n, 500))
        QuickDetector().run_quick_test(n=n)
    except Exception as e:
        logger.exception("Error during quick test")
        print(err(f"  Error: {e}"))


def run_quick_test_neighbors() -> None:
    print()
    print(title("  [8] Quick Test — neighbors ±3 (alert gate)"))
    try:
        print(dim("  Mode: 1=last only | 2=noon only | Enter=both"))
        mode = input("  Mode [Enter=both]: ").strip() or "both"
        n_raw = input("  How many points per section? [Enter=60]: ").strip()
        n = int(n_raw) if n_raw else 60
        n = max(1, min(n, 500))
        NeighborhoodQuickDetector().run_neighborhood_test(n=n, radius=3, mode=mode)
    except Exception as e:
        logger.exception("Error during neighborhood quick test")
        print(err(f"  Error: {e}"))


def run_lab_smooth_build() -> None:
    print()
    print(title(f"  [9] LAB — Build smooth-{SMOOTH_WINDOW_LAB} baseline"))
    print(warn("  Not used in production path."))
    try:
        SmoothBaselineBuilder(smooth_window=SMOOTH_WINDOW_LAB).run()
    except Exception as e:
        logger.exception("Error during smooth baseline")
        print(err(f"  Error: {e}"))


def run_lab_smooth_test() -> None:
    print()
    print(title(f"  [10] LAB — Quick Test smooth-{SMOOTH_WINDOW_LAB}"))
    print(warn("  Not used in production path."))
    try:
        n_raw = input("  How many last points? [Enter=30]: ").strip()
        n = int(n_raw) if n_raw else 30
        n = max(1, min(n, 500))
        SmoothQuickDetector(smooth_window=SMOOTH_WINDOW_LAB).run_quick_test(n=n)
    except Exception as e:
        logger.exception("Error during smooth quick test")
        print(err(f"  Error: {e}"))


def main() -> None:
    handlers = {
        "1": run_prepare_historical,
        "2": run_detect_time_gaps,
        "3": run_fix_time,
        "4": run_fill_gaps,
        "5": run_validate_historical,
        "6": run_build_baseline,
        "7": run_quick_test_raw,
        "8": run_quick_test_neighbors,
        "9": run_lab_smooth_build,
        "10": run_lab_smooth_test,
    }
    while True:
        choice = menu()
        if choice in ("0", "q", "Q", "exit"):
            print()
            print(dim("  Exiting..."))
            break
        handler = handlers.get(choice)
        if handler is None:
            print(err("  Invalid option."))
            continue
        handler()


if __name__ == "__main__":
    main()
