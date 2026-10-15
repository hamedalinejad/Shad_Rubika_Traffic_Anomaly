"""Load config/collector.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.utils import CONFIG_DIR, ROOT_DIR


def load_collector_config() -> dict[str, Any]:
    path = CONFIG_DIR / "collector.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing config: {path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_bus_path(cfg: dict[str, Any]) -> Path:
    rel = cfg.get("bus", {}).get("sqlite_path", "data/bus/points.sqlite")
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path
