"""Read-only audit of retained Shad/Rubika Collector V4 history.

Run from the project root:
    python scripts/diagnose_shad_rubika_history.py

This script never creates, modifies, or deletes Collector data.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
TEHRAN = ZoneInfo("Asia/Tehran")
SERIES = (
    ("SHAD_RUBIKA_SESSIONS", "shad_rubika_sessions"),
    ("SHAD_RUBIKA_TRAFFIC", "shad_rubika_traffic"),
)
DAY_MS = 86_400_000


def local_time(value: int | None) -> str:
    if value is None:
        return "—"
    return datetime.fromtimestamp(value / 1000, timezone.utc).astimezone(TEHRAN).isoformat(timespec="seconds")


def inspect_database(path: Path, now_ms: int) -> dict:
    if not path.is_file():
        return {"path": str(path), "exists": False}
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(raw_points)")}
        if "timestamp_ms" not in columns:
            return {"path": str(path), "exists": True, "error": "raw_points.timestamp_ms is missing"}
        stats = conn.execute(
            "SELECT COUNT(*) AS rows, MIN(timestamp_ms) AS first_ms, MAX(timestamp_ms) AS last_ms FROM raw_points"
        ).fetchone()
        quality = {}
        if "grid_status" in columns:
            quality = {
                str(row[0] or "unknown"): int(row[1])
                for row in conn.execute("SELECT grid_status, COUNT(*) FROM raw_points GROUP BY grid_status")
            }
        windows = {}
        for label, days in (("6h", 0.25), ("24h", 1), ("7d", 7), ("30d", 30), ("91d", 91)):
            cutoff = now_ms - int(days * DAY_MS)
            windows[label] = int(conn.execute(
                "SELECT COUNT(*) FROM raw_points WHERE timestamp_ms>=? AND timestamp_ms<=?",
                (cutoff, now_ms + 120_000),
            ).fetchone()[0])
        result = {
            "path": str(path),
            "exists": True,
            "size_bytes": path.stat().st_size,
            "rows": int(stats["rows"]),
            "first_timestamp_ms": int(stats["first_ms"]) if stats["first_ms"] is not None else None,
            "last_timestamp_ms": int(stats["last_ms"]) if stats["last_ms"] is not None else None,
            "first_tehran": local_time(int(stats["first_ms"])) if stats["first_ms"] is not None else "—",
            "last_tehran": local_time(int(stats["last_ms"])) if stats["last_ms"] is not None else "—",
            "rows_in_recent_windows": windows,
            "quality_counts": quality,
        }
        conn.close()
        return result
    except (OSError, sqlite3.Error) as exc:
        return {"path": str(path), "exists": True, "error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    print("SHAD / RUBIKA COLLECTOR V4 — READ-ONLY HISTORY AUDIT")
    print(f"Project root: {ROOT}")
    print(f"Audit time (Tehran): {local_time(now_ms)}")
    all_ok = True
    for series_id, graph_id in SERIES:
        print(f"\n[{series_id}]")
        graph_root = ROOT / "data" / "graphs" / graph_id
        stores = [
            graph_root / "hot" / f"{graph_id}_hot.sqlite",
            graph_root / "cold" / f"{graph_id}_cold.sqlite",
        ]
        total_rows = 0
        first_values: list[int] = []
        last_values: list[int] = []
        for path in stores:
            item = inspect_database(path, now_ms)
            print(json.dumps(item, ensure_ascii=False, indent=2))
            if not item.get("exists") or item.get("error"):
                all_ok = False
            total_rows += int(item.get("rows") or 0)
            if item.get("first_timestamp_ms") is not None:
                first_values.append(int(item["first_timestamp_ms"]))
            if item.get("last_timestamp_ms") is not None:
                last_values.append(int(item["last_timestamp_ms"]))
        print("COMBINED HOT + COLD:")
        print(f"  rows: {total_rows:,}")
        print(f"  first stored sample (Tehran): {local_time(min(first_values) if first_values else None)}")
        print(f"  last stored sample (Tehran):  {local_time(max(last_values) if last_values else None)}")
        print(f"  older than 24h exists: {'YES' if first_values and min(first_values) < now_ms - DAY_MS else 'NO'}")
        print(f"  older than 7d exists:  {'YES' if first_values and min(first_values) < now_ms - 7 * DAY_MS else 'NO'}")
    print("\nThis audit is read-only. No Collector or Baseline files were changed.")
    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
