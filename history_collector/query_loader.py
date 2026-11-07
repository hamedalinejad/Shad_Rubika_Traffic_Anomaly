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
    history_cfg = data.get("history") or {}
    if history_cfg:
        if not isinstance(history_cfg, dict):
            raise QueryConfigurationError(f"{path.name}: history metadata must be an object")
        filter_mode = str(history_cfg.get("filter_mode") or "sql_bounds")
        if filter_mode not in {"sql_bounds", "grafana_macro"}:
            raise QueryConfigurationError(f"{path.name}: unsupported history.filter_mode={filter_mode!r}")
        if filter_mode == "grafana_macro":
            required_column = str(history_cfg.get("time_column") or "").strip()
            for index, query in enumerate(queries):
                sql = str(query.get("rawSql") or "")
                normalized_sql = re.sub(r"\s+", " ", sql).casefold()
                normalized_column = re.sub(r"\s+", " ", required_column).casefold()

                if required_column and normalized_column not in normalized_sql:
                    raise QueryConfigurationError(
                        f"{path.name}: queries[{index}] does not use history.time_column={required_column!r}"
                    )

                # $__timeFilter takes a single date-column argument. Passing a
                # function with commas (e.g. DATEADD(MINUTE, -210, dt)) is unsafe:
                # Grafana's MSSQL macro parser can split at the first comma.
                time_filter_matches = list(
                    re.finditer(r"\$__timeFilter\s*\(([^)]*)\)", sql, re.IGNORECASE)
                )
                has_time_from = bool(re.search(r"\$__timeFrom\s*\(\s*\)", sql, re.IGNORECASE))
                has_time_to = bool(re.search(r"\$__timeTo\s*\(\s*\)", sql, re.IGNORECASE))

                if time_filter_matches:
                    if has_time_from or has_time_to:
                        raise QueryConfigurationError(
                            f"{path.name}: queries[{index}] must not mix $__timeFilter with $__timeFrom/__timeTo"
                        )
                    if any("," in match.group(1) for match in time_filter_matches):
                        raise QueryConfigurationError(
                            f"{path.name}: queries[{index}] passes a comma-containing expression to $__timeFilter; use a simple column or BETWEEN $__timeFrom() AND $__timeTo()"
                        )
                elif has_time_from and has_time_to:
                    if not required_column:
                        raise QueryConfigurationError(
                            f"{path.name}: history.time_column is required with $__timeFrom() and $__timeTo()"
                        )
                    between_pattern = (
                        re.escape(re.sub(r"\s+", " ", required_column))
                        + r"\s+BETWEEN\s+\$__timeFrom\s*\(\s*\)"
                        + r"\s+AND\s+\$__timeTo\s*\(\s*\)"
                    )
                    if not re.search(between_pattern, re.sub(r"\s+", " ", sql), re.IGNORECASE):
                        raise QueryConfigurationError(
                            f"{path.name}: queries[{index}] must filter history.time_column with BETWEEN $__timeFrom() AND $__timeTo()"
                        )
                else:
                    raise QueryConfigurationError(
                        f"{path.name}: queries[{index}] must use a simple $__timeFilter(column) or both $__timeFrom() and $__timeTo()"
                    )
    return PanelQueryFile(path=path, definition=data, sha256=hashlib.sha256(content.encode("utf-8")).hexdigest())


def _sql_tokens(sql: str) -> tuple[list[tuple[str, int, int, int]], list[int]]:
    """Tokenize SQL words outside strings/comments; keep source offsets and depth.

    This is intentionally a small lexical scanner, not a SQL parser. It is
    sufficient for the repository's read-only Grafana MySQL SELECT templates:
    quoted aliases/string literals/comments and nested subqueries cannot
    accidentally masquerade as top-level WHERE/GROUP/ORDER/LIMIT clauses.
    """
    tokens: list[tuple[str, int, int, int]] = []
    semicolons: list[int] = []
    index = 0
    depth = 0
    length = len(sql)
    while index < length:
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < length else ""

        if char.isspace():
            index += 1
            continue

        # MySQL comments: # line, -- line (with required following space),
        # and /* ... */ block comments.
        if char == "#":
            newline = sql.find("\n", index + 1)
            index = length if newline < 0 else newline + 1
            continue
        if char == "-" and next_char == "-" and (
            index + 2 >= length or sql[index + 2].isspace()
        ):
            newline = sql.find("\n", index + 2)
            index = length if newline < 0 else newline + 1
            continue
        if char == "/" and next_char == "*":
            close = sql.find("*/", index + 2)
            if close < 0:
                raise QueryConfigurationError("SQL contains an unterminated block comment")
            index = close + 2
            continue

        # String literals and quoted identifiers. Doubled quotes/backticks and
        # backslash-escaped characters are skipped as one opaque token.
        if char in {"'", '"', "`"}:
            quote = char
            token_start = index
            index += 1
            while index < length:
                if sql[index] == "\\":
                    index += 2
                    continue
                if sql[index] == quote:
                    if index + 1 < length and sql[index + 1] == quote:
                        index += 2
                        continue
                    token_end = index
                    index += 1
                    if quote == "`":
                        tokens.append((sql[token_start + 1:token_end].upper(), token_start, index, depth))
                    break
                index += 1
            else:
                raise QueryConfigurationError("SQL contains an unterminated quoted value or identifier")
            continue

        if char == "(":
            depth += 1
            index += 1
            continue
        if char == ")":
            depth -= 1
            if depth < 0:
                raise QueryConfigurationError("SQL contains an unmatched closing parenthesis")
            index += 1
            continue
        if char == ";":
            semicolons.append(index)
            index += 1
            continue

        if char.isalpha() or char == "_":
            token_start = index
            index += 1
            while index < length and (sql[index].isalnum() or sql[index] in {"_", "$"}):
                index += 1
            tokens.append((sql[token_start:index].upper(), token_start, index, depth))
            continue
        index += 1

    if depth != 0:
        raise QueryConfigurationError("SQL contains unmatched parentheses")
    return tokens, semicolons


