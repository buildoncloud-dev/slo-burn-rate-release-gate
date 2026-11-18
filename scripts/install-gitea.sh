#!/usr/bin/env bash
# Install the in-cluster Gitea used as the GitOps source (local GitHub substitute).
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd helm kubectl curl
require_cluster

log "helm repo (gitea)"
helm repo add gitea https://dl.gitea.com/charts/ >/dev/null 2>&1 || true
helm repo update gitea >/dev/null 2>&1 || true

log "installing gitea ${GITEA_CHART_VERSION}"
helm upgrade --install gitea gitea/gitea \
  --version "${GITEA_CHART_VERSION}" \
  --namespace "${GITEA_NAMESPACE}" --create-namespace \
  -f "${REPO_ROOT}/manifests/gitea/values.yaml" \
  --set gitea.admin.password="${GITEA_ADMIN_PASSWORD}" \
  --timeout 10m --wait 2>&1 | grep -E 'STATUS|NAMESPACE|REVISION|Error' || true

log "waiting for gitea"
kubectl -n "${GITEA_NAMESPACE}" rollout status deployment/gitea --timeout=300s | sed 's/^/  /'

log "waiting for gitea API on http://localhost:${GITEA_HOST_PORT}"
for _ in $(seq 1 90); do
  if curl -fsS "http://localhost:${GITEA_HOST_PORT}/api/v1/version" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
curl -fsS "http://localhost:${GITEA_HOST_PORT}/api/v1/version" >/dev/null || die "Gitea API did not become healthy"
log "gitea ready: $(curl -fsS "http://localhost:${GITEA_HOST_PORT}/api/v1/version")"
