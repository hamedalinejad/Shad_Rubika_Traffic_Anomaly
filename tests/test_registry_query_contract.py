from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _registry():
    return json.loads((ROOT / "config" / "collector.json").read_text(encoding="utf-8"))


def _query_sql(series: dict) -> str:
    query_path = ROOT / str(series["query_file"])
    payload = json.loads(query_path.read_text(encoding="utf-8"))
    queries = payload.get("queries") or []
    sql_parts = [
        str(item.get("rawSql") or "")
        for item in queries
        if isinstance(item, dict) and item.get("rawSql")
    ]
    assert sql_parts, f"{series['series_id']} has no rawSql in {query_path}"
    return "\n".join(sql_parts)


def test_all_enabled_zabbix_queries_are_bounded_and_latest_first():
    cfg = _registry()
    enabled = [item for item in cfg["series"] if item.get("enabled")]

    assert len(enabled) == 30
    for series in enabled:
        sql = _query_sql(series)
        # No time bound: latest stale/future observations must reach Collector
        # so it can emit explicit freshness/clock-skew status.
        assert not re.search(r"\bclock\s*[<>]=?\s*UNIX_TIMESTAMP", sql, re.I), series["series_id"]
        assert re.search(r"ORDER\s+BY\s+clock\s+DESC\s+LIMIT\s+10\b", sql, re.I), series["series_id"]


def test_all_enabled_query_value_aliases_match_registry_fields():
    cfg = _registry()
    enabled = [item for item in cfg["series"] if item.get("enabled")]

    for series in enabled:
        sql = _query_sql(series)
        aliases = re.findall(
            r"\bvalue\s+AS\s+[`'\"]([^`'\"]+)[`'\"]",
            sql,
            re.I,
        )
        accepted = {
            str(name).strip().casefold()
            for name in (series.get("value_field_names") or [])
        }
        assert aliases, f"{series['series_id']} has no explicit value alias"
        assert any(alias.strip().casefold() in accepted for alias in aliases), (
            series["series_id"], aliases, sorted(accepted)
        )


def test_five_minute_bdc_sources_have_cadence_aware_retry_and_stale_budgets():
    cfg = _registry()
    bdc = [
        item for item in cfg["series"]
        if item.get("series_id") in {
            "MCI_BDC_EDGE_SESSIONS_INT",
            "MCI_BDC_EDGE_SESSIONS_WAN",
            "MCI_BDC_EDGE_SESSIONS_GSM",
        }
    ]

    assert len(bdc) == 3
    for series in bdc:
        schedule = series.get("schedule") or {}
        assert schedule.get("source_interval_seconds") == 300
        assert schedule.get("expected_lag_seconds") == 300
        assert schedule.get("retry_lag_tolerance_seconds") == 90
        assert schedule.get("stale_slack_seconds") == 300
        assert schedule.get("stale_error_slack_seconds") == 600
