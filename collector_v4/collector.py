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

def _body(graph, start_ms, end_ms):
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
    query["maxDataPoints"] = 2000
    query["intervalMs"] = 120000
    template["from"] = datetime.fromtimestamp(start_ms / 1000, timezone.utc).isoformat()
    template["to"] = datetime.fromtimestamp(end_ms / 1000, timezone.utc).isoformat()
    return template

def _fetch(client, graph, start_ms, end_ms, chunk_days):
    points = []
    chunk_ms = int(chunk_days * 86400000)
    cursor = start_ms
    while cursor < end_ms:
        stop = min(end_ms, cursor + chunk_ms)
        payload = client.query(_body(graph, cursor, stop))
        try:
            points.extend(extract_points(payload, ["time", "clock*1000", "Time"], [graph["value_alias"], "value", "Value"]))
        except EmptyResultError:
            # A successful empty response for a historical chunk is legitimate.
            pass
        cursor = stop
    return sorted(dict(points).items())

def collect_graph(cfg, graph):
    store = GraphStore(graph, hot_days=int(cfg.get("hot_days", 100)))
    client = _client(cfg)
    now_ms = int(time.time() * 1000)
    last = store.latest_timestamp()
    mode = "initial" if last is None else "incremental"
    start_ms = (now_ms - int(cfg.get("initial_history_days", 100)) * 86400000) if last is None else max(0, last - 2 * 86400000)
    started = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    query_hash = hashlib.sha256((ROOT / graph["query_file"]).read_bytes()).hexdigest()
    try:
        points = _fetch(client, graph, start_ms, now_ms, float(cfg.get("chunk_days", 1)))
        inserted, conflicts = store.insert_points(points, query_hash)
        first = store.first_timestamp()
        status = "partial_history" if mode == "initial" and (first is None or first > start_ms + 120000) else "success"
        store.record_run(mode, start_ms, now_ms, len(points), inserted, status, started=started)
        cold_moved = store.move_expired(now_ms)
        print(f"{graph['graph_id']}: mode={mode} received={len(points)} inserted={inserted} conflicts={conflicts} cold_moved={cold_moved} status={status} latest={store.latest_timestamp()}")
        if conflicts:
            print(f"WARNING: {conflicts} value conflicts logged for {graph['graph_id']}")
        return True
    except Exception as exc:
        store.record_run(mode, start_ms, now_ms, 0, 0, "error", str(exc), started=started)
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
