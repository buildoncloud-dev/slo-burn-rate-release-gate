#!/usr/bin/env bash
# Install ArgoCD and wait for its API to serve.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd helm kubectl curl
require_cluster

log "helm repo (argo)"
helm repo add argo https://argoproj.github.io/argo-helm >/dev/null 2>&1 || true
helm repo update argo >/dev/null 2>&1 || true

log "installing argo-cd ${ARGOCD_CHART_VERSION}"
helm upgrade --install argocd argo/argo-cd \
  --version "${ARGOCD_CHART_VERSION}" \
  --namespace "${ARGOCD_NAMESPACE}" --create-namespace \
  -f "${REPO_ROOT}/manifests/argocd/values.yaml" \
  --timeout 10m --wait 2>&1 | grep -E 'STATUS|NAMESPACE|REVISION|Error' || true

log "waiting for argocd-server"
kubectl -n "${ARGOCD_NAMESPACE}" rollout status deployment/argocd-server --timeout=300s | sed 's/^/  /'

log "waiting for argocd API on ${ARGOCD_URL}"
for _ in $(seq 1 60); do
  if curl -fsS "${ARGOCD_URL}/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
curl -fsS "${ARGOCD_URL}/healthz" >/dev/null || die "ArgoCD API did not become healthy"

log "argocd admin password: kubectl -n ${ARGOCD_NAMESPACE} get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d"
