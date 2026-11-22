"""Load config/core.json — NOC-editable thresholds and toggles.

Canonical product path (core.json >= 3.1) evaluates only three rules via
core.rules.canonical. Legacy detector/alert_policy sections are optional.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from core.rules.config_rules import (
    RuleConfigError,
    default_rules_section,
    migrate_l1_thresholds_into_rules,
    validate_rules_section,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "core.json"
COLLECTOR_CONFIG_PATH = ROOT / "config" / "collector.json"


class ConfigurationError(Exception):
    """Raised when core.json is missing, unreadable, or structurally invalid."""


def resolve_path(rel: str) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path.resolve()


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def validate_core_config(cfg: dict[str, Any]) -> None:
    """Validate the runtime-critical Core configuration before any DB is opened."""
    if not isinstance(cfg, dict):
        raise ConfigurationError("core config must be an object")

    def walk(value: Any, path: str = "core") -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ConfigurationError(f"{path} must be finite")

    def require_object(parent: dict[str, Any], key: str, path: str) -> dict[str, Any]:
        value = parent.get(key)
        if not isinstance(value, dict):
            raise ConfigurationError(f"{path} must be an object")
        return value

    def require_text(parent: dict[str, Any], key: str, path: str) -> None:
        value = parent.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ConfigurationError(f"{path} must be a non-empty string")

    def require_integer(
        parent: dict[str, Any], key: str, path: str, *, minimum: int, maximum: int | None = None,
    ) -> None:
        value = parent.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigurationError(f"{path} must be an integer")
        if value < minimum or (maximum is not None and value > maximum):
            bound = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
            raise ConfigurationError(f"{path} must be {bound}")

    def require_positive_number(parent: dict[str, Any], key: str, path: str) -> None:
        value = parent.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigurationError(f"{path} must be a positive finite number")
        if not math.isfinite(float(value)) or float(value) <= 0:
            raise ConfigurationError(f"{path} must be a positive finite number")

    walk(cfg)

    bus = require_object(cfg, "bus", "bus")
    baseline = require_object(cfg, "baseline", "baseline")
    stores = require_object(cfg, "stores", "stores")
    time_cfg = require_object(cfg, "time", "time")
    worker = require_object(cfg, "worker", "worker")
    status = require_object(cfg, "system_status", "system_status")

    freshness = cfg.get("freshness")
    if freshness is not None:
        if not isinstance(freshness, dict):
            raise ConfigurationError("freshness must be an object")
        for key in ("max_source_age_seconds", "max_future_skew_seconds"):
            if key in freshness:
                value = freshness[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0:
                    raise ConfigurationError(f"freshness.{key} must be a finite non-negative number")
        by_series = freshness.get("by_series", {})
        if not isinstance(by_series, dict):
            raise ConfigurationError("freshness.by_series must be an object")
        for sid, series_freshness in by_series.items():
            if not isinstance(sid, str) or not sid.strip() or not isinstance(series_freshness, dict):
                raise ConfigurationError("freshness.by_series entries must map non-empty series IDs to objects")
            for key in ("max_source_age_seconds", "max_future_skew_seconds"):
                if key in series_freshness:
                    value = series_freshness[key]
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0:
                        raise ConfigurationError(f"freshness.by_series.{sid}.{key} must be a finite non-negative number")

    if not isinstance(cfg.get("version"), (str, int, float)) or isinstance(cfg.get("version"), bool):
        raise ConfigurationError("version must be a string or number")

    if "batch_size" in bus:
        require_integer(bus, "batch_size", "bus.batch_size", minimum=1, maximum=10000)
    require_text(baseline, "root", "baseline.root")
    for key in ("path", "csv_fallback", "runtime_status_path"):
        if key in baseline and baseline[key] is not None:
            require_text(baseline, key, f"baseline.{key}")
    if "auto_discover" in baseline and not isinstance(baseline["auto_discover"], bool):
        raise ConfigurationError("baseline.auto_discover must be a boolean")

    require_text(stores, "evaluations_sqlite", "stores.evaluations_sqlite")
    require_text(stores, "alerts_sqlite", "stores.alerts_sqlite")
    if "reports_dir" in stores:
        require_text(stores, "reports_dir", "stores.reports_dir")

    if time_cfg.get("timezone") != "Asia/Tehran":
        raise ConfigurationError("time.timezone must be Asia/Tehran for the configured Grid contract")
    require_integer(time_cfg, "slot_minutes", "time.slot_minutes", minimum=1)
    if time_cfg["slot_minutes"] != 2:
        raise ConfigurationError("time.slot_minutes must be 2 for the configured 2-minute Grid")
    if str(time_cfg.get("weekday_start") or "").strip().lower() != "saturday":
        raise ConfigurationError("time.weekday_start must be saturday")

    require_positive_number(worker, "poll_seconds", "worker.poll_seconds")
    require_integer(worker, "batch_size", "worker.batch_size", minimum=1, maximum=10000)
    if "max_processing_attempts" in worker:
        require_integer(
            worker, "max_processing_attempts", "worker.max_processing_attempts",
            minimum=1, maximum=100,
        )

    defaults = require_object(status, "defaults", "system_status.defaults")
    overrides = status.get("series_overrides", {})
    if not isinstance(overrides, dict):
        raise ConfigurationError("system_status.series_overrides must be an object")
    for label, mapping in [("system_status.defaults", defaults)] + [
        (f"system_status.series_overrides.{sid}", value)
        for sid, value in overrides.items()
    ]:
        if not isinstance(mapping, dict):
            raise ConfigurationError(f"{label} must be an object")
        integer_fields = {
            "expected_lag_seconds",
            "lag_slack_seconds",
            "warn_after_missed_slots",
            "critical_after_missed_slots",
            "interval_seconds",
            "never_seen_warn_after_seconds",
            "never_seen_critical_after_seconds",
        }
        for key, value in mapping.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigurationError(f"{label}.{key} must be a finite non-negative number")
            if not math.isfinite(float(value)) or float(value) < 0:
                raise ConfigurationError(f"{label}.{key} must be a finite non-negative number")
            if key in integer_fields and not isinstance(value, int):
                raise ConfigurationError(f"{label}.{key} must be an integer number of seconds/slots")
            if key == "interval_seconds" and value < 1:
                raise ConfigurationError(f"{label}.interval_seconds must be a positive number of seconds")

        warn_slots = mapping.get("warn_after_missed_slots", defaults.get("warn_after_missed_slots", 2))
        critical_slots = mapping.get("critical_after_missed_slots", defaults.get("critical_after_missed_slots", 2))
        if isinstance(warn_slots, int) and isinstance(critical_slots, int) and critical_slots < warn_slots:
            raise ConfigurationError(f"{label}.critical_after_missed_slots must be >= warn_after_missed_slots")
        never_warn = mapping.get("never_seen_warn_after_seconds", defaults.get("never_seen_warn_after_seconds", 600))
        never_critical = mapping.get("never_seen_critical_after_seconds", defaults.get("never_seen_critical_after_seconds", 900))
        if isinstance(never_warn, int) and isinstance(never_critical, int) and never_critical < never_warn:
            raise ConfigurationError(f"{label}.never_seen_critical_after_seconds must be >= never_seen_warn_after_seconds")

    rules = cfg.get("rules")
    if not isinstance(rules, (dict, list)):
        raise ConfigurationError("rules must be an object or canonical rules array")


def normalize_canonical_rules(cfg: dict[str, Any]) -> dict[str, Any]:
    """Attach validated canonical rules list under cfg['_canonical_rules']."""
    # Validate per-series references against the full Collector Registry, not
    # only enabled series. Disabling a Series is temporary: its rule overrides
    # must remain dormant and reusable when the Series is enabled again.
    registered_series: set[str] = set()
    try:
        coll = load_collector_config_required()
        for item in coll.get("series") or []:
            if isinstance(item, dict) and item.get("series_id"):
                registered_series.add(str(item["series_id"]))
    except Exception:
        for sid, scfg in (cfg.get("series") or {}).items():
            if isinstance(scfg, dict):
                registered_series.add(str(sid))

    section = cfg.get("rules")
    if section is None:
        rules = default_rules_section()["rules"]
    elif isinstance(section, dict) and "rules" in section:
        rules = section.get("rules")
    elif isinstance(section, list):
        rules = section
    else:
        raise ConfigurationError("core.json rules must be a list or {rules: [...]}")

    try:
        normalized = validate_rules_section(rules, active_series_ids=registered_series or None)
        normalized = migrate_l1_thresholds_into_rules(
            normalized,
            cfg.get("series") or {},
            cfg.get("defaults") or {},
        )
        normalized = validate_rules_section(normalized, active_series_ids=registered_series or None)
    except RuleConfigError as exc:
        raise ConfigurationError(str(exc)) from exc
    cfg["_canonical_rules"] = normalized
    return cfg


def load_core_config_snapshot(path: Path | None = None) -> tuple[dict[str, Any], str, int]:
    """Read one atomic file snapshot and return config, SHA-256 and mtime_ns."""
    p = path or CONFIG_PATH
    if not p.is_file():
        raise ConfigurationError(f"Core config not found: {p}")
    try:
        with p.open("rb") as handle:
            raw = handle.read()
            mtime_ns = int(os.fstat(handle.fileno()).st_mtime_ns)
        cfg = json.loads(raw.decode("utf-8"))
    except OSError as exc:
        raise ConfigurationError(f"Cannot read core config: {exc}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ConfigurationError(f"Invalid JSON/UTF-8 in core config: {exc}") from exc
    if not isinstance(cfg, dict):
        raise ConfigurationError("core.json must be a JSON object")
    try:
        validate_core_config(cfg)
        cfg = normalize_canonical_rules(cfg)
    except ConfigurationError:
        raise
    except Exception as exc:
        raise ConfigurationError(f"Invalid core config: {exc}") from exc
    return cfg, hashlib.sha256(raw).hexdigest(), mtime_ns


def load_core_config(path: Path | None = None) -> dict[str, Any]:
    cfg, _revision, _mtime_ns = load_core_config_snapshot(path)
    return cfg


def load_collector_config_required(path: Path | None = None) -> dict[str, Any]:
    """Load and validate the shared Collector Registry."""
    p = path or COLLECTOR_CONFIG_PATH
    if not p.is_file():
        raise ConfigurationError(f"Collector Registry not found: {p}")
    try:
        with p.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ConfigurationError(f"Cannot read Collector Registry {p}: {exc}") from exc
    try:
        from collector.config_loader import validate_collector_registry, RegistryError
        return validate_collector_registry(data, path_hint=p)
    except Exception as exc:
        from collector.config_loader import RegistryError as _RE
        if isinstance(exc, _RE) or exc.__class__.__name__ == "RegistryError":
            raise ConfigurationError(str(exc)) from exc
        if not isinstance(data, dict):
            raise ConfigurationError(f"Collector Registry must be a JSON object: {p}") from exc
        raise ConfigurationError(f"Collector Registry validation failed: {exc}") from exc


def collector_bus_settings(cfg: dict[str, Any]) -> tuple[Path, dict[str, str]]:
    """Resolve the shared SQLite path and each enabled series' Registry table."""
    bus = cfg.get("bus")
    if not isinstance(bus, dict):
        raise ConfigurationError("Collector Registry bus section is missing or invalid")
    raw_path = bus.get("sqlite_path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ConfigurationError("Collector Registry bus.sqlite_path must be a non-empty path")
    db_path = resolve_path(raw_path.strip())
    if db_path.exists() and db_path.is_dir():
        raise ConfigurationError(f"Collector Registry bus.sqlite_path points to a directory: {db_path}")
    raw_series = cfg.get("series")
    if not isinstance(raw_series, list):
        raise ConfigurationError("Collector Registry series must be an array")
    tables: dict[str, str] = {}
    table_pattern = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    for index, item in enumerate(raw_series):
        if not isinstance(item, dict) or item.get("enabled") is False:
            continue
        sid = str(item.get("series_id") or "").strip()
        table = item.get("bus_table")
        if not sid:
            raise ConfigurationError(
                f"Collector Registry series[{index}].series_id is required for an enabled series"
            )
        if not isinstance(table, str) or not table_pattern.fullmatch(table):
            raise ConfigurationError(
                f"Collector Registry series[{index}] ({sid}).bus_table is missing or invalid: {table!r}"
            )
        if sid in tables:
            raise ConfigurationError(f"Duplicate enabled series_id in Collector Registry: {sid}")
        tables[sid] = table
    if not tables:
        raise ConfigurationError("Collector Registry contains no enabled series with Bus tables")
    return db_path, tables


def baseline_detect_enabled(cfg: dict[str, Any]) -> bool:
    bd = cfg.get("baseline_detect")
    if isinstance(bd, dict) and "enabled" in bd:
        return bool(bd.get("enabled"))
    return True


def series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any] | None:
    """Legacy per-series detector/alert_policy resolver (optional)."""
    series_map = cfg.get("series") if isinstance(cfg.get("series"), dict) else {}
    baseline_detect = cfg.get("baseline_detect") if isinstance(cfg.get("baseline_detect"), dict) else {}
    legacy_series = baseline_detect.get("series") if isinstance(baseline_detect.get("series"), dict) else {}
    if series_id not in series_map and series_id not in legacy_series:
        return None
    canonical = series_map.get(series_id) if isinstance(series_map.get(series_id), dict) else {}
    legacy = legacy_series.get(series_id) if isinstance(legacy_series.get(series_id), dict) else {}
    enabled = canonical.get("enabled", legacy.get("enabled", True))
    if enabled is False or (not canonical and not legacy):
        return None
    return {
        "series_id": series_id,
        "enabled": True,
        "detectors": {},
        "alert_policy": {"enabled": True},
    }


