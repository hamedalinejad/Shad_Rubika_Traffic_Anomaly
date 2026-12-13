#!/usr/bin/env python3
"""Read-only diagnosis of unresolved Formula V4 initial-backfill chunks.

This utility reads the existing SQLite stores and issues read-only Grafana
queries for unresolved initial-history chunks. It never writes to SQLite,
metadata, chunk ledgers, or Grafana.
Run from the project root:
    python diagnose_collector_v4_source_gaps.py
"""
from __future__ import annotations

import json
import math
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from collector.extract import extract_points  # noqa: E402
from collector_v4.collector import _body, _chunk_ranges, _client, load_registry  # noqa: E402
from collector_v4.storage import GraphStore  # noqa: E402

GRID_MS = 120_000
GRID_PHASE_MS = 60_000
DAY_MS = 86_400_000


def utc_text(value_ms: int | None) -> str:
    if value_ms is None:
        return "n/a"
    return datetime.fromtimestamp(value_ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def expected_slots(start_ms: int, end_ms: int) -> list[int]:
    delta = int(start_ms) - GRID_PHASE_MS
    quotient, remainder = divmod(delta, GRID_MS)
    if remainder:
        quotient += 1
    first = quotient * GRID_MS + GRID_PHASE_MS
    return list(range(first, int(end_ms), GRID_MS))


def read_only_connection(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"SQLite file not found: {path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.execute("PRAGMA query_only=ON")
    return conn


def local_range_audit(store: GraphStore, start_ms: int, end_ms: int) -> dict[str, Any]:
    timestamps: set[int] = set()
    raw_rows = 0
    quality_counts: dict[str, int] = {}
    conflict_timestamps: set[int] = set()
    for path in (store.hot_path, store.cold_path):
        if not path.is_file():
            continue
        conn = read_only_connection(path)
        try:
            rows = conn.execute(
                """SELECT timestamp_ms,COALESCE(grid_status,'unknown')
                   FROM raw_points WHERE timestamp_ms>=? AND timestamp_ms<?""",
                (int(start_ms), int(end_ms)),
            ).fetchall()
            raw_rows += len(rows)
            for timestamp_ms, quality in rows:
                quality_counts[str(quality)] = quality_counts.get(str(quality), 0) + 1
            eligible_rows = conn.execute(
                """SELECT timestamp_ms FROM raw_points
                   WHERE timestamp_ms>=? AND timestamp_ms<?
                     AND grid_status NOT IN ('stale','future_timestamp','conflict','interpolated','invalid')
                     AND NOT EXISTS (
                       SELECT 1 FROM conflicts c WHERE c.timestamp_ms=raw_points.timestamp_ms
                     )""",
                (int(start_ms), int(end_ms)),
            ).fetchall()
            timestamps.update(int(row[0]) for row in eligible_rows)
            conflict_timestamps.update(
                int(row[0]) for row in conn.execute(
                    "SELECT DISTINCT timestamp_ms FROM conflicts WHERE timestamp_ms>=? AND timestamp_ms<?",
                    (int(start_ms), int(end_ms)),
                )
            )
        finally:
            conn.close()

    slots = expected_slots(start_ms, end_ms)
    valid_slots = set(slots)
    observed: set[int] = set()
    for timestamp_ms in timestamps:
        delta = timestamp_ms - GRID_PHASE_MS
        quotient, remainder = divmod(delta, GRID_MS)
        if remainder > GRID_MS // 2:
            quotient += 1
        slot = quotient * GRID_MS + GRID_PHASE_MS
        if slot in valid_slots:
            observed.add(slot)
    expected = len(slots)
    return {
        "raw_rows": raw_rows,
        "eligible_timestamps": len(timestamps),
        "quality_counts": quality_counts,
        "conflict_timestamps": len(conflict_timestamps),
        "expected_slots": expected,
        "observed_slots": len(observed),
        "missing_slots": max(0, expected - len(observed)),
        "coverage": (len(observed) / expected) if expected else 1.0,
        "first": min(timestamps) if timestamps else None,
        "last": max(timestamps) if timestamps else None,
    }


def query_source(client, graph: dict[str, Any], start_ms: int, end_ms: int) -> tuple[list, str | None]:
    expected = max(1, len(expected_slots(start_ms, end_ms)))
    max_points = max(2_000, min(1_000_000, int(math.ceil(expected * 1.5))))
    try:
        payload = client.query(_body(graph, start_ms, end_ms, max_points))
        points = extract_points(
            payload,
            ["time", "clock*1000", "Time"],
            [graph["value_alias"], "value", "Value"],
            preserve_raw_values=True,
        )
        return points, None
    except Exception as exc:  # diagnostic output must retain exact source error type/message
        return [], f"{type(exc).__name__}: {exc}"


def coverage_for_points(start_ms: int, end_ms: int, points: list[tuple[int, Any]]) -> tuple[int, int, float]:
    slots = set(expected_slots(start_ms, end_ms))
    observed: set[int] = set()
    for raw_ts, _value in points:
        ts = int(raw_ts)
        delta = ts - GRID_PHASE_MS
        quotient, remainder = divmod(delta, GRID_MS)
        if remainder > GRID_MS // 2:
            quotient += 1
        slot = quotient * GRID_MS + GRID_PHASE_MS
        if slot in slots:
            observed.add(slot)
    expected = len(slots)
    return expected, len(observed), (len(observed) / expected if expected else 1.0)


def print_probe(label: str, start_ms: int, end_ms: int, points: list, error: str | None) -> None:
    if error:
        print(f"    {label}: SOURCE_ERROR={error}")
        return
    expected, observed, ratio = coverage_for_points(start_ms, end_ms, points)
    first = min((int(point[0]) for point in points), default=None)
    last = max((int(point[0]) for point in points), default=None)
    print(
        f"    {label}: rows={len(points)} grid={observed}/{expected} "
        f"coverage={ratio:.2%} first={utc_text(first)} last={utc_text(last)}"
    )


def main() -> int:
    try:
        cfg = load_registry()
    except Exception as exc:
        print(f"CONFIG_ERROR: {type(exc).__name__}: {exc}")
        return 2

    selected_graphs = cfg.get("graphs") or []
    print("Formula V4 Initial Backfill source-gap diagnosis (READ ONLY)")
    print("No SQLite, metadata, chunk ledger, or Grafana data will be modified.")
    print(f"Project: {PROJECT_ROOT}")

    clients: dict[str, Any] = {}
    overall_unresolved = 0
    for graph in selected_graphs:
        graph_id = str(graph.get("graph_id") or "")
        series_id = str(graph.get("series_id") or graph_id)
        store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)), initialize=False)
        print(f"\n=== {series_id} ({graph_id}; itemid={graph.get('itemid')}) ===")
        if not store.metadata_path.is_file() or not store.hot_path.is_file():
            print("LOCAL_STORE_ERROR: metadata.json or Hot SQLite is missing; no repair attempted.")
            continue

        try:
            metadata = json.loads(store.metadata_path.read_text(encoding="utf-8-sig"))
            initial = metadata.get("initial_collection") or {}
            start_ms = int(initial["requested_from_ms"])
            end_ms = int(initial["requested_to_ms"])
            chunk_days = max(1, int(initial.get("chunk_days") or cfg.get("chunk_days", 5)))
        except Exception as exc:
            print(f"METADATA_ERROR: {type(exc).__name__}: {exc}")
            continue

        ranges = _chunk_ranges(start_ms, end_ms, chunk_days)
        unresolved: list[tuple[int, int, tuple | None]] = []
        successful: list[tuple[int, int]] = []
        try:
            conn = read_only_connection(store.hot_path)
            try:
                for chunk_start, chunk_end in ranges:
                    row = conn.execute(
                        """SELECT status,attempts,points_received,points_inserted,points_existing,
                                  expected_points,missing_points,last_error,updated_at_utc
                           FROM collection_chunks
                           WHERE start_ms=? AND end_ms=? AND historical_backfill=1""",
                        (chunk_start, chunk_end),
                    ).fetchone()
                    if row and str(row[0]).casefold() == "success":
                        successful.append((chunk_start, chunk_end))
                    else:
                        unresolved.append((chunk_start, chunk_end, row))
            finally:
                conn.close()
        except Exception as exc:
            print(f"LEDGER_ERROR: {type(exc).__name__}: {exc}")
            continue

        print(
            f"Initial range: {utc_text(start_ms)} -> {utc_text(end_ms)}; "
            f"chunk_days={chunk_days}; chunks={len(ranges)}; "
            f"success={len(successful)}; unresolved={len(unresolved)}"
        )
        overall_unresolved += len(unresolved)

        if graph_id not in clients:
            try:
                clients[graph_id] = _client(cfg)
            except Exception as exc:
                clients[graph_id] = exc
        client = clients[graph_id]
        if isinstance(client, Exception):
            print(f"GRAFANA_CLIENT_ERROR: {type(client).__name__}: {client}")
            client = None

        # One successful ledger chunk is queried as a control to verify that
        # the configured Grafana datasource and item mapping work at all.
        if client is not None and successful:
            control_start, control_end = max(successful, key=lambda pair: pair[1] - pair[0])
            points, error = query_source(client, graph, control_start, control_end)
            print_probe("CONTROL successful-ledger-range", control_start, control_end, points, error)

        for chunk_start, chunk_end, row in unresolved:
            status = str(row[0]).casefold() if row else "missing"
            attempts = int(row[1] or 0) if row else 0
            local = local_range_audit(store, chunk_start, chunk_end)
            print(
                f"\n  CHUNK {utc_text(chunk_start)} -> {utc_text(chunk_end)} "
                f"status={status} attempts={attempts} "
                f"ledger_received={int(row[2] or 0) if row else 0} "
                f"ledger_inserted={int(row[3] or 0) if row else 0} "
                f"ledger_existing={int(row[4] or 0) if row else 0}"
            )
            print(
                f"    LOCAL: rows={local['raw_rows']} eligible={local['eligible_timestamps']} "
                f"grid={local['observed_slots']}/{local['expected_slots']} "
                f"coverage={local['coverage']:.2%} first={utc_text(local['first'])} "
                f"last={utc_text(local['last'])} quality={local['quality_counts']} "
                f"conflicts={local['conflict_timestamps']}"
            )
            if row and row[7]:
                print(f"    LAST_ERROR: {str(row[7])[:800]}")
            if client is None:
                continue

            points, error = query_source(client, graph, chunk_start, chunk_end)
            print_probe("GRAFANA full chunk", chunk_start, chunk_end, points, error)

            # Always probe one-day slices for an unresolved 5-day chunk. This
            # distinguishes a large-range/query issue from real source gaps.
            cursor = chunk_start
            day_index = 1
            while cursor < chunk_end:
                slice_end = min(chunk_end, cursor + DAY_MS)
                day_points, day_error = query_source(client, graph, cursor, slice_end)
                print_probe(f"GRAFANA day {day_index}", cursor, slice_end, day_points, day_error)
                cursor = slice_end
                day_index += 1

    print(f"\nSUMMARY: unresolved_initial_chunks={overall_unresolved}")
    print("Interpretation:")
    print("- CONTROL has rows, failed chunk and all day slices have zero rows: likely source retention or a real source-data gap.")
    print("- Full chunk is empty but day slices contain rows: large-range Grafana query issue; split-fetch recovery is appropriate.")
    print("- Grafana day slices have rows but LOCAL coverage is low: inspect insertion/quality classification and SQLite storage path.")
    print("- Both graphs show the same empty dates: investigate common Zabbix history retention/housekeeping or upstream collection outage.")
    print("Do not run --retry-exhausted until this report identifies which case applies.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
