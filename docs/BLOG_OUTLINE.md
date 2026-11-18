# Blog outline - "Blocking deploys with the error budget"

Working title: *Your SLO dashboard is not a control loop: enforcing error budgets in
GitOps*.

Target length: 1,800-2,200 words. Every number in the post must be copied from
`results/summary.json` of a real run, never hand-typed.

## 1. Hook (150 words)

- A team ships a bad release, the SLO burns 40% of the monthly budget in an hour, and
  the next three deploys go out anyway because "the SLO is just a dashboard".
- Thesis: an SLO becomes operational when two things exist - alerts that fire on burn
  rate, and a delivery gate that refuses to ship when the budget is gone.

## 2. The math, in one page (350 words)

- Budget: 0.1% of 30 days = 43.2 minutes.
- Burn rate = error ratio / budget ratio; the four canonical tiers and why 14.4x.
- Two windows per tier; detection time is bounded by the short window.
- Numbers from this repo: 30 rps, 9,000 requests per 5m window, 9 allowed errors,
  1,800 injected errors in 60s.
- Include the burn-rate chart from `results/charts/burn-rate.png`.

## 3. Architecture (300 words + diagram)

- k3d, kube-prometheus-stack, Sloth-generated rules, ArgoCD, in-cluster Gitea.
- One diagram: request path + delivery path (ArgoCD -> gate -> Prometheus).
- Call out why the gate is a PreSync hook, not a CI step (same Prometheus, no exported
  credentials, nothing applied on failure).

## 4. The gate (300 words + code)

- Walk through the PromQL: `increase(5xx)/increase(all)` over the window.
- Decision table: budget remaining vs threshold, `insufficient_data` policy,
  exit codes (0/2/3/1) and how ArgoCD interprets them.
- Show the JSON verdict the Job prints - it is the audit artefact.

## 5. Demo evidence (400 words)

- Scenario table straight from `results/summary.json`: expected, actual, PASS/FAIL,
  duration.
- Detection latency measured (trigger -> Prometheus alert -> webhook) and recovery
  time (errors stopped -> gate pass) - state that these come from data, not sleep
  timers.
- Screenshot/GIF: ArgoCD sync failed in PreSync with the gate log expanded.
- Grafana panel: burn rate crossing 14.4x and budget collapsing.

## 6. Production mapping (250 words)

- Managed Prometheus, Mimir ruler, Grafana; ArgoCD unchanged; Gitea -> GitHub.
- What changes: 30-day gate window, RBAC on direct applies, multi-SLO config,
  paging integration.
- What does not change: the PromQL and the decision logic.

## 7. Failure modes and honest limits (250 words)

- Metric gaps fail open by default; decide per service.
- PreSync evaluates the past, not the candidate build - pair with progressive delivery.
- A gate is not a security boundary.
- The demo compresses the window; ADR-0003 explains why that is honest.

## 8. Takeaway (100 words)

- Two artefacts turn an SLO into a control loop: generated burn-rate rules and a
  budget-aware delivery gate.
- Link to the repo, the run evidence, and the runbook.

## Assets to capture

- `results/charts/burn-rate.png`
- `results/charts/budget-recovery.png`
- `results/charts/scenario-durations.png`
- ArgoCD failed-sync screenshot
- Grafana dashboard screenshot (or `results/dashboards/slo-gate-overview.json` import)
