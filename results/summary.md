# SLO burn-rate release gate - run summary

- Run started: 2026-11-18T10:57:30Z
- Run finished: 2026-11-18T11:05:51Z
- Result: **4/4 scenarios passed**
- Host: 20 CPUs, 31.2 GB RAM, peak sampled cluster memory 5413.8 MB

| Scenario | Expected | Actual | Result | Duration (s) |
|---|---|---|---|---|
| a_healthy_deploy | a deploy passes while the SLO is healthy | sync_rc=0 image=slo-gate/checkout-api:1.1.0 health=Healthy | PASS | 52.5 |
| b_fast_burn_alert | a 5xx injection burns the budget and pages | prometheus fired=True after 40s; alertmanager->receiver delivered=True after 0s; 5m error ratio=0.27753365346430164; observed error ratio=0.3539360616724052; budget remaining ratio=nan | PASS | 40.0 |
| c_deploy_blocked | a deploy is blocked while the budget is exhausted | sync_rc=1 phase=Failed image_before=slo-gate/checkout-api:1.1.0 image_after=slo-gate/checkout-api:1.1.0 gate_blocks=1 | PASS | 31.2 |
| d_recovery_deploy | budget recovers and the deploy passes | sync_rc=0 image=slo-gate/checkout-api:1.3.0 health=Healthy budget_remaining=100.0% | PASS | 347.0 |

## Timings (measured, not estimated)

| Scenario | Trigger -> outcome | Measured |
|---|---|---|
| b_fast_burn_alert | trigger -> Prometheus alert firing | 40s |
| b_fast_burn_alert | trigger -> webhook delivery | 40s |
| d_recovery_deploy | errors stopped -> gate pass | 308s |

## Versions

- k3d: `v5.9.0`
- kubectl: `v1.36.1`
- helm: `v3.16.4+g7877b45`
- sloth: `v0.16.0`
- docker: `29.9.3`
- hey: `0.1.5`
- python: `3.12.12`
- kubelet: `v1.32.9+k3s1`

> Diagram PNG rendering was skipped: `mmdc` (mermaid-cli) is not installed. Mermaid sources are in `results/diagrams/` and render on GitHub.
