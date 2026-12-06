"""Causal Formula V4 replay for the Shad/Rubika live dashboard.

This module reads V4 raw Hot/Cold stores only. It never writes to the Collector
Bus, Core, active Baseline, or source history. Every target is evaluated before
its own value is allowed into seasonal, reference, or calibration state.
"""
from __future__ import annotations

import json
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
import statistics
import time
import threading
import numpy as np
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

from .baseline_v4_common import decimal_offset_number, median_per_key
from history_collector.storage import write_json_atomic
from .baseline_v4_experimental import CausalReferenceVariants, annotate_experimental_layers
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "collector_v4" / "registry.json"
ARTIFACT_ROOT = ROOT / "data" / "baseline_v4"
CACHE_MAX_POINTS = 2000
REPLAY_ENGINE_VERSION = "2026-12-04-v14-ready-artifact-holdout-window"
DAY_MS = 86_400_000
GRID_MS = 120_000
SEASONAL_DAYS = 42
CALIBRATION_DAYS = 28
MIN_CAUSAL_SEASONAL_LEVEL_DAYS = 28
REFERENCE_OLDER_MS = 2 * 60 * 60 * 1000
REFERENCE_WINDOW_MS = 26 * 60 * 60 * 1000
REFERENCE_HALF_LIFE_MS = 12 * 60 * 60 * 1000
MIN_SLOT_SAMPLES = 8
MIN_DAY_SLOT_COVERAGE = 360
MIN_REFERENCE_SAMPLES = 8
CALIBRATION_PATHS = ("near", "middle", "reference", "reference8", "reference_ewma")
SEED_RESIDUAL_SAMPLES = 30
CALIBRATION_REFRESH_SAMPLES = 30
MODEL_REPLAY_REFRESH_COOLDOWN_SECONDS = 300.0
MAX_CONCURRENT_MODEL_REPLAYS = 2
MAX_QUEUED_MODEL_REPLAYS = 16
INVALID_QUALITY = {
    # Legacy phase/order/duplicate labels do not invalidate a canonical raw
    # observation. V4 sorts by source timestamp and retains the original clock.
    "invalid", "conflict", "stale", "future_timestamp", "collector_error", "interpolated",
}
try:
    TZ = ZoneInfo("Asia/Tehran")
except ZoneInfoNotFoundError:
    # The supported Windows portable-Python runtime may not ship an IANA
    # timezone database. Iran has used UTC+03:30 without DST since 2023,
    # which covers the V4 100-day source window.
    TZ = timezone(timedelta(hours=3, minutes=30))
_MODEL_LOCKS: dict[str, threading.Lock] = {}
_MODEL_LOCKS_GUARD = threading.Lock()
_MODEL_REPLAY_JOBS: dict[str, dict] = {}
_MODEL_REPLAY_JOBS_GUARD = threading.Lock()
# A dashboard refresh may request many graphs at once. Keep CPU-heavy causal
# replays inside one process-wide worker pool rather than spawning one Thread
# per graph; cap the outstanding queue so a large registry cannot accumulate
# an unbounded number of retained graph jobs.
_MODEL_REPLAY_EXECUTOR = ThreadPoolExecutor(
    max_workers=MAX_CONCURRENT_MODEL_REPLAYS,
    thread_name_prefix="formula-v4-replay",
)


class FormulaV4LiveError(RuntimeError):
    pass


def _registry():
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    return {str(row["series_id"]): row for row in data.get("graphs", []) if row.get("series_id")}


def _artifact_for(graph: dict):
    root = ARTIFACT_ROOT / graph["graph_id"]
    active_path = root / "active.json"
    candidate_path = root / "candidate.json"
    latest_path = root / "latest.json"
    versions_root = root / "versions"

    def read_artifact(artifact_id: str):
        if not artifact_id or Path(artifact_id).name != artifact_id:
            return None, None
        artifact_path = versions_root / artifact_id / "artifact.json"
        if not artifact_path.is_file():
            return None, None
        try:
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        if artifact.get("graph_id") != graph.get("graph_id") or artifact.get("series_id") != graph.get("series_id"):
            raise FormulaV4LiveError("The saved V4 artifact does not match the selected graph.")
        return artifact_id, artifact

    def read_pointer(path: Path):
        if not path.is_file():
            return None, None
        try:
            pointer = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        return read_artifact(str(pointer.get("artifact_id") or ""))

    # A candidate is replayed off-request while the previous active cache remains visible.
    active_id, active_artifact = read_pointer(active_path)
    candidate_id, candidate_artifact = read_pointer(candidate_path)
    if (
        candidate_artifact is not None
        and candidate_id != active_id
        and (candidate_artifact.get("quality") or {}).get("status") == "READY_FOR_REPLAY_CALIBRATION"
    ):
        return candidate_id, candidate_artifact
    if active_artifact is not None and (active_artifact.get("quality") or {}).get("status") == "READY_FOR_REPLAY_CALIBRATION":
        return active_id, active_artifact

    # A stale or non-READY active pointer must not block a newer/older usable
    # READY version. Treat pointers as hints and resolve the best valid artifact.
    latest_id, latest_artifact = read_pointer(latest_path)
    if latest_artifact is not None and (latest_artifact.get("quality") or {}).get("status") == "READY_FOR_REPLAY_CALIBRATION":
        return latest_id, latest_artifact

    # Migration fallback for installations created before active.json existed:
    # find the newest READY version, rather than letting a degraded latest run
    # disable the previously usable profile.
    if versions_root.is_dir():
        for candidate in sorted(versions_root.iterdir(), reverse=True):
            if not candidate.is_dir():
                continue
            artifact_id, artifact = read_artifact(candidate.name)
            if artifact is not None and (artifact.get("quality") or {}).get("status") == "READY_FOR_REPLAY_CALIBRATION":
                return artifact_id, artifact
    # Keep a degraded latest artifact visible in diagnostics when no READY
    # version exists; the replay readiness gate will refuse its profile.
    return latest_id, latest_artifact


def _active_artifact_for(graph: dict):
    """Read only the currently published READY artifact."""
    root = ARTIFACT_ROOT / graph["graph_id"]
    pointer_path = root / "active.json"
    if not pointer_path.is_file():
        return None, None
    try:
        pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
        artifact_id = str(pointer.get("artifact_id") or "")
        if not artifact_id or Path(artifact_id).name != artifact_id:
            return None, None
        artifact_path = root / "versions" / artifact_id / "artifact.json"
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None, None
    if (
        artifact.get("graph_id") != graph.get("graph_id")
        or artifact.get("series_id") != graph.get("series_id")
        or (artifact.get("quality") or {}).get("status") != "READY_FOR_REPLAY_CALIBRATION"
    ):
        return None, None
    return artifact_id, artifact


def _db_paths(graph_id: str):
    base = ROOT / "data" / "graphs" / graph_id
    # Read Hot first: move_expired commits Cold before deleting Hot. The
    # per-graph lock below keeps this read consistent with all writers.
    return [
        base / "hot" / f"{graph_id}_hot.sqlite",
        base / "cold" / f"{graph_id}_cold.sqlite",
    ]


def _db_signature(paths):
    """Fingerprint model inputs, not operational SQLite ledger activity."""
    signature = []
    for path in paths:
        if not path.is_file():
            signature.append((str(path), "missing"))
            continue
        try:
            with sqlite3.connect(
                f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0
            ) as conn:
                revision_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_data_revision'"
                ).fetchone()
                if revision_table:
                    row = conn.execute(
                        "SELECT revision FROM raw_data_revision WHERE id=1"
                    ).fetchone()
                    if row is not None:
                        signature.append((str(path), "raw_revision", int(row[0])))
                        continue
        except sqlite3.Error:
            # Preserve safe invalidation behavior if the revision marker cannot
            # be read or the database predates its additive schema migration.
            pass
        for candidate in (path, Path(str(path) + "-wal")):
            try:
                stat = candidate.stat()
                signature.append((str(candidate), stat.st_size, stat.st_mtime_ns))
            except OSError:
                signature.append((str(candidate), None, None))
    return signature


def _audit_timestamps(raw, *, conflict_count=0, conflict_timestamps=()):
    """Describe source clock/grid quality without rewriting or excluding raw points."""
    timestamps = np.asarray([int(row[0]) for row in raw], dtype=np.int64)
    if timestamps.size == 0:
        return {
            "sample_count": 0, "storage_point_count": 0, "model_usable_point_count": 0,
            "expected_grid_points": 0, "stored_on_grid_points": 0, "model_usable_on_grid_points": 0,
            "missing_grid_points": 0, "missing_model_grid_points": 0,
            "storage_grid_coverage_ratio": 0.0, "model_usable_coverage_ratio": 0.0,
            "missing_grid_ranges": [], "missing_model_grid_ranges": [],
            "median_interval_seconds": None,
            "expected_phase_ms": None, "phase_conformity_ratio": 0.0,
            "off_phase_count": 0, "gap_count": 0, "conflict_count": int(conflict_count),
            "source_lag_p50_seconds": None, "source_lag_p95_seconds": None,
            "quality_status_counts": {},
        }
    intervals = np.diff(timestamps)
    positive_intervals = intervals[intervals > 0]
    cadence_ms = float(np.median(positive_intervals)) if positive_intervals.size else None
    phase_ms = None
    phase_ratio = 1.0
    off_phase = 0
    gap_count = 0
    if cadence_ms is not None and cadence_ms > 0:
        cadence_bucket_ms = max(1, int(round(cadence_ms)))
        remainders, counts = np.unique(timestamps % cadence_bucket_ms, return_counts=True)
        phase_ms = int(remainders[int(np.argmax(counts))])
        if abs(cadence_ms - GRID_MS) <= 1000:
            phase_reference = 60_000
            phase_distance = min(
                (phase_ms - phase_reference) % GRID_MS,
                (phase_reference - phase_ms) % GRID_MS,
            )
        else:
            phase_reference = phase_ms
            phase_distance = 0
        phase_tolerance = max(1000.0, min(5000.0, cadence_ms * 0.05))
        distances = np.minimum(
            (timestamps % cadence_bucket_ms - phase_reference) % cadence_bucket_ms,
            (phase_reference - timestamps % cadence_bucket_ms) % cadence_bucket_ms,
        )
        off_phase = int(np.count_nonzero(distances > phase_tolerance))
        phase_ratio = float(1.0 - off_phase / timestamps.size)
        gap_count = int(np.count_nonzero(positive_intervals > 3.0 * cadence_ms))
    else:
        phase_reference = None
        phase_distance = None
    lag_values = []
    quality_counts = defaultdict(int)
    for row in raw:
        quality_counts[str(row[4] or "unknown").casefold()] += 1
        try:
            lag = float(row[3])
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(lag):
            lag_values.append(lag)
    # Independently measure storage presence and model-usable coverage on
    # the contractual 120s/:01 source grid. This is an audit only: no points
    # are synthesized, snapped, or interpolated.
    conflicted = {int(ts) for ts in conflict_timestamps}
    stored_timestamps = sorted(
        {int(row[0]) for row in raw if str(row[4] or "unknown").casefold() != "future_timestamp"}
        | conflicted
    )
    usable_timestamps = sorted(
        int(row[0]) for row in raw
        if str(row[4] or "unknown").casefold() not in INVALID_QUALITY
        and int(row[0]) not in conflicted
    )
    expected_grid = range(0)
    stored_grid = set()
    usable_grid = set()
    missing_grid = []
    missing_model_grid = []
    if stored_timestamps:
        expected_first = stored_timestamps[0] + ((60_000 - stored_timestamps[0]) % GRID_MS)
        expected_last = stored_timestamps[-1]
        if expected_first <= expected_last:
            expected_grid = range(expected_first, expected_last + 1, GRID_MS)
            stored_grid = {ts for ts in stored_timestamps if ts % GRID_MS == 60_000}
            usable_grid = {ts for ts in usable_timestamps if ts % GRID_MS == 60_000}
            missing_grid = [int(ts) for ts in expected_grid if int(ts) not in stored_grid]
            missing_model_grid = [int(ts) for ts in expected_grid if int(ts) not in usable_grid]
    def _compress_ranges(values):
        ranges = []
        if values:
            range_start = previous = values[0]
            for ts in values[1:]:
                if ts == previous + GRID_MS:
                    previous = ts
                else:
                    ranges.append([range_start, previous])
                    range_start = previous = ts
            ranges.append([range_start, previous])
        return ranges[:500]
    missing_ranges = _compress_ranges(missing_grid)
    missing_model_ranges = _compress_ranges(missing_model_grid)
    model_usable_count = len(usable_timestamps)
    expected_grid_count = len(expected_grid)
    return {
        "sample_count": int(timestamps.size),
        "storage_point_count": int(len(stored_timestamps)),
        "model_usable_point_count": int(model_usable_count),
        "expected_grid_points": int(expected_grid_count),
        "stored_on_grid_points": int(len(stored_grid)),
        "model_usable_on_grid_points": int(len(usable_grid)),
        "missing_grid_points": int(len(missing_grid)),
        "missing_model_grid_points": int(len(missing_model_grid)),
        "storage_grid_coverage_ratio": min(1.0, float(len(stored_grid) / expected_grid_count)) if expected_grid_count else 0.0,
        "model_usable_coverage_ratio": min(1.0, float(len(usable_grid) / expected_grid_count)) if expected_grid_count else 0.0,
        "missing_grid_ranges": missing_ranges,
        "missing_model_grid_ranges": missing_model_ranges,
        "median_interval_seconds": cadence_ms / 1000.0 if cadence_ms is not None else None,
        "expected_phase_ms": phase_reference,
        "observed_phase_ms": phase_ms,
        "phase_distance_from_expected_ms": phase_distance,
        "phase_conformity_ratio": phase_ratio,
        "off_phase_count": off_phase,
        "gap_count": gap_count,
        "conflict_count": int(conflict_count),
        "source_lag_p50_seconds": float(np.quantile(lag_values, 0.50)) if lag_values else None,
        "source_lag_p95_seconds": float(np.quantile(lag_values, 0.95)) if lag_values else None,
        "quality_status_counts": dict(quality_counts),
    }


