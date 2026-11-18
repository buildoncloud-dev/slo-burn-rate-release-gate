#!/usr/bin/env bash
# Prerequisite checks. Fails fast with an actionable message.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

failures=0
check() {
  local name="$1" hint="$2"
  if command -v "${name}" >/dev/null 2>&1; then
    printf '  ok   %-10s %s\n' "${name}" "$(command -v "${name}")"
  else
    printf '  MISS %-10s %s\n' "${name}" "${hint}"
    failures=$((failures + 1))
  fi
}

echo "== tool prerequisites =="
check docker "install Docker Desktop and enable WSL2 integration"
check k3d "install k3d ${K3D_VERSION} into ~/.local/bin"
check kubectl "install kubectl"
check helm "install helm 3.x"
check sloth "install sloth ${SLOTH_VERSION} (https://github.com/slok/sloth/releases)"
check hey "install hey (https://github.com/rakyll/hey/releases)"
check python3 "install python3"
check curl "install curl"

if command -v docker >/dev/null 2>&1; then
  if docker info >/dev/null 2>&1; then
    cgroup_version="$(docker info --format '{{.CgroupVersion}}' 2>/dev/null || echo unknown)"
    printf '  ok   docker daemon (cgroup v%s)\n' "${cgroup_version}"
    if [[ "${cgroup_version}" != "2" && "${K3S_VERSION}" == v1.3[3-9]* ]]; then
      printf '  WARN k3s %s needs cgroup v2; pin an older k3s in scripts/versions.sh\n' "${K3S_VERSION}"
      failures=$((failures + 1))
    fi
  else
    printf '  MISS docker daemon not reachable (start Docker Desktop)\n'
    failures=$((failures + 1))
  fi
fi

echo "== host resources =="
mem_gb="$(awk '/MemTotal/ {printf "%.0f", $2/1024/1024}' /proc/meminfo 2>/dev/null || echo 0)"
cpus="$(nproc 2>/dev/null || echo 0)"
printf '  memory: %s GB, cpus: %s\n' "${mem_gb}" "${cpus}"
if [[ "${mem_gb}" -lt 8 ]]; then
  printf '  WARN less than 8 GB visible to WSL2; raise Docker Desktop memory allocation\n'
fi

echo "== ports =="
if cluster_exists; then
  printf '  -- cluster %s is running and owns these ports; skipping the port check\n' "${CLUSTER_NAME}"
else
  for port in "${APP_HOST_PORT}" "${PROMETHEUS_HOST_PORT}" "${ALERTMANAGER_HOST_PORT}" \
              "${GRAFANA_HOST_PORT}" "${RECEIVER_HOST_PORT}" "${ARGOCD_HOST_PORT}" "${GITEA_HOST_PORT}"; do
    if ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":${port}$"; then
      printf '  BUSY %s\n' "${port}"
      failures=$((failures + 1))
    else
      printf '  free %s\n' "${port}"
    fi
  done
fi

echo "== cluster =="
if cluster_exists; then
  printf '  ok   cluster %s exists\n' "${CLUSTER_NAME}"
else
  printf '  --   cluster %s not created yet (make up creates it)\n' "${CLUSTER_NAME}"
fi

if [[ "${failures}" -gt 0 ]]; then
  die "${failures} prerequisite problem(s); fix them and re-run 'make doctor'"
fi
echo "all prerequisites satisfied"
