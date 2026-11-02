"""Load config/core.json — NOC-editable thresholds and toggles."""

from __future__ import annotations

import hashlib
import json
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


def _normalize_legacy_multi_window_directions(cfg: dict[str, Any]) -> None:
    """Remove directions that older editors allowed but MultiWindowGate never executed.

    This is a read-time compatibility migration only: the raw file is not
    modified and its revision remains the SHA-256 of the bytes on disk.
    Direct validation and new dashboard saves remain strict.
    """
    multi = cfg.get("multi_window")
    if not isinstance(multi, dict):
        return

    unsupported_legacy = {"MISSING", "HARD_ZERO", "HARD_CLIP"}

    root_directions = multi.get("apply_to_directions")
    if isinstance(root_directions, list):
        supported = [
            direction for direction in root_directions
            if direction not in unsupported_legacy
        ]
        # An empty list means "all supported directions" in MultiWindowGate.
        multi["apply_to_directions"] = supported or None

    overrides = multi.get("series_overrides")
    if not isinstance(overrides, dict):
        return
    for override in overrides.values():
        if not isinstance(override, dict):
            continue
        directions = override.get("apply_to_directions")
        if not isinstance(directions, list):
            continue
        supported = [
            direction for direction in directions
            if direction not in unsupported_legacy
        ]
        if supported:
            override["apply_to_directions"] = supported
        else:
            # No supported explicit directions means inherit global policy.
            override.pop("apply_to_directions", None)


def load_core_config_snapshot(path: Path | None = None) -> tuple[dict[str, Any], str, int]:
    """Read one atomic file snapshot and return config, SHA-256 and mtime_ns.

    Hash and parse bytes from the same open descriptor so an atomic replace
    during a Worker reload cannot make the reported revision lie about the
    configuration that was actually loaded.
    """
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
    # Upgrade legacy dashboard values before validation so existing production
    # files keep loading after MISSING/HARD directions were removed from the
    # sample-based Multi-window feature. New writes are still strictly checked.
    _normalize_legacy_multi_window_directions(cfg)
    try:
        validate_core_config(cfg)
        cfg = normalize_canonical_rules(cfg)
    except ConfigurationError:
        raise
    except Exception as exc:
        raise ConfigurationError(f"Invalid core config: {exc}") from exc
    return cfg, hashlib.sha256(raw).hexdigest(), mtime_ns



def normalize_canonical_rules(cfg: dict[str, Any]) -> dict[str, Any]:
    """Attach validated canonical rules list under cfg['_canonical_rules'] (C1.4.4)."""
    active_series: set[str] = set()
    try:
        from core.config import load_collector_config_required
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
        # re-validate after migration seeds
        normalized = validate_rules_section(normalized, active_series_ids=active_series or None)
    except RuleConfigError as exc:
        raise ConfigurationError(str(exc)) from exc
    cfg["_canonical_rules"] = normalized
    return cfg

def load_core_config(path: Path | None = None) -> dict[str, Any]:
    """Load and validate core.json."""
    cfg, _revision, _mtime_ns = load_core_config_snapshot(path)
    return cfg


def load_collector_config_required(path: Path | None = None) -> dict[str, Any]:
    """Load and validate the shared Collector Registry; Core never invents Bus routes."""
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
        # RegistryError and any validation failure become ConfigurationError for Core startup
        from collector.config_loader import RegistryError as _RE
        if isinstance(exc, _RE) or exc.__class__.__name__ == "RegistryError":
            raise ConfigurationError(str(exc)) from exc
        # If collector package import fails in constrained environments, run minimal checks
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
            raise ConfigurationError(f"Collector Registry series[{index}].series_id is required for an enabled series")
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


def resolve_path(rel: str) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path.resolve()


