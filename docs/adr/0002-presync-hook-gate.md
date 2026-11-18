# ADR-0002: Enforce the error budget in an ArgoCD PreSync hook

- Status: accepted
- Date: 2026-11-18

## Context

Deployments must be blocked when the error budget is exhausted. Candidate
placements:

1. CI pipeline check before the image is published.
2. ArgoCD `PreSync` hook Job (runs before any application resource is applied).
3. Progressive delivery analysis (Argo Rollouts `AnalysisTemplate`), which pauses
   a rollout after it starts.
4. A Kubernetes admission policy (Kyverno/Gatekeeper) rejecting Deployment updates.

## Decision

Use a `PreSync` hook Job (`manifests/gatekeeper/job.yaml`) that queries Prometheus
and exits non-zero when the remaining budget is below the threshold.

## Consequences

- The gate runs inside the cluster, so it uses the same Prometheus, SLO queries and
  network path as production alerting; no external credentials in CI.
- ArgoCD records the failure in the Application history, and the previous ReplicaSet
  keeps serving traffic: nothing is applied when the gate fails.
- The decision is only as fresh as the metric data. A short window (minutes) can
  miss slow burns; the 30-day SLO and the burn-rate alerts remain the source of
  truth, the gate is a blunt release brake.
- Rollouts-based analysis would catch a *new* version degrading the SLO, which this
  gate cannot: PreSync evaluates the past, not the candidate build. The two are
  complementary; see ADR-0004 for why this POC stops at the gate.
- A PreSync hook adds latency to every sync (one Job + one Prometheus query,
  ~5-15s in this environment). That is acceptable for a release gate.
