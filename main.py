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
from src.detect import QuickDetector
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
    print(f"  {info('6.')} Build Baseline")
    print(f"  {info('7.')} Run Detection on New Data")
    print(f"  {info('8.')} Exit")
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
        print(dim("  Copy CSV files into data/raw/ and try again."))
        return

    print(ok(f"  Found {len(csv_files)} CSV file(s). Starting..."))
    print()

    preparer = HistoricalDataPreparer()
    try:
        output = preparer.run_full_pipeline()
        print()
        print(ok("  Preparation completed."))
        print(dim(f"  Output: {output.name}"))
        print(dim("  Report: data/reports/historical_quality_report.json"))
        print(dim("  Next: option 2"))
    except Exception as e:
        logger.exception("Error during historical data preparation")
        print(err(f"  Error: {e}"))


def run_detect_time_gaps():
    print()
    print(title("  [2] Detect Time Issues & Gaps"))
    preparer = HistoricalDataPreparer()
    try:
        preparer.analyze_time_and_gaps()
    except Exception as e:
        logger.exception("Error during time/gap analysis")
        print(err(f"  Error: {e}"))


def run_fix_time():
    print()
    print(title("  [3] Fix Time Anomalies"))
    print(dim("  Snap timestamps to dominant exact 2-minute grid"))
    preparer = HistoricalDataPreparer()
    try:
        preparer.fix_time_anomalies()
    except Exception as e:
        logger.exception("Error during time fix")
        print(err(f"  Error: {e}"))


def run_fill_gaps():
    print()
    print(title("  [4] Fill Missing Gaps"))
    print(dim("  Method: linear interpolation on 2-minute grid"))
    preparer = HistoricalDataPreparer()
    try:
        preparer.fill_gaps(method="linear")
    except Exception as e:
        logger.exception("Error during gap filling")
        print(err(f"  Error: {e}"))


def run_validate_historical():
    print()
    print(title("  [5] Validate Historical (pre-baseline)"))
    preparer = HistoricalDataPreparer()
    try:
        preparer.validate_for_baseline()
    except Exception as e:
        logger.exception("Error during historical validation")
        print(err(f"  Error: {e}"))


def run_build_baseline():
    builder = BaselineBuilder()
    try:
        builder.run(interactive_window=True)
    except Exception as e:
        logger.exception("Error during baseline build")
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
            run_build_baseline()
        elif choice == "7":
            try:
                n_raw = input("  How many last points to test? [Enter=20]: ").strip()
                n = int(n_raw) if n_raw else 20
                n = max(1, min(n, 200))
                QuickDetector().run_quick_test(n=n)
            except Exception as e:
                logger.exception("Error during quick detection")
                print(err(f"  Error: {e}"))
        elif choice == "8":
            print()
            print(dim("  Exiting..."))
            break
        else:
            print(err("  Invalid option."))


if __name__ == "__main__":
    main()
