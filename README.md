# slo-burn-rate-release-gate

An SLO that only exists on a dashboard does not change what a team ships. This POC
wires the error budget into the delivery path: multi-window burn-rate alerts detect
budget burn, and an ArgoCD `PreSync` Job refuses to sync when the remaining budget is
below the release threshold.

Everything runs locally on Windows 11 + WSL2 + Docker Desktop + k3d. No cloud account,
no paid services, every version pinned.

## Problem

Two failure modes are common in teams that "do SLOs":

1. **Alerts that nobody trusts.** A single error-rate threshold pages on noise or
   misses slow burns. The canonical fix is multi-window, multi-burn-rate alerting, but
   hand-writing those rules is error-prone.
2. **An SLO with no consequences.** The budget is exhausted, the dashboard is red, and
   the next release ships anyway because nothing in the pipeline reads the budget.

This repo closes both loops: generated burn-rate rules (Sloth) and an enforced
release gate (ArgoCD PreSync + Prometheus query).

## Architecture

```mermaid
flowchart LR
  subgraph dev[Developer]
    git[Git push to Gitea]
  end

  subgraph cluster[k3d cluster]
    gitea[(Gitea)]
    argo[ArgoCD]
    gate[[PreSync Job<br/>error-budget gate]]
    app[checkout-api]
    load[hey load generator]
    prom[(Prometheus)]
    am[Alertmanager]
    graf[Grafana]
    hook[Webhook receiver]
    slo[[Sloth-generated<br/>PrometheusRule]]
  end

  git --> gitea
  gitea --> argo
  argo -->|PreSync| gate
  gate -->|PromQL: increase 5xx / increase all| prom
  gate -->|block on budget < 25%| argo
  argo -->|sync| app
  load --> app
  prom -->|scrape| app
  slo --> prom
  prom -->|burn-rate alerts| am
  am -->|webhook| hook
  prom --> graf
```

Request path: `hey` -> checkout-api -> Prometheus (ServiceMonitor, 15s).
Delivery path: git push -> ArgoCD -> PreSync gate -> (pass) apply manifests /
(fail) abort with the running version untouched.

## Prerequisites

- Windows 11 with WSL2 (Ubuntu) and Docker Desktop, or any Linux host with Docker.
- 8 GB RAM minimum for the k3d nodes; ~16 GB recommended. This run used ~5.4 GB peak
  for the whole cluster (sampled, see `results/summary.json`).
- Tools: `docker`, `k3d` v5.9.0, `kubectl`, `helm` 3.x, `sloth` v0.16.0, `hey`,
  `python3`, `curl`, `jq`. `make doctor` checks all of them and the required ports.

Run everything from a bash shell (WSL). On this machine the repo lives on `D:` and is
reached from WSL as `/mnt/d/...`; the k3d host ports are deliberately in the 1xxxx
range because 3000/8080 were already taken.

## Quick start

```bash
cp .env.example .env          # optional: change passwords
make up                       # cluster + monitoring + ArgoCD + Gitea + images + app
make demo                     # runs scenarios a-d, writes evidence, renders charts
```

Endpoints after `make up`:

| Component | URL |
|---|---|
| checkout-api | http://localhost:18080 |
| Prometheus | http://localhost:19090 |
| Alertmanager | http://localhost:19093 |
| Grafana | http://localhost:13000 (admin / `GRAFANA_PASSWORD`) |
| ArgoCD | http://localhost:18082 |
| Gitea | http://localhost:13300 |

`make status` prints nodes, pods, the current budget, firing alerts and the last gate
decisions. `make clean` deletes the cluster but keeps `results/`; `make clean-all`
removes the evidence too.

## What the demo proves

| Scenario | Trigger | Expected | Verified by |
|---|---|---|---|
| a_healthy_deploy | budget healthy, push image 1.1.0 | sync succeeds, Deployment rolls to 1.1.0 | ArgoCD CLI exit 0, `kubectl` image, app health |
| b_fast_burn_alert | inject 100% 5xx via admin API | fast-burn alert fires in Prometheus and reaches the webhook | `/api/v1/alerts`, receiver `/alerts/flat` |
| c_deploy_blocked | push 1.2.0 while budget < 0 | PreSync gate exits 2, sync fails, image stays 1.1.0 | ArgoCD phase, gate JSON verdict, Deployment image |
| d_recovery_deploy | stop errors, wait for the window to drain | gate passes again and 1.3.0 deploys | measured recovery time from polling |

