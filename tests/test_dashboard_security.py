from __future__ import annotations

import sys
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1] / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.security import authorize_api_request, validate_remote_security


class FakeHandler:
    def __init__(self, headers=None, client_ip="10.0.0.5"):
        self.headers = headers or {}
        self.client_address = (client_ip, 12345)
        self.responses = []

    def send_json(self, status, payload):
        self.responses.append((status, payload))


def test_remote_core_api_requires_bearer_token():
    handler = FakeHandler({"Origin": "https://noc.example.internal", "Content-Type": "application/json"})
    assert not authorize_api_request(
        handler, "/api/core/config", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses[0][0] == 401


def test_remote_write_requires_exact_allowlisted_origin_even_when_host_matches():
    handler = FakeHandler({
        "Authorization": "Bearer " + "t" * 40,
        "Origin": "http://noc.example.internal",
        "Host": "noc.example.internal",
        "Content-Type": "application/json",
    })
    assert not authorize_api_request(
        handler, "/api/core/config", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses[0][0] == 403


def test_remote_write_accepts_valid_bearer_and_explicit_https_origin():
    handler = FakeHandler({
        "Authorization": "Bearer " + "t" * 40,
        "Origin": "https://noc.example.internal",
        "Host": "noc.example.internal",
        "Content-Type": "application/json; charset=utf-8",
    })
    assert authorize_api_request(
        handler, "/api/core/config", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses == []


def test_remote_bind_requires_strong_token_and_explicit_https_origins():
    validate_remote_security("0.0.0.0", "x" * 32, {"https://noc.example.internal"})
    try:
        validate_remote_security("0.0.0.0", "short", {"https://noc.example.internal"})
    except ValueError as exc:
        assert "32 characters" in str(exc)
    else:
        raise AssertionError("Weak remote API token was accepted")

    try:
        validate_remote_security("0.0.0.0", "x" * 32, set())
    except ValueError as exc:
        assert "DASHBOARD_ALLOWED_ORIGINS" in str(exc)
    else:
        raise AssertionError("Missing remote Origin allowlist was accepted")


def test_post_notify_log_does_not_bypass_json_content_type_check():
    handler = FakeHandler({
        "Authorization": "Bearer " + "t" * 40,
        "Origin": "https://noc.example.internal",
        "Host": "noc.example.internal",
        "Content-Type": "text/plain",
    })
    assert not authorize_api_request(
        handler, "/api/core/notify-log", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses[0][0] == 415


def test_loopback_development_allows_missing_origin_only_from_loopback_client():
    local = FakeHandler({"Content-Type": "application/json"}, client_ip="127.0.0.1")
    assert authorize_api_request(
        local, "/api/core/config", write=True, host="127.0.0.1",
        api_token="", allowed_origins=set(),
    )

    remote_client = FakeHandler({"Content-Type": "application/json"}, client_ip="10.0.0.5")
    assert not authorize_api_request(
        remote_client, "/api/core/config", write=True, host="127.0.0.1",
        api_token="", allowed_origins=set(),
    )
    assert remote_client.responses[0][0] == 403



def test_loopback_reverse_proxy_with_token_also_requires_explicit_origin_allowlist():
    validate_remote_security("127.0.0.1", "z" * 32, {"https://noc.example.internal"})
    try:
        validate_remote_security("127.0.0.1", "z" * 32, set())
    except ValueError as exc:
        assert "DASHBOARD_ALLOWED_ORIGINS" in str(exc)
    else:
        raise AssertionError("Reverse-proxy token configuration bypassed Origin allowlist")

    handler = FakeHandler({
        "Authorization": "Bearer " + "z" * 32,
        "Origin": "http://noc.example.internal",
        "Host": "noc.example.internal",
        "Content-Type": "application/json",
    })
    assert not authorize_api_request(
        handler, "/api/core/config", write=True, host="127.0.0.1",
        api_token="z" * 32, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses[0][0] == 403



def test_remote_history_api_requires_bearer_token():
    handler = FakeHandler({
        "Origin": "https://noc.example.internal",
        "Content-Type": "application/json",
    })
    assert not authorize_api_request(
        handler, "/api/history/start", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses[0][0] == 401


def test_remote_history_api_accepts_bearer_and_exact_https_origin():
    handler = FakeHandler({
        "Authorization": "Bearer " + "t" * 40,
        "Origin": "https://noc.example.internal",
        "Host": "noc.example.internal",
        "Content-Type": "application/json",
    })
    assert authorize_api_request(
        handler, "/api/history/start", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses == []


def test_remote_baseline_builder_api_requires_bearer_token():
    handler = FakeHandler({
        "Origin": "https://noc.example.internal",
        "Content-Type": "application/json",
    })
    assert not authorize_api_request(
        handler, "/api/baselines/builder/start", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses[0][0] == 401


def test_remote_baseline_builder_api_accepts_bearer_and_exact_https_origin():
    handler = FakeHandler({
        "Authorization": "Bearer " + "t" * 40,
        "Origin": "https://noc.example.internal",
        "Host": "noc.example.internal",
        "Content-Type": "application/json",
    })
    assert authorize_api_request(
        handler, "/api/baselines/builder/start", write=True, host="0.0.0.0",
        api_token="t" * 40, allowed_origins={"https://noc.example.internal"},
    )
    assert handler.responses == []
