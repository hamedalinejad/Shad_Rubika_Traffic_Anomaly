"""Load production baseline tables — multi-panel, O(1) lookup by series/weekday/slot.

Supports:
  - Legacy single file: data/baseline/baseline_current.parquet
  - Per-panel folders: data/baseline/{panel_key}/baseline_current.parquet
  - Explicit panel_map: collector series_id → panel folder name
  - Auto-discover of subfolders under baseline root
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import json
import math

import pandas as pd

from core.baseline_contract import DEFAULT_MIN_SAMPLES_READY, minimum_ready_samples_from_config
from core.baseline_versions import (
    activate as activate_baseline_version,
    read_active,
    resolve_active_artifact,
    rollback as rollback_baseline_version,
    active_path,
)
from core.config import resolve_path
from core.logging_util import get_logger

log = get_logger("core.baseline")


def _row_to_dict(row: Any, columns: list[str]) -> dict[str, Any]:
    if hasattr(row, "_asdict"):
        return row._asdict()
    return dict(zip(columns, row))


_BASELINE_NUMERIC_FIELDS = (
    "median", "mad", "mean", "std", "p10", "p25", "p75", "p90",
    "iqr", "min", "max", "count", "cycle_count", "period_samples",
    "robust_sigma", "sigma_noise", "sigma", "lower_bound", "upper_bound",
)
_BASELINE_NONNEGATIVE_FIELDS = (
    "mad", "std", "iqr", "count", "cycle_count", "period_samples",
    "robust_sigma", "sigma_noise", "sigma",
)
_BASELINE_ORDERED_FIELDS = ("min", "p10", "p25", "median", "p75", "p90", "max")
def _load_min_samples_ready() -> int:
    """Load the same readiness threshold used by src.config / Baseline Builder."""
    path = Path(__file__).resolve().parent.parent / "config" / "baseline.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        # Core operational monitoring can still run without a Baseline config;
        # use the conservative documented default until that config is restored.
        log.warning("baseline.json missing; using default min_samples_ready=%s", DEFAULT_MIN_SAMPLES_READY)
        return DEFAULT_MIN_SAMPLES_READY
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read baseline readiness config {path}: {exc}") from exc
    return minimum_ready_samples_from_config(config)


DECISION_COLUMNS = ("series_id", "weekday_index", "slot_index", "count", "median", "status")

MIN_BASELINE_READY_SAMPLES = _load_min_samples_ready()


def _manifest_min_samples_ready(manifest: Any) -> int:
    """Resolve the readiness threshold frozen into one published Baseline version."""
    if not isinstance(manifest, dict) or "min_samples_ready" not in manifest:
        return MIN_BASELINE_READY_SAMPLES
    raw = manifest.get("min_samples_ready")
    if isinstance(raw, bool):
        raise ValueError("manifest.min_samples_ready must be a positive integer")
    try:
        value = int(raw)
        numeric = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("manifest.min_samples_ready must be a positive integer") from exc
    if not math.isfinite(numeric) or numeric != value or value < 1:
        raise ValueError("manifest.min_samples_ready must be a positive integer")
    return value


def _normalize_baseline_row(
    data: dict[str, Any],
    *,
    min_samples_ready: int | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Normalize optional statistics and enforce this artifact's READY contract."""
    threshold = MIN_BASELINE_READY_SAMPLES if min_samples_ready is None else min_samples_ready
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 1:
        raise ValueError("min_samples_ready must be a positive integer")
    normalized = dict(data)
    values: dict[str, float | None] = {}
    for field in _BASELINE_NUMERIC_FIELDS:
        raw = normalized.get(field)
        if raw is None or pd.isna(raw):
            values[field] = None
            normalized[field] = None
            continue
        if isinstance(raw, bool) or type(raw).__name__ == "bool_":
            return None, f"{field}_boolean_not_numeric"
        try:
            number = float(raw)
        except (TypeError, ValueError, OverflowError):
            return None, f"{field}_not_numeric"
        if not math.isfinite(number):
            return None, f"{field}_not_finite"
        if field in _BASELINE_NONNEGATIVE_FIELDS and number < 0:
            return None, f"{field}_negative"
        if field in {"count", "cycle_count", "period_samples"} and not number.is_integer():
            return None, f"{field}_not_integer"
        values[field] = number
        normalized[field] = int(number) if field == "count" else number

    ordered = [(field, values[field]) for field in _BASELINE_ORDERED_FIELDS if values[field] is not None]
    for (left_name, left_value), (right_name, right_value) in zip(ordered, ordered[1:]):
        if left_value > right_value:
            return None, f"quantile_order:{left_name}>{right_name}"
    lower, center, upper = values.get("lower_bound"), values.get("median"), values.get("upper_bound")
    if lower is not None and center is not None and lower > center:
        return None, "lower_bound_above_median"
    if upper is not None and center is not None and center > upper:
        return None, "upper_bound_below_median"

    # A READY flag is not enough by itself: it must be backed by the same
    # minimum sample count used by the baseline builder. Older files without
    # a status column are only accepted as READY when their count proves it.
    raw_status = normalized.get("status")
    status_missing = raw_status is None or pd.isna(raw_status) or not str(raw_status).strip()
    if status_missing:
        status = (
            "READY"
            if values.get("count") is not None and values["count"] >= threshold
            else "INSUFFICIENT"
        )
        normalized["status_inferred"] = True
    else:
        status = str(raw_status).strip().upper()
        if status not in {"READY", "INSUFFICIENT"}:
            return None, "invalid_status"
        normalized["status_inferred"] = False

    if status == "READY" and (
        values.get("count") is None or values["count"] < threshold
    ):
        status = "INSUFFICIENT"
        normalized["status_downgrade_reason"] = "ready_below_min_samples"
    if status == "READY" and values.get("cycle_count") is not None and values["cycle_count"] < threshold:
        status = "INSUFFICIENT"
        normalized["status_downgrade_reason"] = "ready_below_min_independent_cycles"
    if status == "READY" and values.get("median") is None:
        status = "INSUFFICIENT"
        normalized["status_downgrade_reason"] = "ready_missing_median"
    normalized["status"] = status
    return normalized, None


