"""CSV gap-history import into isolated Formula V4 graph hot/cold SQLite stores."""
from __future__ import annotations
import csv, io, json, sqlite3
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "collector_v4" / "registry.json"
MAX_CSV_BYTES = 40 * 1024 * 1024
MAX_ROWS = 2_000_000

class ImportApiError(ValueError): pass

def _graphs():
    cfg=json.loads(REGISTRY.read_text(encoding="utf-8"))
    return cfg, {str(g["graph_id"]):g for g in cfg.get("graphs",[])}

def _timestamp(value):
    text = str(value or "").strip()
    if not text:
        raise ValueError("empty timestamp")
    try:
        number = Decimal(text)
    except (InvalidOperation, TypeError, ValueError):
        number = None
    if number is not None:
        if not number.is_finite():
            raise ValueError("non-finite timestamp")
        if abs(number) >= Decimal("1e14"):
            number /= Decimal(1000)
        elif abs(number) < Decimal("1e11"):
            number *= Decimal(1000)
        # Source values may carry microseconds/sub-millisecond fractions;
        # preserve integer millisecond precision without binary-float rounding.
        timestamp_ms = int(number)
        if timestamp_ms < 0 or timestamp_ms > 4102444800000:
            raise ValueError("timestamp out of range")
        return timestamp_ms
    try:
        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        utc_value = parsed.astimezone(timezone.utc)
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        delta = utc_value - epoch
        total_microseconds = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        timestamp_ms = total_microseconds // 1000
        if timestamp_ms < 0 or timestamp_ms > 4102444800000:
            raise ValueError("timestamp out of range")
        return timestamp_ms
    except Exception as exc:
        raise ValueError(f"invalid timestamp: {text}") from exc

def _read_csv(csv_text):
    if not isinstance(csv_text, str) or len(csv_text.encode("utf-8")) > MAX_CSV_BYTES:
        raise ImportApiError(f"CSV must be text and no larger than {MAX_CSV_BYTES//1024//1024} MB.")
    try:
        reader = csv.DictReader(io.StringIO(csv_text))
    except Exception as exc:
        raise ImportApiError(f"Cannot read CSV: {exc}") from exc
    headers = [str(x or "").strip().casefold() for x in (reader.fieldnames or [])]
    if not headers:
        raise ImportApiError("CSV has no header row.")
    ts_candidates = {"timestamp", "time", "datetime", "date", "clock", "timestamp_ms", "time_ms", "unix_timestamp"}
    val_candidates = {"value", "metric", "traffic", "sessions", "count", "y", "shad-traffic", "shad-sessions", "shad_traffic", "shad_sessions", "rubika-traffic", "rubika-sessions"}
    ts_idx = next((i for i, h in enumerate(headers) if h in ts_candidates), None)
    val_idx = next((i for i, h in enumerate(headers) if h in val_candidates), None)
    if val_idx is None and ts_idx is not None:
        remaining = [i for i in range(len(headers)) if i != ts_idx]
        if len(remaining) == 1:
            val_idx = remaining[0]
    if ts_idx is None or val_idx is None:
        raise ImportApiError("CSV must contain timestamp/time and value columns.")
    ts_header = reader.fieldnames[ts_idx]
    val_header = reader.fieldnames[val_idx]
    points = {}
    conflicting = {}
    duplicate_rows = 0
    invalid = 0
    rows = 0
    import math
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    for row in reader:
        rows += 1
        if rows > MAX_ROWS:
            raise ImportApiError(f"CSV exceeds the {MAX_ROWS:,}-row limit.")
        try:
            ts = _timestamp(row.get(ts_header))
            raw_text = str(row.get(val_header, "")).strip()
            val = Decimal(raw_text)
            if not val.is_finite() or not math.isfinite(float(val)):
                raise ValueError("non-finite or out-of-range value")
            # A future sample must not enter the store or advance its cursor.
            if ts > now_ms + 120_000:
                raise ValueError("timestamp is in the future")
            if ts in points:
                if points[ts] == val:
                    duplicate_rows += 1
                else:
                    conflicting.setdefault(ts, {points[ts]}).add(val)
            else:
                points[ts] = val
        except (InvalidOperation, ValueError, TypeError, OverflowError):
            invalid += 1
    conflict_rows = []
    for ts, values in conflicting.items():
        first = points.pop(ts, None)
        if first is not None:
            for other in sorted(values):
                if other != first:
                    conflict_rows.append((ts, first, other))
    if not points and not conflict_rows:
        raise ImportApiError("No valid timestamp/value records found.")
    return sorted(points.items()), rows, invalid, duplicate_rows, conflict_rows


