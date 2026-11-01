"""
Point contract between Collector and Core.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any, Optional


SCHEMA_VERSION = 3


@dataclass
class TrafficPoint:
    series_id: str
    timestamp_ms: int
    value: int
    source: str = "collector"
    collected_at_utc: str = ""
    source_lag_seconds: Optional[float] = None
    original_timestamp_ms: Optional[int] = None
    snapped: bool = False

    def __post_init__(self) -> None:
        if not self.collected_at_utc:
            self.collected_at_utc = datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        self.timestamp_ms = int(self.timestamp_ms)
        self.value = int(self.value)
        if self.source_lag_seconds is not None:
            self.source_lag_seconds = float(self.source_lag_seconds)
        if self.original_timestamp_ms is not None:
            self.original_timestamp_ms = int(self.original_timestamp_ms)
        if not self.series_id:
            raise ValueError("series_id is required")
        if self.timestamp_ms <= 0:
            raise ValueError("timestamp_ms must be positive")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["schema_version"] = SCHEMA_VERSION
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrafficPoint":
        return cls(
            series_id=str(data["series_id"]),
            timestamp_ms=int(data["timestamp_ms"]),
            value=int(data["value"]),
            source=str(data.get("source") or "collector"),
            collected_at_utc=str(data.get("collected_at_utc") or ""),
            source_lag_seconds=(float(data["source_lag_seconds"]) if data.get("source_lag_seconds") is not None else None),
            original_timestamp_ms=(
                int(data["original_timestamp_ms"])
                if data.get("original_timestamp_ms") is not None
                else None
            ),
            snapped=bool(data.get("snapped") or False),
        )
