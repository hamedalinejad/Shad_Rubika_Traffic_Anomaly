#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
SHAD + RUBIKA | BASELINE CREATOR
Main entry — manual and semi-automatic baseline workflows
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from src.prepare_historical import HistoricalDataPreparer
from src.baseline import BaselineBuilder, build_baseline_pipeline
from src.baseline_smooth import SmoothBaselineBuilder
from src.detect import QuickDetector, SmoothQuickDetector, NeighborhoodQuickDetector
from src.utils import setup_logger, DATA_RAW
from src.panel_context import prompt_panel_context
from src.config import DEFAULT_WINDOW_DAYS
from src import cli_ui as ui
from src.colors import C
from src.baseline_creator import run_automatic_baseline_creator

logger = setup_logger("main")
C.enable_windows()


def menu() -> str:
    ui.header("SHAD + RUBIKA  |  BASELINE CREATOR")
    ui.dim(f"UI: {'rich' if ui.has_rich() else 'plain'}")
    ui.section("Baseline Creator")
    ui.item("11", "Automatic Baseline Creator (all active panels · 120 days)")
    ui.section("Manual workflow")
    ui.section("Data")
    ui.item("1", "Prepare Historical Data")
    ui.item("2", "Detect Time Issues & Gaps")
    ui.item("3", "Fix Time Anomalies (2-min grid)")
    ui.item("4", "Fill Missing Gaps")
    ui.item("5", "Validate Historical (pre-baseline)")
    ui.section("Production baseline")
    ui.item("6", "Build Baseline")
    ui.item("7", "Quick Test (point methods)")
    ui.item("8", "Quick Test (neighbors +/-3)")
    ui.section("Lab only")
    ui.item("9", "Lab: Build smooth-5 baseline")
    ui.item("10", "Lab: Quick Test smooth-5")
    ui.section("System")
    ui.item("0", "Exit")
    ui.menu_footer()
    return input("  Select option: ").strip()


def run_prepare_historical() -> None:
    ui.header("[1] Prepare Historical Data")
    panel = prompt_panel_context(require_raw=True)
    if panel is None:
        return
    ui.dim(f"Panel     : {panel.panel_key}")
    ui.dim(f"Series ID : {panel.series_id}")
    ui.dim(f"Raw folder: {panel.raw_dir}")
    csv_files = list(panel.raw_dir.glob("*.csv"))
    if not csv_files:
        ui.err(f"No CSV files found in {panel.raw_dir}")
        return
    ui.ok(f"Found {len(csv_files)} CSV file(s). Starting...")
    try:
        output = HistoricalDataPreparer(panel=panel).run_full_pipeline()
        ui.ok("Preparation completed.")
        ui.dim(f"Output: {output.name}")
    except Exception as e:
        logger.exception("Error during historical data preparation")
        ui.err(str(e))


def run_detect_time_gaps() -> None:
    ui.header("[2] Detect Time Issues & Gaps")
    panel = prompt_panel_context(require_raw=False)
    if panel is None:
        return
    ui.dim(f"Panel: {panel.panel_key}")
    try:
        HistoricalDataPreparer(panel=panel).analyze_time_and_gaps()
    except Exception as e:
        logger.exception("Error during time/gap analysis")
        ui.err(str(e))


def run_fix_time() -> None:
    ui.header("[3] Fix Time Anomalies")
    panel = prompt_panel_context(require_raw=False)
    if panel is None:
        return
    ui.dim(f"Panel: {panel.panel_key}")
    try:
        HistoricalDataPreparer(panel=panel).fix_time_anomalies()
    except Exception as e:
        logger.exception("Error during time anomaly fix")
        ui.err(str(e))


def run_fill_gaps() -> None:
    ui.header("[4] Fill Missing Gaps")
    panel = prompt_panel_context(require_raw=False)
    if panel is None:
        return
    ui.dim(f"Panel: {panel.panel_key}")
    try:
        HistoricalDataPreparer(panel=panel).fill_gaps(method="linear")
    except Exception as e:
        logger.exception("Error during gap fill")
        ui.err(str(e))


def run_validate_historical() -> None:
    ui.header("[5] Validate Historical (pre-baseline)")
    panel = prompt_panel_context(require_raw=False)
    if panel is None:
        return
    ui.dim(f"Panel: {panel.panel_key}")
    try:
        HistoricalDataPreparer(panel=panel).validate_for_baseline()
    except Exception as e:
        logger.exception("Error during historical validation")
        ui.err(str(e))


