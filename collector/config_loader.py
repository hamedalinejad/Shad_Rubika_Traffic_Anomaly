"""Load and resolve config/collector.json (multi-endpoint, separate events DB)."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from src.utils import CONFIG_DIR, ROOT_DIR

_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BASELINE_FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}$")
_QUERIES_DIR = (ROOT_DIR / "config" / "queries").resolve()


class RegistryError(ValueError):
    """Collector Registry is missing, unreadable, or structurally invalid."""


def _as_strict_bool(value, *, path: str) -> bool:
    if isinstance(value, bool):
        return value
    raise RegistryError(f"{path} must be a boolean, got {type(value).__name__}: {value!r}")


def _as_strict_int(value: Any, *, path: str) -> int:
    if isinstance(value, bool):
        raise RegistryError(f"{path} must be an integer, got boolean")
    try:
        parsed = int(value)
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RegistryError(f"{path} must be an integer, got {value!r}") from exc
    if numeric != parsed:
        raise RegistryError(f"{path} must be an integer, got {value!r}")
    return parsed


def resolve_query_file_path(query_file: str | Path) -> Path:
    """Normalize every supported Registry query_file spelling to one safe path."""
    raw = str(query_file or "").strip().replace(chr(92), "/")
    if not raw:
        raise ValueError("query_file is required")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError("query_file must be repository-relative")
    parts = raw.split("/")
    if ".." in parts:
        raise ValueError("query_file must not contain '..'")
    if raw.startswith("config/queries/"):
        rel = raw[len("config/queries/"):]
    elif raw.startswith("queries/"):
        rel = raw[len("queries/"):]
    elif "/" not in raw:
        rel = raw
    else:
        raise ValueError("query_file must be under config/queries/")
    if not rel or not rel.lower().endswith(".json"):
        raise ValueError("query_file must identify a .json query")
    path = (_QUERIES_DIR / rel).resolve()
    try:
        path.relative_to(_QUERIES_DIR)
    except ValueError as exc:
        raise ValueError("query_file resolves outside config/queries") from exc
    if not path.is_file():
        raise FileNotFoundError(f"query file not found: {path}")
    return path


def _resolve_query_file(query_file: str, *, series_id: str, index: int) -> Path:
    label = f"series[{index}] ({series_id or '?'}).query_file"
    try:
        return resolve_query_file_path(query_file)
    except (TypeError, ValueError, OSError) as exc:
        raise RegistryError(f"{label}: {exc} ({query_file!r})") from exc


def validate_collector_registry(cfg: dict, *, path_hint: str | Path | None = None) -> dict:
    """Fail-fast validation of config/collector.json Registry (A4.6.1).

    Returns the same cfg on success. Raises RegistryError with actionable messages.
    """
    hint = str(path_hint or (CONFIG_DIR / "collector.json"))
    if not isinstance(cfg, dict):
        raise RegistryError(f"Collector Registry must be a JSON object: {hint}")

    bus = cfg.get("bus")
    if not isinstance(bus, dict):
        raise RegistryError(f"{hint}: bus section is required")
    sqlite_path = bus.get("sqlite_path")
    if not isinstance(sqlite_path, str) or not sqlite_path.strip():
        raise RegistryError(f"{hint}: bus.sqlite_path must be a non-empty path")

    endpoints_cfg = cfg.get("endpoints") or {}
    if not isinstance(endpoints_cfg, dict):
        raise RegistryError(f"{hint}: endpoints must be an object")
    defaults_cfg = cfg.get("defaults") or {}
    legacy_grafana = cfg.get("grafana") or {}
    if not isinstance(defaults_cfg, dict) or not isinstance(legacy_grafana, dict):
        raise RegistryError(f"{hint}: defaults and grafana sections must be objects")
    if any(not isinstance(value, dict) for value in endpoints_cfg.values()):
        raise RegistryError(f"{hint}: each endpoints.<name> entry must be an object")

    time_grid = cfg.get("time_grid") or {}
    top_schedule = cfg.get("schedule") or {}
    if not isinstance(time_grid, dict) or not isinstance(top_schedule, dict):
        raise RegistryError(f"{hint}: time_grid and schedule must be objects")
    raw_slot = top_schedule.get("slot_seconds")
    if raw_slot is None:
        raw_slot = time_grid.get("slot_seconds", 120)
    if raw_slot is None:
        raw_slot = 120
    grid_slot_seconds = _as_strict_int(
        raw_slot, path=f"{hint}: schedule.slot_seconds/time_grid.slot_seconds"
    )
    if grid_slot_seconds != 120:
        raise RegistryError(
            f"{hint}: schedule.slot_seconds/time_grid.slot_seconds must remain 120 for the current 2-minute Baseline feature model"
        )
    raw_phase = time_grid.get("phase_sec")
    grid_phase = _as_strict_int(
        60 if raw_phase is None else raw_phase,
        path=f"{hint}: time_grid.phase_sec",
    )
    if grid_phase != 60:
        raise RegistryError(
            f"{hint}: time_grid.phase_sec must remain 60 for the current odd-minute Baseline feature model"
        )

    # The live poll schedule is a separate clock from the odd-minute sample grid.
    # Validate it strictly here so no per-series override can silently shift polls
    # onto odd minutes or a different interval.
    global_phase = _as_strict_int(
        top_schedule.get("phase_minute_mod", 0),
        path=f"{hint}: schedule.phase_minute_mod",
    )
    if global_phase != 0:
        raise RegistryError(f"{hint}: schedule.phase_minute_mod must be 0 (even-minute polling)")
    global_delay = _as_strict_int(
        top_schedule.get("collect_delay_seconds", 25),
        path=f"{hint}: schedule.collect_delay_seconds",
    )
    if not 0 <= global_delay < 60:
        raise RegistryError(f"{hint}: schedule.collect_delay_seconds must be between 0 and 59")
    for key in (
        "expected_lag_seconds",
        "retry_lag_tolerance_seconds",
        "stale_slack_seconds",
        "stale_error_slack_seconds",
    ):
        raw = top_schedule.get(key)
        if raw is not None and _as_strict_int(raw, path=f"{hint}: schedule.{key}") < 0:
            raise RegistryError(f"{hint}: schedule.{key} must be non-negative")

    poll_cfg = cfg.get("poll") or {}
    parallel_cfg = cfg.get("parallel") or {}
    intake_cfg = cfg.get("intake") or {}
    resilience_cfg = cfg.get("resilience") or {}
    runtime_cfg = cfg.get("runtime") or {}
    if not all(isinstance(section, dict) for section in (
        poll_cfg, parallel_cfg, intake_cfg, resilience_cfg, runtime_cfg
    )):
        raise RegistryError(
            f"{hint}: poll, parallel, intake, resilience, and runtime sections must be objects"
        )

    poll_interval = _as_strict_int(
        poll_cfg.get("interval_seconds", grid_slot_seconds),
        path=f"{hint}: poll.interval_seconds",
    )
    if poll_interval != grid_slot_seconds:
        raise RegistryError(
            f"{hint}: poll.interval_seconds must equal the fixed {grid_slot_seconds}-second live grid"
        )

    def finite_number(section: dict[str, Any], key: str, default: float, *, minimum: float, maximum: float | None = None) -> float:
        raw = section.get(key, default)
        if isinstance(raw, bool):
            raise RegistryError(f"{hint}: {key} must be a finite number")
        try:
            number = float(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RegistryError(f"{hint}: {key} must be a finite number") from exc
        if not math.isfinite(number) or number < minimum or (maximum is not None and number > maximum):
            bound = f">= {minimum}" if maximum is None else f"between {minimum} and {maximum}"
            raise RegistryError(f"{hint}: {key} must be finite and {bound}")
        return number

    for key, default, maximum in (
        ("retry_count", 2, 8),
        ("freshness_retry_count", 4, 12),
    ):
        value = _as_strict_int(poll_cfg.get(key, default), path=f"{hint}: poll.{key}")
        if not 1 <= value <= maximum:
            raise RegistryError(f"{hint}: poll.{key} must be between 1 and {maximum}")
    finite_number(poll_cfg, "retry_delay_seconds", 8, minimum=0.1)
    finite_number(poll_cfg, "freshness_retry_delay_seconds", 15, minimum=2.0)

    parallel_limits: dict[str, int] = {}
    for key, default in (("max_workers", 8), ("max_per_endpoint", 2)):
        value = _as_strict_int(parallel_cfg.get(key, default), path=f"{hint}: parallel.{key}")
        if not 1 <= value <= 256:
            raise RegistryError(f"{hint}: parallel.{key} must be between 1 and 256")
        parallel_limits[key] = value
    if parallel_limits["max_per_endpoint"] > parallel_limits["max_workers"]:
        raise RegistryError(
            f"{hint}: parallel.max_per_endpoint cannot exceed parallel.max_workers"
        )
    for endpoint_name, endpoint_cfg in endpoints_cfg.items():
        raw_limit = endpoint_cfg.get("max_concurrent_requests")
        if raw_limit is None:
            continue
        endpoint_limit = _as_strict_int(
            raw_limit,
            path=f"{hint}: endpoints.{endpoint_name}.max_concurrent_requests",
        )
        if not 1 <= endpoint_limit <= 256:
            raise RegistryError(
                f"{hint}: endpoints.{endpoint_name}.max_concurrent_requests must be between 1 and 256"
            )
        if endpoint_limit > parallel_limits["max_workers"]:
            raise RegistryError(
                f"{hint}: endpoints.{endpoint_name}.max_concurrent_requests cannot exceed parallel.max_workers"
            )
    finite_number(parallel_cfg, "queue_timeout_seconds", 50, minimum=0.1)
    finite_number(parallel_cfg, "retry_backoff_max_seconds", 30, minimum=0.1)
    finite_number(parallel_cfg, "retry_jitter_seconds", 1, minimum=0)

    failure_threshold = _as_strict_int(
        resilience_cfg.get("failure_threshold", 3),
        path=f"{hint}: resilience.failure_threshold",
    )
    if failure_threshold < 1:
        raise RegistryError(f"{hint}: resilience.failure_threshold must be >= 1")
    cooldown = finite_number(resilience_cfg, "cooldown_seconds", 15, minimum=1)
    max_cooldown = finite_number(resilience_cfg, "max_cooldown_seconds", 180, minimum=1)
    finite_number(resilience_cfg, "auth_cooldown_seconds", 60, minimum=1)
    if max_cooldown < cooldown:
        raise RegistryError(f"{hint}: resilience.max_cooldown_seconds must be >= cooldown_seconds")

    finite_number(
        intake_cfg, "cycle_budget_seconds", 110,
        minimum=30, maximum=float(grid_slot_seconds - 2),
    )
    failure_warn = _as_strict_int(
        poll_cfg.get("max_consecutive_failures_warn", 3),
        path=f"{hint}: poll.max_consecutive_failures_warn",
    )
    if failure_warn < 1:
        raise RegistryError(f"{hint}: poll.max_consecutive_failures_warn must be >= 1")
    heartbeat_interval = _as_strict_int(
        runtime_cfg.get("heartbeat_interval_seconds", 10),
        path=f"{hint}: runtime.heartbeat_interval_seconds",
    )
    if heartbeat_interval < 1:
        raise RegistryError(f"{hint}: runtime.heartbeat_interval_seconds must be >= 1")

    series = cfg.get("series")
    if not isinstance(series, list) or not series:
        raise RegistryError(f"{hint}: series must be a non-empty array")

    seen_ids: dict[str, int] = {}
    seen_tables: dict[str, str] = {}
    seen_folders: dict[str, str] = {}
    seen_query_files: dict[str, str] = {}
    enabled_count = 0

    for index, item in enumerate(series):
        if not isinstance(item, dict):
            raise RegistryError(f"{hint}: series[{index}] must be an object")
        sid = str(item.get("series_id") or "").strip()
        if not sid:
            raise RegistryError(f"{hint}: series[{index}].series_id is required and must be non-empty")
        if sid in seen_ids:
            raise RegistryError(
                f"{hint}: duplicate series_id {sid!r} at series[{seen_ids[sid]}] and series[{index}]"
            )
        seen_ids[sid] = index

        if "enabled" not in item:
            raise RegistryError(f"{hint}: series[{index}] ({sid}).enabled is required (boolean)")
        enabled = _as_strict_bool(item.get("enabled"), path=f"series[{index}] ({sid}).enabled")

        table = item.get("bus_table")
        if not isinstance(table, str) or not _TABLE_RE.fullmatch(table):
            raise RegistryError(
                f"{hint}: series[{index}] ({sid}).bus_table is missing or invalid: {table!r}"
            )
        table_key = table.casefold()
        if table_key in seen_tables and seen_tables[table_key] != sid:
            raise RegistryError(
                f"{hint}: bus_table {table!r} conflicts case-insensitively with {seen_tables[table_key]!r} and {sid!r}"
            )
        seen_tables[table_key] = sid

        raw_folder = item.get("baseline_folder")
        if not isinstance(raw_folder, str):
            raise RegistryError(
                f"{hint}: series[{index}] ({sid}).baseline_folder must be a string"
            )
        folder = raw_folder.strip()
        if not _BASELINE_FOLDER_RE.fullmatch(folder):
            raise RegistryError(
                f"{hint}: series[{index}] ({sid}).baseline_folder is not a safe single folder name: {raw_folder!r}"
            )
        folder_key = folder.casefold()
        if folder_key in seen_folders and seen_folders[folder_key] != sid:
            raise RegistryError(
                f"{hint}: baseline_folder {folder!r} conflicts case-insensitively with "
                f"{seen_folders[folder_key]!r} and {sid!r}"
            )
        seen_folders[folder_key] = sid

        endpoint_name = str(item.get("endpoint") or "main").strip()
        if endpoints_cfg:
            if endpoint_name not in endpoints_cfg:
                raise RegistryError(
                    f"{hint}: series[{index}] ({sid}).endpoint references unknown endpoint {endpoint_name!r}"
                )
        elif endpoint_name != "main" or not (
            defaults_cfg.get("base_url") or legacy_grafana.get("base_url")
        ):
            raise RegistryError(
                f"{hint}: series[{index}] ({sid}).endpoint {endpoint_name!r} has no matching endpoint/default/legacy Grafana URL"
            )
        endpoint_cfg = endpoints_cfg.get(endpoint_name) or {}
        effective_base_url = (
            item.get("base_url")
            or endpoint_cfg.get("base_url")
            or defaults_cfg.get("base_url")
            or (legacy_grafana.get("base_url") if endpoint_name == "main" else None)
        )
        if not isinstance(effective_base_url, str) or not effective_base_url.strip():
            raise RegistryError(
                f"{hint}: series[{index}] ({sid}) resolves to an empty Grafana base_url"
            )

        schedule_override = item.get("schedule") or {}
        if not isinstance(schedule_override, dict):
            raise RegistryError(f"{hint}: series[{index}] ({sid}).schedule must be an object")
        for schedule_key, schedule_value in (
            ("slot_seconds", item.get("slot_seconds")),
            ("schedule.slot_seconds", schedule_override.get("slot_seconds")),
        ):
            if schedule_value is not None:
                parsed_slot = _as_strict_int(
                    schedule_value,
                    path=f"{hint}: series[{index}] ({sid}).{schedule_key}",
                )
                if parsed_slot != 120:
                    raise RegistryError(
                        f"{hint}: series[{index}] ({sid}).{schedule_key} must be 120 for the Baseline feature model"
                    )

        for key, raw_value in (
            ("phase_minute_mod", item.get("phase_minute_mod")),
            ("schedule.phase_minute_mod", schedule_override.get("phase_minute_mod")),
            ("collect_delay_seconds", item.get("collect_delay_seconds")),
            ("schedule.collect_delay_seconds", schedule_override.get("collect_delay_seconds")),
            ("expected_lag_seconds", item.get("expected_lag_seconds")),
            ("schedule.expected_lag_seconds", schedule_override.get("expected_lag_seconds")),
            ("retry_lag_tolerance_seconds", item.get("retry_lag_tolerance_seconds")),
            ("schedule.retry_lag_tolerance_seconds", schedule_override.get("retry_lag_tolerance_seconds")),
            ("stale_slack_seconds", item.get("stale_slack_seconds")),
            ("schedule.stale_slack_seconds", schedule_override.get("stale_slack_seconds")),
            ("stale_error_slack_seconds", item.get("stale_error_slack_seconds")),
            ("schedule.stale_error_slack_seconds", schedule_override.get("stale_error_slack_seconds")),
        ):
            if raw_value is None:
                continue
            parsed = _as_strict_int(
                raw_value,
                path=f"{hint}: series[{index}] ({sid}).{key}",
            )
            if "phase_minute_mod" in key and parsed != 0:
                raise RegistryError(
                    f"{hint}: series[{index}] ({sid}).{key} must be 0 (even-minute polling)"
                )
            if "collect_delay_seconds" in key:
                if not 0 <= parsed < 60:
                    raise RegistryError(
                        f"{hint}: series[{index}] ({sid}).{key} must be between 0 and 59"
                    )
                if parsed != global_delay:
                    raise RegistryError(
                        f"{hint}: series[{index}] ({sid}).{key} must match the global poll delay ({global_delay})"
                    )
            if any(token in key for token in (
                "expected_lag_seconds",
                "retry_lag_tolerance_seconds",
                "stale_slack_seconds",
                "stale_error_slack_seconds",
            )) and parsed < 0:
                raise RegistryError(
                    f"{hint}: series[{index}] ({sid}).{key} must be non-negative"
                )

        freshness_values: dict[str, int] = {}
        for freshness_key in ("warn_after_seconds", "warn_after_cycles", "error_after_seconds", "error_after_cycles"):
            raw_freshness = schedule_override.get(freshness_key)
            if raw_freshness is not None:
                parsed_freshness = _as_strict_int(
                    raw_freshness,
                    path=f"{hint}: series[{index}] ({sid}).schedule.{freshness_key}",
                )
                if not 1 <= parsed_freshness <= 100000:
                    raise RegistryError(
                        f"{hint}: series[{index}] ({sid}).schedule.{freshness_key} must be between 1 and 100000"
                    )
                freshness_values[freshness_key] = parsed_freshness
        if freshness_values:
            effective_expected = _as_strict_int(
                schedule_override.get("expected_lag_seconds", item.get("expected_lag_seconds", top_schedule.get("expected_lag_seconds", 300))),
                path=f"{hint}: series[{index}] ({sid}).schedule.expected_lag_seconds",
            )
            effective_warn = max(
                freshness_values.get("warn_after_seconds", effective_expected + _as_strict_int(schedule_override.get("stale_slack_seconds", top_schedule.get("stale_slack_seconds", 120)), path=f"{hint}: series[{index}] ({sid}).schedule.stale_slack_seconds")),
                freshness_values.get("warn_after_cycles", 1) * 120,
            )
            effective_error = max(
                freshness_values.get("error_after_seconds", effective_expected + _as_strict_int(schedule_override.get("stale_error_slack_seconds", top_schedule.get("stale_error_slack_seconds", 300)), path=f"{hint}: series[{index}] ({sid}).schedule.stale_error_slack_seconds")),
                freshness_values.get("error_after_cycles", 1) * 120,
            )
            if effective_warn < effective_expected or effective_error <= effective_warn:
                raise RegistryError(
                    f"{hint}: series[{index}] ({sid}) freshness thresholds must satisfy expected lag <= warning < critical error"
                )

        source_interval_raw = schedule_override.get("source_interval_seconds")
        if source_interval_raw is None:
            source_interval_raw = item.get("source_interval_seconds")
        if source_interval_raw is None:
            source_interval_raw = item.get("interval_seconds")
        if source_interval_raw is not None:
            source_interval = _as_strict_int(
                source_interval_raw,
                path=f"{hint}: series[{index}] ({sid}).schedule.source_interval_seconds",
            )
            if source_interval <= 0:
                raise RegistryError(
                    f"{hint}: series[{index}] ({sid}).schedule.source_interval_seconds must be positive"
                )

        # Query definitions are one-to-one with Registry series. On the Windows
        # runtime, case-only path differences still resolve to the same file.
        query_path = _resolve_query_file(item.get("query_file"), series_id=sid, index=index)
        query_key = query_path.relative_to(_QUERIES_DIR).as_posix().casefold()
        if query_key in seen_query_files and seen_query_files[query_key] != sid:
            raise RegistryError(
                f"{hint}: query_file {query_key!r} is assigned to both "
                f"{seen_query_files[query_key]!r} and {sid!r}"
            )
        seen_query_files[query_key] = sid

        if enabled:
            enabled_count += 1

    if enabled_count == 0:
        raise RegistryError(f"{hint}: Registry has no enabled series")

    return cfg




def load_collector_config() -> dict[str, Any]:
    """Load and validate the Collector Registry (fail-fast)."""
    path = CONFIG_DIR / "collector.json"
    if not path.exists():
        raise RegistryError(f"Collector Registry not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RegistryError(f"Cannot read Collector Registry {path}: {exc}") from exc
    return validate_collector_registry(cfg, path_hint=path)


def _resolve_path(rel: str) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path


def resolve_bus_path(cfg: dict[str, Any]) -> Path:
    bus = cfg.get("bus")
    rel = bus.get("sqlite_path") if isinstance(bus, dict) else None
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError("config/collector.json bus.sqlite_path must be a non-empty path")
    path = _resolve_path(rel.strip())
    if path.exists() and path.is_dir():
        raise ValueError(f"config/collector.json bus.sqlite_path points to a directory: {path}")
    return path


def resolve_events_path(cfg: dict[str, Any]) -> Path:
    """Separate SQLite for operational events (not mixed with points)."""
    store = cfg.get("events_store") or {}
    rel = store.get("sqlite_path") or "data/events/collector_events.sqlite"
    return _resolve_path(str(rel))


def resolve_events_table(cfg: dict[str, Any]) -> str:
    store = cfg.get("events_store") or {}
    return str(store.get("table") or "collector_events")


def event_policy(cfg: dict[str, Any]) -> dict[str, Any]:
    return dict((cfg.get("events") or {}).get("policy") or {})


def resolve_endpoint(cfg: dict[str, Any], series: dict[str, Any]) -> dict[str, Any]:
    defaults = dict(cfg.get("defaults") or {})
    endpoints = cfg.get("endpoints") or {}
    ep_name = series.get("endpoint") or "main"
    ep = dict(endpoints.get(ep_name) or {})
    merged = {**defaults, **ep}
    for key in (
        "base_url",
        "auth_mode",
        "timeout_seconds",
        "verify_tls",
        "username_env",
        "password_env",
    ):
        if series.get(key) is not None:
            merged[key] = series[key]
    if not merged.get("base_url"):
        g = cfg.get("grafana") or {}
        if g.get("base_url"):
            # Legacy Grafana values are defaults only. Preserve endpoint/default/
            # series overrides, but let the legacy URL fill an empty base_url.
            legacy_merged = {**g, **merged}
            if not legacy_merged.get("base_url"):
                legacy_merged["base_url"] = g["base_url"]
            merged = legacy_merged
    merged["_endpoint_name"] = ep_name
    return merged
