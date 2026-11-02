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
    """Lightweight structural validation for the canonical path."""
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

    walk(cfg)

    for section in ("bus", "baseline", "stores", "time", "worker", "system_status", "rules"):
        value = cfg.get(section)
        if value is not None and not isinstance(value, dict):
            # rules may also be a bare list historically
            if section == "rules" and isinstance(value, list):
                continue
            raise ConfigurationError(f"{section} must be an object")


def normalize_canonical_rules(cfg: dict[str, Any]) -> dict[str, Any]:
    """Attach validated canonical rules list under cfg['_canonical_rules']."""
    active_series: set[str] = set()
    try:
        coll = load_collector_config_required()
        for item in coll.get("series") or []:
            if isinstance(item, dict) and item.get("enabled", True) and item.get("series_id"):
                active_series.add(str(item["series_id"]))
    except Exception:
        for sid, scfg in (cfg.get("series") or {}).items():
            if isinstance(scfg, dict) and scfg.get("enabled", True):
                active_series.add(str(sid))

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
        normalized = validate_rules_section(rules, active_series_ids=active_series or None)
        normalized = migrate_l1_thresholds_into_rules(
            normalized,
            cfg.get("series") or {},
            cfg.get("defaults") or {},
        )
        normalized = validate_rules_section(normalized, active_series_ids=active_series or None)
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
        raise ConfigurationError(f"Invalid JSON/UTF-8 in core config: {exc}") from exp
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
