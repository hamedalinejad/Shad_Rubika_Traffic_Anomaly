"""Compact, source-grounded diagnostics for later model and baseline analysis.

The rotating JSONL log retains recent telemetry and model diagnostics.
Full historical replay requires the original collector databases.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import platform
import re
import statistics
import sys
import threading
import time
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA_VERSION = 3
_MAX_LOG_BYTES = 4 * 1024 * 1024
_LOG_BACKUPS = 15
_LOG_NAME = "model_analysis.jsonl"
_LOCK_NAME = "model_analysis.lock"
_DAY_MS = 86_400_000
_GRID_MS = 120_000
_SERIES_IDS = ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC")
_REDACT_KEYS = {"password", "passwd", "secret", "token", "api_token", "authorization", "cookie", "credential"}
_FORMULA_LOG_LAST: dict[tuple[str, str, str], float] = {}
_FORMULA_LOG_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _safe(value: Any, depth: int = 0) -> Any:
    if depth > 10:
        return "<max-depth>"
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            name = str(key)
            if name.casefold() in _REDACT_KEYS or any(part in name.casefold() for part in ("password", "secret", "api_token", "authorization")):
                result[name] = "<redacted>"
            else:
                result[name] = _safe(item, depth + 1)
        return result
    if isinstance(value, (list, tuple, set)):
        return [_safe(item, depth + 1) for item in value]
    if hasattr(value, "item"):
        try:
            return _safe(value.item(), depth + 1)
        except Exception:
            pass
    return str(value)[:2000]


def _file_lock(handle) -> None:
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                time.sleep(0.02)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _file_unlock(handle) -> None:
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass



def _process_metrics(pid: int | None = None) -> dict[str, Any]:
    """Best-effort process CPU/memory telemetry without a required dependency."""
    target_pid = int(pid or os.getpid())
    result: dict[str, Any] = {"pid": target_pid}
    if target_pid == os.getpid():
        result.update({
            "cpu_time_seconds": round(sum(os.times()[:2]), 3),
            "thread_count": threading.active_count(),
        })
    try:
        import psutil  # optional; never required for application startup
        process = psutil.Process(target_pid)
        memory = process.memory_info()
        result.update({
            "rss_bytes": int(memory.rss),
            "vms_bytes": int(memory.vms),
            "cpu_percent": process.cpu_percent(interval=None),
            "thread_count": process.num_threads(),
            "measurement_source": "psutil",
        })
        return result
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS_EX), wintypes.DWORD
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            handle = kernel32.OpenProcess(0x0400 | 0x0010, False, target_pid)
            if handle:
                try:
                    counters = _PROCESS_MEMORY_COUNTERS_EX()
                    counters.cb = ctypes.sizeof(counters)
                    if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        result.update({
                            "rss_bytes": int(counters.WorkingSetSize),
                            "private_bytes": int(counters.PrivateUsage),
                            "peak_rss_bytes": int(counters.PeakWorkingSetSize),
                            "measurement_source": "windows_psapi",
                        })
                finally:
                    kernel32.CloseHandle(handle)
        except Exception:
            pass
    return result

def write_event(
    project_root: Path | str,
    event: str,
    component: str,
    details: dict[str, Any] | None = None,
    *,
    severity: str = "INFO",
    session_id: str | None = None,
) -> bool:
    """Append one atomic, process-safe JSONL record. Logging never stops a service."""
    root = Path(project_root).resolve()
    log_path = root / "data" / "logs" / _LOG_NAME
    lock_path = root / "data" / "logs" / _LOCK_NAME
    payload = {
        "schema_version": _SCHEMA_VERSION,
        "timestamp_utc": _utc_now(),
        "timestamp_ms": int(time.time() * 1000),
        "severity": str(severity).upper(),
        "event": str(event),
        "component": str(component),
        "pid": os.getpid(),
        "process": _process_metrics(os.getpid()),
        "session_id": session_id,
        "details": _safe(details or {}),
    }
    try:
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as lock_handle:
            _file_lock(lock_handle)
            try:
                # Rotate under the same interprocess lock as append (Windows safe).
                if len(line) > _MAX_LOG_BYTES:
                    return False
                if log_path.exists() and log_path.stat().st_size + len(line) > _MAX_LOG_BYTES:
                    for index in range(_LOG_BACKUPS, 1, -1):
                        previous = log_path.with_name(f"{_LOG_NAME}.{index - 1}")
                        if previous.exists():
                            os.replace(previous, log_path.with_name(f"{_LOG_NAME}.{index}"))
                    os.replace(log_path, log_path.with_name(f"{_LOG_NAME}.1"))
                with log_path.open("ab", buffering=0) as output:
                    output.write(line)
            finally:
                _file_unlock(lock_handle)
        return True
    except Exception:
        return False


def _compressed_json(value: Any) -> tuple[str, str, int]:
    raw = json.dumps(_safe(value), ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    packed = zlib.compress(raw, level=6)
    return base64.b64encode(packed).decode("ascii"), hashlib.sha256(raw).hexdigest(), len(raw)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _formula_specification(config: dict[str, Any]) -> dict[str, Any]:
    """Versioned equation map matching the active Formula V3 implementation."""
    return {
        "algorithm": "causal_weekly_mad_adaptive_level_quantile_v3",
        "algorithm_revision": "3.4.0",
        "transform": "x_t = log1p(y_t)",
        "weekly_base": "B_t = median of exact historical x values at t - k*7d + j*120s; k=1..history_weeks; j=-radius..+radius; no interpolation.",
        "robust_scale": "Sigma_t = max(1.4826 * median(|R_ref - median(R_ref)|), sigma_floor), where R_ref are the weekly reference values.",
        "residual": "R_t = x_t - B_t",
        "causal_level_prior": "P_t = rolling median of qualified residuals over [t-level_window-exclusion, t-exclusion].",
        "level_winsorization": "C_t = P_t + clip(R_t-P_t, -3*Sigma_t, +3*Sigma_t); only qualified references train the Level.",
        "adaptive_level": "L_t = rolling median of C over the same strictly past-only shifted window; hold the last qualified Level when new samples are insufficient.",
        "expected": "E_t = max(0, B_t + L_t) in log1p space; Expected_raw = expm1(E_t).",
        "standardized_residual": "Z_t = (log1p(y_t) - E_t) / Sigma_t.",
        "calibration": "m50_t = past-only q50(|Z|); q80_t = past-only q80(|Z|); only finite |Z|<3 values train calibration over [t-calibration_days, t).",
        "calibration_readiness": "Require minimum_calibration_coverage_ratio of the expected two-minute calibration samples; hold last qualified quantiles/readiness when coverage falls below the gate.",
        "prediction_intervals": "Raw lower/upper = expm1(E_t +/- m_t*Sigma_t); lower bounds are clipped at zero. Only outer q80 is multiplied per series; Expected, Sigma, raw Z and m50 are unchanged.",
        "causality": "No future samples are used by weekly references, Level, or calibration; missing/gapped source points are not filled.",
        "readiness_gates": "Reference count and independent reference weeks, minimum accepted Level samples, calibration coverage, and finite ordered band limits must all pass.",
        "impulse_detector": "Separate past-only short-term impulse detector; its source and parameters are fingerprinted independently.",
        "effective_parameters": config,
    }


# Diagnostics are observational only; no experimental model is activated here.
_RESEARCH_TRACE_FIELDS = (
    "timestamp_ms", "status", "value_log1p", "base", "reference_count",
    "reference_week_count", "sigma", "residual", "clean_residual", "level",
    "level_sample_count", "expected", "expected_log1p", "z", "m50", "m80",
    "outer_band_multiplier", "calibration_sample_count", "lower_50", "upper_50",
    "lower_80", "upper_80", "benchmark_last_week", "spike_score",
    "spike_step_log1p", "spike_reference_step_log1p", "spike_deviation_log1p",
    "spike_scale_log1p", "spike_detected", "spike_direction",
)


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = min(1.0, max(0.0, q)) * (len(ordered) - 1)
    lo = int(position)
    hi = min(len(ordered) - 1, lo + 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (position - lo)


def _summary(values: list[float]) -> dict[str, Any]:
    finite = [float(v) for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    if not finite:
        return {"count": 0}
    median = statistics.median(finite)
    return {
        "count": len(finite), "min": min(finite), "max": max(finite),
        "mean": statistics.fmean(finite), "median": median,
        "p01": _quantile(finite, .01), "p05": _quantile(finite, .05),
        "p25": _quantile(finite, .25), "p75": _quantile(finite, .75),
        "p95": _quantile(finite, .95), "p99": _quantile(finite, .99),
        "mad": statistics.median([abs(x - median) for x in finite]),
        "std_population": statistics.pstdev(finite),
    }


def _telemetry_research_profile(rows: list[dict[str, Any]], *, now_ms: int) -> dict[str, Any]:
    """Derived, source-only statistics; never used in live model decisions."""
    series = []
    for row in rows:
        try:
            ts = int(row.get("timestamp_ms") or 0)
            value = float(row.get("value_raw") if row.get("value_raw") is not None else row.get("value"))
            if ts > 0 and math.isfinite(value) and value >= 0:
                series.append((ts, value))
        except (ValueError, TypeError, OverflowError):
            pass
    # Deduplicate by timestamp and sort; avoid silently interpolating missing slots.
    dedup = {ts: val for ts, val in series}
    series = sorted(dedup.items())
    result: dict[str, Any] = {
        "schema": "research_features_v1", "derived_only": True,
        "source_points": len(series), "feature_windows_minutes": [10, 60, 360, 1440],
        "timestamp_policy": "source_epoch_utc; no gap filling or resampling",
    }
    if not series:
        return result
    values_by_ts = dict(series)
    latest = series[-1][0]
    result["latest_timestamp_ms"] = latest
    result["age_seconds"] = max(0, (now_ms - latest) / 1000)
    for minutes in (10, 60, 360, 1440):
        cut = latest - minutes * 60_000
        bucket = [(ts, v) for ts, v in series if ts >= cut]
        vals = [v for _, v in bucket]
        logs = [math.log1p(v) for v in vals]
        steps = [(math.log1p(v) - math.log1p(values_by_ts[ts - _GRID_MS]))
                 for ts, v in bucket if ts - _GRID_MS in values_by_ts]
        differences = [(v - values_by_ts[ts - _GRID_MS])
                       for ts, v in bucket if ts - _GRID_MS in values_by_ts]
        desired = minutes * 60 // 120 + 1
        result[f"window_{minutes}m"] = {
            "points": len(bucket), "expected_grid_points": desired,
            "coverage_ratio": min(1.0, len(bucket) / desired),
            "values": _summary(vals), "log1p_values": _summary(logs),
            "exact_2min_log_changes": _summary(steps),
            "exact_2min_absolute_changes": _summary(differences),
            "positive_step_count": sum(v > 0 for v in steps),
            "negative_step_count": sum(v < 0 for v in steps),
            "zero_step_count": sum(v == 0 for v in steps),
            "missing_step_pairs": max(0, len(bucket)-1-len(steps)),
            "net_change": (vals[-1] - vals[0]) if len(vals) > 1 else None,
            "net_log_change": (logs[-1] - logs[0]) if len(logs) > 1 else None,
        }
    intervals = [(series[i][0] - series[i-1][0]) / 1000 for i in range(1, len(series))]
    result["cadence_seconds"] = _summary(intervals)
    result["gap_over_2min_count"] = sum(dt > 120.5 for dt in intervals)
    result["gap_over_5min_count"] = sum(dt > 300 for dt in intervals)
    # Correlation is valid only on exact causal epoch-matched comparisons.
    correlations = {}
    for lag in (1, 2, 5, 15, 30, 60, 180, 720):
        pairs = [(math.log1p(v), math.log1p(values_by_ts[ts-lag*_GRID_MS]))
                 for ts, v in series if ts-lag*_GRID_MS in values_by_ts]
        if len(pairs) < 3:
            correlations[str(lag)] = {"pairs": len(pairs), "pearson": None}
            continue
        xs, ys = zip(*pairs)
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        dx = sum((x-mx)**2 for x in xs)
        dy = sum((y-my)**2 for y in ys)
        cov = sum((x-mx)*(y-my) for x, y in pairs)
        correlations[str(lag)] = {"pairs": len(pairs), "pearson": cov / math.sqrt(dx*dy) if dx > 0 and dy > 0 else None}
    result["exact_slot_log_autocorrelation_lags_2min"] = correlations
    return result


def _historical_research_profile(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Weekly/diurnal structure and wave-shape descriptors, no change to readings."""
    points: dict[int, float] = {}
    for row in rows:
        try:
            ts = int(row.get("timestamp_ms") or 0)
            val = float(row.get("value_raw") if row.get("value_raw") is not None else row.get("value"))
            if ts > 0 and math.isfinite(val) and val >= 0:
                points[ts] = val
        except (ValueError, TypeError, OverflowError):
            pass
    by_hour: dict[int, list[float]] = {h: [] for h in range(24)}
    by_weekday: dict[int, list[float]] = {d: [] for d in range(7)}
    by_weekday_hour: dict[str, list[float]] = {}
    step_logs: list[float] = []
    step_abs: list[float] = []
    for ts, val in sorted(points.items()):
        # Iranian local time is UTC+03:30 year-round, without changing epoch.
        local_dt = datetime.fromtimestamp((ts + 3.5 * 3600_000) / 1000, tz=timezone.utc)
        weekday, hour = local_dt.weekday(), local_dt.hour
        log_val = math.log1p(val)
        by_hour[hour].append(log_val)
        by_weekday[weekday].append(log_val)
        by_weekday_hour.setdefault(f"{weekday}:{hour:02d}", []).append(log_val)
        if ts - _GRID_MS in points:
            previous = points[ts - _GRID_MS]
            step_logs.append(log_val - math.log1p(previous))
            step_abs.append(val - previous)
    ordered = sorted(points)
    longest_gap = max((ordered[i]-ordered[i-1] for i in range(1,len(ordered))),default=None)
    return {
        "profile_version": 1,
        "timezone": "Asia/Tehran (UTC+03:30); source epoch untouched",
        "points": len(points), "first_timestamp_ms": ordered[0] if ordered else None,
        "last_timestamp_ms": ordered[-1] if ordered else None,
        "longest_gap_ms": longest_gap,
        "log1p_value_distribution": _summary([math.log1p(v) for v in points.values()]),
        "raw_value_distribution": _summary(list(points.values())),
        "adjacent_2min_log_changes": _summary(step_logs),
        "adjacent_2min_raw_changes": _summary(step_abs),
        "hourly_log1p": {str(h): _summary(vals) for h, vals in by_hour.items()},
        "weekday_log1p": {str(d): _summary(vals) for d, vals in by_weekday.items()},
        "weekday_hour_log1p": {k: _summary(v) for k,v in by_weekday_hour.items()},
    }


