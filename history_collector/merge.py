"""Safe, immutable merge operations for completed History Collector runs.

The merger consumes only committed CSV + metadata artifacts. It never contacts
Grafana and never edits source runs. Exact duplicates are collapsed; near-time
collisions are retained and reported rather than silently changing measurements.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .storage import write_json_atomic

_RUN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CSV_FIELDS = ["timestamp_ms", "value", "timestamp_utc", "timestamp_local", "series_name"]


class HistoryMergeError(ValueError):
    """A user-safe validation or merge failure."""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HistoryMergeError(f"Cannot read metadata {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise HistoryMergeError(f"Metadata {path.name} must contain a JSON object.")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()



def _requested_grid_bounds(source_metadata: list[dict[str, Any]], timezone_name: str,
                           interval_ms: int, phase_ms: int) -> tuple[int | None, int | None]:
    """Resolve the union of source request ranges to inclusive canonical grid slots."""
    try:
        from .config import resolve_timezone
        tz = resolve_timezone(timezone_name)
        bounds = []
        for metadata in source_metadata:
            ranges = (metadata.get("range") or {}).get("source_ranges") or [metadata.get("range") or {}]
            for item in ranges:
                start_raw, end_raw = item.get("start_local"), item.get("end_local")
                if not start_raw or not end_raw:
                    continue
                start_dt, end_dt = datetime.fromisoformat(str(start_raw)), datetime.fromisoformat(str(end_raw))
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=tz)
                if end_dt.tzinfo is None:
                    end_dt = end_dt.replace(tzinfo=tz)
                start_ms, end_ms = int(start_dt.timestamp()*1000), int(end_dt.timestamp()*1000)
                if end_ms < start_ms:
                    continue
                first_slot = phase_ms + math.ceil((start_ms-phase_ms)/interval_ms)*interval_ms
                last_slot = phase_ms + math.floor((end_ms-phase_ms)/interval_ms)*interval_ms
                if last_slot >= first_slot:
                    bounds.append((int(first_slot), int(last_slot)))
        if not bounds:
            return None, None
        return min(x[0] for x in bounds), max(x[1] for x in bounds)
    except Exception:
        # Do not turn a quality-reporting limitation into a merge failure.
        return None, None


def _grid_coverage_audit(timestamps: list[int], interval_ms: int = 120_000,
                         phase_ms: int = 60_000, expected_start_ms: int | None = None,
                         expected_end_ms: int | None = None) -> dict[str, Any]:
    """Audit canonical slots; off-grid rows never inflate observed coverage."""
    interval_ms = int(interval_ms)
    if interval_ms <= 0:
        raise ValueError("interval_ms must be positive")
    phase_ms = int(phase_ms)
    requested_range = expected_start_ms is not None and expected_end_ms is not None

    observed_slot_set: set[int] = set()
    off_grid = 0
    for raw_timestamp in timestamps:
        timestamp = int(raw_timestamp)
        offset = timestamp - phase_ms
        lower_index, remainder = divmod(offset, interval_ms)
        nearest_index = lower_index + (1 if remainder * 2 >= interval_ms else 0)
        nearest_slot = phase_ms + nearest_index * interval_ms
        if abs(timestamp - nearest_slot) <= 5_000:
            observed_slot_set.add(int(nearest_slot))
        else:
            off_grid += 1

    candidate_slots = sorted(observed_slot_set)
    if requested_range:
        first = int(expected_start_ms)
        last = int(expected_end_ms)
    elif candidate_slots:
        first, last = candidate_slots[0], candidate_slots[-1]
    else:
        return {
            "expected_slots": 0, "observed_grid_slots": 0, "missing_grid_slots": 0,
            "coverage_ratio": 0.0, "off_grid_rows": int(off_grid),
            "largest_gap_slots": 0, "gap_count": 0, "gap_ranges": [],
            "gap_ranges_truncated": False, "requested_range_audit": False,
            "data_first_slot_ms": None, "data_last_slot_ms": None,
            "expected_start_slot_ms": None, "expected_end_slot_ms": None,
        }

    expected = max(0, ((last - first) // interval_ms) + 1) if last >= first else 0
    observed_slots = [slot for slot in candidate_slots if first <= slot <= last]
    gaps: list[dict[str, Any]] = []
    if expected and not observed_slots:
        gaps.append({
            "after_timestamp_ms": None,
            "before_timestamp_ms": None,
            "missing_slots": int(expected),
        })
    elif expected:
        if observed_slots[0] > first:
            gaps.append({
                "after_timestamp_ms": None,
                "before_timestamp_ms": observed_slots[0],
                "missing_slots": int((observed_slots[0] - first) // interval_ms),
            })
        for left, right in zip(observed_slots, observed_slots[1:]):
            missing = max(0, (right - left) // interval_ms - 1)
            if missing:
                gaps.append({
                    "after_timestamp_ms": left,
                    "before_timestamp_ms": right,
                    "missing_slots": int(missing),
                })
        if observed_slots[-1] < last:
            gaps.append({
                "after_timestamp_ms": observed_slots[-1],
                "before_timestamp_ms": None,
                "missing_slots": int((last - observed_slots[-1]) // interval_ms),
            })

    observed = len(observed_slots)
    missing = max(0, expected - observed)
    return {
        "expected_slots": int(expected),
        "observed_grid_slots": int(observed),
        "missing_grid_slots": int(missing),
        "coverage_ratio": round(min(1.0, observed / expected), 6) if expected else 0.0,
        "off_grid_rows": int(off_grid),
        "largest_gap_slots": int(max((gap["missing_slots"] for gap in gaps), default=0)),
        "gap_count": len(gaps),
        "gap_ranges": gaps[:100],
        "gap_ranges_truncated": len(gaps) > 100,
        "requested_range_audit": bool(requested_range),
        "data_first_slot_ms": int(candidate_slots[0]) if candidate_slots else None,
        "data_last_slot_ms": int(candidate_slots[-1]) if candidate_slots else None,
        "expected_start_slot_ms": int(first),
        "expected_end_slot_ms": int(last),
    }


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    write_json_atomic(path, payload)


def _safe_run(root: Path, date: str, run_id: str) -> Path:
    if not _DATE_RE.fullmatch(str(date)) or not _RUN_RE.fullmatch(str(run_id)):
        raise HistoryMergeError("Invalid History date or run identifier.")
    try:
        if datetime.strptime(date, "%Y-%m-%d").date().isoformat() != date:
            raise ValueError
    except ValueError as exc:
        raise HistoryMergeError("Invalid calendar date.") from exc
    base = root.resolve()
    day = (base / date).resolve()
    run = (day / run_id).resolve()
    if day.parent != base or run.parent != day:
        raise HistoryMergeError("History path escapes the configured storage root.")
    if not run.is_dir() or not (run / "collection_manifest.json").is_file():
        raise HistoryMergeError(f"History run {date}/{run_id} does not exist or has no manifest.")
    return run


def _load_source(run_dir: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    manifest = _read_json(run_dir / "collection_manifest.json")
    if manifest.get("status") in {"starting", "running", "stopping"}:
        raise HistoryMergeError(f"History {run_dir.name} is still active.")
    panels: dict[str, dict[str, Any]] = {}
    for panel in manifest.get("panels") or []:
        if not isinstance(panel, dict) or panel.get("status") != "downloaded":
            continue
        name = str(panel.get("panel_file") or "").strip()
        if not name or Path(name).name != name:
            raise HistoryMergeError("Downloaded panel has an invalid panel_file identity.")
        csv_path = None
        recorded_csv = panel.get("csv")
        if isinstance(recorded_csv, str) and recorded_csv.strip():
            candidate = Path(recorded_csv).expanduser()
            if not candidate.is_absolute():
                candidate = run_dir / candidate
            candidate = candidate.resolve()
            try:
                candidate.relative_to(run_dir.resolve())
            except ValueError:
                raise HistoryMergeError(f"Recorded CSV path for {name} escapes its History folder.")
            if candidate.is_file():
                csv_path = candidate
        if csv_path is None:
            # Portable fallback for older manifests or moved History folders.
            candidates = list(run_dir.glob(f"**/{Path(name).stem}__rawv*.csv"))
            if len(candidates) != 1:
                raise HistoryMergeError(
                    f"Expected exactly one CSV for downloaded panel {name}; found {len(candidates)}."
                )
            csv_path = candidates[0].resolve()
        folder = csv_path.parent.relative_to(run_dir.resolve()).as_posix()
        if not folder or folder.startswith(".."):
            raise HistoryMergeError(f"Invalid panel folder for {name}.")
        metadata_path = csv_path.with_name(csv_path.stem + ".metadata.json")
        try:
            metadata_path.resolve().relative_to(run_dir.resolve())
        except ValueError as exc:
            raise HistoryMergeError(f"Metadata sidecar for {name} escapes its History folder.") from exc
        if not metadata_path.is_file():
            raise HistoryMergeError(f"Missing metadata sidecar for {csv_path.relative_to(run_dir)}.")
        metadata = _read_json(metadata_path)
        if metadata.get("content_sha256") != _sha256(csv_path):
            raise HistoryMergeError(f"CSV checksum mismatch: {csv_path.relative_to(run_dir)}.")
        if metadata.get("csv_file") != csv_path.name:
            raise HistoryMergeError(f"Metadata filename mismatch: {metadata_path.name}.")
        if metadata.get("panel_file") != name:
            raise HistoryMergeError(f"Panel identity mismatch in {metadata_path.name}.")
        if name in panels:
            raise HistoryMergeError(f"Duplicate panel identity {name!r} inside one History.")
        panels[name] = {
            "panel": panel,
            "metadata": metadata,
            "csv_path": csv_path,
            "metadata_path": metadata_path,
            "folder": folder,
        }
    return manifest, panels


def inspect_history(root: Path, date: str, run_id: str) -> dict[str, Any]:
    run_dir = _safe_run(root, date, run_id)
    manifest, panels = _load_source(run_dir)
    items = []
    for name, item in sorted(panels.items(), key=lambda pair: pair[0].casefold()):
        meta = item["metadata"]
        items.append({
            "panel_file": name,
            "panel_title": (item["panel"].get("panel_title") or name),
            "series_id": (item["panel"].get("series_id") or (meta.get("panel_context") or {}).get("series_id")),
            "rows": int(meta.get("row_count") or 0),
            "data_start_utc": datetime.fromtimestamp(int(meta.get("first_timestamp_ms")) / 1000, timezone.utc).isoformat() if meta.get("first_timestamp_ms") is not None else None,
            "data_end_utc": datetime.fromtimestamp(int(meta.get("last_timestamp_ms")) / 1000, timezone.utc).isoformat() if meta.get("last_timestamp_ms") is not None else None,
            "range": meta.get("range") or {},
            "csv_file": item["csv_path"].name,
            "content_sha256": meta.get("content_sha256"),
            "source_interval_seconds": (meta.get("panel_context") or {}).get("source_interval_seconds"),
            "merge": meta.get("merge") or {},
        })
    return {"date": date, "run_id": run_id, "manifest": manifest, "panels": items}


def merge_histories(root: Path, date_a: str, run_a: str, date_b: str, run_b: str, name: str) -> dict[str, Any]:
    if (date_a, run_a) == (date_b, run_b):
        raise HistoryMergeError("Select two different History runs.")
    clean_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name).strip()).strip("._-")
    if not clean_name or len(clean_name) > 64:
        raise HistoryMergeError("Merged History name must be 1–64 characters (letters, numbers, dot, dash, underscore).")
    source_a = _safe_run(root, date_a, run_a)
    source_b = _safe_run(root, date_b, run_b)
    manifest_a, panels_a = _load_source(source_a)
    manifest_b, panels_b = _load_source(source_b)
    allowed_statuses = {"completed", "completed_with_errors"}
    if manifest_a.get("status") not in allowed_statuses or manifest_b.get("status") not in allowed_statuses:
        raise HistoryMergeError("Only completed Histories (including completed-with-errors or prior merged Histories) can be merged.")
    if not panels_a or not panels_b:
        empty_source = "first" if not panels_a else "second"
        raise HistoryMergeError(
            f"The {empty_source} selected History contains no verified downloadable CSV; "
            "both source Histories must contribute data."
        )
    timezone_a = str((manifest_a.get("requested_range") or {}).get("timezone") or "").strip()
    timezone_b = str((manifest_b.get("requested_range") or {}).get("timezone") or "").strip()
    if timezone_a and timezone_b and timezone_a != timezone_b:
        raise HistoryMergeError(
            f"History timezones differ ({timezone_a} vs {timezone_b}); normalize the source Histories before merging."
        )
    common = set(panels_a) & set(panels_b)
    for panel_name in common:
        left, right = panels_a[panel_name], panels_b[panel_name]
        lm, rm = left["metadata"], right["metadata"]
        lp, rp = left["panel"], right["panel"]
        if not re.fullmatch(r"[0-9a-fA-F]{64}", str(lm.get("panel_sha256") or "")) or lm.get("panel_sha256") != rm.get("panel_sha256"):
            raise HistoryMergeError(f"Query definition fingerprint is missing or changed between sources for {panel_name}; refusing to merge incompatible data.")
        lctx, rctx = lm.get("panel_context") or {}, rm.get("panel_context") or {}
        if str(lctx.get("series_id") or lp.get("series_id") or "") != str(rctx.get("series_id") or rp.get("series_id") or ""):
            raise HistoryMergeError(f"Series identity differs between sources for {panel_name}.")
        if left["folder"].casefold() != right["folder"].casefold():
            raise HistoryMergeError(f"Storage folder differs between sources for {panel_name}.")
        # request_sql_sha256 hashes the range-expanded SQL sent to Grafana;
        # it is expected to differ between collection windows. The immutable
        # panel_sha256 above fingerprints the canonical query definition.
    tz_name = (
        (manifest_a.get("requested_range") or {}).get("timezone")
        or (manifest_b.get("requested_range") or {}).get("timezone")
        or "Asia/Tehran"
    )
    try:
        from .config import resolve_timezone
        local_timezone = resolve_timezone(tz_name)
    except Exception as exc:
        raise HistoryMergeError(f"Configured History timezone {tz_name!r} is unavailable: {exc}") from exc
    now = datetime.now(local_timezone)
    date_token = now.strftime("%Y-%m-%d")
    run_id = now.strftime("%H%M%S") + "_merge_" + uuid.uuid4().hex[:8]
    output = (root / date_token / run_id).resolve()
    if output.parent.parent != root.resolve() or output.exists():
        raise HistoryMergeError("Could not allocate a unique output History directory.")
    output.mkdir(parents=True, exist_ok=False)
    panel_records: list[dict[str, Any]] = []
    total_rows = 0
    try:
        for panel_name in sorted(set(panels_a) | set(panels_b), key=str.casefold):
            sources = [p for p in (panels_a.get(panel_name), panels_b.get(panel_name)) if p]
            template = sources[0]
            folder = template["folder"]
            destination = output / folder
            destination.mkdir(parents=True, exist_ok=True)
            # Keep the established filename contract; use full source bounds.
            starts = [int(s["metadata"]["first_timestamp_ms"]) for s in sources]
            ends = [int(s["metadata"]["last_timestamp_ms"]) for s in sources]
            start_dt = datetime.fromtimestamp(min(starts) / 1000, timezone.utc)
            end_dt = datetime.fromtimestamp(max(ends) / 1000, timezone.utc)
            stem = f"{Path(panel_name).stem}__rawv2__{start_dt.strftime('%Y%m%dT%H%M%S')}__{end_dt.strftime('%Y%m%dT%H%M%S')}"
            csv_path = destination / f"{stem}.csv"
            metadata_path = destination / f"{stem}.metadata.json"
            by_timestamp: dict[tuple[str, int], dict[str, str]] = {}
            exact_duplicates = 0
            jitter_duplicates = 0
            conflicting_exact = 0
            near_collisions = 0
            all_rows = 0
            source_coverage_records = []
            for source in sources:
                source_rows = 0
                source_first_ts = None
                source_last_ts = None
                previous_source_ts = None
                source_timestamps = []
                with source["csv_path"].open("r", encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    if reader.fieldnames is None or not set(_CSV_FIELDS).issubset(set(reader.fieldnames)):
                        raise HistoryMergeError(f"Unsupported CSV schema in {source['csv_path'].name}.")
                    for row in reader:
                        try:
                            ts = int(row["timestamp_ms"])
                        except (TypeError, ValueError) as exc:
                            raise HistoryMergeError(f"Invalid timestamp in {source['csv_path'].name}.") from exc
                        raw_value = row.get("value")
                        try:
                            numeric_value = float(raw_value)
                        except (TypeError, ValueError, OverflowError) as exc:
                            raise HistoryMergeError(f"Non-numeric value in {source['csv_path'].name}.") from exc
                        if ts < 0 or not math.isfinite(numeric_value):
                            raise HistoryMergeError(f"Invalid timestamp or non-finite value in {source['csv_path'].name}.")
                        if previous_source_ts is not None and ts < previous_source_ts:
                            raise HistoryMergeError(f"Timestamps are not sorted in {source['csv_path'].name}.")
                        previous_source_ts = ts
                        source_first_ts = ts if source_first_ts is None else source_first_ts
                        source_last_ts = ts
                        source_timestamps.append(ts)
                        source_rows += 1
                        all_rows += 1
                        normalized = {field: str(row.get(field) or "") for field in _CSV_FIELDS}
                        # History samples are expected on the established 120-second
                        # grid at epoch modulo 120000 == 60000. Treat a <=5s offset
                        # from that exact grid point as clock jitter for duplicate
                        # matching only; keep the original timestamp in the CSV.
                        grid_slot = 60000 + round((ts - 60000) / 120000) * 120000
                        if abs(ts - grid_slot) <= 5000:
                            key = ("slot", int(grid_slot))
                        else:
                            key = ("exact", ts)
                        previous = by_timestamp.get(key)
                        if previous is None:
                            by_timestamp[key] = normalized
                        elif previous["value"] == normalized["value"] and previous["series_name"] == normalized["series_name"]:
                            if previous["timestamp_ms"] == normalized["timestamp_ms"]:
                                exact_duplicates += 1
                            else:
                                jitter_duplicates += 1
                                # Prefer the sample exactly on the canonical grid;
                                # otherwise retain the earliest original timestamp.
                                previous_offset = abs(int(previous["timestamp_ms"]) - grid_slot)
                                current_offset = abs(ts - grid_slot)
                                if current_offset < previous_offset or (current_offset == previous_offset and ts < int(previous["timestamp_ms"])):
                                    by_timestamp[key] = normalized
                        else:
                            conflicting_exact += 1
                            raise HistoryMergeError(
                                f"Conflicting values in the same 120-second sample slot for {panel_name} "
                                f"(source timestamps {previous['timestamp_ms']} and {ts}). "
                                "The merge was stopped to avoid silently choosing one measurement."
                            )
                expected_rows = source["metadata"].get("row_count")
                if not source_rows or isinstance(expected_rows, bool) or not isinstance(expected_rows, int) or source_rows != expected_rows:
                    raise HistoryMergeError(
                        f"CSV row count does not match its metadata for {source['csv_path'].name} "
                        f"(CSV={source_rows}, metadata={expected_rows!r})."
                    )
                if source_first_ts != source["metadata"].get("first_timestamp_ms") or source_last_ts != source["metadata"].get("last_timestamp_ms"):
                    raise HistoryMergeError(f"CSV time boundaries do not match metadata for {source['csv_path'].name}.")
                src_start, src_end = _requested_grid_bounds([source["metadata"]], tz_name, 120000, 60000)
                source_coverage_records.append({"source_csv": source["csv_path"].name, "coverage_audit": _grid_coverage_audit(source_timestamps, expected_start_ms=src_start, expected_end_ms=src_end)})
            rows_by_timestamp = sorted(
                by_timestamp.values(), key=lambda item: int(item["timestamp_ms"])
            )
            timestamps = [int(row["timestamp_ms"]) for row in rows_by_timestamp]
            # Count close observations outside the canonical slot matching rule.
            for previous, current in zip(timestamps, timestamps[1:]):
                if 0 < current - previous <= 5000:
                    near_collisions += 1
            with csv_path.open("x", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=_CSV_FIELDS, extrasaction="ignore")
                writer.writeheader()
                for row in rows_by_timestamp:
                    writer.writerow(row)
                stream.flush()
                os.fsync(stream.fileno())
            digest = _sha256(csv_path)
            if not timestamps:
                raise HistoryMergeError(f"No valid data rows found for {panel_name}.")
            first_ts, last_ts = timestamps[0], timestamps[-1]
            requested_start, requested_end = _requested_grid_bounds([s["metadata"] for s in sources], tz_name, 120000, 60000)
            coverage_audit = _grid_coverage_audit(timestamps, expected_start_ms=requested_start, expected_end_ms=requested_end)
            panel_warnings = []
            if not coverage_audit.get("requested_range_audit"):
                panel_warnings.append("Requested-range coverage could not be resolved from source metadata; coverage is limited to observed data boundaries.")
            if len(sources) == 1:
                missing_source = "second" if panel_name in panels_a else "first"
                panel_warnings.append(f"Panel exists in only one selected History; {missing_source} source has no panel data.")
            if coverage_audit["coverage_ratio"] < 0.95:
                panel_warnings.append("Merged timestamp-grid coverage is below 95% (" + format(coverage_audit["coverage_ratio"], ".1%") + ").")
            for source_audit in source_coverage_records:
                audit = source_audit.get("coverage_audit") or {}
                if audit.get("requested_range_audit") and audit.get("coverage_ratio", 1.0) < 0.95:
                    panel_warnings.append("Source " + str(source_audit.get("source_csv")) + " has requested-range coverage below 95% (" + format(audit["coverage_ratio"], ".1%") + ").")
            if coverage_audit["off_grid_rows"]:
                panel_warnings.append(str(coverage_audit["off_grid_rows"]) + " rows are outside the 5-second grid-jitter tolerance.")
            base_meta = template["metadata"]
            context = dict(base_meta.get("panel_context") or {})
            range_a = (sources[0]["metadata"].get("range") or {})
            range_b = (sources[-1]["metadata"].get("range") or {})
            request_sql_hashes = sorted({
                str(value)
                for source in sources
                for value in (source["metadata"].get("request_sql_sha256") or [])
                if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value)
            })
            if not request_sql_hashes:
                raise HistoryMergeError(f"Missing SQL request provenance for {panel_name}.")
            metadata = {
                "schema_version": 1,
                "panel_file": panel_name,
                "panel_sha256": base_meta.get("panel_sha256"),
                "panel_context": context,
                "collected_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "range": {
                    "start_local": min(str(x.get("start_local") or "") for x in (range_a, range_b) if x.get("start_local")),
                    "end_local": max(str(x.get("end_local") or "") for x in (range_a, range_b) if x.get("end_local")),
                    "end_inclusive": True,
                    "timezone": tz_name,
                    "label": "merged",
                    "source_ranges": [x for x in (range_a, range_b) if x],
                },
                "row_count": len(timestamps),
                "invalid_pairs_skipped": sum(int(s["metadata"].get("invalid_pairs_skipped") or 0) for s in sources),
                "first_timestamp_ms": first_ts,
                "last_timestamp_ms": last_ts,
                "first_value": rows_by_timestamp[0]["value"],
                "last_value": rows_by_timestamp[-1]["value"],
                "series_names": sorted({row["series_name"] for row in by_timestamp.values()}),
                "request_sql_sha256": request_sql_hashes,
                "csv_file": csv_path.name,
                "panel_output_dir": str(destination),
                "content_sha256": digest,
                "immutable": True,
                "extractor_schema_version": 2,
                "merge": {
                    "algorithm": "grid-slot-dedup-v1",
                    "source_histories": [{"date": date_a, "run_id": run_a}, {"date": date_b, "run_id": run_b}],
                    "source_csv_sha256": [s["metadata"].get("content_sha256") for s in sources],
                    "input_rows": all_rows,
                    "output_rows": len(timestamps),
                    "exact_duplicates_removed": exact_duplicates,
                    "clock_jitter_duplicates_removed_within_5s": jitter_duplicates,
                    "near_timestamp_collisions_outside_grid_matching_preserved": near_collisions,
                    "conflicting_sample_slots": conflicting_exact,
                    "expected_grid_interval_ms": 120000,
                    "expected_grid_phase_ms": 60000,
                    "jitter_tolerance_ms": 5000,
                    "coverage_audit": coverage_audit,
                    "source_coverage_audits": source_coverage_records,
                    "warnings": panel_warnings,
                },
            }
            _atomic_json(metadata_path, metadata)
            panel_template = dict(template["panel"])
            panel_template.update({
                "panel_file": panel_name,
                "status": "downloaded",
                "rows": len(timestamps),
                "csv": str(csv_path),
                "metadata_file": str(metadata_path),
                "content_sha256": digest,
                "first_timestamp_ms": first_ts,
                "last_timestamp_ms": last_ts,
                "data_start_utc": rows_by_timestamp[0]["timestamp_utc"],
                "data_end_utc": rows_by_timestamp[-1]["timestamp_utc"],
                "data_start_local": rows_by_timestamp[0]["timestamp_local"],
                "data_end_local": rows_by_timestamp[-1]["timestamp_local"],
                "effective_start_local": rows_by_timestamp[0]["timestamp_local"],
                "effective_end_local": rows_by_timestamp[-1]["timestamp_local"],
                "range_label": "merged",
                "output_folder": folder,
                "merge": metadata["merge"],
                "quality": {"coverage": coverage_audit, "warnings": panel_warnings},
            })
            panel_records.append(panel_template)
            total_rows += len(timestamps)
        if not panel_records:
            raise HistoryMergeError("No compatible panel CSV files were available to merge.")
        completed_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        result_manifest = {
            "schema_version": 1,
            "run_id": run_id,
            "status": "completed",
            "started_at_utc": completed_at,
            "started_at_local": now.isoformat(timespec="milliseconds"),
            "completed_at_utc": completed_at,
            "requested_range": {
                "timezone": tz_name,
                "start_local": min(str((m.get("requested_range") or {}).get("start_local") or "") for m in (manifest_a, manifest_b)),
                "end_local": max(str((m.get("requested_range") or {}).get("end_local") or "") for m in (manifest_a, manifest_b)),
                "source_histories": [{"date": date_a, "run_id": run_a}, {"date": date_b, "run_id": run_b}],
            },
            "source": {
                "type": "history_merge",
                "selected_panel_files": [p["panel_file"] for p in panel_records],
                "source_histories": [{"date": date_a, "run_id": run_a}, {"date": date_b, "run_id": run_b}],
            },
            "storage": {"daily_folder": date_token, "run_folder": run_id, "output_directory": str(output), "immutable_files": True},
            "merge": {"name": clean_name, "created_at_utc": completed_at, "source_histories": [{"date": date_a, "run_id": run_a}, {"date": date_b, "run_id": run_b}], "algorithm": "grid-slot-dedup-v1"},
            "summary": {"total_panels": len(panel_records), "completed_panels": len(panel_records), "successful_panels": len(panel_records), "failed_panels": 0, "total_rows": total_rows, "progress_percent": 100},
            "panels": panel_records,
            "errors": [],
            "quality": {"panels_with_warnings": sum(1 for p in panel_records if (p.get("quality") or {}).get("warnings")), "panel_warning_count": sum(len((p.get("quality") or {}).get("warnings") or []) for p in panel_records), "warning_panels": [p["panel_file"] for p in panel_records if (p.get("quality") or {}).get("warnings")], "coverage_audit_version": "grid_coverage_v1"},
        }
        _atomic_json(output / "collection_manifest.json", result_manifest)
        _atomic_json(output / "progress.json", {"schema_version": 1, "run_id": run_id, "status": "completed", **result_manifest["summary"]})
        return {"ok": True, "date": date_token, "run_id": run_id, "name": clean_name, "output_directory": str(output), "summary": result_manifest["summary"], "merge": result_manifest["merge"]}
    except Exception:
        shutil.rmtree(output, ignore_errors=True)
        raise


def delete_history(root: Path, date: str, run_id: str) -> None:
    run_dir = _safe_run(root, date, run_id)
    manifest = _read_json(run_dir / "collection_manifest.json")
    if manifest.get("status") in {"starting", "running", "stopping"}:
        raise HistoryMergeError("An active History cannot be deleted.")
    # Refuse symlink/reparse traversal and delete only the validated direct child.
    if run_dir.is_symlink() or run_dir.parent.parent != root.resolve():
        raise HistoryMergeError("Unsafe History directory; refusing deletion.")
    shutil.rmtree(run_dir)
    try:
        day = run_dir.parent
        if day.is_dir() and not any(day.iterdir()):
            day.rmdir()
    except OSError:
        pass
