#!/usr/bin/env bash
# Build the three demo images and import them into the k3d cluster.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd docker k3d
require_cluster

log "building ${APP_IMAGE}"
docker build -q -t "${APP_IMAGE}" "${REPO_ROOT}/src/service" >/dev/null
# The demo promotes several release tags. They carry identical code (this is a
# release-gate POC, not a feature pipeline) but they must exist in the cluster so
# the Deployment can actually roll out between scenarios.
for tag in ${DEMO_APP_TAGS}; do
  docker tag "${APP_IMAGE}" "${APP_IMAGE_REPO}:${tag}"
done

log "building ${GATE_IMAGE}"
docker build -q -t "${GATE_IMAGE}" "${REPO_ROOT}/src/gatekeeper" >/dev/null

log "building ${RECEIVER_IMAGE}"
docker build -q -t "${RECEIVER_IMAGE}" "${REPO_ROOT}/src/receiver" >/dev/null

log "importing images into k3d cluster ${CLUSTER_NAME}"
import_tags=()
for tag in ${DEMO_APP_TAGS}; do
  import_tags+=("${APP_IMAGE_REPO}:${tag}")
done
k3d image import -c "${CLUSTER_NAME}" "${import_tags[@]}" \
  "${GATE_IMAGE}" "${RECEIVER_IMAGE}" 2>&1 | sed 's/^/  /'

docker image inspect "${APP_IMAGE}" --format '{{.Id}} {{.Created}}' | sed 's/^/app image: /'
