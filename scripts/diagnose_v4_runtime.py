"""Read-only health probe for the two operational Shad/Rubika Formula V4 graphs.

Checks the same SQLite reader used by the dashboard and, optionally, performs
one bounded Grafana query per graph. It never writes telemetry or changes
Collector/Formula state.

Usage:
  bin\\Python\\python.exe scripts\\diagnose_v4_runtime.py
  bin\\Python\\python.exe scripts\\diagnose_v4_runtime.py --grafana
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.extract import extract_points
from collector.grafana_client import GrafanaClient
from collector_v4 import collector
from collector_v4.baseline_source import load_v4_registry, read_graph_points
from collector_v4.storage import GraphStore

REQUIRED = ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC")


def _print_sqlite(graph: dict, now_ms: int) -> bool:
    series_id = str(graph["series_id"])
    store = GraphStore(graph, root=ROOT / "data" / "graphs", initialize=False)
    print(f"\n[{series_id}] SQLite")
    print(f"  Hot : {store.hot_path}")
    print(f"  Cold: {store.cold_path}")
    for label, path in (("Hot", store.hot_path), ("Cold", store.cold_path)):
        print(f"  {label} file probe:")
        try:
            stat = path.stat()
            print(
                f"    exists=True size={stat.st_size} bytes "
                f"read_access={os.access(path, os.R_OK)} "
                f"directory_access={os.access(path.parent, os.R_OK | os.X_OK)}"
            )
            with path.open("rb") as handle:
                header = handle.read(16)
            print(f"    raw_open=OK header={header!r}")
        except OSError as exc:
            print(
                f"    raw_open=FAILED type={type(exc).__name__} "
                f"errno={getattr(exc, 'errno', None)} "
                f"winerror={getattr(exc, 'winerror', None)} detail={exc}"
            )
        try:
            uri = path.resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=5)
            try:
                connection.execute("PRAGMA query_only=ON")
                count = connection.execute(
                    "SELECT COUNT(*) FROM raw_points WHERE timestamp_ms>=?",
                    (now_ms - 30 * 60_000,),
                ).fetchone()[0]
                print(f"    sqlite_read_only=OK rows_last_30m={count}")
            finally:
                connection.close()
        except Exception as exc:
            print(
                f"    sqlite_read_only=FAILED type={type(exc).__name__} "
                f"errno={getattr(exc, 'errno', None)} "
                f"winerror={getattr(exc, 'winerror', None)} detail={exc}"
            )
    try:
        rows, audit = read_graph_points(
            graph,
            project_root=ROOT,
            lower_ms=now_ms - 30 * 60_000,
            upper_ms=now_ms,
            now_ms=now_ms,
        )
        print("  READ: OK")
        print(f"  Eligible rows (last 30m): {len(rows)}")
        print(f"  Hot/Cold rows: {audit.get('read_counts', {})}")
        print(f"  Latest eligible timestamp: {audit.get('source_timestamp_max_ms')}")
        print(f"  Coverage (requested window): {audit.get('requested_window_slot_coverage_ratio')}")
        print(f"  Data version: {audit.get('data_version_id')}")
        return True
    except Exception as exc:
        print(f"  READ: FAILED · {type(exc).__name__}: {exc}")
        return False


def _print_grafana(cfg: dict, graph: dict, now_ms: int) -> bool:
    series_id = str(graph["series_id"])
    start_ms = now_ms - 30 * 60_000
    print(f"\n[{series_id}] Grafana source")
    print(f"  Item ID: {graph.get('itemid')}")
    print(f"  Query alias: {graph.get('value_alias')}")
    try:
        client_cfg = {**cfg, "timeout_seconds": min(10, int(cfg.get("timeout_seconds", 10)))}
        client = GrafanaClient.from_endpoint({
            **client_cfg,
            "_endpoint_name": client_cfg.get("endpoint", "main"),
        })
        payload = client.query(collector._body(graph, start_ms, now_ms, 2_000))
        points = extract_points(
            payload,
            ["time", "clock*1000", "Time"],
            [graph["value_alias"], "value", "Value"],
            preserve_raw_values=True,
        )
        print("  QUERY: OK")
        print(f"  Returned points (last 30m): {len(points)}")
        if points:
            print(f"  First timestamp: {points[0][0]}")
            print(f"  Latest timestamp: {points[-1][0]}")
            print(f"  Latest raw value: {points[-1][1]}")
        return bool(points)
    except Exception as exc:
        print(f"  QUERY: FAILED · {type(exc).__name__}: {exc}")
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Collector V4 storage/source diagnostic")
    parser.add_argument(
        "--grafana", action="store_true",
        help="also issue one read-only, 30-minute Grafana query per graph",
    )
    args = parser.parse_args()

    cfg = collector.load_registry()
    registry = load_v4_registry(ROOT)
    now_ms = int(time.time() * 1000)
    print("Formula V4 Shad/Rubika diagnostic · read-only")
    print(f"Project: {ROOT}")
    print(f"Window : 30 minutes · {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_ms / 1000))}")
    print("No SQLite telemetry, metadata, chunks, checkpoints or Baselines will be modified.")

    overall_ok = True
    for series_id in REQUIRED:
        graph = registry.get(series_id)
        if not graph:
            print(f"\n[{series_id}] REGISTRY: MISSING")
            overall_ok = False
            continue
        sqlite_ok = _print_sqlite(graph, now_ms)
        overall_ok = sqlite_ok and overall_ok
        if args.grafana:
            grafana_ok = _print_grafana(cfg, graph, now_ms)
            overall_ok = grafana_ok and overall_ok

    print("\nRESULT: " + ("PASS" if overall_ok else "CHECK FAILED COMPONENTS ABOVE"))
    return 0 if overall_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
