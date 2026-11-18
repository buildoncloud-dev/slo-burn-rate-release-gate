#!/usr/bin/env python3
"""Regenerate charts, diagrams and the summary documents from existing raw data.

`make report` calls this. It never invents numbers: everything is derived from
results/raw/*.json and results/metrics/*.csv produced by a real run.
"""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS = Path(REPO_ROOT / "results")
RAW = RESULTS / "raw"
METRICS = RESULTS / "metrics"
CHARTS = RESULTS / "charts"
DASHBOARDS = RESULTS / "dashboards"
DIAGRAMS = RESULTS / "diagrams"


def log(msg: str) -> None:
    print(f"[report] {msg}", flush=True)


def load_scenarios() -> list[dict]:
    scenarios = []
    for path in sorted(RAW.glob("scenario-*.json")):
        # Prometheus returns NaN for ratios that need more history than the run has;
        # JSON has no NaN literal, so normalise it to null while reading.
        data = json.loads(path.read_text(encoding="utf-8"), parse_constant=lambda _: None)
        scenarios.append(data)
        path.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")
    return sorted(scenarios, key=lambda s: s["scenario"])


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_summary(scenarios: list[dict]) -> None:
    summary_path = RESULTS / "summary.json"
    previous = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    passed = sum(1 for s in scenarios if s["status"] == "PASS")

    summary = {
        "run_started_at": previous.get("run_started_at", min((s["started_at"] for s in scenarios), default="")),
        "run_finished_at": previous.get("run_finished_at", max((s["finished_at"] for s in scenarios), default="")),
        "host": previous.get("host", {}),
        "versions": previous.get("versions", {}),
        "scenarios": scenarios,
        "totals": {
            "scenarios": len(scenarios),
            "passed": passed,
            "failed": len(scenarios) - passed,
            "duration_s": round(sum(s["duration_s"] for s in scenarios), 1),
        },
    }
    summary_path.write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")

    lines = [
        "# SLO burn-rate release gate - run summary",
        "",
        f"- Run started: {summary['run_started_at']}",
        f"- Run finished: {summary['run_finished_at']}",
        f"- Result: **{passed}/{len(scenarios)} scenarios passed**",
    ]
    host = summary.get("host") or {}
    if host:
        lines.append(
            f"- Host: {host.get('cpus')} CPUs, {host.get('memory_gb')} GB RAM, "
            f"peak sampled cluster memory {host.get('peak_cluster_memory_mb_sampled')} MB"
        )
    lines += ["", "| Scenario | Expected | Actual | Result | Duration (s) |", "|---|---|---|---|---|"]
    for scenario in scenarios:
        lines.append(
            f"| {scenario['scenario']} | {scenario['expected']} | {scenario['actual']} | "
            f"{scenario['status']} | {scenario['duration_s']:.1f} |"
        )
    timing_rows = [(s["scenario"], k, v) for s in scenarios for k, v in s.get("timings", {}).items()]
    if timing_rows:
        lines += ["", "## Timings (measured, not estimated)", "",
                  "| Scenario | Trigger -> outcome | Measured |", "|---|---|---|"]
        for scenario, key, value in timing_rows:
            lines.append(f"| {scenario} | {key} | {value} |")
    versions = summary.get("versions") or {}
    if versions:
        lines += ["", "## Versions", ""]
        for name, value in versions.items():
            lines.append(f"- {name}: `{value}`")
    (RESULTS / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("summary.md / summary.json regenerated")


def chart_burn_rate() -> None:
    rows = read_csv(METRICS / "burn-rate-samples.csv")
    if not rows:
        log("no burn-rate samples, skipping chart")
        return
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        log("matplotlib missing: run 'make venv' (or pip install matplotlib) to render charts")
        return

    xs = [float(r["elapsed_s"]) / 60.0 for r in rows if r.get("error_ratio_5m")]
    burns = []
    for r in rows:
        if not r.get("error_ratio_5m"):
            continue
        try:
            burns.append(float(r["error_ratio_5m"]) / (1 - 0.999))
        except (ValueError, ZeroDivisionError):
            burns.append(0.0)

    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.plot(xs, burns, marker="o", markersize=3, label="5m burn rate (x budget)")
    ax.axhline(14.4, color="#c0392b", linestyle="--", linewidth=1.2, label="fast burn 14.4x")
    ax.axhline(6.0, color="#e67e22", linestyle="--", linewidth=1.2, label="medium burn 6x")
    ax.set_yscale("symlog")
    ax.set_xlabel("minutes since 5xx injection")
    ax.set_ylabel("burn rate (log scale)")
    ax.set_title("Availability SLO burn rate during the injected incident")
    ax.grid(alpha=0.3)
    ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    fig.savefig(CHARTS / "burn-rate.png", dpi=140)
    plt.close(fig)
    log("charts/burn-rate.png")


def chart_recovery() -> None:
    rows = read_csv(METRICS / "recovery-samples.csv")
    if not rows:
        log("no recovery samples, skipping chart")
        return
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return

    xs, ys = [], []
    for row in rows:
        if not row.get("budget_remaining_percent"):
            continue
        xs.append(float(row["elapsed_s"]) / 60.0)
        ys.append(max(float(row["budget_remaining_percent"]), -100.0))

    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.plot(xs, ys, marker="o", markersize=3, color="#2980b9", label="budget remaining %")
    ax.axhline(25, color="#27ae60", linestyle="--", linewidth=1.2, label="gate threshold 25%")
    ax.set_xlabel("minutes since the error injection stopped")
    ax.set_ylabel("error budget remaining (%) - clipped at -100")
    ax.set_title("Budget recovery and gate threshold")
    ax.grid(alpha=0.3)
    ax.legend(loc="lower right", fontsize=8)
    fig.tight_layout()
    fig.savefig(CHARTS / "budget-recovery.png", dpi=140)
    plt.close(fig)
    log("charts/budget-recovery.png")


def chart_scenarios(scenarios: list[dict]) -> None:
    if not scenarios:
        return
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    names = [s["scenario"].replace("_", "\n", 1) for s in scenarios]
    durations = [s["duration_s"] for s in scenarios]
    colors = ["#27ae60" if s["status"] == "PASS" else "#c0392b" for s in scenarios]
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.bar(names, durations, color=colors)
    ax.set_ylabel("seconds")
    ax.set_title("Scenario durations (green = PASS, red = FAIL)")
    for idx, value in enumerate(durations):
        ax.text(idx, value, f"{value:.0f}s", ha="center", va="bottom", fontsize=8)
    fig.tight_layout()
    fig.savefig(CHARTS / "scenario-durations.png", dpi=140)
    plt.close(fig)
    log("charts/scenario-durations.png")


def copy_dashboards() -> None:
    source = REPO_ROOT / "manifests" / "observability" / "dashboard.json"
    if source.exists():
        DASHBOARDS.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, DASHBOARDS / "slo-gate-overview.json")
        log("dashboards/slo-gate-overview.json")


