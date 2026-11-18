#!/usr/bin/env python3
"""Scenario engine: drives the four release-gate scenarios and records evidence.

`make demo` runs all four scenarios end to end. `make test` runs the same engine
in strict mode plus the unit tests; both write machine-readable evidence under
results/ and exit non-zero when an expectation is not met.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS = Path(os.environ.get("RESULTS_DIR", REPO_ROOT / "results"))
RAW = RESULTS / "raw"
LOGS = RESULTS / "logs"
METRICS = RESULTS / "metrics"
TERMINAL = RESULTS / "terminal"

APP_URL = os.environ.get("APP_URL", "http://localhost:18080")
PROM_URL = os.environ.get("PROM_URL", "http://localhost:19090")
AM_URL = os.environ.get("AM_URL", "http://localhost:19093")
RECEIVER_URL = os.environ.get("RECEIVER_URL", "http://localhost:18081")
ARGOCD_URL = os.environ.get("ARGOCD_URL", "http://localhost:18082")

ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "slo-gate-admin-token")
SLOTH_ID = "checkout-api-availability"
OBJECTIVE = 0.999
GATE_WINDOW = os.environ.get("SLO_WINDOW", "5m")
GATE_MIN_REMAINING = float(os.environ.get("MIN_REMAINING_PERCENT", "25"))
BURN_TIMEOUT = int(os.environ.get("BURN_TIMEOUT_SECONDS", "600"))
RECOVERY_TIMEOUT = int(os.environ.get("RECOVERY_TIMEOUT_SECONDS", "600"))
LOAD_QPS = os.environ.get("LOAD_QPS", "30")

_hey: subprocess.Popen | None = None


# --------------------------------------------------------------------------- utils
def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message: str) -> None:
    print(f"[{now_iso()}] {message}", flush=True)


def ensure_dirs() -> None:
    for path in (RAW, LOGS, METRICS, TERMINAL, RESULTS / "charts", RESULTS / "dashboards"):
        path.mkdir(parents=True, exist_ok=True)


def sh(cmd: list[str], timeout: int = 300, check: bool = False) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, check=False
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr}")
    return proc


def http_json(url: str, method: str = "GET", payload: dict | None = None,
              headers: dict | None = None, timeout: float = 10.0):
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url, data=body, method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return json.loads(response.read().decode())


def wait_until(predicate, timeout: float, interval: float = 5.0, description: str = "condition"):
    """Poll predicate until it returns truthy. Returns (value, waited_seconds)."""
    started = time.monotonic()
    last = None
    while time.monotonic() - started < timeout:
        try:
            last = predicate()
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            last = None
        if last:
            return last, time.monotonic() - started
        time.sleep(interval)
    return None, time.monotonic() - started


def prom_query(expr: str) -> list:
    payload = http_json(f"{PROM_URL}/api/v1/query?query=" + urllib.parse.quote(expr))
    if payload.get("status") != "success":
        raise RuntimeError(f"prometheus error: {payload}")
    return payload["data"]["result"]


def prom_scalar(expr: str) -> float | None:
    result = prom_query(expr)
    if not result:
        return None
    return float(result[0]["value"][1])


def send_admin_config(**kwargs) -> dict:
    return http_json(
        f"{APP_URL}/admin/config", method="POST", payload=kwargs,
        headers={"X-Admin-Token": ADMIN_TOKEN},
    )


def argocd_cli() -> str:
    return str(REPO_ROOT / ".build" / "bin" / "argocd")


def argocd_port() -> str:
    return ARGOCD_URL.rsplit(":", 1)[-1].rstrip("/")


def argocd_login() -> None:
    import base64

    secret = sh([
        "kubectl", "-n", "argocd", "get", "secret", "argocd-initial-admin-secret",
        "-o", "jsonpath={.data.password}",
    ], timeout=60).stdout.strip()
    if not secret:
        raise RuntimeError("could not read the ArgoCD initial admin password")
    password = base64.b64decode(secret).decode()
    proc = argocd(
        "login", f"localhost:{argocd_port()}", "--plaintext",
        "--username", "admin", "--password", password,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"argocd login failed: {proc.stderr.strip()}")


def argocd(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return sh([argocd_cli(), *args], timeout=timeout)


def deployment_image() -> str:
    proc = sh(
        ["kubectl", "-n", "demo", "get", "deploy", "checkout-api",
         "-o", "jsonpath={.spec.template.spec.containers[0].image}"],
        timeout=60,
    )
    return proc.stdout.strip()


def app_status() -> dict:
    proc = argocd("app", "get", "checkout-api", "-o", "json", timeout=120)
    if proc.returncode != 0:
        return {}
    return json.loads(proc.stdout)


def wait_app_healthy(timeout: float = 180) -> str:
    """Wait for ArgoCD to report the app as Healthy after a sync (rollout takes time)."""

    def healthy():
        status = app_status()
        return status.get("status", {}).get("health", {}).get("status") == "Healthy" or None

    result, _ = wait_until(healthy, timeout, 5)
    return "Healthy" if result else app_status().get("status", {}).get("health", {}).get("status", "Unknown")


def gate_verdict() -> dict | None:
    """Run the gate with the same parameters as the in-cluster PreSync hook."""
    cmd = [
        sys.executable, str(REPO_ROOT / "src" / "gatekeeper" / "gate.py"),
        "--prometheus-url", PROM_URL,
        "--job", "checkout-api",
        "--objective", str(OBJECTIVE),
        "--window", GATE_WINDOW,
        "--min-remaining-percent", str(GATE_MIN_REMAINING),
        "--format", "json",
    ]
    proc = sh(cmd, timeout=120)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return None


# --------------------------------------------------------------------------- load
def start_load(duration: str = "30m") -> str:
    global _hey
    if shutil.which("hey") is None:
        raise RuntimeError("hey is not installed")
    logfile = LOGS / "loadgen.log"
    _hey = subprocess.Popen(
        ["hey", "-z", duration, "-q", LOAD_QPS, "-c", "10", f"{APP_URL}/work"],
        stdout=open(logfile, "w"), stderr=subprocess.STDOUT, text=True,
    )
    return str(logfile)


def stop_load() -> None:
    global _hey
    if _hey and _hey.poll() is None:
        _hey.terminate()
        try:
            _hey.wait(timeout=15)
        except subprocess.TimeoutExpired:
            _hey.kill()
    _hey = None


# --------------------------------------------------------------------------- evidence
def _sanitise(value):
    """JSON has no NaN/Infinity; Prometheus returns NaN for ratios without history."""
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    if isinstance(value, dict):
        return {key: _sanitise(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitise(item) for item in value]
    return value


class Evidence:
    def __init__(self) -> None:
        ensure_dirs()
        self.scenarios: list[dict] = []
        self.run_started = now_iso()
        self.peak_memory_mb = 0.0
        self._sampler_stop = threading.Event()
        self._sampler = threading.Thread(target=self._sample_resources, daemon=True)

    def start_sampler(self) -> None:
        self._sampler.start()

    def stop_sampler(self) -> None:
        self._sampler_stop.set()
        self._sampler.join(timeout=10)

    def _sample_resources(self) -> None:
        while not self._sampler_stop.is_set():
            proc = sh(["docker", "stats", "--no-stream", "--format",
                       "{{.Name}} {{.MemUsage}}"], timeout=60)
            total_mb = 0.0
            for line in proc.stdout.splitlines():
                parts = line.split()
                if len(parts) < 2 or not parts[0].startswith("k3d-slo-gate"):
                    continue
                usage = parts[1].split("/")[0]
                try:
                    if usage.endswith("GiB"):
                        total_mb += float(usage[:-3]) * 1024
                    elif usage.endswith("MiB"):
                        total_mb += float(usage[:-3])
                    elif usage.endswith("KiB"):
                        total_mb += float(usage[:-3]) / 1024
                except ValueError:
                    continue
            self.peak_memory_mb = max(self.peak_memory_mb, total_mb)
            self._sampler_stop.wait(20)

    def record(self, record: dict) -> None:
        self.scenarios.append(record)
        out = RAW / f"scenario-{record['scenario']}.json"
        out.write_text(json.dumps(_sanitise(record), indent=2, allow_nan=False), encoding="utf-8")
        status = record["status"]
        log(f"{record['scenario']}: {status} ({record['duration_s']:.1f}s) - {record['actual']}")

    def capture_cluster_state(self, name: str) -> None:
        cmds = {
            f"{name}-pods.txt": ["kubectl", "get", "pods", "-A", "-o", "wide"],
            f"{name}-events.txt": ["kubectl", "get", "events", "-A", "--sort-by=.lastTimestamp"],
            f"{name}-apps.txt": ["kubectl", "-n", "argocd", "get", "applications", "-o", "wide"],
            f"{name}-jobs.txt": ["kubectl", "-n", "demo", "get", "jobs", "-o", "wide"],
            f"{name}-deploy.txt": ["kubectl", "-n", "demo", "get", "deploy", "-o", "wide"],
        }
        for filename, cmd in cmds.items():
            proc = sh(cmd, timeout=60)
            (LOGS / filename).write_text(proc.stdout + proc.stderr, encoding="utf-8")

    def write_summary(self) -> None:
        versions = {
            "k3d": _cmd_version(["k3d", "version"], r"k3d version (\S+)"),
            "kubectl": _cmd_version(["kubectl", "version", "--client"], r"Client Version:\s*(\S+)"),
            "helm": _cmd_version(["helm", "version", "--short"], None),
            "sloth": _cmd_version(["sloth", "version"], r"(v\d+\.\d+\.\d+)"),
            "docker": _cmd_version(["docker", "version", "--format", "{{.Server.Version}}"], None),
            "hey": "0.1.5",
            "python": platform.python_version(),
            "kubelet": _cmd_version(["kubectl", "get", "nodes", "-o",
                                  "jsonpath={.items[0].status.nodeInfo.kubeletVersion}"], None),
        }
        scenarios = sorted(self.scenarios, key=lambda s: s["scenario"])
        passed = sum(1 for s in scenarios if s["status"] == "PASS")
        summary = {
            "run_started_at": self.run_started,
            "run_finished_at": now_iso(),
            "host": {
                "platform": platform.platform(),
                "cpus": os.cpu_count(),
                "memory_gb": _host_memory_gb(),
                "peak_cluster_memory_mb_sampled": round(self.peak_memory_mb, 1),
            },
            "versions": versions,
            "scenarios": scenarios,
            "totals": {
                "scenarios": len(scenarios),
                "passed": passed,
                "failed": len(scenarios) - passed,
                "duration_s": round(sum(s["duration_s"] for s in scenarios), 1),
            },
        }
        (RESULTS / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

        lines = [
            "# SLO burn-rate release gate - run summary",
            "",
            f"- Run started: {summary['run_started_at']}",
            f"- Run finished: {summary['run_finished_at']}",
            f"- Result: **{passed}/{len(scenarios)} scenarios passed**",
            f"- Host: {summary['host']['cpus']} CPUs, {summary['host']['memory_gb']} GB RAM, "
            f"peak sampled cluster memory {summary['host']['peak_cluster_memory_mb_sampled']} MB",
            "",
            "| Scenario | Expected | Actual | Result | Duration (s) |",
            "|---|---|---|---|---|",
        ]
        for scenario in scenarios:
            lines.append(
                f"| {scenario['scenario']} | {scenario['expected']} | {scenario['actual']} | "
                f"{scenario['status']} | {scenario['duration_s']:.1f} |"
            )
        lines += ["", "## Timings (from data, not estimated)", ""]
        lines.append("| Scenario | Trigger -> detection | Measured |")
        lines.append("|---|---|---|")
        for scenario in scenarios:
            timings = scenario.get("timings", {})
            for key, value in timings.items():
                lines.append(f"| {scenario['scenario']} | {key} | {value} |")
        lines += ["", "## Versions", ""]
        for name, value in versions.items():
            lines.append(f"- {name}: `{value}`")
        (RESULTS / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _cmd_version(cmd: list[str], pattern: str | None) -> str:
    import re

    proc = sh(cmd, timeout=30)
    text = (proc.stdout or proc.stderr).strip()
    if pattern:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return text.splitlines()[0] if text else "unknown"


def _host_memory_gb() -> float:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal"):
                return round(float(line.split()[1]) / 1024 / 1024, 1)
    except OSError:
        pass
    return 0.0


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


# --------------------------------------------------------------------------- scenarios
def scenario_healthy_deploy(evidence: Evidence, tag: str) -> dict:
    scenario = "a_healthy_deploy"
    started = time.monotonic()
    started_at = now_iso()
    log(f"{scenario}: waiting for healthy budget")
    verdict, _ = wait_until(
        lambda: (v := gate_verdict()) and v["decision"] == "pass" and v["total_requests"] >= 50 and v,
        420, 10,
    )
    if not verdict:
        return _record(scenario, "a deploy passes while the SLO is healthy",
                       "sync succeeds, image updated", "gate never reported a healthy pass",
                       "FAIL", started, started_at, evidence)

    log(f"{scenario}: publishing image {tag} and syncing")
    commit = sh(["bash", str(REPO_ROOT / "scripts" / "publish-gitops.sh"), tag,
                 f"deploy {tag} during healthy budget"], timeout=180, check=True).stdout.strip()
    argocd("app", "get", "checkout-api", "--refresh", timeout=180)
    sync = argocd("app", "sync", "checkout-api", "--timeout", "300", timeout=360)
    (LOGS / f"{scenario}-sync.log").write_text(sync.stdout + sync.stderr, encoding="utf-8")
    health = wait_app_healthy(240)
    status = app_status()
    image = deployment_image()
    ok = sync.returncode == 0 and image.endswith(tag) and health == "Healthy"
    actual = f"sync_rc={sync.returncode} image={image} health={health}"
    return _record(scenario, "a deploy passes while the SLO is healthy",
                   "sync succeeds and the Deployment runs the new image", actual,
                   "PASS" if ok else "FAIL", started, started_at, evidence,
                   details={"commit": commit, "sync_rc": sync.returncode, "image": image,
                            "gate_before_deploy": verdict})


def scenario_burn_alert(evidence: Evidence, tag: str) -> dict:
    scenario = "b_fast_burn_alert"
    started = time.monotonic()
    started_at = now_iso()
    samples: list[dict] = []

    # The alert must not already be firing, otherwise "detection latency" would be
    # measuring a leftover incident instead of this injection.
    def no_firing_alert():
        return not prom_query('ALERTS{alertname="CheckoutApiAvailability",alertstate="firing"}')

    clean, clean_wait = wait_until(no_firing_alert, 300, 10)
    if not clean:
        return _record(scenario, "a 5xx injection burns the budget and pages",
                       "fast-burn alert fires and reaches the webhook receiver",
                       "precondition failed: CheckoutApiAvailability was already firing before injection",
                       "FAIL", started, started_at, evidence)

    log(f"{scenario}: injecting 100% 5xx and sampling burn rate")
    trigger_at = now_iso()
    send_admin_config(error_rate=1.0)

    def sample():
        value = prom_scalar(
            f'slo:sli_error:ratio_rate5m{{sloth_id="{SLOTH_ID}"}}'
        )
        budget = prom_scalar(
            f'slo:period_error_budget_remaining:ratio{{sloth_id="{SLOTH_ID}"}}'
        )
        samples.append({
            "timestamp": now_iso(),
            "elapsed_s": round(time.monotonic() - started, 1),
            "error_ratio_5m": value if value is not None else "",
            "budget_remaining_ratio": budget if budget is not None else "",
        })

    def alert_firing():
        sample()
        result = prom_query('ALERTS{alertname="CheckoutApiAvailability",alertstate="firing"}')
        return bool(result)

    fired, waited = wait_until(alert_firing, BURN_TIMEOUT, 10, "burn alert")
    detected_at = now_iso()

    delivered, deliver_wait = wait_until(
        lambda: [a for a in http_json(f"{RECEIVER_URL}/alerts/flat")["alerts"]
                 if a["alertname"] == "CheckoutApiAvailability" and a["status"] == "firing"],
        180, 5,
    )
    budget = prom_scalar(
        f'slo:period_error_budget_remaining:ratio{{sloth_id="{SLOTH_ID}"}}'
    )
    burn = prom_scalar(f'slo:sli_error:ratio_rate5m{{sloth_id="{SLOTH_ID}"}}')
    error_ratio = prom_scalar(
        'sum(increase(http_requests_total{job="checkout-api",path="/work",code=~"5.."}[5m]))'
        ' / sum(increase(http_requests_total{job="checkout-api",path="/work"}[5m]))'
    )

    write_csv(METRICS / "burn-rate-samples.csv", samples,
              ["timestamp", "elapsed_s", "error_ratio_5m", "budget_remaining_ratio"])

    ok = bool(fired) and bool(delivered) and (error_ratio or 0) > 0.01
    actual = (
        f"prometheus fired={bool(fired)} after {waited:.0f}s; "
        f"alertmanager->receiver delivered={bool(delivered)} after {deliver_wait:.0f}s; "
        f"5m error ratio={burn}; observed error ratio={error_ratio}; budget remaining ratio={budget}"
    )
    return _record(scenario, "a 5xx injection burns the budget and pages",
                   "fast-burn alert fires and reaches the webhook receiver", actual,
                   "PASS" if ok else "FAIL", started, started_at, evidence,
                   timings={
                       "trigger -> Prometheus alert firing": f"{waited:.0f}s",
                       "trigger -> webhook delivery": f"{(waited + deliver_wait):.0f}s",
                   },
                   details={"trigger_at": trigger_at, "detected_at": detected_at,
                            "pre_existing_alert_wait_s": round(clean_wait, 1),
                            "burn_rate_5m": burn, "error_ratio_5m": error_ratio,
                            "budget_remaining_ratio": budget})


def scenario_blocked_deploy(evidence: Evidence, tag: str) -> dict:
    scenario = "c_deploy_blocked"
    started = time.monotonic()
    started_at = now_iso()
    before = deployment_image()

    log(f"{scenario}: publishing {tag} with an exhausted budget")
    gates_before = len(http_json(f"{RECEIVER_URL}/gate")["gates"])
    commit = sh(["bash", str(REPO_ROOT / "scripts" / "publish-gitops.sh"), tag,
                 f"deploy {tag} during exhausted budget"], timeout=180, check=True).stdout.strip()
    argocd("app", "get", "checkout-api", "--refresh", timeout=180)
    sync = argocd("app", "sync", "checkout-api", "--timeout", "300", timeout=360)
    (LOGS / f"{scenario}-sync.log").write_text(sync.stdout + sync.stderr, encoding="utf-8")

    job_log = sh(["kubectl", "-n", "demo", "logs", "job/error-budget-gate",
                  "--tail", "200"], timeout=60)
    (LOGS / f"{scenario}-gate.log").write_text(job_log.stdout + job_log.stderr, encoding="utf-8")

    gates = http_json(f"{RECEIVER_URL}/gate")["gates"][gates_before:]
    blocked = [g for g in gates if g.get("decision") == "block"]
    after = deployment_image()
    status = app_status()
    phase = status.get("status", {}).get("operationState", {}).get("phase")

    ok = sync.returncode != 0 and after == before and bool(blocked) and phase != "Succeeded"
    actual = (f"sync_rc={sync.returncode} phase={phase} image_before={before} image_after={after} "
              f"gate_blocks={len(blocked)}")
    return _record(scenario, "a deploy is blocked while the budget is exhausted",
                   "PreSync gate fails the sync and the running image is unchanged", actual,
                   "PASS" if ok else "FAIL", started, started_at, evidence,
                   details={"commit": commit, "sync_rc": sync.returncode,
                            "gate_log": job_log.stdout[-2000:],
                            "gate_decisions": blocked[-1:] })


def scenario_recovery(evidence: Evidence, tag: str) -> dict:
    scenario = "d_recovery_deploy"
    started = time.monotonic()
    started_at = now_iso()
    stop_at = now_iso()
    log(f"{scenario}: stopping error injection")

    stopped = False
    samples: list[dict] = []
    try:
        send_admin_config(error_rate=0.0)
        stopped = True
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        log(f"could not reset error rate: {exc}")

    def budget_recovered():
        verdict = gate_verdict()
        budget = prom_scalar(
            f'slo:period_error_budget_remaining:ratio{{sloth_id="{SLOTH_ID}"}}'
        )
        burn = prom_scalar(f'slo:sli_error:ratio_rate5m{{sloth_id="{SLOTH_ID}"}}')
        samples.append({
            "timestamp": now_iso(),
            "elapsed_s": round(time.monotonic() - started, 1),
            "budget_remaining_percent": verdict["budget_remaining_percent"] if verdict else "",
            "error_ratio_5m": burn if burn is not None else "",
        })
        return verdict if verdict and verdict["decision"] == "pass" else None

    verdict, waited = wait_until(budget_recovered, RECOVERY_TIMEOUT, 15, "budget recovery")
    recovered_at = now_iso()
    write_csv(METRICS / "recovery-samples.csv", samples,
              ["timestamp", "elapsed_s", "budget_remaining_percent", "error_ratio_5m"])

    if not verdict:
        return _record(scenario, "budget recovers after the errors stop",
                       "gate passes and the blocked deploy goes through",
                       f"budget did not recover within {RECOVERY_TIMEOUT}s",
                       "FAIL", started, started_at, evidence,
                       timings={"errors stopped -> gate pass": f">{RECOVERY_TIMEOUT}s"})

    log(f"{scenario}: budget recovered, publishing {tag}")
    commit = sh(["bash", str(REPO_ROOT / "scripts" / "publish-gitops.sh"), tag,
                 f"deploy {tag} after budget recovery"], timeout=180, check=True).stdout.strip()
    argocd("app", "get", "checkout-api", "--refresh", timeout=180)
    sync = argocd("app", "sync", "checkout-api", "--timeout", "300", timeout=360)
    (LOGS / f"{scenario}-sync.log").write_text(sync.stdout + sync.stderr, encoding="utf-8")
    job_log = sh(["kubectl", "-n", "demo", "logs", "job/error-budget-gate",
                  "--tail", "200"], timeout=60)
    (LOGS / f"{scenario}-gate.log").write_text(job_log.stdout + job_log.stderr, encoding="utf-8")
    health = wait_app_healthy(240)
    image = deployment_image()
    ok = stopped and sync.returncode == 0 and image.endswith(tag) and health == "Healthy"
    actual = (f"sync_rc={sync.returncode} image={image} health={health} "
              f"budget_remaining={verdict['budget_remaining_percent']}%")
    return _record(scenario, "budget recovers and the deploy passes",
                   "budget back above threshold, sync succeeds", actual,
                   "PASS" if ok else "FAIL", started, started_at, evidence,
                   timings={"errors stopped -> gate pass": f"{waited:.0f}s"},
                   details={"commit": commit, "sync_rc": sync.returncode,
                            "gate_after_recovery": verdict, "stop_at": stop_at,
                            "recovered_at": recovered_at})


def _sanitise(value):
    """Prometheus may return NaN; JSON cannot represent it. Normalise to None."""
    if isinstance(value, float) and value != value:
        return None
    if isinstance(value, dict):
        return {key: _sanitise(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitise(item) for item in value]
    return value


def _record(scenario, expected, expected_actual, actual, status, started, started_at,
            evidence: Evidence, timings=None, details=None) -> dict:
    record = _sanitise({
        "scenario": scenario,
        "expected": expected,
        "expected_result": expected_actual,
        "actual": actual,
        "status": status,
        "started_at": started_at,
        "finished_at": now_iso(),
        "duration_s": round(time.monotonic() - started, 2),
        "timings": timings or {},
        "details": details or {},
    })
    evidence.record(record)
    return record


# --------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("demo", "test"), nargs="?", default="demo")
    parser.add_argument("--tags", default="1.1.0,1.2.0,1.3.0",
                        help="comma separated image tags used by scenarios a, c, d")
    args = parser.parse_args(argv)

    ensure_dirs()
    evidence = Evidence()
    evidence.start_sampler()
    tags = [t.strip() for t in args.tags.split(",")]
    exit_code = 0

    try:
        log(f"starting {args.mode} run; results -> {RESULTS}")
        argocd_login()
        # Pre-flight: never start a run with a dirty error window left over from a
        # previous attempt. The gate itself decides when the budget is healthy.
        try:
            send_admin_config(error_rate=0.0)
            log("pre-flight: error injection reset, waiting for a clean budget")
            wait_until(lambda: (v := gate_verdict()) and v["decision"] == "pass" and v, 420, 10)
        except (urllib.error.URLError, RuntimeError, json.JSONDecodeError) as exc:
            log(f"pre-flight reset skipped: {exc}")
        evidence.capture_cluster_state("before")
        start_load("45m")
        time.sleep(20)

        results = [
            scenario_healthy_deploy(evidence, tags[0]),
            scenario_burn_alert(evidence, tags[1]),
            scenario_blocked_deploy(evidence, tags[1]),
            scenario_recovery(evidence, tags[2]),
        ]
        evidence.capture_cluster_state("after")
        if any(r["status"] != "PASS" for r in results):
            exit_code = 1
    except KeyboardInterrupt:
        log("interrupted")
        exit_code = 130
    except Exception as exc:  # noqa: BLE001 - evidence must still be written
        log(f"ERROR: {exc}")
        evidence.record({
            "scenario": "z_harness_error",
            "expected": "harness completes",
            "expected_result": "all scenarios executed",
            "actual": str(exc),
            "status": "FAIL",
            "started_at": now_iso(),
            "finished_at": now_iso(),
            "duration_s": 0.0,
            "timings": {},
            "details": {},
        })
        exit_code = 1
    finally:
        stop_load()
        evidence.stop_sampler()
        evidence.write_summary()
        log(f"summary written to {RESULTS / 'summary.md'}")

    return exit_code


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    raise SystemExit(main())
