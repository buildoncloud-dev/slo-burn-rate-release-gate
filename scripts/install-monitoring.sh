#!/usr/bin/env bash
# Install kube-prometheus-stack, generate the Sloth SLO rules and load the dashboard.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd helm kubectl sloth yq
require_cluster
ensure_dirs

log "helm repo (prometheus-community)"
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update prometheus-community >/dev/null 2>&1 || true

log "installing kube-prometheus-stack ${KUBE_PROMETHEUS_STACK_VERSION}"
if ! helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --version "${KUBE_PROMETHEUS_STACK_VERSION}" \
  --namespace "${MONITORING_NAMESPACE}" --create-namespace \
  -f "${REPO_ROOT}/manifests/monitoring/values.yaml" \
  --set grafana.adminPassword="${GRAFANA_PASSWORD}" \
  --timeout 15m > "${LOG_DIR}/helm-kube-prometheus-stack.log" 2>&1; then
  tail -30 "${LOG_DIR}/helm-kube-prometheus-stack.log" >&2
  die "kube-prometheus-stack install failed (full log: ${LOG_DIR}/helm-kube-prometheus-stack.log)"
fi
grep -E 'STATUS|NAMESPACE|REVISION' "${LOG_DIR}/helm-kube-prometheus-stack.log" | sed 's/^/  /' || true

log "waiting for Monitoring CRDs"
for crd in prometheuses.monitoring.coreos.com alertmanagers.monitoring.coreos.com \
           servicemonitors.monitoring.coreos.com prometheusrules.monitoring.coreos.com; do
  wait_for_crd "${crd}" 180
done

log "generating Sloth rules for ${SLOTH_VERSION}"
sloth generate -i "${REPO_ROOT}/manifests/slo/slos.yaml" -o "${BUILD_DIR}/slos.generated.yaml" 2>&1 | grep -v 'PSI metrics' | sed 's/^/  /' || true
yq eval '{
  "apiVersion": "monitoring.coreos.com/v1",
  "kind": "PrometheusRule",
  "metadata": {
    "name": "slo-checkout-api",
    "namespace": "monitoring",
    "labels": {"release": "kube-prometheus-stack", "role": "alert-rules", "app.kubernetes.io/part-of": "slo-burn-rate-release-gate"}
  },
  "spec": {"groups": .groups}
}' "${BUILD_DIR}/slos.generated.yaml" > "${REPO_ROOT}/manifests/slo/prometheusrule.yaml"

log "applying SLO PrometheusRule"
kubectl apply -f "${REPO_ROOT}/manifests/slo/prometheusrule.yaml" | sed 's/^/  /'

log "applying Grafana dashboard ConfigMap"
kubectl create configmap slo-gate-dashboard -n "${MONITORING_NAMESPACE}" \
  --from-file=dashboard.json="${REPO_ROOT}/manifests/observability/dashboard.json" \
  --dry-run=client -o yaml \
  | kubectl label --local -f - grafana_dashboard=1 -o yaml \
  | kubectl apply -f - | sed 's/^/  /'

log "waiting for Prometheus, Alertmanager and Grafana (image pulls can take a few minutes)"
kubectl -n "${MONITORING_NAMESPACE}" rollout status statefulset/prometheus-kube-prometheus-stack-prometheus --timeout=600s | sed 's/^/  /'
kubectl -n "${MONITORING_NAMESPACE}" rollout status statefulset/alertmanager-kube-prometheus-stack-alertmanager --timeout=600s | sed 's/^/  /'
kubectl -n "${MONITORING_NAMESPACE}" rollout status deployment/kube-prometheus-stack-grafana --timeout=600s | sed 's/^/  /'

log "Prometheus reachable on http://localhost:${PROMETHEUS_HOST_PORT}"
log "Grafana reachable on http://localhost:${GRAFANA_HOST_PORT} (admin / configured password)"
