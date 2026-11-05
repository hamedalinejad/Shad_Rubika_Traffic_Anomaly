"""PHASE D0 APIs: series, points, evaluations, baselines, rule config."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from decimal import Decimal, InvalidOperation
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _positive_epoch_ms(value: Any) -> int | None:
    """Accept only exact positive integer epoch milliseconds; never truncate."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite() or number <= 0 or number != number.to_integral_value():
        return None
    return int(number)


def _collector_series() -> list[dict[str, Any]]:
    cfg = _load_json(ROOT / "config" / "collector.json")
    out = []
    for item in cfg.get("series") or []:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("series_id") or "").strip()
        if not sid:
            continue
        panel_title = str(item.get("panel_title") or sid).strip()
        axis_name = str(item.get("axis_name") or "").strip()
        normalize_label = lambda value: "".join(ch.lower() for ch in value if ch.isalnum())
        panel_key = normalize_label(panel_title)
        axis_key = normalize_label(axis_name)
        display_name = (
            f"{panel_title} · {axis_name}"
            if axis_name and axis_key and axis_key not in panel_key
            else panel_title
        )
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
        poll_cfg = cfg.get("poll") if isinstance(cfg.get("poll"), dict) else {}
        source_interval = (
            schedule.get("source_interval_seconds")
            or item.get("source_interval_seconds")
            or item.get("interval_seconds")
            or poll_cfg.get("interval_seconds")
            or 120
        )
        expected_lag = schedule.get("expected_lag_seconds")
        if expected_lag is None:
            expected_lag = item.get("expected_lag_seconds")
        if expected_lag is None:
            expected_lag = (cfg.get("schedule") or {}).get("expected_lag_seconds")
        out.append({
            "series_id": sid,
            "display_name": str(item.get("display_name") or display_name or sid),
            "panel_title": panel_title,
            "axis_name": axis_name,
            "enabled": bool(item.get("enabled", True)),
            "status": "enabled" if item.get("enabled", True) else "disabled",
            "bus_table": item.get("bus_table") or item.get("table"),
            "baseline_folder": item.get("baseline_folder"),
            "interval_seconds": source_interval,
            "source_interval_seconds": source_interval,
            "expected_lag_seconds": expected_lag,
        })
    return out


def api_series() -> dict[str, Any]:
    series = _collector_series()
    return {
        "items": series,
        "count": len(series),
        "enabled_count": sum(1 for s in series if s.get("enabled")),
    }


def _resolve_config_path(raw: Any, default: str) -> Path:
    value = str(raw or default)
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def _baseline_root() -> Path:
    cfg = _load_json(ROOT / "config" / "core.json")
    return _resolve_config_path((cfg.get("baseline") or {}).get("root"), "data/baseline")


def _resolve_bus_path() -> Path:
    coll = _load_json(ROOT / "config" / "collector.json")
    bus = coll.get("bus") or {}
    rel = bus.get("sqlite_path") or "data/collector/bus.sqlite"
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path


