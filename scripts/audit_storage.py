"""Read-only audit of TrafficWatch SQLite stores and historical/Baseline artifacts.

Run from any working directory:
    python scripts/audit_storage.py

The audit never modifies SQLite databases or source artifacts. It writes only
JSON reports under data/reports/storage_audit/.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
SAFE_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SAFE_FOLDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}$")
SAFE_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON root is not an object: {path}")
    return value


def project_path(value: Any, default: str = "") -> Path:
    raw = str(value or default).strip()
    candidate = Path(raw).expanduser()
    return candidate.resolve() if candidate.is_absolute() else (ROOT / candidate).resolve()


def relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except (OSError, ValueError):
        return str(path)


def readonly_connection(path: Path) -> sqlite3.Connection:
    uri = "file:" + quote(str(path.resolve()).replace("\\", "/"), safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in conn.execute(f'PRAGMA table_info("{table}")')}


def unique_indexes(conn: sqlite3.Connection, table: str) -> list[list[str]]:
    result: list[list[str]] = []
    for index in conn.execute(f'PRAGMA index_list("{table}")'):
        if not int(index["unique"]):
            continue
        cols = [
            str(row["name"])
            for row in conn.execute(f'PRAGMA index_info("{index["name"]}")')
        ]
        result.append(cols)
    return result


def audit_database(path: Path, kind: str, registry_tables: list[dict[str, str]] | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {
        "kind": kind,
        "path": relative(path),
        "exists": path.is_file(),
        "size_bytes": path.stat().st_size if path.is_file() else 0,
        "wal_size_bytes": Path(str(path) + "-wal").stat().st_size if Path(str(path) + "-wal").is_file() else 0,
        "shm_size_bytes": Path(str(path) + "-shm").stat().st_size if Path(str(path) + "-shm").is_file() else 0,
        "tables": [],
        "issues": [],
    }
    if not path.is_file():
        report["issues"].append("database_file_missing")
        return report

    try:
        conn = readonly_connection(path)
    except sqlite3.Error as exc:
        report["issues"].append(f"open_failed:{type(exc).__name__}:{exc}")
        return report

    try:
        report["journal_mode"] = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        report["integrity_check"] = [str(row[0]) for row in conn.execute("PRAGMA integrity_check").fetchmany(20)]
        report["page_count"] = int(conn.execute("PRAGMA page_count").fetchone()[0])
        report["freelist_count"] = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        if report["integrity_check"] != ["ok"]:
            report["issues"].append("sqlite_integrity_check_failed")
        if report["journal_mode"] != "wal":
            report["issues"].append(f"journal_mode_not_wal:{report['journal_mode']}")

        tables = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        }
        if kind == "point_bus":
            for expected in registry_tables or []:
                table = expected["bus_table"]
                sid = expected["series_id"]
                item: dict[str, Any] = {"table": table, "series_id_expected": sid, "enabled": bool(expected.get("enabled", True))}
                if not SAFE_TABLE.fullmatch(table):
                    item["status"] = "invalid_registry_table_name"
                    report["issues"].append(f"invalid_registry_table_name:{table}")
                    report["tables"].append(item)
                    continue
                if table not in tables:
                    item["status"] = "missing_disabled" if not item["enabled"] else "missing"
                    if item["enabled"]:
                        report["issues"].append(f"registry_table_missing:{table}")
                    report["tables"].append(item)
                    continue
                cols = table_columns(conn, table)
                item["status"] = "present"
                item["columns"] = sorted(cols)
                item["row_count"] = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
                indexes = unique_indexes(conn, table)
                item["unique_indexes"] = indexes
                if not {"series_id", "timestamp_ms", "value", "processed"}.issubset(cols):
                    item["issues"] = ["required_columns_missing"]
                    report["issues"].append(f"bus_required_columns_missing:{table}")
                    report["tables"].append(item)
                    continue
                expected_unique = any(set(index) == {"series_id", "timestamp_ms"} for index in indexes)
                item["logical_unique_key_present"] = expected_unique
                if not expected_unique:
                    report["issues"].append(f"bus_unique_key_missing:{table}")
                actual_series = conn.execute(
                    f'SELECT COUNT(DISTINCT series_id) FROM "{table}"'
                ).fetchone()[0]
                item["distinct_series_count"] = int(actual_series or 0)
                wrong_series = int(conn.execute(
                    f'SELECT COUNT(*) FROM "{table}" WHERE series_id IS NULL OR series_id != ?',
                    (sid,),
                ).fetchone()[0])
                item["unexpected_series_rows"] = wrong_series
                if wrong_series:
                    report["issues"].append(f"bus_series_id_mismatch:{table}:{wrong_series}")
                item["pending_rows"] = int(conn.execute(
                    f'SELECT COUNT(*) FROM "{table}" WHERE processed=0'
                ).fetchone()[0])
                item["processed_rows"] = item["row_count"] - item["pending_rows"]
                if "source_timestamp_ms" in cols:
                    item["timestamp_min_ms"], item["timestamp_max_ms"] = conn.execute(
                        f'SELECT MIN(source_timestamp_ms), MAX(source_timestamp_ms) FROM "{table}"'
                    ).fetchone()
                    item["null_source_timestamp_rows"] = int(conn.execute(
                        f'SELECT COUNT(*) FROM "{table}" WHERE source_timestamp_ms IS NULL'
                    ).fetchone()[0])
                    item["duplicate_source_keys"] = int(conn.execute(
                        f'''SELECT COUNT(*) FROM (
                            SELECT series_id, source_timestamp_ms
                            FROM "{table}"
                            GROUP BY series_id, source_timestamp_ms HAVING COUNT(*) > 1
                        )'''
                    ).fetchone()[0])
                    item["timestamp_alias_mismatches"] = int(conn.execute(
                        f'''SELECT COUNT(*) FROM "{table}"
                            WHERE source_timestamp_ms IS NOT NULL AND timestamp_ms IS NOT NULL
                              AND source_timestamp_ms != timestamp_ms'''
                    ).fetchone()[0])
                if "value_raw" in cols:
                    item["null_value_raw_rows"] = int(conn.execute(
                        f'SELECT COUNT(*) FROM "{table}" WHERE value_raw IS NULL'
                    ).fetchone()[0])
                    item["value_alias_mismatches"] = int(conn.execute(
                        f'''SELECT COUNT(*) FROM "{table}"
                            WHERE value_raw IS NOT NULL AND value IS NOT NULL
                              AND value_raw != CAST(value AS REAL)'''
                    ).fetchone()[0])
                if "query_identity" in cols:
                    item["query_identity_missing_rows"] = int(conn.execute(
                        f'SELECT COUNT(*) FROM "{table}" WHERE query_identity IS NULL OR trim(query_identity)=""'
                    ).fetchone()[0])
                if "query_hash" in cols:
                    item["query_hash_missing_rows"] = int(conn.execute(
                        f'SELECT COUNT(*) FROM "{table}" WHERE query_hash IS NULL OR trim(query_hash)=""'
                    ).fetchone()[0])
                if "grid_status" in cols:
                    item["grid_status_counts"] = {
                        str(row[0] or "NULL"): int(row[1])
                        for row in conn.execute(f'SELECT grid_status, COUNT(*) FROM "{table}" GROUP BY grid_status')
                    }
                item["schema_version_counts"] = (
                    {str(row[0]): int(row[1]) for row in conn.execute(
                        f'SELECT schema_version, COUNT(*) FROM "{table}" GROUP BY schema_version'
                    )} if "schema_version" in cols else {}
                )
                if item.get("duplicate_source_keys", 0):
                    report["issues"].append(f"bus_duplicate_source_keys:{table}")
                if item.get("timestamp_alias_mismatches", 0) or item.get("value_alias_mismatches", 0):
                    report["issues"].append(f"bus_raw_alias_mismatch:{table}")
                if item.get("null_source_timestamp_rows", 0) or item.get("null_value_raw_rows", 0):
                    report["issues"].append(f"bus_raw_fields_null:{table}")
                report["tables"].append(item)
            unregistered = sorted(tables - {item["bus_table"] for item in (registry_tables or [])} - {"_collector_schema_migrations"})
            report["unregistered_tables"] = unregistered
            if unregistered:
                report["issues"].append("unregistered_bus_tables_present")
        else:
            for table in sorted(tables):
                if not SAFE_TABLE.fullmatch(table):
                    continue
                cols = table_columns(conn, table)
                item = {
                    "table": table,
                    "columns": sorted(cols),
                    "row_count": int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]),
                    "unique_indexes": unique_indexes(conn, table),
                }
                if table == "collector_events" and "detail_json" in cols:
                    malformed = 0
                    for row in conn.execute('SELECT detail_json FROM collector_events ORDER BY id DESC LIMIT 2000'):
                        try:
                            value = json.loads(row[0] or "{}")
                            if not isinstance(value, dict):
                                malformed += 1
                        except (TypeError, ValueError):
                            malformed += 1
                    item["malformed_detail_json_sampled"] = malformed
                    if malformed:
                        report["issues"].append(f"events_detail_json_malformed:{malformed}")
                if table == "evaluations":
                    results = {
                        str(row[0]): int(row[1])
                        for row in conn.execute("SELECT result, COUNT(*) FROM evaluations GROUP BY result")
                    }
                    item["result_counts"] = results
                    if "family" in cols:
                        item["family_counts"] = {
                            str(row[0] or "unknown"): int(row[1])
                            for row in conn.execute("SELECT family, COUNT(*) FROM evaluations GROUP BY family")
                        }
                    for col in ("point_id", "bus_table", "query_identity", "query_hash", "grid_status", "baseline_id"):
                        if col in cols:
                            item[f"{col}_missing_rows"] = int(conn.execute(
                                f'SELECT COUNT(*) FROM evaluations WHERE {col} IS NULL OR CAST({col} AS TEXT)=""'
                            ).fetchone()[0])
                    item["duplicate_logical_keys"] = int(conn.execute(
                        """SELECT COUNT(*) FROM (
                            SELECT series_id, source_timestamp_ms, rule_id, rule_version
                            FROM evaluations
                            GROUP BY series_id, source_timestamp_ms, rule_id, rule_version
                            HAVING COUNT(*) > 1
                        )"""
                    ).fetchone()[0])
                if table == "core_processing_failures" and "status" in cols:
                    item["status_counts"] = {
                        str(row[0]): int(row[1])
                        for row in conn.execute("SELECT status, COUNT(*) FROM core_processing_failures GROUP BY status")
                    }
                report["tables"].append(item)
    except sqlite3.Error as exc:
        report["issues"].append(f"query_failed:{type(exc).__name__}:{exc}")
    finally:
        conn.close()
    return report


def audit_evaluation_bus_links(bus_path: Path, evaluation_path: Path, *, sample_limit: int = 5000) -> dict[str, Any]:
    """Verify the newest Evaluation rows resolve to their exact Bus table/point."""
    report = {"sample_limit": sample_limit, "checked": 0, "missing_bus_points": 0, "identity_mismatches": 0, "query_hash_mismatches": 0, "issues": []}
    if not bus_path.is_file() or not evaluation_path.is_file():
        report["issues"].append("bus_or_evaluation_database_missing")
        return report
    bus = readonly_connection(bus_path)
    evaluations = readonly_connection(evaluation_path)
    try:
        eval_tables = {str(row[0]) for row in evaluations.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "evaluations" not in eval_tables:
            report["issues"].append("evaluations_table_missing")
            return report
        eval_cols = table_columns(evaluations, "evaluations")
        required = {"bus_table", "point_id", "series_id", "source_timestamp_ms"}
        if not required.issubset(eval_cols):
            report["issues"].append("evaluation_bus_link_columns_missing")
            return report
        rows = evaluations.execute(
            """SELECT series_id, source_timestamp_ms, point_id, bus_table, query_identity, query_hash
               FROM evaluations
               WHERE bus_table IS NOT NULL AND trim(bus_table) != '' AND point_id IS NOT NULL
               ORDER BY evaluation_id DESC LIMIT ?""",
            (int(sample_limit),),
        ).fetchall()
        for row in rows:
            report["checked"] += 1
            table = str(row["bus_table"] or "")
            if not SAFE_TABLE.fullmatch(table):
                report["missing_bus_points"] += 1
                continue
            exists = bus.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not exists:
                report["missing_bus_points"] += 1
                continue
            point = bus.execute(
                f'SELECT series_id, source_timestamp_ms, query_identity, query_hash FROM "{table}" WHERE id=?',
                (int(row["point_id"]),),
            ).fetchone()
            if point is None:
                report["missing_bus_points"] += 1
                continue
            if str(point["series_id"] or "") != str(row["series_id"] or "") or int(point["source_timestamp_ms"] or 0) != int(row["source_timestamp_ms"] or 0):
                report["identity_mismatches"] += 1
            eval_identity = str(row["query_identity"] or "")
            bus_identity = str(point["query_identity"] or "")
            if eval_identity and bus_identity and eval_identity != bus_identity:
                report["identity_mismatches"] += 1
            eval_hash = str(row["query_hash"] or "")
            bus_hash = str(point["query_hash"] or "")
            if eval_hash and bus_hash and eval_hash != bus_hash:
                report["query_hash_mismatches"] += 1
        if report["missing_bus_points"]:
            report["issues"].append("evaluation_points_missing_from_bus")
        if report["identity_mismatches"]:
            report["issues"].append("evaluation_bus_identity_mismatch")
        if report["query_hash_mismatches"]:
            report["issues"].append("evaluation_bus_query_hash_mismatch")
    except sqlite3.Error as exc:
        report["issues"].append(f"evaluation_bus_link_query_failed:{type(exc).__name__}:{exc}")
    finally:
        evaluations.close()
        bus.close()
    return report


def audit_registry(collector: dict[str, Any]) -> dict[str, Any]:
    rows = [row for row in collector.get("series", []) if isinstance(row, dict)]
    seen_series: set[str] = set()
    seen_tables: set[str] = set()
    seen_folders: set[str] = set()
    issues: list[str] = []
    items: list[dict[str, Any]] = []
    for row in rows:
        sid = str(row.get("series_id") or "").strip()
        table = str(row.get("bus_table") or "").strip()
        folder = str(row.get("baseline_folder") or "").strip()
        query_value = str(row.get("query_file") or "").replace("\\", "/")
        query_name = Path(query_value).name
        query_path = (ROOT / "config" / "queries" / query_name).resolve()
        enabled = row.get("enabled") is True
        for label, value, seen in (("series", sid, seen_series), ("table", table.casefold(), seen_tables), ("folder", folder.casefold(), seen_folders)):
            if not value:
                issues.append(f"registry_{label}_missing:{sid or query_name}")
            elif value in seen:
                issues.append(f"registry_duplicate_{label}:{value}")
            seen.add(value)
        if not SAFE_TABLE.fullmatch(table):
            issues.append(f"registry_invalid_bus_table:{sid}:{table}")
        if not SAFE_FOLDER.fullmatch(folder):
            issues.append(f"registry_invalid_baseline_folder:{sid}:{folder}")
        query_exists = query_path.is_file()
        query_hash = sha256_file(query_path) if query_exists else None
        if not query_exists:
            issues.append(f"registry_query_file_missing:{sid}:{query_name}")
        items.append({
            "series_id": sid,
            "enabled": enabled,
            "bus_table": table,
            "baseline_folder": folder,
            "query_file": relative(query_path) if query_exists else query_name,
            "query_file_exists": query_exists,
            "query_sha256": query_hash,
            "query_identity": str(row.get("source_query_key") or query_value or sid),
            "dashboard_uid": str(row.get("dashboard_uid") or ""),
            "panel_id": row.get("panel_id"),
            "itemid": str(row.get("itemid") or ""),
        })
    return {
        "total_series": len(rows),
        "enabled_series": sum(1 for item in items if item["enabled"]),
        "disabled_series": sum(1 for item in items if not item["enabled"]),
        "unique_bus_tables": len(seen_tables),
        "unique_baseline_folders": len(seen_folders),
        "items": items,
        "issues": issues,
    }


def audit_artifacts(registry: dict[str, Any]) -> dict[str, Any]:
    panels: list[dict[str, Any]] = []
    for item in registry.get("items", []):
        if not item.get("enabled"):
            continue
        folder = str(item["baseline_folder"])
        series_id = str(item["series_id"])
        baseline_dir = ROOT / "data" / "baseline" / folder
        historical_dir = ROOT / "data" / "historical" / folder
        baseline_active = baseline_dir / "active.json"
        historical_active = historical_dir / "active.json"
        panel: dict[str, Any] = {
            "series_id": series_id,
            "panel_folder": folder,
            "baseline": {"active": False, "versions": 0},
            "historical": {"active": False, "versions": 0},
        }
        if baseline_dir.is_dir():
            panel["baseline"]["versions"] = len([
                path for path in (baseline_dir / "versions").iterdir()
                if path.is_dir()
            ]) if (baseline_dir / "versions").is_dir() else 0
        if baseline_active.is_file():
            try:
                pointer = read_json(baseline_active)
                baseline_id = str(pointer.get("baseline_id") or "")
                if not SAFE_VERSION.fullmatch(baseline_id):
                    raise ValueError(f"unsafe active Baseline ID: {baseline_id!r}")
                version = baseline_dir / "versions" / baseline_id
                manifest_path = version / "manifest.json"
                artifact_path = version / "baseline.parquet"
                manifest = read_json(manifest_path)
                expected = str((manifest.get("artifact") or {}).get("sha256") or "")
                actual = sha256_file(artifact_path) if artifact_path.is_file() else ""
                panel["baseline"].update({
                    "active": True,
                    "baseline_id": baseline_id,
                    "manifest": relative(manifest_path),
                    "artifact": relative(artifact_path),
                    "artifact_exists": artifact_path.is_file(),
                    "artifact_sha256_matches": bool(expected and expected == actual),
                    "manifest_series_id_matches": str(manifest.get("series_id") or "") == series_id,
                    "query_identity": manifest.get("query_identity"),
                    "query_identity_matches_registry": str(manifest.get("query_identity") or "") == str(item.get("query_identity") or ""),
                    "query_hash": manifest.get("query_hash"),
                    "ready_slots": manifest.get("ready_slots"),
                    "total_slots": manifest.get("total_slots"),
                    "ready_ratio": manifest.get("ready_ratio"),
                    "source_provenance_present": isinstance(manifest.get("source_provenance"), dict),
                })
                provenance = manifest.get("source_provenance") if isinstance(manifest.get("source_provenance"), dict) else None
                if provenance:
                    source_checks = {}
                    for label, path_key, hash_key in (
                        ("historical_parquet", "historical_parquet", "historical_parquet_sha256"),
                        ("history_manifest", "history_manifest", "history_manifest_sha256"),
                        ("raw_csv", "raw_csv", "raw_csv_sha256"),
                        ("raw_metadata", "raw_metadata", "raw_metadata_sha256"),
                    ):
                        source_path = project_path(provenance.get(path_key))
                        expected_source_hash = str(provenance.get(hash_key) or "")
                        exists = source_path.is_file()
                        matches = bool(exists and expected_source_hash and sha256_file(source_path) == expected_source_hash)
                        source_checks[label] = {"path": relative(source_path), "exists": exists, "sha256_matches": matches}
                    query = provenance.get("query_definition") if isinstance(provenance.get("query_definition"), dict) else {}
                    query_path = project_path(Path("config/queries") / Path(str(query.get("file") or "")).name)
                    query_hash = str(query.get("sha256") or "")
                    source_checks["query_definition"] = {
                        "path": relative(query_path), "exists": query_path.is_file(),
                        "sha256_matches": bool(query_path.is_file() and query_hash and sha256_file(query_path) == query_hash),
                    }
                    query_snapshot_path = project_path(query.get("snapshot"))
                    query_snapshot_hash = str(query.get("snapshot_sha256") or query_hash)
                    source_checks["query_definition_snapshot"] = {
                        "path": relative(query_snapshot_path), "exists": query_snapshot_path.is_file(),
                        "sha256_matches": bool(query_snapshot_path.is_file() and query_snapshot_hash and sha256_file(query_snapshot_path) == query_snapshot_hash),
                    }
                    history_manifest_file = project_path(provenance.get("history_manifest"))
                    try:
                        history_payload = read_json(history_manifest_file)
                        collection_payload = history_payload.get("collection") if isinstance(history_payload.get("collection"), dict) else {}
                        collection_manifest_file = project_path(collection_payload.get("manifest_path"))
                        collection_manifest_hash = str(collection_payload.get("manifest_sha256") or "")
                        source_checks["collection_manifest"] = {
                            "path": relative(collection_manifest_file),
                            "exists": collection_manifest_file.is_file(),
                            "sha256_matches": bool(collection_manifest_file.is_file() and collection_manifest_hash and sha256_file(collection_manifest_file) == collection_manifest_hash),
                        }
                    except Exception as exc:
                        source_checks["collection_manifest"] = {"exists": False, "sha256_matches": False, "error": f"{type(exc).__name__}:{exc}"}
                    panel["baseline"]["source_checks"] = source_checks
                    if not all(value["exists"] and value["sha256_matches"] for value in source_checks.values()):
                        panel["baseline"]["issue"] = "baseline_source_lineage_missing_or_checksum_mismatch"
                if not artifact_path.is_file() or not expected or expected != actual:
                    panel["baseline"]["issue"] = "active_baseline_artifact_missing_or_checksum_mismatch"
                if str(manifest.get("series_id") or "") != series_id:
                    panel["baseline"]["issue"] = "active_baseline_series_id_mismatch"
                if str(manifest.get("query_identity") or "") != str(item.get("query_identity") or ""):
                    panel["baseline"]["issue"] = "active_baseline_query_identity_mismatch"
            except Exception as exc:
                panel["baseline"]["issue"] = f"{type(exc).__name__}:{exc}"
        if historical_dir.is_dir():
            panel["historical"]["versions"] = len([
                path for path in (historical_dir / "versions").iterdir()
                if path.is_dir()
            ]) if (historical_dir / "versions").is_dir() else 0
        if historical_active.is_file():
            try:
                pointer = read_json(historical_active)
                history_id = str(pointer.get("history_version_id") or "")
                if not SAFE_VERSION.fullmatch(history_id):
                    raise ValueError(f"unsafe active history version ID: {history_id!r}")
                version = historical_dir / "versions" / history_id
                manifest_path = version / "manifest.json"
                manifest = read_json(manifest_path)
                artifact = version / "historical.parquet"
                expected = str((manifest.get("prepared_artifacts") or {}).get("parquet_sha256") or "")
                actual = sha256_file(artifact) if artifact.is_file() else ""
                panel["historical"].update({
                    "active": True,
                    "history_version_id": history_id,
                    "manifest": relative(manifest_path),
                    "artifact": relative(artifact),
                    "artifact_exists": artifact.is_file(),
                    "artifact_sha256_matches": bool(expected and expected == actual),
                    "manifest_series_id_matches": str(manifest.get("series_id") or "") == series_id,
                    "rows": (manifest.get("prepared_artifacts") or {}).get("rows"),
                    "query_identity": manifest.get("query_identity"),
                    "query_identity_matches_registry": str(manifest.get("query_identity") or "") == str(item.get("query_identity") or ""),
                    "query_hash": (manifest.get("query_definition") or {}).get("sha256"),
                })
                collection = manifest.get("collection") if isinstance(manifest.get("collection"), dict) else {}
                query_definition = manifest.get("query_definition") if isinstance(manifest.get("query_definition"), dict) else {}
                history_checks = {}
                for label, path_key, hash_key in (
                    ("raw_csv", "raw_csv", "raw_csv_sha256"),
                    ("raw_metadata", "raw_metadata", "raw_metadata_sha256"),
                    ("collection_manifest", "manifest_path", "manifest_sha256"),
                ):
                    source_path = project_path(collection.get(path_key))
                    source_hash = str(collection.get(hash_key) or "")
                    exists = source_path.is_file()
                    matches = bool(exists and source_hash and sha256_file(source_path) == source_hash)
                    history_checks[label] = {"path": relative(source_path), "exists": exists, "sha256_matches": matches}
                current_query_hash = str(item.get("query_sha256") or "")
                history_query_hash = str(query_definition.get("sha256") or "")
                history_checks["registry_query"] = {
                    "current_sha256": current_query_hash,
                    "history_sha256": history_query_hash,
                    "matches": bool(current_query_hash and current_query_hash == history_query_hash),
                }
                query_snapshot_path = project_path(version / str(query_definition.get("snapshot") or ""))
                query_snapshot_hash = str(query_definition.get("snapshot_sha256") or history_query_hash)
                history_checks["query_definition_snapshot"] = {
                    "path": relative(query_snapshot_path), "exists": query_snapshot_path.is_file(),
                    "sha256_matches": bool(query_snapshot_path.is_file() and query_snapshot_hash and sha256_file(query_snapshot_path) == query_snapshot_hash),
                }
                panel["historical"]["source_checks"] = history_checks
                if (
                    not artifact.is_file() or not expected or expected != actual
                    or str(manifest.get("series_id") or "") != series_id
                    or str(manifest.get("query_identity") or "") != str(item.get("query_identity") or "")
                    or not all(value.get("exists") and value.get("sha256_matches") for key, value in history_checks.items() if key != "registry_query")
                    or not history_checks["registry_query"]["matches"]
                ):
                    panel["historical"]["issue"] = "active_history_artifact_or_source_lineage_invalid"
            except Exception as exc:
                panel["historical"]["issue"] = f"{type(exc).__name__}:{exc}"
        panel["legacy_historical_mirror_exists"] = (
            historical_dir / f"{series_id.lower()}_historical.parquet"
        ).is_file()
        panels.append(panel)
    return {"enabled_panels": len(panels), "panels": panels}


def main() -> int:
    report: dict[str, Any] = {
        "schema_version": 1,
        "generated_at_utc": utc_now(),
        "project_root": str(ROOT),
        "issues": [],
    }
    try:
        collector = read_json(ROOT / "config" / "collector.json")
        core = read_json(ROOT / "config" / "core.json")
    except Exception as exc:
        print(f"FATAL: configuration could not be read: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    registry = audit_registry(collector)
    report["registry"] = registry
    report["issues"].extend(registry["issues"])
    registry_tables = [
        {"series_id": item["series_id"], "bus_table": item["bus_table"], "enabled": item["enabled"]}
        for item in registry["items"]
    ]
    stores = core.get("stores") or {}
    bus_cfg = collector.get("bus") or {}
    events_value = collector.get("events") or collector.get("events_store") or "data/events/collector_events.sqlite"
    if isinstance(events_value, dict):
        events_value = events_value.get("sqlite_path") or events_value.get("path") or "data/events/collector_events.sqlite"
    database_specs = [
        (project_path(bus_cfg.get("sqlite_path"), "data/bus/points.sqlite"), "point_bus", registry_tables),
        (project_path(events_value, "data/events/collector_events.sqlite"), "events", None),
        (project_path(stores.get("evaluations_sqlite"), "data/core/detections.sqlite"), "evaluations", None),
        (project_path(stores.get("alerts_sqlite"), "data/core/alerts.sqlite"), "core_state", None),
    ]
    databases = [
        audit_database(path, kind, tables)
        for path, kind, tables in database_specs
    ]
    report["databases"] = databases
    for db in databases:
        report["issues"].extend(f"{db['kind']}:{issue}" for issue in db.get("issues", []))
    report["evaluation_bus_links"] = audit_evaluation_bus_links(database_specs[0][0], database_specs[2][0])
    report["issues"].extend(f"evaluation_bus_links:{issue}" for issue in report["evaluation_bus_links"].get("issues", []))

    artifacts = audit_artifacts(registry)
    report["artifacts"] = artifacts
    for panel in artifacts["panels"]:
        for group in ("baseline", "historical"):
            issue = (panel.get(group) or {}).get("issue")
            if issue:
                report["issues"].append(f"{group}:{panel['series_id']}:{issue}")

    report["summary"] = {
        "registry_enabled_series": registry["enabled_series"],
        "registry_total_series": registry["total_series"],
        "database_files_present": sum(1 for item in databases if item["exists"]),
        "database_files_expected": len(databases),
        "database_integrity_ok": sum(1 for item in databases if item.get("integrity_check") == ["ok"]),
        "active_baselines": sum(1 for item in artifacts["panels"] if item["baseline"].get("active")),
        "active_historical_versions": sum(1 for item in artifacts["panels"] if item["historical"].get("active")),
        "panels_missing_baseline": sum(1 for item in artifacts["panels"] if not item["baseline"].get("active")),
        "panels_missing_historical_version": sum(1 for item in artifacts["panels"] if not item["historical"].get("active")),
        "issue_count": len(report["issues"]),
    }

    out_dir = ROOT / "data" / "reports" / "storage_audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    versioned = out_dir / f"storage_audit_{stamp}.json"
    latest = out_dir / "latest.json"
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    for target in (versioned, latest):
        temporary = target.with_name(f".{target.name}.{stamp}.tmp")
        temporary.write_text(payload, encoding="utf-8")
        temporary.replace(target)

    print("=" * 76)
    print("TRAFFICWATCH · READ-ONLY STORAGE AUDIT")
    print("=" * 76)
    print(f"Registry              : {registry['enabled_series']} enabled / {registry['total_series']} total")
    print(f"SQLite files          : {report['summary']['database_files_present']} / {len(databases)} present")
    print(f"Integrity checks OK   : {report['summary']['database_integrity_ok']} / {len(databases)}")
    print(f"Active Baselines      : {report['summary']['active_baselines']} / {artifacts['enabled_panels']}")
    print(f"Versioned Histories   : {report['summary']['active_historical_versions']} / {artifacts['enabled_panels']}")
    print(f"Issues                 : {len(report['issues'])}")
    print(f"Latest report          : {relative(latest)}")
    if report["issues"]:
        for issue in report["issues"][:50]:
            print(f"  - {issue}")
        if len(report["issues"]) > 50:
            print(f"  ... and {len(report['issues']) - 50} more")
    print("=" * 76)
    return 0 if not report["issues"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
