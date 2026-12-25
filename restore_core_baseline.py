"""Explicit offline recovery for missing Shad/Rubika Core artifacts only."""
import argparse
import hashlib
import json
from datetime import datetime, timezone

from uuid import uuid4

import pandas as pd

from collector_v4.collector import load_registry
from collector_v4.storage import ROOT
from core.baseline_contract import build_manifest_identity, build_manifest_quality
from core.baseline_store import MIN_BASELINE_READY_SAMPLES
from core.baseline_versions import publish_version_from_dataframe, panel_dir
from core.features import features_from_nearest_grid_timestamp_ms
from src.baseline import _group_stats
from src.builder_v4 import settings, now_ms
from src.baseline_v4 import WEEK

TARGETS = {"SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"}


def config(name):
    return json.loads((ROOT / "config" / name).read_text(encoding="utf-8-sig"))


def restore(graph, item, activate):
    sid = graph["series_id"]
    if (graph["query_file"] != item["query_file"] or str(graph["itemid"]) != str(item["itemid"])
            or graph["transform"] != "none" or not item.get("enabled")):
        raise ValueError("Source mismatch or disabled series")
    root = ROOT / config("core.json")["baseline"]["root"]
    folder = item["baseline_folder"]
    panel = panel_dir(root, folder)

    def occupied():
        return any((panel / name).exists() for name in ("active.json", "baseline_current.parquet"))

    if occupied():
        print(sid, "Existing pointer or artifact left unchanged")
        return
    now = now_ms()
    cfg = settings()
    # Read the same eligible observations, with the same duplicate selection
    # as V4. Predictions and imputed points cannot enter the Core summary.
    from collector_v4.baseline_source_v4 import read_graph_points
    from collector_v4.grid import due_slot, DAY_MS, MAX_OFFSET_MS
    due = due_slot(now)
    lower = due - cfg["history_days"] * DAY_MS
    rows, audit = read_graph_points(graph, project_root=ROOT, lower_ms=lower + MAX_OFFSET_MS + 1,
                                    upper_ms=due + MAX_OFFSET_MS, now_ms=now)
    query_hash = hashlib.sha256((ROOT / graph["query_file"]).read_bytes()).hexdigest()
    slots = {r["baseline_slot_timestamp_ms"]: r["value"] for r in rows
             if r["query_hash"] == query_hash and r["source_quality"] in ("accepted", "historical_backfill", "repaired")}
    if not slots or due - max(slots) > DAY_MS:
        raise ValueError("No recent verified data")
    groups = {}
    for t, value in slots.items():
        features = features_from_nearest_grid_timestamp_ms(t)
        key = (features["weekday_index"], features["slot_index"])
        groups.setdefault(key, []).append(value)
    frame = pd.DataFrame([dict(series_id=sid, weekday_index=w, slot_index=k,
                               **_group_stats(v, MIN_BASELINE_READY_SAMPLES))
                          for (w, k), v in sorted(groups.items()) if len(v) >= MIN_BASELINE_READY_SAMPLES])
    if frame.empty:
        raise ValueError("No weekly slot with enough samples")
    ready = int((frame.status == "READY").sum())
    ratio = float(config("baseline.json")["window"]["minimum_coverage_ratio"])
    print(sid, "Ready slots", ready, "/", WEEK)
    if not 0 < ratio <= 1 or ready < WEEK * ratio:
        raise ValueError("Insufficient weekly slot coverage")
    if not activate:
        return
    version = "recovery_" + uuid4().hex
    def stamp(t):
        return datetime.fromtimestamp(t/1000, timezone.utc).isoformat()
    manifest = build_manifest_identity(
        baseline_id=version, series_id=sid, builder_version="1.2.8",
        query_hash=query_hash,
        window_start=stamp(min(slots)), window_end=stamp(max(slots)),
        min_samples_ready=MIN_BASELINE_READY_SAMPLES, pipeline_mode="verified_weekly_recovery")
    manifest.update(build_manifest_quality(ready_slots=ready, total_slots=len(frame), rows_in_window=int(frame["count"].sum())))
    manifest["source_snapshot"] = audit["data_version_id"]
    if occupied():
        raise RuntimeError("Pointer changed during preparation")
    result = publish_version_from_dataframe(root=root, panel_folder=folder, baseline_id=version,
        frame=frame, manifest=manifest, activate_after=True, expected_series_id=sid,
        export_current_mirror=False)
    if not result.get("activated"):
        raise RuntimeError(str(result)[:800])
    print(sid, "Activated", version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate-missing", action="store_true")
    args = parser.parse_args()
    items = {i["series_id"]: i for i in config("collector.json")["series"]}
    graphs = {g["series_id"]: g for g in load_registry()["graphs"]}
    failed = False
    for sid in sorted(TARGETS):
        try:
            restore(graphs[sid], items[sid], args.activate_missing)
        except Exception as exc:
            print(sid, type(exc).__name__, exc)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
