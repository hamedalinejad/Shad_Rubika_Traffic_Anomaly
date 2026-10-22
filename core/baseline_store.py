"""Memory-conscious indexed baseline lookup for anomaly detection.

A sorted Pandas MultiIndex gives logarithmic exact-key lookups without building a
Python dict containing one nested dict per baseline row. That distinction matters
when the catalog grows to millions of series/weekday/slot keys.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pandas as pd

from core.config import resolve_path

_REQUIRED_COLUMNS = {"series_id", "weekday_index", "slot_index"}
_KEY_COLUMNS = ["series_id", "weekday_index", "slot_index"]


class BaselineStore:
    def __init__(
        self,
        parquet_path: str,
        csv_fallback: str | None = None,
        *,
        failed_load_retry_seconds: float = 30.0,
    ):
        self.parquet_path = resolve_path(parquet_path)
        self.csv_fallback = resolve_path(csv_fallback) if csv_fallback else None
        self.failed_load_retry_seconds = max(1.0, float(failed_load_retry_seconds))
        self._df: pd.DataFrame | None = None
        self._source_path: Path | None = None
        self._source_mtime_ns: int | None = None
        self._source_size: int | None = None
        self._last_load_error: Exception | None = None
        self._last_load_error_at: float | None = None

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
    def _build_index(df: pd.DataFrame) -> pd.DataFrame:
        missing = _REQUIRED_COLUMNS.difference(df.columns)
        if missing:
            raise ValueError(
                "Baseline is missing required columns: " + ", ".join(sorted(missing))
            )

        # The frame was freshly read for this load and is not shared with callers;
        # mutate it in place to reduce peak RAM for large baseline files.
        indexed = df
        indexed.reset_index(drop=True, inplace=True)
        weekday = pd.to_numeric(indexed["weekday_index"], errors="coerce")
        slot = pd.to_numeric(indexed["slot_index"], errors="coerce")
        valid = indexed["series_id"].notna() & weekday.notna() & slot.notna()
        if not bool(valid.all()):
            indexed.drop(index=indexed.index[~valid], inplace=True)
        retained_index = indexed.index
        indexed["series_id"] = indexed["series_id"].astype(str)
        indexed["weekday_index"] = weekday.loc[retained_index].astype("int32")
        indexed["slot_index"] = slot.loc[retained_index].astype("int32")
        del weekday, slot, valid

        # Keep the first duplicate exactly as the legacy df.iloc[0] path did,
        # then index in place so keys are not also retained as duplicate columns.
        indexed.drop_duplicates(subset=_KEY_COLUMNS, keep="first", inplace=True)
        indexed.set_index(_KEY_COLUMNS, drop=True, inplace=True)
        indexed.sort_index(inplace=True)
        return indexed

    def load(self, *, force_reload: bool = False) -> pd.DataFrame:
        """Load the baseline, reusing the indexed frame unless explicitly reloaded."""
        if self._df is not None and not force_reload:
            return self._df

        now = time.monotonic()
        if (
            not force_reload
            and self._last_load_error is not None
            and self._last_load_error_at is not None
            and now - self._last_load_error_at < self.failed_load_retry_seconds
        ):
            raise RuntimeError(
                f"Baseline is temporarily unavailable; last load failed with "
                f"{type(self._last_load_error).__name__}: {self._last_load_error}"
            ) from self._last_load_error

        try:
            df, source = self._read_source()
            indexed = self._build_index(df)
            stat = source.stat()
        except Exception as exc:
            # Do not publish a partially loaded index. When an old index exists,
            # callers continue using it until a valid replacement is available.
            self._last_load_error = exc
            self._last_load_error_at = now
            raise

        self._df = indexed
        self._source_path = source
        self._source_mtime_ns = stat.st_mtime_ns
        self._source_size = stat.st_size
        self._last_load_error = None
        self._last_load_error_at = None
        return self._df

    def reload(self) -> pd.DataFrame:
        """Explicitly reload a replaced baseline and atomically publish its index."""
        return self.load(force_reload=True)

    def reload_if_changed(self) -> bool:
        """Reload when the preferred baseline file changes; keep last-good data on failure."""
        if (
            self._last_load_error is not None
            and self._last_load_error_at is not None
            and time.monotonic() - self._last_load_error_at < self.failed_load_retry_seconds
        ):
            return False

        if self._df is None:
            preferred_exists = self.parquet_path.is_file() or bool(
                self.csv_fallback and self.csv_fallback.is_file()
            )
            if not preferred_exists:
                return False
            self.load()
            return True

        if self.parquet_path.is_file():
            preferred = self.parquet_path
        elif self.csv_fallback and self.csv_fallback.is_file():
            preferred = self.csv_fallback
        else:
            # Keep serving the last good baseline if a deploy temporarily swaps files.
            return False

        if preferred != self._source_path:
            self.load(force_reload=True)
            return True

        stat = preferred.stat()
        if stat.st_mtime_ns != self._source_mtime_ns or stat.st_size != self._source_size:
            self.load(force_reload=True)
            return True
        return False

    @property
    def index_size(self) -> int:
        if self._df is None:
            self.load()
        return len(self._df) if self._df is not None else 0

    def lookup(
        self,
        series_id: str,
        weekday_index: int,
        slot_index: int,
    ) -> dict[str, Any] | None:
        df = self.load()
        key = (str(series_id), int(weekday_index), int(slot_index))
        try:
            row = df.loc[key]
        except KeyError:
            return None

        # Exact duplicate keys are removed at load time; this is a defensive guard
        # if a custom loader supplies an unexpected non-unique index.
        if isinstance(row, pd.DataFrame):
            row = row.iloc[0]
        result = row.to_dict()
        for column, value in zip(_KEY_COLUMNS, key):
            result[column] = value
        # Avoid leaking NumPy scalar types into JSON/persistence layers.
        for column, value in list(result.items()):
            if hasattr(value, "item"):
                try:
                    result[column] = value.item()
                except (ValueError, TypeError):
                    pass
        return result
