"""Initial, incremental and recovery collection for Formula V4 graph stores."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Make direct execution independent of the caller's current working directory.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from collector.grafana_client import GrafanaClient, GrafanaClientError
from collector.extract import extract_points, EmptyResultError
from collector_v4.storage import GraphStore, ROOT

CONFIG = Path(__file__).with_name("registry.json")
# A one-hour-or-longer empty historical response is treated as incomplete, not complete history.
_EMPTY_MULTI_HOUR_RETRY_THRESHOLD_MS = 60 * 60 * 1000
# A five-day Grafana query can be empty/truncated even when smaller ranges work.
# Probe empty historical ranges in daily slices before declaring a source gap.
_EMPTY_HISTORICAL_SPLIT_THRESHOLD_MS = 24 * 60 * 60 * 1000

# Schema initialization is process-scoped; the per-graph collector lock serializes
# first initialization across workers/processes.
_INITIALIZED_GRAPH_IDS: set[str] = set()


def load_registry():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError("Formula V4 registry must be a JSON object.")
    graphs = cfg.get("graphs")
    if not isinstance(graphs, list) or not graphs:
        raise ValueError("Formula V4 registry must contain at least one graph.")
    seen_graphs, seen_series = set(), set()
    root = ROOT.resolve()
    for graph in graphs:
        if not isinstance(graph, dict):
            raise ValueError("Every Formula V4 graph entry must be an object.")
        graph_id = str(graph.get("graph_id") or "")
        series_id = str(graph.get("series_id") or "")
        itemid = str(graph.get("itemid") or "")
        if graph_id in seen_graphs or not re.fullmatch(r"[A-Za-z0-9_-]+", graph_id):
            raise ValueError(f"Duplicate or unsafe graph id: {graph_id}")
        if series_id in seen_series or not re.fullmatch(r"[A-Za-z0-9_-]+", series_id):
            raise ValueError(f"Duplicate or unsafe series id: {series_id}")
        if not re.fullmatch(r"[0-9]+", itemid):
            raise ValueError(f"{graph_id}: itemid must contain digits only.")
        if not str(graph.get("value_alias") or "").strip():
            raise ValueError(f"{graph_id}: value_alias is required.")
        query_file = str(graph.get("query_file") or "")
        query_path = (root / query_file).resolve()
        if root not in query_path.parents or not query_path.is_file():
            raise ValueError(f"{graph_id}: query_file is missing or outside the project root.")
        graph["itemid"] = itemid
        seen_graphs.add(graph_id)
        seen_series.add(series_id)
    return cfg


def validate_registry(cfg=None):
    """Validate every V4 source query without contacting Grafana."""
    cfg = cfg or load_registry()
    validated = []
    for graph in cfg["graphs"]:
        _body(graph, 0, 120_000, 2_000)
        validated.append({
            "graph_id": graph["graph_id"],
            "series_id": graph["series_id"],
            "itemid": graph["itemid"],
            "query_file": graph["query_file"],
        })
    return validated


def _client(cfg):
    return GrafanaClient.from_endpoint({**cfg, "_endpoint_name": cfg.get("endpoint", "main")})


def _body(graph, start_ms, end_ms, max_points):
    template = json.loads((ROOT / graph["query_file"]).read_text(encoding="utf-8"))
    queries = template.get("queries") or []
    if len(queries) != 1:
        raise ValueError(f"{graph['graph_id']}: expected one datasource query")
    query = queries[0]
    source_sql = str(query.get("rawSql") or "")
    datasource = query.get("datasource") if isinstance(query.get("datasource"), dict) else {}
    table_match = re.search(r"\bFROM\s+([A-Za-z0-9_]+)\.history_uint\b", source_sql, re.I)
    itemid_match = re.search(r"\bitemid\s*=\s*['\"]?([0-9]+)['\"]?", source_sql, re.I)
    if (
        str(datasource.get("type") or "").casefold() != "mysql"
        or not str(datasource.get("uid") or "").strip()
        or query.get("rawQuery") is not True
        or str(query.get("format") or "").casefold() != "table"
        or not table_match
        or table_match.group(1).casefold() != "zabbix"
        or not itemid_match
        or itemid_match.group(1) != str(graph["itemid"])
    ):
        raise ValueError(f"{graph['graph_id']}: query must be a raw MySQL table query matching zabbix.history_uint and the registered itemid")
    alias = graph["value_alias"].replace("'", "''")
    # Zabbix history_uint.clock is integer seconds. Use ceil bounds so the
    # SQL range exactly represents [start_ms, end_ms): no pre-range point is
    # accidentally included and no in-range final second is dropped.
    start_seconds = (int(start_ms) + 999) // 1000
    end_seconds = (int(end_ms) + 999) // 1000
    query["rawSql"] = (
        f"SELECT clock*1000 AS time, CAST(value AS CHAR) AS '{alias}' "
        f"FROM zabbix.history_uint WHERE itemid='{graph['itemid']}' "
        f"AND clock >= {start_seconds} AND clock < {end_seconds} ORDER BY clock ASC"
    )
    query["maxDataPoints"] = max(2000, int(max_points))
    query["intervalMs"] = 1000
    template["from"] = datetime.fromtimestamp(start_ms / 1000, timezone.utc).isoformat()
    template["to"] = datetime.fromtimestamp(end_ms / 1000, timezone.utc).isoformat()
    return template


def _is_payload_too_large(exc: BaseException) -> bool:
    kind = str(getattr(exc, "kind", "") or "").casefold()
    status = getattr(exc, "status", None)
    message = str(exc).casefold()
    return (
        kind == "payload_too_large"
        or status == 413
        or "payload too large" in message
        or "response exceeded" in message
        or "max response size" in message
    )


def _is_retryable_chunk_error(exc: BaseException) -> bool:
    """Retry transport/transient server failures, not auth, query or schema errors."""
    if isinstance(exc, GrafanaClientError):
        kind = str(exc.kind or "").casefold()
        if kind in {"network", "timeout", "json"}:
            return True
        if kind == "http":
            status = int(exc.status or 0)
            return status in {408, 425, 429} or 500 <= status <= 599
        return False
    return isinstance(exc, (TimeoutError, ConnectionError, EmptyResultError))


def _chunk_error(exc: BaseException, *, retryable: bool) -> dict:
    return {
        "retryable": bool(retryable),
        "message": f"{type(exc).__name__}: {exc}"[:1000],
    }


def _daily_subranges(start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    """Split a historical range into bounded, non-overlapping 24-hour probes."""
    start_ms, end_ms = int(start_ms), int(end_ms)
    if end_ms <= start_ms:
        return []
    return [
        (cursor, min(end_ms, cursor + _EMPTY_HISTORICAL_SPLIT_THRESHOLD_MS))
        for cursor in range(start_ms, end_ms, _EMPTY_HISTORICAL_SPLIT_THRESHOLD_MS)
    ]


def _fetch_chunk(
    client, graph, start_ms, end_ms, max_points, retries,
    *, request_semaphore=None, recovery_semaphore=None, minimum_split_seconds=60,
    split_empty_historical=False,
):
    """Fetch a range; retain successful split children if a sibling fails.

    Return (points, retry_count, request_count, errors). A successful split
    parent contributes no error of its own; failed leaf ranges remain visible
    to the caller so their successful siblings can still be persisted.
    """
    for attempt in range(retries + 1):
        try:
            if recovery_semaphore is not None:
                recovery_semaphore.acquire()
            try:
                if request_semaphore is not None:
                    request_semaphore.acquire()
                try:
                    payload = client.query(_body(graph, start_ms, end_ms, max_points))
                finally:
                    if request_semaphore is not None:
                        request_semaphore.release()
            finally:
                if recovery_semaphore is not None:
                    recovery_semaphore.release()
            try:
                points = extract_points(
                    payload,
                    ["time", "clock*1000", "Time"],
                    [graph["value_alias"], "value", "Value"],
                    preserve_raw_values=True,
                )
            except EmptyResultError as exc:
                if int(end_ms) - int(start_ms) >= _EMPTY_MULTI_HOUR_RETRY_THRESHOLD_MS:
                    raise EmptyResultError(
                        "Empty successful response for a historical range of at least one hour."
                    ) from exc
                points = []
            return points, attempt, attempt + 1, []
        except Exception as exc:
            if (
                isinstance(exc, EmptyResultError)
                and split_empty_historical
                and int(end_ms) - int(start_ms) > _EMPTY_HISTORICAL_SPLIT_THRESHOLD_MS
            ):
                # Do not keep retrying the same empty five-day request. Smaller
                # Grafana ranges may return existing Zabbix history even when
                # the parent query is empty. Preserve successful daily siblings;
                # failed days remain visible in the parent recovery ledger.
                daily_ranges = _daily_subranges(start_ms, end_ms)
                daily_results = [
                    _fetch_chunk(
                        client, graph, child_start, child_end, max_points, retries,
                        request_semaphore=request_semaphore,
                        recovery_semaphore=recovery_semaphore,
                        minimum_split_seconds=minimum_split_seconds,
                        split_empty_historical=False,
                    )
                    for child_start, child_end in daily_ranges
                ]
                return (
                    [point for result in daily_results for point in result[0]],
                    attempt + sum(int(result[1]) for result in daily_results),
                    attempt + 1 + sum(int(result[2]) for result in daily_results),
                    [error for result in daily_results for error in result[3]],
                )

            if _is_payload_too_large(exc):
                minimum_ms = max(1, int(float(minimum_split_seconds) * 1000))
                if int(end_ms) - int(start_ms) > minimum_ms:
                    midpoint = int(start_ms) + (int(end_ms) - int(start_ms)) // 2
                    left = _fetch_chunk(
                        client, graph, start_ms, midpoint, max_points, retries,
                        request_semaphore=request_semaphore,
                        recovery_semaphore=recovery_semaphore,
                        minimum_split_seconds=minimum_split_seconds,
                        split_empty_historical=split_empty_historical,
                    )
                    right = _fetch_chunk(
                        client, graph, midpoint, end_ms, max_points, retries,
                        request_semaphore=request_semaphore,
                        recovery_semaphore=recovery_semaphore,
                        minimum_split_seconds=minimum_split_seconds,
                        split_empty_historical=split_empty_historical,
                    )
                    return (
                        left[0] + right[0],
                        attempt + left[1] + right[1],
                        attempt + 1 + left[2] + right[2],
                        left[3] + right[3],
                    )
                return [], attempt, attempt + 1, [
                    _chunk_error(exc, retryable=False)
                ]

            retryable = _is_retryable_chunk_error(exc)
            if not retryable:
                return [], attempt, attempt + 1, [
                    _chunk_error(exc, retryable=False)
                ]
            if attempt < retries:
                time.sleep(min(8.0, 0.75 * (2 ** attempt)))
                continue
            return [], attempt, attempt + 1, [
                _chunk_error(exc, retryable=True)
            ]

    return [], retries, retries + 1, [
        {"retryable": True, "message": "Chunk retries exhausted."}
    ]

def _chunk_ranges(start_ms: int, end_ms: int, chunk_days: int):
    chunk_ms = max(1, int(chunk_days)) * 86400000
    # Anchor every chunk boundary to the expected odd-minute 120s phase.
    # Five-day chunks are an exact multiple of 120s, so this prevents a source
    # sample delayed by a few seconds from straddling two historical chunks.
    phase_ms, grid_ms = 60_000, 120_000
    requested_start = max(0, int(start_ms))
    aligned_start = requested_start - ((requested_start - phase_ms) % grid_ms)
    aligned_start = max(0, aligned_start)
    return [
        (cursor, min(int(end_ms), cursor + chunk_ms))
        for cursor in range(aligned_start, int(end_ms), chunk_ms)
    ]


def _restart_ranges(start_ms, now_ms, interval_ms=120_000):
    """Newest 12h first; durable older chunks, with boundary overlap for jitter."""
    phase = interval_ms // 2
    def floor(t):
        return max(0, t - ((t - phase) % interval_ms))
    boundary = floor(now_ms - 12 * 3600_000)
    start = floor(start_ms)
    if start >= boundary:
        return []
    ranges = [(max(0, boundary - interval_ms), now_ms)]
    cursor = boundary
    while cursor > start:
        previous = max(start, cursor - 12 * 3600_000)
        ranges.append((max(0, previous - interval_ms), cursor + interval_ms))
        cursor = previous
    return ranges


def _max_points_for_range(cfg, graph, store, ranges):
    durations = [max(1, end - start) for start, end in ranges]
    max_duration_seconds = max(durations, default=86400000) / 1000.0
    cadence = None
    try:
        meta = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        cadence = (meta.get("coverage") or {}).get("inferred_cadence_seconds")
    except (OSError, ValueError, TypeError):
        pass
    if cadence is None:
        cadence = graph.get("fallback_cadence_seconds", cfg.get("fallback_cadence_seconds", 10))
    try:
        cadence = float(cadence)
    except (TypeError, ValueError):
        cadence = 10.0
    if not math.isfinite(cadence) or cadence <= 0:
        cadence = 10.0
    estimated = int(math.ceil(max_duration_seconds / cadence * 1.25))
    hard_cap = max(2000, int(cfg.get("max_data_points_per_chunk", 1_000_000)))
    return min(hard_cap, max(2000, estimated))


def _expected_grid_coverage(start_ms, end_ms, points, *, now_ms, source_lag_seconds=600):
    """Audit every mature expected 120-second slot in the requested half-open chunk.

    Source timestamps are mapped to the nearest odd-minute slot for auditing only.
    Raw timestamps remain untouched in storage. Unlike the previous implementation,
    the expected grid is derived from the chunk bounds, not the first/last observed
    samples, so leading, trailing and completely empty gaps are visible.
    """
    grid_ms = 120_000
    phase_ms = 60_000
    phase_tolerance_ms = 30_000
    mature_end_ms = min(int(end_ms), int(now_ms) - max(0, int(source_lag_seconds)) * 1000)
    first_expected = int(start_ms) + ((phase_ms - int(start_ms)) % grid_ms)
    expected_slots = list(range(first_expected, mature_end_ms, grid_ms)) if mature_end_ms > first_expected else []
    expected_set = set(expected_slots)

    timestamps = set()
    for item in points:
        try:
            ts = int(item[0])
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
        if int(start_ms) <= ts < int(end_ms):
            timestamps.add(ts)

    ordered = sorted(timestamps)
    deltas = [right - left for left, right in zip(ordered, ordered[1:]) if right > left]
    cadence_ms = sorted(deltas)[len(deltas) // 2] if deltas else None
    mapped_slots: set[int] = set()
    offsets: list[int] = []
    for ts in ordered:
        remainder = (ts - phase_ms) % grid_ms
        signed_offset = remainder if remainder <= grid_ms // 2 else remainder - grid_ms
        slot = ts - signed_offset
        if slot in expected_set:
            mapped_slots.add(slot)
        offsets.append(abs(signed_offset))

    missing_slots = [slot for slot in expected_slots if slot not in mapped_slots]
    missing_ranges = []
    for slot in missing_slots:
        if missing_ranges and slot == missing_ranges[-1][1] + grid_ms:
            missing_ranges[-1][1] = slot
        else:
            missing_ranges.append([slot, slot])

    off_grid = sum(1 for offset in offsets if offset > phase_tolerance_ms)
    expected_count = len(expected_slots)
    observed_count = len(mapped_slots)
    return {
        "expected_points": expected_count,
        "observed_grid_points": observed_count,
        "missing_points": len(missing_slots),
        "coverage_ratio": round(observed_count / expected_count, 6) if expected_count else None,
        "audit_mature": bool(expected_count),
        "off_grid_points": off_grid,
        "missing_ranges": [
            {"start_ms": int(start), "end_ms": int(end)}
            for start, end in missing_ranges[:1000]
        ],
        "observed_intervals": len(deltas),
        "median_interval_seconds": round(cadence_ms / 1000.0, 3) if cadence_ms else None,
        "timestamp_phase_assessment": (
            "not_mature" if not expected_count else
            "odd_minute_phase_60s" if off_grid == 0
            else "odd_minute_phase_with_delayed_or_off_phase_samples"
        ),
        "timestamp_offset_max_ms": max(offsets) if offsets else None,
        "timestamp_offset_p95_ms": (
            float(sorted(offsets)[min(len(offsets) - 1, int(math.ceil(len(offsets) * 0.95)) - 1)])
            if offsets else None
        ),
    }

def _fetch(
    client, graph, ranges, cfg, store, query_hash, *,
    historical_ranges=None, request_semaphore=None,
    recovery_ranges=None, recovery_semaphore=None,
):
    ranges = list(dict.fromkeys((int(start), int(end)) for start, end in ranges if end > start))
    if not ranges:
        return {
            "received": 0, "inserted": 0, "already_present": 0,
            "duplicates_in_batch": 0, "conflicts": 0, "invalid": 0,
            "failed_chunks": 0, "retried_chunks": 0, "retries_total": 0,
            "expected_points": 0, "missing_points": 0, "off_grid_points": 0,
        }

    chunk_days = max(1, int(cfg.get("chunk_days", 5)))
    workers = max(1, min(8, int(cfg.get("initial_fetch_workers", 4)), len(ranges)))
    retries = max(0, min(5, int(cfg.get("chunk_retries", 3))))
    minimum_split_seconds = max(1, int(cfg.get("minimum_payload_chunk_seconds", 60)))
    max_points = _max_points_for_range(cfg, graph, store, ranges)
    totals = {
        "received": 0,
        "inserted": 0,
        "already_present": 0,
        "duplicates_in_batch": 0,
        "conflicts": 0,
        "invalid": 0,
        "failed_chunks": 0,
        "retried_chunks": 0,
        "retries_total": 0,
        "expected_points": 0,
        "missing_points": 0,
        "off_grid_points": 0,
    }

    print(
        f"{graph['graph_id']}: fetching {len(ranges)} chunks with {workers} workers "
        f"(maxDataPoints={max_points:,}; chunk target={chunk_days} days)"
    )
    historical_ranges = historical_ranges or set()
    recovery_ranges = set(recovery_ranges or ())
    for start, end in ranges:
        store.record_chunk(
            start, end, "in_progress", historical_backfill=(start, end) in historical_ranges, attempts=0
        )

    def submit_next(pool, iterator, pending):
        try:
            start, end = next(iterator)
        except StopIteration:
            return False
        future = pool.submit(
            _fetch_chunk, client, graph, start, end, max_points, retries,
            request_semaphore=request_semaphore,
            recovery_semaphore=(recovery_semaphore if (start, end) in recovery_ranges else None),
            minimum_split_seconds=minimum_split_seconds,
            split_empty_historical=(start, end) in historical_ranges,
        )
        pending[future] = (start, end)
        return True

    # Keep only a fixed-size set of response bodies/Futures alive at a time.
    range_iterator = iter(ranges)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="v4-fetch") as pool:
        pending = {}
        for _ in range(min(workers, len(ranges))):
            submit_next(pool, range_iterator, pending)
        while pending:
            completed, _ = wait(tuple(pending), return_when=FIRST_COMPLETED)
            for future in completed:
                start, end = pending.pop(future)
                label = datetime.fromtimestamp(start / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
                historical_backfill = (start, end) in historical_ranges
                try:
                    fetched = future.result()
                    # Keep compatibility with focused callers/tests that still
                    # provide the original two-field (points, retries) result.
                    if len(fetched) == 2:
                        points, retries_used = fetched
                        request_count = retries_used + 1
                        errors = []
                    else:
                        points, retries_used, request_count, errors = fetched
                    timing_stats = _expected_grid_coverage(
                        start, end, points, now_ms=int(time.time() * 1000),
                        source_lag_seconds=float(cfg.get("expected_source_lag_seconds", 600)),
                    )

                    # A successful five-day response can still be truncated or
                    # incomplete at the datasource/query layer. For unresolved
                    # historical ranges only, make one bounded daily re-read
                    # before declaring a coverage gap. This recovers existing
                    # source data without changing the model's 98% acceptance rule.
                    historical_minimum = 0.98
                    try:
                        historical_minimum = float(
                            cfg.get("minimum_initial_history_coverage_ratio", 0.98)
                        )
                    except (TypeError, ValueError, OverflowError):
                        pass
                    can_probe_daily = (
                        historical_backfill
                        and not errors
                        and int(end) - int(start) > _EMPTY_HISTORICAL_SPLIT_THRESHOLD_MS
                        and timing_stats.get("audit_mature") is True
                        and float(timing_stats.get("coverage_ratio") or 0.0) < historical_minimum
                        # If the parent already split (empty response or payload
                        # limit), its children have already been probed.
                        and int(request_count) == int(retries_used) + 1
                    )
                    if can_probe_daily:
                        daily_points: list[tuple[int, Any]] = []
                        daily_errors: list[dict[str, Any]] = []
                        daily_retries = 0
                        daily_requests = 0
                        for child_start, child_end in _daily_subranges(start, end):
                            child_result = _fetch_chunk(
                                client, graph, child_start, child_end, max_points,
                                retries=max(0, min(1, retries)),
                                request_semaphore=request_semaphore,
                                recovery_semaphore=(
                                    recovery_semaphore
                                    if (start, end) in recovery_ranges else None
                                ),
                                minimum_split_seconds=minimum_split_seconds,
                                split_empty_historical=False,
                            )
                            daily_points.extend(child_result[0])
                            daily_retries += int(child_result[1])
                            daily_requests += int(child_result[2])
                            daily_errors.extend(child_result[3])
                        if daily_points:
                            points = list(points) + daily_points
                            timing_stats = _expected_grid_coverage(
                                start, end, points, now_ms=int(time.time() * 1000),
                                source_lag_seconds=float(cfg.get("expected_source_lag_seconds", 600)),
                            )
                        if daily_errors:
                            errors.extend(daily_errors)
                        retries_used += daily_retries
                        request_count += daily_requests

                    stats = store.insert_points(
                        points, query_hash,
                        historical_backfill=historical_backfill,
                        max_source_lag_seconds=float(cfg.get("max_source_lag_seconds", 1800)),
                        future_tolerance_seconds=float(cfg.get("future_timestamp_tolerance_seconds", 120)),
                    )
                    stats.update(timing_stats)
                    stats["request_attempts"] = int(request_count)
                    if errors:
                        permanent_only = any(not bool(item.get("retryable")) for item in errors)
                        chunk_status = "blocked" if permanent_only else "failed"
                        detail = " | ".join(str(item.get("message") or "Unknown chunk error") for item in errors)
                        store.record_chunk(
                            start, end, chunk_status,
                            historical_backfill=historical_backfill,
                            attempts=request_count, stats=stats, error=detail,
                        )
                        totals["failed_chunks"] += 1
                    elif stats.get("audit_mature") and int(stats.get("missing_points", 0)) > 0:
                        # Historical chunks use the same explicit 98% policy as
                        # the Initial Backfill audit. A tiny accepted gap must not
                        # become an endless retry that can never reach 100%.
                        # Incremental chunks remain strict because their short
                        # tail is expected to be fully observed once mature.
                        chunk_coverage = stats.get("coverage_ratio")
                        try:
                            chunk_coverage = float(chunk_coverage)
                        except (TypeError, ValueError, OverflowError):
                            chunk_coverage = 0.0
                        accepted_historical_gap = (
                            historical_backfill
                            and math.isfinite(historical_minimum)
                            and 0.0 < historical_minimum <= 1.0
                            and chunk_coverage >= historical_minimum
                        )
                        if accepted_historical_gap:
                            store.record_chunk(
                                start, end, "success", historical_backfill=True,
                                attempts=request_count, stats=stats,
                            )
                        else:
                            missing = int(stats.get("missing_points", 0))
                            detail = (
                                f"Coverage incomplete: {missing}/{int(stats.get('expected_points', 0))} "
                                f"expected 120-second slots are missing "
                                f"(coverage={chunk_coverage:.2%})."
                            )
                            store.record_chunk(
                                start, end, "partial", historical_backfill=historical_backfill,
                                attempts=request_count, stats=stats, error=detail
                            )
                            totals["failed_chunks"] += 1
                    else:
                        # A not-yet-mature live tail is not judged for coverage;
                        # the next overlapping incremental fetch will audit it.
                        store.record_chunk(
                            start, end, "success", historical_backfill=historical_backfill,
                            attempts=request_count, stats=stats
                        )
                    for key in ("received", "inserted", "already_present", "duplicates_in_batch", "conflicts", "invalid",
                                "expected_points", "missing_points", "off_grid_points"):
                        totals[key] += stats.get(key, 0)
                    totals["retried_chunks"] += int(retries_used > 0)
                    totals["retries_total"] += retries_used
                    totals["observed_intervals"] = totals.get("observed_intervals", 0) + stats.get("observed_intervals", 0)
                    outcome = "partial_failure" if errors and stats.get("inserted", 0) else "failed" if errors else "incomplete_coverage" if stats.get("audit_mature") and stats.get("missing_points", 0) else "success"
                    print(
                        f"{graph['graph_id']}: {label} outcome={outcome} received={stats['received']} "
                        f"inserted={stats['inserted']} existing={stats['already_present']} "
                        f"batch_duplicates={stats['duplicates_in_batch']} "
                        f"conflicts={stats['conflicts']} invalid={stats['invalid']} "
                        f"cadence_median={stats.get('median_interval_seconds')}s "
                        f"requests={request_count} retries={retries_used} "
                        f"errors={len(errors)} "
                        f"error_detail={(detail[:240] if errors else 'none')}"
                    )
                except Exception as exc:
                    totals["failed_chunks"] += 1
                    totals["retried_chunks"] += int(retries > 0)
                    totals["retries_total"] += retries
                    detail = f"{type(exc).__name__}: {exc}"
                    try:
                        store.record_chunk(
                            start, end, "failed", historical_backfill=historical_backfill,
                            attempts=retries + 1, error=detail
                        )
                    except Exception as ledger_exc:
                        detail += f" | recovery-ledger error: {type(ledger_exc).__name__}: {ledger_exc}"
                    print(
                        f"ERROR {graph['graph_id']} chunk={label} range={start}..{end}: {detail}"
                    )
                finally:
                    del future
            completed.clear()
            while len(pending) < workers and submit_next(pool, range_iterator, pending):
                pass
    return totals



def _import_legacy_bus_history(
    store: GraphStore, cfg: dict[str, Any], graph: dict[str, Any],
    *, project_root: Path = ROOT, batch_size: int = 10_000,
) -> dict[str, Any]:
    """Import matching historical Bus rows once; the old DB is strictly read-only."""
    metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
    marker = metadata.get("legacy_bus_history_import") or {}
    marker_key = f"{graph.get('series_id')}:{graph.get('itemid')}"
    if marker.get("key") == marker_key and marker.get("status") == "complete":
        return dict(marker)

    try:
        legacy_config = json.loads(
            (Path(project_root) / "config" / "collector.json").read_text(encoding="utf-8-sig")
        )
        bus = legacy_config.get("bus") or {}
        bus_path = Path(str(bus.get("sqlite_path") or ""))
        if not bus_path.is_absolute():
            bus_path = Path(project_root) / bus_path
        series_id = str(graph.get("series_id") or "")
        itemid = str(graph.get("itemid") or "")
        series = next((
            item for item in legacy_config.get("series", [])
            if isinstance(item, dict) and str(item.get("series_id") or "") == series_id
        ), None)
        if not isinstance(series, dict) or not bus_path.is_file():
            return {"status": "legacy_bus_unavailable", "imported": 0}
        if (
            str(series.get("itemid") or "") != itemid
            or str(series.get("collection_owner") or "").casefold() != "collector_v4"
            or str(series.get("source_dataset") or "zabbix").casefold() != "zabbix"
            or str(series.get("source_table") or "history_uint").casefold() != "history_uint"
        ):
            return {"status": "source_identity_mismatch", "imported": 0}
        query_template = json.loads(
            (Path(project_root) / str(graph.get("query_file") or "")).read_text(encoding="utf-8")
        )
        queries = query_template.get("queries") or []
        v4_uid = str((queries[0].get("datasource") or {}).get("uid") or "") if queries else ""
        if not v4_uid or str(series.get("datasource_uid") or "") != v4_uid:
            return {"status": "datasource_identity_mismatch", "imported": 0}
        table = str(series.get("bus_table") or "")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            return {"status": "invalid_legacy_table", "imported": 0}

        uri = bus_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=15)) as connection:
            columns = {str(row[1]) for row in connection.execute(f"PRAGMA table_info([{table}])")}
            if not {"series_id", "timestamp_ms", "value"}.issubset(columns):
                return {"status": "legacy_bus_schema_mismatch", "imported": 0}
            ts = "COALESCE(source_timestamp_ms,timestamp_ms)" if "source_timestamp_ms" in columns else "timestamp_ms"
            value = "COALESCE(value_raw,value)" if "value_raw" in columns else "value"
            now_ms = int(time.time() * 1000)
            lower_ms = max(0, now_ms - max(1, int(cfg.get("initial_history_days", 100))) * 86_400_000)
            upper_ms = now_ms - max(900_000, int(cfg.get("incremental_overlap_seconds", 900)) * 1000)
            cursor = connection.execute(
                f"SELECT {ts},{value} FROM [{table}] "
                f"WHERE series_id=? AND {ts}>=? AND {ts}<? ORDER BY {ts} ASC",
                (series_id, lower_ms, upper_ms),
            )
            imported = inserted = already_present = conflicts = 0
            batch_size = max(500, min(20_000, int(batch_size)))
            while rows := cursor.fetchmany(batch_size):
                points = [(int(row[0]), row[1]) for row in rows if row[0] is not None]
                if not points:
                    continue
                # Preserve the history contract before the first imported batch.
                current = json.loads(store.metadata_path.read_text(encoding="utf-8"))
                initial = current.get("initial_collection") or {}
                has_bounds = (
                    initial.get("requested_from_ms") is not None
                    and initial.get("requested_to_ms") is not None
                    and int(initial.get("requested_to_ms") or 0) > int(initial.get("requested_from_ms") or 0)
                )
                if not has_bounds:
                    store.mark_initial_collection_started(
                        lower_ms, now_ms, chunk_days=max(1, int(cfg.get("chunk_days", 5)))
                    )
                result = store.insert_points(
                    points, f"legacy-bus-import:{table}:{itemid}",
                    historical_backfill=True,
                    max_source_lag_seconds=float(cfg.get("max_source_lag_seconds", 1800)),
                    future_tolerance_seconds=float(cfg.get("future_timestamp_tolerance_seconds", 120)),
                )
                imported += len(points)
                inserted += int(result.get("inserted") or 0)
                already_present += int(result.get("already_present") or 0)
                conflicts += int(result.get("conflicts") or 0)

        final_marker = {
            "key": marker_key, "status": "complete", "path": str(bus_path),
            "table": table, "series_id": series_id, "itemid": itemid,
            "requested_from_ms": lower_ms, "requested_to_ms": upper_ms,
            "imported": imported, "inserted": inserted,
            "already_present": already_present, "conflicts": conflicts,
            "completed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        metadata["legacy_bus_history_import"] = final_marker
        store._write_metadata(metadata)
        if imported:
            print(
                f"{graph['graph_id']}: legacy history imported into V4 "
                f"rows={imported} inserted={inserted} existing={already_present} conflicts={conflicts}",
                flush=True,
            )
        return final_marker
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        print(f"{graph['graph_id']}: legacy history import skipped: {type(exc).__name__}: {exc}", flush=True)
        return {"status": "import_error", "imported": 0, "error": f"{type(exc).__name__}: {exc}"[:500]}

def _collect_graph_with_store(
    cfg, graph, store, request_semaphore=None, recovery_semaphore=None
):
    now_ms = int(time.time() * 1000)
    started = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    mode = "initial"
    initial_days = max(1, int(cfg.get("initial_history_days", 100)))
    chunk_days = max(1, int(cfg.get("chunk_days", 5)))
    start_ms = max(0, now_ms - initial_days * 86400000)
    try:
        # Refresh the inexpensive SQL-side storage estimate before trusting any
        # previous metadata success marker. A deleted/re-created SQLite store can
        # otherwise inherit initial_collection.status="success".
        stored_coverage = store.refresh_metadata()
        first = store.first_timestamp()
        last = store.latest_timestamp()
        metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        initial = metadata.get("initial_collection") or {}
        initial_status = str(initial.get("status") or "not_started").casefold()
        initial_complete = initial_status in {"success", "success_with_quality_warnings"}
        has_initial_bounds = (
            initial.get("requested_from_ms") is not None
            and initial.get("requested_to_ms") is not None
            and int(initial.get("requested_to_ms") or 0) > int(initial.get("requested_from_ms") or 0)
        )
        initial_in_progress = (
            initial_status in {"initial_backfill", "partial_history", "partial"}
            or (initial_status == "error" and has_initial_bounds)
        )
        has_chunk_history = store.has_chunk_history()

        interval_seconds = max(
            1,
            int(
                graph.get(
                    "collection_interval_seconds",
                    cfg.get("collection_interval_seconds", 120),
                )
                or 120
            ),
        )
        interval_ms = interval_seconds * 1000
        max_source_lag_ms = max(
            interval_ms * 3,
            int(cfg.get("max_source_lag_seconds", 1800)) * 1000,
        )
        minimum_storage_coverage = float(
            cfg.get("minimum_initial_history_coverage_ratio", 0.98)
        )
        if not math.isfinite(minimum_storage_coverage) or not 0.0 < minimum_storage_coverage <= 1.0:
            raise ValueError(
                "minimum_initial_history_coverage_ratio must be between 0 and 1."
            )

        initial_window_healthy = False
        initial_integrity_audited = False
        initial_chunk_status: dict[str, int] = {}
        expected_initial_chunk_count = 0
        if (initial_complete or initial_in_progress) and has_initial_bounds:
            requested_from = int(initial["requested_from_ms"])
            requested_to = int(initial["requested_to_ms"])
            first_is_present = (
                first is not None
                and int(first) <= requested_from + max(interval_ms * 3, 300_000)
            )
            last_is_present = (
                last is not None
                and int(last) >= requested_to - max_source_lag_ms
            )
            ratio = float(stored_coverage.get("coverage_ratio") or 0.0)
            initial_chunk_days = max(1, int(initial.get("chunk_days") or chunk_days))
            expected_initial_chunk_count = len(
                _chunk_ranges(requested_from, requested_to, initial_chunk_days)
            )
            expected_initial_ranges = _chunk_ranges(
                requested_from, requested_to, initial_chunk_days
            )
            # Check the actual usable points in every historical chunk. A
            # previous successful API result and a latest timestamp do not prove
            # that the current Hot/Cold databases still contain that history.
            store.reconcile_initial_chunk_coverage(
                expected_initial_ranges,
                interval_seconds=interval_seconds,
                minimum_coverage_ratio=minimum_storage_coverage,
            )
            initial_integrity_audited = True
            initial_chunk_status = store.historical_chunk_status_counts(
                expected_initial_ranges
            )
            initial_chunk_count = sum(initial_chunk_status.values())
            unresolved_initial_chunks = sum(
                count for status_name, count in initial_chunk_status.items()
                if status_name != "success"
            )
            initial_ledger_complete = (
                initial_chunk_count == expected_initial_chunk_count
                and initial_chunk_status.get("success", 0) == expected_initial_chunk_count
                and unresolved_initial_chunks == 0
            )
            initial_window_healthy = (
                first_is_present
                and last_is_present
                and ratio >= minimum_storage_coverage
                and initial_ledger_complete
            )
            if not initial_window_healthy:
                store.mark_initial_collection_incomplete(
                    "Completed initial-history metadata failed the current Hot/Cold bounds, coverage or exact chunk-ledger integrity check."
                )

        if initial_in_progress and has_initial_bounds:
            mode = "recovery"
        elif initial_in_progress:
            # A partial status without durable requested bounds cannot be
            # recovered safely; establish a fresh full history contract.
            mode = "initial"
        elif initial_complete and not initial_window_healthy:
            # A success marker is historical metadata, not proof that the
            # current Hot/Cold stores still contain the imported history.
            if not has_initial_bounds:
                mode = "initial"
            elif last is None and not has_chunk_history:
                mode = "initial"
            else:
                mode = "recovery"
        elif last is not None and has_initial_bounds:
            mode = "incremental"
        else:
            # Existing raw points are not proof that the configured historical
            # window was ever collected. If the durable Initial Backfill bounds
            # are absent, rebuild the history contract even when a live tail is
            # already present; otherwise the store can remain permanently stuck
            # at the timestamp of its first run. Existing points are idempotent.
            mode = "initial"

        if mode == "initial":
            start_ms = max(0, now_ms - initial_days * 86400000)
            store.mark_initial_collection_started(
                start_ms, now_ms, chunk_days=chunk_days
            )
        elif last is None:
            start_ms = max(
                0,
                now_ms - max(60, int(cfg.get("incremental_overlap_seconds", 900))) * 1000,
            )
        else:
            overlap_seconds = max(
                60,
                int(graph.get("incremental_overlap_seconds", cfg.get("incremental_overlap_seconds", 900))),
            )
            start_ms = max(0, int(last) - overlap_seconds * 1000)

        # Initial-history gaps already have their own durable ledger. Recover
        # only the post-contract outage separately, even if the initial audit fails.
        outage_start = start_ms
        if mode == "recovery" and has_initial_bounds:
            outage_start = max(start_ms, int(initial["requested_to_ms"]) - interval_ms)
        restart_ranges = _restart_ranges(outage_start, now_ms, interval_ms) if mode != "initial" and last is not None else []
        if mode == "recovery":
            # Historical recovery is handled by its bounded chunk queue. Keep
            # the ordinary current-data request near the live tail instead of
            # replaying the entire gap from an old last_timestamp on every cycle.
            recovery_tail_ms = max(interval_ms * 3, min(max_source_lag_ms, 30 * 60_000))
            start_ms = max(start_ms, min(outage_start, now_ms - recovery_tail_ms))
        current_ranges = restart_ranges or _chunk_ranges(start_ms, now_ms, chunk_days)
        if initial_complete and not initial_window_healthy:
            print(
                f"{graph['graph_id']}: completed initial-history marker rejected; "
                f"first={first} last={last} stored_coverage={stored_coverage.get('coverage_ratio')} "
                f"historical_chunks={sum(initial_chunk_status.values())}/{expected_initial_chunk_count} "
                f"chunk_status={initial_chunk_status}"
            )
        historical_ranges: set[tuple[int, int]] = set()

        if mode == "recovery" and has_initial_bounds:
            initial_start = int(initial["requested_from_ms"])
            initial_end = int(initial["requested_to_ms"])
            initial_chunk_days = max(
                1, int(initial.get("chunk_days") or chunk_days)
            )
            expected_initial_ranges = _chunk_ranges(
                initial_start, initial_end, initial_chunk_days
            )

            # Rebuild the recovery ledger from the actual Hot/Cold rows when a
            # formerly completed history has lost data. This repairs successful
            # ledger rows that no longer describe the contents of SQLite.
            if not initial_integrity_audited and (
                initial_complete
                or float(stored_coverage.get("coverage_ratio") or 0.0) < minimum_storage_coverage
            ):
                incomplete_ranges = store.reconcile_initial_chunk_coverage(
                    expected_initial_ranges,
                    interval_seconds=interval_seconds,
                    minimum_coverage_ratio=minimum_storage_coverage,
                )
                if incomplete_ranges:
                    print(
                        f"{graph['graph_id']}: stored-history audit re-queued "
                        f"{len(incomplete_ranges)} incomplete historical chunk(s)"
                    )
                    historical_ranges.update(incomplete_ranges)
            elif initial_in_progress:
                repaired_rows = store.ensure_initial_backfill_chunks(expected_initial_ranges)
                if repaired_rows:
                    print(
                        f"{graph['graph_id']}: reconstructed {repaired_rows} missing initial-backfill ledger range(s)"
                    )

        if mode in {"initial", "recovery"}:
            with store.data_snapshot_lock(wait_seconds=30):
                released = store.activate_adaptive_historical_recovery(version=1)
            if released:
                print(
                    f"{graph['graph_id']}: adaptive historical recovery activated; "
                    f"{released} exhausted partial/failed chunk(s) released once "
                    "for bounded daily source probes",
                    flush=True,
                )

        recovery_limit = max(1, min(100, int(cfg.get("max_recovery_chunks_per_cycle", 2))))
        # While an Initial Backfill is being established/repaired, recover its
        # historical chunks first. Old incremental gaps are a separate queue and
        # must never starve or block the 100-day history contract.
        recovery_records = store.pending_chunk_records(
            limit=recovery_limit,
            historical_backfill=True if mode in {"initial", "recovery"} else None,
        )
        if mode in {"initial", "recovery"}:
            # A separate quota prevents initial history from starving outage repair.
            recovery_records += store.pending_chunk_records(
                limit=recovery_limit, historical_backfill=False,
            )
        recovery_ranges = [(start, end) for start, end, _historical in recovery_records]

        # A first 100-day backfill must not delay the current operator view.
        # Fetch a small, non-historical live tail first, then throttle all
        # long-range initial chunks through the shared recovery semaphore.
        initial_live_tail_range = None
        if mode == "initial":
            live_tail_window_ms = max(
                interval_ms * 3,
                min(max_source_lag_ms, 30 * 60_000),
            )
            live_tail_start = max(start_ms, now_ms - live_tail_window_ms)
            if live_tail_start < now_ms and now_ms - start_ms > live_tail_window_ms:
                initial_live_tail_range = (live_tail_start, now_ms)

        # Submit the short live tail first. Historical chunks remain marked as
        # historical_backfill and are rate-limited independently, leaving the
        # reserved Grafana request slots available to the current tail.
        ordered_ranges = (
            ([initial_live_tail_range] if initial_live_tail_range else [])
            + current_ranges
            + recovery_ranges
        )
        ranges = list(dict.fromkeys(ordered_ranges))
        historical_ranges.update(
            (start, end)
            for start, end, historical in recovery_records
            if historical
        )
        if mode == "initial":
            historical_ranges.update(current_ranges)

        # Preflight local query/configuration and credentials only after the
        # initial-backfill bounds are durable. These failures are permanent until
        # an operator corrects configuration, so block the affected ranges rather
        # than rebuilding the same failed work every two-minute cycle.
        try:
            query_hash = hashlib.sha256((ROOT / graph["query_file"]).read_bytes()).hexdigest()
            client = _client(cfg)
        except Exception as exc:
            detail = f"Preflight {type(exc).__name__}: {exc}"
            for start, end in ranges:
                store.record_chunk(
                    start, end, "blocked",
                    historical_backfill=(start, end) in historical_ranges,
                    attempts=0, error=detail,
                )
            raise
        if mode == "initial":
            # In the first full backfill, current_ranges are the historical
            # contract, not the live tail. Throttle them just like recovery work.
            recovery_only_ranges = set(current_ranges) | (set(recovery_ranges) - set(current_ranges))
        elif mode in {"recovery", "incremental"}:
            recovery_only_ranges = set(recovery_ranges) - set(current_ranges)
        else:
            recovery_only_ranges = set()
        if restart_ranges:
            recovery_only_ranges.update(restart_ranges[1:])
        summary = _fetch(
            client, graph, ranges, cfg, store, query_hash,
            historical_ranges=historical_ranges,
            request_semaphore=request_semaphore,
            recovery_ranges=recovery_only_ranges,
            recovery_semaphore=recovery_semaphore,
        )
        cold_moved = store.move_expired(now_ms, refresh=False)
        coverage = store.refresh_metadata()
        ledger_cleanup = store.prune_ledgers(int(cfg.get("ledger_retention_days", 30)))
        # Report actual queue sizes. The previous len(pending_chunks(limit=100))
        # silently capped the number at 100 and obscured the real backlog.
        pending_after = store.count_pending_chunks()
        pending_initial_after = store.count_pending_chunks(historical_backfill=True)
        unresolved_after = store.count_unresolved_chunks()
        unresolved_initial_after = store.count_unresolved_chunks(historical_backfill=True)

        quality = {
            "chunks_total": len(ranges),
            "chunks_failed": summary["failed_chunks"],
            "chunks_retried": summary["retried_chunks"],
            "retries_total": summary["retries_total"],
            "recovery_chunks_attempted": len(recovery_ranges),
            "recovery_chunks_pending": pending_after,
            "recovery_initial_chunks_pending": pending_initial_after,
            "unresolved_chunks": unresolved_after,
            "unresolved_initial_chunks": unresolved_initial_after,
            "points_received": summary["received"],
            "points_inserted": summary["inserted"],
            "points_already_present": summary["already_present"],
            "duplicate_observations_in_batch": summary["duplicates_in_batch"],
            "conflicting_timestamps": summary["conflicts"],
            "invalid_points": summary["invalid"],
            "expected_grid_points": summary["expected_points"],
            "missing_grid_points": summary["missing_points"],
            "off_grid_points": summary["off_grid_points"],
            "source_interval_observations": summary.get("observed_intervals", 0),
            "coverage_ratio": coverage.get("coverage_ratio"),
            "coverage_percent": coverage.get("coverage_percent"),
            "inferred_cadence_seconds": coverage.get("inferred_cadence_seconds"),
            "coverage_basis": coverage.get("coverage_basis"),
            "ledger_cleanup": ledger_cleanup,
        }
        incomplete = (
            summary["failed_chunks"] > 0
            or pending_after > 0
            or unresolved_after > 0
        )
        initial_history_incomplete = False
        if mode in {"initial", "recovery"}:
            if mode == "initial":
                initial_ranges_for_status = _chunk_ranges(start_ms, now_ms, chunk_days)
            elif has_initial_bounds:
                initial_ranges_for_status = _chunk_ranges(
                    int(initial["requested_from_ms"]),
                    int(initial["requested_to_ms"]),
                    max(1, int(initial.get("chunk_days") or chunk_days)),
                )
            else:
                initial_ranges_for_status = []
            initial_statuses_for_status = store.historical_chunk_status_counts(
                initial_ranges_for_status
            ) if initial_ranges_for_status else {}
            initial_history_incomplete = (
                not initial_ranges_for_status
                or initial_statuses_for_status.get("success", 0) != len(initial_ranges_for_status)
            )
        quality_warnings = (
            summary["conflicts"] > 0
            or summary["invalid"] > 0
            or summary.get("missing_points", 0) > 0
            or summary.get("off_grid_points", 0) > 0
        )
        completed_status = "success_with_quality_warnings" if quality_warnings else "success"
        if mode in {"initial", "recovery"}:
            if initial_history_incomplete:
                status = "partial_history"
            elif incomplete:
                # The historical backfill can be complete while a separate
                # incremental tail chunk still needs repair.
                status = "partial"
            else:
                status = completed_status
        else:
            status = "partial" if incomplete else completed_status
        store.record_run(
            mode, start_ms, now_ms, summary["received"], summary["inserted"],
            status, started=started, quality=quality,
        )
        coverage_text = (
            f"{quality['coverage_percent']:.2f}%"
            if quality["coverage_percent"] is not None else "n/a"
        )
        print(
            f"{graph['graph_id']}: mode={mode} chunks={len(ranges)} "
            f"received={summary['received']} inserted={summary['inserted']} "
            f"existing={summary['already_present']} "
            f"batch_duplicates={summary['duplicates_in_batch']} "
            f"retries={summary['retried_chunks']} retry_attempts={summary['retries_total']} "
            f"failed={summary['failed_chunks']} pending_recovery={pending_after} "
            f"pending_initial={pending_initial_after} unresolved_initial={unresolved_initial_after} "
            f"conflicts={summary['conflicts']} invalid={summary['invalid']} "
            f"cold_moved={cold_moved} status={status} coverage={coverage_text} "
            f"cadence={quality['inferred_cadence_seconds']}s latest={store.latest_timestamp()}"
        )
        return not incomplete
    except Exception as exc:
        if store is not None:
            try:
                store.record_run(
                    mode, start_ms, now_ms, 0, 0, "error", str(exc), started=started
                )
            except Exception as record_exc:
                print(f"ERROR {graph['graph_id']}: unable to record failed run: {record_exc}")
        print(f"ERROR {graph['graph_id']}: {type(exc).__name__}: {exc}")
        return False


def _analysis_unresolved_initial_chunks(store) -> list[dict[str, Any]]:
    """Read a small, read-only sample of unresolved historical chunks for analysis logs."""
    if store is None:
        return []
    connection = None
    try:
        with store.data_snapshot_lock(wait_seconds=2):
            uri = store.hot_path.as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=2.0)
            connection.row_factory = sqlite3.Row
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_chunks'"
            ).fetchone()
            if table is None:
                return []
            rows = connection.execute(
                """SELECT start_ms,end_ms,status,attempts,expected_points,
                          missing_points,off_grid_points,missing_ranges_json,
                          last_error,updated_at_utc
                   FROM collection_chunks
                   WHERE historical_backfill=1 AND status!='success'
                   ORDER BY start_ms LIMIT 50"""
            ).fetchall()
            result = []
            for row in rows:
                try:
                    missing_ranges = json.loads(row["missing_ranges_json"] or "[]")
                    if not isinstance(missing_ranges, list):
                        missing_ranges = []
                except (TypeError, ValueError):
                    missing_ranges = []
                result.append({
                    "start_ms": int(row["start_ms"]),
                    "end_ms": int(row["end_ms"]),
                    "status": str(row["status"] or ""),
                    "attempts": int(row["attempts"] or 0),
                    "expected_points": int(row["expected_points"] or 0),
                    "missing_points": int(row["missing_points"] or 0),
                    "off_grid_points": int(row["off_grid_points"] or 0),
                    "missing_ranges": missing_ranges[:20],
                    "last_error": str(row["last_error"] or "")[:1000],
                    "updated_at_utc": str(row["updated_at_utc"] or ""),
                })
            return result
    except Exception:
        return []
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


def collect_graph(cfg, graph, request_semaphore=None, recovery_semaphore=None):
    graph_id = str(graph.get("graph_id") or "unknown_graph")
    started = time.perf_counter()
    store = None
    outcome = False
    error_text = None
    try:
        store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)), initialize=False)
        with store.single_instance_lock():
            if graph_id not in _INITIALIZED_GRAPH_IDS:
                # Schema/trigger DDL must not overlap a dashboard Hot/Cold snapshot.
                with store.data_snapshot_lock(wait_seconds=30):
                    store.initialize()
                _INITIALIZED_GRAPH_IDS.add(graph_id)
            # Recover history previously collected by the legacy Bus. This is a
            # read-only source import, guarded by exact series/item identity and
            # idempotent timestamps; V4 remains the only live/model read path.
            _import_legacy_bus_history(store, cfg, graph)
            outcome = bool(_collect_graph_with_store(
                cfg, graph, store,
                request_semaphore=request_semaphore,
                recovery_semaphore=recovery_semaphore,
            ))
            return outcome
    except RuntimeError as exc:
        error_text = f"{type(exc).__name__}: {exc}"
        print(f"SKIP {graph_id}: {exc}")
        return False
    except PermissionError as exc:
        # Keep a per-graph storage access failure visible without letting it
        # abort the scheduler or the other graph's collection cycle.
        error_text = f"{type(exc).__name__}: {exc}"
        print(f"ERROR {graph_id}: storage permission denied: {exc}")
        return False
    except OSError as exc:
        error_text = f"{type(exc).__name__}: {exc}"
        print(f"ERROR {graph_id}: storage I/O failure: {type(exc).__name__}: {exc}")
        return False
    except Exception as exc:
        error_text = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        # A compact audit record is written beside the normal Collector logs.
        # It is strictly read-only and fail-open: telemetry cannot change the
        # collection outcome or block the next cycle.
        if str(graph.get("series_id") or "") in {
            "SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"
        }:
            try:
                from core.model_analysis_telemetry import get_model_analysis_telemetry
                metadata = {}
                if store is not None:
                    try:
                        metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
                    except Exception:
                        metadata = {}
                storage_summary = metadata.get("coverage") if isinstance(metadata, dict) else None
                unresolved_chunks = _analysis_unresolved_initial_chunks(store)
                get_model_analysis_telemetry(PROJECT_ROOT).record_collector_cycle(
                    graph,
                    success=outcome,
                    duration_seconds=time.perf_counter() - started,
                    storage_summary=storage_summary,
                    metadata=metadata,
                    unresolved_chunks=unresolved_chunks,
                    error=error_text,
                )
            except Exception:
                pass


def run_once(graph_ids=None):
    cfg = load_registry()
    wanted = set(graph_ids or [])
    graphs = [graph for graph in cfg["graphs"] if not wanted or graph["graph_id"] in wanted]
    unknown = wanted - {graph["graph_id"] for graph in cfg["graphs"]}
    if unknown:
        raise ValueError("Unknown graph ids: " + ", ".join(sorted(unknown)))
    graph_workers = max(1, min(16, int(cfg.get("max_concurrent_graphs", 4)), len(graphs)))
    global_request_limit = max(1, min(64, int(cfg.get("max_concurrent_grafana_requests", 4))))
    if global_request_limit < 2:
        raise ValueError(
            "max_concurrent_grafana_requests must be at least 2 so historical recovery "
            "cannot occupy the only request slot needed by Live collection."
        )
    request_semaphore = threading.BoundedSemaphore(global_request_limit)
    # Reserve up to one shared request slot per concurrently scheduled graph
    # for its current tail, while retaining at least one slot for recovery.
    # The shared recovery semaphore then guarantees at least one Live request
    # can proceed even when both graphs are backfilling history.
    reserved_live_slots = min(2, graph_workers, global_request_limit - 1)
    recovery_semaphore = threading.BoundedSemaphore(
        max(1, global_request_limit - reserved_live_slots)
    )
    outcomes = []
    if not graphs:
        return True
    print(
        f"Formula V4 scheduler: {len(graphs)} graph(s), {graph_workers} graph worker(s), "
        f"{global_request_limit} global Grafana request slot(s)"
    )
    with ThreadPoolExecutor(max_workers=graph_workers, thread_name_prefix="v4-graph") as pool:
        futures = {
            pool.submit(collect_graph, cfg, graph, request_semaphore, recovery_semaphore): graph
            for graph in graphs
        }
        for future in as_completed(futures):
            graph = futures[future]
            try:
                outcomes.append(bool(future.result()))
            except Exception as exc:
                outcomes.append(False)
                print(f"ERROR {graph['graph_id']}: scheduler worker failed: {type(exc).__name__}: {exc}")
    return all(outcomes)


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Formula V4 isolated graph collector")
    parser.add_argument("--graph", action="append", help="Graph ID; repeat to select multiple")
    parser.add_argument("--check", action="store_true", help="Validate V4 registry and Grafana query templates without network access")
    parser.add_argument("--loop", action="store_true", help="Run repeatedly at configured cadence")
    parser.add_argument(
        "--retry-exhausted",
        action="store_true",
        help="Manually re-queue blocked chunks and failures that reached the automatic 12-request ceiling, then exit",
    )
    args = parser.parse_args()
    cfg = load_registry()
    if args.check:
        validated = validate_registry(cfg)
        for row in validated:
            print(
                f"VALID {row['graph_id']}: series={row['series_id']} "
                f"itemid={row['itemid']} query={row['query_file']}"
            )
        print(f"Formula V4 registry check: {len(validated)} graph(s) validated; no Grafana request sent.")
        return 0
    if args.retry_exhausted:
        selected = set(args.graph or [])
        graphs = [row for row in cfg["graphs"] if not selected or row["graph_id"] in selected]
        unknown = selected - {row["graph_id"] for row in cfg["graphs"]}
        if unknown:
            parser.error("Unknown graph ids: " + ", ".join(sorted(unknown)))
        total = 0
        failed_graphs = 0
        for graph in graphs:
            store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)), initialize=False)
            try:
                with store.single_instance_lock():
                    with store.data_snapshot_lock(wait_seconds=30):
                        store.initialize()
                    retried = store.retry_exhausted_chunks()
                    total += retried
                    print(f"{graph['graph_id']}: manually re-queued {retried} blocked/exhausted chunk(s)")
            except Exception as exc:
                failed_graphs += 1
                print(f"ERROR {graph['graph_id']}: recovery request was not applied: {type(exc).__name__}: {exc}")
        print(
            f"Formula V4 recovery: {total} blocked/exhausted chunk(s) re-queued; "
            f"{failed_graphs} graph(s) could not be updated."
        )
        return 1 if failed_graphs else 0
    if not args.loop:
        return 0 if run_once(args.graph) else 1
    interval = max(1, int(cfg.get("collection_interval_seconds", 120)))
    minimum_pause = max(1.0, float(cfg.get("minimum_cycle_pause_seconds", 5)))
    # Use one stable project lock for the lifetime of the loop. Per-graph locks
    # still protect one-shot runs and individual writes; this lock prevents two
    # independently launched loop processes from alternating collection cycles.
    loop_store = GraphStore(
        cfg["graphs"][0],
        hot_days=int(cfg.get("hot_days", 100)),
        initialize=False,
    )
    try:
        with loop_store.collector_loop_lock():
            print(f"Formula V4 collector loop lock acquired (pid={os.getpid()}).")
            while True:
                cycle_started = time.monotonic()
                try:
                    run_once(args.graph)
                except Exception as exc:
                    # Keep the service loop alive after a transient cycle-level failure.
                    print(f"ERROR Formula V4 collector cycle: {type(exc).__name__}: {exc}")
                elapsed = time.monotonic() - cycle_started
                # The interval is measured from cycle start, but an overrun must never
                # turn into a zero-sleep, immediate restart loop.
                time.sleep(max(minimum_pause, interval - elapsed))
    except RuntimeError as exc:
        # A second loop is an expected operator mistake, not a crash that should
        # cause the .bat supervisor to restart every ten seconds.
        print(f"WARNING Formula V4 collector loop not started: another loop owns the process lock ({exc}).")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
