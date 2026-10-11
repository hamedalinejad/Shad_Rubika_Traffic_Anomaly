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

logger = setup_logger("main")


def print_header():
    print("\n" + "=" * 65)
    print("  SHAD + RUBIKA  |  Traffic Anomaly Detection System")
    print("=" * 65)


def menu():
    print_header()
    print("  1. Prepare Historical Data")
    print("  2. Fix / Fill Missing Gaps in Historical Data")
    print("  3. Build Baseline")
    print("  4. Run Detection on New Data")
    print("  5. Exit")
    print("=" * 65)
    return input("Select an option: ").strip()


def run_prepare_historical():
    print("\n--- Historical Data Preparation ---")
    print(f"Raw files folder: data/raw/\n")

    csv_files = list(DATA_RAW.glob("*.csv"))
    if not csv_files:
        print("ERROR: No CSV files found in data/raw/")
        print("Please copy your historical CSV files into data/raw/ and try again.")
        return

    print(f"Found {len(csv_files)} CSV file(s). Starting pipeline...\n")

    preparer = HistoricalDataPreparer()
    try:
        output = preparer.run_full_pipeline()
        print("\nHistorical data preparation completed successfully.")
        print(f"Output: {output.name}")
    except Exception as e:
        logger.exception("Error during historical data preparation")
        print(f"\nError: {e}")


def run_fill_gaps():
    print("\n--- Fix / Fill Missing Gaps ---")
    print("Method: Linear interpolation (recommended for traffic data)\n")

    preparer = HistoricalDataPreparer()
    try:
        preparer.fill_gaps(method="linear")
    except Exception as e:
        logger.exception("Error during gap filling")
        print(f"\nError: {e}")


def main():
    while True:
        choice = menu()

        if choice == "1":
            run_prepare_historical()
        elif choice == "2":
            run_fill_gaps()
        elif choice == "3":
            print("\n[Build Baseline - will be implemented in next phase]")
        elif choice == "4":
            print("\n[Run Detection - will be implemented in next phase]")
        elif choice == "5":
            print("\nExiting...")
            break
        else:
            print("Invalid option. Please try again.")


if __name__ == "__main__":
    main()
