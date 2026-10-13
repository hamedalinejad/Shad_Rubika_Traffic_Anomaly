#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Shad Rubika Traffic Anomaly Detection
Main Entry Point - Professional Menu
"""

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

logger = setup_logger("main")
C.enable_windows()


def print_header():
    print()
    print(title("  SHAD + RUBIKA  |  Traffic Anomaly Detection"))
    print(dim("  " + "-" * 55))


def menu():
    print_header()
    print(f"  {info('1.')} Prepare Historical Data")
    print(f"  {info('2.')} Detect Time Issues & Gaps")
    print(f"  {info('3.')} Fix Time Anomalies (2-min grid)")
    print(f"  {info('4.')} Fill Missing Gaps")
    print(f"  {info('5.')} Validate Historical (pre-baseline)")
    print(f"  {info('6.')} Build Baseline (raw)")
    print(f"  {info('7.')} Quick Test (raw)")
    print(f"  {info('8.')} Build Baseline smooth-5 [TEST]")
    print(f"  {info('9.')} Quick Test smooth-5 [TEST]")
    print(f"  {info('10.')} Quick Test raw ±3 (last+noon) [TEST]")
    print(f"  {info('11.')} Exit")
    print(dim("  " + "-" * 55))
    return input("  Select option: ").strip()


def run_prepare_historical():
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
    preparer = HistoricalDataPreparer()
    try:
        output = preparer.run_full_pipeline()
        print()
        print(ok("  Preparation completed."))
        print(dim(f"  Output: {output.name}"))
    except Exception as e:
        logger.exception("Error during historical data preparation")
        print(err(f"  Error: {e}"))


def run_detect_time_gaps():
    print()
    print(title("  [2] Detect Time Issues & Gaps"))
    try:
        HistoricalDataPreparer().analyze_time_and_gaps()
    except Exception as e:
        logger.exception("Error during time/gap analysis")
        print(err(f"  Error: {e}"))


def run_fix_time():
    print()
    print(title("  [3] Fix Time Anomalies"))
    try:
        HistoricalDataPreparer().fix_time_anomalies()
    except Exception as e:
        logger.exception("Error during time fix")
        print(err(f"  Error: {e}"))


def run_fill_gaps():
    print()
    print(title("  [4] Fill Missing Gaps"))
    try:
        HistoricalDataPreparer().fill_gaps(method="linear")
    except Exception as e:
        logger.exception("Error during gap filling")
        print(err(f"  Error: {e}"))


def run_validate_historical():
    print()
    print(title("  [5] Validate Historical (pre-baseline)"))
    try:
        HistoricalDataPreparer().validate_for_baseline()
    except Exception as e:
        logger.exception("Error during historical validation")
        print(err(f"  Error: {e}"))


def main():
    while True:
        choice = menu()

        if choice == "1":
            run_prepare_historical()
        elif choice == "2":
            run_detect_time_gaps()
        elif choice == "3":
            run_fix_time()
        elif choice == "4":
            run_fill_gaps()
        elif choice == "5":
            run_validate_historical()
        elif choice == "6":
            try:
                BaselineBuilder().run(interactive_window=True)
            except Exception as e:
                logger.exception("Error during baseline build")
                print(err(f"  Error: {e}"))
        elif choice == "7":
            try:
                n_raw = input("  How many last points? [Enter=30]: ").strip()
                n = int(n_raw) if n_raw else 30
                n = max(1, min(n, 500))
                QuickDetector().run_quick_test(n=n)
            except Exception as e:
                logger.exception("Error during quick test")
                print(err(f"  Error: {e}"))
        elif choice == "8":
            try:
                SmoothBaselineBuilder(smooth_window=5).run()
            except Exception as e:
                logger.exception("Error during smooth-5 baseline")
                print(err(f"  Error: {e}"))
        elif choice == "9":
            try:
                n_raw = input("  How many last points? [Enter=30]: ").strip()
                n = int(n_raw) if n_raw else 30
                n = max(1, min(n, 500))
                SmoothQuickDetector(smooth_window=5).run_quick_test(n=n)
            except Exception as e:
                logger.exception("Error during smooth-5 quick test")
                print(err(f"  Error: {e}"))
        elif choice == "10":
            try:
                print(dim("  Mode: 1=last only | 2=noon only | Enter=both"))
                mode = input("  Mode [Enter=both]: ").strip() or "both"
                n_raw = input("  How many points per section? [Enter=60]: ").strip()
                n = int(n_raw) if n_raw else 60
                n = max(1, min(n, 500))
                NeighborhoodQuickDetector().run_neighborhood_test(
                    n=n, radius=3, mode=mode
                )
            except Exception as e:
                logger.exception("Error during neighborhood quick test")
                print(err(f"  Error: {e}"))
        elif choice == "11":
            print()
            print(dim("  Exiting..."))
            break
        else:
            print(err("  Invalid option."))


if __name__ == "__main__":
    main()
