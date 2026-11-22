""""Configuration parsing and validation; independent of the main application."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.json"


class ConfigurationError(ValueError):
    """Raised when a history-collector configuration is invalid."""


@dataclass(frozen=True)
class CollectorConfig:
    raw: dict[str, Any]
    timezone: tzinfo
    timezone_name: str
    start: datetime
    end: datetime
    query_dir: Path
    output_dir: Path
    panel_files: tuple[str, ...]


def resolve_timezone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        # Windows may not have an IANA timezone database installed. The fallback
        # is deliberately restricted to the modern Tehran UTC+03:30 offset;
        # users collecting older periods should install tzdata on that machine.
        if name == "Asia/Tehran":
            return timezone(timedelta(hours=3, minutes=30), name="IRST-fallback")
        raise ConfigurationError(
            f"Timezone '{name}' is unavailable. Install timezone data or choose a supported timezone."
        ) from exc


def parse_config_datetime(value: Any, field_name: str, tz: tzinfo) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"range.{field_name} must be a non-empty ISO datetime string")
    text = value.strip()
    try:
        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ConfigurationError(
            f"Invalid range.{field_name}={value!r}; use e.g. 2026-07-05T00:01:00"
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def _resolve_path(value: Any, field_name: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{field_name} must be a non-empty path")
    path = Path(value).expanduser()
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _positive_number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ConfigurationError(f"{name} must be positive")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigurationError(f"{name} must be positive") from exc
    if not math.isfinite(number) or number <= 0:
        raise ConfigurationError(f"{name} must be a finite positive number")
    return number


def load_config(path: str | Path | None = None) -> CollectorConfig:
    config_path = Path(path).expanduser() if path else DEFAULT_CONFIG
    if not config_path.is_absolute():
        config_path = (Path.cwd() / config_path).resolve()
    if not config_path.is_file():
        raise ConfigurationError(f"Configuration file not found: {config_path}")
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ConfigurationError(
            f"Invalid JSON in {config_path} at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise ConfigurationError(f"Cannot read configuration {config_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigurationError("The history collector config must be a JSON object")

    tz_name = data.get("timezone", "Asia/Tehran")
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise ConfigurationError("timezone must be a non-empty IANA timezone name")
    tz = resolve_timezone(tz_name.strip())

    range_cfg = data.get("range")
    if not isinstance(range_cfg, dict):
        raise ConfigurationError("Missing object: range")
    start = parse_config_datetime(range_cfg.get("start"), "start", tz)
    end = parse_config_datetime(range_cfg.get("end"), "end", tz)
    if end < start:
        raise ConfigurationError("range.end must be greater than or equal to range.start")

    source_cfg = data.get("source")
    if not isinstance(source_cfg, dict):
        raise ConfigurationError("Missing object: source")
    query_dir = _resolve_path(source_cfg.get("queries_dir"), "source.queries_dir")
    if not query_dir.is_dir():
        raise ConfigurationError(f"Queries directory does not exist: {query_dir}")
    selected = source_cfg.get("panel_files")
    if not isinstance(selected, list) or not selected:
        raise ConfigurationError("source.panel_files must be a non-empty list; use [\"*\"] for all query files")
    normalized: list[str] = []
    for item in selected:
        if not isinstance(item, str) or not item.strip():
            raise ConfigurationError("Each source.panel_files entry must be a non-empty string")
        item = item.strip()
        if item != "*" and (Path(item).name != item or item in {".", ".."}):
            raise ConfigurationError(f"Panel selectors must be filenames or stems, not paths: {item!r}")
        normalized.append(item)
    if "*" in normalized and len(normalized) != 1:
        raise ConfigurationError('Use ["*"] by itself to select every JSON query file')

    output_cfg = data.get("output")
    if not isinstance(output_cfg, dict):
        raise ConfigurationError("Missing object: output")
    output_dir = _resolve_path(output_cfg.get("directory", "raw_collector"), "output.directory")
    canonical_history_root = (PROJECT_ROOT / "raw_collector").resolve()
    if output_dir != canonical_history_root:
        raise ConfigurationError(
            "output.directory must resolve to the single History storage root: "
            f"{canonical_history_root}"
        )
    grafana_cfg = data.get("grafana")
    if not isinstance(grafana_cfg, dict):
        raise ConfigurationError("Missing object: grafana")
    base_url = grafana_cfg.get("base_url")
    if not isinstance(base_url, str) or not base_url.strip().lower().startswith(("http://", "https://")):
        raise ConfigurationError("grafana.base_url must begin with http:// or https://")

    timeout_seconds = _positive_number(
        grafana_cfg.get("timeout_seconds", 10), "grafana.timeout_seconds"
    )
    if timeout_seconds > 10:
        raise ConfigurationError(
            "grafana.timeout_seconds must not exceed 10 seconds per History query attempt"
        )
    _positive_number(grafana_cfg.get("retry_backoff_seconds", 2.0), "grafana.retry_backoff_seconds")
    retries = grafana_cfg.get("retries", 0)
    if not isinstance(retries, int) or isinstance(retries, bool) or retries != 0:
        raise ConfigurationError(
            "grafana.retries must be 0; History retries are controlled by the two-pass collector"
        )
    max_bytes = grafana_cfg.get("max_response_bytes", 268435456)
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 1024:
        raise ConfigurationError("grafana.max_response_bytes must be an integer >= 1024")
    interval = output_cfg.get("interval_seconds", 120)
    if not isinstance(interval, int) or isinstance(interval, bool) or interval != 120:
        raise ConfigurationError(
            "output.interval_seconds must be exactly 120 to preserve the 2-minute source/Baseline grid"
        )
    cap = output_cfg.get("max_data_points_cap", 2_000_000)
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        raise ConfigurationError("output.max_data_points_cap must be a positive integer")

    # Access required settings now so malformed sub-objects fail before any prompt or network activity.
    runtime_cfg = data.get("runtime", {})
    if not isinstance(runtime_cfg, dict):
        raise ConfigurationError("runtime must be an object")
    attempts = runtime_cfg.get("prompt_attempts", 3)
    if not isinstance(attempts, int) or isinstance(attempts, bool) or not 1 <= attempts <= 10:
        raise ConfigurationError("runtime.prompt_attempts must be between 1 and 10")
    max_concurrent_panels = runtime_cfg.get("max_concurrent_panels", 50)
    if (
        not isinstance(max_concurrent_panels, int)
        or isinstance(max_concurrent_panels, bool)
        or not 1 <= max_concurrent_panels <= 50
    ):
        raise ConfigurationError("runtime.max_concurrent_panels must be an integer from 1 to 50")
    if not isinstance(data.get("range", {}).get("end_inclusive", True), bool):
        raise ConfigurationError("range.end_inclusive must be true or false")
    for section_name, section, keys in (
        ("output", output_cfg, ("overwrite_existing", "write_metadata")),
        ("runtime", runtime_cfg, ("continue_on_panel_error", "adaptive_range_enabled")),
        ("grafana", grafana_cfg, ("verify_tls",)),
    ):
        for key in keys:
            if key in section and not isinstance(section[key], bool):
                raise ConfigurationError(f"{section_name}.{key} must be true or false")
    for key in ("adaptive_range_fallback_days", "adaptive_range_fallback_hours"):
        values = runtime_cfg.get(key)
        if values is not None:
            if not isinstance(values, list):
                raise ConfigurationError(f"runtime.{key} must be an array of positive integers")
            for index, value in enumerate(values):
                if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                    raise ConfigurationError(
                        f"runtime.{key}[{index}] must be a positive integer"
                    )

    return CollectorConfig(
        raw=data,
        timezone=tz,
        timezone_name=tz_name.strip(),
        start=start,
        end=end,
        query_dir=query_dir,
        output_dir=output_dir,
        panel_files=tuple(normalized),
    )
