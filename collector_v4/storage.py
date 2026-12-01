"""Per-graph SQLite storage: 100-day hot window plus unlimited cold history."""
from __future__ import annotations
import json, sqlite3
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
class GraphStore:
    def __init__(self, graph: dict, root: Path | None = None, hot_days: int = 100):
        self.graph=graph; self.root=Path(root or ROOT/"data"/"graphs")/graph["graph_id"]
        self.hot_path=self.root/"hot"/f"{graph['graph_id']}_hot.sqlite"; self.cold_path=self.root/"cold"/f"{graph['graph_id']}_cold.sqlite"; self.metadata_path=self.root/"metadata.json"; self.hot_days=int(hot_days)
        self.root.mkdir(parents=True,exist_ok=True); self._init(self.hot_path); self._init(self.cold_path); self._init_metadata()
    @staticmethod
    def _connect(path: Path):
        path.parent.mkdir(parents=True,exist_ok=True); conn=sqlite3.connect(path,timeout=30); conn.execute("PRAGMA journal_mode=WAL"); conn.execute("PRAGMA synchronous=FULL"); conn.execute("PRAGMA busy_timeout=30000"); return conn
    def _init(self,path):
        with self._connect(path) as c:
            c.execute("""CREATE TABLE IF NOT EXISTS raw_points(timestamp_ms INTEGER PRIMARY KEY,value REAL NOT NULL,collected_at_utc TEXT NOT NULL,source_lag_seconds REAL,grid_status TEXT NOT NULL DEFAULT 'unknown',query_hash TEXT NOT NULL DEFAULT '')""")
            c.execute("CREATE INDEX IF NOT EXISTS idx_points_ts ON raw_points(timestamp_ms)")
            c.execute("""CREATE TABLE IF NOT EXISTS conflicts(timestamp_ms INTEGER NOT NULL,old_value REAL NOT NULL,new_value REAL NOT NULL,observed_at_utc TEXT NOT NULL,PRIMARY KEY(timestamp_ms,observed_at_utc))""")
            c.execute("""CREATE TABLE IF NOT EXISTS collection_runs(run_id INTEGER PRIMARY KEY AUTOINCREMENT,started_at_utc TEXT NOT NULL,finished_at_utc TEXT,mode TEXT NOT NULL,requested_from_ms INTEGER,requested_to_ms INTEGER,points_received INTEGER DEFAULT 0,points_inserted INTEGER DEFAULT 0,status TEXT NOT NULL,error TEXT)""")
    def _init_metadata(self):
        if not self.metadata_path.exists(): self._write_metadata({"schema_version":1,"graph_id":self.graph["graph_id"],"display_name":self.graph["display_name"],"series_id":self.graph["series_id"],"query_file":self.graph["query_file"],"itemid":self.graph["itemid"],"initial_collection":{"requested_days":None,"requested_from_ms":None,"requested_to_ms":None,"actual_from_ms":None,"actual_to_ms":None,"status":"not_started"},"coverage":{"first_timestamp_ms":None,"last_timestamp_ms":None,"total_points":0,"hot_points":0,"cold_points":0,"coverage_days":0},"last_successful_collection_utc":None,"last_collection_status":"not_started"})
    def _write_metadata(self,data):
        data["updated_at_utc"]=utc_now(); tmp=self.metadata_path.with_suffix(".json.tmp"); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8"); tmp.replace(self.metadata_path)
    def _extreme(self,func):
        vals=[]
        for p in (self.hot_path,self.cold_path):
            with self._connect(p) as c:
                x=c.execute(f"SELECT {func}(timestamp_ms) FROM raw_points").fetchone()[0]
                if x is not None: vals.append(int(x))
        return (max(vals) if func=="MAX" else min(vals)) if vals else None
    def latest_timestamp(self): return self._extreme("MAX")
    def first_timestamp(self): return self._extreme("MIN")
    def insert_points(self, points, query_hash, grid_ms=120_000, phase_ms=60_000):
        added = conflicts = 0
        now = utc_now()
        received_ms = datetime.now(timezone.utc).timestamp() * 1000
        with self._connect(self.hot_path) as hot, self._connect(self.cold_path) as cold:
            hot.execute("BEGIN IMMEDIATE")
            for ts, val in points:
                ts = int(ts)
                val = float(val)
                old = hot.execute("SELECT value FROM raw_points WHERE timestamp_ms=?", (ts,)).fetchone()
                if old is None:
                    old = cold.execute("SELECT value FROM raw_points WHERE timestamp_ms=?", (ts,)).fetchone()
                if old is None:
                    grid_status = "on_grid"  # Raw source timestamps are authoritative; cadence is inferred, never phase-gated.
                    hot.execute(
                        "INSERT INTO raw_points VALUES(?,?,?,?,?,?)",
                        (ts, val, now, (received_ms - ts) / 1000.0, grid_status, query_hash),
                    )
                    added += 1
                elif float(old[0]) != val:
                    hot.execute(
                        "INSERT OR IGNORE INTO conflicts VALUES(?,?,?,?)",
                        (ts, float(old[0]), val, now),
                    )
                    conflicts += 1
            hot.commit()
        return added, conflicts

    def record_run(self, mode, start, end, received, inserted, status, error=None, started=None, quality=None):
        started = started or utc_now()
        with self._connect(self.hot_path) as conn:
            conn.execute(
                "INSERT INTO collection_runs(started_at_utc,finished_at_utc,mode,requested_from_ms,requested_to_ms,points_received,points_inserted,status,error) VALUES(?,?,?,?,?,?,?,?,?)",
                (started, utc_now(), mode, start, end, received, inserted, status, error),
            )
        meta = json.loads(self.metadata_path.read_text(encoding="utf-8"))
        if mode == "initial":
            meta["initial_collection"] = {
                "requested_days": self.hot_days,
                "requested_from_ms": start,
                "requested_to_ms": end,
                "actual_from_ms": self.first_timestamp(),
                "actual_to_ms": self.latest_timestamp(),
                "status": status,
                "quality": quality or {},
            }
        meta["last_collection_status"] = status
        if quality is not None:
            meta["last_collection_quality"] = quality
        if status in ("success", "partial_history", "partial"):
            meta["last_successful_collection_utc"] = utc_now()
        self._write_metadata(meta)
        self.refresh_metadata()
    def refresh_metadata(self):
        counts = []
        bounds = []
        timestamps = []
        for path in (self.hot_path, self.cold_path):
            with self._connect(path) as conn:
                counts.append(conn.execute("SELECT COUNT(*) FROM raw_points").fetchone()[0])
                bounds.append(conn.execute("SELECT MIN(timestamp_ms),MAX(timestamp_ms) FROM raw_points").fetchone())
                timestamps.extend(int(row[0]) for row in conn.execute("SELECT timestamp_ms FROM raw_points ORDER BY timestamp_ms"))
        firsts = [row[0] for row in bounds if row[0] is not None]
        lasts = [row[1] for row in bounds if row[1] is not None]
        first = min(firsts) if firsts else None
        last = max(lasts) if lasts else None
        ordered = sorted(set(timestamps))
        deltas = [b-a for a,b in zip(ordered, ordered[1:]) if b>a]
        cadence_ms = sorted(deltas)[len(deltas)//2] if deltas else None
        expected = int(round((last-first)/cadence_ms))+1 if first is not None and last is not None and cadence_ms else len(ordered)
        coverage_ratio = min(1.0, len(ordered)/expected) if expected else 0.0
        meta = json.loads(self.metadata_path.read_text(encoding="utf-8"))
        meta["coverage"] = {
            "first_timestamp_ms": first, "last_timestamp_ms": last,
            "total_points": sum(counts), "hot_points": counts[0], "cold_points": counts[1],
            "coverage_days": round((last-first)/86400000, 3) if first is not None and last is not None else 0,
            "inferred_cadence_seconds": cadence_ms/1000 if cadence_ms else None,
            "expected_points_estimate": expected,
            "coverage_ratio": round(coverage_ratio, 6),
            "coverage_percent": round(coverage_ratio*100, 2),
            "coverage_basis": "unique timestamps / expected timestamps from median observed cadence; no fixed phase",
        }
        self._write_metadata(meta)

    def move_expired(self,now_ms=None):
        now_ms=now_ms or int(datetime.now(timezone.utc).timestamp()*1000); cutoff=now_ms-self.hot_days*86400000
        with self._connect(self.hot_path) as h,self._connect(self.cold_path) as c:
            rows=h.execute("SELECT * FROM raw_points WHERE timestamp_ms<? ORDER BY timestamp_ms",(cutoff,)).fetchall()
            if not rows:return 0
            c.execute("BEGIN IMMEDIATE"); c.executemany("INSERT OR IGNORE INTO raw_points VALUES(?,?,?,?,?,?)",rows)
            for row in rows:
                v=c.execute("SELECT value FROM raw_points WHERE timestamp_ms=?",(row[0],)).fetchone()
                if v is None or float(v[0])!=float(row[1]): c.rollback(); raise RuntimeError("Cold-store verification failed; Hot rows retained")
            c.commit(); h.execute("BEGIN IMMEDIATE"); h.executemany("DELETE FROM raw_points WHERE timestamp_ms=?",((r[0],) for r in rows)); h.commit()
        self.refresh_metadata(); return len(rows)
