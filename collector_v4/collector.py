"""Initial, incremental and recovery collection for Formula V4 graph stores."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

# Make direct execution independent of the caller's current working directory.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from collector.grafana_client import GrafanaClient
from collector.extract import extract_points, EmptyResultError
from collector_v4.storage import GraphStore, ROOT

CONFIG = Path(__file__).with_name("registry.json")


def load_registry():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    seen = set()
    for graph in cfg.get("graphs", []):
        graph_id = graph["graph_id"]
        if graph_id in seen or not re.fullmatch(r"[A-Za-z0-9_-]+", graph_id):
            raise ValueError(f"Duplicate or unsafe graph id: {graph_id}")
        seen.add(graph_id)
    return cfg


def _client(cfg):
    return GrafanaClient.from_endpoint({**cfg, "_endpoint_name": cfg.get("endpoint", "main")})


def _body(graph, start_ms, end_ms, max_points):
    template = json.loads((ROOT / graph["query_file"]).read_text(encoding="utf-8"))
    queries = template.get("queries") or []
    if len(queries) != 1:
        raise ValueError(f"{graph['graph_id']}: expected one datasource query")
    query = queries[0]
    source_sql = str(query.get("rawSql") or "")
    if graph["itemid"] not in source_sql or not re.search(r"history_uint", source_sql, re.I):
        raise ValueError(f"{graph['graph_id']}: registry does not match configured SQL source")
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


def _fetch_chunk(client, graph, start_ms, end_ms, max_points, retries):
    last_error = None
    for attempt in range(retries + 1):
        try:
            payload = client.query(_body(graph, start_ms, end_ms, max_points))
            try:
                points = extract_points(
                    payload,
                    ["time", "clock*1000", "Time"],
                    [graph["value_alias"], "value", "Value"],
                    preserve_raw_values=True,
                )
            except EmptyResultError:
                points = []
            return points, attempt
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(8.0, 0.75 * (2 ** attempt)))
    raise RuntimeError(
        f"chunk {start_ms}..{end_ms} failed after {retries + 1} attempts: {last_error}"
    ) from last_error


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


def _expected_grid_coverage(start_ms, end_ms, points, *, now_ms, source_lag_seconds=600):
    """Audit the canonical 120s/:01 grid, excluding the still-maturing source tail."""
    interval_ms = 120_000
    phase_ms = 60_000
    mature_end_ms = min(int(end_ms), int(now_ms) - max(0, int(source_lag_seconds)) * 1000)
    first = int(start_ms) + ((phase_ms - int(start_ms)) % interval_ms)
    if mature_end_ms <= first:
        expected = []
    else:
        expected = range(first, mature_end_ms, interval_ms)
    expected_set = set(expected)
    actual = set()
    off_grid = 0
    for item in points:
        try:
            ts = int(item[0])
        except (TypeError, ValueError, IndexError):
            continue
        if int(start_ms) <= ts < mature_end_ms:
            if ts % interval_ms == phase_ms:
                actual.add(ts)
            else:
                off_grid += 1
    missing = sorted(expected_set - actual)
    ranges = []
    if missing:
        range_start = previous = missing[0]
        for ts in missing[1:]:
            if ts == previous + interval_ms:
                previous = ts
            else:
                ranges.append([range_start, previous])
                range_start = previous = ts
        ranges.append([range_start, previous])
    return {
        "expected_points": len(expected_set),
        "missing_points": len(missing),
        "off_grid_points": off_grid,
        "missing_ranges": ranges[:500],
    }


def _fetch(client, graph, ranges, cfg, store, query_hash, *, historical_ranges=None):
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
    # Mark work before dispatch. If the process is killed mid-request, these
    # ranges remain recoverable on the next collector cycle.
    for start, end in ranges:
        store.record_chunk(start, end, "in_progress", attempts=0)

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="v4-fetch") as pool:
        futures = {
            pool.submit(_fetch_chunk, client, graph, start, end, max_points, retries): (start, end)
            for start, end in ranges
        }
        for future in as_completed(futures):
            start, end = futures[future]
            label = datetime.fromtimestamp(start / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
            try:
                points, attempts = future.result()
                stats = store.insert_points(
                    points, query_hash,
                    historical_backfill=(start, end) in (historical_ranges or set()),
                    max_source_lag_seconds=float(cfg.get("max_source_lag_seconds", 1800)),
                    future_tolerance_seconds=float(cfg.get("future_timestamp_tolerance_seconds", 120)),
                )
                grid_stats = _expected_grid_coverage(
                    start, end, points, now_ms=int(time.time() * 1000),
                    source_lag_seconds=float(cfg.get("expected_source_lag_seconds", 600)),
                )
                stats.update(grid_stats)
                chunk_status = (
                    "partial"
                    if stats["missing_points"] > 0 or stats["conflicts"] > 0 or stats["invalid"] > 0
                    else "success"
                )
                store.record_chunk(
                    start, end, chunk_status, attempts=attempts + 1, stats=stats
                )
                for key in ("received", "inserted", "already_present", "duplicates_in_batch", "conflicts", "invalid",
                            "expected_points", "missing_points", "off_grid_points"):
                    totals[key] += stats.get(key, 0)
                totals["retried_chunks"] += int(attempts > 0)
                totals["retries_total"] += attempts
                print(
                    f"{graph['graph_id']}: {label} received={stats['received']} "
                    f"inserted={stats['inserted']} existing={stats['already_present']} "
                    f"batch_duplicates={stats['duplicates_in_batch']} "
                    f"conflicts={stats['conflicts']} invalid={stats['invalid']} "
                    f"grid_expected={stats['expected_points']} grid_missing={stats['missing_points']} "
                    f"off_grid={stats['off_grid_points']} retries={attempts}"
                )
            except Exception as exc:
                totals["failed_chunks"] += 1
                totals["retried_chunks"] += int(retries > 0)
                totals["retries_total"] += retries
                detail = f"{type(exc).__name__}: {exc}"
                try:
                    failed_grid = _expected_grid_coverage(
                        start, end, [], now_ms=int(time.time() * 1000),
                        source_lag_seconds=float(cfg.get("expected_source_lag_seconds", 600)),
                    )
                    for key in ("expected_points", "missing_points", "off_grid_points"):
                        totals[key] += failed_grid.get(key, 0)
                    store.record_chunk(
                        start, end, "failed", attempts=retries + 1,
                        stats=failed_grid, error=detail
                    )
                except Exception as ledger_exc:
                    detail += f" | recovery-ledger error: {type(ledger_exc).__name__}: {ledger_exc}"
                print(
                    f"ERROR {graph['graph_id']} chunk={label} range={start}..{end}: {detail}"
                )
    return totals


def _collect_graph_with_store(cfg, graph, store):
    now_ms = int(time.time() * 1000)
    started = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    mode = "initial"
    start_ms = max(0, now_ms - int(cfg.get("initial_history_days", 100)) * 86400000)
    try:
        client = _client(cfg)
        last = store.latest_timestamp()
        metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
        initial_status = (metadata.get("initial_collection") or {}).get("status")
        initial_completed_empty = last is None and initial_status == "success"
        mode = "incremental" if last is not None or initial_completed_empty else "initial"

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

        current_ranges = _chunk_ranges(
            start_ms, now_ms, int(cfg.get("chunk_days", 5))
        )
        recovery_limit = max(1, min(100, int(cfg.get("max_recovery_chunks_per_cycle", 2))))
        recovery_ranges = store.pending_chunks(limit=recovery_limit)
        ranges = list(dict.fromkeys(recovery_ranges + current_ranges))
        query_hash = hashlib.sha256((ROOT / graph["query_file"]).read_bytes()).hexdigest()

        historical_ranges = set(recovery_ranges)
        if mode == "initial":
            historical_ranges.update(current_ranges)
        summary = _fetch(
            client, graph, ranges, cfg, store, query_hash,
            historical_ranges=historical_ranges,
        )
        cold_moved = store.move_expired(now_ms, refresh=False)
        coverage = store.refresh_metadata()
        ledger_cleanup = store.prune_ledgers(int(cfg.get("ledger_retention_days", 30)))
        pending_after = len(store.pending_chunks(limit=100))
        with store._connect(store.hot_path) as ledger:
            unresolved_after = int(ledger.execute(
                """SELECT COUNT(*) FROM collection_chunks
                   WHERE status!='success' OR conflicts>0 OR invalid_points>0 OR missing_points>0"""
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
            or summary["conflicts"] > 0
            or summary["invalid"] > 0
            or summary["missing_points"] > 0
        )
        status = (
            ("partial_history" if incomplete else "success")
            if mode == "initial"
            else ("partial" if incomplete else "success")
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


def collect_graph(cfg, graph):
    store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)), initialize=False)
    try:
        with store.single_instance_lock():
            store.initialize()
            return _collect_graph_with_store(cfg, graph, store)
    except RuntimeError as exc:
        print(f"SKIP {graph['graph_id']}: {exc}")
        return False


def run_once(graph_ids=None):
    cfg = load_registry()
    wanted = set(graph_ids or [])
    graphs = [graph for graph in cfg["graphs"] if not wanted or graph["graph_id"] in wanted]
    unknown = wanted - {graph["graph_id"] for graph in cfg["graphs"]}
    if unknown:
        raise ValueError("Unknown graph ids: " + ", ".join(sorted(unknown)))
    graph_workers = max(1, min(16, int(cfg.get("max_concurrent_graphs", 4)), len(graphs)))
    outcomes = []
    if not graphs:
        return True
    print(f"Formula V4 scheduler: {len(graphs)} graph(s), {graph_workers} concurrent graph worker(s)")
    with ThreadPoolExecutor(max_workers=graph_workers, thread_name_prefix="v4-graph") as pool:
        futures = {pool.submit(collect_graph, cfg, graph): graph for graph in graphs}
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
    parser.add_argument("--loop", action="store_true", help="Run repeatedly at configured cadence")
    args = parser.parse_args()
    cfg = load_registry()
    if not args.loop:
        return 0 if run_once(args.graph) else 1
    interval = max(1, int(cfg.get("collection_interval_seconds", 120)))
    while True:
        cycle_started = time.monotonic()
        try:
            run_once(args.graph)
        except Exception as exc:
            # Keep the service loop alive after a transient cycle-level failure.
            print(f"ERROR Formula V4 collector cycle: {type(exc).__name__}: {exc}")
        elapsed = time.monotonic() - cycle_started
        time.sleep(max(0.0, interval - elapsed))


if __name__ == "__main__":
    raise SystemExit(main())
