#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
SHAD + RUBIKA | BASELINE CREATOR
Main entry — manual and semi-automatic baseline workflows
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from src.prepare_historical import HistoricalDataPreparer
from src.baseline import BaselineBuilder, build_baseline_pipeline
from src.utils import setup_logger, DATA_RAW
from src.panel_context import prompt_panel_context, list_registered_baseline_folders
from src.config import DEFAULT_WINDOW_DAYS
from src import cli_ui as ui
from src.colors import C
from src.baseline_creator import run_automatic_baseline_creator

logger = setup_logger("main")
C.enable_windows()


def menu() -> str:
    ui.menu_header("SHAD + RUBIKA  |  Historical & Baseline")
    ui.section("Historical")
    ui.item("1", "Prepare Historical Data")
    ui.item("2", "Detect Time Issues & Gaps")
    ui.item("3", "Fix Time Anomalies (prep only — not production path)")
    ui.item("4", "Fill Missing Gaps (display prep — not used in baseline production)")
    ui.item("5", "Validate Historical (pre-baseline)")
    ui.section("Baseline")
    ui.item("6", "Build Baseline")
    ui.item("11", "Auto Build All Baselines")
    ui.item("12", "Auto Build New DCN Baselines")
    ui.item("13", "Auto Build Selected Folder Baseline")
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
            window_days=None,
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








def _history_configured_registry_folders() -> list[dict[str, str]]:
    history_path = ROOT / "history_collector" / "config.json"
    try:
        history = json.loads(history_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        ui.err(f"Cannot read History Collector panel selection: {exc}")
        return []
    configured = {
        Path(str(value)).name.casefold()
        for value in ((history.get("source") or {}).get("panel_files") or [])
        if isinstance(value, str) and value.strip() and value != "*"
    }
    return [
        item for item in list_registered_baseline_folders(enabled_only=True)
        if item["query_file"].casefold() in configured
    ]


def _choose_registry_folder() -> str | None:
    items = _history_configured_registry_folders()
    if not items:
        ui.err("No enabled Collector Registry baseline folders found.")
        return None
    print()
    print("  Enabled Baseline folders:")
    for index, item in enumerate(items, start=1):
        print(
            f"  {index:>3}. {item['panel_folder']} | {item['series_id']} | "
            f"{item.get('panel_title') or ''}"
        )
    raw = input("  Select folder number or exact folder name (Enter=cancel): ").strip()
    if not raw:
        return None
    if raw.isdigit():
        selected_index = int(raw)
        if 1 <= selected_index <= len(items):
            return items[selected_index - 1]["panel_folder"]
    match = next(
        (item["panel_folder"] for item in items if item["panel_folder"].casefold() == raw.casefold()),
        None,
    )
    if match:
        return match
    ui.err("Unknown folder. Choose a number or an exact Registry folder name.")
    return None


def run_automatic_new_dcn_baselines() -> None:
    ui.header("[12] Automatic Baseline — New DCN panels")
    items = [
        item for item in _history_configured_registry_folders()
        if item["series_id"].upper().startswith("DCN_")
        or item["query_file"].casefold().startswith("dcn_")
    ]
    if not items:
        ui.warn("No new DCN folders are configured in the enabled Collector Registry.")
        return
    ui.warn(f"This workflow will download, prepare and build {len(items)} DCN Baseline(s).")
    answer = input("  Continue? [y/N]: ").strip().lower()
    if answer not in {"y", "yes"}:
        ui.dim("Cancelled — no data or Baseline was changed.")
        return
    try:
        result = run_automatic_baseline_creator(
            selected_folders=[item["panel_folder"] for item in items]
        )
        ui.ok(
            f"DCN Baseline run finished: {result.get('completed_panels', 0)} / "
            f"{result.get('expected_panels', len(items))} completed; "
            f"status={result.get('status')}."
        )
        ui.dim("Report: data/reports/baseline_creator/latest.json")
    except Exception as exc:
        logger.exception("Automatic DCN Baseline creation failed")
        ui.err(str(exc))


def run_automatic_selected_baseline() -> None:
    ui.header("[13] Automatic Baseline — Selected folder")
    folder = _choose_registry_folder()
    if not folder:
        ui.dim("Cancelled — no panel folder selected.")
        return
    answer = input(
        f"  Download Grafana history and build Baseline for '{folder}'? [y/N]: "
    ).strip().lower()
    if answer not in {"y", "yes"}:
        ui.dim("Cancelled — no data or Baseline was changed.")
        return
    try:
        result = run_automatic_baseline_creator(selected_folders=[folder])
        ui.ok(
            f"Selected Baseline run finished: {result.get('completed_panels', 0)} / "
            f"{result.get('expected_panels', 1)} completed; status={result.get('status')}."
        )
        ui.dim("Report: data/reports/baseline_creator/latest.json")
    except Exception as exc:
        logger.exception("Selected automatic Baseline creation failed")
        ui.err(str(exc))


def main() -> None:
    actions = {
        "1": run_prepare_historical,
        "2": run_detect_time_gaps,
        "3": run_fix_time,
        "4": run_fill_gaps,
        "5": run_validate_historical,
        "6": run_build_baseline,
        "11": run_automatic_baseline,
        "12": run_automatic_new_dcn_baselines,
        "13": run_automatic_selected_baseline,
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
