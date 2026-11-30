"""Initial, incremental and recovery collection for Formula V4 graph stores."""
from __future__ import annotations
import hashlib,json,re,time
from datetime import datetime,timezone
from pathlib import Path
from collector.grafana_client import GrafanaClient
from collector.extract import extract_points,EmptyResultError
from collector_v4.storage import GraphStore,ROOT
CONFIG=Path(__file__).with_name("registry.json")
def load_registry():
 cfg=json.loads(CONFIG.read_text(encoding="utf-8")); ids=set()
 for g in cfg.get("graphs",[]):
  if g["graph_id"] in ids: raise ValueError("Duplicate graph_id")
  ids.add(g["graph_id"])
  if not re.fullmatch(r"[A-Za-z0-9_-]+",g["graph_id"]): raise ValueError("Unsafe graph_id")
 return cfg
def _client(cfg): return GrafanaClient.from_endpoint({**cfg,"_endpoint_name":cfg.get("endpoint","main")})
def _body(graph,start_ms,end_ms):
 template=json.loads((ROOT/graph["query_file"]).read_text(encoding="utf-8")); qs=template.get("queries") or []
 if len(qs)!=1: raise ValueError("Each graph query must have exactly one ref")
 q=qs[0]; raw=str(q.get("rawSql") or "")
 if graph["itemid"] not in raw or not re.search(r"history_uint",raw,re.I): raise ValueError("Registry/query source mismatch")
 alias=graph["value_alias"].replace("'","''")
 q["rawSql"]=f\"SELECT clock*1000 AS time, value AS '{alias}' FROM zabbix.history_uint WHERE itemid='{graph['itemid']}' AND clock >= {start_ms//1000} AND clock < {end_ms//1000} ORDER BY clock ASC\"
 q["maxDataPoints"]=2000; q["intervalMs"]=120000
 template["from"]=datetime.fromtimestamp(start_ms/1000,timezone.utc).isoformat(); template["to"]=datetime.fromtimestamp(end_ms/1000,timezone.utc); return template
def _fetch(client,graph,start,end,chunk_days):
 out=[]; step=int(chunk_days*86400000); cur=start
 while cur<end:
  nxt=min(end,cur+step); payload=client.query(_body(graph,cur,nxt));
  try: out.extend(extract_points(payload,["time","clock*1000","Time"],[graph["value_alias"],"value","Value"]))
  except EmptyResultError: pass
  cur=nxt
 return sorted(dict(out).items())
def collect_graph(cfg,graph):
 store=GraphStore(graph,hot_days=int(cfg.get("hot_days",100))); client=_client(cfg); now=int(time.time()*1000); last=store.latest_timestamp(); mode="initial" if last is None else "incremental"; start=now-int(cfg.get("initial_history_days",100))*86400000 if last is None else max(0,last-2*86400000); started=datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z"); qhash=hashlib.sha256((ROOT/graph["query_file"]).read_bytes()).hexdigest()
 try:
  points=_fetch(client,graph,start,now,float(cfg.get("chunk_days",1))); added,conflicts=store.insert_points(points,qhash); first=store.first_timestamp(); status="partial_history" if mode=="initial" and first is not None and first>start+120000 else "success"; store.record_run(mode,start,now,len(points),added,status,started=started); moved=store.move_expired(now); print(f\"{graph['graph_id']}: {mode} received={len(points)} inserted={added} conflicts={conflicts} cold_moved={moved} status={status} latest={store.latest_timestamp()}\"); return True
 except Exception as e:
  store.record_run(mode,start,now,0,0,"error",str(e),started=started); print(f\"ERROR {graph['graph_id']}: {type(e).__name__}: {e}\"); return False
def run_once(graph_ids=None):
 cfg=load_registry(); wanted=set(graph_ids or []); gs=[g for g in cfg["graphs"] if not wanted or g["graph_id"] in wanted]; unknown=wanted-{g["graph_id"] for g in cfg["graphs"]}
 if unknown: raise ValueError("Unknown graph ids: "+", ".join(sorted(unknown)))
 return all(collect_graph(cfg,g) for g in gs)
def main():
 import argparse
 p=argparse.ArgumentParser(description="Formula V4 isolated raw collector"); p.add_argument("--graph",action="append"); p.add_argument("--loop",action="store_true"); a=p.parse_args(); cfg=load_registry()
 if not a.loop:return 0 if run_once(a.graph) else 1
 while True: run_once(a.graph); time.sleep(int(cfg.get("collection_interval_seconds",120)))
if __name__=="__main__":raise SystemExit(main())
