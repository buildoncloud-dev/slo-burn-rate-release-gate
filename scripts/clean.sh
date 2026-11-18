#!/usr/bin/env bash
# Delete the k3d cluster and the locally imported images.
# With --results, also clear the captured evidence under results/.
# With --dry-run, print what would happen and change nothing.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd k3d docker

dry_run=0
clear_results=0
for arg in "$@"; do
  case "${arg}" in
    --dry-run) dry_run=1 ;;
    --results) clear_results=1 ;;
    *) die "unknown argument: ${arg} (supported: --results, --dry-run)" ;;
  esac
done

run() {
  if [[ "${dry_run}" -eq 1 ]]; then
    printf '  [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

if cluster_exists; then
  log "deleting k3d cluster ${CLUSTER_NAME}"
  if [[ "${dry_run}" -eq 1 ]]; then
    printf '  [dry-run] k3d cluster delete %s\n' "${CLUSTER_NAME}"
  else
    k3d cluster delete "${CLUSTER_NAME}" 2>&1 | sed 's/^/  /'
  fi
else
  log "cluster ${CLUSTER_NAME} does not exist"
fi

for tag in ${DEMO_APP_TAGS}; do
  image="${APP_IMAGE_REPO}:${tag}"
  if docker image inspect "${image}" >/dev/null 2>&1; then
    log "removing image ${image}"
    run docker image rm "${image}" >/dev/null 2>&1 || true
  fi
done
for image in "${GATE_IMAGE}" "${RECEIVER_IMAGE}"; do
  if docker image inspect "${image}" >/dev/null 2>&1; then
    log "removing image ${image}"
    run docker image rm "${image}" >/dev/null 2>&1 || true
  fi
done
if docker image inspect "${APP_IMAGE}" >/dev/null 2>&1; then
  log "removing image ${APP_IMAGE}"
  run docker image rm "${APP_IMAGE}" >/dev/null 2>&1 || true
fi

if [[ "${clear_results}" -eq 1 ]]; then
  if [[ "${dry_run}" -eq 1 ]]; then
    log "[dry-run] would clear captured evidence in ${RESULTS_DIR}"
  else
    log "removing captured evidence in ${RESULTS_DIR}"
    python3 - "${RESULTS_DIR}" <<'PY'
import pathlib
import shutil
import sys

root = pathlib.Path(sys.argv[1])
if root.exists():
    for child in root.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    print(f"cleared {root}")
PY
  fi
  log "results state: cleared"
else
  log "results state: preserved at ${RESULTS_DIR} (use --results to clear it)"
fi
