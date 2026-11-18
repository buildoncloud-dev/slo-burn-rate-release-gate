#!/usr/bin/env bash
# Publish the GitOps payload (app manifests + PreSync gate Job) to Gitea.
# Usage: publish-gitops.sh <image-tag> [commit-message]
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

require_cmd git
tag="${1:-${APP_IMAGE_TAG}}"
message="${2:-deploy checkout-api:${tag}}"

workdir="$(mktemp -d "${TMPDIR:-/tmp}/slo-gitops-XXXXXX")"
log "cloning ${GITEA_REPO_URL}" >&2
git clone --quiet "$(gitea_credential_url)" "${workdir}" >&2

mkdir -p "${workdir}/deploy"
cp "${REPO_ROOT}"/manifests/app/*.yaml "${workdir}/deploy/"
cp "${REPO_ROOT}/manifests/gatekeeper/job.yaml" "${workdir}/deploy/gatekeeper-job.yaml"
sed -i "s#image: slo-gate/checkout-api:.*#image: slo-gate/checkout-api:${tag}#" "${workdir}/deploy/deployment.yaml"

if [[ -z "$(git -C "${workdir}" status --porcelain)" ]]; then
  log "no gitops change for tag ${tag}; nothing to publish" >&2
  git -C "${workdir}" rev-parse HEAD
  exit 0
fi

git -C "${workdir}" -c user.name="slo-gate-bot" -c user.email="slo-gate-bot@example.invalid" \
  add -A >&2
git -C "${workdir}" -c user.name="slo-gate-bot" -c user.email="slo-gate-bot@example.invalid" \
  commit --quiet -m "${message} (image ${tag})" >&2
git -C "${workdir}" push --quiet origin HEAD:main >&2
git -C "${workdir}" rev-parse HEAD
