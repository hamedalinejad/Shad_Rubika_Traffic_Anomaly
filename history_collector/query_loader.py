"""Loads only JSON panel/query definitions from config/queries."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ConfigurationError, CollectorConfig


class QueryConfigurationError(ValueError):
    """A panel's query JSON is invalid or is not a supported read-only query."""


@dataclass(frozen=True)
class PanelQueryFile:
    path: Path
    definition: dict[str, Any]
    sha256: str

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def panel_id(self) -> str:
        return self.path.stem


def discover_panel_files(cfg: CollectorConfig) -> list[Path]:
    available = sorted(
        (p for p in cfg.query_dir.glob("*.json") if p.is_file()),
        key=lambda p: p.name.casefold(),
    )
    if not available:
        raise ConfigurationError(f"No *.json query files found in {cfg.query_dir}")

    if cfg.panel_files == ("*",):
        return available

    by_name = {p.name.casefold(): p for p in available}
    by_stem = {p.stem.casefold(): p for p in available}
    chosen: list[Path] = []
    unknown: list[str] = []
    seen: set[Path] = set()
    for selector in cfg.panel_files:
        file_key = selector.casefold()
        selected = by_name.get(file_key)
        if selected is None and not selector.lower().endswith(".json"):
            selected = by_stem.get(file_key)
        if selected is None:
            unknown.append(selector)
        elif selected not in seen:
            chosen.append(selected)
            seen.add(selected)
    if unknown:
        available_text = ", ".join(p.name for p in available[:20])
        if len(available) > 20:
            available_text += f", ... ({len(available)} total)"
        raise ConfigurationError(
            f"Unknown panel selector(s): {', '.join(unknown)}. JSON files in queries directory include: {available_text}"
        )
    if not chosen:
        raise ConfigurationError("Panel selection resolved to zero query files")
    return sorted(chosen, key=lambda p: p.name.casefold())


