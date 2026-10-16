"""
Grafana HTTP client (Basic Auth) for /api/ds/query.
No browser. Designed for multi-series extension via config only.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional


class GrafanaClientError(Exception):
    pass


class GrafanaClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout_seconds: float = 30.0,
        verify_tls: bool = True,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout_seconds)
        self.verify_tls = bool(verify_tls)
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self._auth_header = f"Basic {token}"

    @classmethod
    def from_config(cls, grafana_cfg: dict[str, Any]) -> "GrafanaClient":
        user_env = grafana_cfg.get("username_env") or "GRAFANA_USER"
        pass_env = grafana_cfg.get("password_env") or "GRAFANA_PASSWORD"
        username = os.environ.get(user_env, "").strip()
        password = os.environ.get(pass_env, "").strip()
        if not username or not password:
            raise GrafanaClientError(
                f"Missing credentials. Set environment variables "
                f"{user_env} and {pass_env}."
            )
        base_url = (grafana_cfg.get("base_url") or "").strip()
        if not base_url:
            raise GrafanaClientError("grafana.base_url is empty in config/collector.json")
        return cls(
            base_url=base_url,
            username=username,
            password=password,
            timeout_seconds=float(grafana_cfg.get("timeout_seconds") or 30),
            verify_tls=bool(grafana_cfg.get("verify_tls", True)),
        )

    def _request_json(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
    ) -> Any:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        data = None
        headers = {
            "Authorization": self._auth_header,
            "Accept": "application/json",
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        # Optional insecure TLS (internal IP HTTP is typical here)
        ctx = None
        if url.startswith("https") and not self.verify_tls:
            import ssl
            ctx = ssl._create_unverified_context()

        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                if not raw:
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:500]
            raise GrafanaClientError(f"HTTP {e.code} on {method} {path}: {detail}") from e
        except urllib.error.URLError as e:
            raise GrafanaClientError(f"Network error on {method} {path}: {e}") from e
        except json.JSONDecodeError as e:
            raise GrafanaClientError(f"Invalid JSON from {path}: {e}") from e

    def ping(self) -> dict[str, Any]:
        """Lightweight auth check."""
        return self._request_json("GET", "/api/org")

    def query(self, body: dict[str, Any]) -> dict[str, Any]:
        result = self._request_json("POST", "/api/ds/query", body=body)
        if not isinstance(result, dict):
            raise GrafanaClientError("ds/query returned non-object JSON")
        return result

    @staticmethod
    def load_query_file(path: Path) -> dict[str, Any]:
        path = Path(path)
        if not path.is_absolute():
            # resolve relative to project root (parent of collector/)
            root = Path(__file__).resolve().parent.parent
            path = root / path
        if not path.exists():
            raise GrafanaClientError(f"Query file not found: {path}")
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise GrafanaClientError(f"Query file must be a JSON object: {path}")
        return data
