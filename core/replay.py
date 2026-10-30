"""Deterministic dry-run / historical replay.

A private OpsMonitor instance is seeded with a captured state and then advanced
sequentially across an ordered point window. Live alert stores are read-only.
Baseline evaluation is informational only (label + deviation metrics).

CLI: python run_core.py replay [--series SID] [--limit N]
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from core.bus_consumer import BusConsumer
from core.catalog import build_series_catalog
from core.config import load_core_config, resolve_path
from core.features import features_from_timestamp_ms
from core.ops_monitor import OpsMonitor


def _bus_tables(cfg: dict[str, Any], catalog: dict[str, dict[str, Any]]) -> list[str]:
    tables: list[str] = []
    seen: set[str] = set()
    for meta in catalog.values():
        t = str(meta.get("bus_table") or "points")
        if t not in seen:
            seen.add(t)
            tables.append(t)
    bus = cfg.get("bus") or {}
    default = str(bus.get("table") or "points")
    if default not in seen:
        tables.insert(0, default)
    return tables or ["points"]


def replay_recent(
    cfg: dict[str, Any] | None = None,
    *,
    series_id: str | None = None,
    limit: int = 200,
    points_override: list[dict[str, Any]] | None = None,
    state_override: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    catalog = build_series_catalog(cfg)
    bus_cfg = cfg.get("bus") or {}
    bus_path = resolve_path(str(bus_cfg.get("sqlite_path") or "data/bus/points.sqlite"))
    consumer = BusConsumer(bus_path, table=str(bus_cfg.get("table") or "points"))
    tables = _bus_tables(cfg, catalog if isinstance(catalog, dict) else {})

    if points_override is None:
        points = consumer.fetch_recent(limit=limit, tables=tables, series_id=series_id)
    else:
        points = [
            dict(point)
            for point in points_override
            if isinstance(point, dict)
            and (series_id is None or str(point.get("series_id") or "") == series_id)
        ][:max(0, int(limit))]

    # A stable chronological order is essential: consecutive-hit and hysteresis
    # state must be evaluated in the same order as the worker consumes points.
    def _point_order(point: dict[str, Any]) -> tuple[int, str, int]:
        try:
            timestamp = int(point.get("timestamp_ms") or 0)
        except (TypeError, ValueError, OverflowError):
            timestamp = 0
        try:
            row_id = int(point.get("id") or 0)
        except (TypeError, ValueError, OverflowError):
            row_id = 0
        return timestamp, str(point.get("series_id") or ""), row_id

    points.sort(key=_point_order)

    # Each replay gets an isolated in-memory monitor. It advances across all
    # replay points, but it never writes its state or generated actions to live DB.
    ops = OpsMonitor.from_core_config(cfg)
    initial_ops_state: dict[str, dict[str, Any]] = {}
    state_source = "explicit_snapshot" if state_override is not None else "alerts_store"
    if state_override is not None:
        initial_ops_state = dict(state_override)
    else:
        try:
            from core.stores import AlertStore
            stores = cfg.get("stores") or {}
            alerts = AlertStore(resolve_path(stores.get("alerts_sqlite", "data/core/alerts.sqlite")))
            initial_ops_state = alerts.load_ops_states()
        except Exception:
            initial_ops_state = {}
            state_source = "empty_fallback"
    ops.load_states(initial_ops_state)

    # Baseline optional
    baseline = None
    try:
        from core.baseline_store import BaselineStore
        bl = cfg.get("baseline") or {}
        baseline = BaselineStore(
            bl.get("path"),
            bl.get("csv_fallback"),
            root=str(bl.get("root") or "data/baseline"),
            auto_discover=bool(bl.get("auto_discover", True)),
            panel_map=bl.get("panel_map") if isinstance(bl.get("panel_map"), dict) else {},
        )
        baseline.load()
    except Exception:
        baseline = None

    summary: dict[str, Any] = {
        "points_scanned": 0,
        "by_series": {},
        "ops_action_samples": [],
        "baseline_samples": [],
        "series_filter": series_id,
        "limit": limit,
        "bus_path": str(bus_path),
        "tables": tables,
        # Immutable source rows used for this replay. Regression snapshots keep
        # these rows so comparisons replay the same input window after bus advances.
        "input_points": points,
        "input_source": "provided_snapshot" if points_override is not None else "live_bus",
        # Capture the state immediately before the first replay point. Regression
        # comparisons use this exact checkpoint instead of today's live state.
        "initial_ops_state": initial_ops_state,
        "initial_ops_state_source": state_source,
    }
    by_series: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"points": 0, "ops_open_actions": 0, "baseline_labels": defaultdict(int)}
    )

    for point in points:
        sid = str(point.get("series_id") or "")
        if not sid:
            continue
        if series_id and sid != series_id:
            continue
        summary["points_scanned"] += 1
        bs = by_series[sid]
        bs["points"] += 1

        # --- Ops dry ---
        try:
            meta = catalog.get(sid, {}) if isinstance(catalog, dict) else {}
            interval = meta.get("interval_seconds") or (
                (cfg.get("time") or {}).get("slot_minutes", 2) * 60
            )
            actions = ops.on_point(
                sid,
                int(point["timestamp_ms"]),
                float(point["value"]),
                interval_seconds=float(interval or 120),
                context=meta,
            ) or []
            openish = [
                a for a in actions
                if str(a.get("action") or "") in ("open", "touch", "open_or_touch")
            ]
            bs["ops_open_actions"] += len(openish)
            for a in openish:
                if len(summary["ops_action_samples"]) < 40:
                    summary["ops_action_samples"].append({
                        "series_id": sid,
                        "direction": a.get("direction"),
                        "severity": a.get("severity"),
                        "title": a.get("title"),
                        "timestamp_ms": point.get("timestamp_ms"),
                    })
        except Exception as exc:
            bs["ops_error"] = f"{type(exc).__name__}: {exc}"

        # --- Baseline informational ---
        if baseline is not None:
            try:
                feat = features_from_timestamp_ms(int(point["timestamp_ms"]))
                ref = baseline.lookup(sid, int(feat["weekday_index"]), int(feat["slot_index"]))
                if not ref:
                    bs["baseline_labels"]["NO_BASELINE"] += 1
                else:
                    med = ref.get("median")
                    val = float(point["value"])
                    label = "OK"
                    dev = None
                    if med is not None and float(med) != 0:
                        dev = (val - float(med)) / abs(float(med)) * 100.0
                        if dev >= 20:
                            label = "HIGH"
                        elif dev <= -30:
                            label = "LOW"
                    bs["baseline_labels"][label] += 1
                    if label != "OK" and len(summary["baseline_samples"]) < 40:
                        summary["baseline_samples"].append({
                            "series_id": sid,
                            "label": label,
                            "dev_pct": round(dev, 2) if dev is not None else None,
                            "value": val,
                            "median": med,
                            "timestamp_ms": point.get("timestamp_ms"),
                        })
            except Exception as exc:
                bs["baseline_error"] = f"{type(exc).__name__}: {exc}"

    summary["by_series"] = {
        k: {
            **{kk: vv for kk, vv in v.items() if kk != "baseline_labels"},
            "baseline_labels": dict(v.get("baseline_labels") or {}),
        }
        for k, v in by_series.items()
    }
    return summary


def save_replay_report(report: dict[str, Any], path: str | Path | None = None) -> Path:
    from datetime import datetime, timezone

    if path is None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = resolve_path(f"data/reports/core/replay_{ts}.json")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path
