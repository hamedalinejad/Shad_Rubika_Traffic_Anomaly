# -*- coding: utf-8 -*-
"""
===============================================================================
RUBIKA MAIN
GRAFANA LIVE DATA EXTRACTOR - SERVER EDITION
VERSION 5.0 - GRAFANA 13 CLEAN / LIGHT / PANEL-VIEW
===============================================================================

تغییرات نسخه ۵:
    - فایل ۵۰۰ مگابایتی Chart_Data حذف شد.
    - خروجی اصلی سبک و قابل استفاده در NOC است.
    - فولدر panels/panel-view با گزارش HTML تمیز و گرافیکی اضافه شد.
    - تمام timestampها به Asia/Tehran تبدیل می‌شوند.
    - all_numeric_points دیگر ذخیره نمی‌شود (علت اصلی حجم).
    - پشتیبانی dual-schema (legacy + dashboard.grafana.app/v2) حفظ شد.
    - فقط Selenium + Chrome binary (بدون وابستگی اضافی).
===============================================================================
"""

from __future__ import annotations

import csv
import json
import logging
import math
import re
import statistics
import sys
import time
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service

# =============================================================================
# CONFIGURATION
# =============================================================================

BASE_DIR = Path(__file__).resolve().parent

CHROME_PATH = BASE_DIR / "bin" / "chrome" / "chrome.exe"
CHROMEDRIVER_PATH = BASE_DIR / "bin" / "chromedriver.exe"

GRAFANA_URL = (
    "http://172.21.19.40:3000/"
    "d/5oujDq14k/rubika-main"
    "?orgId=1"
    "&from=now-6h"
    "&to=now"
    "&timezone=browser"
    "&var-Timeshift=86400"
    "&refresh=5m"
)

LOGIN_WAIT_SECONDS = 30
GRAFANA_WAIT_SECONDS = 5
PAGE_LOAD_TIMEOUT = 120
SCRIPT_TIMEOUT = 120

QUERY_RETRIES = 3
QUERY_RETRY_DELAY_SECONDS = 2

# برای استفاده نظارتی عدد پایین‌تر توصیه می‌شود (۵۰۰–۲۰۰۰)
MAX_DATA_POINTS = 2000
INTERVAL_MS = 1000

LATEST_POINTS_TO_SHOW = 20
SPARKLINE_POINTS = 60

EXPORT_REFERENCE_FILE = BASE_DIR / "grafana_dashboard_export.json"
USE_LOCAL_EXPORT_REFERENCE = True

OUTPUT_DIR = BASE_DIR / "grafana_data_output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

RAW_DIR = OUTPUT_DIR / "raw"
RAW_DIR.mkdir(parents=True, exist_ok=True)

PANELS_DIR = OUTPUT_DIR / "panels"
PANELS_DIR.mkdir(parents=True, exist_ok=True)

PANEL_VIEW_DIR = PANELS_DIR / "panel-view"
PANEL_VIEW_DIR.mkdir(parents=True, exist_ok=True)

CSV_DIR = OUTPUT_DIR / "csv"
CSV_DIR.mkdir(parents=True, exist_ok=True)

TABLE_DIR = OUTPUT_DIR / "tables"
TABLE_DIR.mkdir(parents=True, exist_ok=True)

DATA_FILE = OUTPUT_DIR / "RUBIKA_MAIN_DATA.json"
ERROR_FILE = OUTPUT_DIR / "RUBIKA_MAIN_ERRORS.json"
METADATA_FILE = OUTPUT_DIR / "RUBIKA_MAIN_METADATA.json"
REPORT_FILE = OUTPUT_DIR / "RUBIKA_MAIN_LIVE_REPORT.txt"
LOG_FILE = OUTPUT_DIR / "grafana_extractor.log"
INDEX_HTML = PANEL_VIEW_DIR / "index.html"

IRAN_OFFSET = timezone(timedelta(hours=3, minutes=30))

# =============================================================================
# LOGGING
# =============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger("rubika-grafana-extractor-v5")

# =============================================================================
# BROWSER API FETCH
# =============================================================================

API_FETCH_SCRIPT = r"""
const url = arguments[0];
const method = arguments[1] || "GET";
const body = arguments[2];
const done = arguments[arguments.length - 1];

(async () => {
    try {
        const options = {
            method: method,
            credentials: "same-origin",
            cache: "no-store",
            headers: { "Accept": "application/json, text/plain, */*" }
        };
        if (body !== null && body !== undefined) {
            options.headers["Content-Type"] = "application/json";
            options.body = JSON.stringify(body);
        }
        const response = await fetch(url, options);
        const contentType = response.headers.get("content-type") || "";
        const text = await response.text();
        let parsed = null;
        let jsonError = null;
        if (text) {
            try { parsed = JSON.parse(text); }
            catch (e) { jsonError = String(e); }
        }
        done({
            ok: response.ok,
            status: response.status,
            statusText: response.statusText,
            url: response.url,
            contentType,
            textLength: text.length,
            textPreview: text.substring(0, 8000),
            text,
            json: parsed,
            jsonError
        });
    } catch (e) {
        done({
            ok: false,
            status: 0,
            statusText: "FETCH_EXCEPTION",
            url,
            contentType: "",
            textLength: 0,
            textPreview: "",
            text: "",
            json: null,
            jsonError: String(e)
        });
    }
})();
"""


def grafana_api(driver: webdriver.Chrome, path: str, method: str = "GET", body: Any = None) -> Dict[str, Any]:
    return driver.execute_async_script(API_FETCH_SCRIPT, path, method, body)


def require_json_response(response: Dict[str, Any], operation: str) -> Any:
    if not response:
        raise RuntimeError(f"{operation}: empty browser response")
    if not response.get("ok"):
        raise RuntimeError(
            f"{operation} failed. HTTP={response.get('status')} "
            f"STATUS={response.get('statusText')} "
            f"PREVIEW={response.get('textPreview')}"
        )
    data = response.get("json")
    if data is None:
        raise RuntimeError(
            f"{operation} returned non-JSON. "
            f"Content-Type={response.get('contentType')} "
            f"Preview={response.get('textPreview')}"
        )
    return data


# =============================================================================
# TIMEZONE HELPERS
# =============================================================================

def now_iran_string() -> str:
    return (
        datetime.now(timezone.utc)
        .astimezone(IRAN_OFFSET)
        .replace(tzinfo=None)
        .strftime("%Y-%m-%d %H:%M:%S")
    )


def epoch_to_iran(value: Any) -> str:
    """Convert any common epoch (s / ms / us / ns) to Iran local time string."""
    if value is None:
        return "-"
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return str(value)

    try:
        absolute = abs(numeric)
        if absolute < 10_000_000_000:          # seconds
            seconds = numeric
        elif absolute < 10_000_000_000_000:    # milliseconds
            seconds = numeric / 1000.0
        elif absolute < 10_000_000_000_000_000:  # microseconds
            seconds = numeric / 1_000_000.0
        else:                                  # nanoseconds
            seconds = numeric / 1_000_000_000.0

        dt = datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(IRAN_OFFSET)
        return dt.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(value)


# =============================================================================
# GENERAL HELPERS
# =============================================================================

def safe_filename(value: Any) -> str:
    value = "unknown" if value is None else str(value)
    value = re.sub(r'[<>:"/\\|?*]', "_", value).strip()
    return (value or "unknown")[:160]


