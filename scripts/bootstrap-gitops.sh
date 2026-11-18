#!/usr/bin/env bash
# Wire Gitea -> ArgoCD: create the repo, publish the payload, register credentials,
# and create the ArgoCD Application.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd kubectl curl git
require_cluster

GITEA_API="http://localhost:${GITEA_HOST_PORT}/api/v1"
auth=(-u "${GITEA_ADMIN_USER}:${GITEA_ADMIN_PASSWORD}")

log "ensuring gitea repository ${GITEA_ADMIN_USER}/slo-demo"
status="$(curl -s -o "${BUILD_DIR}/gitea-create-repo.json" -w '%{http_code}' \
  "${auth[@]}" -X POST "${GITEA_API}/user/repos" \
  -H 'Content-Type: application/json' \
  -d '{"name":"slo-demo","private":false,"auto_init":false,"default_branch":"main"}')"
case "${status}" in
  201) log "repository created" ;;
  409) log "repository already exists" ;;
  *)  die "gitea repo creation failed with HTTP ${status}: $(cat "${BUILD_DIR}/gitea-create-repo.json")" ;;
esac

log "ensuring argocd CLI"
ensure_argocd_cli >/dev/null

log "publishing initial gitops payload"
commit="$(bash "${REPO_ROOT}/scripts/publish-gitops.sh" "${APP_IMAGE_TAG}" "bootstrap gitops payload")"
log "gitops commit ${commit}"

log "registering gitea credentials with ArgoCD"
kubectl -n "${ARGOCD_NAMESPACE}" create secret generic gitea-repo \
  --from-literal=type=git \
  --from-literal=url="${GITEA_REPO_URL_INCLUSTER}" \
  --from-literal=username="${GITEA_ADMIN_USER}" \
  --from-literal=password="${GITEA_ADMIN_PASSWORD}" \
  --dry-run=client -o yaml \
  | kubectl label --local -f - argocd.argoproj.io/secret-type=repository -o yaml \
  | kubectl apply -f - | sed 's/^/  /'

log "creating ArgoCD Application"
kubectl apply -f "${REPO_ROOT}/manifests/argocd/application.yaml" | sed 's/^/  /'

log "waiting for ArgoCD to register the application"
for _ in $(seq 1 60); do
  if kubectl -n "${ARGOCD_NAMESPACE}" get application checkout-api \
      -o jsonpath='{.status.sync.status}' 2>/dev/null | grep -q .; then
    break
  fi
  sleep 2
done
kubectl -n "${ARGOCD_NAMESPACE}" get application checkout-api \
  -o custom-columns=NAME:.metadata.name,SYNC:.status.sync.status,HEALTH:.status.health.status | sed 's/^/  /'
