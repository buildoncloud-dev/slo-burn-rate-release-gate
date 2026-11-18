# ADR-0004: Local platform choices (k3d, in-cluster Gitea, pinned k3s)

- Status: accepted
- Date: 2026-11-18

## Context

The POC must run on Windows 11 + WSL2 + Docker Desktop with no paid cloud, and it
needs: a cluster, Prometheus/Alertmanager/Grafana, ArgoCD with a real Git source,
and a way to change application versions during the demo.

## Decision

- **k3d** for the cluster: one server + one agent, no Traefik, seven NodePorts
  mapped to high host ports (13000/13300/18081/18082/18090...). Host ports
  3000/8080 were already occupied on the target machine, so the POC uses a
  dedicated 1xxxx block. All port assignments live in `scripts/versions.sh`.
- **k3s v1.32.9-k3s1** instead of the k3d default (v1.35.5). k3s 1.35 refuses to
  start when the container runtime exposes cgroup v1, which is what Docker
  Desktop's WSL2 backend exposes here (`docker info` -> `Cgroup Version: 1`).
  1.32.x is the newest pinned line that still supports cgroupfs v1.
- **Gitea in-cluster with SQLite** as the GitOps source. ArgoCD must clone from a
  URL reachable inside the cluster; Gitea gives a real HTTP Git remote, a real
  commit history and credentials, without a cloud account.
- **Pre-built local images imported with `k3d image import`** and
  `imagePullPolicy: IfNotPresent` so the demo never depends on a registry.

## Consequences

- The whole stack is reproducible from `make up`, with every version pinned in
  `scripts/versions.sh`.
- The k3s pin is a compatibility workaround, not a preference. Moving to
  cgroup v2 (or a newer k3s) should be done deliberately and recorded here.
- Gitea adds ~1 pod and a PVC; it also gives the demo a believable "push, then
  sync" workflow instead of an ArgoCD `directory` source pointing at local files.
- NodePorts are not how anyone runs production; the manifests intentionally keep
  the service type explicit so the difference is visible.