def safe_json_string(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def save_json(path: Path, data: Any, compact: bool = False) -> None:
    kwargs = {"ensure_ascii": False, "default": str}
    if compact:
        kwargs["separators"] = (",", ":")
    else:
        kwargs["indent"] = 2
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, **kwargs)


def save_text(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def numeric_value(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def format_number(value: Any) -> str:
    if value is None:
        return "-"
    number = numeric_value(value)
    if number is None:
        return str(value)
    if number.is_integer():
        return f"{int(number):,}"
    return f"{number:,.4f}"


def load_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


# =============================================================================
# URL / DASHBOARD ID
# =============================================================================

def extract_dashboard_slug(url: str) -> Optional[str]:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if "d" in parts:
        index = parts.index("d")
        if index + 1 < len(parts):
            return parts[index + 1]
    return None


def extract_org_id(url: str) -> str:
    query = parse_qs(urlparse(url).query)
    values = query.get("orgId")
    return values[0] if values else "1"


def extract_url_context(url: str) -> Dict[str, Any]:
    query = parse_qs(urlparse(url).query)
    variables: Dict[str, Any] = OrderedDict()
    for key, values in query.items():
        if key.startswith("var-"):
            variables[key[4:]] = values if len(values) != 1 else values[0]
    return {
        "from": query.get("from", [None])[0],
        "to": query.get("to", [None])[0],
        "timezone": query.get("timezone", [None])[0],
        "org_id": query.get("orgId", ["1"])[0],
        "variables_from_url": variables,
    }


# =============================================================================
# DASHBOARD STRUCTURE - V1 + V2 (Grafana 13)
# =============================================================================

def legacy_dashboard_object(response: Any) -> Optional[Dict[str, Any]]:
    if isinstance(response, dict) and isinstance(response.get("dashboard"), dict):
        return response["dashboard"]
    return response if isinstance(response, dict) else None


def load_local_export_reference() -> Optional[Dict[str, Any]]:
    if not USE_LOCAL_EXPORT_REFERENCE or not EXPORT_REFERENCE_FILE.exists():
        return None
    try:
        data = load_json(EXPORT_REFERENCE_FILE)
        return data if isinstance(data, dict) and str(data.get("apiVersion", "")).endswith("/v2") else None
    except Exception as exc:
        logger.warning("Local export reference could not be loaded: %s", exc)
        return None


def v2_variables(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    variables = spec.get("variables", []) if isinstance(spec, dict) else []
    if not isinstance(variables, list):
        return result
    for wrapper in variables:
        if not isinstance(wrapper, dict):
            continue
        kind = wrapper.get("kind")
        vspec = wrapper.get("spec", {})
        if not isinstance(vspec, dict):
            continue
        result.append({
            "kind": kind,
            "name": vspec.get("name"),
            "label": vspec.get("label"),
            "type": "custom" if kind == "CustomVariable" else kind,
            "query": vspec.get("query"),
            "definition": vspec.get("definition"),
            "current": vspec.get("current"),
            "options": vspec.get("options", []),
            "refresh": vspec.get("refresh"),
            "regex": vspec.get("regex"),
            "hide": vspec.get("hide"),
            "includeAll": vspec.get("includeAll"),
            "multi": vspec.get("multi"),
            "sort": vspec.get("sort"),
            "allValue": vspec.get("allValue"),
            "skipUrlSync": vspec.get("skipUrlSync"),
        })
    return result


def legacy_variables(dashboard: Dict[str, Any]) -> List[Dict[str, Any]]:
    templating = dashboard.get("templating", {})
    variables = templating.get("list", []) if isinstance(templating, dict) else []
    if not isinstance(variables, list):
        return []
    result = []
    for variable in variables:
        if not isinstance(variable, dict):
            continue
        result.append({
            "kind": "legacy",
            "name": variable.get("name"),
            "label": variable.get("label"),
            "type": variable.get("type"),
            "query": variable.get("query"),
            "definition": variable.get("definition"),
            "current": variable.get("current"),
            "options": variable.get("options"),
            "refresh": variable.get("refresh"),
            "regex": variable.get("regex"),
            "hide": variable.get("hide"),
            "includeAll": variable.get("includeAll"),
            "multi": variable.get("multi"),
            "sort": variable.get("sort"),
            "allValue": variable.get("allValue"),
            "skipUrlSync": variable.get("skipUrlSync"),
        })
    return result


def build_variable_map(variables: List[Dict[str, Any]], url_variables: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    url_variables = url_variables or {}
    for variable in variables:
        name = variable.get("name")
        if not name:
            continue
        current = variable.get("current")
        value = text = None
        if isinstance(current, dict):
            value = current.get("value")
            text = current.get("text")
        else:
            value = text = current
        if name in url_variables:
            value = text = url_variables[name]
        result[name] = {"value": value, "text": text}
    for name, value in url_variables.items():
        result.setdefault(name, {"value": value, "text": value})
    return result


def replace_dashboard_variables(value: Any, variable_map: Dict[str, Dict[str, Any]]) -> Any:
    if not isinstance(value, str):
        return value
    result = value
    for name, item in variable_map.items():
        replacement = item.get("value")
        if replacement is None:
            continue
        if isinstance(replacement, list):
            replacement = ",".join(str(x) for x in replacement)
        replacement = str(replacement)
        for token in (
            "${" + name + "}",
            "$" + name,
            "${" + name + ":raw}",
            "${" + name + ":text}",
            "${" + name + ":csv}",
            "${" + name + ":json}",
        ):
            result = result.replace(token, replacement)
    return result


def recursively_replace_variables(value: Any, variable_map: Dict[str, Dict[str, Any]]) -> Any:
    if isinstance(value, str):
        return replace_dashboard_variables(value, variable_map)
    if isinstance(value, list):
        return [recursively_replace_variables(x, variable_map) for x in value]
    if isinstance(value, dict):
        return {k: recursively_replace_variables(v, variable_map) for k, v in value.items()}
    return value


def v2_panel_to_legacy(panel_wrapper: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(panel_wrapper, dict) or panel_wrapper.get("kind") != "Panel":
        return None
    spec = panel_wrapper.get("spec", {})
    if not isinstance(spec, dict):
        return None

    panel_id = spec.get("id")
    title = spec.get("title") or f"Panel {panel_id if panel_id is not None else '?'}"
    viz_config = spec.get("vizConfig", {})
    panel_type = viz_config.get("group") or "unknown"

    data_spec = spec.get("data", {}).get("spec", {})
    queries = data_spec.get("queries", [])
    if not isinstance(queries, list):
        queries = []

    targets: List[Dict[str, Any]] = []
    target_descriptions: List[Dict[str, Any]] = []

    for wrapper in queries:
        if not isinstance(wrapper, dict):
            continue
        qwrap_spec = wrapper.get("spec", {})
        if not isinstance(qwrap_spec, dict):
            continue
        dq = qwrap_spec.get("query", {})
        if not isinstance(dq, dict):
            continue
        dq_spec = deepcopy(dq.get("spec", {}))
        if not isinstance(dq_spec, dict):
            dq_spec = {}
        ref_id = qwrap_spec.get("refId") or dq_spec.get("refId") or "A"
        ds = dq.get("datasource")
        ds_name = ds.get("name") if isinstance(ds, dict) else None
        ds_type = dq.get("group")
        target = dq_spec
        target["refId"] = ref_id
        target["datasource"] = {"uid": ds_name, "type": ds_type}
        if "hidden" in qwrap_spec:
            target["hidden"] = qwrap_spec.get("hidden")
        targets.append(target)
        target_descriptions.append({
            "refId": ref_id,
            "hidden": qwrap_spec.get("hidden", False),
            "datasource": {"uid": ds_name, "type": ds_type},
            "query_group": ds_type,
            "query_version": dq.get("version"),
            "kind": dq.get("kind"),
            "spec": deepcopy(dq_spec),
        })

    datasource = deepcopy(targets[0].get("datasource")) if targets else None

    return {
        "id": panel_id,
        "title": title,
        "type": panel_type,
        "description": spec.get("description", ""),
        "targets": targets,
        "datasource": datasource,
        "fieldConfig": viz_config.get("spec", {}).get("fieldConfig") if isinstance(viz_config.get("spec"), dict) else None,
        "options": viz_config.get("spec", {}).get("options") if isinstance(viz_config.get("spec"), dict) else None,
        "transparent": spec.get("transparent"),
        "gridPos": None,
        "transformations_v2": deepcopy(data_spec.get("transformations", [])),
        "queryOptions_v2": deepcopy(data_spec.get("queryOptions", {})),
        "target_descriptions_v2": target_descriptions,
        "source_schema": "grafana_v2",
        "raw_v2_panel": deepcopy(panel_wrapper),
    }


def v2_get_panels(dashboard_v2: Dict[str, Any]) -> List[Dict[str, Any]]:
    elements = dashboard_v2.get("spec", {}).get("elements", {})
    if not isinstance(elements, dict):
        return []
    result = []
    for _, element in elements.items():
        panel = v2_panel_to_legacy(element)
        if panel is not None:
            result.append(panel)
    result.sort(key=lambda p: (p.get("id") is None, p.get("id", 0)))
    return result


def flatten_legacy_panels(panels: Any, result: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    if result is None:
        result = []
    if not isinstance(panels, list):
        return result
    for panel in panels:
        if not isinstance(panel, dict):
            continue
        result.append(panel)
        nested = panel.get("panels")
        if isinstance(nested, list):
            flatten_legacy_panels(nested, result)
    return result


def get_legacy_panels(dashboard: Dict[str, Any]) -> List[Dict[str, Any]]:
    result = flatten_legacy_panels(dashboard.get("panels", []), [])
    rows = dashboard.get("rows", [])
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                flatten_legacy_panels(row.get("panels", []), result)
    return result


def extract_datasource(panel: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    datasource = panel.get("datasource")
    if datasource is None:
        return None
    if isinstance(datasource, str):
        return {"uid": None, "type": None, "name": datasource}
    if isinstance(datasource, dict):
        uid = datasource.get("uid") or datasource.get("name")
        return {"uid": uid, "type": datasource.get("type"), "name": datasource.get("name")}
    return None


def target_ref_id(target: Dict[str, Any], index: int) -> str:
    if isinstance(target, dict) and target.get("refId"):
        return str(target["refId"])
    return chr(65 + min(index, 25))


def extract_item_ids_from_text(value: Any) -> List[str]:
    if not isinstance(value, str):
        return []
    matches = re.findall(r"itemid\s*=\s*['\"]?(\d+)", value, flags=re.IGNORECASE)
    return list(dict.fromkeys(matches))


def extract_item_ids(target: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    if not isinstance(target, dict):
        return found
    for key in ("rawSql", "rawQuery", "query", "expression", "url"):
        found.extend(extract_item_ids_from_text(target.get(key)))
    return list(dict.fromkeys(found))


# =============================================================================
# QUERY CONSTRUCTION / EXECUTION
# =============================================================================

def normalize_target(panel: Dict[str, Any], target: Dict[str, Any], variables: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(target, dict):
        return None
    copy_target = recursively_replace_variables(deepcopy(target), variables)
    datasource = copy_target.get("datasource") or panel.get("datasource")
    if isinstance(datasource, dict):
        uid = datasource.get("uid") or datasource.get("name")
        ds_type = datasource.get("type")
        copy_target["datasource"] = {"uid": uid, "type": ds_type}
    elif isinstance(datasource, str):
        copy_target["datasource"] = {"uid": datasource, "type": None}
    else:
        return None
    if not copy_target.get("refId"):
        copy_target["refId"] = "A"
    copy_target["maxDataPoints"] = copy_target.get("maxDataPoints") or panel.get("maxDataPoints") or MAX_DATA_POINTS
    copy_target["intervalMs"] = copy_target.get("intervalMs") or panel.get("intervalMs") or INTERVAL_MS
    return copy_target


def execute_query_request(driver: webdriver.Chrome, queries: List[Dict[str, Any]], query_from: Any, query_to: Any) -> Dict[str, Any]:
    request = {"from": query_from, "to": query_to, "queries": queries}
    last_response = None
    last_error = None
    for attempt in range(1, QUERY_RETRIES + 1):
        try:
            response = grafana_api(driver, "/api/ds/query", method="POST", body=request)
            last_response = response
            if response.get("ok"):
                payload = response.get("json")
                if isinstance(payload, dict):
                    return {
                        "success": True,
                        "attempt": attempt,
                        "request": request,
                        "response": response,
                        "payload": payload,
                    }
                last_error = "Grafana returned HTTP success but JSON payload is missing."
            else:
                last_error = (
                    f"HTTP {response.get('status')} {response.get('statusText')}: "
                    f"{response.get('textPreview')}"
                )
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt < QUERY_RETRIES:
            time.sleep(QUERY_RETRY_DELAY_SECONDS)
    return {
        "success": False,
        "attempt": QUERY_RETRIES,
        "request": request,
        "response": last_response,
        "payload": None,
        "error": last_error,
    }


# =============================================================================
# DATAFRAME DECODING
# =============================================================================

def find_time_field_index(fields: List[Dict[str, Any]]) -> Optional[int]:
    if not isinstance(fields, list):
        return None
    for index, field in enumerate(fields):
        if isinstance(field, dict) and str(field.get("type", "")).lower() == "time":
            return index
    for index, field in enumerate(fields):
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", "")).lower()
        if name in {"time", "timestamp", "ts"}:
            return index
    for index, field in enumerate(fields):
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", "")).lower()
        if "time" in name:
            return index
    return None


def decode_frame(frame: Dict[str, Any], frame_index: int) -> List[Dict[str, Any]]:
    if not isinstance(frame, dict):
        return []
    schema = frame.get("schema", {})
    fields = schema.get("fields", []) if isinstance(schema, dict) else []
    data = frame.get("data", {})
    values = data.get("values", []) if isinstance(data, dict) else []
    if not isinstance(fields, list):
        fields = []
    if not isinstance(values, list):
        values = []

    row_count = 0
    for column in values:
        if isinstance(column, list):
            row_count = max(row_count, len(column))

    time_index = find_time_field_index(fields)
    rows: List[Dict[str, Any]] = []

    for row_index in range(row_count):
        row: Dict[str, Any] = {"_frame_index": frame_index, "_row_index": row_index}
        timestamp = None
        for column_index, field in enumerate(fields):
            if not isinstance(field, dict):
                continue
            field_name = str(field.get("name") or f"field_{column_index}")
            column = values[column_index] if column_index < len(values) else []
            value = column[row_index] if isinstance(column, list) and row_index < len(column) else None
            row[field_name] = value
            if time_index is not None and column_index == time_index:
                timestamp = value
        row["_timestamp"] = timestamp
        rows.append(row)

    if not fields and values:
        for row_index in range(row_count):
            row = {"_frame_index": frame_index, "_row_index": row_index}
            for column_index, column in enumerate(values):
                row[f"field_{column_index}"] = (
                    column[row_index] if isinstance(column, list) and row_index < len(column) else None
                )
            row["_timestamp"] = None
            rows.append(row)
    return rows


def decode_grafana_payload(payload: Any) -> Dict[str, Any]:
    decoded = {"frames": [], "series": [], "errors": [], "result_meta": {}}
    if not isinstance(payload, dict):
        return decoded
    results = payload.get("results", {})
    if not isinstance(results, dict):
        return decoded

    for ref_id, result in results.items():
        if not isinstance(result, dict):
            continue
        decoded["result_meta"][str(ref_id)] = {
            "refId": str(ref_id),
            "request": result.get("request"),
            "error": result.get("error"),
            "errorSource": result.get("errorSource"),
            "status": result.get("status"),
            "meta": result.get("meta"),
        }
        if result.get("error"):
            decoded["errors"].append({
                "refId": str(ref_id),
                "error": result.get("error"),
                "errorSource": result.get("errorSource"),
            })
        frames = result.get("frames", [])
        if not isinstance(frames, list):
            continue
        for frame_index, frame in enumerate(frames):
            if not isinstance(frame, dict):
                continue
            rows = decode_frame(frame, frame_index)
            frame_record = {
                "refId": str(ref_id),
                "frame_index": frame_index,
                "name": (frame.get("schema") or {}).get("name") if isinstance(frame.get("schema"), dict) else frame.get("name"),
                "schema": frame.get("schema"),
                "fields": (frame.get("schema") or {}).get("fields", []) if isinstance(frame.get("schema"), dict) else [],
                "data": frame.get("data"),
                "rows": rows,
                "row_count": len(rows),
            }
            decoded["frames"].append(frame_record)
            decoded["series"].append(frame_record)
    return decoded


# =============================================================================
# SERIES ANALYSIS (بدون all_numeric_points برای جلوگیری از حجم)
# =============================================================================

def get_value_fields(frame: Dict[str, Any]) -> List[str]:
    fields = frame.get("fields", [])
    result = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name", ""))
        field_type = str(field.get("type", "")).lower()
        if field_type == "time" or name.lower() in {"time", "timestamp", "ts"}:
            continue
        result.append(name)
    return result


def analyze_series(frame: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = frame.get("rows", [])
    analyses: List[Dict[str, Any]] = []

    for field_name in get_value_fields(frame):
        points = []
        for row in rows:
            value = row.get(field_name)
            number = numeric_value(value)
            if number is None:
                continue
            points.append({"timestamp": row.get("_timestamp"), "value": number})

        if not points:
            continue

        values = [p["value"] for p in points]
        min_point = min(points, key=lambda p: p["value"])
        max_point = max(points, key=lambda p: p["value"])

        timed = [
            (numeric_value(p.get("timestamp")), p)
            for p in points
            if numeric_value(p.get("timestamp")) is not None
        ]
        if timed:
            first_point = min(timed, key=lambda x: x[0])[1]
            last_point = max(timed, key=lambda x: x[0])[1]
        else:
            first_point = points[0]
            last_point = points[-1]

        stddev = None
        if len(values) >= 2:
            try:
                stddev = statistics.stdev(values)
            except Exception:
                stddev = None

        # فقط آخرین نقاط را نگه می‌داریم (نه کل سری)
        analyses.append({
            "field": field_name,
            "point_count": len(points),
            "current": last_point["value"],
            "current_timestamp": last_point.get("timestamp"),
            "minimum": min(values),
            "minimum_timestamp": min_point.get("timestamp"),
            "maximum": max(values),
            "maximum_timestamp": max_point.get("timestamp"),
            "average": statistics.fmean(values),
            "median": statistics.median(values),
            "standard_deviation": stddev,
            "range": max(values) - min(values),
            "first_timestamp": first_point.get("timestamp"),
            "last_timestamp": last_point.get("timestamp"),
            "first_value": first_point["value"],
            "last_value": last_point["value"],
            "latest_points": points[-LATEST_POINTS_TO_SHOW:],
            # all_numeric_points حذف شد تا حجم کنترل شود
        })
    return analyses


def make_sparkline(values: List[Any], width: int = SPARKLINE_POINTS) -> str:
    numeric_values = [numeric_value(v) for v in values]
    numeric_values = [v for v in numeric_values if v is not None]
    if not numeric_values:
        return "-"
    if len(numeric_values) > width:
        step = len(numeric_values) / width
        numeric_values = [numeric_values[min(int(i * step), len(numeric_values) - 1)] for i in range(width)]
    chars = "▁▂▃▄▅▆▇█"
    minimum = min(numeric_values)
    maximum = max(numeric_values)
    if minimum == maximum:
        return chars[3] * len(numeric_values)
    result = []
    for value in numeric_values:
        ratio = (value - minimum) / (maximum - minimum)
        result.append(chars[int(ratio * (len(chars) - 1))])
    return "".join(result)


# =============================================================================
# OUTPUT NORMALIZATION
# =============================================================================

def build_target_output(
    panel: Dict[str, Any],
    target: Dict[str, Any],
    result: Dict[str, Any],
    target_index: int,
) -> Dict[str, Any]:
    ref_id = target_ref_id(target, target_index)
    item_ids = extract_item_ids(target)
    decoded = result.get("decoded") or {"frames": [], "errors": [], "result_meta": {}}
    frames = decoded.get("frames", [])

    frame_outputs: List[Dict[str, Any]] = []
    total_rows = 0
    numeric_series = 0

    for frame in frames:
        analyses = analyze_series(frame)
        numeric_series += len(analyses)
        total_rows += frame.get("row_count", 0)
        # فقط summary frame نگه داشته می‌شود (بدون rows کامل در خروجی اصلی)
        frame_outputs.append({
            "frame_index": frame.get("frame_index"),
            "refId": frame.get("refId"),
            "name": frame.get("name"),
            "fields": frame.get("fields", []),
            "row_count": frame.get("row_count", 0),
            "analysis": analyses,
        })

    decoded_errors = decoded.get("errors", [])
    result_error = result.get("error")
    if result_error is None and decoded_errors:
        result_error = decoded_errors[0].get("error") if isinstance(decoded_errors[0], dict) else str(decoded_errors[0])

    response = result.get("response")
    response_summary = None
    if isinstance(response, dict):
        response_summary = {
            "ok": response.get("ok"),
            "status": response.get("status"),
            "statusText": response.get("statusText"),
            "contentType": response.get("contentType"),
            "textLength": response.get("textLength"),
        }

    return {
        "target_index": target_index + 1,
        "ref_id": ref_id,
        "item_ids": item_ids,
        "hidden": bool(target.get("hidden", False)),
        "query": deepcopy(target),
        "success": bool(result.get("success")) and not bool(result_error),
        "error": result_error,
        "attempt": result.get("attempt", 0),
        "response_summary": response_summary,
        "result_meta": deepcopy(decoded.get("result_meta", {})),
        "frames": frame_outputs,
        "statistics": {
            "frames": len(frame_outputs),
            "rows": total_rows,
            "numeric_series": numeric_series,
            "response_errors": decoded.get("errors", []),
        },
    }


def execute_panel(
    driver: webdriver.Chrome,
    panel: Dict[str, Any],
    variable_map: Dict[str, Dict[str, Any]],
    query_from: Any,
    query_to: Any,
) -> Tuple[Dict[str, Any], int, int, int]:
    targets = panel.get("targets", [])
    if not isinstance(targets, list):
        targets = []

    normalized: List[Dict[str, Any]] = []
    original_indexes: List[int] = []
    for index, target in enumerate(targets):
        target_copy = normalize_target(panel, target, variable_map)
        if target_copy is None:
            continue
        normalized.append(target_copy)
        original_indexes.append(index)

    panel_output = {
        "panel_id": panel.get("id"),
        "title": panel.get("title"),
        "type": panel.get("type"),
        "description": panel.get("description"),
        "datasource": extract_datasource(panel),
        "transformations": deepcopy(panel.get("transformations_v2", panel.get("transformations", []))),
        "queryOptions": deepcopy(panel.get("queryOptions_v2", panel.get("queryOptions", {}))),
        "chart_data_stage": "datasource_query_response_before_panel_transformations",
        "source_schema": panel.get("source_schema", "legacy"),
        "targets": [],
        "status": "NO_TARGETS" if not normalized else "PENDING",
        "panel_definition": {
            "fieldConfig": deepcopy(panel.get("fieldConfig")),
            "options": deepcopy(panel.get("options")),
            "transparent": panel.get("transparent"),
            "gridPos": deepcopy(panel.get("gridPos")),
        },
    }

    if not normalized:
        return panel_output, 0, 0, 0

    batch = execute_query_request(driver, normalized, query_from, query_to)
    results_map: Dict[str, Dict[str, Any]] = {}

    if batch.get("success") and isinstance(batch.get("payload"), dict):
        payload = batch["payload"]
        results = payload.get("results", {}) if isinstance(payload, dict) else {}
        if isinstance(results, dict):
            for ref_id, result_entry in results.items():
                if isinstance(result_entry, dict):
                    result_decoded = decode_grafana_payload({"results": {ref_id: result_entry}})
                    result_error = result_entry.get("error")
                    results_map[str(ref_id)] = {
                        "success": not bool(result_error),
                        "attempt": batch.get("attempt", 0),
                        "decoded": result_decoded,
                        "request": batch.get("request"),
                        "response": batch.get("response"),
                        "error": result_error,
                    }

    for pos, target in enumerate(normalized):
        ref_id = target_ref_id(target, pos)
        result = results_map.get(ref_id)
        if result is None:
            single = execute_query_request(driver, [target], query_from, query_to)
            if single.get("success"):
                result = {
                    "success": True,
                    "attempt": single.get("attempt", 0),
                    "decoded": decode_grafana_payload(single.get("payload")),
                    "request": single.get("request"),
                    "response": single.get("response"),
                }
            else:
                result = {
                    "success": False,
                    "attempt": single.get("attempt", 0),
                    "error": single.get("error"),
                    "decoded": {"frames": [], "errors": [], "result_meta": {}},
                    "request": single.get("request"),
                    "response": single.get("response"),
                }

        # برای CSV و table هنوز rows کامل را از decoded می‌گیریم
        target_output = build_target_output(
            panel, target, result,
            original_indexes[pos] if pos < len(original_indexes) else pos,
        )
        panel_output["targets"].append(target_output)

        # ذخیره frame کامل فقط در پوشه tables/csv
        for frame in (result.get("decoded") or {}).get("frames", []):
            save_frame_artifacts(
                panel.get("id") or 0,
                panel,
                int(target_output.get("target_index", 1)),
                frame,
            )

    successes = [t for t in panel_output["targets"] if t.get("success")]
    panel_output["status"] = "DATA_RECEIVED" if successes else "FAILED"

    query_count = len(normalized)
    frame_count = sum(t["statistics"]["frames"] for t in panel_output["targets"])
    row_count = sum(t["statistics"]["rows"] for t in panel_output["targets"])
    return panel_output, query_count, frame_count, row_count


# =============================================================================
# FILE EXPORTS + PANEL-VIEW HTML
# =============================================================================

def save_frame_artifacts(panel_number: int, panel: Dict[str, Any], target_number: int, frame: Dict[str, Any]) -> None:
    title = safe_filename(panel.get("title") or f"panel_{panel_number}")
    frame_index = frame.get("frame_index", 0)

    json_name = f"panel_{panel_number:03d}_target_{target_number:03d}_frame_{frame_index:03d}.json"
    # فقط summary سبک ذخیره می‌کنیم
    light_frame = {
        "frame_index": frame.get("frame_index"),
        "refId": frame.get("refId"),
        "name": frame.get("name"),
        "fields": frame.get("fields", []),
        "row_count": frame.get("row_count", 0),
        "analysis": analyze_series(frame),
    }
    save_json(TABLE_DIR / json_name, light_frame)

    fields = []
    for field in frame.get("fields", []):
        if isinstance(field, dict):
            fields.append(str(field.get("name", "")))
    for internal in ("_timestamp", "_frame_index", "_row_index"):
        if internal not in fields:
            fields.append(internal)
    if not fields:
        return

    csv_name = f"{panel_number:03d}_{title}_target_{target_number:03d}_frame_{frame_index:03d}.csv"
    csv_path = CSV_DIR / csv_name
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in frame.get("rows", []):
            # زمان را به ایران تبدیل می‌کنیم
            out_row = {field: row.get(field) for field in fields}
            if "_timestamp" in out_row and out_row["_timestamp"] is not None:
                out_row["_timestamp_iran"] = epoch_to_iran(out_row["_timestamp"])
            writer.writerow(out_row)


def build_panel_report(panel_result: Dict[str, Any]) -> str:
    lines = [
        "=" * 110,
        f"PANEL #{panel_result.get('panel_id')} | {panel_result.get('title')}",
        "=" * 110,
        f"Type           : {panel_result.get('type')}",
        f"Datasource     : {safe_json_string(panel_result.get('datasource'))}",
        f"Status         : {panel_result.get('status')}",
        f"Source Schema  : {panel_result.get('source_schema')}",
        "",
    ]
    for target in panel_result.get("targets", []):
        lines += [
            "-" * 110,
            f"TARGET RefId   : {target.get('ref_id')}",
            f"Item ID        : {', '.join(target.get('item_ids', [])) or '-'}",
            f"Success        : {target.get('success')}",
            f"Frames         : {target.get('statistics', {}).get('frames', 0)}",
            f"Rows           : {target.get('statistics', {}).get('rows', 0)}",
            "",
        ]
        if target.get("error"):
            lines.append(f"ERROR          : {target.get('error')}")
        for frame in target.get("frames", []):
            lines += [f"FRAME #{frame.get('frame_index')} | Rows={frame.get('row_count', 0)}"]
            for analysis in frame.get("analysis", []):
                lines += [
                    f"SERIES         : {analysis.get('field')}",
                    f"Points         : {analysis.get('point_count')}",
                    f"Current        : {format_number(analysis.get('current'))}",
                    f"Average        : {format_number(analysis.get('average'))}",
                    f"Median         : {format_number(analysis.get('median'))}",
                    f"Std Deviation  : {format_number(analysis.get('standard_deviation'))}",
                    f"Minimum        : {format_number(analysis.get('minimum'))}",
                    f"Maximum        : {format_number(analysis.get('maximum'))}",
                    f"First Time     : {epoch_to_iran(analysis.get('first_timestamp'))}",
                    f"Last Time      : {epoch_to_iran(analysis.get('last_timestamp'))}",
                    f"Min Time       : {epoch_to_iran(analysis.get('minimum_timestamp'))}",
                    f"Max Time       : {epoch_to_iran(analysis.get('maximum_timestamp'))}",
                    "TREND",
                    make_sparkline([p.get("value") for p in analysis.get("latest_points", [])]),
                    "LATEST VALUES (Iran time)",
                ]
                for point in reversed(analysis.get("latest_points", [])):
                    lines.append(
                        f"  {epoch_to_iran(point.get('timestamp')):19s}    {format_number(point.get('value'))}"
                    )
                lines.append("")
    return "\n".join(lines)


def build_panel_html(panel_result: Dict[str, Any]) -> str:
    """گزارش HTML تمیز و خوانا برای هر panel."""
    title = panel_result.get("title") or f"Panel {panel_result.get('panel_id')}"
    status = panel_result.get("status", "-")
    status_color = "#16a34a" if status == "DATA_RECEIVED" else "#dc2626"

    html = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  body {{ font-family: Tahoma, system-ui, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }}
  .card {{ background: #1e293b; border-radius: 12px; padding: 20px; margin-bottom: 20px; box-shadow: 0 4px 12px rgba(0,0,0,0.3); }}
  h1 {{ margin: 0 0 8px 0; font-size: 1.5rem; }}
  .meta {{ color: #94a3b8; font-size: 0.9rem; margin-bottom: 16px; }}
  .status {{ display: inline-block; padding: 4px 12px; border-radius: 999px; background: {status_color}; color: white; font-weight: bold; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; }}
  th, td {{ padding: 8px 12px; text-align: right; border-bottom: 1px solid #334155; }}
  th {{ background: #334155; color: #f1f5f9; }}
  .spark {{ font-family: monospace; letter-spacing: 1px; color: #38bdf8; }}
  .num {{ font-variant-numeric: tabular-nums; }}
  .series-title {{ color: #38bdf8; font-weight: bold; margin-top: 18px; }}
  a {{ color: #38bdf8; }}
</style>
</head>
<body>
<div class="card">
  <h1>{title}</h1>
  <div class="meta">
    Panel ID: {panel_result.get('panel_id')} |
    Type: {panel_result.get('type')} |
    Schema: {panel_result.get('source_schema')} |
    <span class="status">{status}</span>
  </div>
  <div class="meta">Datasource: {safe_json_string(panel_result.get('datasource'))}</div>
</div>
"""

    for target in panel_result.get("targets", []):
        html += f"""
<div class="card">
  <h2>Target {target.get('ref_id')} {'(hidden)' if target.get('hidden') else ''}</h2>
  <div class="meta">
    Success: {target.get('success')} |
    Frames: {target.get('statistics', {}).get('frames', 0)} |
    Rows: {target.get('statistics', {}).get('rows', 0)} |
    ItemIDs: {', '.join(target.get('item_ids', [])) or '-'}
  </div>
"""
        if target.get("error"):
            html += f'<p style="color:#f87171">ERROR: {target.get("error")}</p>'

        for frame in target.get("frames", []):
            for analysis in frame.get("analysis", []):
                latest = analysis.get("latest_points", [])
                spark_values = [p.get("value") for p in latest]
                html += f"""
  <div class="series-title">Series: {analysis.get('field')}</div>
  <table>
    <tr><th>متریک</th><th>مقدار</th><th>زمان (ایران)</th></tr>
    <tr><td>Current</td><td class="num">{format_number(analysis.get('current'))}</td><td>{epoch_to_iran(analysis.get('current_timestamp'))}</td></tr>
    <tr><td>Average</td><td class="num">{format_number(analysis.get('average'))}</td><td>-</td></tr>
    <tr><td>Median</td><td class="num">{format_number(analysis.get('median'))}</td><td>-</td></tr>
    <tr><td>Min</td><td class="num">{format_number(analysis.get('minimum'))}</td><td>{epoch_to_iran(analysis.get('minimum_timestamp'))}</td></tr>
    <tr><td>Max</td><td class="num">{format_number(analysis.get('maximum'))}</td><td>{epoch_to_iran(analysis.get('maximum_timestamp'))}</td></tr>
    <tr><td>Std Dev</td><td class="num">{format_number(analysis.get('standard_deviation'))}</td><td>-</td></tr>
    <tr><td>Points</td><td class="num">{analysis.get('point_count')}</td><td>-</td></tr>
    <tr><td>First</td><td class="num">{format_number(analysis.get('first_value'))}</td><td>{epoch_to_iran(analysis.get('first_timestamp'))}</td></tr>
    <tr><td>Last</td><td class="num">{format_number(analysis.get('last_value'))}</td><td>{epoch_to_iran(analysis.get('last_timestamp'))}</td></tr>
  </table>
  <p class="spark">Trend (latest): {make_sparkline(spark_values)}</p>
  <table>
    <tr><th>زمان ایران</th><th>مقدار</th></tr>
"""
                for point in reversed(latest):
                    html += f"<tr><td>{epoch_to_iran(point.get('timestamp'))}</td><td class='num'>{format_number(point.get('value'))}</td></tr>"
                html += "</table>"
        html += "</div>"

    html += """
<div class="card">
  <a href="index.html">← بازگشت به فهرست پنل‌ها</a>
</div>
</body></html>
"""
    return html


def build_index_html(panel_results: List[Dict[str, Any]], dashboard_title: str) -> str:
    rows = []
    for p in panel_results:
        status = p.get("status", "-")
        color = "#16a34a" if status == "DATA_RECEIVED" else "#dc2626"
        fname = f"{safe_filename(p.get('title') or p.get('panel_id'))}.html"
        rows.append(
            f"<tr>"
            f"<td>{p.get('panel_id')}</td>"
            f"<td><a href='{fname}'>{p.get('title')}</a></td>"
            f"<td>{p.get('type')}</td>"
            f"<td><span style='color:{color};font-weight:bold'>{status}</span></td>"
            f"<td>{len(p.get('targets', []))}</td>"
            f"</tr>"
        )
    return f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<title>{dashboard_title} - Panel View</title>
<style>
  body {{ font-family: Tahoma, system-ui, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }}
  h1 {{ margin-top: 0; }}
  table {{ width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 12px; overflow: hidden; }}
  th, td {{ padding: 12px 16px; text-align: right; border-bottom: 1px solid #334155; }}
  th {{ background: #334155; }}
  a {{ color: #38bdf8; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
</style>
</head>
<body>
<h1>{dashboard_title}</h1>
<p>Generated: {now_iran_string()} (Iran)</p>
<table>
  <tr><th>ID</th><th>عنوان</th><th>نوع</th><th>وضعیت</th><th>Targets</th></tr>
  {''.join(rows)}
</table>
</body></html>
"""


def build_lightweight_index(panel_results: List[Dict[str, Any]], dashboard_title: str, dashboard_slug: str, current_url: str, variables: List, statistics: Dict) -> Dict[str, Any]:
    ctx = extract_url_context(current_url)
    panel_index = []
    for panel in panel_results:
        target_index = []
        for target in panel.get("targets", []):
            target_index.append({
                "target_index": target.get("target_index"),
                "ref_id": target.get("ref_id"),
                "item_ids": target.get("item_ids", []),
                "success": target.get("success"),
                "frames": target.get("statistics", {}).get("frames", 0),
                "rows": target.get("statistics", {}).get("rows", 0),
                "numeric_series": target.get("statistics", {}).get("numeric_series", 0),
                "error": target.get("error"),
            })
        panel_index.append({
            "panel_id": panel.get("panel_id"),
            "title": panel.get("title"),
            "type": panel.get("type"),
            "status": panel.get("status"),
            "datasource": panel.get("datasource"),
            "target_count": len(panel.get("targets", [])),
            "targets": target_index,
        })
    return {
        "generated": now_iran_string(),
        "dashboard": {"slug": dashboard_slug, "title": dashboard_title, "url": current_url},
        "query_range": {"from": ctx.get("from") or "now-6h", "to": ctx.get("to") or "now"},
        "timezone": "Asia/Tehran",
        "variables": variables,
        "statistics": statistics,
        "panels": panel_index,
    }


class ReportWriter:
    def __init__(self, path: Path):
        self.path = path
        self.file = open(path, "w", encoding="utf-8")

    def write(self, text: Any = "") -> None:
        self.file.write(str(text) + "\n")

    def close(self) -> None:
        try:
            self.file.close()
        except Exception:
            pass

    def section(self, title: str) -> None:
        self.write()
        self.write("=" * 110)
        self.write(title)
        self.write("=" * 110)


# =============================================================================
# DRIVER / LOGIN
# =============================================================================

def build_driver() -> webdriver.Chrome:
    if not CHROME_PATH.exists():
        raise FileNotFoundError(f"Chrome executable not found:\n{CHROME_PATH}")
    if not CHROMEDRIVER_PATH.exists():
        raise FileNotFoundError(f"ChromeDriver not found:\n{CHROMEDRIVER_PATH}")

    options = Options()
    options.binary_location = str(CHROME_PATH)
    options.add_argument("--start-maximized")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-background-networking")
    options.add_argument("--disable-background-timer-throttling")
    options.add_argument("--disable-renderer-backgrounding")
    options.add_argument("--disable-features=CalculateNativeWinOcclusion")

    service = Service(executable_path=str(CHROMEDRIVER_PATH))
    driver = webdriver.Chrome(service=service, options=options)
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
    driver.set_script_timeout(SCRIPT_TIMEOUT)
    return driver


def wait_for_login(driver: webdriver.Chrome, timeout: int = LOGIN_WAIT_SECONDS) -> None:
    print()
    print("Grafana را در Chrome باز کنید و در صورت نیاز Login کنید.")
    print(f"Waiting up to {timeout} seconds...")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            response = grafana_api(driver, "/api/user")
            if response.get("ok"):
                payload = response.get("json")
                if isinstance(payload, dict) and payload.get("login"):
                    print(f"Authenticated user: {payload.get('login')}")
                    return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("Authentication was not confirmed within the login timeout.")


# =============================================================================
# MAIN
# =============================================================================

def main() -> None:
    print()
    print("=" * 110)
    print("RUBIKA MAIN | GRAFANA LIVE DATA EXTRACTOR | VERSION 5.0")
    print("GRAFANA 13 | LIGHT OUTPUT | PANEL-VIEW HTML | IRAN TIMEZONE")
    print("=" * 110)

    driver = build_driver()
    report = ReportWriter(REPORT_FILE)

    try:
        print("\n[1/8] Opening Grafana...")
        driver.get(GRAFANA_URL)
        time.sleep(GRAFANA_WAIT_SECONDS)

        print("\n[2/8] Authentication...")
        wait_for_login(driver)

        current_url = driver.current_url
        dashboard_slug = extract_dashboard_slug(current_url) or extract_dashboard_slug(GRAFANA_URL)
        if not dashboard_slug:
            raise RuntimeError("Could not determine dashboard slug from URL.")
        org_id = extract_org_id(current_url or GRAFANA_URL)

        print(f"Dashboard slug : {dashboard_slug}")
        print(f"Organization   : {org_id}")

        print("\n[3/8] Reading Grafana dashboard definition...")

        legacy_dashboard = None
        legacy_error = None
        try:
            legacy_response = grafana_api(driver, f"/api/dashboards/uid/{dashboard_slug}?orgId={org_id}")
            legacy_dashboard = legacy_dashboard_object(require_json_response(legacy_response, "Legacy dashboard API"))
        except Exception as exc:
            legacy_error = str(exc)

        v2_dashboard = None
        v2_error = None
        v2_path = f"/apis/dashboard.grafana.app/v2/namespaces/default/dashboards/{dashboard_slug}"
        try:
            v2_response = grafana_api(driver, v2_path)
            payload = require_json_response(v2_response, "Grafana v2 dashboard API")
            if isinstance(payload, dict) and str(payload.get("apiVersion", "")).endswith("/v2"):
                v2_dashboard = payload
        except Exception as exc:
            v2_error = str(exc)

        local_export = load_local_export_reference()
        if v2_dashboard is None and local_export is not None:
            v2_dashboard = local_export
            print("Using local Grafana v2 export as dashboard-definition reference.")

        if v2_dashboard is not None:
            v2_spec = v2_dashboard.get("spec", {})
            dashboard_title = v2_spec.get("title") or dashboard_slug
            variables = v2_variables(v2_spec)
            panels = v2_get_panels(v2_dashboard)
            source_schema = "grafana_v2"
        elif legacy_dashboard is not None:
            dashboard_title = legacy_dashboard.get("title") or dashboard_slug
            variables = legacy_variables(legacy_dashboard)
            panels = get_legacy_panels(legacy_dashboard)
            source_schema = "legacy"
        else:
            raise RuntimeError(
                "Could not read either the legacy or Grafana v2 dashboard definition.\n"
                f"Legacy error: {legacy_error}\nV2 error: {v2_error}"
            )

        if legacy_dashboard is not None:
            save_json(RAW_DIR / "dashboard_legacy.json", legacy_dashboard)
        if v2_dashboard is not None:
            save_json(RAW_DIR / "dashboard_v2.json", v2_dashboard)

        variable_map = build_variable_map(variables, extract_url_context(current_url).get("variables_from_url"))

        print(f"Dashboard      : {dashboard_title}")
        print(f"Panels         : {len(panels)}")
        print(f"Variables      : {len(variables)}")
        print(f"Schema         : {source_schema}")

        print("\nPanels discovered:")
        for p in panels:
            print(f"  #{p.get('id'):>3} | {p.get('type', '-'):>10} | {p.get('title', '-'):<40} | targets={len(p.get('targets', []))}")

        print("\n[4/8] Reading datasource metadata...")
        datasources = []
        try:
            ds_response = grafana_api(driver, "/api/datasources")
            ds_payload = require_json_response(ds_response, "GET /api/datasources")
            if isinstance(ds_payload, list):
                datasources = ds_payload
                save_json(RAW_DIR / "datasources.json", datasources)
        except Exception as exc:
            logger.warning("Datasource list could not be read: %s", exc)

        url_context = extract_url_context(current_url)
        query_from = url_context.get("from") or "now-6h"
        query_to = url_context.get("to") or "now"

        print("\n[5/8] Extracting panel/query data...")

        panel_results: List[Dict[str, Any]] = []
        all_errors: List[Dict[str, Any]] = []

        query_counter = successful_query_counter = failed_query_counter = 0
        frame_counter = row_counter = numeric_series_counter = 0

        for panel_number, panel in enumerate(panels, start=1):
            title = panel.get("title") or f"Panel {panel.get('id', panel_number)}"
            print(f"\n[Panel {panel_number:02d}/{len(panels):02d}] {title}")

            panel_result, q_count, frames, rows = execute_panel(
                driver, panel, variable_map, query_from, query_to
            )

            query_counter += q_count
            frame_counter += frames
            row_counter += rows
            numeric_series_counter += sum(
                t.get("statistics", {}).get("numeric_series", 0) for t in panel_result.get("targets", [])
            )

            successful_here = sum(1 for t in panel_result.get("targets", []) if t.get("success"))
            failed_here = len(panel_result.get("targets", [])) - successful_here
            successful_query_counter += successful_here
            failed_query_counter += failed_here

            for target in panel_result.get("targets", []):
                if target.get("error"):
                    all_errors.append({
                        "panel_id": panel_result.get("panel_id"),
                        "panel_title": panel_result.get("title"),
                        "refId": target.get("ref_id"),
                        "error": target.get("error"),
                    })

            # گزارش متنی
            save_text(PANELS_DIR / f"{panel_number:03d}_{safe_filename(title)}.txt", build_panel_report(panel_result))

            # گزارش HTML تمیز
            html_name = f"{safe_filename(title)}.html"
            save_text(PANEL_VIEW_DIR / html_name, build_panel_html(panel_result))

            panel_results.append(panel_result)

            print(
                f"    Status={panel_result.get('status')} | "
                f"queries={q_count} | frames={frames} | rows={rows} | "
                f"ok={successful_here} | failed={failed_here}"
            )

        statistics_out = {
            "panels": len(panels),
            "queries": query_counter,
            "successful_queries": successful_query_counter,
            "failed_queries": failed_query_counter,
            "frames": frame_counter,
            "rows": row_counter,
            "numeric_series": numeric_series_counter,
        }

        print("\n[6/8] Writing lightweight index + panel-view index...")

        # فقط index سبک
        save_json(DATA_FILE, build_lightweight_index(
            panel_results, dashboard_title, dashboard_slug, current_url, variables, statistics_out
        ))
        save_json(ERROR_FILE, all_errors)

        # index.html برای panel-view
        save_text(INDEX_HTML, build_index_html(panel_results, dashboard_title))

        metadata = {
            "generated": now_iran_string(),
            "dashboard_title": dashboard_title,
            "dashboard_slug": dashboard_slug,
            "dashboard_schema": source_schema,
            "dashboard_v2_api": v2_path if v2_dashboard is not None else None,
            "configured_url": GRAFANA_URL,
            "current_url": current_url,
            "org_id": org_id,
            "query_from": query_from,
            "query_to": query_to,
            "timezone": "Asia/Tehran",
            "python_version": sys.version,
            "max_data_points_default": MAX_DATA_POINTS,
            "interval_ms_default": INTERVAL_MS,
            "query_retries": QUERY_RETRIES,
            "statistics": statistics_out,
            "datasource_count": len(datasources),
            "legacy_dashboard_available": legacy_dashboard is not None,
            "v2_dashboard_available": v2_dashboard is not None,
            "panel_view_dir": str(PANEL_VIEW_DIR),
        }
        save_json(METADATA_FILE, metadata)

        print("\n[7/8] Writing text report...")

        report.write("=" * 110)
        report.write("RUBIKA MAIN | GRAFANA LIVE DATA REPORT | VERSION 5.0")
        report.write("=" * 110)
        report.write(f"Generated        : {now_iran_string()} Iran")
        report.write(f"Dashboard        : {dashboard_title}")
        report.write(f"Schema           : {source_schema}")
        report.write(f"Query Range      : {query_from} -> {query_to}")
        report.write(f"Panels           : {len(panels)}")
        report.write(f"Queries          : {query_counter}")
        report.write(f"Successful       : {successful_query_counter}")
        report.write(f"Failed           : {failed_query_counter}")
        report.write(f"Frames           : {frame_counter}")
        report.write(f"Rows             : {row_counter}")
        report.write(f"Numeric Series   : {numeric_series_counter}")
        report.write(f"Panel View       : {PANEL_VIEW_DIR}")
        report.write(f"Data Index       : {DATA_FILE}")

        report.section("PANEL SUMMARY")
        for panel in panel_results:
            report.write(
                f"Panel {panel.get('panel_id')} | {panel.get('type')} | {panel.get('title')} | "
                f"Status={panel.get('status')}"
            )
            for target in panel.get("targets", []):
                report.write(
                    f"  Ref={target.get('ref_id')} | Success={target.get('success')} | "
                    f"Frames={target.get('statistics', {}).get('frames', 0)} | "
                    f"Rows={target.get('statistics', {}).get('rows', 0)}"
                )

        report.section("VARIABLES")
        for variable in variables:
            report.write(
                f"{variable.get('name')} | current={safe_json_string(variable.get('current'))}"
            )

        print("\n[8/8] Completed.")

        data_size_mb = DATA_FILE.stat().st_size / (1024 * 1024)

        print("=" * 110)
        print("RUBIKA MAIN EXTRACTION COMPLETE (v5.0)")
        print("=" * 110)
        print(f"Dashboard panels : {len(panels)}")
        print(f"Queries          : {query_counter}")
        print(f"Successful       : {successful_query_counter}")
        print(f"Failed           : {failed_query_counter}")
        print(f"Frames           : {frame_counter}")
        print(f"Rows             : {row_counter}")
        print(f"Numeric series   : {numeric_series_counter}")
        print(f"Index JSON size  : {data_size_mb:.2f} MB")
        print()
        print(f"Data Index       : {DATA_FILE}")
        print(f"Panel View HTML  : {PANEL_VIEW_DIR}")
        print(f"Index HTML       : {INDEX_HTML}")
        print(f"Metadata         : {METADATA_FILE}")
        print(f"Errors           : {ERROR_FILE}")
        print(f"Report           : {REPORT_FILE}")
        print("=" * 110)

    except Exception as exc:
        logger.exception("Fatal error")
        print("\n" + "=" * 110)
        print("FATAL ERROR")
        print("=" * 110)
        print(f"{type(exc).__name__}: {exc}")
        try:
            driver.save_screenshot(str(OUTPUT_DIR / "error_screenshot.png"))
            print(f"Screenshot      : {OUTPUT_DIR / 'error_screenshot.png'}")
        except Exception:
            pass
        try:
            save_json(OUTPUT_DIR / "error_state.json", {
                "generated": now_iran_string(),
                "current_url": driver.current_url,
                "title": driver.title,
                "error_type": type(exc).__name__,
                "error": str(exc),
            })
        except Exception:
            pass
        raise

    finally:
        report.close()
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()