def run_build_baseline() -> None:
    ui.header("[6] Build Baseline (production)")
    panel = prompt_panel_context(require_raw=False)
    if panel is None:
        return
    ui.dim(f"Panel     : {panel.panel_key}")
    ui.dim(f"Series ID : {panel.series_id}")
    ui.dim(f"History   : {panel.historical_dir}")
    ui.dim(f"Baseline  : {panel.baseline_dir}")
    ui.dim("Single table | weekday + slot | all stats as columns")
    ui.dim(f"Default window: {DEFAULT_WINDOW_DAYS} days")
    try:
        from src.config import DEFAULT_WINDOW_DAYS
        build_baseline_pipeline(
            panel=panel,
            window_days=DEFAULT_WINDOW_DAYS,
            interactive_window=True,
            mode="manual",
        )
    except Exception as e:
        logger.exception("Error during baseline build")
        ui.err(str(e))



def run_automatic_baseline() -> None:
    ui.header("[11] Automatic Baseline Creator")
    ui.warn(
        "Downloads all active Core-mapped panels from 2026-01-01 to the latest "
        "available Grafana data, then builds each baseline from its last 120 days."
    )
    answer = input("  Start the full automatic workflow? [y/N]: ").strip().lower()
    if answer not in {"y", "yes"}:
        ui.dim("Cancelled — no data was downloaded or changed.")
        return
    try:
        result = run_automatic_baseline_creator()
        if result.get("status") == "COMPLETED":
            ui.ok("Automatic Baseline Creator completed for all active panels.")
        else:
            ui.warn(
                f"Automatic Baseline Creator finished with status={result.get('status')}; "
                f"completed={result.get('completed_panels')}/{result.get('expected_panels')}."
            )
        ui.dim("Run report: data/reports/baseline_creator/latest.json")
    except Exception as exc:
        logger.exception("Automatic Baseline Creator failed")
        ui.err(str(exc))



def run_quick_test_raw() -> None:
    ui.header("[7] Quick Test — point methods (L1/L2/L3)")
    try:
        n_raw = input("  How many last points? [Enter=30]: ").strip()
        n = int(n_raw) if n_raw else 30
        n = max(1, min(n, 500))
        QuickDetector().run_quick_test(n=n)
    except Exception as e:
        logger.exception("Error during quick test")
        ui.err(str(e))


def run_quick_test_neighbors() -> None:
    ui.header("[8] Quick Test — neighbors +/-3 (alert gate)")
    try:
        ui.dim("Mode: 1=last only | 2=noon only | Enter=both")
        mode = input("  Mode [Enter=both]: ").strip() or "both"
        n_raw = input("  How many points per section? [Enter=60]: ").strip()
        n = int(n_raw) if n_raw else 60
        n = max(1, min(n, 500))
        NeighborhoodQuickDetector().run_neighborhood_test(n=n, radius=3, mode=mode)
    except Exception as e:
        logger.exception("Error during neighborhood quick test")
        ui.err(str(e))


def run_lab_smooth_build() -> None:
    ui.header("[9] LAB — Build smooth-5 baseline")
    ui.warn("Lab only — not production path")
    panel = prompt_panel_context(require_raw=False)
    if panel is None:
        return
    ui.dim(f"Panel: {panel.panel_key}")
    try:
        SmoothBaselineBuilder(window=5, panel=panel).run(interactive_window=True)
    except TypeError:
        # Older constructor without panel kw
        try:
            SmoothBaselineBuilder(window=5).run(interactive_window=True)
        except Exception as e:
            logger.exception("Error during smooth baseline build")
            ui.err(str(e))
    except Exception as e:
        logger.exception("Error during smooth baseline build")
        ui.err(str(e))


def run_lab_smooth_test() -> None:
    ui.header("[10] LAB — Quick Test smooth-5")
    try:
        n_raw = input("  How many last points? [Enter=30]: ").strip()
        n = int(n_raw) if n_raw else 30
        n = max(1, min(n, 500))
        SmoothQuickDetector(window=5).run_quick_test(n=n)
    except Exception as e:
        logger.exception("Error during smooth quick test")
        ui.err(str(e))


def main() -> None:
    actions = {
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
        "11": run_automatic_baseline,
    }
    while True:
        choice = menu()
        if choice in ("0", "q", "Q", "exit"):
            ui.dim("Bye.")
            break
        action = actions.get(choice)
        if action is None:
            ui.err("Invalid option.")
            continue
        action()


if __name__ == "__main__":
    main()
