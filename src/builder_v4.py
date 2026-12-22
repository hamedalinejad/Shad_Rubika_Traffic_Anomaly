"""One versioned V4 baseline for the command line, historical review and live view."""
from __future__ import annotations

import gzip
import json
import math
import os
from pathlib import Path
import tempfile
import time

import numpy as np

from collector_v4.baseline_source_v4 import read_graph_points, read_graph_revision_token
from collector_v4.files import _replace_with_retry
from collector_v4.grid import DAY_MS, GRID_MS, MAX_OFFSET_MS, due_slot
from collector_v4.storage import GraphStore, ROOT
from src.baseline_v4 import DAY, evaluate, episodes, validate, adaptive_candidate

VERSION = "1.2.7"
DISPLAY_DAYS = 28
FIELDS = ("time", "value", "source", "expected", "low", "high", "innerLow", "innerHigh",
          "status", "weeks", "calibration", "previous")


def now_ms():
    return time.time_ns() // 1_000_000


def settings(root=ROOT):
    return json.loads((root / "config/baseline_v4.json").read_text(encoding="utf-8"))


def numeric(value):
    return float(value) if math.isfinite(value) else None


def score(values, result, end):
    """Paired historical one-step errors. No forecasts or missing rows in denominators."""
    section = slice(max(0, end - 7 * DAY), end)
    actual = values[section]
    expected = result["expected"][section]
    previous = result["previous"][section]
    state = result["status"][section]
    scored = np.isin(state, ["inside", "below", "above"])
    paired = scored & np.isfinite(previous)
    total = actual[paired].sum()
    def wape(y):
        return round(float(100 * np.abs(y[paired] - actual[paired]).sum() / total), 2) if total > 0 else None
    return {
        "samples": int(scored.sum()), "paired": int(paired.sum()),
        "coverage": round(float(100 * np.mean(state[scored] == "inside")), 2) if scored.any() else None,
        "wape": wape(expected), "previousWape": wape(previous),
    }


