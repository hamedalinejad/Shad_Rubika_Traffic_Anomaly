"""Indexed lookup for the production baseline table.

The baseline is immutable for the lifetime of this store instance. Call reload()
after an intentional baseline deployment to atomically replace the in-memory index.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from core.config import resolve_path


_KEY_COLUMNS = ("series_id", "weekday_index", "slot_index")


class BaselineStore:
    def __init__(self, parquet_path: str, csv_fallback: str | None = None):
        self.parquet_path = resolve_path(parquet_path)
        self.csv_fallback = resolve_path(csv_fallback) if csv_fallback else None
        self._df: pd.DataFrame | None = None
        self._indexed: pd.DataFrame | None = None

    def _read_source(self) -> pd.DataFrame:
        parquet_error: Exception | None = None
        if self.parquet_path.is_file():
            try:
                return pd.read_parquet(self.parquet_path)
            except Exception as exc:
                parquet_error = exc

        if self.csv_fallback and self.csv_fallback.is_file():
            try:
                return pd.read_csv(self.csv_fallback)
            except Exception as exc:
                if parquet_error is not None:
                    raise RuntimeError(
                        f"Both baseline sources failed; parquet={self.parquet_path}, "
                        f"csv={self.csv_fallback}"
                    ) from exc
                raise

        if parquet_error is not None:
            raise RuntimeError(
                f"Baseline parquet could not be read and no usable CSV fallback exists: "
                f"{self.parquet_path}"
            ) from parquet_error

        raise FileNotFoundError(
            f"Baseline not found: {self.parquet_path}"
            + (f" or {self.csv_fallback}" if self.csv_fallback else "")
        )

    def load(self, *, force_reload: bool = False) -> pd.DataFrame:
        """Load and index the baseline once; repeated lookups avoid full scans."""
        if self._df is not None and not force_reload:
            return self._df

        candidate = self._read_source()
        missing = [name for name in _KEY_COLUMNS if name not in candidate.columns]
        if missing:
            raise ValueError(f"Baseline missing required key columns: {missing}")

        candidate = candidate.copy()
        candidate["series_id"] = candidate["series_id"].astype("string").str.strip()
        if candidate["series_id"].isna().any() or candidate["series_id"].eq("").any():
            raise ValueError("Baseline contains empty series_id values")

        for column in ("weekday_index", "slot_index"):
            numeric = pd.to_numeric(candidate[column], errors="coerce")
            if numeric.isna().any():
                raise ValueError(f"Baseline contains invalid {column} values")
            if (numeric % 1 != 0).any():
                raise ValueError(f"Baseline {column} values must be integers")
            candidate[column] = numeric.astype("int64")

        if not candidate["weekday_index"].between(0, 6).all():
            raise ValueError("Baseline weekday_index values must be between 0 and 6")
        if not candidate["slot_index"].between(0, 719).all():
            raise ValueError("Baseline slot_index values must be between 0 and 719")

        duplicate_mask = candidate.duplicated(list(_KEY_COLUMNS), keep=False)
        if duplicate_mask.any():
            sample = candidate.loc[duplicate_mask, list(_KEY_COLUMNS)].head(5).to_dict("records")
            raise ValueError(
                "Baseline contains duplicate (series_id, weekday_index, slot_index) keys; "
                f"examples={sample}"
            )

        indexed = candidate.set_index(list(_KEY_COLUMNS), verify_integrity=True).sort_index()
        # Publish only after validation/indexing succeeds; a failed refresh cannot
        # replace a previously healthy baseline.
        self._df = candidate
        self._indexed = indexed
        return self._df

    def reload(self) -> pd.DataFrame:
        """Explicitly reload the source after a baseline deployment."""
        return self.load(force_reload=True)

    def lookup(
        self,
        series_id: str,
        weekday_index: int,
        slot_index: int,
    ) -> dict[str, Any] | None:
        self.load()
        assert self._indexed is not None
        key = (str(series_id), int(weekday_index), int(slot_index))
        try:
            row = self._indexed.loc[key]
        except KeyError:
            return None
        if isinstance(row, pd.DataFrame):
            # Defensive guard: the index is required to be unique.
            raise ValueError(f"Baseline lookup is ambiguous for key={key!r}")

        result: dict[str, Any] = {}
        for name, value in row.to_dict().items():
            if pd.isna(value):
                result[name] = None
                continue
            item = value.item() if hasattr(value, "item") else value
            result[name] = item
        return result
