"""Per-panel folder context for historical + baseline pipelines.

Layout (panel_key = query/panel folder name, e.g. mci_tohid_fg_sessions_re608):

  data/raw/{panel_key}/*.csv
  data/historical/{panel_key}/
  data/baseline/{panel_key}/
  data/reports/{panel_key}/
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from src.utils import (
    DATA_RAW,
    DATA_HISTORICAL,
    DATA_BASELINE,
    DATA_REPORTS,
    short_path,
    ROOT_DIR,
)

# Safe folder name: letters, digits, underscore, hyphen
_PANEL_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}$")


@dataclass(frozen=True)
class PanelContext:
    panel_key: str
    series_id: str
    raw_dir: Path
    historical_dir: Path
    baseline_dir: Path
    reports_dir: Path

    def ensure_output_dirs(self) -> None:
        self.historical_dir.mkdir(parents=True, exist_ok=True)
        self.baseline_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)

    def historical_parquet(self) -> Path:
        return self.historical_dir / f"{self.series_id.lower()}_historical.parquet"

    def historical_csv(self) -> Path:
        return self.historical_dir / f"{self.series_id.lower()}_historical.csv"

    def baseline_parquet(self, name: str = "baseline_current.parquet") -> Path:
        return self.baseline_dir / name

    def baseline_csv(self, name: str = "baseline_current.csv") -> Path:
        return self.baseline_dir / name


def list_registered_baseline_folders(*, enabled_only: bool = True) -> list[dict[str, str]]:
    """Return the Collector Registry's canonical panel-folder → series mapping."""
    config_path = ROOT_DIR / "config" / "collector.json"
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in payload.get("series") or []:
        if not isinstance(row, dict):
            continue
        if enabled_only and row.get("enabled") is not True:
            continue
        folder_value = str(row.get("baseline_folder") or "").strip().replace("\\", "/")
        folder = folder_value.rsplit("/", 1)[-1]
        series_id = str(row.get("series_id") or "").strip()
        if not folder or not series_id or folder.casefold() in seen:
            continue
        seen.add(folder.casefold())
        schedule = row.get("schedule") if isinstance(row.get("schedule"), dict) else {}
        poll = payload.get("poll") if isinstance(payload.get("poll"), dict) else {}
        source_interval = (
            schedule.get("source_interval_seconds")
            or row.get("source_interval_seconds")
            or row.get("interval_seconds")
            or poll.get("interval_seconds")
            or 120
        )
        items.append({
            "panel_folder": folder,
            "series_id": series_id,
            "panel_title": str(row.get("panel_title") or series_id),
            "axis_name": str(row.get("axis_name") or ""),
            "dashboard_uid": str(row.get("dashboard_uid") or ""),
            "dashboard_url": str(row.get("dashboard_url") or ""),
            "panel_id": str(row.get("panel_id") or ""),
            "itemid": str(row.get("itemid") or ""),
            "datasource_uid": str(row.get("datasource_uid") or ""),
            "datasource_type": str(row.get("datasource_type") or ""),
            "source_dataset": str(row.get("source_dataset") or ""),
            "source_table": str(row.get("source_table") or ""),
            "query_file": str(row.get("query_file") or "").replace("\\", "/").rsplit("/", 1)[-1],
            "query_identity": str(
                row.get("source_query_key")
                or Path(str(row.get("query_file") or "")).name
            ).strip(),
            "source_interval_seconds": str(source_interval),
        })
    return sorted(items, key=lambda item: item["panel_folder"].casefold())


def _series_id_for_panel_folder(panel_folder: str) -> str | None:
    matches = [
        row for row in list_registered_baseline_folders(enabled_only=False)
        if row["panel_folder"].casefold() == panel_folder.casefold()
    ]
    if len(matches) > 1:
        raise ValueError(f"Collector Registry maps multiple series to baseline folder {panel_folder!r}.")
    return matches[0]["series_id"] if matches else None


def list_raw_panel_folders() -> list[str]:
    if not DATA_RAW.is_dir():
        return []
    out = []
    for p in sorted(DATA_RAW.iterdir(), key=lambda x: x.name.casefold()):
        if p.is_dir() and not p.name.startswith("."):
            out.append(p.name)
    return out


def build_panel_context(panel_key: str, *, require_raw: bool = True) -> PanelContext:
    key = (panel_key or "").strip()
    if not key or not _PANEL_KEY_RE.match(key):
        raise ValueError(
            "Invalid panel folder name. Use letters, digits, underscore or hyphen "
            "(example: mci_tohid_fg_sessions_re608)."
        )
    # Resolve folder aliases from the Registry and retain the exact canonical
    # spelling so output paths always match the Core Baseline panel_map.
    registered = next(
        (
            row for row in list_registered_baseline_folders(enabled_only=False)
            if row["panel_folder"].casefold() == key.casefold()
        ),
        None,
    )
    key_norm = registered["panel_folder"] if registered else key
    series_id = registered["series_id"] if registered else key_norm.upper().replace("-", "_")
    ctx = PanelContext(
        panel_key=key_norm,
        series_id=series_id,
        raw_dir=DATA_RAW / key_norm,
        historical_dir=DATA_HISTORICAL / key_norm,
        baseline_dir=DATA_BASELINE / key_norm,
        reports_dir=DATA_REPORTS / key_norm,
    )
    if require_raw and not ctx.raw_dir.is_dir():
        available = list_raw_panel_folders()
        hint = ", ".join(available[:12]) if available else "(none found under data/raw/)"
        if available and len(available) > 12:
            hint += f", ... ({len(available)} total)"
        raise FileNotFoundError(
            f"Raw folder not found: {short_path(ctx.raw_dir)}\n"
            f"  Create it and put CSV files inside, or pick an existing folder:\n"
            f"  {hint}"
        )
    return ctx


def prompt_panel_context(
    *,
    require_raw: bool = True,
    allow_empty_abort: bool = True,
) -> Optional[PanelContext]:
    """Interactive prompt for panel folder name. Returns None if user aborts."""
    available = list_raw_panel_folders()
    print("  Panel folder name (same as query/panel id)")
    print("  Example: mci_tohid_fg_sessions_re608")
    registered = list_registered_baseline_folders()
    if registered:
        names = [item["panel_folder"] for item in registered]
        print(f"  Registry baseline folders ({len(names)}): {', '.join(names[:15])}"
              + (f" ... ({len(names)} total)" if len(names) > 15 else ""))
    if available:
        print(f"  Existing raw-data folders: {', '.join(available[:15])}"
              + (f" ... ({len(available)} total)" if len(available) > 15 else ""))
    elif not registered:
        print("  (No Registry baseline folders or raw-data folders found)")
    raw = input("  Panel folder: ").strip()
    if not raw:
        if allow_empty_abort:
            print("  Cancelled — no panel folder entered.")
            return None
        raise ValueError("Panel folder name is required.")
    return build_panel_context(raw, require_raw=require_raw)