def _read_raw_unlocked(graph: dict):
    paths = _db_paths(graph["graph_id"])
    latest_values = []
    latest_stored_values = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=20) as conn:
                row = conn.execute(
                    "SELECT MAX(timestamp_ms),MAX(CASE WHEN grid_status!='future_timestamp' THEN timestamp_ms END) FROM raw_points"
                ).fetchone()
                if row and row[0] is not None:
                    latest_stored_values.append(int(row[0]))
                if row and row[1] is not None:
                    latest_values.append(int(row[1]))
        except sqlite3.Error as exc:
            raise FormulaV4LiveError(f"Cannot inspect {path.name}: {exc}") from exc
    if not latest_values:
        return [], {"raw_count": 0, "valid_count": 0, "latest_timestamp_ms": max(latest_stored_values) if latest_stored_values else None}, _db_signature(paths)
    latest_ts = max(latest_values)
    latest_stored_ts = max(latest_stored_values) if latest_stored_values else latest_ts
    # A complete READY artifact already contains the frozen 42-day seasonal
    # profile and the state seeds at its training cutoff. In that case the
    # live replay only needs the independent holdout plus enough pre-cutoff
    # history to seed the 26h Reference and 9h experimental Reference variants.
    # Keep the original full causal replay as a safe fallback for degraded or
    # incomplete artifacts (including any artifact with missing seasonal slots).
    cutoff = latest_ts - (SEASONAL_DAYS + CALIBRATION_DAYS + 2) * DAY_MS
    replay_window_mode = "full_causal_history"
    try:
        _selected_artifact_id, selected_artifact = _artifact_for(graph)
        selected_source = (selected_artifact or {}).get("source") or {}
        selected_seasonal = (selected_artifact or {}).get("seasonal") or {}
        selected_slots = selected_seasonal.get("slots")
        selected_coverage = float(selected_seasonal.get("slot_coverage") or 0.0)
        selected_cutoff = int(selected_source.get(
            "artifact_cutoff_timestamp_ms", selected_source.get("last_timestamp_ms")
        ))
        if (
            selected_artifact is not None
            and (selected_artifact.get("quality") or {}).get("status") == "READY_FOR_REPLAY_CALIBRATION"
            and isinstance(selected_slots, dict)
            and len(selected_slots) >= 720
            and math.isfinite(selected_coverage)
            and selected_coverage >= 0.999
        ):
            # 27h covers the full 26h reference lookback plus one hour of
            # boundary tolerance for irregular source timestamps.
            cutoff = max(cutoff, selected_cutoff - 27 * 60 * 60 * 1000)
            replay_window_mode = "ready_artifact_holdout"
    except (FormulaV4LiveError, TypeError, ValueError, OverflowError):
        # Artifact resolution must not prevent independent raw telemetry reads.
        pass
    rows = {}
    conflicts = set()
    for path in paths:
        if not path.is_file():
            continue
        try:
            with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=20) as conn:
                try:
                    conflicts.update(int(row[0]) for row in conn.execute(
                        "SELECT DISTINCT timestamp_ms FROM conflicts WHERE timestamp_ms >= ?", (cutoff,)
                    ))
                except sqlite3.OperationalError as exc:
                    if "no such table: conflicts" not in str(exc).casefold():
                        raise FormulaV4LiveError(
                            f"Cannot inspect conflict records in {path.name}: {exc}"
                        ) from exc
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(raw_points)")}
                if not columns:
                    raise FormulaV4LiveError(f"raw_points table is missing from {path.name}.")
                # Databases created before raw exact-value storage have no
                # value_raw column. Continue rendering their REAL values while
                # the collector performs its additive schema migration.
                raw_value_expression = "value_raw" if "value_raw" in columns else "NULL"
                query = (
                    "SELECT timestamp_ms,value," + raw_value_expression +
                    ",collected_at_utc,source_lag_seconds,grid_status "
                    "FROM raw_points WHERE timestamp_ms >= ? ORDER BY timestamp_ms"
                )
                for ts, value, value_raw, collected, lag, quality in conn.execute(query, (cutoff,)):
                    ts = int(ts)
                    try:
                        value = float(value)
                    except (TypeError, ValueError, OverflowError):
                        conflicts.add(ts)
                        continue
                    if not math.isfinite(value):
                        conflicts.add(ts)
                        continue
                    raw_exact = str(value_raw if value_raw is not None else value)
                    record = (value, collected, lag, str(quality or "unknown"), raw_exact)
                    previous = rows.get(ts)
                    try:
                        values_match = previous is None or Decimal(previous[4]) == Decimal(raw_exact)
                    except (InvalidOperation, TypeError, ValueError):
                        values_match = previous is None or previous[0] == value
                    if not values_match:
                        conflicts.add(ts)
                    else:
                        rows.setdefault(ts, record)
        except sqlite3.Error as exc:
            raise FormulaV4LiveError(f"Cannot read {path.name}: {exc}") from exc
    for ts in conflicts:
        rows.pop(ts, None)
    raw = [(ts, *rows[ts]) for ts in sorted(rows)]
    timestamp_audit = _audit_timestamps(
        raw, conflict_count=len(conflicts), conflict_timestamps=conflicts
    )
    return raw, {
        "timestamp_audit": timestamp_audit,
        "raw_count": len(rows) + len(conflicts),
        "valid_count": len(raw),
        "conflict_count": len(conflicts),
        "latest_timestamp_ms": latest_stored_ts,
        "latest_valid_timestamp_ms": latest_ts,
        "read_from_timestamp_ms": cutoff,
        "replay_window_mode": replay_window_mode,
        "replay_window_days": round((latest_ts - cutoff) / DAY_MS, 3),
        "hot_cold_signature": _db_signature(paths),
    }, _db_signature(paths)


def _read_raw(graph: dict):
    """Read one stable Hot/Cold snapshot while multi-store writes are excluded."""
    # SQLite transactions protect each database separately, but a reader could
    # otherwise observe the two stores on opposite sides of a Hot-to-Cold move.
    # The short data-snapshot lock also covers the Collector's cross-store
    # reclassification writes; it is released before CPU-heavy replay.
    from collector_v4.storage import GraphStore

    store = GraphStore(graph, initialize=False)
    with store.data_snapshot_lock(wait_seconds=30):
        return _read_raw_unlocked(graph)


def _slot(timestamp_ms: int) -> int:
    local = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).astimezone(TZ)
    return local.hour * 30 + local.minute // 2


def _weighted_median(values):
    if not values:
        return None
    pairs = [
        (float(value), float(weight))
        for value, weight in values
        if weight > 0 and math.isfinite(float(value)) and math.isfinite(float(weight))
    ]
    if not pairs:
        return None
    data = np.asarray([row[0] for row in pairs], dtype=float)
    weights = np.asarray([row[1] for row in pairs], dtype=float)
    order = np.argsort(data)
    ordered_weights = weights[order]
    cumulative = np.cumsum(ordered_weights)
    index = int(np.searchsorted(cumulative, cumulative[-1] / 2.0, side="left"))
    return float(data[order[min(index, len(order) - 1)]])


class _WeightedMedianNode:
    __slots__ = ("key", "weight", "priority", "left", "right", "subtree_weight", "subtree_count")

    def __init__(self, value: float, timestamp_ms: int, weight: float):
        self.key = (float(value), int(timestamp_ms))
        self.weight = float(weight)
        # Python hashes are process-randomized; the tree is rebuilt per replay,
        # so a well-mixed hash still yields an expected balanced treap.
        self.priority = hash(self.key) & 0xFFFFFFFFFFFFFFFF
        self.left = None
        self.right = None
        self.subtree_weight = self.weight
        self.subtree_count = 1


def _weighted_node_update(node):
    if node is not None:
        node.subtree_weight = (
            node.weight
            + (node.left.subtree_weight if node.left is not None else 0.0)
            + (node.right.subtree_weight if node.right is not None else 0.0)
        )
        node.subtree_count = (
            1
            + (node.left.subtree_count if node.left is not None else 0)
            + (node.right.subtree_count if node.right is not None else 0)
        )
    return node


def _weighted_rotate_right(node):
    pivot = node.left
    node.left = pivot.right
    pivot.right = _weighted_node_update(node)
    return _weighted_node_update(pivot)


def _weighted_rotate_left(node):
    pivot = node.right
    node.right = pivot.left
    pivot.left = _weighted_node_update(node)
    return _weighted_node_update(pivot)


def _weighted_treap_insert(root, value, timestamp_ms, weight):
    if root is None:
        return _WeightedMedianNode(value, timestamp_ms, weight)
    key = (float(value), int(timestamp_ms))
    if key < root.key:
        root.left = _weighted_treap_insert(root.left, value, timestamp_ms, weight)
        if root.left.priority < root.priority:
            root = _weighted_rotate_right(root)
    elif key > root.key:
        root.right = _weighted_treap_insert(root.right, value, timestamp_ms, weight)
        if root.right.priority < root.priority:
            root = _weighted_rotate_left(root)
    else:
        root.weight = float(weight)
    return _weighted_node_update(root)


def _weighted_treap_merge(left, right):
    if left is None:
        return right
    if right is None:
        return left
    if left.priority < right.priority:
        left.right = _weighted_treap_merge(left.right, right)
        return _weighted_node_update(left)
    right.left = _weighted_treap_merge(left, right.left)
    return _weighted_node_update(right)


def _weighted_treap_delete(root, key):
    if root is None:
        return None
    if key < root.key:
        root.left = _weighted_treap_delete(root.left, key)
    elif key > root.key:
        root.right = _weighted_treap_delete(root.right, key)
    else:
        return _weighted_treap_merge(root.left, root.right)
    return _weighted_node_update(root)


def _weighted_treap_median(root):
    if root is None:
        return None
    threshold = root.subtree_weight / 2.0
    node = root
    while node is not None:
        left_weight = node.left.subtree_weight if node.left is not None else 0.0
        if threshold <= left_weight:
            node = node.left
        elif threshold <= left_weight + node.weight:
            return node.key[0]
        else:
            threshold -= left_weight + node.weight
            node = node.right
    return None


class _SlidingReferenceMedian:
    """Exact weighted median over the causal 2h..26h reference window.

    At a fixed target time, the existing exponential weight
    exp(-(age - older_lag) / half_life) differs from exp(source_timestamp /
    half_life) only by a common positive scale. The weighted median is invariant
    to that scale, so entries can keep a static weight as they enter/leave the
    sliding window instead of re-sorting the full history for every target.
    """

    def __init__(self, *, weight_epoch_ms: int, window_ms: int, older_ms: int,
                 half_life_ms: int, min_samples: int = MIN_REFERENCE_SAMPLES):
        self.weight_epoch_ms = int(weight_epoch_ms)
        self.window_ms = max(1, int(window_ms))
        self.older_ms = max(0, int(older_ms))
        self.half_life_ms = max(1, int(half_life_ms))
        self.min_samples = max(1, int(min_samples))
        self.history = deque()
        self.pending = deque()
        self.active_root = None
        self.active_count = 0

    def clear(self) -> None:
        self.history.clear()
        self.pending.clear()
        self.active_root = None
        self.active_count = 0

    def _weight(self, timestamp_ms: int) -> float:
        exponent = (int(timestamp_ms) - self.weight_epoch_ms) / self.half_life_ms
        # _read_raw limits replay to 44 days; keep this helper numerically safe
        # when independently exercised with a wider timestamp range.
        return math.exp(max(-700.0, min(700.0, exponent)))

    def add(self, timestamp_ms: int, value: float, *, already_mature: bool = False) -> None:
        timestamp_ms = int(timestamp_ms)
        value = float(value)
        weight = self._weight(timestamp_ms)
        item = (timestamp_ms, value, weight)
        self.history.append(item)
        if already_mature:
            self.active_root = _weighted_treap_insert(self.active_root, value, timestamp_ms, weight)
            self.active_count += 1
        else:
            self.pending.append(item)

    def _remove_active(self, item: tuple[int, float, float]) -> None:
        timestamp_ms, value, _weight = item
        key = (value, timestamp_ms)
        before = self.active_root.subtree_count if self.active_root is not None else 0
        self.active_root = _weighted_treap_delete(self.active_root, key)
        after = self.active_root.subtree_count if self.active_root is not None else 0
        self.active_count -= max(0, before - after)

    def median_at(self, timestamp_ms: int) -> float | None:
        timestamp_ms = int(timestamp_ms)
        oldest_allowed = timestamp_ms - self.window_ms
        while self.history and self.history[0][0] < oldest_allowed:
            self._remove_active(self.history.popleft())
        # A long source outage can move pending samples beyond the whole
        # reference window before the next observation arrives. Drop those
        # before maturity processing so expired values never re-enter active.
        while self.pending and self.pending[0][0] < oldest_allowed:
            self.pending.popleft()
        maturity_cutoff = timestamp_ms - self.older_ms
        while self.pending and self.pending[0][0] <= maturity_cutoff:
            timestamp, value, weight = self.pending.popleft()
            self.active_root = _weighted_treap_insert(self.active_root, value, timestamp, weight)
            self.active_count += 1
        if self.active_count < self.min_samples:
            return None
        return _weighted_treap_median(self.active_root)


