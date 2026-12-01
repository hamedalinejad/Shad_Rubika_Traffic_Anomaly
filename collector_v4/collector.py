"""Initial, incremental and recovery collection for Formula V4 graph stores."""
from __future__ import annotations
import hashlib, json, re, sys, time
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
        f"SELECT clock*1000 AS time, value AS '{alias}' "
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
                points = extract_points(payload, ["time", "clock*1000", "Time"], [graph["value_alias"], "value", "Value"])
            except EmptyResultError:
                points = []
            return points, attempt
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(8.0, 0.75 * (2 ** attempt)))
    raise RuntimeError(f"chunk {start_ms}..{end_ms} failed after {retries + 1} attempts: {last_error}") from last_error


def _fetch(client, graph, start_ms, end_ms, cfg, store, query_hash):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    chunk_days = max(1, int(cfg.get("chunk_days", 5)))
    chunk_ms = chunk_days * 86400000
    workers = max(1, min(8, int(cfg.get("initial_fetch_workers", 4))))
    retries = max(0, min(5, int(cfg.get("chunk_retries", 3))))
    ranges = [(cursor, min(end_ms, cursor + chunk_ms)) for cursor in range(start_ms, end_ms, chunk_ms)]
    expected_cadence = max(1, int(cfg.get("expected_cadence_seconds", 120)))
    max_points = max(2000, int(chunk_ms / 1000 / min(expected_cadence, 10) * 1.5))
    totals = {"received": 0, "inserted": 0, "conflicts": 0, "failed_chunks": 0, "retried_chunks": 0}
    print(f"{graph['graph_id']}: fetching {len(ranges)} chunks with {workers} workers ({chunk_days} days/request)")
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="v4-fetch") as pool:
        futures = {pool.submit(_fetch_chunk, client, graph, start, stop, max_points, retries): (start, stop) for start, stop in ranges}
        for future in as_completed(futures):
            start, stop = futures[future]
            try:
                points, attempts = future.result()
                inserted, conflicts = store.insert_points(points, query_hash)
                totals["received"] += len(points)
                totals["inserted"] += inserted
                totals["conflicts"] += conflicts
                totals["retried_chunks"] += int(attempts > 0)
                print(f"{graph['graph_id']}: {datetime.fromtimestamp(start/1000,timezone.utc):%Y-%m-%d} received={len(points)} inserted={inserted} retries={attempts} conflicts={conflicts}")
            except Exception as exc:
                totals["failed_chunks"] += 1
                print(f"ERROR {graph['graph_id']} chunk {start}..{stop}: {type(exc).__name__}: {exc}")
    return totals


def collect_graph(cfg, graph):
    store = None
    now_ms = int(time.time() * 1000)
    started = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    mode = "initial"
    start_ms = max(0, now_ms - int(cfg.get("initial_history_days", 100)) * 86400000)
    try:
        store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)))
        client = _client(cfg)
        last = store.latest_timestamp()
        mode = "initial" if last is None else "incremental"
        start_ms = max(0, now_ms - int(cfg.get("initial_history_days", 100)) * 86400000) if last is None else max(0, last - 2 * 86400000)
        query_hash = hashlib.sha256((ROOT / graph["query_file"]).read_bytes()).hexdigest()
        summary = _fetch(client, graph, start_ms, now_ms, cfg, store, query_hash)
        store.refresh_metadata()
        quality = {
            "chunks_total": len(range(start_ms, now_ms, max(1, int(cfg.get("chunk_days", 5))) * 86400000)),
            "chunks_failed": summary["failed_chunks"],
            "chunks_retried": summary["retried_chunks"],
            "points_received": summary["received"],
            "points_inserted": summary["inserted"],
            "conflicting_values": summary["conflicts"],
            "coverage_ratio": (json.loads(store.metadata_path.read_text(encoding="utf-8")).get("coverage") or {}).get("coverage_ratio"),
            "coverage_basis": "unique timestamps / expected timestamps from median observed cadence; no fixed phase",
        }
        incomplete = summary["failed_chunks"] > 0 or summary["conflicts"] > 0 or summary["received"] == 0
        status = ("partial_history" if incomplete else "success") if mode == "initial" else ("partial" if incomplete else "success")
        store.record_run(mode, start_ms, now_ms, summary["received"], summary["inserted"], status, started=started, quality=quality)
        cold_moved = store.move_expired(now_ms)
        print(f"{graph['graph_id']}: mode={mode} received={summary['received']} inserted={summary['inserted']} retries={summary['retried_chunks']} failed={summary['failed_chunks']} conflicts={summary['conflicts']} cold_moved={cold_moved} status={status} coverage={(quality['coverage_ratio'] or 0):.2%} latest={store.latest_timestamp()}")
        return summary["failed_chunks"] == 0
    except Exception as exc:
        if store is not None:
            try:
                store.record_run(mode, start_ms, now_ms, 0, 0, "error", str(exc), started=started)
            except Exception as record_exc:
                print(f"ERROR {graph['graph_id']}: unable to record failed run: {record_exc}")
        print(f"ERROR {graph['graph_id']}: {type(exc).__name__}: {exc}")
        return False

def run_once(graph_ids=None):
    cfg = load_registry()
    wanted = set(graph_ids or [])
    graphs = [g for g in cfg["graphs"] if not wanted or g["graph_id"] in wanted]
    unknown = wanted - {g["graph_id"] for g in cfg["graphs"]}
    if unknown:
        raise ValueError("Unknown graph ids: " + ", ".join(sorted(unknown)))
    outcomes = [collect_graph(cfg, graph) for graph in graphs]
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
    while True:
        run_once(args.graph)
        time.sleep(int(cfg.get("collection_interval_seconds", 120)))

if __name__ == "__main__":
    raise SystemExit(main())
