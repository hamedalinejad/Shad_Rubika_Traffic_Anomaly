"""Small, standalone Grafana HTTP client for historical read-only queries."""
from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT


class GrafanaRequestError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "generic", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


def _read_secret_file() -> tuple[str, str]:
    for path in (PROJECT_ROOT / "config" / "secrets.json", PROJECT_ROOT / "config" / "secrets.local.json"):
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                continue
            username = str(data.get("grafana_user") or data.get("username") or data.get("user") or "").strip()
            password = str(data.get("grafana_password") or data.get("password") or data.get("pass") or "").strip()
            if username and password:
                return username, password
        except (OSError, json.JSONDecodeError):
            # Continue to the next candidate; details are deliberately not logged.
            continue
    return "", ""


def resolve_credentials(config: dict[str, Any]) -> tuple[str, str]:
    username_env = str(config.get("username_env") or "GRAFANA_USER")
    password_env = str(config.get("password_env") or "GRAFANA_PASSWORD")
    env_user = os.environ.get(username_env, "").strip()
    env_password = os.environ.get(password_env, "").strip()
    file_user, file_password = _read_secret_file()
    username = env_user or file_user
    password = env_password or file_password
    if not username or not password:
        raise GrafanaRequestError(
            f"Grafana credentials are missing. Set {username_env}/{password_env} or add config/secrets.json.",
            kind="config",
        )
    return username, password


def _read_response_with_deadline(response: Any, max_bytes: int, deadline: float) -> bytes:
    """Read a response until the request's original absolute wall-clock deadline.

    urllib's timeout alone is an inactivity timeout: a server that keeps sending
    tiny chunks can otherwise hold a panel open indefinitely. Reusing the same
    absolute deadline ensures connection and response streaming share one cap.
    """
    chunks = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise socket.timeout("Grafana response exceeded the total request deadline")

        raw = getattr(getattr(response, "fp", None), "raw", None)
        sock = getattr(raw, "_sock", None)
        if sock is not None:
            sock.settimeout(remaining)

        read1 = getattr(response, "read1", None)
        if not callable(read1):
            raise GrafanaRequestError(
                "HTTP response does not support deadline-bounded streaming reads",
                kind="response",
            )
        remaining_bytes = max_bytes + 1 - len(chunks)
        if remaining_bytes <= 0:
            break
        chunk = read1(min(65536, remaining_bytes))
        if not chunk:
            break
        chunks.extend(chunk)
    return bytes(chunks)


class GrafanaClient:
    def __init__(self, config: dict[str, Any]):
        self.base_url = str(config.get("base_url", "")).rstrip("/")
        # The History Collector contract is one bounded request per panel
        # in each of exactly two passes. Enforce the ten-second wall-clock cap
        # here even if a deployment has an older/larger config value.
        self.timeout = min(10.0, max(0.1, float(config.get("timeout_seconds", 10))))
        self.verify_tls = bool(config.get("verify_tls", True))
        self.retries = 0
        self.backoff = 0.0
        self.max_response_bytes = int(config.get("max_response_bytes", 268435456))
        username, password = resolve_credentials(config)
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self._authorization = f"Basic {token}"

    def query(self, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/api/ds/query"
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=encoded,
            headers={
                "Authorization": self._authorization,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Connection": "close",
                "User-Agent": "standalone-history-collector/1.0",
            },
            method="POST",
        )
        context = None
        if url.lower().startswith("https://") and not self.verify_tls:
            context = ssl._create_unverified_context()

        last_error: GrafanaRequestError | None = None
        for attempt in range(self.retries + 1):
            request_deadline = time.monotonic() + self.timeout
            try:
                connect_remaining = request_deadline - time.monotonic()
                if connect_remaining <= 0:
                    raise socket.timeout(
                        f"Grafana connection exceeded the {self.timeout:g}s total request deadline"
                    )
                with urllib.request.urlopen(
                    request,
                    timeout=connect_remaining,
                    context=context,
                ) as response:
                    payload = _read_response_with_deadline(
                        response, self.max_response_bytes, request_deadline
                    )
                if len(payload) > self.max_response_bytes:
                    raise GrafanaRequestError(
                        f"Grafana response exceeded max_response_bytes ({self.max_response_bytes:,})",
                        kind="response_too_large",
                    )
                try:
                    parsed = json.loads(payload.decode("utf-8-sig"), parse_float=Decimal, parse_int=int)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise GrafanaRequestError(f"Grafana returned invalid JSON: {exc}", kind="json") from exc
                if not isinstance(parsed, dict):
                    raise GrafanaRequestError("Grafana response JSON must be an object", kind="json")
                if time.monotonic() > request_deadline:
                    raise GrafanaRequestError(
                        "Grafana response decoding exceeded the ten-second query deadline",
                        kind="timeout",
                    )
                return parsed
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                headers = exc.headers
                # Read no HTTPError body: a broken upstream can stall while
                # streaming diagnostics. Close the response immediately so
                # repeated failed panels do not leak sockets.
                try:
                    exc.close()
                except OSError:
                    pass
                detail = ""
                retryable = status in {408, 425, 429} or status >= 500
                kind = "auth" if status in (401, 403) else ("rate_limit" if status == 429 else ("server" if status >= 500 else "http"))
                error = GrafanaRequestError(f"Grafana HTTP {status} on /api/ds/query: {detail}", kind=kind, status=status)
                if not retryable or attempt >= self.retries:
                    raise error from exc
                last_error = error
                retry_after_seconds = 0.0
                try:
                    retry_after_seconds = max(0.0, min(120.0, float(headers.get("Retry-After", 0))))
                except (TypeError, ValueError, AttributeError):
                    retry_after_seconds = 0.0
                delay = max(self.backoff * (2 ** attempt), retry_after_seconds)
                if delay:
                    time.sleep(delay)
                continue
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
                error = GrafanaRequestError(f"Network/timeout error contacting Grafana: {exc}", kind="network")
                if attempt >= self.retries:
                    raise error from exc
                last_error = error
            except GrafanaRequestError as exc:
                if exc.kind in {"response_too_large", "json"} or attempt >= self.retries:
                    raise
                last_error = exc

            delay = self.backoff * (2 ** attempt)
            if delay:
                time.sleep(delay)

        raise last_error or GrafanaRequestError("Grafana request failed without a classified error")