def validate_core_config(cfg: dict[str, Any]) -> None:
    """Validate known Core configuration shapes and safety-critical values.

    Unknown keys remain allowed for forward compatibility, but known sections
    are validated recursively enough to prevent malformed dashboard saves from
    reaching the worker and failing later in a hot-reload cycle.
    """
    import math

    if not isinstance(cfg, dict):
        raise ConfigurationError("core config must be an object")

    object_sections = (
        "bus", "baseline", "stores", "time", "worker", "defaults",
        "baseline_detect", "ops_monitor", "series", "hard_rules", "drift",
        "multi_window", "feedback", "replay", "regression", "shadow_mode",
        "shadow_store", "system_status", "series_profiles", "feedback_tune", "notify",
        "maintenance", "alert_taxonomy",
    )
    for section in object_sections:
        value = cfg.get(section)
        if value is not None and not isinstance(value, dict):
            raise ConfigurationError(f"{section} must be an object")

    def validate_finite_tree(value: Any, path: str = "core") -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                validate_finite_tree(child, f"{path}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                validate_finite_tree(child, f"{path}[{index}]")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ConfigurationError(f"{path} must be finite")

    validate_finite_tree(cfg)

    def require_object(parent: dict[str, Any], key: str, path: str) -> dict[str, Any] | None:
        value = parent.get(key)
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ConfigurationError(f"{path} must be an object")
        return value

    def require_bool(parent: dict[str, Any], key: str, path: str) -> None:
        if key in parent and not isinstance(parent[key], bool):
            raise ConfigurationError(f"{path} must be a boolean")

    def require_string(parent: dict[str, Any], key: str, path: str) -> None:
        if key in parent and (not isinstance(parent[key], str) or not parent[key].strip()):
            raise ConfigurationError(f"{path} must be a non-empty string")

    def require_number(
        parent: dict[str, Any], key: str, path: str, *,
        minimum: float | None = None, maximum: float | None = None,
        integer: bool = False,
    ) -> None:
        if key not in parent:
            return
        value = parent[key]
        try:
            finite = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))
        except (OverflowError, TypeError, ValueError):
            finite = False
        if not finite:
            raise ConfigurationError(f"{path} must be a finite number")
        if integer and int(value) != value:
            raise ConfigurationError(f"{path} must be an integer")
        if minimum is not None and value < minimum:
            raise ConfigurationError(f"{path} must be >= {minimum}")
        if maximum is not None and value > maximum:
            raise ConfigurationError(f"{path} must be <= {maximum}")

    def validate_object_map(parent: dict[str, Any], key: str, path: str) -> None:
        mapping = require_object(parent, key, path)
        if mapping is None:
            return
        for name, item in mapping.items():
            if not isinstance(name, str) or not name.strip():
                raise ConfigurationError(f"{path} keys must be non-empty strings")
            if not isinstance(item, dict):
                raise ConfigurationError(f"{path}.{name} must be an object")

    def validate_bool_fields(section: dict[str, Any] | None, fields: tuple[str, ...], path: str) -> None:
        if section is not None:
            for field in fields:
                require_bool(section, field, f"{path}.{field}")

    def validate_number_fields(
        section: dict[str, Any] | None, fields: tuple[str, ...], path: str, *,
        minimum: float | None = None, maximum: float | None = None, integer: bool = False,
    ) -> None:
        if section is not None:
            for field in fields:
                require_number(
                    section, field, f"{path}.{field}",
                    minimum=minimum, maximum=maximum, integer=integer,
                )

    def validate_detector_policy(section: dict[str, Any] | None, path: str) -> None:
        """Validate detector parameters and the actual alert-policy contract."""
        if not isinstance(section, dict):
            return

        detectors = section.get("detectors")
        if isinstance(detectors, dict):
            for name, block in detectors.items():
                if not isinstance(block, dict):
                    continue
                block_path = f"{path}.detectors.{name}"
                if name == "l1_pct":
                    validate_number_fields(block, ("high_pct",), block_path, minimum=0)
                    validate_number_fields(block, ("low_pct",), block_path, maximum=0)
                elif name == "l2_robust_z":
                    validate_number_fields(block, ("z_threshold", "mad_scale"), block_path, minimum=0)
                    for field in ("z_threshold", "mad_scale"):
                        if field in block and block[field] == 0:
                            raise ConfigurationError(f"{block_path}.{field} must be > 0")
                elif name == "l3_quantile":
                    allowed_low = {"min", "p10", "p25", "median"}
                    allowed_high = {"median", "p75", "p90", "max"}
                    if "low_field" in block and block["low_field"] not in allowed_low:
                        raise ConfigurationError(
                            f"{block_path}.low_field must be one of {sorted(allowed_low)}"
                        )
                    if "high_field" in block and block["high_field"] not in allowed_high:
                        raise ConfigurationError(
                            f"{block_path}.high_field must be one of {sorted(allowed_high)}"
                        )
                    if (
                        block.get("low_field") in allowed_low
                        and block.get("high_field") in allowed_high
                        and ("low_field" in block or "high_field" in block)
                    ):
                        rank = {"min": 0, "p10": 1, "p25": 2, "median": 3, "p75": 4, "p90": 5, "max": 6}
                        if rank[block.get("low_field", "p10")] > rank[block.get("high_field", "p90")]:
                            raise ConfigurationError(f"{block_path} lower quantile must not exceed upper quantile")
                elif name == "l4_iqr":
                    validate_number_fields(block, ("k",), block_path, minimum=0)
                    if "k" in block and block["k"] == 0:
                        raise ConfigurationError(f"{block_path}.k must be > 0")

        policy = section.get("alert_policy")
        if not isinstance(policy, dict):
            return
        validate_number_fields(
            policy,
            ("min_methods_agree", "warn_after_hits", "critical_after_hits", "resolve_after_ok_hits"),
            f"{path}.alert_policy",
            minimum=1,
            integer=True,
        )
        validate_number_fields(
            policy,
            ("cooldown_slots",),
            f"{path}.alert_policy",
            minimum=0,
            integer=True,
        )
        if (
            policy.get("warn_after_hits") is not None
            and policy.get("critical_after_hits") is not None
            and policy["critical_after_hits"] < policy["warn_after_hits"]
        ):
            raise ConfigurationError(
                f"{path}.alert_policy.critical_after_hits must be >= warn_after_hits"
            )
        severities = policy.get("severities")
        if isinstance(severities, dict):
            warning_when = severities.get("warning_when")
            critical_when = severities.get("critical_when")
            if warning_when is not None and warning_when not in {"min_agree", "any_agree"}:
                raise ConfigurationError(
                    f"{path}.alert_policy.severities.warning_when must be 'min_agree' or 'any_agree'"
                )
            if critical_when is not None and critical_when not in {"all_agree", "min_agree"}:
                raise ConfigurationError(
                    f"{path}.alert_policy.severities.critical_when must be 'all_agree' or 'min_agree'"
                )

    # Scalar and path-bearing sections.
    for section_name, fields in {
        "baseline": ("root",),
        "stores": ("detections_sqlite", "alerts_sqlite", "reports_dir"),
        "time": ("timezone", "weekday_start"),
        "baseline_detect": ("note",),
        "feedback": ("store_path",),
        "replay": ("report_dir",),
        "regression": ("dir", "default_tag"),
        "shadow_store": ("path",),
        "series_profiles": ("report_path",),
        "feedback_tune": ("report_path",),
        "notify": ("log_path",),
        "maintenance": ("state_path",),
    }.items():
        section = cfg.get(section_name)
        if isinstance(section, dict):
            for field in fields:
                require_string(section, field, f"{section_name}.{field}")

    validate_number_fields(cfg.get("bus"), ("batch_size",), "bus", minimum=1, integer=True)
    validate_number_fields(cfg.get("time"), ("slot_minutes",), "time", minimum=1, integer=True)
    time_cfg = cfg.get("time") if isinstance(cfg.get("time"), dict) else {}
    if time_cfg.get("slot_minutes") is not None and int(time_cfg["slot_minutes"]) != 2:
        raise ConfigurationError(
            "time.slot_minutes is fixed at 2 for the current two-minute Baseline feature grid"
        )
    if time_cfg.get("timezone") is not None and str(time_cfg["timezone"]) != "Asia/Tehran":
        raise ConfigurationError(
            "time.timezone is fixed at 'Asia/Tehran' by core.features for the current Baseline grid"
        )
    if time_cfg.get("weekday_start") is not None and str(time_cfg["weekday_start"]).strip().lower() != "saturday":
        raise ConfigurationError(
            "time.weekday_start is fixed at 'saturday' by core.features for the current Baseline grid"
        )
    validate_number_fields(cfg.get("worker"), ("poll_seconds", "batch_size", "max_processing_attempts"), "worker", minimum=1)
    validate_number_fields(cfg.get("worker"), ("batch_size", "max_processing_attempts"), "worker", minimum=1, integer=True)
    validate_bool_fields(cfg.get("baseline"), ("auto_discover",), "baseline")
    validate_bool_fields(cfg.get("baseline_detect"), ("enabled",), "baseline_detect")
    validate_bool_fields(cfg.get("ops_monitor"), ("enabled",), "ops_monitor")
    validate_number_fields(cfg.get("ops_monitor"), ("expected_lag_seconds",), "ops_monitor", minimum=0)

    baseline = cfg.get("baseline")
    if isinstance(baseline, dict):
        for optional_path in ("root", "path", "csv_fallback", "runtime_status_path"):
            if baseline.get(optional_path) is not None:
                require_string(baseline, optional_path, f"baseline.{optional_path}")


    # Per-series maps and nested detector / policy blocks.
    for map_name in ("series",):
        series_map = cfg.get(map_name)
        if isinstance(series_map, dict):
            for series_id, series_cfg in series_map.items():
                if not isinstance(series_id, str) or not series_id.strip() or not isinstance(series_cfg, dict):
                    raise ConfigurationError(f"{map_name} entries must be named objects")
                validate_bool_fields(series_cfg, ("enabled",), f"{map_name}.{series_id}")
                detectors = require_object(series_cfg, "detectors", f"{map_name}.{series_id}.detectors")
                if detectors is not None:
                    for detector_name, detector_cfg in detectors.items():
                        if not isinstance(detector_cfg, dict):
                            raise ConfigurationError(f"{map_name}.{series_id}.detectors.{detector_name} must be an object")
                        validate_bool_fields(detector_cfg, ("enabled",), f"{map_name}.{series_id}.detectors.{detector_name}")
                        validate_number_fields(
                            detector_cfg,
                            tuple(k for k in detector_cfg if k.endswith(("_pct", "_ratio", "_threshold", "_multiplier", "_epsilon", "_floor", "_ceiling"))),
                            f"{map_name}.{series_id}.detectors.{detector_name}",
                        )
                policy = require_object(series_cfg, "alert_policy", f"{map_name}.{series_id}.alert_policy")
                if policy is not None:
                    validate_bool_fields(policy, ("enabled",), f"{map_name}.{series_id}.alert_policy")
                    validate_number_fields(
                        policy,
                        tuple(k for k in policy if k.endswith(("_hits", "_slots", "_agree"))),
                        f"{map_name}.{series_id}.alert_policy",
                        minimum=0,
                        integer=True,
                    )
                validate_detector_policy(series_cfg, f"{map_name}.{series_id}")
    # The legacy nested Baseline series map remains supported for backwards
    # compatibility. Validate it as deeply as the canonical `series` map.
    legacy_series_map = (
        (cfg.get("baseline_detect") or {}).get("series")
        if isinstance(cfg.get("baseline_detect"), dict) else None
    )
    if isinstance(legacy_series_map, dict):
        for series_id, item in legacy_series_map.items():
            path = f"baseline_detect.series.{series_id}"
            if not isinstance(series_id, str) or not series_id.strip() or not isinstance(item, dict):
                raise ConfigurationError("baseline_detect.series entries must be named objects")
            validate_bool_fields(item, ("enabled",), path)
            detectors = require_object(item, "detectors", f"{path}.detectors")
            if detectors is not None:
                for detector_name, detector in detectors.items():
                    if not isinstance(detector, dict):
                        raise ConfigurationError(f"{path}.detectors.{detector_name} must be an object")
                    validate_bool_fields(detector, ("enabled",), f"{path}.detectors.{detector_name}")
                    validate_number_fields(
                        detector,
                        tuple(k for k in detector if k.endswith(("_pct", "_ratio", "_threshold", "_multiplier", "_epsilon", "_floor", "_ceiling"))),
                        f"{path}.detectors.{detector_name}",
                    )
            policy = require_object(item, "alert_policy", f"{path}.alert_policy")
            if policy is not None:
                validate_bool_fields(policy, ("enabled",), f"{path}.alert_policy")
                validate_number_fields(
                    policy,
                    tuple(k for k in policy if k.endswith(("_hits", "_slots", "_agree"))),
                    f"{path}.alert_policy", minimum=0, integer=True,
                )
            validate_detector_policy(item, path)
    for parent_name, parent in (("defaults", cfg.get("defaults")), ("baseline_detect", cfg.get("baseline_detect"))):
        if isinstance(parent, dict):
            for child in ("defaults", "series"):
                if child == "series":
                    validate_object_map(parent, child, f"{parent_name}.{child}")
                else:
                    require_object(parent, child, f"{parent_name}.{child}")
            defaults = parent.get("defaults")
            if isinstance(defaults, dict):
                require_object(defaults, "detectors", f"{parent_name}.defaults.detectors")
                require_object(defaults, "alert_policy", f"{parent_name}.defaults.alert_policy")
                validate_detector_policy(defaults, f"{parent_name}.defaults")
    defaults = cfg.get("defaults")
    if isinstance(defaults, dict):
        require_object(defaults, "detectors", "defaults.detectors")
        require_object(defaults, "alert_policy", "defaults.alert_policy")
        detectors = defaults.get("detectors")
        if isinstance(detectors, dict):
            for name, item in detectors.items():
                if not isinstance(item, dict):
                    raise ConfigurationError(f"defaults.detectors.{name} must be an object")
                validate_bool_fields(item, ("enabled",), f"defaults.detectors.{name}")
                validate_number_fields(
                    item,
                    tuple(k for k in item if k.endswith(("_pct", "_ratio", "_threshold", "_multiplier", "_epsilon", "_floor", "_ceiling"))),
                    f"defaults.detectors.{name}",
                )
        policy = defaults.get("alert_policy")
        if isinstance(policy, dict):
            validate_bool_fields(policy, ("enabled",), "defaults.alert_policy")
            validate_number_fields(policy, ("min_methods_agree", "cooldown_slots", "warn_after_hits", "critical_after_hits", "resolve_after_ok_hits"), "defaults.alert_policy", minimum=0, integer=True)
            require_object(policy, "severities", "defaults.alert_policy.severities")
        validate_detector_policy(defaults, "defaults")

    def validate_ops_rule(block: dict[str, Any] | None, path: str, name: str) -> None:
        if not isinstance(block, dict):
            return
        if name == "point_change":
            validate_number_fields(block, ("high_pct", "critical_pct"), path, minimum=0)
            validate_number_fields(block, ("low_pct",), path, maximum=0)
            validate_number_fields(
                block,
                ("warn_after_hits", "critical_after_hits", "resolve_after_ok_hits"),
                path,
                minimum=1,
                integer=True,
            )
            if (
                block.get("warn_after_hits") is not None
                and block.get("critical_after_hits") is not None
                and block["critical_after_hits"] < block["warn_after_hits"]
            ):
                raise ConfigurationError(f"{path}.critical_after_hits must be >= warn_after_hits")
            if block.get("critical_pct") is not None:
                # When a field is omitted, OpsMonitor uses its native defaults.
                # Validate the effective magnitudes, not only keys explicitly
                # repeated in the override fragment.
                high_threshold = float(block.get("high_pct", 20.0))
                low_threshold = float(block.get("low_pct", -20.0))
                required_magnitude = max(high_threshold, abs(low_threshold))
                if float(block["critical_pct"]) < required_magnitude:
                    raise ConfigurationError(
                        f"{path}.critical_pct must be >= both effective warning magnitude thresholds"
                    )
            validate_number_fields(block, ("max_comparison_gap_slots",), path, minimum=1)
            validate_number_fields(block, ("zero_epsilon",), path, minimum=0)
        elif name == "missing_data":
            validate_number_fields(
                block,
                ("warn_after_missed_slots", "critical_after_missed_slots"),
                path,
                minimum=1,
                integer=True,
            )
            if (
                block.get("warn_after_missed_slots") is not None
                and block.get("critical_after_missed_slots") is not None
                and block["critical_after_missed_slots"] < block["warn_after_missed_slots"]
            ):
                raise ConfigurationError(f"{path}.critical_after_missed_slots must be >= warn_after_missed_slots")
            validate_number_fields(
                block,
                ("expected_lag_seconds", "lag_slack_seconds",
                 "never_seen_warn_after_seconds", "never_seen_critical_after_seconds"),
                path,
                minimum=0,
            )
            if (
                block.get("never_seen_warn_after_seconds") is not None
                and block.get("never_seen_critical_after_seconds") is not None
                and block["never_seen_critical_after_seconds"] < block["never_seen_warn_after_seconds"]
            ):
                raise ConfigurationError(
                    f"{path}.never_seen_critical_after_seconds must be >= never_seen_warn_after_seconds"
                )
        elif name == "flatline":
            validate_number_fields(
                block,
                ("warn_after_hits", "critical_after_hits"),
                path,
                minimum=1,
                integer=True,
            )
            if (
                block.get("warn_after_hits") is not None
                and block.get("critical_after_hits") is not None
                and block["critical_after_hits"] < block["warn_after_hits"]
            ):
                raise ConfigurationError(f"{path}.critical_after_hits must be >= warn_after_hits")

    # Ops detector blocks, including per-series overrides.
    ops = cfg.get("ops_monitor")
    if isinstance(ops, dict):
        for child in ("point_change", "missing_data", "flatline"):
            require_object(ops, child, f"ops_monitor.{child}")
        validate_object_map(ops, "series_overrides", "ops_monitor.series_overrides")
        for name in ("point_change", "missing_data", "flatline"):
            block = ops.get(name)
            if isinstance(block, dict):
                validate_bool_fields(block, ("enabled", "alert_zero_transition", "zero_transition_critical", "resolve_on_new_point"), f"ops_monitor.{name}")
                validate_number_fields(block, tuple(k for k in block if k.endswith("_seconds") or k.endswith("_pct") or k.endswith("_ratio") or k.endswith("_slots") or k.endswith("_epsilon")), f"ops_monitor.{name}")
                validate_number_fields(block, tuple(k for k in block if (k.endswith("_hits") or k.endswith("_slots") or k.endswith("_points")) and k != "max_comparison_gap_slots"), f"ops_monitor.{name}", minimum=0, integer=True)
                validate_ops_rule(block, f"ops_monitor.{name}", name)
        overrides = ops.get("series_overrides")
        if isinstance(overrides, dict):
            for sid, override in overrides.items():
                if not isinstance(override, dict):
                    raise ConfigurationError(f"ops_monitor.series_overrides.{sid} must be an object")
                for child in ("point_change", "missing_data", "flatline"):
                    block = require_object(override, child, f"ops_monitor.series_overrides.{sid}.{child}")
                    if block is not None:
                        validate_bool_fields(block, ("enabled", "alert_zero_transition", "zero_transition_critical", "resolve_on_new_point"), f"ops_monitor.series_overrides.{sid}.{child}")
                        validate_number_fields(
                            block,
                            tuple(k for k in block if k.endswith(("_pct", "_ratio", "_seconds", "_slots", "_epsilon"))),
                            f"ops_monitor.series_overrides.{sid}.{child}",
                        )
                        validate_number_fields(
                            block,
                            tuple(k for k in block if (k.endswith(("_hits", "_slots", "_points")) and k != "max_comparison_gap_slots")),
                            f"ops_monitor.series_overrides.{sid}.{child}",
                            minimum=0,
                            integer=True,
                        )
                        inherited_block = ops.get(child)
                        effective_block = (
                            dict(inherited_block)
                            if isinstance(inherited_block, dict) else {}
                        )
                        effective_block.update(block)
                        validate_ops_rule(
                            effective_block,
                            f"ops_monitor.series_overrides.{sid}.{child}",
                            child,
                        )
                validate_number_fields(override, ("expected_lag_seconds",), f"ops_monitor.series_overrides.{sid}", minimum=0)
                validate_number_fields(override, ("interval_seconds",), f"ops_monitor.series_overrides.{sid}", minimum=30)

    # HARD rules and drift detectors.
    hard = cfg.get("hard_rules")
    if isinstance(hard, dict):
        validate_bool_fields(hard, ("enabled",), "hard_rules")
        for child in ("zero", "clip"):
            block = require_object(hard, child, f"hard_rules.{child}")
            if block is not None:
                validate_bool_fields(block, ("enabled",), f"hard_rules.{child}")
                validate_number_fields(block, tuple(k for k in block if k.endswith("_multiplier") or k.endswith("_epsilon") or k.endswith("_ratio") or k.endswith("_median")), f"hard_rules.{child}", minimum=0)
                if child == "clip" and block.get("max_multiplier") is not None and block["max_multiplier"] <= 0:
                    raise ConfigurationError("hard_rules.clip.max_multiplier must be > 0")
                if "severity" in block and block["severity"] not in {"critical", "warning"}:
                    raise ConfigurationError(f"hard_rules.{child}.severity must be 'critical' or 'warning'")
        validate_object_map(hard, "series_overrides", "hard_rules.series_overrides")
        overrides = hard.get("series_overrides")
        if isinstance(overrides, dict):
            for sid, override in overrides.items():
                for child in ("zero", "clip"):
                    block = require_object(override, child, f"hard_rules.series_overrides.{sid}.{child}")
                    if block is not None:
                        validate_bool_fields(block, ("enabled",), f"hard_rules.series_overrides.{sid}.{child}")
                        validate_number_fields(
                            block,
                            tuple(k for k in block if k.endswith(("_multiplier", "_epsilon", "_ratio", "_median"))),
                            f"hard_rules.series_overrides.{sid}.{child}",
                            minimum=0,
                        )
                        if child == "clip" and block.get("max_multiplier") is not None and block["max_multiplier"] <= 0:
                            raise ConfigurationError(
                                f"hard_rules.series_overrides.{sid}.clip.max_multiplier must be > 0"
                            )
                        if "severity" in block and block["severity"] not in {"critical", "warning"}:
                            raise ConfigurationError(f"hard_rules.series_overrides.{sid}.{child}.severity must be 'critical' or 'warning'")

    drift = cfg.get("drift")
    if isinstance(drift, dict):
        validate_bool_fields(drift, ("enabled",), "drift")
        require_string(drift, "method", "drift.method")
        if str(drift.get("method") or "").lower() not in {"ewma", "cusum", "both"}:
            raise ConfigurationError("drift.method must be 'ewma', 'cusum' or 'both'")
        validate_number_fields(drift, ("alpha",), "drift", minimum=0, maximum=1)
        if "alpha" in drift and drift["alpha"] == 0:
            raise ConfigurationError("drift.alpha must be > 0")
        validate_number_fields(drift, ("z_threshold", "cusum_k", "cusum_h", "min_median", "scale_floor_ratio"), "drift", minimum=0)
        for field in ("z_threshold", "cusum_h", "scale_floor_ratio"):
            if field in drift and drift[field] == 0:
                raise ConfigurationError(f"drift.{field} must be > 0")
        validate_number_fields(drift, ("warn_after_hits", "critical_after_hits", "resolve_after_ok_hits"), "drift", minimum=1, integer=True)
        validate_object_map(drift, "series_overrides", "drift.series_overrides")
        overrides = drift.get("series_overrides")
        if isinstance(overrides, dict):
            for sid, override in overrides.items():
                if not isinstance(override, dict):
                    raise ConfigurationError(f"drift.series_overrides.{sid} must be an object")
                if "method" in override and str(override["method"]).lower() not in {"ewma", "cusum", "both"}:
                    raise ConfigurationError(f"drift.series_overrides.{sid}.method must be ewma, cusum or both")
                if "enabled" in override and not isinstance(override["enabled"], bool):
                    raise ConfigurationError(f"drift.series_overrides.{sid}.enabled must be boolean")
                validate_number_fields(override, ("alpha",), f"drift.series_overrides.{sid}", minimum=0, maximum=1)
                if "alpha" in override and override["alpha"] == 0:
                    raise ConfigurationError(f"drift.series_overrides.{sid}.alpha must be > 0")
                validate_number_fields(override, ("z_threshold", "cusum_k", "cusum_h", "min_median", "scale_floor_ratio"), f"drift.series_overrides.{sid}", minimum=0)
                for field in ("z_threshold", "cusum_h", "scale_floor_ratio"):
                    if field in override and override[field] == 0:
                        raise ConfigurationError(f"drift.series_overrides.{sid}.{field} must be > 0")
                validate_number_fields(override, ("warn_after_hits", "critical_after_hits", "resolve_after_ok_hits"), f"drift.series_overrides.{sid}", minimum=1, integer=True)

    multi = cfg.get("multi_window")
    if isinstance(multi, dict):
        validate_bool_fields(multi, ("enabled",), "multi_window")
        validate_number_fields(multi, ("short_slots", "long_slots", "min_short_breaches", "min_long_breaches"), "multi_window", minimum=1, integer=True)
        root_short = int(multi.get("short_slots", 2))
        root_long = max(root_short, int(multi.get("long_slots", 6)))
        root_min_short = int(multi.get("min_short_breaches", root_short))
        root_min_long = int(multi.get("min_long_breaches", max(1, (root_long + 1) // 2)))
        if multi.get("long_slots") is not None and int(multi["long_slots"]) < root_short:
            raise ConfigurationError("multi_window.long_slots must be >= short_slots")
        if root_min_short > root_short:
            raise ConfigurationError("multi_window.min_short_breaches must be <= short_slots")
        if root_min_long > root_long:
            raise ConfigurationError("multi_window.min_long_breaches must be <= long_slots")
        directions = multi.get("apply_to_directions")
        allowed_directions = {
            "SPIKE_UP", "SPIKE_DOWN", "FLATLINE", "HIGH", "LOW",
            "MIXED", "DRIFT_UP", "DRIFT_DOWN",
        }
        if directions is not None and (
            not isinstance(directions, list)
            or any(not isinstance(x, str) or x not in allowed_directions for x in directions)
            or len(set(directions)) != len(directions)
        ):
            raise ConfigurationError("multi_window.apply_to_directions must contain unique supported direction names or be null")
        severity = multi.get("apply_to_severity", "critical")
        if severity not in {"critical", "warning"}:
            raise ConfigurationError("multi_window.apply_to_severity must be 'critical' or 'warning'")
        validate_object_map(multi, "series_overrides", "multi_window.series_overrides")
        overrides = multi.get("series_overrides")
        if isinstance(overrides, dict):
            for sid, override in overrides.items():
                if not isinstance(override, dict):
                    raise ConfigurationError(f"multi_window.series_overrides.{sid} must be an object")
                validate_number_fields(
                    override,
                    ("short_slots", "long_slots", "min_short_breaches", "min_long_breaches"),
                    f"multi_window.series_overrides.{sid}",
                    minimum=1,
                    integer=True,
                )
                effective_short = int(override.get("short_slots", root_short))
                effective_long = int(override.get("long_slots", root_long))
                if effective_long < effective_short:
                    raise ConfigurationError(
                        f"multi_window.series_overrides.{sid}.long_slots must be >= short_slots"
                    )
                effective_min_short = int(
                    override.get("min_short_breaches", min(root_min_short, effective_short))
                )
                effective_min_long = int(
                    override.get("min_long_breaches", min(root_min_long, effective_long))
                )
                if effective_min_short > effective_short:
                    raise ConfigurationError(
                        f"multi_window.series_overrides.{sid}.min_short_breaches must be <= short_slots"
                    )
                if effective_min_long > effective_long:
                    raise ConfigurationError(
                        f"multi_window.series_overrides.{sid}.min_long_breaches must be <= long_slots"
                    )
                override_severity = override.get("apply_to_severity")
                if override_severity is not None and override_severity not in {"critical", "warning"}:
                    raise ConfigurationError(
                        f"multi_window.series_overrides.{sid}.apply_to_severity must be 'critical' or 'warning'"
                    )
                override_directions = override.get("apply_to_directions")
                if override_directions is not None and (
                    not isinstance(override_directions, list)
                    or any(not isinstance(value, str) or value not in allowed_directions for value in override_directions)
                    or len(set(override_directions)) != len(override_directions)
                ):
                    raise ConfigurationError(
                        f"multi_window.series_overrides.{sid}.apply_to_directions must contain unique supported direction names or be null"
                    )

    # Remaining feature toggles and their nested objects.
    validate_bool_fields(cfg.get("feedback"), ("enabled", "require_note_for_fp", "resolve_on_fp_default"), "feedback")
    validate_bool_fields(cfg.get("replay"), ("enabled",), "replay")
    validate_number_fields(cfg.get("replay"), ("default_limit",), "replay", minimum=1, integer=True)
    validate_bool_fields(cfg.get("regression"), ("enabled", "fail_on_new_ops_actions"), "regression")
    validate_number_fields(cfg.get("regression"), ("default_limit", "max_new_ops_actions"), "regression", minimum=0, integer=True)
    validate_bool_fields(cfg.get("shadow_mode"), ("enabled",), "shadow_mode")
    shadow_mode = cfg.get("shadow_mode")
    if isinstance(shadow_mode, dict) and "apply_to_rules" in shadow_mode:
        if not isinstance(shadow_mode["apply_to_rules"], list) or any(not isinstance(x, str) for x in shadow_mode["apply_to_rules"]):
            raise ConfigurationError("shadow_mode.apply_to_rules must be an array of strings")
    validate_bool_fields(cfg.get("shadow_store"), ("enabled",), "shadow_store")
    validate_number_fields(cfg.get("shadow_store"), ("retention_days",), "shadow_store", minimum=0)
    validate_bool_fields(cfg.get("series_profiles"), ("enabled", "auto_apply_suggestions"), "series_profiles")
    feedback_tune = cfg.get("feedback_tune")
    validate_bool_fields(feedback_tune, ("enabled", "also_bump_warn_hits_on_widen"), "feedback_tune")
    if isinstance(feedback_tune, dict):
        numeric_fields = tuple(
            key for key in feedback_tune
            if key not in ("enabled", "also_bump_warn_hits_on_widen", "report_path", "description")
        )
        validate_number_fields(feedback_tune, numeric_fields, "feedback_tune")
        validate_number_fields(feedback_tune, ("min_labels",), "feedback_tune", minimum=1, integer=True)
        validate_number_fields(
            feedback_tune,
            ("fp_rate_widen", "fp_rate_tighten", "tp_rate_tighten_min"),
            "feedback_tune",
            minimum=0,
            maximum=1,
        )
        validate_number_fields(
            feedback_tune,
            ("widen_factor", "tighten_factor", "min_high_pct", "max_high_pct", "min_critical_pct", "max_critical_pct"),
            "feedback_tune",
            minimum=0,
        )
        for field in ("min_low_pct", "max_low_pct"):
            if field in feedback_tune and feedback_tune[field] >= 0:
                raise ConfigurationError(f"feedback_tune.{field} must be negative")
        if feedback_tune.get("min_high_pct", 0) > feedback_tune.get("max_high_pct", float("inf")):
            raise ConfigurationError("feedback_tune.min_high_pct must be <= max_high_pct")
        if feedback_tune.get("min_low_pct", float("-inf")) > feedback_tune.get("max_low_pct", 0):
            raise ConfigurationError("feedback_tune.min_low_pct must be <= max_low_pct")
        if feedback_tune.get("min_critical_pct", 0) > feedback_tune.get("max_critical_pct", float("inf")):
            raise ConfigurationError("feedback_tune.min_critical_pct must be <= max_critical_pct")
    validate_bool_fields(cfg.get("maintenance"), ("enabled", "auto_run"), "maintenance")
    validate_number_fields(cfg.get("maintenance"), ("interval_hours",), "maintenance", minimum=1, integer=True)
    validate_number_fields(cfg.get("maintenance"), tuple(k for k in (cfg.get("maintenance") or {}) if k.endswith("_days")), "maintenance", minimum=0, integer=True)
    notify = cfg.get("notify")
    if isinstance(notify, dict):
        webhook = require_object(notify, "webhook", "notify.webhook")
        if webhook is not None:
            validate_bool_fields(webhook, ("enabled",), "notify.webhook")
    taxonomy = cfg.get("alert_taxonomy")
    if isinstance(taxonomy, dict):
        require_object(taxonomy, "families", "alert_taxonomy.families")
        ladder = taxonomy.get("severity_ladder")
        if ladder is not None and not isinstance(ladder, list):
            raise ConfigurationError("alert_taxonomy.severity_ladder must be an array")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = deepcopy(val)
    return out


def _default_detectors() -> dict[str, Any]:
    return {
        "l1_pct": {"enabled": True, "high_pct": 15.0, "low_pct": -20.0},
        "l2_robust_z": {"enabled": True, "z_threshold": 2.5, "mad_scale": 1.4826},
        "l3_quantile": {
            "enabled": True,
            "low_field": "p10",
            "high_field": "p90",
        },
        "l4_iqr": {"enabled": False, "k": 1.5},
    }


def _default_alert_policy() -> dict[str, Any]:
    return {
        "enabled": True,
        "min_methods_agree": 2,
        "cooldown_slots": 0,
        "warn_after_hits": 1,
        "critical_after_hits": 2,
        "resolve_after_ok_hits": 2,
        "severities": {
            "critical_when": "all_agree",
            "warning_when": "min_agree",
        },
    }


def baseline_detect_enabled(cfg: dict[str, Any]) -> bool:
    bd = cfg.get("baseline_detect")
    if isinstance(bd, dict) and "enabled" in bd:
        return bool(bd.get("enabled"))
    return True


def series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any] | None:
    """Resolve the effective Baseline configuration for one series.

    Canonical precedence: built-in -> legacy defaults -> defaults ->
    legacy per-series -> canonical per-series. The visible canonical editor
    therefore always wins over an older hidden baseline_detect.series entry.
    """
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

    defaults = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
    legacy_defaults = baseline_detect.get("defaults") if isinstance(baseline_detect.get("defaults"), dict) else {}

    detectors = _default_detectors()
    detectors = _deep_merge(detectors, legacy_defaults.get("detectors") or {})
    detectors = _deep_merge(detectors, defaults.get("detectors") or {})
    detectors = _deep_merge(detectors, legacy.get("detectors") or {})
    detectors = _deep_merge(detectors, canonical.get("detectors") or {})

    policy = _default_alert_policy()
    policy = _deep_merge(policy, legacy_defaults.get("alert_policy") or {})
    policy = _deep_merge(policy, defaults.get("alert_policy") or {})
    policy = _deep_merge(policy, legacy.get("alert_policy") or {})
    policy = _deep_merge(policy, canonical.get("alert_policy") or {})

    return {
        "series_id": series_id,
        "enabled": True,
        "detectors": detectors,
        "alert_policy": policy,
    }


def series_config_sources(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    """Explain the winning config layer for every effective detector/policy field."""
    series_map = cfg.get("series") if isinstance(cfg.get("series"), dict) else {}
    bd = cfg.get("baseline_detect") if isinstance(cfg.get("baseline_detect"), dict) else {}
    legacy_series = bd.get("series") if isinstance(bd.get("series"), dict) else {}
    defaults = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
    legacy_defaults = bd.get("defaults") if isinstance(bd.get("defaults"), dict) else {}
    canonical = series_map.get(series_id) if isinstance(series_map.get(series_id), dict) else {}
    legacy = legacy_series.get(series_id) if isinstance(legacy_series.get(series_id), dict) else {}
    resolved = series_config(cfg, series_id) or {}
    sources: dict[str, Any] = {}
    for section in ("detectors", "alert_policy"):
        sources[section] = {}
        layers = (
            ("built-in", {}),
            ("baseline_detect.defaults (legacy)", legacy_defaults.get(section)),
            ("defaults", defaults.get(section)),
            ("baseline_detect.series (legacy)", legacy.get(section)),
            ("series", canonical.get(section)),
        )
        effective = resolved.get(section) if isinstance(resolved.get(section), dict) else {}
        for name, values in effective.items():
            if not isinstance(values, dict):
                continue
            sources[section][name] = {}
            for field in values:
                origin = "built-in"
                for label, layer in layers[1:]:
                    block = layer.get(name) if isinstance(layer, dict) else None
                    if isinstance(block, dict) and field in block:
                        origin = label
                sources[section][name][field] = origin
    sources["enabled"] = (
        "series" if "enabled" in canonical
        else "baseline_detect.series (legacy)" if "enabled" in legacy
        else "built-in"
    )
    return sources


def effective_series_config(cfg: dict[str, Any], series_id: str) -> dict[str, Any]:
    """Return the effective Baseline policy and all execution gates for a series."""
    resolved = series_config(cfg, series_id)
    master_enabled = baseline_detect_enabled(cfg)
    configured = resolved is not None
    policy = (resolved or {}).get("alert_policy") or {}
    policy_enabled = bool(policy.get("enabled", True)) if configured else False
    return {
        "series_id": series_id,
        "master_enabled": master_enabled,
        "configured": configured,
        "policy_enabled": policy_enabled,
        "enabled": bool(master_enabled and configured and policy_enabled),
        "config": resolved,
        "sources": series_config_sources(cfg, series_id),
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
