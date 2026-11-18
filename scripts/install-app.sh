#!/usr/bin/env bash
# Deploy the pieces that live outside ArgoCD: namespace, admin secret, webhook receiver.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd kubectl
require_cluster

log "namespace ${DEMO_NAMESPACE}"
kubectl create namespace "${DEMO_NAMESPACE}" --dry-run=client -o yaml | kubectl apply -f - >/dev/null

log "admin token secret"
kubectl -n "${DEMO_NAMESPACE}" create secret generic checkout-api-admin \
  --from-literal=token="${ADMIN_TOKEN}" \
  --dry-run=client -o yaml | kubectl apply -f - | sed 's/^/  /'

log "alert receiver"
kubectl apply -f "${REPO_ROOT}/manifests/observability/alert-receiver.yaml" | sed 's/^/  /'
kubectl -n "${DEMO_NAMESPACE}" rollout status deployment/alert-receiver --timeout=180s | sed 's/^/  /'
