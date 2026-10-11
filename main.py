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
    print("  2. Build Baseline")
    print("  3. Run Detection on New Data")
    print("  4. Exit")
    print("=" * 65)
    return input("Select an option: ").strip()


def run_prepare_historical():
    print("\n--- Historical Data Preparation ---")
    print(f"Raw files will be read from:\n{DATA_RAW}\n")

    # Check if any CSV exists
    csv_files = list(DATA_RAW.glob("*.csv"))
    if not csv_files:
        print("ERROR: No CSV files found in data/raw/")
        print("Please copy your historical CSV files into the following folder:")
        print(f"→ {DATA_RAW}")
        print("\nThen run this option again.")
        return

    print(f"Found {len(csv_files)} CSV file(s). Starting pipeline...\n")

    preparer = HistoricalDataPreparer()
    try:
        output = preparer.run_full_pipeline()
        print("\nHistorical data preparation completed successfully.")
        print(f"Output file: {output}")
    except Exception as e:
        logger.exception("Error during historical data preparation")
        print(f"\nError: {e}")


def main():
    while True:
        choice = menu()

        if choice == "1":
            run_prepare_historical()
        elif choice == "2":
            print("\n[This section will be implemented in the next phase]")
        elif choice == "3":
            print("\n[This section will be implemented in the next phase]")
        elif choice == "4":
            print("\nExiting...")
            break
        else:
            print("Invalid option. Please try again.")


if __name__ == "__main__":
    main()