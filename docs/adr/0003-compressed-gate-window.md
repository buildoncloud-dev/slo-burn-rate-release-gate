# ADR-0003: Evaluate the gate over a compressed window in the demo

- Status: accepted (POC-only)
- Date: 2026-11-18

## Context

The SLOs use a 30-day window. A demo that waits 30 days to exhaust 0.1% of the
error budget cannot be run in CI, and even a full 30-day window with 5 minutes of
observed traffic would show a budget consumption of ~0.0001% - the gate would never
block.

The budget math itself, however, only needs "errors observed / errors allowed in
the evaluation window". With a 5-minute window and 99.9% objective, ~1,500 requests
at 30 rps allow 1.5 errors; a one-minute 5xx burst at 30 rps injects 30 errors,
i.e. 20x the window budget. That reproduces the blocked-deploy behaviour in
minutes and with real data.

## Decision

The gate takes `--window` (default `5m` in the demo manifests) and
`--objective` (0.999). The alerting rules stay on the real 30-day SLO. The demo
window is declared in `manifests/gatekeeper/job.yaml` next to a comment, and in
`.env.example`.

Recovery scenario (d) waits for the 5m window to drain, so its duration is a
property of the configured window, not a sleep.

## Consequences

- Demo scenarios reproduce the production decision logic without simulated data.
- The gate threshold and window are explicit configuration, not hidden demo magic.
- In production the same Job runs with `SLO_WINDOW=30d`; then the gate is a
  budget-exhaustion brake, while the burn-rate alerts handle fast incidents.
- Risk: someone copies the manifest with `5m` into production. Mitigation: the
  comment and this ADR; a future hardening step is to reject windows shorter than
  the SLO period when `ENV=prod`.