def _import_unlocked(graph,cfg,points,rows_read,invalid_rows,duplicate_rows=0,conflict_rows=(),*,store=None):
    from collector_v4.storage import GraphStore, utc_now
    store = store or GraphStore(graph, hot_days=int(cfg.get("hot_days",100)))
    cutoff = int(datetime.now(timezone.utc).timestamp() * 1000) - store.hot_days * 86400000
    hot = store.hot_path
    cold = store.cold_path
    inserted_hot = inserted_cold = duplicates = conflicts = 0
    now = utc_now()
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    max_lag = max(0.0, float(cfg.get("max_source_lag_seconds", 1800)))
    future_tolerance = max(0.0, float(cfg.get("future_timestamp_tolerance_seconds", 120)))
    with store._connect(hot) as h, store._connect(cold) as c:
        h.execute("BEGIN IMMEDIATE")
        c.execute("BEGIN IMMEDIATE")
        for ts, old_value, new_value in conflict_rows:
            conflict_db = c if ts < cutoff else h
            conflict_db.execute(
                "INSERT OR IGNORE INTO conflicts(timestamp_ms,old_value,new_value,observed_at_utc,old_value_raw,new_value_raw) VALUES(?,?,?,?,?,?)",
                (int(ts), float(old_value), float(new_value), now, format(old_value, "f"), format(new_value, "f")),
            )
        for ts, val in points:
            raw_value = format(val, "f")
            existing_h = h.execute(
                "SELECT value,value_raw FROM raw_points WHERE timestamp_ms=?", (ts,)
            ).fetchone()
            existing_c = c.execute(
                "SELECT value,value_raw FROM raw_points WHERE timestamp_ms=?", (ts,)
            ).fetchone()
            existing = existing_h or existing_c
            if existing is not None:
                duplicates += 1
                existing_raw = existing[1] if existing[1] is not None else existing[0]
                try:
                    differs = Decimal(str(existing_raw)) != val
                except (InvalidOperation, TypeError, ValueError):
                    differs = float(existing[0]) != float(val)
                if differs:
                    conflicts += 1
                    conflict_db = h if existing_h else c
                    conflict_db.execute(
                        "INSERT OR IGNORE INTO conflicts(timestamp_ms,old_value,new_value,observed_at_utc,old_value_raw,new_value_raw) VALUES(?,?,?,?,?,?)",
                        (int(ts), float(existing[0]), float(val), now, str(existing_raw), raw_value),
                    )
                continue
            target = c if ts < cutoff else h
            source_lag = (now_ms - int(ts)) / 1000.0
            grid_status = (
                "future_timestamp" if source_lag < -future_tolerance else
                "historical_backfill" if source_lag > max_lag else
                "accepted"
            )
            target.execute(
                "INSERT OR IGNORE INTO raw_points(timestamp_ms,value,value_raw,collected_at_utc,source_lag_seconds,grid_status,query_hash) VALUES(?,?,?,?,?,?,?)",
                (int(ts), float(val), raw_value, now, source_lag, grid_status, "csv-import"),
            )
            if target is h:
                inserted_hot += 1
            else:
                inserted_cold += 1
        h.commit()
        c.commit()
    import_timestamps = [point[0] for point in points] + [row[0] for row in conflict_rows]
    import_first = min(import_timestamps) if import_timestamps else None
    import_last = max(import_timestamps) if import_timestamps else None
    import_status = "partial" if invalid_rows or conflict_rows or conflicts else "success"
    with store._connect(hot) as run_db:
        run_db.execute(
            "INSERT INTO collection_runs(started_at_utc,finished_at_utc,mode,requested_from_ms,requested_to_ms,points_received,points_inserted,status,error) VALUES(?,?,?,?,?,?,?,?,?)",
            (now, now, "csv_import", import_first, import_last, rows_read,
             inserted_hot + inserted_cold, import_status, None),
        )
    meta = json.loads(store.metadata_path.read_text(encoding="utf-8"))
    history = meta.setdefault("csv_imports", [])
    history.append({
        "imported_at_utc": now, "source": "uploaded CSV", "rows_read": rows_read,
        "valid_unique_points": len(points), "invalid_rows": invalid_rows,
        "duplicate_rows_in_csv": duplicate_rows,
        "conflicting_timestamps_in_csv": len({row[0] for row in conflict_rows}),
        "inserted_hot": inserted_hot, "inserted_cold": inserted_cold,
        "existing_timestamps_skipped": duplicates, "value_conflicts_skipped": conflicts,
        "first_timestamp_ms": import_first, "last_timestamp_ms": import_last,
        "status": import_status,
    })
    meta["last_collection_status"] = "csv_import_" + import_status
    store._write_metadata(meta)
    store.refresh_metadata()
    return {
        "inserted_hot": inserted_hot, "inserted_cold": inserted_cold,
        "skipped_existing": duplicates, "conflicting_existing": conflicts,
        "duplicate_rows_in_csv": duplicate_rows,
        "conflicting_timestamps_in_csv": len({row[0] for row in conflict_rows}),
        "first_timestamp_ms": import_first, "last_timestamp_ms": import_last,
        "status": import_status,
        "coverage": json.loads(store.metadata_path.read_text(encoding="utf-8")).get("coverage"),
    }