class BaselineStore:
    """Unified multi-source baseline index.

    Lookup key is always the *collector* series_id (bus series_id).
    Rows loaded from a panel folder can be re-keyed via panel_map so that
    parquet series_id (folder uppercased) does not have to match the bus id.
    """

    def __init__(
        self,
        parquet_path: str | None = None,
        csv_fallback: str | None = None,
        *,
        root: str | None = None,
        auto_discover: bool = True,
        panel_map: dict[str, str] | None = None,
    ):
        self.parquet_path = resolve_path(parquet_path) if parquet_path else None
        self.csv_fallback = resolve_path(csv_fallback) if csv_fallback else None
        self.root = resolve_path(root) if root else (resolve_path("data/baseline"))
        self.auto_discover = bool(auto_discover) and not (panel_map or {})
        # collector series_id → panel folder name
        self.panel_map = {str(k): str(v) for k, v in (panel_map or {}).items()}
        self._index: dict[tuple[str, int, int], dict[str, Any]] = {}
        self._sources: list[dict[str, Any]] = []
        self._loaded = False
        self._load_errors = 0
        self._active_pointers: dict[str, dict] = {}
        self._manifest_by_series: dict[str, dict] = {}

    def load(self) -> None:
        """Load baselines only from active pointers (B4.1).

        For each Registry panel_map entry:
          active.json → versions/{id}/baseline.parquet (validated)
        Legacy baseline_current.parquet is accepted only when active.json is absent.
        When panel_map is empty, legacy single-file paths may still load (compat).
        """
        if self._loaded:
            return
        self._index.clear()
        self._sources.clear()
        self._load_errors = 0
        self._active_pointers: dict[str, dict] = {}
        self._manifest_by_series: dict[str, dict] = {}

        loaded_any = False

        if self.panel_map:
            for series_id, folder in self.panel_map.items():
                try:
                    resolved = resolve_active_artifact(
                        self.root, folder, expected_series_id=series_id
                    )
                except Exception as exc:
                    self._load_errors += 1
                    log.warning(
                        "baseline pointer resolution failed series=%s folder=%s: %s: %s",
                        series_id, folder, type(exc).__name__, exc,
                    )
                    continue
                if not resolved.get("ok"):
                    self._load_errors += 1
                    log.warning(
                        "baseline unavailable series=%s folder=%s errors=%s",
                        series_id,
                        folder,
                        resolved.get("errors"),
                    )
                    continue
                path = Path(resolved["artifact"])
                manifest = resolved.get("manifest")
                try:
                    series_min_samples = _manifest_min_samples_ready(manifest)
                except ValueError as exc:
                    self._load_errors += 1
                    log.warning(
                        "baseline readiness manifest invalid series=%s folder=%s: %s",
                        series_id, folder, exc,
                    )
                    continue
                ok = self._ingest_file(
                    path,
                    series_id_override=series_id,
                    kind="parquet",
                    min_samples_ready=series_min_samples,
                    baseline_id=resolved.get("baseline_id"),
                )
                loaded_any = loaded_any or ok
                if ok:
                    self._active_pointers[series_id] = {
                        "panel_folder": folder,
                        "baseline_id": resolved.get("baseline_id"),
                        "legacy": bool(resolved.get("legacy")),
                        "artifact": str(path),
                    }
                    if isinstance(manifest, dict):
                        stored_manifest = dict(manifest)
                        stored_manifest["_min_samples_ready"] = series_min_samples
                        self._manifest_by_series[series_id] = stored_manifest
        else:
            # Compat path without Registry map: explicit parquet/csv only (no folder scan).
            if self.parquet_path and self.parquet_path.is_file():
                ok = self._ingest_file(self.parquet_path, series_id_override=None, kind="parquet")
                loaded_any = loaded_any or ok
            elif self.csv_fallback and self.csv_fallback.is_file():
                # B4.2: CSV is export-only; log and skip for decision index when parquet exists policy.
                log.warning("CSV baseline fallback is deprecated for Core decision path: %s", self.csv_fallback)
                ok = self._ingest_file(self.csv_fallback, series_id_override=None, kind="csv")
                loaded_any = loaded_any or ok

        self._loaded = True
        series_ids = sorted({k[0] for k in self._index})
        log.info(
            "baseline index ready slots=%s series=%s sources=%s errors=%s",
            len(self._index),
            len(series_ids),
            len(self._sources),
            self._load_errors,
        )
        if series_ids:
            log.info("baseline series: %s", ", ".join(series_ids[:20]) + ("..." if len(series_ids) > 20 else ""))
        if not loaded_any:
            log.warning("no baseline files loaded — baseline detectors will return NO_BASELINE")


    def reload(self) -> bool:
        """Force a candidate reload while preserving last-known-good panel indexes."""
        changed, _signature = self.reload_if_active_changed(previous=None)
        return changed

    def _ingest_file(
        self,
        path: Path,
        *,
        series_id_override: str | None,
        kind: str,
        min_samples_ready: int | None = None,
        baseline_id: str | None = None,
    ) -> bool:
        try:
            if kind == "parquet":
                df = pd.read_parquet(path)
            else:
                df = pd.read_csv(path)
        except Exception as exc:
            self._load_errors += 1
            log.warning("failed to read baseline %s: %s", path, exc)
            return False
        if df is None or df.empty:
            self._load_errors += 1
            log.warning("empty baseline file %s", path)
            return False

        cols = list(df.columns)
        need = {"weekday_index", "slot_index", "count", "median"}
        if not need.issubset(set(cols)):
            self._load_errors += 1
            log.warning("baseline %s missing columns %s — skipped", path.name, need - set(cols))
            return False

        n = 0
        invalid_keys = 0
        invalid_values = 0
        duplicates = 0
        seen_in_file: set[tuple[str, int, int]] = set()
        inserted_in_file: set[tuple[str, int, int]] = set()
        ambiguous_in_file: set[tuple[str, int, int]] = set()
        status_inferred_rows = 0
        status_downgraded_rows = 0
        insufficient_rows = 0
        for row in df.itertuples(index=False):
            data = _row_to_dict(row, cols)
            try:
                if any(
                    isinstance(data[key], bool) or type(data[key]).__name__ == "bool_"
                    for key in ("weekday_index", "slot_index")
                ):
                    raise ValueError("boolean baseline key")
                wd_raw = float(data["weekday_index"])
                slot_raw = float(data["slot_index"])
                if (
                    not wd_raw.is_integer()
                    or not slot_raw.is_integer()
                    or not 0 <= wd_raw <= 6
                    or not 0 <= slot_raw < 720
                ):
                    invalid_keys += 1
                    continue
                wd = int(wd_raw)
                slot = int(slot_raw)
            except (KeyError, TypeError, ValueError, OverflowError):
                invalid_keys += 1
                continue
            normalized, invalid_reason = _normalize_baseline_row(
                data, min_samples_ready=min_samples_ready
            )
            if invalid_reason:
                invalid_values += 1
                continue
            data = normalized or data
            if data.get("status_inferred"):
                status_inferred_rows += 1
            if data.get("status_downgrade_reason"):
                status_downgraded_rows += 1
            if str(data.get("status") or "").upper() == "INSUFFICIENT":
                insufficient_rows += 1
            sid = series_id_override or str(data.get("series_id") or "").strip()
            if not sid:
                invalid_keys += 1
                continue
            # Sources are loaded from highest to lowest precedence:
            # explicit panel_map, alphabetically discovered panels, then legacy
            # root files. First-write-wins prevents a lower-priority source (or a
            # duplicate row later in one file) from silently replacing a trusted key.
            data = dict(data)
            data["series_id"] = sid
            if baseline_id:
                data["baseline_id"] = str(baseline_id)
            key = (sid, wd, slot)

            # A duplicate key inside one artifact is ambiguous: do not let
            # file row order choose which median becomes the live reference.
            if key in seen_in_file:
                duplicates += 1
                if key in inserted_in_file and key not in ambiguous_in_file:
                    self._index.pop(key, None)
                    inserted_in_file.discard(key)
                    n -= 1
                ambiguous_in_file.add(key)
                continue
            seen_in_file.add(key)

            # Preserve explicit source precedence across distinct legacy files.
            if key in self._index:
                duplicates += 1
                continue
            self._index[key] = data
            inserted_in_file.add(key)
            n += 1

        if n == 0:
            self._load_errors += 1
            log.warning(
                "baseline %s contains no usable rows (invalid_keys=%s duplicates=%s)",
                path, invalid_keys, duplicates,
            )
        elif invalid_keys:
            log.warning(
                "baseline %s skipped invalid rows=%s (indexed=%s)",
                path, invalid_keys, n,
            )

        self._sources.append(
            {
                "path": str(path),
                "series_id_override": series_id_override,
                "rows_indexed": n,
                "invalid_keys": invalid_keys,
                "invalid_values": invalid_values,
                "duplicates_skipped": duplicates,
                "status_inferred_rows": status_inferred_rows,
                "status_downgraded_rows": status_downgraded_rows,
                "insufficient_rows": insufficient_rows,
                "min_samples_ready": (
                    MIN_BASELINE_READY_SAMPLES if min_samples_ready is None else min_samples_ready
                ),
            }
        )
        log.info(
            "baseline loaded %s rows=%s override=%s file=%s",
            kind,
            n,
            series_id_override or "(from file)",
            path,
        )
        return n > 0

    def lookup(self, series_id: str, weekday_index: int, slot_index: int) -> dict[str, Any] | None:
        if not self._loaded:
            self.load()
        return self._index.get((str(series_id), int(weekday_index), int(slot_index)))

    def has_series(self, series_id: str) -> bool:
        if not self._loaded:
            self.load()
        sid = str(series_id)
        return any(k[0] == sid for k in self._index)

    def series_ids(self) -> list[str]:
        if not self._loaded:
            self.load()
        return sorted({k[0] for k in self._index})

    def sources(self) -> list[dict[str, Any]]:
        if not self._loaded:
            self.load()
        return list(self._sources)

    def manifest_for_series(self, series_id: str) -> dict[str, Any] | None:
        """Return the validated active Baseline manifest for one Registry series."""
        if not self._loaded:
            self.load()
        manifest = self._manifest_by_series.get(str(series_id))
        return dict(manifest) if isinstance(manifest, dict) else None

    def active_pointer_for_series(self, series_id: str) -> dict[str, Any] | None:
        """Return a copy of the validated active-artifact pointer for one series."""
        if not self._loaded:
            self.load()
        pointer = self._active_pointers.get(str(series_id))
        return dict(pointer) if isinstance(pointer, dict) else None

    def active_signature(self) -> tuple[tuple[str, str | None, int, int], ...]:
        """Fingerprint active.json (or legacy artifact) per mapped series for hot-reload."""
        items: list[tuple[str, str | None, int, int]] = []
        for series_id, folder in sorted(self.panel_map.items()):
            path = active_path(self.root, folder)
            if path.is_file():
                try:
                    st = path.stat()
                    active = read_active(self.root, folder) or {}
                    baseline_id = str(active.get("baseline_id") or "")
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    try:
                        st = path.stat()
                        baseline_id = f"invalid:{type(exc).__name__}"
                    except OSError:
                        items.append((series_id, "unreadable", 0, 0))
                        continue
                items.append((series_id, baseline_id, int(st.st_mtime_ns), int(st.st_size)))
            else:
                legacy = self.root / folder / "baseline_current.parquet"
                if legacy.is_file():
                    try:
                        st = legacy.stat()
                        items.append((series_id, "legacy", int(st.st_mtime_ns), int(st.st_size)))
                    except OSError:
                        items.append((series_id, "unreadable_legacy", 0, 0))
                else:
                    items.append((series_id, None, 0, 0))
        return tuple(items)

    def reload_if_active_changed(self, previous: tuple | None = None) -> tuple[bool, tuple]:
        """Refresh changed active baselines without discarding a last-known-good series."""
        sig = self.active_signature()
        if previous is not None and sig == previous:
            return False, sig

        candidate = BaselineStore(
            str(self.parquet_path) if self.parquet_path else None,
            str(self.csv_fallback) if self.csv_fallback else None,
            root=str(self.root),
            auto_discover=self.auto_discover,
            panel_map=self.panel_map,
        )
        candidate.load()

        # Missing baselines are valid (the Baseline rule is skipped). A present
        # but invalid replacement must retain the previous usable rows for only
        # that series, while healthy panels continue to refresh independently.
        retained_series: set[str] = set()
        if not self.panel_map and candidate._load_errors and self._index:
            log.warning("baseline refresh rejected: replacement file is invalid; retaining previous index")
            return False, sig
        for series_id, folder in self.panel_map.items():
            if series_id in candidate._active_pointers:
                continue
            pointer_file = active_path(self.root, folder)
            legacy_file = self.root / folder / "baseline_current.parquet"
            if (pointer_file.is_file() or legacy_file.is_file()) and any(
                key[0] == series_id for key in self._index
            ):
                retained_series.add(series_id)
                log.warning(
                    "baseline refresh rejected for series=%s folder=%s; keeping last-known-good index",
                    series_id, folder,
                )

        if retained_series:
            for key, row in self._index.items():
                if key[0] in retained_series and key not in candidate._index:
                    candidate._index[key] = row
            for series_id in retained_series:
                if series_id in self._active_pointers:
                    candidate._active_pointers[series_id] = self._active_pointers[series_id]
                if series_id in self._manifest_by_series:
                    candidate._manifest_by_series[series_id] = self._manifest_by_series[series_id]
            old_sources = [
                source for source in self._sources
                if str(source.get("series_id_override") or "") in retained_series
            ]
            candidate._sources = [
                source for source in candidate._sources
                if str(source.get("series_id_override") or "") not in retained_series
            ] + old_sources

        self._index = candidate._index
        self._sources = candidate._sources
        self._loaded = candidate._loaded
        self._load_errors = candidate._load_errors
        self._active_pointers = candidate._active_pointers
        self._manifest_by_series = candidate._manifest_by_series
        return True, sig

    def activate_version(self, series_id: str, baseline_id: str) -> dict:
        folder = self.panel_map.get(str(series_id))
        if not folder:
            return {"activated": False, "errors": [f"series not in panel_map: {series_id}"]}
        result = activate_baseline_version(
            self.root, folder, baseline_id, expected_series_id=str(series_id)
        )
        if result.get("activated"):
            self._loaded = False
            self.load()
        return result

    def rollback_version(self, series_id: str) -> dict:
        folder = self.panel_map.get(str(series_id))
        if not folder:
            return {"rolled_back": False, "errors": [f"series not in panel_map: {series_id}"]}
        result = rollback_baseline_version(
            self.root, folder, expected_series_id=str(series_id)
        )
        if result.get("rolled_back"):
            self._loaded = False
            self.load()
        return result

    def min_samples_for_series(self, series_id: str) -> int:
        manifest = self._manifest_by_series.get(str(series_id)) or {}
        try:
            return _manifest_min_samples_ready({
                "min_samples_ready": manifest.get("_min_samples_ready", manifest.get("min_samples_ready"))
            })
        except ValueError:
            log.warning("invalid cached min_samples_ready for series=%s; using configured default", series_id)
            return int(MIN_BASELINE_READY_SAMPLES)


    def runtime_status(self) -> dict[str, Any]:
        """Return low-cost per-series counters for the Core heartbeat file."""
        if not self._loaded:
            self.load()
        grouped: dict[str, dict[str, int]] = {}
        for (series_id, _weekday_index, _slot_index), row in self._index.items():
            item = grouped.setdefault(series_id, {
                "slots_total": 0, "ready_slots": 0,
                "insufficient_slots": 0, "total_samples": 0,
            })
            item["slots_total"] += 1
            status = str(row.get("status") or "").strip().upper()
            if status == "READY":
                item["ready_slots"] += 1
            elif status == "INSUFFICIENT":
                item["insufficient_slots"] += 1
            try:
                item["total_samples"] += int(row.get("count") or 0)
            except (TypeError, ValueError, OverflowError):
                pass
        return {
            "load_errors": int(self._load_errors),
            "indexed_series_count": len(grouped),
            "indexed_slots_total": sum(item["slots_total"] for item in grouped.values()),
            "series": grouped,
        }
    def diagnostics(self) -> dict[str, Any]:
        """Return validated in-memory index statistics consumed by Core."""
        if not self._loaded:
            self.load()

        numeric_fields = (
            "count", "median", "mad", "mean", "std", "p10", "p25",
            "p75", "p90", "iqr", "min", "max",
        )
        grouped: dict[str, dict[str, Any]] = {}
        for (series_id, weekday_index, slot_index), row in self._index.items():
            item = grouped.setdefault(series_id, {
                "slots_total": 0, "ready_slots": 0, "insufficient_slots": 0,
                "status_counts": {}, "sample_counts": [],
                "field_values": {field: [] for field in numeric_fields},
                "weekday_counts": {},
            })
            item["slots_total"] += 1
            weekday_key = str(int(weekday_index))
            item["weekday_counts"][weekday_key] = item["weekday_counts"].get(weekday_key, 0) + 1
            status = str(row.get("status") or "UNKNOWN").strip().upper()
            item["status_counts"][status] = item["status_counts"].get(status, 0) + 1
            if status == "READY":
                item["ready_slots"] += 1
            elif status == "INSUFFICIENT":
                item["insufficient_slots"] += 1
            sample_count = row.get("count")
            if sample_count is not None:
                try:
                    item["sample_counts"].append(int(sample_count))
                except (TypeError, ValueError, OverflowError):
                    pass
            for field in numeric_fields:
                value = row.get(field)
                if value is None:
                    continue
                try:
                    number = float(value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(number):
                    item["field_values"][field].append(number)

        def summarize(values: list[float]) -> dict[str, float | None]:
            if not values:
                return {"min": None, "median": None, "mean": None, "max": None}
            ordered = sorted(values)
            n = len(ordered)
            middle = n // 2
            median = ordered[middle] if n % 2 else (ordered[middle - 1] / 2.0 + ordered[middle] / 2.0)
            return {
                "min": ordered[0], "median": median,
                "mean": sum(ordered) / n, "max": ordered[-1],
            }

        # Baseline rows always represent the fixed 2-minute decision grid
        # (7 × 720 slots). Source cadence is kept as separate provenance; using
        # it as the denominator here made 5-minute sources appear >100% covered
        # and silently clipped that to 100%.
        source_intervals: dict[str, int] = {}
        for series_id in grouped:
            manifest = self._manifest_by_series.get(series_id) or {}
            quality = manifest.get("quality_summary") if isinstance(manifest.get("quality_summary"), dict) else {}
            raw_interval = quality.get("source_interval_seconds") or manifest.get("source_interval_seconds")
            if isinstance(raw_interval, bool):
                continue
            try:
                interval_number = float(raw_interval)
                interval = int(interval_number)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(interval_number) and interval_number == interval and interval > 0:
                source_intervals[series_id] = interval

        missing_intervals = set(grouped) - set(source_intervals)
        if missing_intervals:
            try:
                from core.catalog import build_series_catalog
                from core.config import load_core_config
                catalog = build_series_catalog(load_core_config())
                for series_id in missing_intervals:
                    metadata = catalog.get(series_id) or {}
                    interval = metadata.get("source_interval_seconds")
                    if isinstance(interval, int) and not isinstance(interval, bool) and interval > 0:
                        source_intervals[series_id] = interval
            except Exception as exc:
                log.warning("could not resolve legacy Baseline cadence from Collector Registry: %s", exc)

        series: dict[str, dict[str, Any]] = {}
        for series_id, item in grouped.items():
            counts = sorted(item.pop("sample_counts"))
            field_values = item.pop("field_values")
            interval = source_intervals.get(series_id, 120)
            item["source_interval_seconds"] = interval
            item["expected_slots_per_day"] = 720
            item["expected_slots"] = 7 * 720
            item["missing_slots"] = max(0, item["expected_slots"] - item["slots_total"])
            item["slot_coverage_pct"] = round(
                min(1.0, item["slots_total"] / item["expected_slots"]) * 100, 2
            )
            manifest = self._manifest_by_series.get(series_id) or {}
            quality = manifest.get("quality_summary") if isinstance(manifest.get("quality_summary"), dict) else {}
            item["selected_period"] = manifest.get("selected_period")
            item["value_transform"] = manifest.get("value_transform")
            item["window_requested_days"] = manifest.get("window_requested_days")
            item["window_effective_days"] = manifest.get("window_effective_days")
            item["window_coverage_warning"] = bool(manifest.get("window_coverage_warning"))
            item["window_effective_sample_coverage_ratio"] = manifest.get(
                "window_effective_sample_coverage_ratio"
            )
            item["source_slot_coverage_pct"] = (
                round(float(quality.get("source_slot_coverage_ratio")) * 100, 2)
                if isinstance(quality.get("source_slot_coverage_ratio"), (int, float))
                else None
            )
            item["cycle_count_median"] = quality.get("cycle_count_median")
            item["ready_coverage_pct"] = round(
                min(1.0, item["ready_slots"] / item["expected_slots"]) * 100, 2
            )
            item["total_samples"] = sum(counts)
            item["sample_count_min"] = counts[0] if counts else None
            if counts:
                middle = len(counts) // 2
                item["sample_count_median"] = counts[middle] if len(counts) % 2 else (counts[middle - 1] + counts[middle]) / 2
            else:
                item["sample_count_median"] = None
            item["sample_count_max"] = counts[-1] if counts else None
            item["field_aggregates"] = {field: summarize(values) for field, values in field_values.items()}
            series[series_id] = item

        return {
            "loaded": self._loaded,
            "load_errors": int(self._load_errors),
            "indexed_series_count": len(series),
            "indexed_slots_total": sum(int(item.get("slots_total") or 0) for item in series.values()),
            "series": series,
            "sources": self.sources(),
        }


def decision_fields(row: dict) -> dict:
    """C1.4.2: Core decision path only reads count/median/status (+ keys)."""
    if not row:
        return {}
    out = {}
    for key in ("series_id", "weekday_index", "slot_index", "count", "median", "status", "baseline_id"):
        if key in row:
            out[key] = row[key]
    return out
