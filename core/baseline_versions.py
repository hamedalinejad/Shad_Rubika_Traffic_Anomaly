"""Versioned baseline layout: versions/{id}/ + active.json pointer.

Layout per panel folder (Registry baseline_folder):
  data/baseline/{panel_folder}/
    active.json
    versions/{baseline_id}/baseline.parquet
    versions/{baseline_id}/manifest.json
    baseline_current.parquet   # optional export mirror (not decision source)

Decision path for Core is ONLY active.json → versions/{id}/baseline.parquet.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.baseline_contract import (
    BASELINE_SCHEMA_VERSION,
    GRID_CONTRACT_VERSION,
    build_manifest_identity,
    build_manifest_quality,
)

ACTIVE_FILENAME = "active.json"
VERSIONS_DIRNAME = "versions"
ARTIFACT_NAME = "baseline.parquet"
MANIFEST_NAME = "manifest.json"
_SAFE_PANEL_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}$")
_SAFE_VERSION_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def _validate_path_component(value: str, pattern: re.Pattern[str], name: str) -> str:
    component = str(value or "").strip()
    if not pattern.fullmatch(component):
        raise ValueError(f"Unsafe {name}: {value!r}")
    return component


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def panel_dir(root: Path, panel_folder: str) -> Path:
    safe_folder = _validate_path_component(panel_folder, _SAFE_PANEL_COMPONENT, "panel folder")
    return Path(root) / safe_folder


def version_dir(root: Path, panel_folder: str, baseline_id: str) -> Path:
    safe_id = _validate_path_component(baseline_id, _SAFE_VERSION_COMPONENT, "baseline ID")
    return panel_dir(root, panel_folder) / VERSIONS_DIRNAME / safe_id


def active_path(root: Path, panel_folder: str) -> Path:
    return panel_dir(root, panel_folder) / ACTIVE_FILENAME


def artifact_path(root: Path, panel_folder: str, baseline_id: str) -> Path:
    return version_dir(root, panel_folder, baseline_id) / ARTIFACT_NAME


def manifest_path(root: Path, panel_folder: str, baseline_id: str) -> Path:
    return version_dir(root, panel_folder, baseline_id) / MANIFEST_NAME


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_active(root: Path, panel_folder: str) -> dict[str, Any] | None:
    """Read an active pointer; return None only when the pointer is absent.

    A present but malformed pointer must never be treated as a request to load
    the mutable compatibility mirror. Doing so could silently roll Core back
    to an older or unrelated artifact after a damaged active.json write.
    """
    path = active_path(root, panel_folder)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Active Baseline pointer is unreadable: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Active Baseline pointer must be a JSON object: {path}")
    baseline_id = data.get("baseline_id")
    if not isinstance(baseline_id, str) or not baseline_id.strip():
        raise ValueError(f"Active Baseline pointer is missing a valid baseline_id: {path}")
    try:
        _validate_path_component(baseline_id, _SAFE_VERSION_COMPONENT, "baseline ID")
    except ValueError as exc:
        raise ValueError(f"Active Baseline pointer contains an unsafe baseline_id: {path}") from exc
    pointer_folder = data.get("panel_folder")
    if pointer_folder is not None and str(pointer_folder) != str(panel_folder):
        raise ValueError(
            f"Active Baseline pointer panel_folder={pointer_folder!r} does not match {panel_folder!r}"
        )
    return data


def _validate_artifact_frame(df: Any, manifest: dict[str, Any], series_id: str) -> list[str]:
    """Validate the complete decision table before a version can be activated.

    Core can skip individual malformed rows during defensive ingestion, but a
    newly published version must be internally consistent as a whole. In
    particular, a partially valid table is not a valid Baseline release.
    """
    import numpy as np
    import pandas as pd

    errors: list[str] = []
    # Version detection must be local to this validator. Older artifacts may
    # omit algorithm metadata, so use their complete v2 column signature only
    # as a compatibility fallback; never classify Formula v3 as v2.
    v2_columns = {
        "cycle_count", "period_samples", "robust_sigma", "sigma_noise",
        "sigma", "lower_bound", "upper_bound", "value_transform", "seasonality",
    }
    raw_algorithm_version = manifest.get("algorithm_version")
    try:
        algorithm_version = int(raw_algorithm_version)
    except (TypeError, ValueError, OverflowError):
        algorithm_version = None
    algorithm_name = str(manifest.get("algorithm") or "").strip().casefold()
    is_v2_model = (
        algorithm_version == 2
        or "v2" in algorithm_name
        or (algorithm_version is None and v2_columns.issubset(set(df.columns)))
    )
    required = {"weekday_index", "slot_index", "count", "median", "status"}
    missing = sorted(required - set(df.columns))
    if missing:
        return [f"artifact missing columns: {missing}"]
    if df.empty:
        return ["artifact contains no Baseline slots"]

    numeric: dict[str, np.ndarray] = {}
    present: dict[str, np.ndarray] = {}
    optional_numeric = (
        "mad", "mean", "std", "p10", "p25", "p75", "p90", "iqr", "min", "max",
        "robust_sigma", "sigma_noise", "sigma", "lower_bound", "upper_bound",
        "cycle_count", "period_samples",
    )
    required_numeric = ("weekday_index", "slot_index", "count", "median")
    if is_v2_model:
        required_v2 = {
            "cycle_count", "period_samples", "robust_sigma", "sigma_noise",
            "sigma", "lower_bound", "upper_bound", "value_transform", "seasonality",
        }
        missing_v2 = sorted(required_v2 - set(df.columns))
        if missing_v2:
            errors.append(f"Baseline v2 artifact missing columns: {missing_v2}")
        required_numeric = (*required_numeric, "cycle_count", "period_samples")
    for field in (*required_numeric, *optional_numeric):
        if field not in df.columns:
            continue
        raw = df[field]
        try:
            converted = pd.to_numeric(raw, errors="coerce")
            values = converted.to_numpy(dtype=np.float64, na_value=np.nan)
            exists = raw.notna().to_numpy(dtype=bool)
        except (TypeError, ValueError, OverflowError):
            errors.append(f"artifact {field} column is not numeric")
            continue
        boolean_values = raw.map(
            lambda value: isinstance(value, (bool, np.bool_))
            or type(value).__name__ == "bool_"
        ).to_numpy(dtype=bool)
        invalid = boolean_values | (exists & ~np.isfinite(values))
        if field in required_numeric:
            invalid |= ~exists
        if invalid.any():
            errors.append(f"artifact {field} contains invalid or non-finite values")
        numeric[field] = values
        present[field] = exists & ~boolean_values & np.isfinite(values)

    # Reuse the validated numeric representation below; this also keeps
    # boolean/non-finite counts from satisfying READY consistency checks.
    counts = numeric.get("count")

    for field, lower, upper in (
        ("weekday_index", 0, 6),
        ("slot_index", 0, 719),
    ):
        values = numeric.get(field)
        if values is not None:
            valid = present[field]
            if (
                not valid.all()
                or np.any(values[valid] != np.floor(values[valid]))
                or np.any((values[valid] < lower) | (values[valid] > upper))
            ):
                errors.append(
                    f"artifact {field} must contain integers in [{lower}, {upper}]"
                )

    for field in ("count", "cycle_count", "period_samples"):
        values = numeric.get(field)
        if values is not None:
            valid = present[field]
            if (
                (field in required_numeric and not valid.all())
                or np.any(values[valid] < 1)
                or np.any(values[valid] != np.floor(values[valid]))
            ):
                errors.append(f"artifact {field} must contain positive integers")

    for field in ("mad", "std", "iqr", "robust_sigma", "sigma_noise", "sigma"):
        values = numeric.get(field)
        if values is not None:
            valid = present[field]
            if np.any(values[valid] < 0):
                errors.append(f"artifact {field} must be non-negative")

    ordered_fields = ("min", "p10", "p25", "median", "p75", "p90", "max")
    # Optional quantile columns may be omitted by older artifact schemas. Compare
    # every adjacent pair that is actually present instead of skipping over a
    # missing column and accidentally leaving (for example) p10 vs median unchecked.
    available_ordered_fields = [field for field in ordered_fields if field in numeric]
    for left, right in zip(available_ordered_fields, available_ordered_fields[1:]):
        comparable = present[left] & present[right]
        violating = comparable & (numeric[left] > numeric[right])
        if np.any(violating):
            row_index = int(np.flatnonzero(violating)[0])
            identity_parts = []
            for identity_field in ("series_id", "weekday_index", "slot_index"):
                if identity_field in df.columns:
                    identity_parts.append(
                        f"{identity_field}={df.iloc[row_index][identity_field]!r}"
                    )
            identity = ", ".join(identity_parts) or f"row={row_index}"
            errors.append(
                f"artifact quantiles are not ordered at {identity}: "
                f"{left}={numeric[left][row_index]!r} > "
                f"{right}={numeric[right][row_index]!r}"
            )

    if {"lower_bound", "median", "upper_bound"}.issubset(numeric):
        lower = numeric["lower_bound"]
        center = numeric["median"]
        upper = numeric["upper_bound"]
        valid_bounds = present["lower_bound"] & present["median"] & present["upper_bound"]
        if np.any(valid_bounds & ((lower > center) | (center > upper))):
            errors.append("artifact robust bounds must satisfy lower_bound <= median <= upper_bound")

    if is_v2_model:
        transforms = df["value_transform"].astype("string").str.strip().str.lower()
        seasons = df["seasonality"].astype("string").str.strip().str.lower()
        if transforms.isna().any() or not transforms.isin({"log1p", "identity"}).all():
            errors.append("Baseline v2 value_transform must be log1p or identity")
        if seasons.isna().any() or not seasons.isin({"daily", "weekly"}).all():
            errors.append("Baseline v2 seasonality must be daily or weekly")

    statuses = df["status"].astype("string").str.strip().str.upper()
    if statuses.isna().any() or not statuses.isin({"READY", "INSUFFICIENT"}).all():
        errors.append("artifact status must be READY or INSUFFICIENT")
        return errors

    try:
        from core.baseline_contract import (
            DEFAULT_MIN_SAMPLES_READY,
            minimum_ready_samples_from_config,
        )
        minimum_ready = minimum_ready_samples_from_config({
            "min_samples_ready": manifest.get(
                "min_samples_ready", DEFAULT_MIN_SAMPLES_READY
            )
        })
    except (TypeError, ValueError, OverflowError) as exc:
        errors.append(f"manifest min_samples_ready is invalid: {exc}")
        return errors

    if counts is not None and "count" in present and present["count"].all():
        # READY must be backed by enough observations and, for v2, independent cycles.
        is_ready = statuses.eq("READY").to_numpy(dtype=bool)
        if np.any(is_ready & (counts < minimum_ready)):
            errors.append(
                "artifact READY status is inconsistent with count and manifest.min_samples_ready"
            )
        if is_v2_model and "cycle_count" in present:
            cycles = numeric["cycle_count"]
            if np.any(is_ready & (cycles < minimum_ready)):
                errors.append(
                    "Baseline v2 READY status is inconsistent with independent cycle_count"
                )

    ready_count = int(statuses.eq("READY").sum())
    declared_ready = manifest.get("ready_slots")
    if declared_ready is not None:
        if (
            isinstance(declared_ready, bool)
            or not isinstance(declared_ready, int)
            or declared_ready < 0
            or declared_ready != ready_count
        ):
            errors.append(
                f"manifest.ready_slots={declared_ready!r} does not match artifact READY rows={ready_count}"
            )
    declared_ratio = manifest.get("ready_ratio")
    if declared_ratio is not None:
        try:
            ratio = float(declared_ratio)
        except (TypeError, ValueError, OverflowError):
            ratio = float("nan")
        expected_ratio = ready_count / len(df)
        if not np.isfinite(ratio) or not np.isclose(ratio, expected_ratio, rtol=0.0, atol=1e-9):
            errors.append("manifest.ready_ratio does not match artifact status counts")

    return errors


_WINDOWS_TRANSIENT_RENAME_ERRORS = frozenset({5, 32, 33})
_RENAME_RETRY_DELAYS_SECONDS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.0, 1.0, 1.0)


def _replace_with_retry(source: Path, destination: Path) -> None:
    """Retry short-lived Windows file/directory locks without changing atomic semantics."""
    for attempt in range(len(_RENAME_RETRY_DELAYS_SECONDS) + 1):
        try:
            os.replace(source, destination)
            return
        except OSError as exc:
            if (
                getattr(exc, "winerror", None) not in _WINDOWS_TRANSIENT_RENAME_ERRORS
                or attempt >= len(_RENAME_RETRY_DELAYS_SECONDS)
            ):
                raise
            time.sleep(_RENAME_RETRY_DELAYS_SECONDS[attempt])


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp = Path(temporary_name)
    preserve_tmp = False
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            _replace_with_retry(tmp, path)
        except OSError as exc:
            preserve_tmp = True
            raise RuntimeError(
                f"Could not atomically publish {path}: {type(exc).__name__}: {exc}. "
                f"The complete staged JSON was preserved at {tmp}."
            ) from exc
    finally:
        if not preserve_tmp:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def validate_version(
    root: Path,
    panel_folder: str,
    baseline_id: str,
    *,
    expected_series_id: str | None = None,
) -> dict[str, Any]:
    """Validate manifest + artifact before activate/load. Never mutates files."""
    try:
        art = artifact_path(root, panel_folder, baseline_id)
        man = manifest_path(root, panel_folder, baseline_id)
    except ValueError as exc:
        return {"ok": False, "errors": [str(exc)], "baseline_id": baseline_id}
    errors: list[str] = []
    if not art.is_file():
        errors.append(f"missing artifact: {art}")
    if not man.is_file():
        errors.append(f"missing manifest: {man}")
    if errors:
        return {"ok": False, "errors": errors, "baseline_id": baseline_id}

    try:
        manifest = json.loads(man.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "errors": [f"manifest unreadable: {exc}"], "baseline_id": baseline_id}

    if not isinstance(manifest, dict):
        return {"ok": False, "errors": ["manifest is not an object"], "baseline_id": baseline_id}

    mid = str(manifest.get("baseline_id") or "").strip()
    if not mid:
        errors.append("manifest.baseline_id is missing")
    elif mid != str(baseline_id):
        errors.append(f"manifest.baseline_id={mid!r} != path id={baseline_id!r}")

    series_id = str(manifest.get("series_id") or "").strip()
    if not series_id:
        errors.append("manifest.series_id is missing")
    elif expected_series_id and series_id != str(expected_series_id):
        errors.append(
            f"series_id mismatch: manifest={series_id!r} expected={expected_series_id!r}"
        )

    schema_version = manifest.get("schema_version")
    supported_schema_versions = {1, BASELINE_SCHEMA_VERSION}
    if schema_version is not None and (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version not in supported_schema_versions
    ):
        errors.append(
            f"unsupported manifest.schema_version={schema_version!r}; "
            f"supported versions are {sorted(supported_schema_versions)}"
        )

    grid_contract = str(manifest.get("grid_contract_version") or "").strip()
    if schema_version is not None and grid_contract != GRID_CONTRACT_VERSION:
        errors.append(
            f"manifest.grid_contract_version={grid_contract!r} "
            f"does not match {GRID_CONTRACT_VERSION!r}"
        )
    elif grid_contract and grid_contract != GRID_CONTRACT_VERSION:
        errors.append(f"unsupported grid_contract_version={grid_contract!r}")

    artifact_meta = manifest.get("artifact") if isinstance(manifest.get("artifact"), dict) else {}
    expected_sha = str(artifact_meta.get("sha256") or manifest.get("artifact_sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        errors.append("manifest artifact SHA-256 is missing or invalid")
        expected_sha = ""

    actual_sha = sha256_file(art)
    if expected_sha and expected_sha != actual_sha:
        errors.append(
            f"sha256 mismatch: manifest={expected_sha[:16]}… actual={actual_sha[:16]}…"
        )

    # New Baselines carry end-to-end lineage. Validate every retained source
    # artifact before activation; legacy versions without provenance remain readable.
    provenance = manifest.get("source_provenance")
    if provenance is not None:
        if not isinstance(provenance, dict):
            errors.append("source_provenance must be an object")
        else:
            project_root = Path(__file__).resolve().parents[1]
            def verify_source_file(label: str, path_value: Any, digest_value: Any) -> None:
                rel = str(path_value or "").strip()
                digest = str(digest_value or "").strip().lower()
                if not rel or not digest:
                    errors.append(f"source_provenance.{label} path/hash is missing")
                    return
                candidate = Path(rel)
                candidate = candidate.resolve() if candidate.is_absolute() else (project_root / candidate).resolve()
                try:
                    candidate.relative_to(project_root)
                except ValueError:
                    errors.append(f"source_provenance.{label} path escapes project root")
                    return
                if not candidate.is_file():
                    errors.append(f"source_provenance.{label} file is missing: {rel}")
                    return
                actual = sha256_file(candidate)
                if actual != digest:
                    errors.append(f"source_provenance.{label} sha256 mismatch")

            # Hash the compact lineage manifest and Query definition at runtime.
            # Full raw/history content hashing is reserved for the offline audit tool.
            verify_source_file(
                "history_manifest", provenance.get("history_manifest"),
                provenance.get("history_manifest_sha256"),
            )
            # Cross-check the checksummed history manifest against the Baseline
            # manifest so paths/hashes cannot be accidentally mixed across runs.
            history_rel = str(provenance.get("history_manifest") or "").strip()
            try:
                history_path = Path(history_rel)
                history_path = history_path.resolve() if history_path.is_absolute() else (project_root / history_path).resolve()
                history_path.relative_to(project_root)
                history_manifest = json.loads(history_path.read_text(encoding="utf-8"))
                if str(history_manifest.get("series_id") or "") != str(series_id):
                    errors.append("history manifest series_id does not match Baseline series_id")
                prepared = history_manifest.get("prepared_artifacts") if isinstance(history_manifest.get("prepared_artifacts"), dict) else {}
                collection = history_manifest.get("collection") if isinstance(history_manifest.get("collection"), dict) else {}
                collected_query_identity = str(collection.get("query_identity") or "").strip()
                if (
                    collected_query_identity
                    and collected_query_identity != str(manifest.get("query_identity") or "").strip()
                ):
                    errors.append("History collection query_identity does not match Baseline query_identity")
                if str(prepared.get("parquet_sha256") or "") != str(provenance.get("historical_parquet_sha256") or ""):
                    errors.append("history manifest historical Parquet hash does not match Baseline provenance")
                if str(collection.get("raw_csv_sha256") or "") != str(provenance.get("raw_csv_sha256") or ""):
                    errors.append("history manifest raw CSV hash does not match Baseline provenance")
                if str(collection.get("raw_metadata_sha256") or "") != str(provenance.get("raw_metadata_sha256") or ""):
                    errors.append("history manifest raw metadata hash does not match Baseline provenance")
                history_query = history_manifest.get("query_definition") if isinstance(history_manifest.get("query_definition"), dict) else {}
                if str(history_manifest.get("query_identity") or "") != str(manifest.get("query_identity") or ""):
                    errors.append("history manifest query_identity does not match Baseline manifest")
                if str(history_query.get("sha256") or "") != str(manifest.get("query_hash") or ""):
                    errors.append("history manifest query hash does not match Baseline manifest")
                if history_query.get("snapshot") and str(history_query.get("snapshot_sha256") or "") != str(manifest.get("query_hash") or ""):
                    errors.append("history manifest Query snapshot hash does not match Baseline manifest")
            except Exception as exc:
                errors.append(f"source_provenance.history_manifest cross-check failed: {type(exc).__name__}: {exc}")
            # Raw CSV and prepared history are lineage evidence, not runtime
            # decision dependencies; the audit tool verifies their full checksums.
            query = provenance.get("query_definition") if isinstance(provenance.get("query_definition"), dict) else {}
            query_file = str(query.get("file") or "").strip()
            query_digest = str(query.get("sha256") or "").strip().lower()
            if not query_file or not query_digest:
                errors.append("source_provenance.query_definition file/hash is missing")
            else:
                verify_source_file("query_definition", f"config/queries/{Path(query_file).name}", query_digest)
                if query.get("snapshot"):
                    verify_source_file(
                        "query_definition_snapshot",
                        query.get("snapshot"),
                        query.get("snapshot_sha256") or query_digest,
                    )
            if str(manifest.get("query_hash") or "") != query_digest:
                errors.append("manifest.query_hash does not match source_provenance.query_definition.sha256")
            if not str(manifest.get("query_identity") or "").strip():
                errors.append("manifest.query_identity is missing for a provenance-backed Baseline")
            try:
                registry_payload = json.loads((project_root / "config" / "collector.json").read_text(encoding="utf-8"))
                registry_row = next(
                    (row for row in registry_payload.get("series", [])
                     if isinstance(row, dict) and str(row.get("series_id") or "").strip() == str(series_id)),
                    None,
                )
                if registry_row is None:
                    errors.append("Baseline series_id is no longer present in Collector Registry")
                else:
                    expected_identity = str(registry_row.get("source_query_key") or Path(str(registry_row.get("query_file") or "")).name).strip()
                    if expected_identity != str(manifest.get("query_identity") or "").strip():
                        errors.append("Baseline query_identity does not match current Collector Registry")
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                errors.append(f"Collector Registry identity validation failed: {type(exc).__name__}: {exc}")
            sql_hashes = query.get("request_sql_sha256") or []
            if not isinstance(sql_hashes, list) or any(
                not re.fullmatch(r"[0-9a-f]{64}", str(item).lower()) for item in sql_hashes
            ):
                errors.append("source_provenance.request_sql_sha256 contains an invalid digest")

    # Row count / schema soft checks via parquet footer when possible
    row_count = None
    try:
        import pandas as pd

        df = pd.read_parquet(art)
        row_count = int(len(df))
        errors.extend(_validate_artifact_frame(df, manifest, str(series_id)))
        required = {"weekday_index", "slot_index", "median", "count", "status"}
        missing = sorted(required - set(df.columns))
        if missing:
            errors.append(f"artifact missing columns: {missing}")
        if series_id and "series_id" in df.columns:
            distinct = {str(x) for x in df["series_id"].dropna().unique().tolist()}
            if len(distinct) > 1:
                errors.append(
                    "artifact must contain exactly one source series_id; "
                    f"found {sorted(distinct)[:5]}"
                )
            elif distinct and series_id not in distinct:
                # A single legacy folder-derived identifier may be re-keyed
                # to the canonical Collector Registry series_id.
                pass
        if row_count <= 0:
            errors.append("artifact contains no Baseline slots")
        declared_rows = manifest.get("total_slots")
        if declared_rows is not None:
            if (
                isinstance(declared_rows, bool)
                or not isinstance(declared_rows, int)
                or declared_rows < 0
            ):
                errors.append("manifest.total_slots must be a non-negative integer")
            elif declared_rows != row_count:
                errors.append(f"row_count mismatch: manifest={declared_rows} artifact={row_count}")

        # Each version directory represents exactly one Registry series;
        # slot identity is therefore the weekday/slot pair even when legacy
        # Parquet rows omit or vary their embedded series_id.
        key_columns = ["weekday_index", "slot_index"]
        if df.duplicated(subset=key_columns).any():
            errors.append(
                "artifact contains duplicate Baseline slot keys: "
                + ", ".join(key_columns)
            )
    except Exception as exc:
        errors.append(f"artifact unreadable: {type(exc).__name__}: {exc}")

    return {
        "ok": not errors,
        "errors": errors,
        "baseline_id": baseline_id,
        "manifest": manifest,
        "artifact_sha256": actual_sha,
        "row_count": row_count,
    }


def activate(
    root: Path,
    panel_folder: str,
    baseline_id: str,
    *,
    expected_series_id: str | None = None,
) -> dict[str, Any]:
    """Validate then atomically write active.json. Previous pointer preserved for rollback."""
    report = validate_version(
        root, panel_folder, baseline_id, expected_series_id=expected_series_id
    )
    if not report["ok"]:
        return {"activated": False, **report}

    prev = read_active(root, panel_folder)
    previous_id = str(prev.get("baseline_id")) if prev else None
    if previous_id == str(baseline_id):
        return {
            "activated": True,
            "unchanged": True,
            "baseline_id": baseline_id,
            "previous_baseline_id": previous_id,
            **report,
        }

    pointer = {
        "baseline_id": str(baseline_id),
        "activated_at_utc": utc_now(),
        "previous_baseline_id": previous_id,
        "panel_folder": str(panel_folder),
        "series_id": expected_series_id or (report.get("manifest") or {}).get("series_id"),
    }
    write_json_atomic(active_path(root, panel_folder), pointer)
    return {
        "activated": True,
        "unchanged": False,
        "baseline_id": str(baseline_id),
        "previous_baseline_id": previous_id,
        "active": pointer,
        **report,
    }


def rollback(root: Path, panel_folder: str, *, expected_series_id: str | None = None) -> dict[str, Any]:
    """Re-activate previous_baseline_id from current active.json."""
    cur = read_active(root, panel_folder)
    if not cur:
        return {"rolled_back": False, "errors": ["no active.json"]}
    prev_id = cur.get("previous_baseline_id")
    if not prev_id:
        return {"rolled_back": False, "errors": ["no previous_baseline_id to rollback"]}
    result = activate(
        root, panel_folder, str(prev_id), expected_series_id=expected_series_id
    )
    return {
        "rolled_back": bool(result.get("activated")),
        "from_baseline_id": cur.get("baseline_id"),
        "to_baseline_id": prev_id,
        **result,
    }


def publish_version_from_dataframe(
    *,
    root: Path,
    panel_folder: str,
    baseline_id: str,
    frame: Any,
    manifest: dict[str, Any],
    activate_after: bool = True,
    expected_series_id: str | None = None,
    export_current_mirror: bool = True,
) -> dict[str, Any]:
    """Write parquet+manifest into a temp dir, then move into versions/{id}/.

    On failure the previous active version is untouched.
    """
    import pandas as pd

    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return {"published": False, "errors": ["empty baseline frame"]}

    panel = panel_dir(root, panel_folder)
    panel.mkdir(parents=True, exist_ok=True)
    final_dir = version_dir(root, panel_folder, baseline_id)
    if final_dir.exists():
        return {
            "published": False,
            "errors": [f"version directory already exists: {final_dir}"],
        }

    # Stage beside the final directory. Windows is much more reliable at an
    # atomic same-parent directory rename than moving a directory from the panel
    # root into its nested versions folder (the path in the reported WinError 5).
    versions = panel / VERSIONS_DIRNAME
    versions.mkdir(parents=True, exist_ok=True)
    tmp_root = Path(
        tempfile.mkdtemp(prefix=f".bl_{baseline_id}_", dir=str(versions))
    )
    preserve_tmp_root = False
    try:
        art_tmp = tmp_root / ARTIFACT_NAME
        man_tmp = tmp_root / MANIFEST_NAME
        frame.to_parquet(art_tmp, index=False)
        digest = sha256_file(art_tmp)
        man = dict(manifest)
        man["baseline_id"] = str(baseline_id)
        art_meta = man.get("artifact") if isinstance(man.get("artifact"), dict) else {}
        art_meta = dict(art_meta)
        art_meta["parquet"] = ARTIFACT_NAME
        art_meta["sha256"] = digest
        man["artifact"] = art_meta
        man["total_slots"] = int(len(frame))
        with man_tmp.open("w", encoding="utf-8") as handle:
            json.dump(man, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        # Temp and final directories are siblings under versions/{id}.
        try:
            _replace_with_retry(tmp_root, final_dir)
        except OSError as exc:
            preserve_tmp_root = True
            raise RuntimeError(
                f"Could not publish Baseline version {baseline_id} to {final_dir}: "
                f"{type(exc).__name__}: {exc}. The complete Parquet+manifest staging "
                f"directory was preserved at {tmp_root}. Close file handles or release "
                "the Windows file lock, then retry publication."
            ) from exc
        tmp_root = None  # moved

        validation = validate_version(
            root, panel_folder, baseline_id, expected_series_id=expected_series_id
        )
        if not validation["ok"]:
            # Leave failed version dir for audit; do not activate
            return {"published": False, "validation": validation}

        activation = None
        if activate_after:
            activation = activate(
                root, panel_folder, baseline_id, expected_series_id=expected_series_id
            )
            if not activation.get("activated"):
                return {
                    "published": True,
                    "activated": False,
                    "validation": validation,
                    "activation": activation,
                }

        mirror_error = None
        if export_current_mirror:
            # Optional mirror for ops/export only — not used as Core decision source.
            # Its failure must not turn an already validated/activated version into
            # a failed publication result.
            mirror = panel / "baseline_current.parquet"
            try:
                shutil.copy2(artifact_path(root, panel_folder, baseline_id), mirror)
            except OSError as exc:
                mirror_error = f"{type(exc).__name__}: {exc}"

        return {
            "published": True,
            "mirror_error": mirror_error,
            "activated": bool(activation and activation.get("activated")),
            "baseline_id": baseline_id,
            "version_dir": str(final_dir),
            "artifact_sha256": digest,
            "validation": validation,
            "activation": activation,
        }
    finally:
        if (
            tmp_root is not None
            and Path(tmp_root).exists()
            and not preserve_tmp_root
        ):
            shutil.rmtree(tmp_root, ignore_errors=True)


def resolve_active_artifact(
    root: Path, panel_folder: str, *, expected_series_id: str | None = None
) -> dict[str, Any]:
    """Resolve the active version; use the legacy mirror only if no pointer exists."""
    pointer = active_path(root, panel_folder)
    if not pointer.is_file():
        # Compatibility fallback is permitted only for genuinely pre-versioned
        # deployments. If immutable versions exist, a missing pointer is a
        # publication/metadata failure; never conceal it with the mutable mirror.
        panel = panel_dir(root, panel_folder)
        versions_root = panel / VERSIONS_DIRNAME
        try:
            versioned_directories = (
                [
                    item for item in versions_root.iterdir()
                    if item.is_dir() and _SAFE_VERSION_COMPONENT.fullmatch(item.name)
                ]
                if versions_root.is_dir()
                else []
            )
        except OSError as exc:
            return {
                "ok": False,
                "legacy": False,
                "errors": [f"cannot inspect Baseline versions for {panel_folder}: {exc}"],
            }
        if versioned_directories:
            return {
                "ok": False,
                "legacy": False,
                "errors": [
                    f"active.json is missing while versioned Baseline artifacts exist for {panel_folder}; "
                    "refusing legacy mirror fallback"
                ],
            }
        legacy = panel / "baseline_current.parquet"
        if legacy.is_file():
            return {
                "ok": True,
                "legacy": True,
                "baseline_id": None,
                "artifact": legacy,
                "manifest": None,
            }
        return {"ok": False, "errors": [f"no active baseline for {panel_folder}"]}

    try:
        active = read_active(root, panel_folder)
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "legacy": False,
            "errors": [f"invalid active Baseline pointer for {panel_folder}: {type(exc).__name__}: {exc}"],
        }
    if active is None:
        # The pointer may have disappeared between the existence check and
        # read. Do not infer a legacy state from an unstable filesystem view.
        return {
            "ok": False,
            "legacy": False,
            "errors": [f"active Baseline pointer disappeared while being read for {panel_folder}"],
        }

    baseline_id = str(active["baseline_id"])
    pointer_series = active.get("series_id")
    if (
        expected_series_id
        and pointer_series is not None
        and str(pointer_series) != str(expected_series_id)
    ):
        return {
            "ok": False,
            "active": active,
            "errors": [
                f"active pointer series_id={pointer_series!r} does not match {expected_series_id!r}"
            ],
        }
    report = validate_version(
        root, panel_folder, baseline_id, expected_series_id=expected_series_id
    )
    if not report["ok"]:
        return {"ok": False, "active": active, **report}
    return {
        "ok": True,
        "legacy": False,
        "baseline_id": baseline_id,
        "artifact": artifact_path(root, panel_folder, baseline_id),
        "manifest": report.get("manifest"),
        "active": active,
        "validation": report,
    }
