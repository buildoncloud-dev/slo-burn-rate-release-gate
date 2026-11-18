#!/usr/bin/env bash
# Create the k3d cluster (idempotent) and wait for both nodes.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd docker k3d kubectl
ensure_dirs

if cluster_exists; then
  log "cluster ${CLUSTER_NAME} already exists"
else
  for port in "${APP_HOST_PORT}" "${PROMETHEUS_HOST_PORT}" "${ALERTMANAGER_HOST_PORT}" \
              "${GRAFANA_HOST_PORT}" "${RECEIVER_HOST_PORT}" "${ARGOCD_HOST_PORT}" "${GITEA_HOST_PORT}"; do
    free_port_check "${port}"
  done

  log "creating k3d cluster ${CLUSTER_NAME} with k3s ${K3S_VERSION}"
  k3d cluster create "${CLUSTER_NAME}" --agents 1 \
    --image "rancher/k3s:${K3S_VERSION}" \
    --k3s-arg '--disable=traefik@server:0' \
    --port "${APP_HOST_PORT}:30080@server:0" \
    --port "${PROMETHEUS_HOST_PORT}:30090@server:0" \
    --port "${ALERTMANAGER_HOST_PORT}:30093@server:0" \
    --port "${GRAFANA_HOST_PORT}:30300@server:0" \
    --port "${ARGOCD_HOST_PORT}:30082@server:0" \
    --port "${GITEA_HOST_PORT}:30330@server:0" \
    --port "${RECEIVER_HOST_PORT}:30081@server:0" \
    --wait 2>&1 | sed 's/^/  /'
fi

log "waiting for nodes to become Ready"
kubectl wait --for=condition=Ready nodes --all --timeout=180s >/dev/null
kubectl get nodes -o wide | sed 's/^/  /'