def build(graph, cfg, now, root=ROOT):
    validate(cfg, graph)
    due = due_slot(now)
    first = due - cfg["history_days"] * DAY_MS + GRID_MS
    # Inclusive upper bound is crucial: +60s is a valid observation.
    rows, audit = read_graph_points(graph, project_root=root, lower_ms=first - MAX_OFFSET_MS + 1,
                                    upper_ms=due + MAX_OFFSET_MS, now_ms=now)
    if not rows:
        return None
    latest = rows[-1]["baseline_slot_timestamp_ms"]
    # Retain one real measurement for each slot. Selection is deterministic.
    # Raw and alternative samples remain in the collector stores.
    end = latest + cfg["forecast_minutes"] * 60_000
    ts = np.arange(first, end + GRID_MS, GRID_MS, dtype=np.int64)
    values = np.full(len(ts), np.nan)
    source = np.zeros(len(ts), dtype=np.int64)
    for item in rows:
        idx = (item["baseline_slot_timestamp_ms"] - first) // GRID_MS
        if not 0 <= idx < len(ts):
            raise ValueError("Unaligned input timestamp")
        values[idx] = item["value"]
        source[idx] = item["timestamp_ms"]
    duplicates = len(rows) - int(np.count_nonzero(source))
    del rows
    model = evaluate(ts, values, cfg, graph)
    stop = (latest - first) // GRID_MS + 1
    challenger, weights = adaptive_candidate(np.log1p(values), np.log1p(model["expected"]), cfg["series"][graph["series_id"]]["minimum_log_width"])
    shadow = np.expm1(challenger)
    section = slice(max(0, stop - 7 * DAY), stop)
    actual = values[section]
    reference = model["expected"][section]
    candidate = shadow[section]
    mask = np.isfinite(actual) & np.isfinite(reference) & np.isfinite(candidate)
    total = actual[mask].sum()
    shadow_score = {"samples": int(mask.sum()), "reference_wape": float(100*np.abs(actual[mask]-reference[mask]).sum()/total) if total > 0 else None, "candidate_wape": float(100*np.abs(actual[mask]-candidate[mask]).sum()/total) if total > 0 else None, "latest_weight": float(weights[stop-1]), "latest_expected": numeric(shadow[stop-1]), "mode": "shadow_only"}
    start = max(0, stop - DISPLAY_DAYS * DAY)
    events = episodes(ts, values, model, cfg["long_event_minutes"])
    events = [e for e in events if (e["returned"] or e["last"]) >= ts[start]]
    # Column arrays compress efficiently, preserve raw source time and avoid
    # serialising missing values as 0 or a nonstandard JSON NaN.
    cols = {
        "time": ts[start:].tolist(), "source": [int(t) or None for t in source[start:]],
        "value": [numeric(y) for y in values[start:]]
    }
    for key, arr in model.items():
        cols[key] = (arr[start:].tolist() if key in ("weeks", "calibration", "status")
                     else [numeric(y) for y in arr[start:]])
    info = {
        "id": graph["graph_id"], "unit": graph["unit"], "series": graph["series_id"],
        "built": now, "latest": latest, "lastSource": int(source[stop-1]), "first": int(ts[start]),
        "weeks": int(model["weeks"][stop-1]), "calibration": int(model["calibration"][stop-1]),
        "state": model["status"][stop-1], "score": score(values, model, (due - first)//GRID_MS + 1)
            if latest >= due - 7 * DAY_MS else dict(samples=0, paired=0, coverage=None, wape=None, previousWape=None),
        "shadow": shadow_score, "duplicates": duplicates, "excluded": audit["rows_excluded_by_reason"],
        "rows": int(np.count_nonzero(source)), "version": audit["data_version_id"],
        "startSource": audit["source_timestamp_min_ms"], "delay95": audit["timestamp_offset_ms"]["p95"],
    }
    return dict(info=info, data=cols, events=events, audit=audit, configuration=cfg, version=VERSION)


def publish(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        blob = gzip.compress(json.dumps(payload, separators=(",", ":"), allow_nan=False).encode(), compresslevel=2)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".building-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temp, path)
    finally:
        if "temp" in locals():
            temp.unlink(missing_ok=True)


class Pipeline:
    """The dashboard serves immutable results while a single writer refreshes them."""
    def __init__(self, graph, root=ROOT):
        self.graph = graph
        self.root = root
        self.store = GraphStore(graph, root=root / "data/graphs", initialize=False)
        self.path = root / "data/baseline_v4" / (graph["graph_id"] + ".json.gz")
        self.current = None
        self.key = None
        self.state = "starting"
        try:
            with gzip.open(self.path, "rt", encoding="utf-8") as stream:
                cached = json.load(stream)
            if cached.get("version") == VERSION and cached.get("info", {}).get("id") == graph["graph_id"]:
                self.current = cached
                self.state = "cached"
        except (OSError, ValueError, EOFError):
            pass

    def refresh(self, force=False, now=None):
        now = now if now is not None else now_ms()
        cfg = settings(self.root)
        if not self.store.hot_path.exists() or not self.store.cold_path.exists():
            self.current, self.key, self.state = None, None, "waiting"
            return
        # Only the builder lock lasts through computation. The collector's
        # snapshot lock is released before computing profiles and intervals.
        with self.store._named_file_lock(".baseline.lock", wait_seconds=15):
            token = read_graph_revision_token(self.graph, project_root=self.root)
            key = (token, due_slot(now), cfg)
            if token and not force and key == self.key:
                self.state = "ready" if self.current else "empty"
                return
            self.state = "building"
            result = build(self.graph, cfg, now, self.root)
            if result:
                publish(self.path, result)
            if result:
                try:
                    from src.analysis_log import write_event
                    data = result["data"]
                    points = []
                    for i in range(max(0, len(data["time"]) - 390), len(data["time"])):
                        if data["value"][i] is not None and data["expected"][i] is not None:
                            points.append(i)
                    recent = points[-30:]
                    previous_rows = getattr(self, "_logged_rows", {})
                    current_rows = {data["time"][i]: [data[k][i] for k in FIELDS] for i in recent}
                    delta = [row for t, row in current_rows.items() if previous_rows.get(t) != row]
                    self._logged_rows = current_rows
                    widths = [(data["high"][i] - data["low"][i]) / data["expected"][i]
                              for i in points if data["high"][i] is not None and data["low"][i] is not None and data["expected"][i] > 0]
                    if delta or not previous_rows:
                        write_event(self.root, "baseline_v4_evaluation", "baseline_v4", {
                        "info": result["info"], "samples_recent": len(points),
                        "relative_band_width_p50": float(np.median(widths)) if widths else None,
                        "relative_band_width_p95": float(np.percentile(widths, 95)) if widths else None,
                        "columns": list(FIELDS),
                        "recent_points": delta,
                        "trace_mode": "changed_rows_only",
                        "issued_forecast": [[data[k][i] for k in FIELDS] for i in range(len(data["time"])) if data["status"][i] == "forecast"][:1],
                    })
                except Exception:
                    pass
            self.current, self.key = result, key
            self.state = "ready" if result else "empty"

    def summary(self):
        try:
            meta = json.loads(self.store.metadata_path.read_text(encoding="utf8"))
        except (OSError, ValueError):
            meta = {}
        payload = self.current
        return {
            "id": self.graph["graph_id"], "state": self.state, "unit": self.graph["unit"],
            "collector": meta.get("last_collection_status"),
            "attempt": meta.get("last_collection_attempt_utc"),
            "pending": (meta.get("last_collection_quality") or {}).get("unresolved_chunks"),
            "info": payload["info"] if payload else None,
        }


def window(payload, start, end, live, mature):
    if not payload:
        return None
    info = payload["info"]
    cols = payload["data"]
    first = info["first"]
    left = max(0, (start - first) // GRID_MS)
    # Withhold a stale extrapolation as soon as the publication grace has expired.
    # Even on a fresh feed an extrapolation is never emitted as an observation.
    right = len(cols["time"]) if live and info["latest"] >= mature else (
        max(0, (min(end, info["latest"]) - first)//GRID_MS + 1))
    data = {key: cols[key][left:right] for key in FIELDS}
    # Never reveal a later return or peak when reviewing an earlier end time.
    events = []
    for record in payload["events"]:
        event = record.copy()
        if event["start"] > end or (event["returned"] or event["last"]) < start:
            continue
        if event["last"] >= end:
            event.update(last=end, returned=None, endType="open",
                         slots=(end - event["start"]) // GRID_MS + 1)
            event["long"] = event["slots"] * 2 >= payload["configuration"]["long_event_minutes"]
            if event["peak"] > end:
                lo = max(0, (event["start"] - first)//GRID_MS)
                edge = cols["high" if event["side"] == "above" else "low"]
                maximum, idx = max((abs(cols["value"][k] - edge[k]), k)
                                   for k in range(lo, (end - first)//GRID_MS + 1))
                event.update(peakDelta=maximum, peak=cols["time"][idx], peakValue=cols["value"][idx])
        events.append(event)
    return dict(data=data, events=events, info=info)
