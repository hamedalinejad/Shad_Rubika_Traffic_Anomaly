"""HTTP API authentication and CSRF/Origin validation helpers."""
from __future__ import annotations
import hmac
import ipaddress
from urllib.parse import urlparse

def is_loopback_host(host: str) -> bool:
    value = str(host or "").strip().strip("[]").split("%", 1)[0].lower()
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False

def is_loopback_address(address: str) -> bool:
    try:
        return ipaddress.ip_address(str(address).split("%", 1)[0]).is_loopback
    except ValueError:
        return False

def origin_is_allowed(origin: str | None, request_host: str, allowed: set[str], *, allow_missing: bool) -> bool:
    if not origin:
        return bool(allow_missing)
    candidate = str(origin).strip().rstrip("/")
    if candidate in allowed:
        return True
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
        return False
    return parsed.netloc.casefold() == str(request_host or "").strip().casefold()

def authorize_api_request(handler, path: str, *, write: bool, host: str, api_token: str, allowed_origins: set[str]) -> bool:
    """Authorize Core API routes and protect browser write requests."""
    if not path.startswith("/api/"):
        return True
    auth_required = bool(api_token) or not is_loopback_host(host)
    if path.startswith("/api/core/") and auth_required:
        header = str(handler.headers.get("Authorization") or "")
        supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not api_token or not hmac.compare_digest(supplied, api_token):
            handler.send_json(401, {"ok": False, "error": "Dashboard API token required or invalid."})
            return False
    if write:
        content_type = str(handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json" and path != "/api/core/notify-log":
            handler.send_json(415, {"ok": False, "error": "POST API requests must use application/json."})
            return False
        origin = handler.headers.get("Origin")
        client_ip = handler.client_address[0] if handler.client_address else ""
        allow_missing = is_loopback_host(host) and is_loopback_address(client_ip)
        if not origin_is_allowed(origin, handler.headers.get("Host", ""), allowed_origins, allow_missing=allow_missing):
            handler.send_json(403, {"ok": False, "error": "Request origin rejected by CSRF protection."})
            return False
    return True