Every scenario writes `results/raw/scenario-*.json`; the table in
`results/summary.md` is generated from those files, never hand-written.

## Measured results

From `results/summary.json` of the recorded run on 2026-11-18 (WSL2, 20 CPUs, 31.2 GB
visible, peak sampled cluster memory 5,413.8 MB):

| Scenario | Expected | Actual | Result | Duration |
|---|---|---|---|---|
| a_healthy_deploy | sync succeeds, image 1.1.0 running | `sync_rc=0`, image `1.1.0`, ArgoCD health `Healthy` | PASS | 52.5s |
| b_fast_burn_alert | fast-burn alert fires and reaches the webhook | Prometheus fired 40s after injection, webhook delivered, 5m error ratio 0.28 (0.35 observed) | PASS | 40.0s |
| c_deploy_blocked | sync fails, image unchanged | `sync_rc=1`, PreSync phase `Failed`, gate verdict `block` at **-43,367%** remaining budget, image stayed `1.1.0` | PASS | 31.2s |
| d_recovery_deploy | gate passes again, 1.3.0 deploys | gate passed **308s** after errors stopped, `sync_rc=0`, image `1.3.0`, health `Healthy` | PASS | 347.0s |

Totals: 4/4 scenarios, 470.8s (~7.9 minutes) for the scenario suite.

Key timings (measured by polling, not by fixed sleeps):

