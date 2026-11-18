"""Unit tests for the controllable checkout-api service."""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from src.service import app as service


@pytest.fixture()
def server():
    state = service.ServiceState(
        error_rate=0.0, latency_ms=0.0, latency_jitter_ms=0.0
    )
    httpd = service.make_server("127.0.0.1", 0, state)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    service._sync_gauges(state)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield base, state
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post(url: str, payload: dict, headers: dict | None = None) -> tuple[int, bytes]:
    body = json.dumps(payload).encode()
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json", **(headers or {})}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_work_returns_500_when_error_rate_is_one(server):
    base, state = server
    state.update({"error_rate": 1.0})
    status, body = _get(f"{base}/work")
    assert status == 500
    assert json.loads(body)["status"] == "error"


def test_work_returns_200_when_error_rate_is_zero(server):
    base, state = server
    state.update({"error_rate": 0.0})
    status, body = _get(f"{base}/work")
    assert status == 200
    assert json.loads(body)["status"] == "ok"


def test_metrics_expose_request_counter_and_histogram(server):
    base, _ = server
    _get(f"{base}/work")
    status, body = _get(f"{base}/metrics")
    text = body.decode()
    assert status == 200
    assert "http_requests_total" in text
    assert "http_request_duration_seconds_bucket" in text
    assert 'path="/work"' in text


def test_admin_config_updates_state(server):
    base, _ = server
    status, body = _post(f"{base}/admin/config", {"error_rate": 0.5, "latency_ms": 100})
    assert status == 200
    assert json.loads(body)["error_rate"] == 0.5
    status, body = _get(f"{base}/admin/state")
    assert status == 200
    assert json.loads(body)["latency_ms"] == 100


def test_admin_rejects_out_of_range_values(server):
    base, _ = server
    status, body = _post(f"{base}/admin/config", {"error_rate": 2})
    assert status == 400
    assert "error_rate" in json.loads(body)["error"]


def test_admin_rejects_unknown_fields(server):
    base, _ = server
    status, body = _post(f"{base}/admin/config", {"explode": True})
    assert status == 400
    assert "unknown field" in json.loads(body)["error"]


def test_admin_token_enforced(server, monkeypatch):
    base, _ = server
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    status, _ = _post(f"{base}/admin/config", {"error_rate": 0.1})
    assert status == 401
    status, _ = _post(
        f"{base}/admin/config", {"error_rate": 0.1}, headers={"X-Admin-Token": "s3cret"}
    )
    assert status == 200
    status, _ = _get(f"{base}/admin/state")
    assert status == 401


def test_healthz_is_available_without_admin_token(server, monkeypatch):
    base, _ = server
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    status, body = _get(f"{base}/healthz")
    assert status == 200
    assert json.loads(body) == {"status": "ok"}


def test_unknown_path_returns_404(server):
    base, _ = server
    status, _ = _get(f"{base}/nope")
    assert status == 404


def test_state_counts_requests(server):
    base, state = server
    for _ in range(3):
        _get(f"{base}/work")
    assert state.snapshot()["requests_total"] == 3