def series_config_sources(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    return {"mode": "canonical_rules_only"}


def effective_series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    """Monitoring/status view for a series.

    Canonical product path (core.json >= 3.1) does not require a parallel
    core.json series/alert_policy catalog. Registry series are treated as
    enabled when the optional baseline_detect master switch is on (default True).
    """
    resolved = series_config(cfg, series_id)
    master_enabled = baseline_detect_enabled(cfg)
    series_map = cfg.get("series") if isinstance(cfg.get("series"), dict) else {}
    baseline_detect = cfg.get("baseline_detect") if isinstance(cfg.get("baseline_detect"), dict) else {}
    legacy_series = baseline_detect.get("series") if isinstance(baseline_detect.get("series"), dict) else {}
    has_legacy_catalog = bool(series_map or legacy_series)

    if has_legacy_catalog:
        configured = resolved is not None
        policy = (resolved or {}).get("alert_policy") or {}
        policy_enabled = bool(policy.get("enabled", True)) if configured else False
        enabled = bool(master_enabled and configured and policy_enabled)
        sources = series_config_sources(cfg, series_id)
    else:
        configured = True
        policy_enabled = True
        enabled = bool(master_enabled)
        resolved = resolved or {
            "series_id": series_id,
            "enabled": True,
            "detectors": {},
            "alert_policy": {"enabled": True},
            "mode": "canonical_rules_only",
        }
        sources = {"mode": "canonical_rules_only"}

    return {
        "series_id": series_id,
        "master_enabled": master_enabled,
        "configured": configured,
        "policy_enabled": policy_enabled,
        "enabled": enabled,
        "config": resolved,
        "sources": sources,
    }


def ops_series_override(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    """Return merged ops_monitor defaults + series_overrides[series_id]."""
    ops = cfg.get("ops_monitor") if isinstance(cfg.get("ops_monitor"), dict) else {}
    out: dict[str, Any] = {
        "expected_lag_seconds": ops.get("expected_lag_seconds"),
        "point_change": deepcopy(ops.get("point_change") or {}),
        "missing_data": deepcopy(ops.get("missing_data") or {}),
        "flatline": deepcopy(ops.get("flatline") or {}),
    }
    overrides = ops.get("series_overrides") if isinstance(ops.get("series_overrides"), dict) else {}
    ov = overrides.get(series_id) if isinstance(overrides.get(series_id), dict) else {}
    if not ov:
        return out
    for key in ("expected_lag_seconds",):
        if key in ov:
            out[key] = ov[key]
    for key in ("point_change", "missing_data", "flatline"):
        if isinstance(ov.get(key), dict):
            out[key] = _deep_merge(out.get(key) or {}, ov[key])
    return out