def api_points(series_id: str, limit: int = 200) -> dict[str, Any]:
    sid = str(series_id or "").strip()
    series = {s["series_id"]: s for s in _collector_series()}
    if sid not in series:
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": "unknown_series"}
    meta = series[sid]
    if not meta.get("enabled", True):
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": "series_disabled"}
    table = str(meta.get("bus_table") or "").strip()
    db = _resolve_bus_path()
    if not table or not db.is_file():
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": "bus_unavailable"}
    limit = max(1, min(int(limit), 5000))
    conn = sqlite3.connect(str(db), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        # Prefer source_timestamp_ms when present
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info([{table}])").fetchall()]
        ts_expr = (
            "COALESCE(source_timestamp_ms, timestamp_ms)"
            if {"source_timestamp_ms", "timestamp_ms"}.issubset(set(cols))
            else ("source_timestamp_ms" if "source_timestamp_ms" in cols else "timestamp_ms")
        )
        # Optional series_id filter
        if "series_id" in cols:
            rows = conn.execute(
                f"SELECT * FROM [{table}] WHERE series_id = ? ORDER BY {ts_expr} DESC LIMIT ?",
                (sid, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT * FROM [{table}] ORDER BY {ts_expr} DESC LIMIT ?",
                (limit,),
            ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            source_ts = d.get("source_timestamp_ms")
            if source_ts is None:
                source_ts = d.get("timestamp_ms")
            raw_ts_int = _positive_epoch_ms(source_ts)
            if raw_ts_int is None:
                continue
            raw_value = d.get("value_raw")
            if raw_value is None:
                raw_value = d.get("value")
            if isinstance(raw_value, bool):
                continue
            try:
                value_number = float(raw_value)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(value_number):
                continue
            baseline_slot_ts = None
            baseline_slot_offset_ms = None
            slot_offset = (raw_ts_int - 60000) % 120000
            signed_offset = slot_offset if slot_offset <= 60000 else slot_offset - 120000
            baseline_slot_ts = raw_ts_int - signed_offset
            baseline_slot_offset_ms = abs(signed_offset)
            raw_lag = d.get("source_lag_seconds")
            try:
                lag_number = float(raw_lag) if raw_lag is not None else None
            except (TypeError, ValueError, OverflowError):
                lag_number = None
            if lag_number is not None and not math.isfinite(lag_number):
                lag_number = None
            items.append({
                "series_id": sid,
                "source_timestamp_ms": raw_ts_int,
                "baseline_slot_timestamp_ms": baseline_slot_ts,
                "baseline_slot_offset_ms": baseline_slot_offset_ms,
                "value": value_number,
                "grid_status": d.get("grid_status") or "unknown",
                "collected_at_utc": d.get("collected_at_utc"),
                "source_lag_seconds": lag_number,
                "id": d.get("id"),
            })
        items.reverse()  # chronological
        return {"series_id": sid, "items": items, "status": "ok", "count": len(items)}
    except Exception as exc:
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        conn.close()


def _detections_db() -> Path:
    core = _load_json(ROOT / "config" / "core.json")
    stores = core.get("stores") or {}
    rel = stores.get("evaluations_sqlite") or stores.get("detections_sqlite") or "data/core/detections.sqlite"
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path


def api_evaluations(
    *,
    series_id: str | None = None,
    from_ms: int | None = None,
    to_ms: int | None = None,
    rule_id: str | None = None,
    result: str | None = None,
    cursor: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    db = _detections_db()
    if not db.is_file():
        return {"items": [], "next_cursor": None, "status": "unavailable"}
    limit = max(1, min(int(limit), 500))
    conn = sqlite3.connect(str(db), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "evaluations" not in tables:
            return {"items": [], "next_cursor": None, "status": "empty"}
        where = ["1=1"]
        params: list[Any] = []
        if series_id:
            where.append("series_id = ?")
            params.append(series_id)
        if from_ms is not None:
            where.append("source_timestamp_ms >= ?")
            params.append(int(from_ms))
        if to_ms is not None:
            where.append("source_timestamp_ms <= ?")
            params.append(int(to_ms))
        if rule_id:
            where.append("rule_id = ?")
            params.append(rule_id)
        if result:
            where.append("result = ?")
            params.append(str(result).upper())
        if cursor is not None:
            where.append("evaluation_id < ?")
            params.append(int(cursor))
        sql = (
            f"SELECT * FROM evaluations WHERE {' AND '.join(where)} "
            f"ORDER BY evaluation_id DESC LIMIT ?"
        )
        params.append(limit + 1)
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = int(rows[limit - 1]["evaluation_id"])
            rows = rows[:limit]
        return {"items": rows, "next_cursor": next_cursor, "status": "ok"}
    except Exception as exc:
        return {"items": [], "next_cursor": None, "status": "error", "error": f"{type(exc).__name__}: {exc}"}
    finally:
        conn.close()


def api_monitor_status() -> dict[str, Any]:
    """Service/series health only — no alert severity history."""
    from core.system_status import SeriesHealthTracker, effective_status_params, classify_series_health

    series = _collector_series()
    # last points from bus for freshness
    tracker = SeriesHealthTracker()
    db = _resolve_bus_path()
    health_rows = []
    if db.is_file():
        conn = sqlite3.connect(str(db), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            for s in series:
                if not s.get("enabled"):
                    continue
                table = s.get("bus_table")
                if not table:
                    continue
                try:
                    cols = [r[1] for r in conn.execute(f"PRAGMA table_info([{table}])").fetchall()]
                    ts_expr = (
                        "COALESCE(source_timestamp_ms, timestamp_ms)"
                        if {"source_timestamp_ms", "timestamp_ms"}.issubset(set(cols))
                        else ("source_timestamp_ms" if "source_timestamp_ms" in cols else "timestamp_ms")
                    )
                    if "series_id" in cols:
                        row = conn.execute(
                            f"SELECT {ts_expr} AS ts FROM [{table}] WHERE series_id = ? ORDER BY {ts_expr} DESC LIMIT 1",
                            (s["series_id"],),
                        ).fetchone()
                    else:
                        row = conn.execute(
                            f"SELECT {ts_expr} AS ts FROM [{table}] ORDER BY {ts_expr} DESC LIMIT 1"
                        ).fetchone()
                    if row and row["ts"] is not None:
                        valid_source_ts = _positive_epoch_ms(row["ts"])
                        if valid_source_ts is not None:
                            tracker.observe(s["series_id"], valid_source_ts)
                except Exception:
                    continue
        finally:
            conn.close()

    core_cfg = _load_json(ROOT / "config" / "core.json")
    now_ms = int(time.time() * 1000)
    monitoring_started_at_ms = None
    runtime_status_path = _resolve_config_path(
        (core_cfg.get("baseline") or {}).get("runtime_status_path"),
        "data/reports/core/baseline_runtime_status.json",
    )
    try:
        runtime_status = json.loads(runtime_status_path.read_text(encoding="utf-8"))
        started_text = runtime_status.get("worker_started_at_utc")
        if started_text:
            started_dt = datetime.fromisoformat(str(started_text).replace("Z", "+00:00"))
            monitoring_started_at_ms = int(started_dt.timestamp() * 1000)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        monitoring_started_at_ms = None

    for s in series:
        if not s.get("enabled"):
            continue
        params = effective_status_params(
            core_cfg,
            s["series_id"],
            registry_expected_lag=s.get("expected_lag_seconds"),
            interval_seconds=int(s.get("interval_seconds") or 120),
        )
        h = tracker.health_for(
            s["series_id"],
            core_cfg,
            registry_expected_lag=s.get("expected_lag_seconds"),
            interval_seconds=int(s.get("interval_seconds") or 120),
            now_ms=now_ms,
            monitoring_started_at_ms=monitoring_started_at_ms,
        )
        health_rows.append({
            "series_id": s["series_id"],
            "display_name": s["display_name"],
            "state": h.get("state"),
            "missed_slots": h.get("missed_slots"),
            "raw_age_seconds": h.get("raw_age_seconds"),
            "effective_age_seconds": h.get("effective_age_seconds"),
            "params": params,
        })

    return {
        "ts_unix": time.time(),
        "services": {
            "dashboard_api": "up",
            "bus_sqlite": _resolve_bus_path().is_file(),
            "detections_sqlite": _detections_db().is_file(),
        },
        "series_health": health_rows,
        "series_health_count": len(health_rows),
    }


def api_baselines(series_id: str | None = None) -> dict[str, Any]:
    from core.baseline_versions import read_active, manifest_path

    series = _collector_series()
    root = _baseline_root()
    items = []
    for s in series:
        if series_id and s["series_id"] != series_id:
            continue
        folder = s.get("baseline_folder")
        if not folder:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": "no_baseline_folder"})
            continue
        panel_folder = str(folder).replace("data/baseline/", "").strip("/").split("/")[-1]
        try:
            active = read_active(root, panel_folder)
        except Exception as exc:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": str(exc), "panel_folder": panel_folder})
            continue
        if not active:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": "no_active_pointer", "panel_folder": panel_folder})
            continue
        bid = str(active.get("baseline_id") or "")
        man_path = manifest_path(root, panel_folder, bid)
        manifest = None
        if man_path.is_file():
            try:
                manifest = json.loads(man_path.read_text(encoding="utf-8"))
            except Exception as exc:
                items.append({"series_id": s["series_id"], "status": "unavailable", "reason": f"manifest_read:{exc}", "active": active})
                continue
        else:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": "manifest_missing", "active": active})
            continue
        items.append({
            "series_id": s["series_id"],
            "status": "active",
            "active": active,
            "manifest": manifest,
            "panel_folder": panel_folder,
        })
    return {"items": items, "count": len(items)}


def api_baseline_build(payload: dict[str, Any]) -> dict[str, Any]:
    """The HTTP endpoint does not run a background build; never claim acceptance."""
    series_id = str(payload.get("series_id") or "").strip()
    series = {s["series_id"]: s for s in _collector_series()}
    if series_id not in series:
        return {"ok": False, "error": "unknown_series", "status": 400}
    return {
        "ok": False,
        "error": "baseline_studio_required",
        "status": 410,
        "series_id": series_id,
        "note": "Synchronous Baseline builds are retired. Use the Baseline Studio web page or the asynchronous /api/baselines/builder/start workflow.",
    }


def api_baseline_activate(payload: dict[str, Any]) -> dict[str, Any]:
    series_id = str(payload.get("series_id") or "").strip()
    baseline_id = str(payload.get("baseline_id") or "").strip()
    if not series_id or not baseline_id:
        return {"ok": False, "error": "series_id and baseline_id required"}
    series = {s["series_id"]: s for s in _collector_series()}
    if series_id not in series:
        return {"ok": False, "error": "unknown_series"}
    folder = series[series_id].get("baseline_folder") or series_id.lower()
    try:
        from core.baseline_versions import activate
        root = _baseline_root()
        panel_folder = str(folder).replace("data/baseline/", "").strip("/").split("/")[-1]
        result = activate(root, panel_folder, baseline_id, expected_series_id=series_id)
        return {"ok": True, "series_id": series_id, "result": result}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def api_rule_config_get() -> dict[str, Any]:
    import hashlib
    path = ROOT / "config" / "core.json"
    raw = path.read_bytes()
    cfg = json.loads(raw.decode("utf-8"))
    rules = cfg.get("rules")
    revision = hashlib.sha256(raw).hexdigest()
    return {"rules": rules, "revision": revision, "path": str(path.relative_to(ROOT))}


def api_rule_config_post(payload: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    import os
    import tempfile

    path = ROOT / "config" / "core.json"
    raw = path.read_bytes()
    current_rev = hashlib.sha256(raw).hexdigest()
    expected = str(payload.get("expected_revision") or "").strip()
    if not expected:
        return {"ok": False, "error": "expected_revision_required", "status": 400}
    if expected != current_rev:
        return {
            "ok": False,
            "error": "revision_mismatch",
            "status": 409,
            "current_revision": current_rev,
        }
    new_rules = payload.get("rules")
    if new_rules is None:
        return {"ok": False, "error": "rules_required", "status": 400}
    # validate via core config_rules
    try:
        from core.rules.config_rules import validate_rules_section
        from core.config import load_collector_config_required
        active = set()
        try:
            coll = load_collector_config_required()
            for item in coll.get("series") or []:
                if isinstance(item, dict) and item.get("series_id") and item.get("enabled", True):
                    active.add(str(item["series_id"]))
        except Exception:
            pass
        normalized = validate_rules_section(new_rules, active_series_ids=active or None)
    except Exception as exc:
        return {"ok": False, "error": f"validation_failed: {exc}", "status": 400}

    cfg = json.loads(raw.decode("utf-8"))
    cfg["rules"] = {"rules": normalized}
    text = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    # atomic replace
    fd, tmp = tempfile.mkstemp(prefix="core-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
    new_rev = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"ok": True, "revision": new_rev, "rules": {"rules": normalized}}