def _median(values):
    return float(statistics.median(values)) if values else None


MIN_CALIBRATION_SAMPLES = 30
MIN_CALIBRATION_ESS = 30.0
MIN_CALIBRATION_COVERAGE = 0.80
CALIBRATION_BAND_QUANTILES = {
    "inner": (0.25, 0.75),
    "warning": (0.05, 0.95),
    "critical": (0.01, 0.99),
}
# Quantile tails need meaningful independent support. These minimum ESS gates
# prevent the 1st/99th percentile from being presented as calibrated limits
# when it is effectively based on only one or two independent observations.
CALIBRATION_BAND_MIN_ESS = {
    "inner": 30.0,
    "warning": 100.0,
    "critical": 1000.0,
}


def _calibration_stats(errors):
    """Robust causal error statistics plus cadence-neutral two-minute support.

    Raw errors determine bias, MAD and empirical quantiles. ESS is calculated
    on one median error per two-minute clock bucket. Structured NumPy ingestion
    and vectorized bucket sorting avoid rebuilding Python dictionaries over
    the entire 28-day history at every hourly calibration refresh.
    """
    error_count = len(errors)
    if error_count <= 0:
        structured = np.empty(0, dtype=[("timestamp_ms", np.int64), ("value", np.float64)])
    else:
        structured = np.fromiter(
            ((int(ts), float(value)) for ts, value in errors),
            dtype=[("timestamp_ms", np.int64), ("value", np.float64)],
            count=error_count,
        )
    finite = np.isfinite(structured["value"])
    timestamps_raw = structured["timestamp_ms"][finite]
    values_raw = structured["value"][finite]
    if values_raw.size == 0:
        return {
            "bias": None, "sigma": None, "count": 0, "raw_count": 0, "bucket_count": 0, "ess": 0.0, "ess_lags_used": 0,
            "span_ms": 0, "coverage": 0.0,
            "error_q01": None, "error_q05": None, "error_q25": None,
            "error_q75": None, "error_q95": None, "error_q99": None,
        }

    bucket_ids = timestamps_raw // GRID_MS
    order = np.argsort(bucket_ids, kind="stable")
    ordered_bins = bucket_ids[order]
    ordered_values = values_raw[order]
    unique_bins, first_indices, bucket_sizes = np.unique(
        ordered_bins, return_index=True, return_counts=True
    )
    if np.all(bucket_sizes == 1):
        bucket_values = ordered_values
    else:
        # Preserve the exact median-per-two-minute-bucket contract for denser
        # 10s/15s collectors; only occupied buckets need a Python median call.
        bucket_values = np.fromiter(
            (
                float(np.median(ordered_values[start:start + size]))
                for start, size in zip(first_indices, bucket_sizes)
            ),
            dtype=np.float64,
            count=len(unique_bins),
        )

    bias = float(np.median(bucket_values))
    mad = float(np.median(np.abs(bucket_values - bias)))
    sigma = 1.4826 * mad if mad > 0 else None
    bucket_count = int(bucket_values.size)
    first_bin = int(unique_bins[0])
    last_bin = int(unique_bins[-1])
    expected_bins = max(1, last_bin - first_bin + 1)
    coverage = min(1.0, bucket_count / expected_bins)

    # Multi-lag Geyer initial-positive-sequence ESS on the actual two-minute
    # clock grid. Keep missing buckets as gaps: compressing occupied buckets
    # makes observations hours apart look adjacent and corrupts the ACF.
    ess = float(bucket_count)
    ess_lags_used = 0
    if bucket_count >= 3:
        grid_length = last_bin - first_bin + 1
        observed_indices = unique_bins - first_bin
        centered = bucket_values - float(np.mean(bucket_values))
        if np.dot(centered, centered) > 0 and grid_length >= 3:
            max_lag = min((grid_length - 1) // 2, 1440)  # up to 48 hours
            paired_max_lag = max_lag if max_lag % 2 == 0 else max_lag - 1
            if paired_max_lag >= 2:
                fft_size = 1 << (2 * grid_length - 1).bit_length()
                values_grid = np.zeros(grid_length, dtype=np.float64)
                mask_grid = np.zeros(grid_length, dtype=np.float64)
                values_grid[observed_indices] = centered
                mask_grid[observed_indices] = 1.0
                values_spectrum = np.fft.rfft(values_grid, n=fft_size)
                mask_spectrum = np.fft.rfft(mask_grid, n=fft_size)
                cross_products = np.fft.irfft(
                    values_spectrum * np.conjugate(values_spectrum), n=fft_size
                )[:paired_max_lag + 1]
                pair_counts = np.rint(np.fft.irfft(
                    mask_spectrum * np.conjugate(mask_spectrum), n=fft_size
                )[:paired_max_lag + 1]).astype(np.int64)
                if pair_counts[0] > 0 and cross_products[0] > 0:
                    gamma_zero = cross_products[0] / pair_counts[0]
                    positive_pair_sum = 0.0
                    for lag in range(1, paired_max_lag, 2):
                        if pair_counts[lag] <= 0 or pair_counts[lag + 1] <= 0:
                            break
                        rho_one = (cross_products[lag] / pair_counts[lag]) / gamma_zero
                        rho_two = (cross_products[lag + 1] / pair_counts[lag + 1]) / gamma_zero
                        pair_sum = float(rho_one + rho_two)
                        if not math.isfinite(pair_sum) or pair_sum <= 0:
                            break
                        positive_pair_sum += pair_sum
                        ess_lags_used = lag + 1
                    ess = max(
                        1.0,
                        min(float(bucket_count), bucket_count / (1.0 + 2.0 * positive_pair_sum)),
                    )

    quantiles = np.quantile(bucket_values, [0.01, 0.05, 0.25, 0.75, 0.95, 0.99])
    span = (last_bin - first_bin) * GRID_MS
    return {
        "bias": bias,
        "sigma": sigma,
        "count": bucket_count,
        "raw_count": int(values_raw.size),
        "bucket_count": bucket_count,
        "ess": float(ess),
        "ess_lags_used": int(ess_lags_used),
        "span_ms": max(0, int(span)),
        "coverage": float(coverage),
        "error_q01": float(quantiles[0]),
        "error_q05": float(quantiles[1]),
        "error_q25": float(quantiles[2]),
        "error_q75": float(quantiles[3]),
        "error_q95": float(quantiles[4]),
        "error_q99": float(quantiles[5]),
    }

def _replay(graph: dict, artifact_id: str, artifact: dict, raw, source_meta):
    started = time.perf_counter()
    if not raw:
        return [], {"status": "NO_DATA", **source_meta}
    params = artifact.get("initial_state") or {}
    artifact_source = artifact.get("source") or {}
    origin_raw = str(artifact_source.get("analysis_value_origin_raw") or "0")
    try:
        origin_decimal = Decimal(origin_raw)
        origin_float = float(origin_decimal)
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise FormulaV4LiveError("The Formula V4 artifact contains an invalid Decimal analysis origin.") from exc
    if not origin_decimal.is_finite() or not math.isfinite(origin_float):
        raise FormulaV4LiveError("The Formula V4 artifact Decimal analysis origin is not finite.")
    centered_raw = []
    for raw_row in raw:
        if len(raw_row) == 5:
            timestamp_ms, source_value, collected_at, source_lag, quality = raw_row
            raw_value_exact = str(source_value)
        elif len(raw_row) == 6:
            timestamp_ms, source_value, collected_at, source_lag, quality, raw_value_exact = raw_row
        else:
            raise FormulaV4LiveError(
                f"Invalid raw observation tuple length: expected 5 or 6, got {len(raw_row)}."
            )
        try:
            source_decimal = Decimal(str(raw_value_exact))
            centered_value = decimal_offset_number(raw_value_exact, origin_raw)
            source_float = float(source_decimal)
        except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
            raise FormulaV4LiveError(
                f"Invalid exact source value at timestamp {timestamp_ms}."
            ) from exc
        if not source_decimal.is_finite() or not math.isfinite(source_float):
            raise FormulaV4LiveError(
                f"Non-finite exact source value at timestamp {timestamp_ms}."
            )
        centered_raw.append((
            int(timestamp_ms), centered_value, collected_at, source_lag,
            str(quality or "unknown"), str(raw_value_exact),
        ))
    raw = centered_raw
    artifact_seasonal = artifact.get("seasonal") or {}
    artifact_slots = artifact_seasonal.get("slots") if isinstance(artifact_seasonal.get("slots"), dict) else {}
    artifact_cutoff_ms = artifact_source.get(
        "artifact_cutoff_timestamp_ms", artifact_source.get("last_timestamp_ms")
    )
    try:
        artifact_cutoff_ms = int(artifact_cutoff_ms) if artifact_cutoff_ms is not None else None
    except (TypeError, ValueError, OverflowError):
        artifact_cutoff_ms = None
    near_tau = max(1.0, float(params.get("near_tau_minutes") or 6.0)) * 60.0
    middle_tau = max(1.0, float(params.get("middle_tau_minutes") or 24.0)) * 60.0
    near_clip_sigma = max(0.1, float(params.get("near_clip_sigma") or 2.5))
    middle_clip_sigma = max(0.1, float(params.get("middle_clip_sigma") or 2.5))
    day_slot_values = {}
    completed_day_levels = {}
    completed_day_offsets = {}
    reference_median = _SlidingReferenceMedian(
        weight_epoch_ms=int(raw[0][0]),
        window_ms=REFERENCE_WINDOW_MS,
        older_ms=REFERENCE_OLDER_MS,
        half_life_ms=REFERENCE_HALF_LIFE_MS,
    )
    reference_variants = CausalReferenceVariants()
    seed_residuals = []
    seed_bucket_id = None
    seed_bucket_values = []
    reference_bucket_id = None
    reference_bucket_values = []
    reference_bucket_last_ts = None
    state = {"near": None, "middle": None}
    pending = {name: deque() for name in CALIBRATION_PATHS}
    mature = {name: deque() for name in CALIBRATION_PATHS}
    stats = {
        name: {
            "bias": None, "sigma": None, "count": 0, "ess": 0.0, "ess_lags_used": 0,
            "span_ms": 0, "coverage": 0.0,
            "error_q01": None, "error_q05": None, "error_q25": None,
            "error_q75": None, "error_q95": None, "error_q99": None,
        }
        for name in CALIBRATION_PATHS
    }
    last_stats_at = 0
    last_state_update_ts = None
    artifact_activated = False
    artifact_applied = False
    artifact_activation_attempted = False
    artifact_activation_reason = "NOT_REACHED_ARTIFACT_CUTOFF"
    output = []
    valid_count = 0
    seasonal_ready_count = 0
    seasonal_calibration_eligible_count = 0
    reference_ready_count = 0
    last_status = "WARMUP"
    seasonal_cache = {}
    seasonal_cache_day = None

    def advance_calibration(timestamp_ms: int):
        nonlocal last_stats_at
        maturity_cutoff = timestamp_ms - REFERENCE_OLDER_MS
        # Include the 2-hour maturity delay outside the nominal 28-day window.
        # Otherwise the newest calibration error is always ~2h old and the
        # measured span can never reach a full 28 days, making READY impossible.
        # One source-cadence bucket handles the inclusive/exclusive grid edge
        # when the oldest retained mature error lands exactly on the cutoff.
        calibration_cutoff = timestamp_ms - CALIBRATION_DAYS * DAY_MS - REFERENCE_OLDER_MS - GRID_MS
        for path_name in CALIBRATION_PATHS:
            while pending[path_name] and pending[path_name][0][0] <= maturity_cutoff:
                mature[path_name].append(pending[path_name].popleft())
            while mature[path_name] and mature[path_name][0][0] < calibration_cutoff:
                mature[path_name].popleft()
        if timestamp_ms - last_stats_at >= CALIBRATION_REFRESH_SAMPLES * GRID_MS:
            for path_name in CALIBRATION_PATHS:
                stats[path_name] = _calibration_stats(mature[path_name])
            last_stats_at = timestamp_ms

    def flush_seed_bucket():
        nonlocal seed_bucket_id, seed_bucket_values
        if state["near"] is None and seed_bucket_values:
            bucket_seed = _median(seed_bucket_values)
            if bucket_seed is not None:
                seed_residuals.append(bucket_seed)
                if len(seed_residuals) >= SEED_RESIDUAL_SAMPLES:
                    seed = _median(seed_residuals[-SEED_RESIDUAL_SAMPLES:])
                    state["near"] = seed
                    state["middle"] = seed
                    seed_residuals.clear()
        seed_bucket_id = None
        seed_bucket_values = []

    def flush_reference_bucket(*, already_mature=False):
        nonlocal reference_bucket_id, reference_bucket_values, reference_bucket_last_ts
        if reference_bucket_values and reference_bucket_last_ts is not None:
            bucket_residual = _median(reference_bucket_values)
            if bucket_residual is not None:
                bucket_timestamp_ms = reference_bucket_id * GRID_MS + GRID_MS - 1
                reference_median.add(
                    bucket_timestamp_ms, bucket_residual, already_mature=already_mature
                )
                reference_variants.add_bucket(bucket_timestamp_ms, bucket_residual)
        reference_bucket_id = None
        reference_bucket_values = []
        reference_bucket_last_ts = None

    def finalize_completed_days(current_day: str):
        current_date = datetime.fromisoformat(current_day).date()
        oldest_date = current_date - timedelta(days=SEASONAL_DAYS)
        for day in sorted(key for key in day_slot_values if key < current_day):
            raw_values_by_slot = day_slot_values.pop(day)
            # Match Initial Builder: one median per local day/slot, regardless
            # of whether source cadence is 10s, 15s or 120s.
            values_by_slot = median_per_key(raw_values_by_slot)
            day_values = list(values_by_slot.values())
            if len(day_values) < MIN_DAY_SLOT_COVERAGE:
                continue
            day_level = _median(day_values)
            if day_level is None:
                continue
            completed_day_levels[day] = day_level
            completed_day_offsets[day] = {
                slot: value - day_level for slot, value in values_by_slot.items()
            }
        for day in list(completed_day_levels):
            if datetime.fromisoformat(day).date() < oldest_date:
                completed_day_levels.pop(day, None)
                completed_day_offsets.pop(day, None)

    def seasonal_for(slot: int, current_day: str):
        cache_key = (str(current_day), int(slot))
        cached = seasonal_cache.get(cache_key)
        if cached is not None:
            return cached
        current_date = datetime.fromisoformat(current_day).date()
        oldest_day = (current_date - timedelta(days=SEASONAL_DAYS)).isoformat()
        eligible_days = [
            day for day in completed_day_levels
            if oldest_day <= day < current_day
        ]
        if len(eligible_days) < MIN_SLOT_SAMPLES:
            result = (None, 0, 0, False)
            seasonal_cache[cache_key] = result
            return result
        exact_count = sum(slot in completed_day_offsets.get(day, {}) for day in eligible_days)
        if exact_count < MIN_SLOT_SAMPLES:
            result = (None, exact_count, 0, False)
            seasonal_cache[cache_key] = result
            return result
        daily_level = _median([completed_day_levels[day] for day in eligible_days])
        if daily_level is None:
            result = (None, exact_count, 0, False)
            seasonal_cache[cache_key] = result
            return result
        weighted = []
        slot_weights = {0: 4.0, 1: 3.0, 2: 2.0, 3: 1.0}
        for offset, weight in slot_weights.items():
            neighbor_slots = {(slot + offset) % 720} if offset == 0 else {(slot - offset) % 720, (slot + offset) % 720}
            for day in eligible_days:
                day_offsets = completed_day_offsets.get(day, {})
                for neighbor in neighbor_slots:
                    if neighbor in day_offsets:
                        weighted.append((day_offsets[neighbor], weight))
        shape_offset = _weighted_median(weighted)
        if shape_offset is None:
            result = (None, exact_count, len(weighted), False)
        else:
            calibration_eligible = len(eligible_days) >= MIN_CAUSAL_SEASONAL_LEVEL_DAYS
            result = (daily_level + shape_offset, exact_count, len(weighted), calibration_eligible)
        seasonal_cache[cache_key] = result
        return result

    def activate_initial_artifact(first_live_timestamp_ms: int):
        nonlocal artifact_activated, artifact_applied, last_state_update_ts
        nonlocal artifact_activation_attempted, artifact_activation_reason
        nonlocal seed_bucket_id, reference_bucket_id, reference_bucket_last_ts
        nonlocal last_stats_at
        if artifact_activation_attempted:
            return
        artifact_activation_attempted = True
        # A degraded/partial artifact is never allowed to replace the causal
        # replay state or seed the live model. Keep replay continuous instead.
        quality = artifact.get("quality") or {}
        slot_coverage = artifact_seasonal.get("slot_coverage")
        try:
            coverage_value = float(slot_coverage)
        except (TypeError, ValueError, OverflowError):
            coverage_value = 0.0
        artifact_ready = (
            quality.get("status") == "READY_FOR_REPLAY_CALIBRATION"
            and len(artifact_slots) >= 576
            and math.isfinite(coverage_value)
            and coverage_value >= 0.80
        )
        if not artifact_ready:
            artifact_activation_reason = "ARTIFACT_DEGRADED_OR_INCOMPLETE"
            return
        artifact_activation_reason = "READY_ARTIFACT_ACTIVATED"
        # The builder's frozen slot profile is valid for targets strictly newer
        # than its source cutoff. Historical targets stay causal-replayed so
        # their Expected values never include themselves or later observations.
        near_seed = params.get("near_residual_seed_raw")
        middle_seed = params.get("middle_residual_seed_raw")
        if near_seed is not None and math.isfinite(float(near_seed)):
            state["near"] = float(near_seed)
        if middle_seed is not None and math.isfinite(float(middle_seed)):
            state["middle"] = float(middle_seed)
        seed_residuals.clear()
        seed_bucket_id = None
        seed_bucket_values.clear()
        # Calibration must be trained only on the independent holdout after
        # the frozen READY seasonal profile becomes active. Pre-cutoff causal
        # replay errors are not interchangeable with this artifact profile.
        for path_name in CALIBRATION_PATHS:
            pending[path_name].clear()
            mature[path_name].clear()
            stats[path_name] = {
                "bias": None, "sigma": None, "count": 0, "ess": 0.0, "ess_lags_used": 0,
                "span_ms": 0, "coverage": 0.0,
                "error_q01": None, "error_q05": None, "error_q25": None,
                "error_q75": None, "error_q95": None, "error_q99": None,
            }
        last_stats_at = first_live_timestamp_ms - CALIBRATION_REFRESH_SAMPLES * GRID_MS
        reference_median.clear()
        reference_variants.clear()
        reference_bucket_id = None
        reference_bucket_values.clear()
        reference_bucket_last_ts = None
        reference_start = first_live_timestamp_ms - REFERENCE_WINDOW_MS
        reference_end = first_live_timestamp_ms - REFERENCE_OLDER_MS
        reference_seed_buckets = defaultdict(list)
        reference_variant_seed_buckets = defaultdict(list)
        for prior_row in raw:
            if len(prior_row) == 5:
                prior_ts, prior_value, _received, _lag, prior_quality = prior_row
            elif len(prior_row) == 6:
                prior_ts, prior_value, _received, _lag, prior_quality, _raw_exact = prior_row
            else:
                raise FormulaV4LiveError(
                    f"Invalid raw observation tuple length during artifact activation: {len(prior_row)}."
                )
            if prior_quality.casefold() in INVALID_QUALITY:
                continue
            prior_slot = _slot(prior_ts)
            # Seed the experimental short references from the actual historical
            # [t-9h,t-1h] window. Without this, they would incorrectly start
            # empty after artifact activation and spend their first hour warming
            # up even though the required historical raw data is already present.
            variant_start = first_live_timestamp_ms - 9 * 60 * 60 * 1000
            variant_end = first_live_timestamp_ms - 60 * 60 * 1000
            if variant_start <= prior_ts <= variant_end:
                variant_profile = artifact_slots.get(str(prior_slot))
                if isinstance(variant_profile, dict):
                    try:
                        variant_base = float(variant_profile.get("seasonal_base_raw"))
                    except (TypeError, ValueError, OverflowError):
                        variant_base = None
                    if variant_base is not None and math.isfinite(variant_base):
                        reference_variant_seed_buckets[prior_ts // GRID_MS].append(
                            (prior_ts, prior_value - variant_base)
                        )
            if prior_ts < reference_start or prior_ts > reference_end:
                continue
            prior_profile = artifact_slots.get(str(prior_slot))
            if not isinstance(prior_profile, dict):
                continue
            prior_base = prior_profile.get("seasonal_base_raw")
            try:
                prior_base = float(prior_base)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(prior_base):
                reference_seed_buckets[prior_ts // GRID_MS].append((prior_ts, prior_value - prior_base))
        for bucket_id in sorted(reference_seed_buckets):
            bucket_rows = reference_seed_buckets[bucket_id]
            bucket_ts = bucket_id * GRID_MS + GRID_MS - 1
            bucket_residual = _median([row[1] for row in bucket_rows])
            if bucket_residual is not None:
                reference_median.add(bucket_ts, bucket_residual, already_mature=True)
        for bucket_id in sorted(reference_variant_seed_buckets):
            bucket_rows = reference_variant_seed_buckets[bucket_id]
            bucket_ts = bucket_id * GRID_MS + GRID_MS - 1
            bucket_residual = _median([row[1] for row in bucket_rows])
            if bucket_residual is not None:
                reference_variants.add_bucket(bucket_ts, bucket_residual)
        # Preserve causal matured errors, but only switch to the frozen artifact
        # when its readiness contract is satisfied.
        last_state_update_ts = artifact_cutoff_ms
        artifact_activated = True
        artifact_applied = True

    # When a complete READY artifact is available, the pre-cutoff rows are
    # needed only to seed the rolling Reference windows. The frozen artifact
    # supplies the Seasonal profile and Near/Middle state at the cutoff, so
    # replaying the 42-day training history again would add cost without
    # changing any post-cutoff model output.
    artifact_holdout_replay = False
    if (
        artifact_cutoff_ms is not None
        and (artifact.get("quality") or {}).get("status") == "READY_FOR_REPLAY_CALIBRATION"
        and len(artifact_slots) >= 720
    ):
        try:
            artifact_coverage = float(artifact_seasonal.get("slot_coverage") or 0.0)
            artifact_holdout_replay = math.isfinite(artifact_coverage) and artifact_coverage >= 0.999
        except (TypeError, ValueError, OverflowError):
            artifact_holdout_replay = False
    if artifact_holdout_replay:
        first_live_row = next((
            row for row in raw
            if int(row[0]) > artifact_cutoff_ms
            and str(row[4] or "unknown").casefold() not in INVALID_QUALITY
            and math.isfinite(float(row[1]))
            and Decimal(str(row[5] if len(row) > 5 else row[1])) >= 0
        ), None)
        if first_live_row is not None:
            activate_initial_artifact(int(first_live_row[0]))

    for raw_row in raw:
        # Accept the original five-field replay tuple used by legacy callers
        # as well as the six-field exact-value tuple emitted by the current
        # SQLite reader. Existing values remain numerically unchanged.
        if len(raw_row) == 5:
            timestamp_ms, value, collected_at, source_lag, quality = raw_row
            raw_value_exact = str(value)
        elif len(raw_row) == 6:
            timestamp_ms, value, collected_at, source_lag, quality, raw_value_exact = raw_row
        else:
            raise FormulaV4LiveError(
                f"Invalid raw observation tuple length: expected 5 or 6, got {len(raw_row)}."
            )
        # In the optimized holdout mode, pre-cutoff observations have already
        # seeded the rolling Reference windows inside activate_initial_artifact.
        # They are not emitted or reprocessed as causal training targets.
        if artifact_holdout_replay and artifact_cutoff_ms is not None and timestamp_ms <= artifact_cutoff_ms:
            continue
        # Non-finite, off-grid, duplicate/conflict and collector-fault samples
        # are not model observations. They remain present in the raw store.
        try:
            source_nonnegative = Decimal(str(raw_value_exact)) >= 0
        except (InvalidOperation, TypeError, ValueError):
            source_nonnegative = False
        if quality.casefold() in INVALID_QUALITY or not math.isfinite(value) or not source_nonnegative:
            continue
        if artifact_cutoff_ms is not None and timestamp_ms > artifact_cutoff_ms and not artifact_activation_attempted:
            activate_initial_artifact(timestamp_ms)
        advance_calibration(timestamp_ms)
        slot = _slot(timestamp_ms)
        local_day = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).astimezone(TZ).date().isoformat()
        if seasonal_cache_day != local_day:
            seasonal_cache.clear()
            seasonal_cache_day = local_day
        finalize_completed_days(local_day)
        current_bucket_id = timestamp_ms // GRID_MS
        if reference_bucket_id is not None and current_bucket_id != reference_bucket_id:
            flush_reference_bucket()
        if reference_bucket_id is None:
            reference_bucket_id = current_bucket_id
        if seed_bucket_id is not None and current_bucket_id != seed_bucket_id:
            flush_seed_bucket()
        artifact_profile = artifact_slots.get(str(slot)) if artifact_applied else None
        if isinstance(artifact_profile, dict):
            try:
                base = float(artifact_profile.get("seasonal_base_raw"))
            except (TypeError, ValueError, OverflowError):
                base = None
            if base is not None and math.isfinite(base):
                slot_count = int(artifact_profile.get("sample_count") or 0)
                seasonal_reference_count = int(artifact_profile.get("neighbor_sample_count") or slot_count)
                seasonal_source = "INITIAL_ARTIFACT"
                seasonal_calibration_eligible = True
            else:
                base, slot_count, seasonal_reference_count, seasonal_calibration_eligible = seasonal_for(slot, local_day)
                seasonal_source = "CAUSAL_REPLAY_FALLBACK"
        else:
            base, slot_count, seasonal_reference_count, seasonal_calibration_eligible = seasonal_for(slot, local_day)
            seasonal_source = "CAUSAL_REPLAY"
        # Artifact MAD gives a provisional seasonal spread envelope during WARMUP.
        # This is not a calibrated forecast-error or operational alert band.
        seasonal_mad = None
        if isinstance(artifact_profile, dict):
            try:
                candidate_mad = float(artifact_profile.get("mad_raw"))
                if math.isfinite(candidate_mad) and candidate_mad >= 0:
                    seasonal_mad = candidate_mad
            except (TypeError, ValueError, OverflowError):
                pass
        seasonal_sigma_mad = 1.4826 * seasonal_mad if seasonal_mad is not None else None
        seasonal_outer_delta = 1.2815515655 * seasonal_sigma_mad if seasonal_sigma_mad is not None else None
        seasonal_inner_delta = 0.6744897502 * seasonal_sigma_mad if seasonal_sigma_mad is not None else None
        residual = None if base is None else value - base
        if residual is not None:
            seasonal_ready_count += 1
            if seasonal_calibration_eligible:
                seasonal_calibration_eligible_count += 1
        # Advance the causal reference window in O(log N) updates. The
        # exponential weights remain mathematically identical to a full sort.
        ref_offset = reference_median.median_at(timestamp_ms)
        variant_offsets = reference_variants.expected(timestamp_ms)
        if ref_offset is not None:
            reference_ready_count += 1

        if residual is not None and state["near"] is None:
            if seed_bucket_id is None:
                seed_bucket_id = current_bucket_id
            seed_bucket_values.append(residual)
            reference_bucket_values.append(residual)
            reference_bucket_last_ts = timestamp_ms
            # Seed from 30 independent two-minute medians (about one hour),
            # not 30 source observations whose duration depends on cadence.
            day_slot_values.setdefault(local_day, {}).setdefault(slot, []).append(value)
            valid_count += 1
            continue

        record = None
        errors = {}
        if residual is not None and state["near"] is not None:
            near_expected = base + state["near"]
            middle_expected = base + state["middle"]
            reference_expected = base + ref_offset if ref_offset is not None else None
            expected_map = {
                "near": near_expected,
                "middle": middle_expected,
                "reference": reference_expected,
                "reference8": base + variant_offsets["reference8"] if variant_offsets["reference8"] is not None else None,
                "reference_ewma": base + variant_offsets["reference_ewma"] if variant_offsets["reference_ewma"] is not None else None,
            }
            errors = {
                name: (value - expected) if expected is not None else None
                for name, expected in expected_map.items()
            }
            point_stats = {}
            for name in CALIBRATION_PATHS:
                current = stats[name]
                has_samples = current["count"] >= MIN_CALIBRATION_SAMPLES
                has_sigma = current["sigma"] is not None and current["sigma"] > 0
                has_ess = current["ess"] >= MIN_CALIBRATION_ESS
                has_coverage = current["coverage"] >= MIN_CALIBRATION_COVERAGE
                # Permit one 2-minute source bucket of boundary tolerance;
                # maturity delay is already covered by the extended window.
                has_history = current["span_ms"] >= CALIBRATION_DAYS * DAY_MS - GRID_MS
                enough = has_samples and has_sigma and has_ess and has_coverage and has_history
                error = errors[name]
                reasons = []
                if not has_history:
                    reasons.append("INSUFFICIENT_28_DAY_HISTORY")
                if not has_samples:
                    reasons.append("INSUFFICIENT_RAW_SAMPLES")
                if not has_ess:
                    reasons.append("INSUFFICIENT_EFFECTIVE_SAMPLE_SIZE")
                if not has_coverage:
                    reasons.append("LOW_TWO_MINUTE_COVERAGE")
                if not has_sigma:
                    reasons.append("ZERO_OR_UNAVAILABLE_MAD_SIGMA")
                band_ready = {
                    band_name: bool(enough and current["ess"] >= minimum_ess)
                    for band_name, minimum_ess in CALIBRATION_BAND_MIN_ESS.items()
                }
                for band_name, minimum_ess in CALIBRATION_BAND_MIN_ESS.items():
                    if enough and not band_ready[band_name]:
                        reasons.append(f"INSUFFICIENT_ESS_FOR_{band_name.upper()}_BAND")
                point_stats[name] = {
                    "bias": current["bias"] if enough else None,
                    "sigma": current["sigma"] if enough else None,
                    "z": ((error - current["bias"]) / current["sigma"]) if enough and error is not None else None,
                    "calibration_count": current["count"],
                    "effective_sample_size": current["ess"],
                    "calibration_ess_lags_used": current["ess_lags_used"],
                    "calibration_coverage": current["coverage"],
                    "calibration_days": round(current["span_ms"] / DAY_MS, 3),
                    "calibration_status": "CALIBRATED_REVIEW" if enough else "WARMUP",
                    "calibration_reason": reasons,
                    "band_ready": band_ready,
                }
            ref_count = reference_median.active_count
            calibration_review = all(point_stats[name]["calibration_status"] == "CALIBRATED_REVIEW" for name in ("near", "middle", "reference")) and reference_expected is not None
            last_status = "CALIBRATED_REVIEW" if calibration_review else "WARMUP"
            record = {
                "timestamp_ms": timestamp_ms,
                "source_timestamp_ms": timestamp_ms,
                "receive_timestamp_utc": collected_at,
                "source_lag_seconds": source_lag,
                "transform": (artifact.get("semantics") or {}).get("transform", "none"),
                "seasonal_source": seasonal_source,
                "seasonal_calibration_eligible": seasonal_calibration_eligible,
                "seasonal_level_days": len(completed_day_levels),
                "actual_raw": value,
                "actual_raw_exact": raw_value_exact,
                "seasonal_base": base,
                "seasonal_sigma_mad": seasonal_sigma_mad,
                "seasonal_outer_low": base - seasonal_outer_delta if base is not None and seasonal_outer_delta is not None else None,
                "seasonal_outer_high": base + seasonal_outer_delta if base is not None and seasonal_outer_delta is not None else None,
                "seasonal_inner_low": base - seasonal_inner_delta if base is not None and seasonal_inner_delta is not None else None,
                "seasonal_inner_high": base + seasonal_inner_delta if base is not None and seasonal_inner_delta is not None else None,
                "near_expected": near_expected,
                "middle_expected": middle_expected,
                "reference_expected": reference_expected,
                "near_error": errors["near"],
                "middle_error": errors["middle"],
                "reference_error": errors["reference"],
                "reference8_expected": expected_map["reference8"],
                "reference8_error": errors["reference8"],
                "reference8_sample_count": variant_offsets["reference8_sample_count"],
                "reference_ewma_expected": expected_map["reference_ewma"],
                "reference_ewma_error": errors["reference_ewma"],
                "reference_ewma_sample_count": variant_offsets["reference_ewma_sample_count"],
                "near_bias": point_stats["near"]["bias"],
                "near_sigma": point_stats["near"]["sigma"],
                "near_z": point_stats["near"]["z"],
                "middle_bias": point_stats["middle"]["bias"],
                "middle_sigma": point_stats["middle"]["sigma"],
                "middle_z": point_stats["middle"]["z"],
                "reference_bias": point_stats["reference"]["bias"],
                "reference_sigma": point_stats["reference"]["sigma"],
                "reference_z": point_stats["reference"]["z"],
                "reference_count": ref_count,
                "seasonal_slot_count": slot_count,
                "seasonal_neighbor_count": seasonal_reference_count,
                "near_calibration_count": point_stats["near"]["calibration_count"],
                "middle_calibration_count": point_stats["middle"]["calibration_count"],
                "reference_calibration_count": point_stats["reference"]["calibration_count"],
                "near_effective_sample_size": point_stats["near"]["effective_sample_size"],
                "near_calibration_ess_lags_used": point_stats["near"]["calibration_ess_lags_used"],
                "middle_effective_sample_size": point_stats["middle"]["effective_sample_size"],
                "middle_calibration_ess_lags_used": point_stats["middle"]["calibration_ess_lags_used"],
                "reference_effective_sample_size": point_stats["reference"]["effective_sample_size"],
                "reference_calibration_ess_lags_used": point_stats["reference"]["calibration_ess_lags_used"],
                "near_calibration_coverage": point_stats["near"]["calibration_coverage"],
                "middle_calibration_coverage": point_stats["middle"]["calibration_coverage"],
                "reference_calibration_coverage": point_stats["reference"]["calibration_coverage"],
                "near_calibration_reason": point_stats["near"]["calibration_reason"],
                "middle_calibration_reason": point_stats["middle"]["calibration_reason"],
                "reference_calibration_reason": point_stats["reference"]["calibration_reason"],
                "near_calibration_days": point_stats["near"]["calibration_days"],
                "middle_calibration_days": point_stats["middle"]["calibration_days"],
                "reference_calibration_days": point_stats["reference"]["calibration_days"],
                "near_calibration_status": point_stats["near"]["calibration_status"],
                "middle_calibration_status": point_stats["middle"]["calibration_status"],
                "reference_calibration_status": point_stats["reference"]["calibration_status"],
                "near_band_ready": point_stats["near"]["band_ready"],
                "middle_band_ready": point_stats["middle"]["band_ready"],
                "reference_band_ready": point_stats["reference"]["band_ready"],
                "sigma_floor_applied": False,
                "quality": quality,
                "status": last_status,
            }
            for variant_name in ("reference8", "reference_ewma"):
                variant_stats = point_stats[variant_name]
                record[f"{variant_name}_bias"] = variant_stats["bias"]
                record[f"{variant_name}_sigma"] = variant_stats["sigma"]
                record[f"{variant_name}_z"] = variant_stats["z"]
                record[f"{variant_name}_calibration_count"] = variant_stats["calibration_count"]
                record[f"{variant_name}_effective_sample_size"] = variant_stats["effective_sample_size"]
                record[f"{variant_name}_calibration_ess_lags_used"] = variant_stats["calibration_ess_lags_used"]
                record[f"{variant_name}_calibration_days"] = variant_stats["calibration_days"]
                record[f"{variant_name}_calibration_coverage"] = variant_stats["calibration_coverage"]
                record[f"{variant_name}_calibration_status"] = variant_stats["calibration_status"]
                record[f"{variant_name}_calibration_reason"] = variant_stats["calibration_reason"]
                record[f"{variant_name}_band_ready"] = variant_stats["band_ready"]
            for path_name in CALIBRATION_PATHS:
                expected_value = expected_map[path_name]
                current = stats[path_name]
                for band_name, (lower_quantile, upper_quantile) in CALIBRATION_BAND_QUANTILES.items():
                    lower_key = "error_q" + str(int(lower_quantile * 100)).zfill(2)
                    upper_key = "error_q" + str(int(upper_quantile * 100)).zfill(2)
                    lower_error = current.get(lower_key)
                    upper_error = current.get(upper_key)
                    band_ready = point_stats[path_name]["band_ready"].get(band_name, False)
                    record[f"{path_name}_{band_name}_lower"] = (
                        expected_value + lower_error
                        if band_ready and expected_value is not None and lower_error is not None else None
                    )
                    record[f"{path_name}_{band_name}_upper"] = (
                        expected_value + upper_error
                        if band_ready and expected_value is not None and upper_error is not None else None
                    )
            # Residuals, sigma, bias and Z are translation invariant. Restore
            # only absolute level values for the API and chart boundary.
            absolute_level_keys = (
                "actual_raw", "seasonal_base",
                "seasonal_outer_low", "seasonal_outer_high",
                "seasonal_inner_low", "seasonal_inner_high",
                "near_expected", "middle_expected", "reference_expected",
                "reference8_expected", "reference_ewma_expected",
            )
            for key in absolute_level_keys:
                level = record.get(key)
                if level is not None:
                    record[key] = float(origin_decimal + Decimal(str(level)))
            for path_name in CALIBRATION_PATHS:
                for band_name in CALIBRATION_BAND_QUANTILES:
                    for bound_name in ("lower", "upper"):
                        key = f"{path_name}_{band_name}_{bound_name}"
                        level = record.get(key)
                        if level is not None:
                            record[key] = float(origin_decimal + Decimal(str(level)))
            output.append(record)
            if seasonal_calibration_eligible:
                for name, error in errors.items():
                    if error is not None and math.isfinite(error):
                        pending[name].append((timestamp_ms, error))

            elapsed_seconds = (
                max(0.0, (timestamp_ms - last_state_update_ts) / 1000.0)
                if last_state_update_ts is not None else GRID_MS / 1000.0
            )
            alpha_near = 1.0 - math.exp(-elapsed_seconds / near_tau)
            alpha_middle = 1.0 - math.exp(-elapsed_seconds / middle_tau)
            innovation_near = residual - state["near"]
            innovation_middle = residual - state["middle"]
            near_sigma = stats["near"]["sigma"]
            middle_sigma = stats["middle"]["sigma"]
            if near_sigma is None or near_sigma <= 0:
                try:
                    near_sigma = float(params.get("near_sigma_seed_raw"))
                except (TypeError, ValueError, OverflowError):
                    near_sigma = None
            if middle_sigma is None or middle_sigma <= 0:
                try:
                    middle_sigma = float(params.get("middle_sigma_seed_raw"))
                except (TypeError, ValueError, OverflowError):
                    middle_sigma = None
            if near_sigma is not None and math.isfinite(near_sigma) and near_sigma > 0:
                innovation_near = max(-near_clip_sigma * near_sigma, min(near_clip_sigma * near_sigma, innovation_near))
                state["near"] += alpha_near * innovation_near
            else:
                innovation_near = 0.0
            if middle_sigma is not None and math.isfinite(middle_sigma) and middle_sigma > 0:
                innovation_middle = max(-middle_clip_sigma * middle_sigma, min(middle_clip_sigma * middle_sigma, innovation_middle))
                state["middle"] += alpha_middle * innovation_middle
            else:
                innovation_middle = 0.0
            last_state_update_ts = timestamp_ms

        if residual is not None:
            reference_bucket_values.append(residual)
            reference_bucket_last_ts = timestamp_ms
        day_slot_values.setdefault(local_day, {}).setdefault(slot, []).append(value)
        valid_count += 1

    # Run causal detector/event state across the complete replay window before
    # trimming chart payload; otherwise the visible 2,000-point tail would lose
    # the preceding CUSUM/persistence context at every refresh.
    output = annotate_experimental_layers(output, grid_ms=GRID_MS)
    output = output[-CACHE_MAX_POINTS:]
    compute_seconds = time.perf_counter() - started
    latest_output = output[-1] if output else None
    model_status = "CALIBRATED_REVIEW" if latest_output and latest_output["status"] == "CALIBRATED_REVIEW" else "WARMUP"
    now_seconds = time.time()
    latest_valid_timestamp = int(output[-1]["source_timestamp_ms"]) if output else None
    latest_stored_timestamp = source_meta.get("latest_timestamp_ms")
    latest_valid_age = (now_seconds - latest_valid_timestamp / 1000.0) if latest_valid_timestamp is not None else None
    latest_stored_age = (now_seconds - int(latest_stored_timestamp) / 1000.0) if latest_stored_timestamp is not None else None
    freshness_age = latest_valid_age if latest_valid_age is not None else latest_stored_age
    freshness_limit = max(300.0, 3.0 * float(GRID_MS) / 1000.0)
    delayed_limit = max(600.0, 6.0 * float(GRID_MS) / 1000.0)
    if freshness_age is None:
        data_health = "STALE"
    elif freshness_age < 0 or (latest_stored_age is not None and latest_stored_age < 0):
        data_health = "CLOCK_SKEW"
    elif freshness_age > delayed_limit:
        data_health = "STALE"
    elif freshness_age > freshness_limit:
        data_health = "DELAYED"
    else:
        data_health = "FRESH"
    diagnostics = {
        "status": model_status,
        "model_readiness": model_status,
        "data_health": data_health,
        "latest_valid_point_age_seconds": latest_valid_age,
        "latest_stored_point_age_seconds": latest_stored_age,
        "freshness_threshold_seconds": freshness_limit,
        "delayed_threshold_seconds": delayed_limit,
        "artifact_id": artifact_id,
        "formula_version": artifact.get("formula_version", "unknown"),
        "processed_raw_points": len(raw),
        "valid_source_points": valid_count,
        "raw_window_first_timestamp_ms": int(raw[0][0]) if raw else None,
        "raw_window_last_timestamp_ms": int(raw[-1][0]) if raw else None,
        "database_latest_timestamp_ms": source_meta.get("latest_timestamp_ms"),
        "database_latest_age_seconds": latest_stored_age,
        "model_output_first_timestamp_ms": int(output[0]["source_timestamp_ms"]) if output else None,
        "model_output_last_timestamp_ms": int(output[-1]["source_timestamp_ms"]) if output else None,
        "model_latest_age_seconds": latest_valid_age,
        "valid_on_grid_points": valid_count,  # backward-compatible diagnostic alias; no fixed grid gate
        "seasonal_ready_points": seasonal_ready_count,
        "seasonal_calibration_eligible_points": seasonal_calibration_eligible_count,
        "reference_ready_points": reference_ready_count,
        "reference8_variant": {"window": "[t-9h,t-1h]", "status": "EXPERIMENTAL"},
        "reference_ewma_variant": {"tau_hours": 4, "maturity_hours": 1, "status": "EXPERIMENTAL"},
        "output_points": len(output),
        "seasonal_history_days": SEASONAL_DAYS,
        "minimum_causal_seasonal_level_days": MIN_CAUSAL_SEASONAL_LEVEL_DAYS,
        "calibration_target_days": CALIBRATION_DAYS,
        "minimum_calibration_samples": MIN_CALIBRATION_SAMPLES,
        "minimum_calibration_ess": MIN_CALIBRATION_ESS,
        "minimum_calibration_coverage": MIN_CALIBRATION_COVERAGE,
        "calibration_band_quantiles": CALIBRATION_BAND_QUANTILES,
        "calibration_band_minimum_ess": CALIBRATION_BAND_MIN_ESS,
        "sigma_floor_applied": False,
        "initial_artifact_cutoff_timestamp_ms": artifact_cutoff_ms,
        "initial_artifact_slot_count": len(artifact_slots),
        "initial_artifact_slot_coverage": artifact_seasonal.get("slot_coverage"),
        "initial_artifact_quality_status": (artifact.get("quality") or {}).get("status"),
        "initial_artifact_state_activated": artifact_activated,
        "initial_artifact_activation_attempted": artifact_activation_attempted,
        "initial_artifact_activation_reason": artifact_activation_reason,
        "initial_artifact_applied_to_live_points": artifact_applied,
        "initial_artifact_usable_slot_count": len(artifact_slots),
        "last_near_state_raw": state["near"],
        "last_middle_state_raw": state["middle"],
        "near_update_scale_raw": stats["near"]["sigma"] or params.get("near_sigma_seed_raw"),
        "middle_update_scale_raw": stats["middle"]["sigma"] or params.get("middle_sigma_seed_raw"),
        "near_tau_minutes": near_tau / 60.0,
        "middle_tau_minutes": middle_tau / 60.0,
        "compute_seconds": round(compute_seconds, 4),
        "note": "Replay reads 42 days of Seasonal history plus 28 days of eligible Calibration history and the 2-hour maturity delay. Causal Seasonal replay requires at least 28 adequately covered prior days before its errors are eligible for calibration. Targets newer than a READY initial artifact cutoff use the frozen artifact profile and seeds; updates occur only after each target is scored. Empirical path bands use matured prior errors and remain CALIBRATED_REVIEW only; they are not operational alerts. ESS uses multi-lag positive-sequence autocorrelation on two-minute bucket medians (up to 48 hours) so faster source cadences do not inflate independent support. No Sigma Floor is applied until a metric-specific floor is validated.",
        **source_meta,
    }
    return output, diagnostics


def _cache_path(graph_id, artifact_id=None):
    root = ARTIFACT_ROOT / graph_id
    if artifact_id:
        safe_id = str(artifact_id)
        if Path(safe_id).name != safe_id:
            raise FormulaV4LiveError("Invalid replay cache artifact ID.")
        return root / f"live_replay_cache_{safe_id}.json"
    return root / "live_replay_cache.json"


def _raw_only_points(raw):
    """Expose independent source telemetry even before the initial model exists."""
    points = []
    for timestamp_ms, value, collected_at, source_lag, quality, raw_exact in raw:
        points.append({
            "timestamp_ms": int(timestamp_ms),
            "source_timestamp_ms": int(timestamp_ms),
            "receive_timestamp_utc": collected_at,
            "source_lag_seconds": source_lag,
            "transform": "none",
            "seasonal_source": "not_available_before_initial_baseline",
            "actual_raw": float(value),
            "actual_raw_exact": str(raw_exact),
            "seasonal_base": None,
            "seasonal_sigma_mad": None,
            "near_expected": None,
            "middle_expected": None,
            "reference_expected": None,
            "quality": str(quality or "unknown"),
            "status": "RAW_ONLY",
        })
    return points


def _read_recent_raw(graph: dict, limit: int):
    """Read a consistent bounded Hot/Cold tail without blocking on Grafana fetches."""
    from collector_v4.storage import GraphStore

    store = GraphStore(graph, initialize=False)
    with store.data_snapshot_lock(wait_seconds=30):
        return _read_recent_raw_unlocked(graph, limit)


def _read_recent_raw_unlocked(graph: dict, limit: int):
    """Read only the newest raw rows needed by the chart, without replay or full-history scans."""
    requested_limit = max(1, min(720, int(limit)))
    # Over-fetch a bounded tail so a few conflicted / duplicate edge rows do
    # not leave the visible chart short. The timestamp index serves this query.
    fetch_limit = min(2000, max(requested_limit + 100, requested_limit * 2))
    rows_by_timestamp = {}
    conflicted = set()
    latest_stored = None

    for path in _db_paths(graph["graph_id"]):
        if not path.is_file():
            continue
        try:
            with sqlite3.connect(
                f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0
            ) as conn:
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(raw_points)")}
                if not columns:
                    raise FormulaV4LiveError(f"raw_points table is missing from {path.name}.")
                raw_value_expression = "value_raw" if "value_raw" in columns else "NULL"
                query = (
                    "SELECT timestamp_ms,value," + raw_value_expression +
                    ",collected_at_utc,source_lag_seconds,grid_status "
                    "FROM raw_points WHERE grid_status!='future_timestamp' "
                    "ORDER BY timestamp_ms DESC LIMIT ?"
                )
                fetched = list(conn.execute(query, (fetch_limit,)))
                candidate_timestamps = []
                for timestamp_ms, value, value_raw, collected, lag, quality in fetched:
                    timestamp_ms = int(timestamp_ms)
                    latest_stored = timestamp_ms if latest_stored is None else max(latest_stored, timestamp_ms)
                    candidate_timestamps.append(timestamp_ms)
                    try:
                        numeric_value = float(value)
                    except (TypeError, ValueError, OverflowError):
                        conflicted.add(timestamp_ms)
                        continue
                    if not math.isfinite(numeric_value):
                        conflicted.add(timestamp_ms)
                        continue
                    raw_exact = str(value_raw if value_raw is not None else value)
                    record = (
                        numeric_value, collected, lag, str(quality or "unknown"), raw_exact
                    )
                    previous = rows_by_timestamp.get(timestamp_ms)
                    if previous is None:
                        rows_by_timestamp[timestamp_ms] = record
                    else:
                        try:
                            values_match = Decimal(previous[4]) == Decimal(raw_exact)
                        except (InvalidOperation, TypeError, ValueError):
                            values_match = previous[0] == numeric_value
                        if not values_match:
                            conflicted.add(timestamp_ms)

                # Only inspect conflict markers for the bounded candidate tail.
                # Chunk IN lists for compatibility with SQLite's variable limit.
                for offset in range(0, len(candidate_timestamps), 500):
                    batch = candidate_timestamps[offset:offset + 500]
                    if not batch:
                        continue
                    placeholders = ",".join("?" for _ in batch)
                    try:
                        conflicted.update(
                            int(row[0]) for row in conn.execute(
                                f"SELECT DISTINCT timestamp_ms FROM conflicts "
                                f"WHERE timestamp_ms IN ({placeholders})",
                                batch,
                            )
                        )
                    except sqlite3.OperationalError as exc:
                        if "no such table" not in str(exc).casefold():
                            raise
        except sqlite3.Error as exc:
            raise FormulaV4LiveError(f"Cannot read recent rows from {path.name}: {exc}") from exc

    for timestamp_ms in conflicted:
        rows_by_timestamp.pop(timestamp_ms, None)

    ordered = [
        (timestamp_ms, *rows_by_timestamp[timestamp_ms])
        for timestamp_ms in sorted(rows_by_timestamp)
    ]
    raw = ordered[-requested_limit:]
    latest_valid = ordered[-1][0] if ordered else None
    audit = _audit_timestamps(raw, conflict_count=len(conflicted), conflict_timestamps=conflicted)
    metadata = {
        "raw_count": len(rows_by_timestamp) + len(conflicted),
        "valid_count": len(raw),
        "latest_timestamp_ms": latest_stored,
        "latest_valid_timestamp_ms": latest_valid,
        "timestamp_audit": audit,
        "read_scope": "bounded_recent_tail",
    }
    return raw, metadata


def _publish_candidate_if_ready(graph: dict, artifact_id: str | None, diagnostics: dict) -> bool:
    """Atomically switch Active only after a candidate replay has usable output."""
    if not artifact_id or not (
        diagnostics.get("initial_artifact_activation_reason") == "READY_ARTIFACT_ACTIVATED"
        and diagnostics.get("initial_artifact_state_activated") is True
        and diagnostics.get("initial_artifact_applied_to_live_points") is True
        and int(diagnostics.get("seasonal_ready_points") or 0) > 0
        and diagnostics.get("model_output_last_timestamp_ms") is not None
    ):
        return False
    root = ARTIFACT_ROOT / graph["graph_id"]
    candidate_path = root / "candidate.json"
    try:
        candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    if str(candidate.get("artifact_id") or "") != str(artifact_id):
        return False
    active_path = root / "active.json"
    write_json_atomic(
        active_path,
        {"artifact_id": artifact_id, "status": "READY_FOR_REPLAY_CALIBRATION"},
    )
    # Candidate cleanup is housekeeping only; an antivirus lock must not
    # invalidate a successfully published Active pointer.
    try:
        candidate_path.unlink()
    except OSError:
        pass
    return True


def _get_model_unlocked(graph: dict):
    # Raw telemetry is an independent display layer. Read it before resolving
    # the model artifact so a missing initial baseline cannot blank the chart.
    raw, source_meta, signature = _read_raw(graph)
    if not raw:
        latest_stored = source_meta.get("latest_timestamp_ms")
        stored_age = (time.time() - int(latest_stored) / 1000.0) if latest_stored is not None else None
        return None, {
            "status": "NO_DATA",
            "data_health": "CLOCK_SKEW" if stored_age is not None and stored_age < 0 else "STALE",
            "database_latest_age_seconds": stored_age,
            "reason": "No valid V4 observations are available; inspect stored timestamp quality and source clock.",
            **source_meta,
        }, None
    try:
        artifact_id, artifact = _artifact_for(graph)
    except FormulaV4LiveError as exc:
        # Artifact corruption/mismatch must never blank independent telemetry.
        # Keep RAW visible and expose the model failure in diagnostics.
        points = _raw_only_points(raw)
        diagnostics = {
            "status": "ARTIFACT_UNAVAILABLE",
            "model_readiness": "ARTIFACT_UNAVAILABLE",
            "raw_only": True,
            "raw_points_available": len(points),
            "reason": f"Raw telemetry is available, but the Formula V4 artifact could not be loaded: {exc}",
            **source_meta,
        }
        return points, diagnostics, None
    # The versioned path is the only write target. A legacy shared cache may
    # be consulted for compatibility, but never overwritten by a candidate
    # replay while the previously active artifact is still serving.
    cache_path = _cache_path(graph["graph_id"], artifact_id or "RAW_ONLY")
    cache_read_path = cache_path
    legacy_cache_path = _cache_path(graph["graph_id"])
    if not cache_path.is_file() and legacy_cache_path.is_file():
        cache_read_path = legacy_cache_path
    fingerprint = json.dumps({
        "artifact_id": artifact_id or "RAW_ONLY",
        "engine_version": REPLAY_ENGINE_VERSION,
        "signature": signature,
        "latest": source_meta.get("latest_timestamp_ms"),
        "raw_count": source_meta.get("raw_count"),
    }, sort_keys=True)
    if cache_read_path.is_file():
        try:
            cached = json.loads(cache_read_path.read_text(encoding="utf-8"))
            if cached.get("fingerprint") == fingerprint:
                cached_points = cached.get("points", [])
                cached_diagnostics = dict(cached.get("diagnostics", {}))
                now_seconds = time.time()
                latest_valid = cached_diagnostics.get("model_output_last_timestamp_ms")
                latest_stored = source_meta.get("latest_timestamp_ms")
                valid_age = (now_seconds - int(latest_valid) / 1000.0) if latest_valid is not None else None
                stored_age = (now_seconds - int(latest_stored) / 1000.0) if latest_stored is not None else None
                freshness_age = valid_age if valid_age is not None else stored_age
                freshness_limit = max(300.0, 3.0 * float(GRID_MS) / 1000.0)
                delayed_limit = max(600.0, 6.0 * float(GRID_MS) / 1000.0)
                if freshness_age is None:
                    health = "STALE"
                elif freshness_age < 0 or (stored_age is not None and stored_age < 0):
                    health = "CLOCK_SKEW"
                elif freshness_age > delayed_limit:
                    health = "STALE"
                elif freshness_age > freshness_limit:
                    health = "DELAYED"
                else:
                    health = "FRESH"
                cached_diagnostics.update({
                    "data_health": health,
                    "latest_valid_point_age_seconds": valid_age,
                    "latest_stored_point_age_seconds": stored_age,
                    "database_latest_age_seconds": stored_age,
                    "database_latest_timestamp_ms": latest_stored,
                    "freshness_threshold_seconds": freshness_limit,
                    "delayed_threshold_seconds": delayed_limit,
                })
                return cached_points, cached_diagnostics, artifact_id
        except (OSError, ValueError, TypeError):
            pass
    if artifact_id:
        points, diagnostics = _replay(graph, artifact_id, artifact, raw, source_meta)
    else:
        points = _raw_only_points(raw)
        diagnostics = {
            "status": "BASELINE_NOT_BUILT",
            "model_readiness": "BASELINE_NOT_BUILT",
            "raw_only": True,
            "raw_points_available": len(points),
            "reason": "Raw V4 telemetry is available and displayed. Build the initial Formula V4 baseline to enable Seasonal, Near, Middle and Reference lines.",
            **source_meta,
        }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(cache_path, {
        "fingerprint": fingerprint,
        "points": points,
        "diagnostics": diagnostics,
    })
    if _publish_candidate_if_ready(graph, artifact_id, diagnostics):
        diagnostics["active_artifact_published"] = True
    else:
        diagnostics.setdefault("active_artifact_published", False)
    return points, diagnostics, artifact_id


def _get_model(graph: dict):
    graph_id = str(graph["graph_id"])
    with _MODEL_LOCKS_GUARD:
        lock = _MODEL_LOCKS.setdefault(graph_id, threading.Lock())
    with lock:
        return _get_model_unlocked(graph)


def _normalise_signature(value):
    """Convert tuple-based file signatures to their JSON-stable representation."""
    return json.loads(json.dumps(value))


def _load_compatible_replay_cache(graph: dict, artifact_id: str):
    cache_path = _cache_path(graph["graph_id"], artifact_id)
    if not cache_path.is_file():
        cache_path = _cache_path(graph["graph_id"])
    if not cache_path.is_file():
        return None
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        fingerprint = json.loads(str(cached.get("fingerprint") or "{}"))
        if (
            str(fingerprint.get("artifact_id") or "") != str(artifact_id)
            or str(fingerprint.get("engine_version") or "") != REPLAY_ENGINE_VERSION
        ):
            return None
        points = cached.get("points")
        diagnostics = cached.get("diagnostics")
        if not isinstance(points, list) or not isinstance(diagnostics, dict):
            return None
        return {
            "points": points,
            "diagnostics": diagnostics,
            "signature": fingerprint.get("signature"),
            "fingerprint": fingerprint,
        }
    except (OSError, ValueError, TypeError):
        return None


def _public_replay_job(job: dict) -> dict:
    """Expose scalar job state only; replay points remain in the disk cache."""
    return {key: value for key, value in job.items() if not key.startswith("_")}


def _run_background_model_replay(graph: dict, token: int) -> None:
    graph_id = str(graph["graph_id"])
    with _MODEL_REPLAY_JOBS_GUARD:
        current = _MODEL_REPLAY_JOBS.get(graph_id)
        if current and current.get("token") == token:
            current["status"] = "running"
            current["started_at"] = time.time()
    try:
        # _get_model writes the completed replay cache atomically. Do not retain
        # its 2,000 chart points (or the full diagnostic object) in this global
        # scheduler registry; subsequent dashboard polls load the cache file.
        _points, diagnostics, artifact_id = _get_model(graph)
        result = {
            "status": "completed",
            "artifact_id": artifact_id,
            "signature": _normalise_signature(
                diagnostics.get("hot_cold_signature") or _db_signature(_db_paths(graph_id))
            ),
            "model_readiness": diagnostics.get("model_readiness") or diagnostics.get("status"),
            "compute_seconds": diagnostics.get("compute_seconds"),
            "model_point_count": len(_points or []),
            "finished_at": time.time(),
        }
    except Exception as exc:
        result = {
            "status": "failed",
            "artifact_id": None,
            "error": f"{type(exc).__name__}: {exc}",
            "finished_at": time.time(),
        }
    with _MODEL_REPLAY_JOBS_GUARD:
        current = _MODEL_REPLAY_JOBS.get(graph_id)
        if current and current.get("token") == token:
            current.update(result)


def _schedule_background_model_replay(graph: dict, artifact_id: str, signature, *, has_cached_model: bool = False) -> dict:
    graph_id = str(graph["graph_id"])
    signature = _normalise_signature(signature)
    with _MODEL_REPLAY_JOBS_GUARD:
        current = _MODEL_REPLAY_JOBS.get(graph_id)
        if current and current.get("status") in {"running", "queued"}:
            return _public_replay_job(current)
        if (
            current
            and current.get("status") == "failed"
            and current.get("artifact_id") == artifact_id
            and current.get("requested_signature") == signature
            and time.time() - float(current.get("finished_at") or 0) < 120
        ):
            return _public_replay_job(current)
        if (
            has_cached_model
            and current
            and current.get("status") == "completed"
            and current.get("artifact_id") == artifact_id
            and time.time() - float(current.get("finished_at") or 0) < MODEL_REPLAY_REFRESH_COOLDOWN_SECONDS
        ):
            throttled = dict(current)
            throttled["status"] = "throttled"
            throttled["cooldown_seconds_remaining"] = max(
                0.0,
                MODEL_REPLAY_REFRESH_COOLDOWN_SECONDS - (time.time() - float(current.get("finished_at") or 0)),
            )
            return _public_replay_job(throttled)

        outstanding = sum(
            1 for item in _MODEL_REPLAY_JOBS.values()
            if item.get("status") in {"queued", "running"}
        )
        if outstanding >= MAX_QUEUED_MODEL_REPLAYS:
            return {
                "status": "queued_limit",
                "artifact_id": artifact_id,
                "requested_signature": signature,
                "queue_limit": MAX_QUEUED_MODEL_REPLAYS,
                "outstanding_jobs": outstanding,
            }

        token = time.monotonic_ns()
        job = {
            "token": token,
            "status": "queued",
            "artifact_id": artifact_id,
            "requested_signature": signature,
            "queued_at": time.time(),
        }
        _MODEL_REPLAY_JOBS[graph_id] = job
        try:
            # The executor runs at most MAX_CONCURRENT_MODEL_REPLAYS graph
            # replays at a time; the rest wait in a small bounded work queue.
            job["_future"] = _MODEL_REPLAY_EXECUTOR.submit(
                _run_background_model_replay, graph, token
            )
        except RuntimeError as exc:
            job.update({
                "status": "failed",
                "artifact_id": artifact_id,
                "error": f"Replay worker pool rejected the job: {exc}",
                "finished_at": time.time(),
            })
        return _public_replay_job(job)

def _get_model_for_dashboard(graph: dict):
    """Keep the published model visible while a READY candidate is replayed."""
    graph_id = str(graph["graph_id"])
    raw_artifact_id, artifact = _artifact_for(graph)
    if not raw_artifact_id or artifact is None:
        raw, source_meta = _read_recent_raw(graph, 720)
        points = _raw_only_points(raw)
        reason = (
            "No Formula V4 initial artifact is available for this graph. "
            "A legacy Baseline under data/baseline does not create a Formula V4 artifact; "
            "build the initial profile from the Formula V4 page for this graph."
        )
        diagnostics = {
            "status": "BASELINE_NOT_BUILT",
            "model_readiness": "BASELINE_NOT_BUILT",
            "raw_only": True,
            "raw_points_available": len(points),
            "artifact_quality_status": "MISSING",
            "reason": reason,
            **source_meta,
        }
        return points, diagnostics, None

    artifact_id = str(raw_artifact_id)
    active_id, _active_artifact = _active_artifact_for(graph)
    candidate_path = ARTIFACT_ROOT / graph_id / "candidate.json"
    try:
        pending_id = str(json.loads(candidate_path.read_text(encoding="utf-8")).get("artifact_id") or "")
    except (OSError, ValueError, TypeError):
        pending_id = ""
    candidate_pending = pending_id == artifact_id and active_id != artifact_id
    current_signature = _normalise_signature(_db_signature(_db_paths(graph_id)))
    artifact_quality_status = str((artifact.get("quality") or {}).get("status") or "UNKNOWN")

    cached = _load_compatible_replay_cache(graph, artifact_id)
    candidate_cache_ready = bool(
        cached is not None
        and cached.get("signature") == current_signature
        and cached.get("diagnostics", {}).get("initial_artifact_activation_reason") == "READY_ARTIFACT_ACTIVATED"
        and cached.get("diagnostics", {}).get("initial_artifact_state_activated") is True
        and cached.get("diagnostics", {}).get("initial_artifact_applied_to_live_points") is True
    )
    if candidate_pending and candidate_cache_ready:
        _publish_candidate_if_ready(graph, artifact_id, cached.get("diagnostics") or {})
        active_id, _active_artifact = _active_artifact_for(graph)
        candidate_pending = pending_id == artifact_id and active_id != artifact_id

    previous_active_cache = (
        _load_compatible_replay_cache(graph, active_id)
        if candidate_pending and active_id else None
    )
    candidate_cache_usable = cached is not None and (not candidate_pending or candidate_cache_ready)
    cache_is_fresh = bool(candidate_cache_usable and cached.get("signature") == current_signature)
    candidate_failed_at_current_snapshot = bool(
        candidate_pending and cached is not None
        and cached.get("signature") == current_signature
        and not candidate_cache_ready
    )

    job = None
    if not cache_is_fresh and not candidate_failed_at_current_snapshot:
        job = _schedule_background_model_replay(
            graph, artifact_id, current_signature,
            has_cached_model=candidate_cache_usable,
        )

    if candidate_cache_usable and cached is not None:
        diagnostics = dict(cached.get("diagnostics") or {})
        diagnostics["artifact_quality_status"] = artifact_quality_status
        diagnostics["replay_refresh_status"] = "CURRENT" if cache_is_fresh else str((job or {}).get("status") or "RUNNING").upper()
        if not cache_is_fresh:
            diagnostics["replay_refresh_note"] = (
                "The last completed Formula V4 model remains visible while the newest raw data is replayed."
            )
            if job and job.get("status") == "failed":
                diagnostics["replay_error"] = str(job.get("error") or "Unknown Formula V4 replay error.")
        return list(cached.get("points") or []), diagnostics, artifact_id

    if previous_active_cache is not None:
        diagnostics = dict(previous_active_cache.get("diagnostics") or {})
        diagnostics["pending_candidate_artifact_id"] = artifact_id
        diagnostics["candidate_replay_status"] = (
            "FAILED_VALIDATION" if candidate_failed_at_current_snapshot
            else str((job or {}).get("status") or "RUNNING").upper()
        )
        diagnostics["replay_refresh_note"] = (
            "The previous published Formula V4 model remains visible while the READY candidate is replayed. "
            "Active changes only after the candidate cache is fully written and validated."
        )
        if job and job.get("status") == "failed":
            diagnostics["candidate_replay_error"] = str(job.get("error") or "Unknown Formula V4 replay error.")
        return list(previous_active_cache.get("points") or []), diagnostics, active_id

    raw, source_meta = _read_recent_raw(graph, 720)
    points = _raw_only_points(raw)
    diagnostics = {
        "status": "MODEL_REPLAYING",
        "model_readiness": "REPLAYING",
        "raw_only": True,
        "raw_points_available": len(points),
        "artifact_quality_status": artifact_quality_status,
        "pending_candidate_artifact_id": artifact_id if candidate_pending else None,
        "replay_refresh_status": str((job or {}).get("status") or "RUNNING").upper(),
        "reason": (
            "The Formula V4 artifact is present. Causal replay is running in the background; "
            "raw telemetry remains visible until a completed model cache is published."
        ),
        **source_meta,
    }
    if job and job.get("status") == "queued_limit":
        diagnostics["reason"] = (
            "The Formula V4 replay queue is full. Raw data remains visible and the graph will be reconsidered on a later refresh."
        )
    if job and job.get("status") == "failed":
        diagnostics["status"] = "MODEL_ERROR"
        diagnostics["model_readiness"] = "MODEL_ERROR"
        diagnostics["replay_error"] = job.get("error")
        diagnostics["reason"] = "Formula V4 background replay failed: " + str(job.get("error") or "unknown error")
    return points, diagnostics, artifact_id



def _select_requested_window(model_points, requested_timestamps, margin_ms=15 * 60 * 1000):
    """Select V4 observations by the requested chart time window, not exact timestamp equality.

    The legacy dashboard collector and the independent V4 collector can observe
    the same source at different instants. Their raw timestamps must stay intact;
    a bounded window lets the SVG overlay render both timelines without snapping
    or interpolating either source.
    """
    timestamps = set()
    for value in requested_timestamps:
        try:
            timestamp_ms = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if timestamp_ms > 0:
            timestamps.add(timestamp_ms)
    if not timestamps:
        return [], 0
    margin = max(0, int(margin_ms))
    start_ms = min(timestamps) - margin
    end_ms = max(timestamps) + margin
    selected = [
        point for point in model_points
        if start_ms <= int(point.get("source_timestamp_ms", point.get("timestamp_ms", 0))) <= end_ms
    ]
    requested = set(timestamps)
    exact_matches = sum(
        1 for point in selected
        if int(point.get("source_timestamp_ms", point.get("timestamp_ms", 0))) in requested
    )
    return selected, exact_matches



def handle_get(handler, path, parsed):
    """Serve recent raw telemetry independently of the expensive Formula V4 replay."""
    if path not in {"/api/baseline-v4/raw", "/api/forecast/live"}:
        return False
    try:
        query = parse_qs(parsed.query)
        requested_ids = query.get("series_id") or []
        limit_raw = (query.get("limit") or ["180"])[0]
        limit = max(1, min(720, int(limit_raw)))
        registry = _registry()
        if not requested_ids:
            requested_ids = list(registry)
        requested_ids = list(dict.fromkeys(str(value).strip() for value in requested_ids if str(value).strip()))
        if not requested_ids or len(requested_ids) > 200:
            raise FormulaV4LiveError("Provide between 1 and 200 registered series_id values.")
        response = {}
        for series_id in requested_ids:
            graph = registry.get(series_id)
            if graph is None:
                response[series_id] = {
                    "status": "NOT_IN_V4_REGISTRY",
                    "reason": "This signal is not registered in the Formula V4 graph registry.",
                    "points": [],
                }
                continue
            try:
                raw, source_meta = _read_recent_raw(graph, limit)
                points = _raw_only_points(raw)
                audit = source_meta.get("timestamp_audit") or {}
                response[series_id] = {
                    "status": "RAW_READY" if points else "NO_DATA",
                    "reason": None if points else "No valid raw observations are stored for this graph.",
                    "matched_points": len(points),
                    "latest_timestamp_ms": source_meta.get("latest_timestamp_ms"),
                    "latest_valid_timestamp_ms": source_meta.get("latest_valid_timestamp_ms"),
                    "diagnostics": {
                        "raw_count": source_meta.get("raw_count", 0),
                        "valid_count": source_meta.get("valid_count", 0),
                        "median_interval_seconds": audit.get("median_interval_seconds"),
                        "expected_phase_ms": audit.get("expected_phase_ms"),
                        "observed_phase_ms": audit.get("observed_phase_ms"),
                        "phase_conformity_ratio": audit.get("phase_conformity_ratio"),
                        "gap_count": audit.get("gap_count"),
                        "off_phase_count": audit.get("off_phase_count"),
                        "source_lag_p50_seconds": audit.get("source_lag_p50_seconds"),
                        "source_lag_p95_seconds": audit.get("source_lag_p95_seconds"),
                    },
                    "points": points,
                }
            except Exception as exc:
                response[series_id] = {
                    "status": "RAW_READ_ERROR",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "points": [],
                }
        handler.send_json(200, {"ok": True, "items": response, "point_limit_per_series": limit})
    except (FormulaV4LiveError, ValueError, TypeError, OSError) as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
    return True
def _weekly_slot_for_timestamp(timestamp_ms: int) -> int:
    local = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).astimezone(TZ)
    return local.weekday() * 720 + local.hour * 30 + local.minute // 2


