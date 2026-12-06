"""Initial, incremental and recovery collection for Formula V4 graph stores."""
from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
import sys
import time
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from datetime import datetime, timezone
from pathlib import Path

# Make direct execution independent of the caller's current working directory.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from collector.grafana_client import GrafanaClient, GrafanaClientError
from collector.extract import extract_points, EmptyResultError
from collector_v4.storage import GraphStore, ROOT

CONFIG = Path(__file__).with_name("registry.json")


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
    query["rawSql"] = (
        f"SELECT clock*1000 AS time, CAST(value AS CHAR) AS '{alias}' "
        f"FROM zabbix.history_uint WHERE itemid='{graph['itemid']}' "
        f"AND clock >= {start_ms // 1000} AND clock < {end_ms // 1000} ORDER BY clock ASC"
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
    return isinstance(exc, (TimeoutError, ConnectionError))


def _chunk_error(exc: BaseException, *, retryable: bool) -> dict:
    return {
        "retryable": bool(retryable),
        "message": f"{type(exc).__name__}: {exc}"[:1000],
    }


def _fetch_chunk(
    client, graph, start_ms, end_ms, max_points, retries,
    *, request_semaphore=None, minimum_split_seconds=60,
):
    """Fetch a range; retain successful split children if a sibling fails.

    Return (points, retry_count, request_count, errors). A successful split
    parent contributes no error of its own; failed leaf ranges remain visible
    to the caller so their successful siblings can still be persisted.
    """
    for attempt in range(retries + 1):
        try:
            if request_semaphore is not None:
                request_semaphore.acquire()
            try:
                payload = client.query(_body(graph, start_ms, end_ms, max_points))
            finally:
                if request_semaphore is not None:
                    request_semaphore.release()
            try:
                points = extract_points(
                    payload,
                    ["time", "clock*1000", "Time"],
                    [graph["value_alias"], "value", "Value"],
                    preserve_raw_values=True,
                )
            except EmptyResultError:
                points = []
            return points, attempt, attempt + 1, []
        except Exception as exc:
            if _is_payload_too_large(exc):
                minimum_ms = max(1, int(float(minimum_split_seconds) * 1000))
                if int(end_ms) - int(start_ms) > minimum_ms:
                    midpoint = int(start_ms) + (int(end_ms) - int(start_ms)) // 2
                    left = _fetch_chunk(
                        client, graph, start_ms, midpoint, max_points, retries,
                        request_semaphore=request_semaphore,
                        minimum_split_seconds=minimum_split_seconds,
                    )
                    right = _fetch_chunk(
                        client, graph, midpoint, end_ms, max_points, retries,
                        request_semaphore=request_semaphore,
                        minimum_split_seconds=minimum_split_seconds,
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
    return [
        (cursor, min(end_ms, cursor + chunk_ms))
        for cursor in range(max(0, int(start_ms)), int(end_ms), chunk_ms)
    ]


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


def _expected_grid_coverage(
    start_ms, end_ms, points, *, now_ms,
    source_lag_seconds=600, expected_cadence_seconds=None, expected_phase_ms=None,
):
    """Audit expected samples on the observed cadence/phase without altering timestamps."""
    start_ms, end_ms = int(start_ms), int(end_ms)
    mature_end_ms = min(end_ms, int(now_ms) - max(0, int(float(source_lag_seconds) * 1000)))
    timestamps = set()
    for item in points:
        try:
            ts = int(item[0])
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
        if start_ms <= ts < mature_end_ms:
            timestamps.add(ts)
    ordered = sorted(timestamps)
    deltas = [r - l for l, r in zip(ordered, ordered[1:]) if r > l]
    observed_cadence_ms = int(round(statistics.median(deltas))) if deltas else None
    try:
        configured = float(expected_cadence_seconds)
    except (TypeError, ValueError, OverflowError):
        configured = 0.0
    cadence_ms = (
        int(round(configured * 1000))
        if math.isfinite(configured) and configured > 0
        else observed_cadence_ms
    )
    if cadence_ms is None or cadence_ms <= 0 or mature_end_ms <= start_ms:
        return {
            "expected_points": 0, "missing_points": 0, "off_grid_points": 0,
            "missing_ranges": [], "observed_intervals": len(deltas),
            "median_interval_seconds": round(observed_cadence_ms / 1000.0, 3) if observed_cadence_ms else None,
            "expected_cadence_seconds": cadence_ms / 1000.0 if cadence_ms else None,
            "timestamp_phase_ms": None, "timestamp_phase_assessment": "insufficient_samples",
        }

    # Most common epoch remainder is the real poll phase. Resolve ties using
    # the earliest source timestamp so short chunks remain deterministic.
    phase_counts = {}
    for ts in ordered:
        phase = ts % cadence_ms
        phase_counts[phase] = phase_counts.get(phase, 0) + 1
    try:
        persisted_phase = int(expected_phase_ms) % cadence_ms if expected_phase_ms is not None else None
    except (TypeError, ValueError, OverflowError):
        persisted_phase = None
    first_phase = ordered[0] % cadence_ms if ordered else 0
    phase_ms = (
        persisted_phase
        if persisted_phase is not None
        else min(
            phase_counts,
            key=lambda phase: (-phase_counts[phase], phase != first_phase, phase),
        ) if phase_counts else 0
    )
    first_expected = start_ms + ((phase_ms - start_ms) % cadence_ms)
    expected_count = (
        ((mature_end_ms - 1 - first_expected) // cadence_ms) + 1
        if first_expected < mature_end_ms else 0
    )
    tolerance_ms = max(250, min(1500, int(cadence_ms * 0.10)))
    observed_slots = set()
    off_grid = 0
    for ts in ordered:
        slot = int(round((ts - first_expected) / cadence_ms))
        expected_ts = first_expected + slot * cadence_ms
        if 0 <= slot < expected_count and abs(ts - expected_ts) <= tolerance_ms:
            observed_slots.add(slot)
        else:
            off_grid += 1

    missing = [i for i in range(expected_count) if i not in observed_slots]
    ranges = []
    if missing:
        runs = []
        first = previous = missing[0]
        for index in missing[1:]:
            if index == previous + 1:
                previous = index
            else:
                runs.append((first, previous))
                first = previous = index
        runs.append((first, previous))
        # Coalesce nearby misses into bounded repair requests, not one row per poll.
        merge_slots = max(1, int(math.ceil(120_000 / cadence_ms)))
        merged = []
        for first, last in runs:
            if merged and first - merged[-1][1] <= merge_slots:
                merged[-1] = (merged[-1][0], last)
            else:
                merged.append((first, last))
        ranges = [
            [int(first_expected + first * cadence_ms), int(first_expected + (last + 1) * cadence_ms)]
            for first, last in merged
        ]

    return {
        "expected_points": int(expected_count),
        "missing_points": int(len(missing)),
        "off_grid_points": int(off_grid),
        "missing_ranges": ranges,
        "observed_intervals": len(deltas),
        "median_interval_seconds": round(observed_cadence_ms / 1000.0, 3) if observed_cadence_ms else None,
        "expected_cadence_seconds": round(cadence_ms / 1000.0, 3),
        "timestamp_phase_ms": int(phase_ms),
        "timestamp_phase_assessment": "assessed",
    }


def _expected_source_grid(cfg, graph, store):
    """Return only verified cadence/phase; let new stores infer cadence from source samples."""
    candidate = graph.get("expected_cadence_seconds")
    try:
        cadence = float(candidate)
    except (TypeError, ValueError, OverflowError):
        cadence = 0.0
    if math.isfinite(cadence) and cadence > 0:
        try:
            phase = graph.get("expected_phase_ms")
            return cadence, int(phase) if phase is not None else None
        except (TypeError, ValueError, OverflowError):
            return cadence, None
    try:
        metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        coverage = metadata.get("coverage") or {}
        cadence = float(coverage.get("inferred_cadence_seconds"))
        phase = coverage.get("timestamp_phase_ms")
        if math.isfinite(cadence) and cadence > 0:
            return cadence, int(phase) if phase is not None else None
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    return None, None


def _audit_stored_history_ranges(cfg, graph, ranges, store, *, now_ms):
    """Second-pass audit so entirely empty chunks are detectable after cadence is learned."""
    cadence_seconds, phase_ms = _expected_source_grid(cfg, graph, store)
    if cadence_seconds is None or cadence_seconds <= 0:
        return {"expected_points": 0, "missing_points": 0, "gap_ranges_queued": 0}
    invalid_states = ("future_timestamp",)
    invalid_placeholders = ",".join("?" for _ in invalid_states)
    totals = {"expected_points": 0, "missing_points": 0, "gap_ranges_queued": 0}
    for start, end in ranges:
        start, end = int(start), int(end)
        timestamps = set()
        for path in (store.hot_path, store.cold_path):
            if not path.is_file():
                continue
            with store._connect(path) as conn:
                query = (
                    "SELECT timestamp_ms FROM raw_points "
                    f"WHERE timestamp_ms>=? AND timestamp_ms<? AND grid_status NOT IN ({invalid_placeholders}) "
                    "ORDER BY timestamp_ms"
                )
                timestamps.update(
                    int(row[0]) for row in conn.execute(
                        query, (start, end, *invalid_states)
                    )
                )
        points = [(timestamp, 0) for timestamp in sorted(timestamps)]
        audit = _expected_grid_coverage(
            start, end, points,
            now_ms=int(now_ms),
            source_lag_seconds=float(cfg.get("expected_source_lag_seconds", 600)),
            expected_cadence_seconds=cadence_seconds,
            expected_phase_ms=phase_ms,
        )
        totals["expected_points"] += int(audit.get("expected_points", 0))
        totals["missing_points"] += int(audit.get("missing_points", 0))
        with store._connect(store.hot_path) as ledger:
            row = ledger.execute(
                "SELECT status,historical_backfill FROM collection_chunks WHERE start_ms=? AND end_ms=?",
                (start, end),
            ).fetchone()
        if not row or str(row[0]) != "success":
            # Never overwrite a transport/auth failure with a successful audit.
            continue
        store.record_chunk(
            start, end, "success",
            historical_backfill=bool(row[1]),
            attempts=0,
            stats=audit,
        )
        for gap_start, gap_end in audit.get("missing_ranges", []):
            gap_start = max(start, int(gap_start))
            gap_end = min(end, int(gap_end))
            if gap_end <= gap_start:
                continue
            store.record_chunk(
                gap_start, gap_end, "failed",
                historical_backfill=bool(row[1]),
                attempts=0,
                stats={},
                error="Full-history audit found a missing source interval; queued for targeted recovery.",
            )
            totals["gap_ranges_queued"] += 1
    return totals


def _fetch(client, graph, ranges, cfg, store, query_hash, *, historical_ranges=None, request_semaphore=None, progress_callback=None):
    ranges = list(dict.fromkeys((int(start), int(end)) for start, end in ranges if end > start))
    if not ranges:
        return {
            "received": 0, "inserted": 0, "already_present": 0,
            "duplicates_in_batch": 0, "conflicts": 0, "invalid": 0,
            "failed_chunks": 0, "retried_chunks": 0, "retries_total": 0,
            "expected_points": 0, "missing_points": 0, "off_grid_points": 0, "gap_ranges_queued": 0,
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
        "gap_ranges_queued": 0,
    }
    cadence_seconds, phase_ms = _expected_source_grid(cfg, graph, store)
    completed_ranges = 0

    print(
        f"{graph['graph_id']}: fetching {len(ranges)} chunks with {workers} workers "
        f"(maxDataPoints={max_points:,}; chunk target={chunk_days} days)"
    )
    historical_ranges = historical_ranges or set()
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
            minimum_split_seconds=minimum_split_seconds,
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
                    stats = store.insert_points(
                        points, query_hash,
                        historical_backfill=historical_backfill,
                        max_source_lag_seconds=float(cfg.get("max_source_lag_seconds", 1800)),
                        future_tolerance_seconds=float(cfg.get("future_timestamp_tolerance_seconds", 120)),
                    )
                    timing_stats = _expected_grid_coverage(
                        start, end, points,
                        now_ms=int(time.time() * 1000),
                        source_lag_seconds=float(cfg.get("expected_source_lag_seconds", 600)),
                        expected_cadence_seconds=cadence_seconds,
                        expected_phase_ms=phase_ms,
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
                    else:
                        # Retrieval succeeded. Conflicts and invalid values are
                        # quality findings; retrying the same source range cannot
                        # repair them.
                        store.record_chunk(
                            start, end, "success", historical_backfill=historical_backfill,
                            attempts=request_count, stats=stats
                        )
                        for gap_start, gap_end in stats.get("missing_ranges", []):
                            gap_start = max(start, int(gap_start))
                            gap_end = min(end, int(gap_end))
                            if gap_end <= gap_start:
                                continue
                            gap_stats = stats if (gap_start, gap_end) == (start, end) else {}
                            store.record_chunk(
                                gap_start, gap_end, "failed",
                                historical_backfill=historical_backfill,
                                attempts=0,
                                stats=gap_stats,
                                error="Timestamp cadence audit detected missing source samples; queued for targeted recovery.",
                            )
                            totals["gap_ranges_queued"] += 1
                    for key in ("received", "inserted", "already_present", "duplicates_in_batch", "conflicts", "invalid",
                                "expected_points", "missing_points", "off_grid_points"):
                        totals[key] += stats.get(key, 0)
                    totals["retried_chunks"] += int(retries_used > 0)
                    totals["retries_total"] += retries_used
                    totals["observed_intervals"] = totals.get("observed_intervals", 0) + stats.get("observed_intervals", 0)
                    outcome = "partial_failure" if errors and stats.get("inserted", 0) else "failed" if errors else "gap_recovery_queued" if stats.get("missing_points", 0) else "success"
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
                    completed_ranges += 1
                    if progress_callback is not None:
                        try:
                            progress_callback({
                                "graph_id": graph["graph_id"],
                                "chunk_start_ms": int(start),
                                "chunk_end_ms": int(end),
                                "completed_chunks": completed_ranges,
                                "total_chunks": len(ranges),
                            })
                        except Exception:
                            pass
                    del future
            completed.clear()
            while len(pending) < workers and submit_next(pool, range_iterator, pending):
                pass
    return totals


def _collect_graph_with_store(cfg, graph, store, request_semaphore=None):
    now_ms = int(time.time() * 1000)
    started = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    mode = "initial"
    start_ms = max(0, now_ms - int(cfg.get("initial_history_days", 100)) * 86400000)
    try:
        last = store.latest_timestamp()
        metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        initial = metadata.get("initial_collection") or {}
        initial_status = str(initial.get("status") or "not_started").casefold()
        initial_complete = initial_status in {"success", "success_with_quality_warnings"}
        has_initial_bounds = (
            initial.get("requested_from_ms") is not None
            and initial.get("requested_to_ms") is not None
        )
        initial_in_progress = (
            initial_status in {"initial_backfill", "partial_history", "partial"}
            or (initial_status == "error" and has_initial_bounds)
        )
        has_chunk_history = store.has_chunk_history()
        if initial_in_progress or (has_chunk_history and not initial_complete and last is None):
            mode = "recovery"
        elif last is not None or initial_complete:
            mode = "incremental"
        else:
            mode = "initial"

        if last is None and mode == "initial":
            start_ms = max(0, now_ms - int(cfg.get("initial_history_days", 100)) * 86400000)
        elif last is None:
            # A fully successful but empty initial history must not cause the
            # Collector to re-request 100 days on every two-minute cycle.
            start_ms = max(0, now_ms - max(60, int(cfg.get("incremental_overlap_seconds", 900))) * 1000)
        else:
            # Small overlap catches delayed writes and boundary jitter without
            # downloading two days of already stored observations every cycle.
            overlap_seconds = max(60, int(
                graph.get("incremental_overlap_seconds", cfg.get("incremental_overlap_seconds", 900))
            ))
            start_ms = max(0, last - overlap_seconds * 1000)

        if mode == "initial":
            store.mark_initial_collection_started(
                start_ms, now_ms, chunk_days=int(cfg.get("chunk_days", 5))
            )
        current_ranges = _chunk_ranges(
            start_ms, now_ms, int(cfg.get("chunk_days", 5))
        )
        # Reconstruct any chunk ledger rows missing because the process was
        # interrupted while recording the original range list. Existing success
        # and failure rows are preserved; only absent ranges are inserted.
        initial = metadata.get("initial_collection") or {}
        initial_start = initial.get("requested_from_ms")
        initial_end = initial.get("requested_to_ms")
        initial_chunk_days = initial.get("chunk_days")
        if (
            mode == "recovery"
            and initial_in_progress
            and initial_start is not None
            and initial_end is not None
            and initial_chunk_days is not None
            and int(initial_end) > int(initial_start)
        ):
            expected_initial_ranges = _chunk_ranges(
                int(initial_start), int(initial_end), int(initial_chunk_days)
            )
            repaired_rows = store.ensure_initial_backfill_chunks(expected_initial_ranges)
            if repaired_rows:
                print(
                    f"{graph['graph_id']}: reconstructed {repaired_rows} missing initial-backfill ledger range(s)"
                )
            has_chunk_history = store.has_chunk_history()
        recovery_limit = max(1, min(100, int(cfg.get("max_recovery_chunks_per_cycle", 2))))
        recovery_records = store.pending_chunk_records(limit=recovery_limit)
        recovery_ranges = [(start, end) for start, end, _historical in recovery_records]
        ranges = list(dict.fromkeys(recovery_ranges + current_ranges))
        historical_ranges = {
            (start, end) for start, end, historical in recovery_records if historical
        }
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
        summary = _fetch(
            client, graph, ranges, cfg, store, query_hash,
            historical_ranges=historical_ranges,
            request_semaphore=request_semaphore,
        )
        cold_moved = store.move_expired(now_ms, refresh=False)
        coverage = store.refresh_metadata()
        ledger_cleanup = store.prune_ledgers(int(cfg.get("ledger_retention_days", 30)))
        pending_after = len(store.pending_chunks(limit=100))
        with store._connect(store.hot_path) as ledger:
            unresolved_after = int(ledger.execute(
                """SELECT COUNT(*) FROM collection_chunks
                   WHERE status!='success'"""
            ).fetchone()[0] or 0)

        quality = {
            "chunks_total": len(ranges),
            "chunks_failed": summary["failed_chunks"],
            "chunks_retried": summary["retried_chunks"],
            "retries_total": summary["retries_total"],
            "recovery_chunks_attempted": len(recovery_ranges),
            "recovery_chunks_pending": pending_after,
            "unresolved_chunks": unresolved_after,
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
        quality_warnings = summary["conflicts"] > 0 or summary["invalid"] > 0
        completed_status = "success_with_quality_warnings" if quality_warnings else "success"
        status = (
            ("partial_history" if incomplete else completed_status)
            if mode in {"initial", "recovery"}
            else ("partial" if incomplete else completed_status)
        )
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


def collect_graph(cfg, graph, request_semaphore=None):
    store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)), initialize=False)
    try:
        with store.single_instance_lock():
            store.initialize()
            return _collect_graph_with_store(cfg, graph, store, request_semaphore=request_semaphore)
    except RuntimeError as exc:
        print(f"SKIP {graph['graph_id']}: {exc}")
        return False



def _merge_collection_totals(target: dict, source: dict) -> None:
    for key, value in source.items():
        if isinstance(value, (int, float)) and key != "median_interval_seconds":
            target[key] = int(target.get(key, 0)) + int(value)


def run_history_backfill(graph_ids=None, *, days: int = 100, progress_callback=None) -> dict:
    """Re-fetch the full last N days once and repair timestamp gaps found in those chunks."""
    cfg = load_registry()
    days = max(1, min(100, int(days)))
    selected = set(str(value).strip() for value in (graph_ids or []) if str(value).strip())
    registry_graphs = cfg["graphs"]
    unknown = selected - {str(graph["graph_id"]) for graph in registry_graphs}
    if unknown:
        raise ValueError("Unknown Formula V4 graph id(s): " + ", ".join(sorted(unknown)))
    graphs = [graph for graph in registry_graphs if not selected or graph["graph_id"] in selected]
    if not graphs:
        raise ValueError("No Formula V4 graphs were selected.")

    now_ms = int(time.time() * 1000)
    start_ms = max(0, now_ms - days * 86_400_000)
    chunk_days = max(1, int(cfg.get("chunk_days", 5)))
    recovery_passes = max(1, min(3, int(cfg.get("manual_backfill_gap_recovery_passes", 2))))
    results = []
    initial_total = sum(len(_chunk_ranges(start_ms, now_ms, chunk_days)) for _ in graphs)
    progress_state = {"completed": 0, "total": initial_total}

    def notify(event: dict) -> None:
        if progress_callback is None:
            return
        try:
            progress_callback({
                **event,
                "completed_chunks_total": progress_state["completed"] + int(event.get("completed_chunks", 0)),
                "total_chunks": progress_state["total"],
                "total_graphs": len(graphs),
            })
        except Exception:
            pass

    for graph_index, graph in enumerate(graphs, start=1):
        graph_id = graph["graph_id"]
        store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)), initialize=False)
        graph_result = {
            "graph_id": graph_id, "status": "failed",
            "requested_from_ms": start_ms, "requested_to_ms": now_ms, "requested_days": days,
            "chunks_requested": 0, "chunks_recovery_attempted": 0,
            "pending_recovery_chunks": 0, "unresolved_chunks": 0,
            "points_received": 0, "points_inserted": 0, "points_already_present": 0,
            "missing_grid_points": 0, "gap_ranges_queued": 0, "error": None,
        }
        try:
            with store.single_instance_lock(wait_seconds=float(cfg.get("manual_backfill_lock_wait_seconds", 120))):
                store.initialize()
                store.mark_initial_collection_started(
                    start_ms, now_ms, chunk_days=chunk_days
                )
                query_hash = hashlib.sha256((ROOT / graph["query_file"]).read_bytes()).hexdigest()
                client = _client(cfg)
                ranges = _chunk_ranges(start_ms, now_ms, chunk_days)
                historical_ranges = set(ranges)
                graph_result["chunks_requested"] = len(ranges)
                if progress_callback is not None:
                    try:
                        progress_callback({
                            "phase": "fetching_100_day_history",
                            "graph_id": graph_id, "graph_index": graph_index,
                            "total_graphs": len(graphs),
                            "completed_chunks_total": progress_state["completed"],
                            "total_chunks": progress_state["total"],
                        })
                    except Exception:
                        pass

                summary = _fetch(
                    client, graph, ranges, cfg, store, query_hash,
                    historical_ranges=historical_ranges,
                    progress_callback=lambda event: notify({
                        **event, "phase": "fetching_100_day_history", "graph_index": graph_index,
                    }),
                )
                progress_state["completed"] += len(ranges)
                store.refresh_metadata()
                stored_audit = _audit_stored_history_ranges(
                    cfg, graph, ranges, store, now_ms=now_ms
                )
                _merge_collection_totals(summary, stored_audit)

                # Re-fetch detected holes in bounded passes. Any ranges still
                # unresolved remain in the durable ledger for the normal loop.
                for recovery_pass in range(1, recovery_passes + 1):
                    with store._connect(store.hot_path) as ledger:
                        pending_rows = ledger.execute(
                            """SELECT start_ms,end_ms,historical_backfill FROM collection_chunks
                               WHERE status IN ('failed','in_progress','partial') AND attempts < 12
                                 AND end_ms > ? AND start_ms < ?
                               ORDER BY updated_at_utc ASC,start_ms ASC LIMIT 100""",
                            (start_ms, now_ms),
                        ).fetchall()
                    pending = [
                        (int(row[0]), int(row[1]), bool(row[2]))
                        for row in pending_rows
                    ]
                    if not pending:
                        break
                    recovery_ranges = [(start, end) for start, end, _historical in pending]
                    if not recovery_ranges:
                        break
                    progress_state["total"] += len(recovery_ranges)
                    historical_recovery = {
                        (start, end) for start, end, historical in pending if historical
                    }
                    graph_result["chunks_recovery_attempted"] += len(recovery_ranges)
                    before_pending = len(pending)
                    recovered = _fetch(
                        client, graph, recovery_ranges, cfg, store, query_hash,
                        historical_ranges=historical_recovery,
                        progress_callback=lambda event: notify({
                            **event, "phase": f"repairing_missing_ranges_{recovery_pass}", "graph_index": graph_index,
                        }),
                    )
                    progress_state["completed"] += len(recovery_ranges)
                    _merge_collection_totals(summary, recovered)
                    with store._connect(store.hot_path) as ledger:
                        after_pending = int(ledger.execute(
                            """SELECT COUNT(*) FROM collection_chunks
                               WHERE status IN ('failed','in_progress','partial') AND attempts < 12
                                 AND end_ms > ? AND start_ms < ?""",
                            (start_ms, now_ms),
                        ).fetchone()[0] or 0)
                    if after_pending >= before_pending and recovery_pass >= recovery_passes:
                        break

                cold_moved = store.move_expired(now_ms, refresh=False)
                coverage = store.refresh_metadata()
                with store._connect(store.hot_path) as conn:
                    pending_after = int(conn.execute(
                        """SELECT COUNT(*) FROM collection_chunks
                           WHERE status IN ('failed','in_progress','partial') AND attempts < 12
                             AND end_ms > ? AND start_ms < ?""",
                        (start_ms, now_ms),
                    ).fetchone()[0] or 0)
                    unresolved_after = int(conn.execute(
                        """SELECT COUNT(*) FROM collection_chunks
                           WHERE status!='success' AND end_ms > ? AND start_ms < ?""",
                        (start_ms, now_ms),
                    ).fetchone()[0] or 0)
                    warning_counts = conn.execute(
                        """SELECT COALESCE(SUM(conflicts),0),COALESCE(SUM(invalid_points),0)
                           FROM collection_chunks
                           WHERE historical_backfill=1 AND end_ms > ? AND start_ms < ?""",
                        (start_ms, now_ms),
                    ).fetchone()

                # Historical holes detected on the first fetch are informational
                # once every targeted repair range has been resolved.
                incomplete = pending_after > 0 or unresolved_after > 0
                quality_warnings = (
                    summary.get("conflicts", 0) > 0
                    or summary.get("invalid", 0) > 0
                    or bool(warning_counts and (warning_counts[0] or warning_counts[1]))
                )
                status = "partial" if incomplete else "success_with_quality_warnings" if quality_warnings else "success"
                quality = {
                    **summary,
                    "requested_days": days,
                    "requested_from_ms": start_ms,
                    "requested_to_ms": now_ms,
                    "chunks_requested": len(ranges),
                    "chunks_recovery_attempted": graph_result["chunks_recovery_attempted"],
                    "pending_recovery_chunks": pending_after,
                    "unresolved_chunks": unresolved_after,
                    "coverage_ratio": coverage.get("coverage_ratio"),
                    "coverage_percent": coverage.get("coverage_percent"),
                    "inferred_cadence_seconds": coverage.get("inferred_cadence_seconds"),
                    "cold_points_moved": cold_moved,
                }
                initial = json.loads(store.metadata_path.read_text(encoding="utf-8")).get("initial_collection") or {}
                run_mode = "recovery" if initial.get("status") in {"initial_backfill", "partial_history", "partial", "error"} else "manual_backfill"
                store.record_run(run_mode, start_ms, now_ms, summary.get("received", 0), summary.get("inserted", 0), status, quality=quality)
                metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
                metadata["last_100_day_backfill"] = {
                    "status": status, "requested_days": days,
                    "requested_from_ms": start_ms, "requested_to_ms": now_ms,
                    "completed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                    "points_received": summary.get("received", 0),
                    "points_inserted": summary.get("inserted", 0),
                    "points_already_present": summary.get("already_present", 0),
                    "missing_grid_points": summary.get("missing_points", 0),
                    "gap_ranges_queued": summary.get("gap_ranges_queued", 0),
                    "pending_recovery_chunks": pending_after,
                    "coverage_percent": coverage.get("coverage_percent"),
                }
                store._write_metadata(metadata)
                graph_result.update({
                    "status": status,
                    "pending_recovery_chunks": pending_after,
                    "unresolved_chunks": unresolved_after,
                    "points_received": summary.get("received", 0),
                    "points_inserted": summary.get("inserted", 0),
                    "points_already_present": summary.get("already_present", 0),
                    "missing_grid_points": summary.get("missing_points", 0),
                    "gap_ranges_queued": summary.get("gap_ranges_queued", 0),
                    "coverage_percent": coverage.get("coverage_percent"),
                    "inferred_cadence_seconds": coverage.get("inferred_cadence_seconds"),
                    "quality": quality,
                })
        except Exception as exc:
            graph_result["error"] = f"{type(exc).__name__}: {exc}"
            graph_result["status"] = "failed"
        results.append(graph_result)
        if progress_callback is not None:
            try:
                progress_callback({
                    "phase": "graph_complete", "graph_id": graph_id,
                    "graph_index": graph_index, "completed_graphs": graph_index,
                    "total_graphs": len(graphs),
                    "completed_chunks_total": progress_state["completed"],
                    "total_chunks": progress_state["total"],
                })
            except Exception:
                pass

    failed = sum(1 for item in results if item["status"] == "failed")
    partial = sum(1 for item in results if item["status"] == "partial")
    final_status = "failed" if failed == len(results) else "completed_with_gaps" if failed or partial else "succeeded"
    return {
        "status": final_status, "requested_days": days, "graphs": results,
        "completed_graphs": len(results) - failed, "total_graphs": len(results),
        "completed_chunks": progress_state["completed"], "total_chunks": progress_state["total"],
    }