def _top_level_clause(tokens: list[tuple[str, int, int, int]], words: tuple[str, ...]) -> int | None:
    wanted = tuple(word.upper() for word in words)
    for index in range(0, len(tokens) - len(wanted) + 1):
        window = tokens[index:index + len(wanted)]
        if all(token[0] == word and token[3] == 0 for token, word in zip(window, wanted)):
            return window[0][1]
    return None


def _basic_select_check(sql: str, panel_name: str, index: int) -> None:
    if not isinstance(sql, str) or not sql.strip():
        raise QueryConfigurationError(f"{panel_name}: queries[{index}] has no SQL text")
    tokens, semicolons = _sql_tokens(sql)
    if not tokens or tokens[0][0] != "SELECT" or tokens[0][3] != 0:
        raise QueryConfigurationError(f"{panel_name}: queries[{index}] must be a read-only SELECT query")

    # A final semicolon is optional; any other unquoted/uncommented delimiter
    # would permit multiple statements and is rejected.
    nonterminal_semicolons = [
        position for position in semicolons
        if sql[position + 1:].strip()
    ]
    if nonterminal_semicolons or len(semicolons) > 1:
        raise QueryConfigurationError(f"{panel_name}: queries[{index}] contains a forbidden SQL statement separator")

    all_words = [token[0] for token in tokens]
    if any(token[0] == "UNION" and token[3] == 0 for token in tokens):
        raise QueryConfigurationError(
            f"{panel_name}: queries[{index}] uses top-level UNION; each SELECT branch must be configured as a separate History panel so time bounds cannot be bypassed."
        )
    forbidden_sequences = (
        ("INTO", "OUTFILE"),
        ("INTO", "DUMPFILE"),
        ("FOR", "UPDATE"),
        ("LOCK", "IN", "SHARE", "MODE"),
    )
    for sequence in forbidden_sequences:
        if any(tuple(all_words[i:i + len(sequence)]) == sequence for i in range(len(all_words) - len(sequence) + 1)):
            raise QueryConfigurationError(
                f"{panel_name}: queries[{index}] contains a SQL clause that is not allowed for read-only history collection"
            )
    if "CLOCK" not in all_words:
        raise QueryConfigurationError(
            f"{panel_name}: queries[{index}] must expose/filter the Zabbix 'clock' timestamp column"
        )


def _strip_ordering_and_limit(sql: str) -> str:
    """Remove top-level ORDER BY/LIMIT/OFFSET, preserving nested query clauses."""
    tokens, _semicolons = _sql_tokens(sql)
    positions = [
        position for words in (("ORDER", "BY"), ("LIMIT",), ("OFFSET",))
        if (position := _top_level_clause(tokens, words)) is not None
    ]
    return sql[:min(positions)].rstrip() if positions else sql.strip()
    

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
    tokens, _semicolons = _sql_tokens(query)
    group_positions = [
        position for words in (("GROUP", "BY"), ("HAVING",))
        if (position := _top_level_clause(tokens, words)) is not None
    ]
    if group_positions:
        group_position = min(group_positions)
        head, tail = query[:group_position].rstrip(), " " + query[group_position:].lstrip()
    else:
        head, tail = query.rstrip(), ""

    tokens, _semicolons = _sql_tokens(head)
    where_position = _top_level_clause(tokens, ("WHERE",))
    bounds = f"clock >= {int(start_epoch)} AND clock <= {int(end_epoch)}"
    if where_position is not None:
        # Find the WHERE token's end using the token offsets, not a second regex.
        where_end = next(token[2] for token in tokens if token[0] == "WHERE" and token[3] == 0)
        prefix = head[:where_position].rstrip()
        condition = head[where_end:].strip()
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
    history_cfg = panel.definition.get("history") or {}
    filter_mode = str(history_cfg.get("filter_mode") or "sql_bounds")
    body.pop("history", None)
    query_specs: list[dict[str, Any]] = []
    duration = max(0, end_epoch_seconds - start_epoch_seconds)
    points_estimate = max(1, duration // expected_step_seconds + 2)
    max_points = min(max_data_points_cap, points_estimate)

    for index, original in enumerate(panel.definition["queries"]):
        query = dict(original)
        if filter_mode == "grafana_macro":
            raw_sql = str(original["rawSql"])
            uses_time_filter = bool(re.search(r"\$__timeFilter\s*\(", raw_sql, re.IGNORECASE))
            uses_time_from = bool(re.search(r"\$__timeFrom\s*\(\s*\)", raw_sql, re.IGNORECASE))
            uses_time_to = bool(re.search(r"\$__timeTo\s*\(\s*\)", raw_sql, re.IGNORECASE))
            if not (uses_time_filter or (uses_time_from and uses_time_to)):
                raise QueryConfigurationError(
                    f"{panel.name}: queries[{index}] must use $__timeFilter(column) or both $__timeFrom() and $__timeTo() for Grafana-managed history bounds"
                )
            query["rawSql"] = raw_sql
        else:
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
