"""Processor contracts for expandable Core pipelines."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class CycleContext:
    """Shared bag for one worker cycle — processors may read/write stats."""

    cfg: dict[str, Any]
    stats: dict[str, Any] = field(default_factory=dict)
    now_ms: int = 0


class PointProcessor(Protocol):
    """Process a single bus point for one series (optional extension)."""

    name: str

    def process(
        self,
        point: dict[str, Any],
        series_meta: dict[str, Any],
        ctx: CycleContext,
    ) -> dict[str, Any]:
        ...
