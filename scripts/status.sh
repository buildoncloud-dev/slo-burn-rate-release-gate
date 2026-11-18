#!/usr/bin/env bash
# One-screen status: cluster, SLO rules, alerts, gate decisions, ArgoCD app.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cluster

echo "== nodes =="
kubectl get nodes

echo ""
echo "== demo pods =="
kubectl -n "${DEMO_NAMESPACE}" get pods -o wide

echo ""
echo "== SLO custom resources =="
kubectl -n "${MONITORING_NAMESPACE}" get prometheusrules -l role=alert-rules 2>/dev/null || true

echo ""
echo "== ArgoCD application =="
kubectl -n "${ARGOCD_NAMESPACE}" get application checkout-api \
  -o custom-columns=NAME:.metadata.name,SYNC:.status.sync.status,HEALTH:.status.health.status 2>/dev/null || true

echo ""
echo "== error budget (5m window, objective 99.9%) =="
curl -sG "http://localhost:${PROMETHEUS_HOST_PORT}/api/v1/query" \
  --data-urlencode 'query=slo:period_error_budget_remaining:ratio{sloth_id="checkout-api-availability"}' \
  | jq -r '.data.result[0].value[1] // "no data"' 2>/dev/null || true

echo ""
echo "== firing SLO alerts =="
curl -sG "http://localhost:${PROMETHEUS_HOST_PORT}/api/v1/query" \
  --data-urlencode 'query=ALERTS{alertname=~"CheckoutApi.*",alertstate="firing"}' \
  | jq -r '.data.result[] | "\(.metric.alertname) severity=\(.metric.severity)"' 2>/dev/null || echo "none"

echo ""
echo "== gate decisions received =="
curl -s "http://localhost:${RECEIVER_HOST_PORT}/gate" | jq -r '.gates[-3:][] | "\(.received_at) \(.decision) \(.reason)"' 2>/dev/null || echo "none"