def _research_point_trace(points: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compact lossless-on-JSON-floats model trace, with status/reason information."""
    rows = [[_safe(point.get(key)) for key in _RESEARCH_TRACE_FIELDS]
            for point in points if isinstance(point, dict)]
    encoded, digest, raw_bytes = _compressed_json(rows)
    return ({
        "columns": list(_RESEARCH_TRACE_FIELDS), "row_count": len(rows),
        "encoding": "zlib+base64+json", "payload_sha256": digest,
        "uncompressed_bytes": raw_bytes, "payload_b64": encoded,
        "replay_scope": "model outputs at requested timestamps; raw history in history_seed_chunk / telemetry_delta",
    }, {"row_count": len(rows), "sha256": digest})


def _research_protocol() -> dict[str, Any]:
    return {
        "purpose": "offline counterfactual formula discovery; no automatic live parameter updates",
        "candidate_axes": {
            "history_weeks": [2, 3, 4, 5, 6, 8, 10, 12],
            "nearby_weekly_radius_slots": [0, 1, 2, 3, 5, 7],
            "level_lookback_minutes": [30, 60, 90, 120, 180, 360],
            "level_exclusion_minutes": [4, 10, 15, 20, 30, 60],
            "calibration_days": [7, 14, 21, 28, 42],
            "sigma_floor": [0.03, 0.05, 0.07, 0.10],
            "outer_multiplier": [1.0, 1.05, 1.10, 1.20],
        },
        "independent_metrics": ["MAE", "RMSE", "WAPE", "sMAPE", "bias",
            "coverage_50", "coverage_80", "mean_interval_width", "pinball_loss",
            "interval_score", "ready_ratio", "calibration_error", "false_alarm_rate",
            "miss_rate", "detection_latency", "compute_seconds"],
        "validation": "strict past-only, chronological rolling origin with untouched holdout; same timestamps and readiness accounting",
        "constraints": ["never train on heldout future observations",
            "report coverage and unmatched/unready separately",
            "do not optimize on one short window", "separate sessions and traffic",
            "do not call alarm detection quality measurable without labeled events",
            "preserve current production formula until offline evaluation passes"],
    }


def _source_fingerprints(root: Path) -> dict[str, Any]:
    paths = (
        "src/analysis_log.py",
        "src/baseline_v3_model.py",
        "src/baseline.py",
        "src/baseline_creator.py",
        "src/session_spike.py",
        "src/baseline_worker.py",
        "core/baseline_contract.py",
        "core/baseline_versions.py",
        "core/baseline_store.py",
        "core/worker.py",
        "collector_v4/baseline_source.py",
        "collector_v4/collector.py",
        "collector/runner.py",
        "run_core.py",
        "web-dashboard/server.py",
        "web-dashboard/dashboard_api/web_dashboard_live_formula_v3.py",
        "web-dashboard/dashboard_api/baseline_builder.py",
        "config/baseline.json",
        "config/core.json",
        "config/collector.json",
        "collector_v4/registry.json",
    )
    result = {}
    for relative in paths:
        path = root / relative
        try:
            raw = path.read_bytes()
            stat = path.stat()
            result[relative] = {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size_bytes": stat.st_size,
                "modified_ns": stat.st_mtime_ns,
            }
        except OSError:
            result[relative] = {"available": False}
    return result

def _formula_config(root: Path) -> dict[str, Any]:
    config = _read_json(root / "config" / "baseline.json") or {}
    algorithm = config.get("algorithm") if isinstance(config.get("algorithm"), dict) else {}
    formula = algorithm.get("formula_v3") if isinstance(algorithm.get("formula_v3"), dict) else {}
    return dict(formula)


def _compact_row(row: dict[str, Any]) -> list[Any]:
    raw_value = row.get("value_raw")
    if raw_value is None:
        try:
            raw_value = format(float(row.get("value")), ".17g")
        except (TypeError, ValueError, OverflowError):
            raw_value = None
    lag = row.get("source_lag_seconds")
    try:
        lag = round(float(lag), 3) if lag is not None else None
    except (TypeError, ValueError, OverflowError):
        lag = None
    return [
        int(row.get("timestamp_ms") or 0),
        str(raw_value) if raw_value is not None else None,
        str(row.get("source_quality") or "unknown"),
        lag,
        int(row.get("baseline_slot_timestamp_ms") or 0),
        int(row.get("baseline_slot_offset_ms") or 0),
        row.get("collected_at_utc"),
    ]


def _compact_source_audit(audit: Any) -> dict[str, Any] | None:
    if not isinstance(audit, dict):
        return None
    keys = (
        "graph_id", "series_id", "db_revisions", "rows_read_by_database",
        "rows_in_union", "duplicate_hot_cold_rows", "cross_store_value_mismatches",
        "conflict_timestamps", "rows_included", "rows_included_by_quality",
        "rows_excluded_by_reason", "source_timestamp_min_ms", "source_timestamp_max_ms",
        "mapped_slot_min_ms", "mapped_slot_max_ms", "expected_two_minute_slots",
        "observed_two_minute_slots", "slot_coverage_ratio", "source_cadence",
        "requested_window_start_ms", "requested_window_end_ms",
        "requested_window_expected_two_minute_slots", "requested_window_observed_two_minute_slots",
        "requested_window_missing_two_minute_slots", "requested_window_slot_coverage_ratio",
        "ingest_lag_seconds_at_collection", "timestamp_offset_ms", "rows_sha256",
        "data_version_id",
    )
    return {key: audit.get(key) for key in keys if key in audit}


def _compact_formula_diagnostics(diagnostics: Any) -> dict[str, Any]:
    if not isinstance(diagnostics, dict):
        return {}
    result = dict(diagnostics)
    if "collector_v4_source_audit" in result:
        result["collector_v4_source_audit"] = _compact_source_audit(result.get("collector_v4_source_audit"))
    return result

def _cache_snapshot(root: Path) -> dict[str, Any]:
    path = root / "data" / "baseline" / "formula_v3_live_cache.sqlite"
    if not path.is_file():
        return {sid: {"available": False, "reason": "cache_file_missing"} for sid in _SERIES_IDS}
    import sqlite3
    result: dict[str, Any] = {}
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            for sid in _SERIES_IDS:
                row = conn.execute(
                    "SELECT fingerprint, points_json, diagnostics_json FROM formula_v3_live_cache WHERE series_id=?",
                    (sid,),
                ).fetchone()
                if not row:
                    result[sid] = {"available": False, "reason": "series_cache_missing"}
                    continue
                try:
                    points = json.loads(row[1] or "[]")
                except ValueError:
                    points = []
                try:
                    diagnostics = json.loads(row[2] or "{}")
                except ValueError:
                    diagnostics = {}
                latest = points[-1] if isinstance(points, list) and points and isinstance(points[-1], dict) else None
                result[sid] = {
                    "available": True,
                    "fingerprint": str(row[0]),
                    "cached_points": len(points) if isinstance(points, list) else 0,
                    "diagnostics": _compact_formula_diagnostics(diagnostics),
                    "latest_point": latest,
                }
        finally:
            conn.close()
    except Exception as exc:
        return {sid: {"available": False, "reason": f"{type(exc).__name__}: {exc}"[:500]} for sid in _SERIES_IDS}
    return result


def _relative_or_basename(root: Path, raw: Any) -> str | None:
    if raw is None:
        return None
    try:
        path = Path(str(raw)).expanduser()
        if not path.is_absolute():
            path = root / path
        resolved = path.resolve()
        try:
            return resolved.relative_to(root.resolve()).as_posix()
        except ValueError:
            return resolved.name
    except Exception:
        return Path(str(raw)).name

def _core_baseline_snapshot(root: Path) -> dict[str, Any]:
    payload = _read_json(root / "data" / "reports" / "core" / "baseline_runtime_status.json")
    if not payload:
        return {"available": False}
    core_age = None
    updated = str(payload.get("updated_at_utc") or "")
    if updated:
        try:
            parsed = datetime.fromisoformat(updated[:-1] + "+00:00" if updated.endswith("Z") else updated)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            core_age = max(0.0, (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds())
        except ValueError:
            pass
    core_pid = payload.get("pid")
    return {
        "available": True,
        "pid": core_pid,
        "process_resources": _process_metrics(core_pid) if core_pid and core_age is not None and core_age <= 300 else {},
        "status_age_seconds": round(core_age, 1) if core_age is not None else None,
        "phase": payload.get("phase"),
        "updated_at_utc": payload.get("updated_at_utc"),
        "config_revision": payload.get("config_revision"),
        "collector_registry_status": payload.get("collector_registry_status"),
        "collector_registry_error": payload.get("collector_registry_error"),
        "config_reload_status": payload.get("config_reload_status"),
        "config_reload_error": payload.get("config_reload_error"),
        "restart_required_resources": payload.get("restart_required_resources"),
        "load_errors": payload.get("load_errors"),
        "indexed_series_count": payload.get("indexed_series_count"),
        "indexed_slots_total": payload.get("indexed_slots_total"),
        "series": payload.get("series") or {},
        "opened_resources": {
            key: ([_relative_or_basename(root, item) for item in value]
                  if isinstance(value, list) and key.endswith("tables")
                  else _relative_or_basename(root, value) if "path" in key or key.endswith("_sqlite")
                  else value)
            for key, value in (payload.get("opened_resources") or {}).items()
        },
        "baseline_root": _relative_or_basename(root, payload.get("baseline_root")),
        "loaded_file_signature": [
            [_relative_or_basename(root, item[0]), *item[1:]]
            if isinstance(item, (list, tuple)) and item else item
            for item in (payload.get("loaded_file_signature") or [])
        ],
        "effective_series": {
            sid: (payload.get("effective_series") or {}).get(sid)
            for sid in _SERIES_IDS if sid in (payload.get("effective_series") or {})
        },
    }


def _legacy_collector_snapshot(root: Path) -> dict[str, Any]:
    """Read the legacy Collector heartbeat and the two relevant Bus queues."""
    config = _read_json(root / "config" / "collector.json")
    if not config:
        return {"available": False, "reason": "collector_config_missing"}
    runtime = config.get("runtime") if isinstance(config.get("runtime"), dict) else {}
    heartbeat_rel = str(runtime.get("heartbeat_path") or "data/runtime/collector_heartbeat.json")
    heartbeat_path = Path(heartbeat_rel)
    if not heartbeat_path.is_absolute():
        heartbeat_path = root / heartbeat_path
    heartbeat = _read_json(heartbeat_path) or {}
    heartbeat_age = None
    stamp = str(heartbeat.get("last_heartbeat_utc") or "")
    if stamp:
        try:
            parsed = datetime.fromisoformat(stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            heartbeat_age = round((datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds(), 1)
        except ValueError:
            pass

    bus_cfg = config.get("bus") if isinstance(config.get("bus"), dict) else {}
    bus_path = Path(str(bus_cfg.get("sqlite_path") or "data/bus/points.sqlite"))
    if not bus_path.is_absolute():
        bus_path = root / bus_path
    series_results: dict[str, Any] = {}
    try:
        import sqlite3
        if bus_path.is_file():
            conn = sqlite3.connect(bus_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            try:
                tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for item in config.get("series") or []:
                    if not isinstance(item, dict):
                        continue
                    sid = str(item.get("series_id") or "")
                    if sid not in _SERIES_IDS:
                        continue
                    table = str(item.get("bus_table") or bus_cfg.get("table") or "points")
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table) or table not in tables:
                        series_results[sid] = {"available": False, "table": table, "reason": "bus_table_missing_or_invalid"}
                        continue
                    stats = None
                    if "collector_bus_stats" in tables:
                        stats = conn.execute(
                            "SELECT total,pending FROM collector_bus_stats WHERE table_name=?", (table,)
                        ).fetchone()
                    query = (
                        "SELECT COALESCE(source_timestamp_ms,timestamp_ms) AS timestamp_ms, "
                        "value_raw,value,collected_at_utc,source_lag_seconds,processed,grid_status "
                        f'FROM "{table}" WHERE series_id=? '
                        "ORDER BY COALESCE(source_timestamp_ms,timestamp_ms) DESC LIMIT 1"
                    )
                    latest = conn.execute(query, (sid,)).fetchone()
                    series_results[sid] = {
                        "available": True, "table": table,
                        "total": int(stats[0]) if stats else None,
                        "pending": int(stats[1]) if stats else None,
                        "processed": max(0, int(stats[0]) - int(stats[1])) if stats else None,
                        "latest": dict(latest) if latest else None,
                    }
            finally:
                conn.close()
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"[:800]}

    pid = heartbeat.get("pid")
    return {
        "available": True,
        "heartbeat_available": bool(heartbeat),
        "heartbeat_status": heartbeat.get("status"),
        "heartbeat_age_seconds": heartbeat_age,
        "pid": pid,
        "process_resources": _process_metrics(pid) if pid and heartbeat_age is not None and heartbeat_age <= 60 else {},
        "phase": heartbeat.get("phase"),
        "cycle_count": heartbeat.get("cycle_count"),
        "enabled_series_count": heartbeat.get("enabled_series_count"),
        "consecutive_failures": heartbeat.get("consecutive_failures"),
        "last_cycle_started_utc": heartbeat.get("last_cycle_started_utc"),
        "last_cycle_finished_utc": heartbeat.get("last_cycle_finished_utc"),
        "last_cycle_result": heartbeat.get("last_cycle_result"),
        "last_cycle_counts": heartbeat.get("last_cycle_counts"),
        "last_error": heartbeat.get("last_error"),
        "bus_path": str(bus_cfg.get("sqlite_path") or "data/bus/points.sqlite"),
        "bus_available": bus_path.is_file(),
        "series": series_results,
    }


def _core_detection_snapshot(root: Path) -> dict[str, Any]:
    config = _read_json(root / "config" / "core.json") or {}
    stores = config.get("stores") if isinstance(config.get("stores"), dict) else {}
    raw_path = str(stores.get("evaluations_sqlite") or stores.get("detections_sqlite") or "data/core/detections.sqlite")
    path = Path(raw_path)
    if not path.is_absolute():
        path = root / path
    if not path.is_file():
        return {"available": False, "reason": "detections_database_missing"}
    import sqlite3
    now_ms = int(time.time() * 1000)
    lower_ms = now_ms - _DAY_MS
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='detections'").fetchone():
                return {"available": False, "reason": "detections_table_missing"}
            counts = conn.execute(
                "SELECT series_id,COUNT(*) AS count,MAX(timestamp_ms) AS latest_timestamp_ms, "
                "MAX(created_at_utc) AS latest_created_at_utc "
                "FROM detections WHERE timestamp_ms>=? AND series_id IN (?,?) GROUP BY series_id",
                (lower_ms, *_SERIES_IDS),
            ).fetchall()
            severity_rows = conn.execute(
                "SELECT series_id,severity,label,COUNT(*) AS count FROM detections "
                "WHERE timestamp_ms>=? AND series_id IN (?,?) GROUP BY series_id,severity,label",
                (lower_ms, *_SERIES_IDS),
            ).fetchall()
            recent = conn.execute(
                "SELECT id,series_id,timestamp_ms,value,label,severity,agree,baseline_status,detail_json,created_at_utc "
                "FROM detections WHERE series_id IN (?,?) ORDER BY timestamp_ms DESC LIMIT 20",
                _SERIES_IDS,
            ).fetchall()
        finally:
            conn.close()
        recent_rows = []
        for row in recent:
            item = dict(row)
            raw_detail = item.pop("detail_json", None)
            try:
                item["detail"] = json.loads(raw_detail or "{}")
            except (TypeError, ValueError):
                item["detail"] = {"parse_error": True}
            recent_rows.append(item)
        return {
            "available": True,
            "window_hours": 24,
            "counts_by_series": [dict(row) for row in counts],
            "severity_label_counts": [dict(row) for row in severity_rows],
            "recent_decisions": recent_rows,
        }
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"[:800]}

def _baseline_job_snapshot(root: Path) -> dict[str, Any]:
    base = root / "data" / "reports" / "baseline_builder"
    try:
        manifests = list(base.glob("????-??-??/*/manifest.json"))
        if not manifests:
            return {"available": False}
        newest = max(manifests, key=lambda item: item.stat().st_mtime)
        manifest = _read_json(newest) or {}
        progress = _read_json(newest.with_name("progress.json")) or {}
        panels = []
        for item in manifest.get("panels") or []:
            if not isinstance(item, dict):
                continue
            panels.append({key: item.get(key) for key in (
                "series_id", "panel_folder", "status", "stage", "baseline_rows",
                "baseline_ready_slots", "baseline_insufficient_slots", "baseline_slot_coverage_ratio",
                "baseline_ready_coverage_ratio", "baseline_compute_seconds", "baseline_total_seconds",
                "baseline_window_days", "baseline_window_effective_days", "algorithm_version",
            ) if key in item})
        return {
            "available": True,
            "run_id": manifest.get("run_id"),
            "process_id": manifest.get("process_id"),
            "process_resources": _process_metrics(manifest.get("process_id"))
            if manifest.get("process_id") and str(manifest.get("status") or "").casefold() in {"starting", "running"} else {},
            "status": manifest.get("status"),
            "stage": manifest.get("stage") or manifest.get("current_stage"),
            "started_at_utc": manifest.get("started_at_utc"),
            "finished_at_utc": manifest.get("finished_at_utc"),
            "window_days": manifest.get("window_days"),
            "source": (manifest.get("source") or {}).get("source_type"),
            "expected_panels": manifest.get("expected_panels"),
            "completed_panels": manifest.get("completed_panels"),
            "failed_panels": manifest.get("failed_panels"),
            "current_panel": manifest.get("current_panel") or progress.get("current_panel"),
            "progress_percent": progress.get("progress_percent"),
            "panels": panels,
            "fatal_error": manifest.get("fatal_error"),
        }
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"[:500]}


def _resource_snapshot() -> dict[str, Any]:
    payload = _process_metrics(os.getpid())
    payload.update({
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
    })
    try:
        import psutil
        virtual_memory = psutil.virtual_memory()
        payload.update({
            "system_memory_total_bytes": int(virtual_memory.total),
            "system_memory_available_bytes": int(virtual_memory.available),
            "system_memory_percent_used": float(virtual_memory.percent),
            "psutil_available": True,
        })
    except Exception:
        payload["psutil_available"] = False
    return payload


class AnalysisMonitor:
    def __init__(self, project_root: Path | str, *, interval_seconds: int = 300, history_days: int = 84):
        self.root = Path(project_root).resolve()
        self.interval_seconds = max(120, int(interval_seconds))
        self.history_days = 1  # logging only; never changes model training history
        self.session_id = uuid.uuid4().hex[:16]
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_seen: dict[str, int] = {}
        self._seen_values: dict[str, dict[int, str]] = {}
        self._last_audit: dict[str, dict[str, Any]] = {}
        self._last_revision_total: dict[str, int] = {}
        self._seed_completed: set[str] = set()
        self._last_job_signature: str | None = None
        self._last_core_signature: str | None = None
        self._source_fingerprint_cache: dict[str, Any] | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        write_event(self.root, "process_start", "dashboard", {
            "application": "Grafana-31",
            "version": "1.2.6",
            "monitor_interval_seconds": self.interval_seconds,
            "history_seed_days": 1,
            "log_file": f"data/logs/{_LOG_NAME}",
        }, session_id=self.session_id)
        self._thread = threading.Thread(target=self._run, name="model-analysis-log", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        write_event(self.root, "process_stop", "dashboard", {}, session_id=self.session_id)

    def _graphs(self) -> dict[str, dict[str, Any]]:
        from collector_v4.baseline_source import load_v4_registry
        registry = load_v4_registry(self.root)
        return {sid: registry[sid] for sid in _SERIES_IDS if sid in registry}

    def _write_seed(self, reason: str, *, only_missing: bool = False) -> None:
        now_ms = int(time.time() * 1000)
        lower_ms = now_ms - _DAY_MS + 1
        write_event(self.root, "history_seed_started", "analysis_logger", {
            "reason": reason,
            "history_days": 1,
            "chunk_days": 7,
            "lower_timestamp_ms": lower_ms,
            "upper_timestamp_ms": now_ms,
        }, session_id=self.session_id)
        try:
            graphs = self._graphs()
        except Exception as exc:
            write_event(self.root, "history_seed_registry_error", "analysis_logger", {
                "error_type": type(exc).__name__, "error": str(exc)[:1000]
            }, severity="WARNING", session_id=self.session_id)
            return
        for sid in _SERIES_IDS:
            if only_missing and sid in self._seed_completed:
                continue
            graph = graphs.get(sid)
            if graph is None:
                write_event(self.root, "history_seed_series_missing", "analysis_logger", {
                    "series_id": sid, "reason": "series_not_registered"
                }, severity="WARNING", session_id=self.session_id)
                continue
            try:
                self._write_seed_series(sid, graph, reason, lower_ms, now_ms)
            except Exception as exc:
                write_event(self.root, "history_seed_series_error", "analysis_logger", {
                    "series_id": sid,
                    "reason": reason,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:1200],
                }, severity="WARNING", session_id=self.session_id)

    def _write_seed_series(
        self, sid: str, graph: dict[str, Any], reason: str, lower_ms: int, now_ms: int
    ) -> None:
        from collector_v4.baseline_source import read_graph_points
        started = time.perf_counter()
        chunk_days = 7
        chunk_ms = chunk_days * _DAY_MS
        total_rows = 0
        first_timestamp = None
        last_timestamp = 0
        chunk_audits = []
        digest = hashlib.sha256()
        recent_values: dict[int, str] = {}
        chunk_index = 0
        cursor = lower_ms
        while cursor <= now_ms:
            upper_exclusive = min(now_ms + 1, cursor + chunk_ms)
            upper = upper_exclusive - 1
            # Seven-day reads keep the Collector snapshot lock short; the
            # logger never holds it for the complete 84-day history scan.
            rows, audit = read_graph_points(
                graph, project_root=self.root, lower_ms=cursor, upper_ms=upper
            )
            compact = [_compact_row(row) for row in rows]
            raw = json.dumps(compact, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            digest.update(raw)
            total_rows += len(compact)
            if compact:
                first_timestamp = compact[0][0] if first_timestamp is None else min(first_timestamp, compact[0][0])
                last_timestamp = max(last_timestamp, compact[-1][0])
            encoded, chunk_hash, raw_size = _compressed_json(compact)
            write_event(self.root, "history_seed_chunk", "analysis_logger", {
                "series_id": sid,
                "reason": reason,
                "chunk_index": chunk_index,
                "chunk_days": chunk_days,
                "window_start_ms": cursor,
                "window_end_ms": upper,
                "row_count": len(compact),
                "first_timestamp_ms": compact[0][0] if compact else None,
                "last_timestamp_ms": compact[-1][0] if compact else None,
                "encoding": "zlib+base64+json",
                "payload_sha256": chunk_hash,
                "uncompressed_bytes": raw_size,
                "research_recent_profile": _telemetry_research_profile(rows, now_ms=now_ms),
                "source_audit": {
                    key: audit.get(key) for key in (
                        "data_version_id", "db_revisions", "rows_sha256", "rows_in_union",
                        "rows_included", "rows_included_by_quality", "rows_excluded_by_reason",
                        "duplicate_hot_cold_rows", "cross_store_value_mismatches",
                        "slot_coverage_ratio", "requested_window_slot_coverage_ratio",
                        "source_cadence", "timestamp_offset_ms", "ingest_lag_seconds_at_collection",
                    ) if key in audit
                },
                "payload_b64": encoded,
            }, session_id=self.session_id)
            chunk_audits.append({
                "window_start_ms": cursor,
                "window_end_ms": upper,
                "rows": len(compact),
                "data_version_id": audit.get("data_version_id"),
                "rows_sha256": audit.get("rows_sha256"),
                "db_revisions": audit.get("db_revisions"),
                "rows_excluded_by_reason": audit.get("rows_excluded_by_reason"),
            })
            cutoff = now_ms - _DAY_MS
            for row in rows:
                ts = int(row.get("timestamp_ms") or 0)
                if ts >= cutoff:
                    recent_values[ts] = json.dumps(_compact_row(row)[1:6], separators=(",", ":"))
            chunk_index += 1
            cursor = upper_exclusive
        self._last_seen[sid] = last_timestamp
        self._seen_values[sid] = recent_values
        if total_rows > 0:
            self._seed_completed.add(sid)
        final_revisions = chunk_audits[-1].get("db_revisions") if chunk_audits else {}
        if isinstance(final_revisions, dict):
            self._last_revision_total[sid] = sum(
                int(value) for value in final_revisions.values()
                if isinstance(value, (int, float)) and value is not None
            )
        write_event(self.root, "history_seed_completed", "analysis_logger", {
            "series_id": sid,
            "reason": reason,
            "row_count": total_rows,
            "first_timestamp_ms": first_timestamp,
            "last_timestamp_ms": last_timestamp or None,
            "history_days": 1,
            "chunk_days": chunk_days,
            "chunk_count": chunk_index,
            "chunk_audits": chunk_audits,
            "raw_payload_sha256": digest.hexdigest(),
            "read_seconds": round(time.perf_counter() - started, 3),
        }, session_id=self.session_id)

    def _collect_deltas(self, now_ms: int) -> dict[str, Any]:
        from collector_v4.baseline_source import read_graph_points
        result: dict[str, Any] = {}
        try:
            graphs = self._graphs()
        except Exception as exc:
            write_event(self.root, "collector_registry_read_error", "analysis_logger", {
                "error_type": type(exc).__name__, "error": str(exc)[:1000]
            }, severity="WARNING", session_id=self.session_id)
            return result
        for sid, graph in graphs.items():
            lower_ms = max(now_ms - _DAY_MS, (self._last_seen.get(sid, now_ms) or now_ms) - 15 * 60_000)
            try:
                rows, audit = read_graph_points(graph, project_root=self.root, lower_ms=min(lower_ms, now_ms - _DAY_MS), upper_ms=now_ms)
            except Exception as exc:
                write_event(self.root, "collector_snapshot_read_error", "analysis_logger", {
                    "series_id": sid, "error_type": type(exc).__name__, "error": str(exc)[:1000]
                }, severity="WARNING", session_id=self.session_id)
                result[sid] = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:1000]}
                continue
            seen = self._seen_values.setdefault(sid, {})
            changed: list[list[Any]] = []
            for row in rows:
                ts = int(row.get("timestamp_ms") or 0)
                value_key = json.dumps(_compact_row(row)[1:6], separators=(",", ":"))
                if ts > 0 and seen.get(ts) != value_key:
                    changed.append(_compact_row(row))
                    seen[ts] = value_key
            latest = max((int(row.get("timestamp_ms") or 0) for row in rows), default=self._last_seen.get(sid, 0))
            previous_latest = self._last_seen.get(sid, latest)
            expected_new = max(0, (latest - previous_latest) // _GRID_MS)
            revisions = audit.get("db_revisions") if isinstance(audit.get("db_revisions"), dict) else {}
            revision_total = sum(
                int(value) for value in revisions.values()
                if isinstance(value, (int, float)) and value is not None
            )
            previous_revision_total = self._last_revision_total.get(sid, revision_total)
            revision_delta = revision_total - previous_revision_total
            historical_revision = (
                any(row[0] <= previous_latest for row in changed)
            )
            if changed:
                encoded, digest, raw_size = _compressed_json(changed)
                write_event(self.root, "telemetry_delta", "collector_v4", {
                    "series_id": sid,
                    "point_count": len(changed),
                    "first_timestamp_ms": min(row[0] for row in changed),
                    "last_timestamp_ms": max(row[0] for row in changed),
                    "latest_source_timestamp_ms": latest,
                    "encoding": "zlib+base64+json",
                    "payload_sha256": digest,
                    "uncompressed_bytes": raw_size,
                    "payload_b64": encoded,
                    "historical_revision_suspected": historical_revision,
                }, session_id=self.session_id)
            self._last_seen[sid] = max(previous_latest, latest)
            self._last_revision_total[sid] = revision_total
            cutoff = now_ms - _DAY_MS
            self._seen_values[sid] = {ts: val for ts, val in seen.items() if ts >= cutoff}
            self._last_audit[sid] = dict(audit)
            research_profile = _telemetry_research_profile(rows, now_ms=now_ms)
            result[sid] = {
                "research_telemetry_profile": research_profile,
                "latest_timestamp_ms": latest,
                "latest_value": rows[-1].get("value") if rows else None,
                "rows_in_read_window": len(rows),
                "delta_points_logged": len(changed),
                "historical_revision_suspected": historical_revision,
                "raw_revision_delta": revision_delta,
                "expected_new_slots": expected_new,
                "audit": {
                    key: audit.get(key) for key in (
                        "data_version_id", "db_revisions", "rows_sha256", "rows_in_union",
                        "rows_included", "rows_included_by_quality", "rows_excluded_by_reason",
                        "duplicate_hot_cold_rows", "cross_store_value_mismatches",
                        "slot_coverage_ratio", "requested_window_slot_coverage_ratio",
                        "requested_window_expected_two_minute_slots", "requested_window_missing_two_minute_slots",
                        "source_cadence", "timestamp_offset_ms", "ingest_lag_seconds_at_collection",
                    ) if key in audit
                },
            }
            if historical_revision:
                write_event(self.root, "historical_revision_detected", "collector_v4", {
                    "series_id": sid,
                    "changed_points": len(changed),
                    "expected_new_slots": expected_new,
                    "raw_revision_delta": revision_delta,
                    "latest_timestamp_ms": latest,
                    "action": "retain_database_history_and_log_recent_deltas",
                }, severity="WARNING", session_id=self.session_id)
                # Historical corrections remain in the source database.
                # Do not re-export all history or skip the other series.
        return result

    def _runtime_snapshot(self, collector: dict[str, Any]) -> None:
        config = _formula_config(self.root)
        formula_cache = _cache_snapshot(self.root)
        core = _core_baseline_snapshot(self.root)
        baseline_job = _baseline_job_snapshot(self.root)
        legacy_collector = _legacy_collector_snapshot(self.root)
        core_detections = _core_detection_snapshot(self.root)
        resources = _resource_snapshot()
        config_bytes = json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        snapshot = {
            "application": "Grafana-31",
            "version": "1.2.6",
            "monitor_interval_seconds": self.interval_seconds,
            "history_seed_days": 1,
            "formula_v3_config_sha256": hashlib.sha256(config_bytes).hexdigest(),
            
            "collector_v4": collector,
            "formula_v3_cache": formula_cache,
            "core_baseline_runtime": {k: v for k,v in core.items() if k not in {"loaded_file_signature", "series", "opened_resources"}},
            "core_detections": core_detections,
            "legacy_collector": {k: legacy_collector.get(k) for k in ("available", "status", "last_cycle_status")},
            "baseline_build": baseline_job,
            "process_resources": resources,
        }
        write_event(self.root, "periodic_system_snapshot", "analysis_logger", snapshot, session_id=self.session_id)
        core_signature = json.dumps(core, sort_keys=True, separators=(",", ":"), default=str)
        if core_signature != self._last_core_signature:
            # Full current state is already included in periodic_system_snapshot.
            self._last_core_signature = core_signature
        job_signature = json.dumps(baseline_job, sort_keys=True, separators=(",", ":"), default=str)
        if job_signature != self._last_job_signature:
            # Full current state is already included in periodic_system_snapshot.
            self._last_job_signature = job_signature

    def _run(self) -> None:
        try:
            config = _formula_config(self.root)
            self._source_fingerprint_cache = _source_fingerprints(self.root)
            config_bytes = json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            write_event(self.root, "formula_configuration", "formula_v3", {
                "config": config,
                "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
                "formula_specification": _formula_specification(config),
                "source_fingerprints": self._source_fingerprint_cache,
                "research_protocol": _research_protocol(),
                "future_formula_experiments": {
                    "candidate_history_weeks": [2, 6],
                    "method": "paired past-only walk-forward replay on identical source timestamps and readiness gates",
                    "comparison_metrics": [
                        "MAE", "RMSE", "WAPE", "bias", "50_percent_band_coverage",
                        "outer_band_coverage", "false_positive_rate", "miss_rate",
                        "detection_delay", "READY_coverage",
                    ],
                    "operational_formula_changed": False,
                },
                "active_baseline_is_modified": False,
            }, session_id=self.session_id)
            self._write_seed("process_start")
            while not self._stop.wait(self.interval_seconds):
                now_ms = int(time.time() * 1000)
                try:
                    if len(self._seed_completed) < len(_SERIES_IDS):
                        self._write_seed("retry_initial_seed", only_missing=True)
                    collector = self._collect_deltas(now_ms)
                    self._runtime_snapshot(collector)
                except Exception as exc:
                    write_event(self.root, "analysis_snapshot_error", "analysis_logger", {
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:1000],
                    }, severity="WARNING", session_id=self.session_id)
        except Exception as exc:
            write_event(self.root, "analysis_monitor_failed", "analysis_logger", {
                "error_type": type(exc).__name__,
                "error": str(exc)[:1000],
            }, severity="ERROR", session_id=self.session_id)


def start_analysis_monitor(project_root: Path | str, *, interval_seconds: int = 300, history_days: int = 84) -> AnalysisMonitor:
    monitor = AnalysisMonitor(project_root, interval_seconds=interval_seconds, history_days=history_days)
    monitor.start()
    return monitor


def log_formula_v3_results(project_root: Path | str, results: dict[str, Any], *, elapsed_seconds: float) -> None:
    """Record recomputations and health failures with walk-forward quality metrics."""
    for sid, item in (results or {}).items():
        if not isinstance(item, dict):
            continue
        formula = item.get("formula_v3") if isinstance(item.get("formula_v3"), dict) else {}
        diagnostics = formula.get("diagnostics") if isinstance(formula.get("diagnostics"), dict) else {}
        points = item.get("points") if isinstance(item.get("points"), list) else []
        status = str(item.get("status") or "unknown")
        cache_hit = diagnostics.get("cache_hit") is True or diagnostics.get("cache_preflight_hit") is True
        if cache_hit or "error" in status.casefold() or status in {"shadow_ready", "shadow_partial_ready"}:
            throttle_key = (str(sid), status, str(diagnostics.get("formula_config_sha256") or ""))
            now_mono = time.monotonic()
            with _FORMULA_LOG_LOCK:
                last_logged = _FORMULA_LOG_LAST.get(throttle_key, 0.0)
                if now_mono - last_logged < 1800.0:
                    continue
                _FORMULA_LOG_LAST[throttle_key] = now_mono

        statuses: dict[str, int] = {}
        ready_rows: list[dict[str, float]] = []
        impulse_up = impulse_down = impulse_total = 0
        for point in points:
            if not isinstance(point, dict):
                continue
            point_status = str(point.get("status") or "unknown")
            statuses[point_status] = statuses.get(point_status, 0) + 1
            if point.get("spike_detected") is True:
                impulse_total += 1
                if str(point.get("spike_direction") or "").upper() == "UP":
                    impulse_up += 1
                elif str(point.get("spike_direction") or "").upper() == "DOWN":
                    impulse_down += 1
            if point_status != "READY":
                continue
            try:
                actual_log = float(point.get("value_log1p"))
                actual = math.expm1(actual_log)
                expected = float(point.get("expected"))
                lower50, upper50 = float(point.get("lower_50")), float(point.get("upper_50"))
                lower80, upper80 = float(point.get("lower_80")), float(point.get("upper_80"))
                z = float(point.get("z"))
                sigma = float(point.get("sigma"))
                expected_log = float(point.get("expected_log1p"))
                m80 = float(point.get("m80"))
                benchmark = point.get("benchmark_last_week")
                benchmark = float(benchmark) if benchmark is not None else float("nan")
                values = (actual, expected, lower50, upper50, lower80, upper80, z, sigma, expected_log, m80)
                if not all(math.isfinite(value) for value in values):
                    continue
                ready_rows.append({
                    "actual": actual, "expected": expected,
                    "lower50": lower50, "upper50": upper50,
                    "lower80": lower80, "upper80": upper80,
                    "z": z, "sigma": sigma, "actual_log": actual_log,
                    "expected_log": expected_log, "m80": m80,
                    "benchmark_last_week": benchmark if math.isfinite(benchmark) else None,
                })
            except (TypeError, ValueError, OverflowError):
                continue

        errors = [row["expected"] - row["actual"] for row in ready_rows]
        abs_errors = [abs(value) for value in errors]
        actual_total = sum(abs(row["actual"]) for row in ready_rows)
        benchmark_rows = [row for row in ready_rows if row["benchmark_last_week"] is not None]
        benchmark_errors = [row["benchmark_last_week"] - row["actual"] for row in benchmark_rows]
        benchmark_abs_errors = [abs(value) for value in benchmark_errors]
        benchmark_actual_total = sum(abs(row["actual"]) for row in benchmark_rows)
        paired_formula_abs_errors = [abs(row["expected"] - row["actual"]) for row in benchmark_rows]
        benchmark_wape = (sum(benchmark_abs_errors) / benchmark_actual_total * 100.0) if benchmark_actual_total > 0 else None
        paired_formula_wape = (sum(paired_formula_abs_errors) / benchmark_actual_total * 100.0) if benchmark_actual_total > 0 else None
        abs_z = sorted(abs(row["z"]) for row in ready_rows)
        z_sorted = sorted(row["z"] for row in ready_rows)

        def _p95(values: list[float]) -> float | None:
            if not values:
                return None
            position = 0.95 * (len(values) - 1)
            lo, hi = math.floor(position), math.ceil(position)
            return values[lo] + (values[hi] - values[lo]) * (position - lo)

        z_recompute_mismatches = 0
        outer_parity_mismatches = 0
        inside50 = inside80 = above80 = below80 = 0
        for row in ready_rows:
            recomputed_z = (row["actual_log"] - row["expected_log"]) / row["sigma"] if row["sigma"] > 0 else float("nan")
            if not math.isfinite(recomputed_z) or abs(recomputed_z - row["z"]) > 1e-7:
                z_recompute_mismatches += 1
            raw_outside = row["actual"] < row["lower80"] or row["actual"] > row["upper80"]
            z_outside = abs(row["z"]) > row["m80"]
            if raw_outside != z_outside:
                outer_parity_mismatches += 1
            inside50 += int(row["lower50"] <= row["actual"] <= row["upper50"])
            inside80 += int(not raw_outside)
            above80 += int(row["actual"] > row["upper80"])
            below80 += int(row["actual"] < row["lower80"])

        count = len(ready_rows)
        latest_point = points[-1] if points and isinstance(points[-1], dict) else None
        # Save one detailed point-level trace at most every five minutes per
        # series; still emit exceptional transitions immediately.
        trace_key = (str(sid), "research_trace", "")
        now_mono = time.monotonic()
        with _FORMULA_LOG_LOCK:
            previous_trace = _FORMULA_LOG_LAST.get(trace_key, 0.0)
            record_trace = now_mono - previous_trace >= 300.0
            if record_trace:
                _FORMULA_LOG_LAST[trace_key] = now_mono
        research_trace, research_digest = _research_point_trace(points[-3:]) if record_trace else (None, None)
        result_errors = [row["expected"] - row["actual"] for row in ready_rows]
        interval_width50 = [row["upper50"] - row["lower50"] for row in ready_rows]
        interval_width80 = [row["upper80"] - row["lower80"] for row in ready_rows]
        payload = {
            "research_trace": research_trace,
            "research_trace_digest": research_digest,
            "research_diagnostics": {
                "errors_actual_units": _summary(result_errors),
                "absolute_errors_actual_units": _summary(abs_errors),
                "absolute_z": _summary(abs_z),
                "signed_z": _summary(z_sorted),
                "sigma_log1p": _summary([row["sigma"] for row in ready_rows]),
                "inner_interval_width_actual_units": _summary(interval_width50),
                "outer_interval_width_actual_units": _summary(interval_width80),
                "nominal_coverage_calibration_error_50_percentage_points": (100 * inside50 / count - 50) if count else None,
                "nominal_coverage_calibration_error_outer_percentage_points": (100 * inside80 / count - 80) if count else None,
                "protocol": "independent observational window, not a heldout model-comparison result",
            },
            "series_id": sid,
            "result_status": status,
            "reason": item.get("reason"),
            "source": item.get("source"),
            "requested_points": diagnostics.get("requested_points"),
            "matched_points": diagnostics.get("matched_points"),
            "ready_points": diagnostics.get("ready_points"),
            "ready_coverage_ratio": diagnostics.get("ready_coverage_ratio"),
            "cache_hit": cache_hit,
            "model_revision": diagnostics.get("cache_model_revision"),
            "algorithm_revision": diagnostics.get("algorithm_revision"),
            "formula_config_sha256": diagnostics.get("formula_config_sha256"),
            "history_context_days": diagnostics.get("history_context_days"),
            "historical_context_rows": diagnostics.get("historical_context_rows"),
            "collector_v4_source_audit": _compact_source_audit(diagnostics.get("collector_v4_source_audit")),
            "model_diagnostics": _compact_formula_diagnostics(diagnostics),
            "requested_point_status_counts": statuses,
            "walk_forward_metrics": {
                "ready_samples": count,
                "mae_actual_units": sum(abs_errors) / count if count else None,
                "rmse_actual_units": math.sqrt(sum(value * value for value in errors) / count) if count else None,
                "wape_percent": (sum(abs_errors) / actual_total * 100.0) if actual_total > 0 else None,
                "bias_expected_minus_actual_percent": (sum(errors) / actual_total * 100.0) if actual_total > 0 else None,
                "last_week_benchmark_samples": len(benchmark_rows),
                "last_week_benchmark_mae_actual_units": sum(benchmark_abs_errors) / len(benchmark_rows) if benchmark_rows else None,
                "last_week_benchmark_rmse_actual_units": math.sqrt(sum(value * value for value in benchmark_errors) / len(benchmark_rows)) if benchmark_rows else None,
                "last_week_benchmark_wape_percent": benchmark_wape,
                "formula_wape_on_benchmark_paired_samples_percent": paired_formula_wape,
                "wape_change_vs_last_week_percent": ((paired_formula_wape - benchmark_wape) / benchmark_wape * 100.0)
                if benchmark_wape is not None and benchmark_wape > 0 and paired_formula_wape is not None else None,
                "inside_50_band_percent": (inside50 / count * 100.0) if count else None,
                "inside_outer_band_percent": (inside80 / count * 100.0) if count else None,
                "outside_outer_band_above": above80,
                "outside_outer_band_below": below80,
                "median_z": statistics.median(z_sorted) if z_sorted else None,
                "p95_absolute_z": _p95(abs_z),
                "z_recompute_mismatches": z_recompute_mismatches,
                "raw_to_z_outer_band_parity_mismatches": outer_parity_mismatches,
                "short_term_impulses": impulse_total,
                "short_term_impulses_up": impulse_up,
                "short_term_impulses_down": impulse_down,
            },
            "latest_point": latest_point,
            "evaluation_elapsed_seconds": round(float(elapsed_seconds), 4),
        }
        write_event(
            project_root,
            "formula_v3_evaluation",
            "formula_v3",
            payload,
            severity="WARNING" if status not in {"shadow_ready", "shadow_partial_ready"} else "INFO",
        )

