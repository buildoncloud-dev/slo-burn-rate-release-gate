#!/usr/bin/env python3
"""Local Alertmanager webhook receiver + gate audit sink.

Alertmanager posts to /alerts, the PreSync gate posts to /gate. Everything is
appended to JSONL files under DATA_DIR so the demo and `make test` can prove
alert delivery and gate decisions from data instead of log scraping.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
ALERTS_FILE = DATA_DIR / "alerts.jsonl"
GATES_FILE = DATA_DIR / "gates.jsonl"
LATEST_FILE = DATA_DIR / "alertmanager-latest.json"
_LOCK = threading.Lock()


def _append(path: Path, payload: dict) -> None:
    record = {"received_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **payload}
    with _LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records = []
    with _LOCK:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "alert-receiver/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _json(self, status: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw or b"{}")

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._json(200, {"status": "ok"})
        elif path == "/alerts":
            self._json(200, {"count": len(_read(ALERTS_FILE)), "alerts": _read(ALERTS_FILE)})
        elif path == "/alerts/flat":
            flat = []
            for payload in _read(ALERTS_FILE):
                for alert in payload.get("alerts", []):
                    flat.append(
                        {
                            "received_at": payload.get("received_at"),
                            "status": alert.get("status"),
                            "alertname": alert.get("labels", {}).get("alertname"),
                            "severity": alert.get("labels", {}).get("severity"),
                            "sloth_slo": alert.get("labels", {}).get("sloth_slo"),
                            "startsAt": alert.get("startsAt"),
                            "endsAt": alert.get("endsAt"),
                        }
                    )
            self._json(200, {"count": len(flat), "alerts": flat})
        elif path == "/gate":
            self._json(200, {"count": len(_read(GATES_FILE)), "gates": _read(GATES_FILE)})
        elif path == "/snapshot":
            self._json(
                200,
                {
                    "alerts": _read(ALERTS_FILE),
                    "gates": _read(GATES_FILE),
                },
            )
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        try:
            payload = self._body()
        except json.JSONDecodeError as exc:
            self._json(400, {"error": f"invalid JSON: {exc}"})
            return

        if path == "/alerts":
            _append(ALERTS_FILE, payload)
            LATEST_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            names = [a.get("labels", {}).get("alertname") for a in payload.get("alerts", [])]
            sys.stderr.write(f"alertmanager webhook: status={payload.get('status')} alerts={names}\n")
            self._json(200, {"received": len(payload.get("alerts", []))})
        elif path == "/gate":
            _append(GATES_FILE, payload)
            sys.stderr.write(f"gate audit: decision={payload.get('decision')} reason={payload.get('reason')}\n")
            self._json(200, {"received": 1})
        else:
            self._json(404, {"error": "not found"})


def main() -> int:
    port = int(os.environ.get("PORT", "8081"))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    sys.stderr.write(f"alert-receiver listening on :{port} data_dir={DATA_DIR}\n")
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
