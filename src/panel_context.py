"""Per-panel folder context for historical + baseline pipelines.

Layout (panel_key = query/panel folder name, e.g. mci_tohid_fg_sessions_re608):

  data/raw/{panel_key}/*.csv
  data/historical/{panel_key}/
  data/baseline/{panel_key}/
  data/reports/{panel_key}/
"""

from __future__ import annotations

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
    # Normalize to lowercase folder convention used by query files
    key_norm = key
    series_id = key_norm.upper().replace("-", "_")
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
    if available:
        print(f"  Existing under data/raw/: {', '.join(available[:15])}"
              + (f" ... ({len(available)} total)" if len(available) > 15 else ""))
    else:
        print("  (No subfolders under data/raw/ yet)")
    raw = input("  Panel folder: ").strip()
    if not raw:
        if allow_empty_abort:
            print("  Cancelled — no panel folder entered.")
            return None
        raise ValueError("Panel folder name is required.")
    return build_panel_context(raw, require_raw=require_raw)
