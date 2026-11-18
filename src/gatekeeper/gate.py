#!/usr/bin/env python3
"""Error-budget release gate.

Runs as an ArgoCD PreSync hook: queries Prometheus for the error budget already
consumed by an SLO inside a window, then exits non-zero when the remaining
budget is below the configured threshold so ArgoCD aborts the sync.

Exit codes
    0  pass            - deploy may continue
    2  block           - error budget exhausted below threshold
    3  insufficient    - not enough traffic and the policy is to block
    1  error           - configuration or Prometheus failure
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

EXIT_PASS = 0
EXIT_ERROR = 1
EXIT_BLOCK = 2
EXIT_INSUFFICIENT = 3


class GateError(RuntimeError):
    """Raised when the gate cannot produce a trustworthy verdict."""


@dataclass
class GateConfig:
    prometheus_url: str = "http://prometheus-kube-prometheus-prometheus.monitoring.svc:9090"
    job: str = "checkout-api"
    objective: float = 0.999
    window: str = "5m"
    min_remaining_percent: float = 25.0
    min_requests: float = 50.0
    insufficient_data_policy: str = "allow"
    timeout: float = 10.0
    retries: int = 3
    output_format: str = "text"
    audit_url: str = ""
    dry_run: bool = False


@dataclass
class GateResult:
    decision: str
    reason: str
    config: GateConfig
    total_requests: float
    error_requests: float
    evaluated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    @property
    def allowed_error_ratio(self) -> float:
        return 1.0 - self.config.objective

    @property
    def error_ratio(self) -> float:
        return self.error_requests / self.total_requests if self.total_requests else 0.0

    @property
    def burn_rate(self) -> float:
        return self.error_ratio / self.allowed_error_ratio

    @property
    def budget_remaining_ratio(self) -> float:
        return 1.0 - self.error_ratio / self.allowed_error_ratio

    @property
    def budget_remaining_percent(self) -> float:
        return round(self.budget_remaining_ratio * 100, 2)

    @property
    def exit_code(self) -> int:
        if self.decision == "pass":
            return EXIT_PASS
        if self.reason.startswith("insufficient_data"):
            return EXIT_INSUFFICIENT
        return EXIT_BLOCK

    def to_dict(self) -> dict:
        cfg = self.config
        return {
            "decision": self.decision,
            "reason": self.reason,
            "job": cfg.job,
            "objective": round(cfg.objective, 6),
            "window": cfg.window,
            "total_requests": round(self.total_requests, 6),
            "error_requests": round(self.error_requests, 6),
            "error_ratio": round(self.error_ratio, 6),
            "allowed_error_ratio": round(self.allowed_error_ratio, 6),
            "burn_rate": round(self.burn_rate, 6),
            "budget_remaining_ratio": round(self.budget_remaining_ratio, 6),
            "budget_remaining_percent": self.budget_remaining_percent,
            "min_remaining_percent": cfg.min_remaining_percent,
            "insufficient_data_policy": cfg.insufficient_data_policy,
            "evaluated_at": self.evaluated_at,
            "prometheus_url": cfg.prometheus_url,
        }


def build_queries(job: str, window: str) -> tuple[str, str]:
    total = f'sum(increase(http_requests_total{{job="{job}"}}[{window}]))'
    errors = f'sum(increase(http_requests_total{{job="{job}",code=~"5.."}}[{window}]))'
    return total, errors


def query_scalar(
    prometheus_url: str, query: str, timeout: float = 10.0, retries: int = 3
) -> float:
    """Run an instant query and return its single scalar sample as a float."""
    endpoint = prometheus_url.rstrip("/") + "/api/v1/query"
    params = urllib.parse.urlencode({"query": query})
    url = f"{endpoint}?{params}"

    attempts = max(1, retries)
    last_error: Exception | None = None
    payload: dict | None = None
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
                payload = json.loads(response.read().decode())
            break
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code < 500 or attempt == attempts:
                raise GateError(f"Prometheus returned HTTP {exc.code} for query: {query}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == attempts:
                raise GateError(f"Prometheus unreachable at {prometheus_url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise GateError(f"Prometheus returned invalid JSON: {exc}") from exc
        time.sleep(2)

    if payload is None:
        raise GateError(f"Prometheus query failed after {attempts} attempts: {last_error}")

    if payload.get("status") != "success":
        raise GateError(f"Prometheus query failed: {payload.get('error', 'unknown error')}")

    result = payload.get("data", {}).get("result", [])
    if not result:
        return 0.0
    try:
        return float(result[0]["value"][1])
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise GateError(f"unexpected Prometheus result shape: {result[:1]}") from exc


def evaluate(config: GateConfig) -> GateResult:
    if not 0 < config.objective < 1:
        raise GateError(f"objective must be between 0 and 1 (exclusive), got {config.objective}")

    total_query, error_query = build_queries(config.job, config.window)
    total = query_scalar(config.prometheus_url, total_query, config.timeout, config.retries)
    errors = query_scalar(config.prometheus_url, error_query, config.timeout, config.retries)

    if total < config.min_requests:
        allowed = config.insufficient_data_policy == "allow"
        return GateResult(
            decision="pass" if allowed else "block",
            reason=(
                f"insufficient_data: {total:.0f} requests in window {config.window} "
                f"< min_requests {config.min_requests:.0f}; "
                f"policy={config.insufficient_data_policy}"
            ),
            config=config,
            total_requests=total,
            error_requests=errors,
        )

    result = GateResult(
        decision="pass",
        reason="budget_above_threshold",
        config=config,
        total_requests=total,
        error_requests=errors,
    )
    if result.budget_remaining_percent < config.min_remaining_percent:
        result.decision = "block"
        result.reason = (
            f"budget_below_threshold: remaining {result.budget_remaining_percent:.2f}% "
            f"< required {config.min_remaining_percent:.2f}%"
        )
    return result


def render_text(result: GateResult) -> str:
    cfg = result.config
    lines = [
        f"GATE DECISION: {result.decision.upper()} ({result.reason})",
        f"  slo job          : {cfg.job}",
        f"  objective        : {cfg.objective:.4f} (allowed error ratio {result.allowed_error_ratio:.6f})",
        f"  window           : {cfg.window}",
        f"  requests         : {result.total_requests:.0f}",
        f"  error requests   : {result.error_requests:.0f}",
        f"  error ratio      : {result.error_ratio:.6f}",
        f"  burn rate        : {result.burn_rate:.2f}x",
        f"  budget remaining : {result.budget_remaining_percent:.2f}% "
        f"(threshold {cfg.min_remaining_percent:.2f}%)",
    ]
    return "\n".join(lines)


def post_audit(url: str, payload: dict, timeout: float = 5.0) -> None:
    body = json.dumps(payload).encode()
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout):  # noqa: S310
            pass
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        sys.stderr.write(f"WARNING: audit POST to {url} failed: {exc}\n")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SLO error-budget release gate")
    parser.add_argument("--prometheus-url", default=_env("PROMETHEUS_URL", GateConfig.prometheus_url))
    parser.add_argument("--job", default=_env("SLO_JOB", GateConfig.job))
    parser.add_argument("--objective", type=float, default=float(_env("SLO_OBJECTIVE", "0.999")))
    parser.add_argument("--window", default=_env("SLO_WINDOW", GateConfig.window))
    parser.add_argument(
        "--min-remaining-percent",
        type=float,
        default=float(_env("MIN_REMAINING_PERCENT", "25.0")),
    )
    parser.add_argument("--min-requests", type=float, default=float(_env("MIN_REQUESTS", "50")))
    parser.add_argument(
        "--insufficient-data-policy",
        choices=("allow", "block"),
        default=_env("INSUFFICIENT_DATA_POLICY", GateConfig.insufficient_data_policy),
    )
    parser.add_argument("--timeout", type=float, default=float(_env("PROMETHEUS_TIMEOUT", "10")))
    parser.add_argument("--retries", type=int, default=int(_env("PROMETHEUS_RETRIES", "3")))
    parser.add_argument("--format", choices=("text", "json"), default=_env("GATE_FORMAT", "text"))
    parser.add_argument("--audit-url", default=_env("GATE_AUDIT_URL", ""))
    parser.add_argument("--dry-run", action="store_true")
    return parser


def config_from_namespace(ns: argparse.Namespace) -> GateConfig:
    return GateConfig(
        prometheus_url=ns.prometheus_url,
        job=ns.job,
        objective=ns.objective,
        window=ns.window,
        min_remaining_percent=ns.min_remaining_percent,
        min_requests=ns.min_requests,
        insufficient_data_policy=ns.insufficient_data_policy,
        timeout=ns.timeout,
        retries=ns.retries,
        output_format=ns.format,
        audit_url=ns.audit_url,
        dry_run=ns.dry_run,
    )


def run(config: GateConfig, out=sys.stdout, err=sys.stderr) -> int:
    try:
        result = evaluate(config)
    except GateError as exc:
        err.write(f"GATE ERROR: {exc}\n")
        return EXIT_ERROR

    payload = result.to_dict()
    if config.output_format == "json":
        out.write(json.dumps(payload) + "\n")
    else:
        out.write(render_text(result) + "\n")
    out.flush()

    if config.audit_url:
        post_audit(config.audit_url, payload)

    if config.dry_run:
        err.write("dry-run: verdict reported but not enforced\n")
        return EXIT_PASS
    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run(config_from_namespace(args))


if __name__ == "__main__":
    raise SystemExit(main())
