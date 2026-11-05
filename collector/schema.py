"""
RawPoint contract between Collector and Core (docs-new/PROJECT_DOCUMENTATION.md §4.1).

Canonical field names (one meaning each):
  series_id
  source_timestamp_ms   — exact source sample time (ms)
  value_raw             — exact numeric sample (no unit conversion)
  collected_at_utc
  source_lag_seconds
  query_identity        — stable query/path identity when known
  query_hash            — optional content hash
  grid_status           — on_grid | off_grid | unknown
  schema_version

Compatibility aliases (same meaning, never a second concept):
  timestamp_ms  == source_timestamp_ms
  value         == value_raw
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
import math
from datetime import datetime, timezone
from typing import Any, Optional

SCHEMA_VERSION = 4

# Explicit legacy → canonical mapping for readers of older rows / dicts.
FIELD_ALIASES = {
    "timestamp_ms": "source_timestamp_ms",
    "value": "value_raw",
    "original_timestamp_ms": "source_timestamp_ms",  # historical rename; not a second clock
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _coerce_number(value: Any, *, field: str) -> float:
    if value is None:
        raise ValueError(f"{field} is required")
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric, got boolean")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be numeric, got {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field} must be finite")
    return number


@dataclass
class TrafficPoint:
    """Exact raw source point accepted into the Point Bus (canonical RawPoint fields)."""

    series_id: str
    source_timestamp_ms: int
    value_raw: float
    source: str = "collector"
    collected_at_utc: str = ""
    source_lag_seconds: Optional[float] = None
    query_identity: str = ""
    query_hash: str = ""
    grid_status: str = "on_grid"
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        self.series_id = str(self.series_id or "").strip()
        if not self.series_id:
            raise ValueError("series_id is required")
        if isinstance(self.source_timestamp_ms, bool):
            raise ValueError("source_timestamp_ms must be an integer")
        try:
            timestamp = Decimal(str(self.source_timestamp_ms))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("source_timestamp_ms must be an integer") from exc
        if not timestamp.is_finite() or timestamp != timestamp.to_integral_value():
            raise ValueError("source_timestamp_ms must be a finite integer")
        self.source_timestamp_ms = int(timestamp)
        if self.source_timestamp_ms <= 0:
            raise ValueError("source_timestamp_ms must be positive")
        if self.source_timestamp_ms > 9_223_372_036_854_775_807:
            raise ValueError("source_timestamp_ms exceeds the SQLite signed 64-bit range")
        self.value_raw = _coerce_number(self.value_raw, field="value_raw")
        if not self.collected_at_utc:
            self.collected_at_utc = _utc_now()
        else:
            text = str(self.collected_at_utc).strip()
            normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            try:
                collected_at = datetime.fromisoformat(normalized)
            except ValueError as exc:
                raise ValueError("collected_at_utc must be an ISO-8601 datetime") from exc
            if collected_at.tzinfo is None:
                collected_at = collected_at.replace(tzinfo=timezone.utc)
            self.collected_at_utc = collected_at.astimezone(timezone.utc).isoformat(
                timespec="milliseconds"
            ).replace("+00:00", "Z")
        if self.source_lag_seconds is not None:
            if isinstance(self.source_lag_seconds, bool):
                raise ValueError("source_lag_seconds must be numeric, got boolean")
            try:
                lag = float(self.source_lag_seconds)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("source_lag_seconds must be numeric") from exc
            if not math.isfinite(lag):
                raise ValueError("source_lag_seconds must be finite")
            self.source_lag_seconds = lag
        self.query_identity = str(self.query_identity or "")
        self.query_hash = str(self.query_hash or "")
        status = str(self.grid_status or "unknown").strip().lower()
        if status not in {"on_grid", "off_grid", "unknown"}:
            status = "unknown"
        self.grid_status = status
        raw_schema_version = (
            SCHEMA_VERSION
            if self.schema_version is None or self.schema_version == ""
            else self.schema_version
        )
        if isinstance(raw_schema_version, bool):
            raise ValueError("schema_version must be a positive integer")
        try:
            schema_number = Decimal(str(raw_schema_version))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("schema_version must be a positive integer") from exc
        if (
            not schema_number.is_finite()
            or schema_number != schema_number.to_integral_value()
            or schema_number < 1
        ):
            raise ValueError("schema_version must be a positive integer")
        self.schema_version = int(schema_number)
        self.source = str(self.source or "collector")

    # --- compatibility properties (aliases, not second clocks/values) ---
    @property
    def timestamp_ms(self) -> int:
        return int(self.source_timestamp_ms)

    @property
    def value(self) -> float:
        return float(self.value_raw)

    def to_dict(self) -> dict[str, Any]:
        """Canonical dict plus compatibility aliases for transitional writers."""
        d = {
            "series_id": self.series_id,
            "source_timestamp_ms": int(self.source_timestamp_ms),
            "timestamp_ms": int(self.source_timestamp_ms),  # alias
            "value_raw": self.value_raw,
            "value": self.value_raw,  # alias
            "source": self.source,
            "collected_at_utc": self.collected_at_utc,
            "source_lag_seconds": self.source_lag_seconds,
            "query_identity": self.query_identity,
            "query_hash": self.query_hash,
            "grid_status": self.grid_status,
            "schema_version": int(self.schema_version),
        }
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrafficPoint":
        if not isinstance(data, dict):
            raise ValueError("TrafficPoint.from_dict expects a dict")
        # Resolve canonical fields; aliases never override an explicit canonical key.
        ts = data.get("source_timestamp_ms", data.get("timestamp_ms"))
        if ts is None and data.get("original_timestamp_ms") is not None:
            ts = data.get("original_timestamp_ms")
        val = data.get("value_raw", data.get("value"))
        return cls(
            series_id=str(data.get("series_id") or ""),
            source_timestamp_ms=ts,
            value_raw=_coerce_number(val, field="value_raw"),
            source=str(data.get("source") or "collector"),
            collected_at_utc=str(data.get("collected_at_utc") or ""),
            source_lag_seconds=data.get("source_lag_seconds"),
            query_identity=str(data.get("query_identity") or data.get("source") or ""),
            query_hash=str(data.get("query_hash") or ""),
            grid_status=str(data.get("grid_status") or ("on_grid" if not data.get("snapped") else "unknown")),
            schema_version=(
                SCHEMA_VERSION
                if data.get("schema_version") is None or data.get("schema_version") == ""
                else data.get("schema_version")
            ),
        )


# Public alias name used in docs-new contracts.
RawPoint = TrafficPoint
