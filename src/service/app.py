#!/usr/bin/env python3
"""checkout-api: a deliberately controllable HTTP service used to burn SLO budget.

The error rate, latency and latency jitter can be changed at runtime through
``POST /admin/config`` so a demo can create (and stop) an incident without
redeploying. Only ``/work`` is instrumented, because that is the endpoint the
availability and latency SLOs are defined over.
"""

from __future__ import annotations

import json
import os
import random
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

REQUEST_COUNTER = Counter(
    "http_requests_total",
    "Total HTTP requests handled by /work.",
    ["method", "path", "code"],
)

REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "Latency of /work responses in seconds.",
    ["method", "path"],
    buckets=(0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0, 5.0),
)

ERROR_RATE_GAUGE = Gauge("app_error_rate_target", "Configured target error rate (0-1).")
LATENCY_GAUGE = Gauge("app_latency_ms_target", "Configured base latency in milliseconds.")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "")
    if raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        raise SystemExit(f"invalid {name}={raw!r}: expected a number")


class ServiceState:
    """Mutable runtime configuration shared by all request handlers."""

    def __init__(
        self,
        error_rate: float,
        latency_ms: float,
        latency_jitter_ms: float,
        rng: random.Random | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.error_rate = error_rate
        self.latency_ms = latency_ms
        self.latency_jitter_ms = latency_jitter_ms
        self.requests_total = 0
        self.rng = rng or random.Random()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "error_rate": round(self.error_rate, 6),
                "latency_ms": round(self.latency_ms, 3),
                "latency_jitter_ms": round(self.latency_jitter_ms, 3),
                "requests_total": self.requests_total,
            }

    def decide(self) -> tuple[float, bool]:
        """Return (sleep_ms, is_error) for one request and account for it."""
        with self._lock:
            sleep_ms = self.latency_ms
            if self.latency_jitter_ms > 0:
                sleep_ms += self.rng.uniform(0, self.latency_jitter_ms)
            is_error = self.rng.random() < self.error_rate
            self.requests_total += 1
        return sleep_ms, is_error

    def update(self, payload: dict) -> dict:
        allowed = {"error_rate", "latency_ms", "latency_jitter_ms"}
        unknown = set(payload) - allowed
        if unknown:
            raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")

        with self._lock:
            new_error_rate = payload.get("error_rate", self.error_rate)
            new_latency = payload.get("latency_ms", self.latency_ms)
            new_jitter = payload.get("latency_jitter_ms", self.latency_jitter_ms)

            if not isinstance(new_error_rate, (int, float)) or not 0 <= new_error_rate <= 1:
                raise ValueError("error_rate must be a number between 0 and 1")
            if not isinstance(new_latency, (int, float)) or not 0 <= new_latency <= 10000:
                raise ValueError("latency_ms must be a number between 0 and 10000")
            if not isinstance(new_jitter, (int, float)) or not 0 <= new_jitter <= 10000:
                raise ValueError("latency_jitter_ms must be a number between 0 and 10000")

            self.error_rate = float(new_error_rate)
            self.latency_ms = float(new_latency)
            self.latency_jitter_ms = float(new_jitter)

        _sync_gauges(self)
        return self.snapshot()


def _sync_gauges(state: ServiceState) -> None:
    snap = state.snapshot()
    ERROR_RATE_GAUGE.set(snap["error_rate"])
    LATENCY_GAUGE.set(snap["latency_ms"])


class Handler(BaseHTTPRequestHandler):
    server_version = "checkout-api/1.0"
    protocol_version = "HTTP/1.1"

    # -- helpers -----------------------------------------------------------
    @property
    def state(self) -> ServiceState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:  # keep stderr single-line
        return

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _admin_allowed(self) -> bool:
        token = os.environ.get("ADMIN_TOKEN", "")
        if not token:
            return True
        return self.headers.get("X-Admin-Token", "") == token

    def _require_admin(self) -> bool:
        if self._admin_allowed():
            return True
        self._json(401, {"error": "invalid or missing X-Admin-Token"})
        return False

    # -- routes ------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        path = self.path.split("?", 1)[0]
        if path == "/work":
            self._handle_work()
        elif path == "/healthz":
            self._json(200, {"status": "ok"})
        elif path == "/metrics":
            body = generate_latest()
            self.send_response(200)
            self.send_header("Content-Type", CONTENT_TYPE_LATEST)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/admin/state":
            if self._require_admin():
                self._json(200, self.state.snapshot())
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path != "/admin/config":
            self._json(404, {"error": "not found"})
            return
        if not self._require_admin():
            return

        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("body must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            self._json(400, {"error": f"invalid JSON body: {exc}"})
            return

        try:
            snapshot = self.state.update(payload)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return

        sys.stderr.write(f"admin config updated: {json.dumps(snapshot)}\n")
        self._json(200, snapshot)

    def _handle_work(self) -> None:
        started = time.perf_counter()
        sleep_ms, is_error = self.state.decide()
        time.sleep(sleep_ms / 1000.0)
        code = 500 if is_error else 200
        body = json.dumps({"status": "error" if is_error else "ok"}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

        elapsed = time.perf_counter() - started
        REQUEST_COUNTER.labels(method="GET", path="/work", code=str(code)).inc()
        REQUEST_LATENCY.labels(method="GET", path="/work").observe(elapsed)
        sys.stderr.write(f"GET /work {code} {elapsed * 1000:.1f}\n")


def make_server(host: str, port: int, state: ServiceState) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.state = state  # type: ignore[attr-defined]
    return server


def main() -> int:
    port = int(os.environ.get("PORT", "8080"))
    seed = os.environ.get("SEED", "")
    rng = random.Random(int(seed)) if seed.strip() else None
    state = ServiceState(
        error_rate=_env_float("ERROR_RATE", 0.0),
        latency_ms=_env_float("LATENCY_MS", 20.0),
        latency_jitter_ms=_env_float("LATENCY_JITTER_MS", 10.0),
        rng=rng,
    )
    _sync_gauges(state)

    server = make_server("0.0.0.0", port, state)

    def _shutdown(signum, _frame):
        sys.stderr.write(f"received signal {signum}, shutting down\n")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    sys.stderr.write(
        f"checkout-api listening on :{port} config={json.dumps(state.snapshot())}\n"
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