def render_diagrams() -> None:
    DIAGRAMS.mkdir(parents=True, exist_ok=True)
    sources = sorted((REPO_ROOT / "docs" / "diagrams").glob("*.mmd"))
    if not sources:
        return
    mmdc = shutil.which("mmdc")
    for source in sources:
        shutil.copy2(source, DIAGRAMS / source.name)
        if not mmdc:
            continue
        target = DIAGRAMS / (source.stem + ".svg")
        proc = subprocess.run(
            [mmdc, "-i", str(source), "-o", str(target), "-b", "transparent"],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if proc.returncode == 0:
            log(f"diagrams/{target.name}")
        else:
            log(f"mmdc failed for {source.name}: {proc.stderr.strip()[:200]}")


def main() -> int:
    for directory in (CHARTS, DASHBOARDS, DIAGRAMS):
        directory.mkdir(parents=True, exist_ok=True)
    scenarios = load_scenarios()
    if not scenarios:
        log("no scenarios recorded yet; run 'make demo' first")
        return 1
    write_summary(scenarios)
    chart_burn_rate()
    chart_recovery()
    chart_scenarios(scenarios)
    copy_dashboards()
    render_diagrams()

    note = RESULTS / "summary.md"
    if "mmdc" not in (shutil.which("mmdc") or ""):
        with note.open("a", encoding="utf-8") as handle:
            handle.write(
                "\n> Diagram PNG rendering was skipped: `mmdc` (mermaid-cli) is not installed. "
                "Mermaid sources are in `results/diagrams/` and render on GitHub.\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
