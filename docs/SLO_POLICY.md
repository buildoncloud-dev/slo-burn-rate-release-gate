# SLO policy - checkout-api

Owner: SRE (platform), with the checkout service team as consumer.
Last review: 2026-11-18. Next review: quarterly, or after any incident that
exhausts more than 50% of the budget.

## 1. Scope

`checkout-api` serves `GET /work`. It is the only endpoint covered by these SLOs;
health, admin and metrics endpoints are excluded (they are not user journeys and
their failures must not consume the budget).

## 2. Service level objectives

| SLO | SLI | Objective | Window | Rationale |
|---|---|---|---|---|
| Availability | non-5xx responses / all responses on `/work` | 99.9% | 30d | 43 minutes of monthly failure is the most the checkout funnel tolerates without revenue impact |
| Latency | responses faster than 300ms / all responses on `/work` | 99% | 30d | above 300ms the cart abandonment rate rises measurably |

Both are *request-based*, not time-based: a single replica failing 100% of its
traffic consumes budget proportionally to the traffic it served.

## 3. Error budget

- Budget = `1 - objective` of the requests in the window.
- The budget is shared by the whole service, not per team or per release.
- Budget consumption is reported by the Sloth recording rules:
  `slo:period_error_budget_remaining:ratio` and `slo:current_burn_rate:ratio`.

## 4. Release policy

| Budget remaining | Policy |
|---|---|
| > 50% | normal delivery cadence |
| 25% - 50% | ship only changes with rollback plans; no risky migrations |
| < 25% | **ArgoCD PreSync gate blocks syncs**; only reliability fixes are allowed |

The gate is enforced by `manifests/gatekeeper/job.yaml` in every ArgoCD sync, so a
manual `kubectl apply` is the only way around it - and that is an explicit,
auditable exception, not a normal path.

## 5. Alerting policy

- **page** (severity `critical`): 14.4x and 6x burn tiers. Somebody is woken up.
- **ticket** (severity `warning`): 3x and 1x tiers. Handled in business hours.
- Alertmanager routes both to the local webhook receiver in the POC; in production
  the `critical` receiver would be a paging provider and `warning` a ticket queue.
- Every alert carries `sloth_slo`, `sloth_service`, `severity`, `short`, `long` and
  `runbook_url` labels/annotations, so the responder never has to guess which SLO
  and which window fired.

## 6. Exclusions and known limits

- Planned maintenance is **not** excluded; if it breaks users it costs budget.
- The latency SLO measures server-side duration only (as observed by the service),
  not client-side or network latency.
- The 30-day window is calendar-based, not rolling-per-release.
- The gate uses a compressed window in this POC; see ADR-0003.

## 7. Review triggers

- An incident burning more than 50% of the budget.
- A change to the request mix that invalidates the 300ms threshold.
- Two consecutive months above 99.95% availability (SLO may be too lax) or below
  99.9% (the service needs investment, not a looser SLO).
