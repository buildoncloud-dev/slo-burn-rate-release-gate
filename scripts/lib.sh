#!/usr/bin/env bash
# Shared bash helpers. Every script sources this file.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
RESULTS_DIR="${REPO_ROOT}/results"
RAW_DIR="${RESULTS_DIR}/raw"
LOG_DIR="${RESULTS_DIR}/logs"
METRICS_DIR="${RESULTS_DIR}/metrics"
BUILD_DIR="${REPO_ROOT}/.build"

# shellcheck source=scripts/versions.sh
source "${SCRIPT_DIR}/versions.sh"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

GRAFANA_PASSWORD="${GRAFANA_PASSWORD:-slo-gate-grafana}"
GITEA_ADMIN_USER="${GITEA_ADMIN_USER:-sre}"
GITEA_ADMIN_PASSWORD="${GITEA_ADMIN_PASSWORD:-slo-gate-gitea-admin}"
ADMIN_TOKEN="${ADMIN_TOKEN:-slo-gate-admin-token}"
GATE_WINDOW="${GATE_WINDOW:-5m}"
GATE_MIN_REMAINING_PERCENT="${GATE_MIN_REMAINING_PERCENT:-25}"
APP_IMAGE="${APP_IMAGE_REPO}:${APP_IMAGE_TAG}"
GATE_IMAGE="${GATE_IMAGE_REPO}:${GATE_IMAGE_TAG}"
RECEIVER_IMAGE="${RECEIVER_IMAGE_REPO}:${RECEIVER_IMAGE_TAG}"

log()  { printf '[%s] %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
warn() { printf '[%s] WARN: %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2; }
die()  { printf '[%s] ERROR: %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2; exit 1; }

require_cmd() {
  local missing=0
  for cmd in "$@"; do
    if ! command -v "${cmd}" >/dev/null 2>&1; then
      printf 'missing prerequisite: %s\n' "${cmd}" >&2
      missing=1
    fi
  done
  [[ "${missing}" -eq 0 ]] || die "install the missing tools (see README prerequisites)"
}

ensure_dirs() {
  mkdir -p "${RESULTS_DIR}" "${RAW_DIR}" "${LOG_DIR}" "${METRICS_DIR}" \
           "${RESULTS_DIR}/charts" "${RESULTS_DIR}/dashboards" \
           "${RESULTS_DIR}/diagrams" "${RESULTS_DIR}/terminal" "${BUILD_DIR}"
}

save_log() { # save_log <name> ; reads stdin
  local name="$1"
  ensure_dirs
  tee "${LOG_DIR}/${name}.log"
}

cluster_exists() {
  k3d cluster list 2>/dev/null | awk 'NR>1 {print $1}' | grep -qx "${CLUSTER_NAME}"
}

require_cluster() {
  cluster_exists || die "cluster ${CLUSTER_NAME} does not exist: run 'make up' first"
}

kubectl_wait() { # kubectl_wait <namespace> <selector> <timeout>
  kubectl -n "$1" wait --for=condition=Available --timeout="$3" "$2" >/dev/null
}

wait_for_crd() { # wait_for_crd <crd-name> <timeout-seconds>
  local crd="$1" timeout="${2:-120}" waited=0
  until kubectl get crd "${crd}" >/dev/null 2>&1; do
    [[ "${waited}" -ge "${timeout}" ]] && die "CRD ${crd} did not appear within ${timeout}s"
    sleep 3
    waited=$((waited + 3))
  done
}

free_port_check() {
  local port="$1"
  if ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":${port}$"; then
    die "host port ${port} is already in use; stop the conflicting process or change the port in scripts/versions.sh"
  fi
}

redact_stream() {
  sed -E \
    -e 's#(password|token|secret)([=:][[:space:]]*)[^,[:space:]]+#\1\2REDACTED#gI' \
    -e 's#/mnt/[a-z]/[^ ]*#<path>#g' \
    -e "s#${HOME}#<home>#g"
}

GITEA_ADMIN_USER="${GITEA_ADMIN_USER:-sre}"
GITEA_REPO_URL="http://localhost:${GITEA_HOST_PORT}/${GITEA_ADMIN_USER}/slo-demo.git"
GITEA_REPO_URL_INCLUSTER="http://gitea-http.gitea.svc.cluster.local:3000/${GITEA_ADMIN_USER}/slo-demo.git"
ARGOCD_URL="http://localhost:${ARGOCD_HOST_PORT}"

gitea_credential_url() {
  printf 'http://%s:%s@localhost:%s/%s/slo-demo.git' \
    "${GITEA_ADMIN_USER}" "${GITEA_ADMIN_PASSWORD}" "${GITEA_HOST_PORT}" "${GITEA_ADMIN_USER}"
}

ensure_argocd_cli() {
  local bin="${BUILD_DIR}/bin/argocd"
  if [[ ! -x "${bin}" ]]; then
    log "downloading argocd CLI ${ARGOCD_CLI_VERSION}" >&2
    mkdir -p "$(dirname "${bin}")"
    curl -sSL -o "${bin}" \
      "https://github.com/argoproj/argo-cd/releases/download/${ARGOCD_CLI_VERSION}/argocd-linux-amd64"
    chmod 0755 "${bin}"
  fi
  printf '%s' "${bin}"
}

argocd_login() {
  local cli password
  cli="$(ensure_argocd_cli)"
  password="$(kubectl -n "${ARGOCD_NAMESPACE}" get secret argocd-initial-admin-secret \
    -o jsonpath='{.data.password}' | base64 -d)"
  "${cli}" login "localhost:${ARGOCD_HOST_PORT}" --plaintext --username admin \
    --password "${password}" >/dev/null
  printf '%s' "${cli}"
}
