# ADR-0001: Generate burn-rate rules with Sloth, not Pyrra

- Status: accepted
- Date: 2026-11-18

## Context

The requirement is a 30-day SLO with the canonical multi-window, multi-burn-rate
alert set: 14.4x over 1h/5m, 6x over 6h/30m, 3x over 1d/2h, 1x over 3d/6h.
Both Pyrra (v0.8+) and Sloth are acceptable tools.

Pyrra's operator derives its alert windows from the SLO window by scaling a 28-day
reference (`slo/rules.go`, `Windows()`): `Long = window/(28*24)`, `Short = window/(28*24*12)`,
with factors 14/7/2/1. With `window: 30d` that produces long/short windows of
25h43m/4h17m and 9257m/771m, not 1h/5m and 6h/30m, and factors of 14/7 instead of
14.4/6. Pyrra v0.10 also changed the CRD to `spec.target` as a percentage string
and has no per-SLO custom window override.

Sloth generates exactly the canonical tiers for `objective: 99.9` and
`window: 30d` (verified against `sloth v0.16.0` output in
`manifests/slo/prometheusrule.yaml`): 14.4x(5m,1h), 6x(30m,6h), 3x(2h,1d), 1x(6h,3d).

## Decision

Use Sloth as a build-time generator: `sloth generate` renders a single
`PrometheusRule` that is committed to the repo and applied by
`scripts/install-monitoring.sh`. Alerts are evaluated by the Prometheus Operator.

## Consequences

- The generated rule file is reviewable in git and diffable when the SLO changes.
- No operator/CRD lifecycle to manage; the trade-off is no Pyrra UI and no
  dynamic SLO CRs.
- Anything that needs a different window/factor scheme must change Sloth's
  generated output explicitly rather than relying on hidden defaults.
- If the team later adopts Pyrra for its UI, the alert thresholds will change;
  that must be treated as an SLO change, not a refactor.
