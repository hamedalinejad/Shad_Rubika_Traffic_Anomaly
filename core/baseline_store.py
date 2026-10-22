"""Indexed baseline lookup for hot-path anomaly detection.

The baseline is loaded once into memory and indexed by (series_id, weekday, slot).
This turns a per-point full-DataFrame scan into an average O(1) dictionary lookup,
which matters when the Core consumes large bus backlogs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from core.config import resolve_path


_REQUIRED_COLUMNS = {"series_id", "weekday_index", "slot_index"}


class BaselineStore:
    def __init__(self, parquet_path: str, csv_fallback: str | None = None):
        self.parquet_path = resolve_path(parquet_path)
        self.csv_fallback = resolve_path(csv_fallback) if csv_fallback else None
        self._df: pd.DataFrame | None = None
        self._index: dict[tuple[str, int, int], dict[str, Any]] = {}
        self._source_path: Path | None = None
        self._source_mtime_ns: int | None = None

    def _read_source(self) -> tuple[pd.DataFrame, Path]:
        if self.parquet_path.is_file():
            return pd.read_parquet(self.parquet_path), self.parquet_path
        if self.csv_fallback and self.csv_fallback.is_file():
            return pd.read_csv(self.csv_fallback), self.csv_fallback
        raise FileNotFoundError(
            f"Baseline not found: {self.parquet_path}"
            + (f" or {self.csv_fallback}" if self.csv_fallback else "")
        )

    @staticmethod
    def _build_index(df: pd.DataFrame) -> dict[tuple[str, int, int], dict[str, Any]]:
        missing = _REQUIRED_COLUMNS.difference(df.columns)
        if missing:
            raise ValueError(
                "Baseline is missing required columns: " + ", ".join(sorted(missing))
            )

        # Keep the first row for duplicate keys, matching the historical df.iloc[0]
        # behavior. A duplicate is a data-quality issue, but it must not silently
        # change which row is returned compared with prior releases.
        index: dict[tuple[str, int, int], dict[str, Any]] = {}
        for row in df.to_dict(orient="records"):
            series = row.get("series_id")
            weekday = row.get("weekday_index")
            slot = row.get("slot_index")
            if pd.isna(series) or pd.isna(weekday) or pd.isna(slot):
                continue
            try:
                key = (str(series), int(weekday), int(slot))
            except (TypeError, ValueError, OverflowError):
                continue
            index.setdefault(key, row)
        return index

    def load(self, *, force_reload: bool = False) -> pd.DataFrame:
        """Load baseline; pass force_reload=True after an intentional file update."""
        if self._df is not None and not force_reload:
            return self._df

        df, source = self._read_source()
        # Build the index before publishing either object so failed validation does
        # not leave a half-loaded store that appears healthy to future callers.
        index = self._build_index(df)
        stat = source.stat()
        self._df = df
        self._index = index
        self._source_path = source
        self._source_mtime_ns = stat.st_mtime_ns
        return self._df

    def reload(self) -> pd.DataFrame:
        """Explicitly reload the latest baseline and atomically replace its index."""
        return self.load(force_reload=True)

    @property
    def index_size(self) -> int:
        if self._df is None:
            self.load()
        return len(self._index)

    def lookup(
        self,
        series_id: str,
        weekday_index: int,
        slot_index: int,
    ) -> dict[str, Any] | None:
        self.load()
        key = (str(series_id), int(weekday_index), int(slot_index))
        row = self._index.get(key)
        return dict(row) if row is not None else None