def run_once(graph_ids=None):
    cfg = load_registry()
    wanted = set(graph_ids or [])
    graphs = [graph for graph in cfg["graphs"] if not wanted or graph["graph_id"] in wanted]
    unknown = wanted - {graph["graph_id"] for graph in cfg["graphs"]}
    if unknown:
        raise ValueError("Unknown graph ids: " + ", ".join(sorted(unknown)))
    graph_workers = max(1, min(16, int(cfg.get("max_concurrent_graphs", 4)), len(graphs)))
    global_request_limit = max(1, min(64, int(cfg.get("max_concurrent_grafana_requests", 4))))
    request_semaphore = threading.BoundedSemaphore(global_request_limit)
    outcomes = []
    if not graphs:
        return True
    print(
        f"Formula V4 scheduler: {len(graphs)} graph(s), {graph_workers} graph worker(s), "
        f"{global_request_limit} global Grafana request slot(s)"
    )
    with ThreadPoolExecutor(max_workers=graph_workers, thread_name_prefix="v4-graph") as pool:
        futures = {pool.submit(collect_graph, cfg, graph, request_semaphore): graph for graph in graphs}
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
        for graph in graphs:
            store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)), initialize=False)
            try:
                with store.single_instance_lock():
                    store.initialize()
                    retried = store.retry_exhausted_chunks()
                    total += retried
                    print(f"{graph['graph_id']}: manually re-queued {retried} blocked/exhausted chunk(s)")
            except RuntimeError as exc:
                print(f"SKIP {graph['graph_id']}: {exc}")
        print(f"Formula V4 recovery: {total} blocked/exhausted chunk(s) re-queued; normal collector loop can resume.")
        return 0
    if not args.loop:
        return 0 if run_once(args.graph) else 1
    interval = max(1, int(cfg.get("collection_interval_seconds", 120)))
    minimum_pause = max(1.0, float(cfg.get("minimum_cycle_pause_seconds", 5)))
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


if __name__ == "__main__":
    raise SystemExit(main())