- 5xx injection -> Prometheus alert firing: **40s** (scrape 15s + rule eval 15s + the
  alert's short window); Alertmanager -> webhook: within the same minute.
- errors stopped -> gate passes again: **308s**, i.e. the 5-minute gate window plus
  scrape/eval slack. This number is a property of the configured window.
- healthy deploy end to end (publish -> sync -> PreSync gate -> rollout -> Healthy): **52.5s**.

Tooling: k3d v5.9.0, k3s v1.32.9, helm v3.16.4, sloth v0.16.0, docker 29.9.3,
kubectl v1.36.1, python 3.12.12, hey 0.1.5.

A note on one field: Sloth's `slo:period_error_budget_remaining:ratio` returns `NaN`
until the 30-day period has enough history, so it is recorded as `null` in the evidence.
The gate never uses that metric - it computes the window budget from raw counters.

## How the pieces fit

- **SLIs** (`manifests/slo/slos.yaml`): availability = non-5xx `/work` responses;
  latency = requests faster than 300ms. Both request-based, 30-day window.
- **Burn-rate rules** (`manifests/slo/prometheusrule.yaml`): generated by
  `sloth generate`, committed for review. 14.4x over 1h/5m, 6x over 6h/30m, 3x over
  1d/2h, 1x over 3d/6h.
- **Gate** (`src/gatekeeper/gate.py`): stdlib-only Python. Queries
  `increase(http_requests_total{code=~"5.."})` / `increase(http_requests_total)` over
  the configured window, converts to budget remaining, exits 0 (pass), 2 (block),
  3 (insufficient data + block policy) or 1 (error). In ArgoCD a non-zero exit fails
  the PreSync phase, so nothing is applied.
- **Alerting path** (`manifests/monitoring/values.yaml`): Prometheus -> Alertmanager
  route (`severity=critical` -> webhook) -> local receiver that stores every payload
  as JSONL for evidence.
- **GitOps source** (in-cluster Gitea): ArgoCD clones `sre/slo-demo`; the demo pushes
  a new image tag and syncs, so "deploy" is a real commit, not a kubectl apply.

Math is documented in [`docs/BURN_RATE_MATH.md`](docs/BURN_RATE_MATH.md); the policy
(thresholds, release rules, escalation) in [`docs/SLO_POLICY.md`](docs/SLO_POLICY.md).

## Design trade-offs

- **Sloth over Pyrra.** Pyrra scales its alert windows from a 28-day reference, so a
  30-day SLO yields ~25h/4h windows and 14/7 factors, not 1h/5m at 14.4x. Sloth emits
  the canonical tiers exactly. Details in [ADR-0001](docs/adr/0001-sloth-over-pyrra.md).
- **PreSync hook over CI check or Rollouts analysis.** The gate uses the same
  in-cluster Prometheus as paging, with no exported credentials, and a failed gate
  applies nothing. It evaluates the past, not the candidate build - see
  [ADR-0002](docs/adr/0002-presync-hook-gate.md).
- **Compressed gate window in the demo.** The SLO keeps its 30-day window; the gate is
  evaluated over 5 minutes so budget exhaustion and recovery are observable within a
  demo. This is explicit configuration, not simulated data - see
  [ADR-0003](docs/adr/0003-compressed-gate-window.md).
- **k3s 1.32 pin.** Docker Desktop's WSL2 backend exposes cgroup v1 and k3s 1.35
  refuses to start on it; 1.32.x is the newest line that works. See
  [ADR-0004](docs/adr/0004-local-platform-choices.md).
- **Fail-open on insufficient data.** A service with no traffic cannot have a budget;
  blocking every deploy to a brand-new service would be worse. The policy is explicit
  (`INSUFFICIENT_DATA_POLICY`) and reported in the verdict.

## Mapping to a cloud production setup

| This POC | AWS | GCP | Azure |
|---|---|---|---|
| k3d | EKS | GKE | AKS |
| self-managed Prometheus | Amazon Managed Service for Prometheus | Google Managed Prometheus | Azure Monitor managed Prometheus |
| Sloth `PrometheusRule` | AMP rule groups (same PromQL) | GMP rules | Azure Prometheus rules |
| Alertmanager | Managed Grafana / SNS via Alertmanager | Alertmanager (GMP) | Azure Monitor action groups |
| Grafana | Amazon Managed Grafana | Grafana (self-hosted or Cloud) | Azure Managed Grafana |
| in-cluster Gitea | GitHub / CodeCommit | GitHub / Cloud Source | GitHub / Azure Repos |
| NodePort | ALB + Ingress | GCLB + Ingress | App Gateway + Ingress |
| PreSync gate | same Job (IRSA if it calls AMP's query API) | same Job (Workload Identity) | same Job (Workload Identity) |

The gate is just a PromQL client plus a policy, so it does not change across clouds.

## Limitations

- Single replica, `hey` traffic, 5-minute gate window: this is a POC, not a load test.
- The four burn tiers are the only alerting; there is no per-route or per-tenant SLO.
- The demo images for tags 1.1.0/1.2.0/1.3.0 are the same code re-tagged; only the
  image reference changes, which is what triggers the rollout.
- Grafana dashboard rendering to PNG is not automated here; the dashboard JSON is
  provisioned and captured in `results/dashboards/`.
- `make demo` takes ~15 minutes because it waits for a real alert and a real window
  drain instead of sleeping for a fixed time.
- The latency SLO is generated and scraping-verified, but the demo scenarios only
  exercise availability. See `docs/RUNBOOK.md` for the latency check.
- `make clean` deletes the cluster; clearing `results/` is a documented manual step
  because the local safety policy blocks scripts that perform recursive deletion.
- `make test` reuses the scenario engine with assertions; the recorded run above was
  produced by `make demo`, which applies the same assertions and exits non-zero on a
  deviation. The unit suite (19 tests) was run separately and passes.

## Repository layout

```
Makefile                 up / demo / test / report / clean / clean-all
scripts/                 install, demo engine, summarizer (bash + python)
manifests/
  monitoring/            kube-prometheus-stack values + Grafana dashboard
  slo/                   Sloth SLO definitions + generated PrometheusRule
  gatekeeper/            PreSync Job
  app/                   Deployment, Service, ServiceMonitor
  argocd/                Application + values
  gitea/                 values
src/
  service/               controllable checkout-api (prometheus_client)
  gatekeeper/            error-budget gate (stdlib only)
  receiver/              Alertmanager webhook + gate audit receiver
tests/unit/              pytest for service and gate
docs/                    ADRs, runbook, SLO policy, burn-rate math, interview Q&A
results/                 evidence generated by demo/test/report
```

## Evidence

`make demo` and `make test` write to `results/`:

- `summary.md`, `summary.json` - scenarios, verdicts, timings, versions, host
- `logs/` - per-scenario ArgoCD output, gate logs, cluster snapshots
- `metrics/` - burn-rate and recovery CSVs sampled during the run
- `charts/` - PNGs generated by `make report`
- `dashboards/` - Grafana dashboard JSON
- `diagrams/` - Mermaid sources (and SVG if `mmdc` is installed)

## Cleanup

```bash
make clean        # delete the k3d cluster and images, keep results/
make clean-all    # also delete results/
```

## License

MIT - see [LICENSE](LICENSE).
