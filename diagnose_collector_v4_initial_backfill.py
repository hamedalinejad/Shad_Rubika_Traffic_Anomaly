#!/usr/bin/env python
"""Read-only diagnostic for Collector V4 initial-backfill readiness.

Run from the project root:
    python diagnose_collector_v4_initial_backfill.py

The report contains collection metadata and chunk-ledger errors only. It does
not print telemetry values, Grafana credentials, or query payloads, and it does
not modify SQLite databases or metadata files.
"""
from __future__ import annotations

import json
from pathlib import Path

from collector_v4.baseline_source import load_v4_registry, read_initial_backfill_health


def main() -> int:
    root = Path(__file__).resolve().parent
    required = ("SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS")
    registry = load_v4_registry(root)
    report = {
        "project_root": str(root),
        "read_only": True,
        "series": {},
    }
    failed = False
    for series_id in required:
        graph = registry.get(series_id)
        if graph is None:
            report["series"][series_id] = {"ready": False, "error": "Series is not registered."}
            failed = True
            continue
        try:
            health = read_initial_backfill_health(graph, project_root=root)
            report["series"][series_id] = health
            failed = failed or not bool(health.get("ready"))
        except Exception as exc:
            report["series"][series_id] = {
                "ready": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
            failed = True
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
