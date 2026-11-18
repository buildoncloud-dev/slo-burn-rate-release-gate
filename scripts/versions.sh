#!/usr/bin/env bash
# Single place where every external version is pinned. Sourced by all scripts.
set -euo pipefail

K3D_VERSION="v5.9.0"
# k3s 1.35+ refuses to run on cgroup v1, which is what Docker Desktop's WSL2
# backend still exposes on this host. 1.32.x is the newest pinned release that
# supports cgroupfs v1; bump together with the Docker daemon's cgroup version.
K3S_VERSION="v1.32.9-k3s1"
KUBE_PROMETHEUS_STACK_VERSION="93.4.0"
ARGOCD_CHART_VERSION="10.18.0"
GITEA_CHART_VERSION="12.7.0"
SLOTH_VERSION="v0.16.0"
ARGOCD_CLI_VERSION="v3.6.1"

CLUSTER_NAME="${CLUSTER_NAME:-slo-gate}"
APP_IMAGE_REPO="slo-gate/checkout-api"
APP_IMAGE_TAG="${APP_IMAGE_TAG:-1.0.0}"
# Release tags the demo promotes (scenario a, c, d). Built as identical images.
DEMO_APP_TAGS="${DEMO_APP_TAGS:-1.1.0 1.2.0 1.3.0}"
GATE_IMAGE_REPO="slo-gate/error-budget-gate"
GATE_IMAGE_TAG="1.0.0"
RECEIVER_IMAGE_REPO="slo-gate/alert-receiver"
RECEIVER_IMAGE_TAG="1.0.0"
PYTHON_BASE_IMAGE="python:3.12.7-slim"

MONITORING_NAMESPACE="monitoring"
DEMO_NAMESPACE="demo"
ARGOCD_NAMESPACE="argocd"
GITEA_NAMESPACE="gitea"

# Host port -> node port mapping created by k3d. The 3000/8080 range is often
# already taken on developer machines, so this POC uses a high, dedicated block.
APP_HOST_PORT="18080"
PROMETHEUS_HOST_PORT="19090"
ALERTMANAGER_HOST_PORT="19093"
GRAFANA_HOST_PORT="13000"
RECEIVER_HOST_PORT="18081"
ARGOCD_HOST_PORT="18082"
GITEA_HOST_PORT="13300"