def load_panel_query(path: Path) -> PanelQueryFile:
    try:
        content = path.read_text(encoding="utf-8-sig")
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise QueryConfigurationError(
            f"{path.name}: malformed JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise QueryConfigurationError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise QueryConfigurationError(f"{path.name}: top-level JSON value must be an object")
    queries = data.get("queries")
    if not isinstance(queries, list) or not queries:
        raise QueryConfigurationError(f"{path.name}: expected a non-empty 'queries' array")
    seen_ref_ids: set[str] = set()
    for index, query in enumerate(queries):
        if not isinstance(query, dict):
            raise QueryConfigurationError(f"{path.name}: queries[{index}] must be an object")
        sql = query.get("rawSql")
        if not isinstance(sql, str) or not sql.strip():
            raise QueryConfigurationError(f"{path.name}: queries[{index}] has no rawSql string")
        datasource = query.get("datasource")
        if not isinstance(datasource, dict) or not isinstance(datasource.get("uid"), str) or not datasource["uid"].strip():
            raise QueryConfigurationError(f"{path.name}: queries[{index}] must define a non-empty datasource.uid")
        ref_id = str(query.get("refId") or chr(ord("A") + min(index, 25))).strip()
        if not ref_id or ref_id in seen_ref_ids:
            raise QueryConfigurationError(f"{path.name}: queries[{index}] has a missing or duplicate refId={ref_id!r}")
        seen_ref_ids.add(ref_id)
        if "maxDataPoints" in query:
            max_points = query["maxDataPoints"]
            if isinstance(max_points, bool) or not isinstance(max_points, int) or max_points < 0:
                raise QueryConfigurationError(f"{path.name}: queries[{index}].maxDataPoints must be a non-negative integer")
        _basic_select_check(sql, path.name, index)
    return PanelQueryFile(path=path, definition=data, sha256=hashlib.sha256(content.encode("utf-8")).hexdigest())


def _basic_select_check(sql: str, panel_name: str, index: int) -> None:
    cleaned = sql.strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    if not re.match(r"^SELECT\b", cleaned, flags=re.IGNORECASE):
        raise QueryConfigurationError(f"{panel_name}: queries[{index}] must be a read-only SELECT query")
    # Query config is a repository asset, but multi-statement SQL is never sent.
    if ";" in cleaned:
        raise QueryConfigurationError(f"{panel_name}: queries[{index}] contains a forbidden SQL statement separator")
    forbidden = (
        r"\bINTO\s+(?:OUTFILE|DUMPFILE)\b",
        r"\bFOR\s+UPDATE\b",
        r"\bLOCK\s+IN\s+SHARE\s+MODE\b",
    )
    if any(re.search(pattern, cleaned, flags=re.IGNORECASE) for pattern in forbidden):
        raise QueryConfigurationError(
            f"{panel_name}: queries[{index}] contains a SQL clause that is not allowed for read-only history collection"
        )
    if not re.search(r"\bclock\b", cleaned, flags=re.IGNORECASE):
        raise QueryConfigurationError(
            f"{panel_name}: queries[{index}] must expose/filter the Zabbix 'clock' timestamp column"
        )


def _strip_ordering_and_limit(sql: str) -> str:
    """Remove ORDER BY/LIMIT/OFFSET; history is sorted locally and must not truncate."""
    match = re.search(r"\b(?:ORDER\s+BY|LIMIT|OFFSET)\b", sql, flags=re.IGNORECASE)
    if not match:
        return sql.strip()
    return sql[:match.start()].rstrip()


def build_historical_sql(sql: str, start_epoch: int, end_epoch: int) -> str:
    """Inject epoch-second bounds into a simple, read-only MySQL SELECT query.

    Existing filters are enclosed in parentheses so an existing OR expression
    cannot bypass the date constraint. ORDER BY/LIMIT/OFFSET are stripped:
    returned points are sorted locally, and LIMIT would truncate history.
    """
    _basic_select_check(sql, "query", 0)
    if start_epoch > end_epoch:
        raise QueryConfigurationError("start epoch must not be after end epoch")
    query = sql.strip()
    if query.endswith(";"):
        query = query[:-1].rstrip()
    query = _strip_ordering_and_limit(query)

    # Keep GROUP BY/HAVING clauses after the new WHERE predicate.
    group_match = re.search(r"\b(?:GROUP\s+BY|HAVING)\b", query, flags=re.IGNORECASE)
    if group_match:
        head, tail = query[:group_match.start()].rstrip(), " " + query[group_match.start():].lstrip()
    else:
        head, tail = query.rstrip(), ""

    where_match = re.search(r"\bWHERE\b", head, flags=re.IGNORECASE)
    bounds = f"clock >= {int(start_epoch)} AND clock <= {int(end_epoch)}"
    if where_match:
        prefix = head[:where_match.start()].rstrip()
        condition = head[where_match.end():].strip()
        if not condition:
            raise QueryConfigurationError("SQL query contains WHERE with no condition")
        head = f"{prefix} WHERE ({condition}) AND ({bounds})"
    else:
        head = f"{head} WHERE {bounds}"
    return (head + tail).strip()


def build_request_body(
    panel: PanelQueryFile,
    start_epoch_ms: int,
    end_epoch_ms: int,
    start_epoch_seconds: int,
    end_epoch_seconds: int,
    expected_step_seconds: int,
    max_data_points_cap: int,
) -> dict[str, Any]:
    body = dict(panel.definition)
    query_specs: list[dict[str, Any]] = []
    duration = max(0, end_epoch_seconds - start_epoch_seconds)
    points_estimate = max(1, duration // expected_step_seconds + 2)
    max_points = min(max_data_points_cap, points_estimate)

    for index, original in enumerate(panel.definition["queries"]):
        query = dict(original)
        query["rawSql"] = build_historical_sql(
            str(original["rawSql"]), start_epoch_seconds, end_epoch_seconds
        )
        query["refId"] = str(query.get("refId") or chr(ord("A") + min(index, 25)))
        original_max_points = query.get("maxDataPoints", 0)
        if isinstance(original_max_points, bool) or not isinstance(original_max_points, int) or original_max_points < 0:
            raise QueryConfigurationError(
                f"{panel.name}: queries[{index}].maxDataPoints must be a non-negative integer"
            )
        query["maxDataPoints"] = min(max_data_points_cap, max(max_points, original_max_points, 1))
        query["intervalMs"] = expected_step_seconds * 1000
        query_specs.append(query)

    body["from"] = str(start_epoch_ms)
    body["to"] = str(end_epoch_ms)
    body["queries"] = query_specs
    return body
