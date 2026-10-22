"""Load production baseline table — O(1) lookup by series/weekday/slot."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from core.config import resolve_path
from core.logging_util import get_logger

log = get_logger("core.baseline")


class BaselineStore:
    def __init__(self, parquet_path: str, csv_fallback: str | None = None):
        self.parquet_path = resolve_path(parquet_path)
        self.csv_fallback = resolve_path(csv_fallback) if csv_fallback else None
        self._df: pd.DataFrame | None = None
        self._index: dict[tuple[str, int, int], dict[str, Any]] = {}

    def load(self) -> pd.DataFrame:
        if self._df is not None:
            return self._df
        if self.parquet_path.is_file():
            self._df = pd.read_parquet(self.parquet_path)
            log.info("baseline loaded parquet rows=%s path=%s", len(self._df), self.parquet_path.name)
        elif self.csv_fallback and self.csv_fallback.is_file():
            self._df = pd.read_csv(self.csv_fallback)
            log.info("baseline loaded csv rows=%s path=%s", len(self._df), self.csv_fallback.name)
        else:
            raise FileNotFoundError(
                f"Baseline not found: {self.parquet_path}"
                + (f" or {self.csv_fallback}" if self.csv_fallback else "")
            )
        self._build_index()
        return self._df

    def reload(self) -> pd.DataFrame:
        """Force reload from disk (weekly baseline refresh path)."""
        self._df = None
        self._index.clear()
        return self.load()

    def _build_index(self) -> None:
        assert self._df is not None
        index: dict[tuple[str, int, int], dict[str, Any]] = {}
        cols = set(self._df.columns)
        need = {"series_id", "weekday_index", "slot_index"}
        if not need.issubset(cols):
            log.warning("baseline missing columns %s — lookup will scan", need - cols)
            self._index = {}
            return
        for row in self._df.itertuples(index=False):
            data = row._asdict() if hasattr(row, "_asdict") else dict(zip(self._df.columns, row))
            try:
                key = (
                    str(data["series_id"]),
                    int(data["weekday_index"]),
                    int(data["slot_index"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
            index[key] = data
        self._index = index
        log.info("baseline index keys=%s", len(self._index))

    def lookup(
        self,
        series_id: str,
        weekday_index: int,
        slot_index: int,
    ) -> dict[str, Any] | None:
        self.load()
        key = (str(series_id), int(weekday_index), int(slot_index))
        if self._index:
            return self._index.get(key)
        # Fallback scan if index could not be built
        assert self._df is not None
        m = self._df[
            (self._df["series_id"] == series_id)
            & (self._df["weekday_index"] == int(weekday_index))
            & (self._df["slot_index"] == int(slot_index))
        ]
        if m.empty:
            return None
        return m.iloc[0].to_dict()