def _import(graph,cfg,points,rows_read,invalid_rows,duplicate_rows=0,conflict_rows=()):
    from collector_v4.storage import GraphStore
    store = GraphStore(graph, hot_days=int(cfg.get("hot_days",100)), initialize=False)
    # Match the Collector lock order, then protect the complete two-database
    # import from Builder/Live readers of the Hot/Cold snapshot.
    with store.single_instance_lock(wait_seconds=120):
        with store.data_snapshot_lock(wait_seconds=120):
            store.initialize()
            return _import_unlocked(
                graph, cfg, points, rows_read, invalid_rows,
                duplicate_rows, conflict_rows, store=store,
            )


def handle_graph_import_get(handler,path,parsed):
    if path not in ("/api/graph-import/info", "/api/graph-import/chunks"): return False
    try:
        cfg,graphs=_graphs()
        if path == "/api/graph-import/info":
            handler.send_json(200,{"ok":True,"graphs":[{"graph_id":g["graph_id"],"display_name":g["display_name"],"series_id":g["series_id"],"hot_days":100} for g in graphs.values()]})
            return True
        graph_id=(parse_qs(parsed.query).get("graph_id") or [""])[0]
        graph=graphs.get(graph_id)
        if graph is None: raise ImportApiError("Select a valid V4 graph_id.")
        from collector_v4.storage import GraphStore
        store=GraphStore(graph,hot_days=int(cfg.get("hot_days",100)),initialize=False)
        if not store.hot_path.is_file():
            rows=[]
        else:
            try:
                with sqlite3.connect(f"file:{store.hot_path.as_posix()}?mode=ro",uri=True,timeout=10) as conn:
                    rows=conn.execute(
                        """SELECT start_ms,end_ms,status,attempts,points_received,points_inserted,
                                  conflicts,invalid_points,expected_points,missing_points,
                                  off_grid_points,missing_ranges_json,last_error,updated_at_utc
                           FROM collection_chunks
                           ORDER BY updated_at_utc DESC LIMIT 100"""
                    ).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).casefold():
                    rows=[]
                else:
                    raise
        chunks=[]
        for row in rows:
            try: missing_ranges=json.loads(row[11] or "[]")
            except (TypeError,ValueError): missing_ranges=[]
            chunks.append({
                "start_ms":int(row[0]),"end_ms":int(row[1]),"status":str(row[2]),
                "attempts":int(row[3]),"points_received":int(row[4]),"points_inserted":int(row[5]),
                "conflicts":int(row[6]),"invalid_points":int(row[7]),
                "expected_points":int(row[8]),"missing_points":int(row[9]),
                "off_grid_points":int(row[10]),"missing_ranges":missing_ranges,
                "last_error":row[12],"updated_at_utc":row[13],
            })
        handler.send_json(200,{"ok":True,"graph_id":graph_id,"chunks":chunks})
    except Exception as exc: handler.send_json(500,{"ok":False,"error":str(exc)})
    return True

def handle_graph_import_post(handler,path,parsed):
    if path!="/api/graph-import/csv": return False
    try:
        length=int(handler.headers.get("Content-Length","0"))
        if length<=0 or length>MAX_CSV_BYTES+1024*1024: raise ImportApiError("Upload is empty or exceeds the upload size limit.")
        payload=json.loads(handler.rfile.read(length).decode("utf-8"))
        _cfg,graphs=_graphs(); graph=graphs.get(str(payload.get("graph_id") or ""))
        if graph is None: raise ImportApiError("Select a valid graph.")
        points,rows,invalid,duplicates,conflict_rows=_read_csv(payload.get("csv_text"))
        csv_text = payload.get("csv_text") or ""
        first_line = csv_text.splitlines()[0] if csv_text.splitlines() else ""
        if "series_name" in first_line.casefold():
            import re
            match = re.search(r"(?im)^.*$", first_line)
            # DictReader already validates the timestamp/value columns; series_name is optional metadata.
            names = set()
            for row in csv.DictReader(io.StringIO(csv_text)):
                name = str(row.get("series_name") or "").strip()
                if name: names.add(name.casefold())
            accepted = {str(graph.get("value_alias","")).casefold(), str(graph.get("series_id","")).casefold(), str(graph.get("display_name","")).casefold()}
            if names and not all(any(name.endswith(alias) for alias in accepted if alias) for name in names):
                raise ImportApiError("CSV series_name does not match the selected graph: " + ", ".join(sorted(names)))
        result=_import(graph,_cfg,points,rows,invalid,duplicates,conflict_rows)
        handler.send_json(200,{"ok":True,"graph_id":graph["graph_id"],"rows_read":rows,"valid_unique_points":len(points),"invalid_rows":invalid,"duplicate_rows_in_csv":duplicates,"conflicting_timestamps_in_csv":len({row[0] for row in conflict_rows}),**result})
    except ImportApiError as exc: handler.send_json(400,{"ok":False,"error":str(exc)})
    except (json.JSONDecodeError,UnicodeDecodeError) as exc: handler.send_json(400,{"ok":False,"error":"Upload must be valid UTF-8 CSV text."})
    except Exception as exc: handler.send_json(500,{"ok":False,"error":f"{type(exc).__name__}: {exc}"})
    return True