def _static_artifact_overlay(graph: dict, requested_timestamps: list[int]):
    """Map the saved historical profile onto live source points without replay."""
    started = time.perf_counter()
    artifact_id, artifact = _artifact_for(graph)
    raw_limit = max(1, min(720, max(180, len(requested_timestamps))))
    raw, source_meta = _read_recent_raw(graph, raw_limit)
    if not artifact_id or artifact is None:
        return _raw_only_points(raw), {
            "status": "BASELINE_NOT_BUILT",
            "model_readiness": "BASELINE_NOT_BUILT",
            "raw_only": True,
            "overlay_mode": "NO_ARTIFACT",
            "reason": "No READY Formula V4 historical artifact is available. Build the baseline once, then live points will use its saved weekly profile.",
            **source_meta,
        }, None

    artifact_source = artifact.get("source") or {}
    seasonal = artifact.get("seasonal") or {}
    weekly_slots = seasonal.get("weekly_slots")
    legacy_slots = seasonal.get("slots") or {}
    uses_weekly_profile = isinstance(weekly_slots, dict) and bool(weekly_slots)
    profile_slots = weekly_slots if uses_weekly_profile else legacy_slots
    try:
        origin = Decimal(str(artifact_source.get("analysis_value_origin_raw") or "0"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise FormulaV4LiveError("The saved baseline contains an invalid exact-value origin.") from exc
    if not origin.is_finite():
        raise FormulaV4LiveError("The saved baseline exact-value origin is not finite.")

    requested = set(requested_timestamps)
    selected_raw = [row for row in raw if int(row[0]) in requested]
    points = []
    matched = 0
    for row in selected_raw:
        timestamp_ms, source_value, collected_at, source_lag, quality, raw_exact = row
        timestamp_ms = int(timestamp_ms)
        profile_key = (
            _weekly_slot_for_timestamp(timestamp_ms)
            if uses_weekly_profile
            else _slot(timestamp_ms)
        )
        profile = profile_slots.get(str(profile_key))
        actual_raw = float(Decimal(str(raw_exact)))
        point = {
            "timestamp_ms": timestamp_ms,
            "source_timestamp_ms": timestamp_ms,
            "receive_timestamp_utc": collected_at,
            "source_lag_seconds": source_lag,
            "actual_raw": actual_raw,
            "actual_raw_exact": str(raw_exact),
            "quality": str(quality or "unknown"),
            "transform": "none",
            "seasonal_source": "saved_weekly_artifact" if uses_weekly_profile else "saved_legacy_daily_artifact",
            "seasonal_base": None,
            "seasonal_sigma_mad": None,
            "seasonal_inner_low": None,
            "seasonal_inner_high": None,
            "seasonal_outer_low": None,
            "seasonal_outer_high": None,
            "near_expected": None,
            "near_sigma": None,
            "near_inner_lower": None,
            "near_inner_upper": None,
            "status": "NO_PROFILE_SLOT",
        }
        if isinstance(profile, dict):
            try:
                base_offset = Decimal(str(profile.get("seasonal_base_raw")))
                base_decimal = origin + base_offset
                sigma_value = profile.get("sigma_mad_raw")
                if sigma_value is None:
                    mad_value = profile.get("mad_raw")
                    sigma_value = (1.4826 * float(mad_value)) if mad_value is not None else None
                sigma = float(sigma_value) if sigma_value is not None else None
                baseline = float(base_decimal)
                if math.isfinite(baseline) and (sigma is None or (math.isfinite(sigma) and sigma >= 0)):
                    low = baseline - sigma if sigma is not None else None
                    high = baseline + sigma if sigma is not None else None
                    point.update({
                        "seasonal_base": baseline,
                        "seasonal_sigma_mad": sigma,
                        "seasonal_inner_low": low,
                        "seasonal_inner_high": high,
                        "seasonal_outer_low": low,
                        "seasonal_outer_high": high,
                        "near_expected": baseline,
                        "near_sigma": sigma,
                        "near_inner_lower": low,
                        "near_inner_upper": high,
                        "status": "READY",
                    })
                    matched += 1
            except (InvalidOperation, TypeError, ValueError, OverflowError):
                point["status"] = "INVALID_PROFILE_SLOT"
        points.append(point)

    latest_timestamp = source_meta.get("latest_valid_timestamp_ms")
    now_ms = int(time.time() * 1000)
    latest_age = ((now_ms - int(latest_timestamp)) / 1000.0) if latest_timestamp else None
    median_interval = (source_meta.get("timestamp_audit") or {}).get("median_interval_seconds")
    fresh_limit = max(300.0, 3.0 * float(median_interval or 120.0))
    delayed_limit = max(600.0, 6.0 * float(median_interval or 120.0))
    if latest_age is None:
        data_health = "UNKNOWN"
    elif latest_age < 0:
        data_health = "CLOCK_SKEW"
    elif latest_age <= fresh_limit:
        data_health = "FRESH"
    elif latest_age <= delayed_limit:
        data_health = "DELAYED"
    else:
        data_health = "STALE"

    diagnostics = {
        "status": "STATIC_ARTIFACT_OVERLAY",
        "model_readiness": "STATIC_WEEKLY_PROFILE_READY" if uses_weekly_profile else "STATIC_LEGACY_PROFILE",
        "raw_only": False,
        "overlay_mode": "STATIC_WEEKLY_ARTIFACT" if uses_weekly_profile else "STATIC_LEGACY_DAILY_ARTIFACT",
        "artifact_quality_status": (artifact.get("quality") or {}).get("status"),
        "artifact_created_at_utc": artifact.get("created_at_utc"),
        "artifact_cutoff_timestamp_ms": artifact_source.get("artifact_cutoff_timestamp_ms"),
        "artifact_history_days": artifact_source.get("history_days_used"),
        "weekly_profile_slots": len(weekly_slots or {}),
        "weekly_profile_coverage": seasonal.get("weekly_slot_coverage"),
        "profile_slot_coverage": seasonal.get("weekly_slot_coverage") if uses_weekly_profile else seasonal.get("slot_coverage"),
        "matched_profile_points": matched,
        "requested_profile_points": len(selected_raw),
        "replay_refresh_status": "NOT_REQUIRED",
        "replay_refresh_note": "Live points use the saved historical profile directly. No history replay or recalibration runs during dashboard refresh.",
        "compute_seconds": round(time.perf_counter() - started, 6),
        "data_health": data_health,
        "latest_valid_point_age_seconds": latest_age,
        **source_meta,
    }
    return points, diagnostics, artifact_id


def handle_post(handler, path, parsed):
    if path != "/api/baseline-v4/live":
        return False
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > 2_000_000:
            raise FormulaV4LiveError("Invalid request size.")
        body = json.loads(handler.rfile.read(length).decode("utf-8"))
        requested = body.get("series_timestamps")
        if not isinstance(requested, dict) or not requested:
            raise FormulaV4LiveError("series_timestamps must be a non-empty object.")
        if len(requested) > 200:
            raise FormulaV4LiveError("An overlay request may contain at most 200 graphs.")
        registry = _registry()
        response = {}
        for series_id, raw_timestamps in requested.items():
            graph = registry.get(str(series_id))
            if not graph:
                response[str(series_id)] = {
                    "status": "NOT_IN_V4_REGISTRY",
                    "reason": "This live signal is not registered in the Formula V4 graph registry.",
                    "points": [],
                }
                continue
            if not isinstance(raw_timestamps, list):
                response[series_id] = {
                    "status": "INVALID_REQUEST",
                    "points": [],
                    "reason": "Timestamp list is invalid.",
                }
                continue
            timestamps = sorted({
                int(value)
                for value in raw_timestamps
                if not isinstance(value, bool)
                and str(value).isdigit()
                and 0 < int(value) <= 9_007_199_254_740_991
            })
            if len(timestamps) > 720:
                timestamps = timestamps[-720:]
            try:
                points, diagnostics, artifact_id = _static_artifact_overlay(graph, timestamps)
                matched_points = [point for point in points if point.get("status") == "READY"]
                if not artifact_id:
                    status = "BASELINE_NOT_BUILT"
                    reason = diagnostics.get("reason")
                elif not matched_points:
                    status = "NO_MATCHING_PROFILE_SLOT"
                    reason = "The saved artifact has no supported weekly profile slot for the requested live samples."
                else:
                    status = "READY"
                    reason = None
                response[series_id] = {
                    "status": status,
                    "reason": reason,
                    "artifact_id": artifact_id,
                    "matched_points": len(matched_points),
                    "exact_timestamp_matches": len(matched_points),
                    "time_alignment": "source_timestamp_weekday_slot",
                    "diagnostics": diagnostics,
                    "points": points,
                }
            except Exception as exc:
                response[series_id] = {
                    "status": "OVERLAY_ERROR",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "points": [],
                }
        handler.send_json(200, {
            "ok": True,
            "mode": "static_historical_artifact_overlay",
            "replay_required": False,
            "items": response,
        })
    except (FormulaV4LiveError, ValueError, TypeError, json.JSONDecodeError, OSError) as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
    return True

