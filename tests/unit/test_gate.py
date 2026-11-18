"""Unit tests for the error-budget release gate against a fake Prometheus."""

from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from src.gatekeeper import gate


class FakePrometheus:
    """Minimal /api/v1/query endpoint with programmable responses."""

    def __init__(self) -> None:
        self.total = 0.0
        self.errors = 0.0
        self.fail_status = 0
        self.queries: list[str] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # silence test output
                return

            def do_GET(self):  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != "/api/v1/query":
                    self.send_error(404)
                    return
                query = parse_qs(parsed.query).get("query", [""])[0]
                fake.queries.append(query)

                if fake.fail_status:
                    self.send_error(fake.fail_status)
                    return

                value = fake.errors if 'code=~"5.."' in query else fake.total
                payload = {
                    "status": "success",
                    "data": {
                        "resultType": "vector",
                        "result": [{"metric": {}, "value": [1700000000, str(value)]}],
                    },
                }
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


@pytest.fixture()
def prom():
    server = FakePrometheus()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def make_config(prom_url: str, **overrides) -> gate.GateConfig:
    config = gate.GateConfig(
        prometheus_url=prom_url,
        job="checkout-api",
        objective=0.999,
        window="5m",
        min_remaining_percent=25.0,
        min_requests=50.0,
        timeout=2.0,
        retries=1,
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


def test_build_queries_uses_job_and_window():
    total, errors = gate.build_queries("checkout-api", "5m")
    assert total == 'sum(increase(http_requests_total{job="checkout-api"}[5m]))'
    assert errors == 'sum(increase(http_requests_total{job="checkout-api",code=~"5.."}[5m]))'


def test_healthy_budget_passes(prom):
    prom.total, prom.errors = 100_000, 10  # 0.01% error ratio vs 0.1% allowed
    result = gate.evaluate(make_config(prom.url))
    assert result.decision == "pass"
    assert result.budget_remaining_percent == 90.0
    assert result.exit_code == gate.EXIT_PASS
    assert result.burn_rate == pytest.approx(0.1)


def test_exhausted_budget_blocks(prom):
    prom.total, prom.errors = 10_000, 500  # 5% errors, 50x burn
    result = gate.evaluate(make_config(prom.url))
    assert result.decision == "block"
    assert result.budget_remaining_percent == -4900.0
    assert result.exit_code == gate.EXIT_BLOCK
    assert "budget_below_threshold" in result.reason


def test_insufficient_data_allows_by_default(prom):
    prom.total, prom.errors = 10, 0
    result = gate.evaluate(make_config(prom.url))
    assert result.decision == "pass"
    assert result.reason.startswith("insufficient_data")
    assert result.exit_code == gate.EXIT_PASS


def test_insufficient_data_can_block(prom):
    prom.total, prom.errors = 10, 0
    result = gate.evaluate(make_config(prom.url, insufficient_data_policy="block"))
    assert result.decision == "block"
    assert result.reason.startswith("insufficient_data")
    assert result.exit_code == gate.EXIT_INSUFFICIENT


def test_prometheus_failure_returns_error_exit_code(prom):
    prom.fail_status = 503
    with pytest.raises(gate.GateError):
        gate.evaluate(make_config(prom.url))
    assert gate.run(make_config(prom.url), out=io.StringIO(), err=io.StringIO()) == gate.EXIT_ERROR


def test_run_emits_json_schema(prom):
    prom.total, prom.errors = 1_000, 0
    out = io.StringIO()
    code = gate.run(make_config(prom.url, output_format="json"), out=out, err=io.StringIO())
    payload = json.loads(out.getvalue())
    assert code == gate.EXIT_PASS
    assert set(payload) == {
        "decision",
        "reason",
        "job",
        "objective",
        "window",
        "total_requests",
        "error_requests",
        "error_ratio",
        "allowed_error_ratio",
        "burn_rate",
        "budget_remaining_ratio",
        "budget_remaining_percent",
        "min_remaining_percent",
        "insufficient_data_policy",
        "evaluated_at",
        "prometheus_url",
    }
    assert payload["decision"] == "pass"
    assert payload["evaluated_at"].endswith("Z")


def test_dry_run_never_blocks(prom):
    prom.total, prom.errors = 10_000, 500
    out = io.StringIO()
    code = gate.run(make_config(prom.url, dry_run=True), out=out, err=io.StringIO())
    assert code == gate.EXIT_PASS
    assert "BLOCK" in out.getvalue()


def test_text_output_contains_threshold(prom):
    prom.total, prom.errors = 10_000, 0
    out = io.StringIO()
    gate.run(make_config(prom.url), out=out, err=io.StringIO())
    assert "budget remaining : 100.00%" in out.getvalue()
