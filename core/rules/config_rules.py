"""Load / merge / validate canonical rule config (C1.4.4.x)."""

from __future__ import annotations

from typing import Any

from core.rules.canonical import (
    CANONICAL_RULE_IDS,
    RULE_BASELINE_MEDIAN,
    RULE_CHANGE_PCT,
    RULE_VALUE_THRESHOLD,
)


# Bump when rule semantics/parameters meaning change (not when data/time changes).
SAFE_DEFAULT_RULE_VERSION = {
    "live.value_threshold": 1,
    "live.change_pct_from_previous": 1,
    "baseline.median_deviation": 1,
}


class RuleConfigError(ValueError):
    """Invalid rules section in core.json."""


def _as_dict(value: Any, label: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RuleConfigError(f"{label} must be an object")
    return value


def default_rules_section() -> dict[str, Any]:
    """Safe defaults: value_threshold off until per-series thresholds exist."""
    return {
        "rules": [
            {
                "rule_id": RULE_VALUE_THRESHOLD,
                "name": "Live value threshold",
                "family": "live",
                "type": "value_threshold",
                "enabled": False,
                "series_ids": [],
                "rule_version": 1,
                "parameters": {
                    "default": {"enabled": False},
                    "by_series": {},
                },
            },
            {
                "rule_id": RULE_CHANGE_PCT,
                "name": "Live change percent from previous",
                "family": "live",
                "type": "change_pct_from_previous",
                "enabled": True,
                "series_ids": [],
                "rule_version": 1,
                "parameters": {
                    "default": {
                        "enabled": True,
                        "high_pct": 20.0,
                        "low_pct": -30.0,
                        "zero_epsilon": 1e-12,
                        "alert_zero_transition": False,
                        "max_comparison_gap_slots": 3,
                    },
                    "by_series": {},
                },
            },
            {
                "rule_id": RULE_BASELINE_MEDIAN,
                "name": "Baseline median deviation",
                "family": "baseline",
                "type": "median_deviation",
                "enabled": True,
                "series_ids": [],
                "rule_version": 1,
                "parameters": {
                    "default": {
                        "enabled": True,
                        "mode": "percent",
                        "high_pct": 15.0,
                        "low_pct": -20.0,
                        "sigma_high": 3.0,
                        "sigma_low": -3.0,
                    },
                    "by_series": {},
                },
            },
        ]
    }


def _validate_rule_parameters(rule_id: str, params: dict[str, Any], label: str) -> None:
    """Reject malformed rule values before they can silently change evaluation semantics."""
    import math

    def finite_number(key: str, *, minimum: float | None = None, maximum: float | None = None) -> None:
        if key not in params or params[key] is None:
            return
        value = params[key]
        try:
            valid_number = (
                not isinstance(value, bool)
                and isinstance(value, (int, float))
                and math.isfinite(float(value))
            )
        except (OverflowError, TypeError, ValueError):
            valid_number = False
        if not valid_number:
            raise RuleConfigError(f"{label}.{key} must be a finite number")
        if minimum is not None and value < minimum:
            raise RuleConfigError(f"{label}.{key} must be >= {minimum}")
        if maximum is not None and value > maximum:
            raise RuleConfigError(f"{label}.{key} must be <= {maximum}")

    if "enabled" in params and not isinstance(params["enabled"], bool):
        raise RuleConfigError(f"{label}.enabled must be a boolean")
    if rule_id == RULE_VALUE_THRESHOLD:
        comparator = params.get("comparator")
        if comparator is not None and (
            not isinstance(comparator, str)
            or comparator not in {"gt", "gte", "lt", "lte", "between"}
        ):
            raise RuleConfigError(f"{label}.comparator is invalid")
        finite_number("threshold")
        finite_number("low")
        finite_number("high")
        if params.get("low") is not None and params.get("high") is not None and params["low"] > params["high"]:
            raise RuleConfigError(f"{label}.low must be <= high")
    elif rule_id == RULE_CHANGE_PCT:
        finite_number("high_pct", minimum=0)
        finite_number("low_pct", maximum=0)
        finite_number("zero_epsilon", minimum=0)
        finite_number("max_comparison_gap_slots", minimum=0)
        for key in ("alert_zero_transition",):
            if key in params and not isinstance(params[key], bool):
                raise RuleConfigError(f"{label}.{key} must be a boolean")
        if params.get("max_comparison_gap_slots") == 0:
            raise RuleConfigError(f"{label}.max_comparison_gap_slots must be > 0")
        if params.get("zero_epsilon") == 0:
            raise RuleConfigError(f"{label}.zero_epsilon must be > 0")
    elif rule_id == RULE_BASELINE_MEDIAN:
        finite_number("high_pct", minimum=0)
        finite_number("low_pct", maximum=0)
        mode = params.get("mode")
        if mode is not None and str(mode).strip().lower() not in {"percent", "sigma", "either"}:
            raise RuleConfigError(f"{label}.mode must be one of percent/sigma/either")
        finite_number("sigma_high")
        finite_number("sigma_low")


def validate_rules_section(
    section: dict[str, Any] | list[Any] | None,
    *,
    active_series_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Validate rules list; return normalized rule dicts."""
    if section is None:
        section = default_rules_section()["rules"]
    if isinstance(section, dict):
        rules = section.get("rules")
    else:
        rules = section
    if not isinstance(rules, list) or not rules:
        raise RuleConfigError("rules must be a non-empty list")

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    active = set(active_series_ids or [])

    for index, raw in enumerate(rules):
        if not isinstance(raw, dict):
            raise RuleConfigError(f"rules[{index}] must be an object")
        rule_id = str(raw.get("rule_id") or "").strip()
        if rule_id not in CANONICAL_RULE_IDS:
            raise RuleConfigError(
                f"rules[{index}].rule_id={rule_id!r} is not a canonical rule id; "
                f"allowed={list(CANONICAL_RULE_IDS)}"
            )
        if rule_id in seen:
            raise RuleConfigError(f"duplicate rule_id: {rule_id}")
        seen.add(rule_id)

        if "enabled" in raw and not isinstance(raw["enabled"], bool):
            raise RuleConfigError(f"rules[{index}].enabled must be a boolean")
        params = _as_dict(raw.get("parameters"), f"rules[{index}].parameters")
        default = _as_dict(params.get("default"), f"rules[{index}].parameters.default")
        by_series = _as_dict(params.get("by_series"), f"rules[{index}].parameters.by_series")
        _validate_rule_parameters(rule_id, default, f"rules[{index}].parameters.default")
        for sid, override in by_series.items():
            if active and str(sid) not in active:
                raise RuleConfigError(
                    f"rules[{index}].parameters.by_series contains unknown series_id={sid!r}"
                )
            if not isinstance(override, dict):
                raise RuleConfigError(
                    f"rules[{index}].parameters.by_series[{sid}] must be an object"
                )
            if "*" in str(sid):
                raise RuleConfigError("wildcard series_ids are not allowed")
            _validate_rule_parameters(rule_id, override, f"rules[{index}].parameters.by_series[{sid}]")

        series_ids = raw.get("series_ids") or []
        if series_ids is None:
            series_ids = []
        if not isinstance(series_ids, list):
            raise RuleConfigError(f"rules[{index}].series_ids must be a list")
        clean_ids: list[str] = []
        for sid in series_ids:
            s = str(sid).strip()
            if not s:
                continue
            if active and s not in active:
                raise RuleConfigError(
                    f"rules[{index}].series_ids contains unknown series_id={s!r}"
                )
            clean_ids.append(s)

        raw_version = raw.get("rule_version", 1)
        if isinstance(raw_version, bool) or not isinstance(raw_version, int):
            raise RuleConfigError(f"rules[{index}].rule_version must be an integer")
        rule_version = int(raw_version)
        if rule_version < 1:
            raise RuleConfigError(f"rules[{index}].rule_version must be >= 1")

        normalized.append(
            {
                "rule_id": rule_id,
                "name": str(raw.get("name") or rule_id),
                "family": str(raw.get("family") or ""),
                "type": str(raw.get("type") or ""),
                "enabled": raw.get("enabled", True),
                "series_ids": clean_ids,
                "rule_version": rule_version,
                "parameters": {"default": default, "by_series": {str(k): dict(v) for k, v in by_series.items()}},
            }
        )

    missing = set(CANONICAL_RULE_IDS) - seen
    if missing:
        # Allow partial during migration only if we auto-fill defaults
        defaults = {r["rule_id"]: r for r in default_rules_section()["rules"]}
        for mid in sorted(missing):
            normalized.append(defaults[mid])

    return enforce_safe_defaults(normalized)


def merge_rule_params(rule: dict[str, Any], series_id: str) -> dict[str, Any]:
    """Field-wise merge parameters.default + parameters.by_series[series_id]."""
    params = rule.get("parameters") or {}
    default = dict(params.get("default") or {})
    by_series = params.get("by_series") or {}
    override = dict(by_series.get(series_id) or by_series.get(str(series_id)) or {})
    merged = {**default, **override}
    # Rule-level enabled gate
    if not rule.get("enabled", True):
        merged["enabled"] = False
    # series_ids allow-list: empty means all series; non-empty must include series_id
    allowed = rule.get("series_ids") or []
    if allowed and str(series_id) not in {str(x) for x in allowed}:
        merged["enabled"] = False
    return merged


def resolve_rules_for_series(
    rules: list[dict[str, Any]], series_id: str
) -> dict[str, dict[str, Any]]:
    """Map rule_id → {parameters: merged, rule_version, ...} for evaluation."""
    out: dict[str, dict[str, Any]] = {}
    for rule in rules:
        rid = rule["rule_id"]
        out[rid] = {
            "rule_id": rid,
            "rule_version": int(rule.get("rule_version") or 1),
            "parameters": merge_rule_params(rule, series_id),
            "name": rule.get("name"),
            "family": rule.get("family"),
        }
    return out


def migrate_l1_thresholds_into_rules(
    rules: list[dict[str, Any]],
    series_cfg: dict[str, Any],
    defaults: dict[str, Any],
) -> list[dict[str, Any]]:
    """Seed baseline.median_deviation and change_pct by_series from legacy l1_pct / ops when present."""
    by_id = {r["rule_id"]: dict(r) for r in rules}
    # baseline from l1_pct
    bl = by_id.get(RULE_BASELINE_MEDIAN)
    if bl:
        params = dict(bl.get("parameters") or {})
        by_series = dict(params.get("by_series") or {})
        default_det = ((defaults.get("detectors") or {}).get("l1_pct") or {})
        for sid, scfg in (series_cfg or {}).items():
            if not isinstance(scfg, dict):
                continue
            l1 = ((scfg.get("detectors") or {}).get("l1_pct") or {})
            high = l1.get("high_pct", default_det.get("high_pct"))
            low = l1.get("low_pct", default_det.get("low_pct"))
            enabled = l1.get("enabled", default_det.get("enabled", True))
            if high is None and low is None:
                continue
            by_series[str(sid)] = {
                "enabled": bool(enabled),
                "high_pct": high,
                "low_pct": low,
            }
        params["by_series"] = by_series
        bl["parameters"] = params
        by_id[RULE_BASELINE_MEDIAN] = bl
    return [by_id[rid] for rid in CANONICAL_RULE_IDS if rid in by_id]


def enforce_safe_defaults(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """C1.4.4.3: value_threshold stays off unless explicit per-series threshold exists."""
    out: list[dict[str, Any]] = []
    for rule in rules:
        r = dict(rule)
        rid = r.get("rule_id")
        # Ensure rule_version present
        if int(r.get("rule_version") or 0) < 1:
            r["rule_version"] = int(SAFE_DEFAULT_RULE_VERSION.get(str(rid), 1))
        params = dict(r.get("parameters") or {})
        default = dict(params.get("default") or {})
        by_series = dict(params.get("by_series") or {})
        if rid == "live.value_threshold":
            # Global default: disabled without explicit threshold
            default["enabled"] = False
            cleaned_series = {}
            for sid, ov in by_series.items():
                if not isinstance(ov, dict):
                    continue
                o = dict(ov)
                comparator = str(o.get("comparator") or "").strip().lower()
                if comparator == "between":
                    has_threshold = o.get("low") is not None and o.get("high") is not None
                elif comparator in {"gt", "gte", "lt", "lte"}:
                    has_threshold = o.get("threshold") is not None
                else:
                    has_threshold = False
                if not has_threshold:
                    o["enabled"] = False
                cleaned_series[str(sid)] = o
            by_series = cleaned_series
            r["enabled"] = bool(r.get("enabled", False)) and any(
                isinstance(v, dict) and v.get("enabled") for v in by_series.values()
            )
        params["default"] = default
        params["by_series"] = by_series
        r["parameters"] = params
        out.append(r)
    return out
