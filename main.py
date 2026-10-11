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
from src.utils import setup_logger, DATA_RAW
from src.colors import C, info, ok, warn, err, title, dim

logger = setup_logger("main")

# Enable ANSI colors on Windows
C.enable_windows()


def print_header():
    print()
    print(title("  SHAD + RUBIKA  |  Traffic Anomaly Detection"))
    print(dim("  " + "-" * 55))


def menu():
    print_header()
    print(f"  {info('1.')} Prepare Historical Data")
    print(f"  {info('2.')} Fix / Fill Missing Gaps")
    print(f"  {info('3.')} Build Baseline")
    print(f"  {info('4.')} Run Detection on New Data")
    print(f"  {info('5.')} Exit")
    print(dim("  " + "-" * 55))
    return input("  Select option: ").strip()


def run_prepare_historical():
    print()
    print(title("  [1] Historical Data Preparation"))
    print(dim(f"  Raw folder: data/raw/"))
    print()

    csv_files = list(DATA_RAW.glob("*.csv"))
    if not csv_files:
        print(err("  ERROR: No CSV files found in data/raw/"))
        print(dim("  Copy your historical CSV files into data/raw/ and try again."))
        return

    print(ok(f"  Found {len(csv_files)} CSV file(s). Starting..."))
    print()

    preparer = HistoricalDataPreparer()
    try:
        output = preparer.run_full_pipeline()
        print()
        print(ok("  Preparation completed successfully."))
        print(dim(f"  Output: {output.name}"))
    except Exception as e:
        logger.exception("Error during historical data preparation")
        print(err(f"  Error: {e}"))


def run_fill_gaps():
    print()
    print(title("  [2] Fix / Fill Missing Gaps"))
    print(dim("  Method: Linear interpolation (recommended)"))
    print()

    preparer = HistoricalDataPreparer()
    try:
        preparer.fill_gaps(method="linear")
    except Exception as e:
        logger.exception("Error during gap filling")
        print(err(f"  Error: {e}"))


def main():
    while True:
        choice = menu()

        if choice == "1":
            run_prepare_historical()
        elif choice == "2":
            run_fill_gaps()
        elif choice == "3":
            print()
            print(warn("  [Build Baseline] - Next phase (not implemented yet)"))
        elif choice == "4":
            print()
            print(warn("  [Run Detection] - Future phase (not implemented yet)"))
        elif choice == "5":
            print()
            print(dim("  Exiting..."))
            break
        else:
            print(err("  Invalid option."))


if __name__ == "__main__":
    main()
