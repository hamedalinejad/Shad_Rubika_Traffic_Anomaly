
"""Load production baseline table for lookup by series/weekday/slot."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from core.config import resolve_path


class BaselineStore:
    def __init__(self, parquet_path: str, csv_fallback: str | None = None):
        self.parquet_path = resolve_path(parquet_path)
        self.csv_fallback = resolve_path(csv_fallback) if csv_fallback else None
        self._df: pd.DataFrame | None = None

    def load(self) -> pd.DataFrame:
        if self._df is not None:
            return self._df
        if self.parquet_path.is_file():
            self._df = pd.read_parquet(self.parquet_path)
        elif self.csv_fallback and self.csv_fallback.is_file():
            self._df = pd.read_csv(self.csv_fallback)
        else:
            raise FileNotFoundError(
                f"Baseline not found: {self.parquet_path}"
                + (f" or {self.csv_fallback}" if self.csv_fallback else "")
            )
        return self._df

    def lookup(
        self,
        series_id: str,
        weekday_index: int,
        slot_index: int,
    ) -> dict[str, Any] | None:
        df = self.load()
        m = df[
            (df["series_id"] == series_id)
            & (df["weekday_index"] == int(weekday_index))
            & (df["slot_index"] == int(slot_index))
        ]
        if m.empty:
            return None
        return m.iloc[0].to_dict()
