SHELL := /bin/bash
.DEFAULT_GOAL := help

CLUSTER_NAME ?= slo-gate
APP_TAG ?= 1.1.0
PY := .venv/bin/python
REPO_ROOT := $(shell pwd)

.PHONY: help doctor up cluster monitoring argocd gitea images app gitops \
        demo test unit venv report status logs clean clean-all publish

help: ## Show available targets
	@echo "slo-burn-rate-release-gate"
	@echo ""
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

doctor: ## Check prerequisites, ports and host resources
	@bash scripts/doctor.sh

up: doctor cluster monitoring argocd gitea images app gitops ## Create the cluster and install every component
	@echo "environment ready: app http://localhost:18080 | prometheus http://localhost:19090 | grafana http://localhost:13000 | argocd http://localhost:18082 | gitea http://localhost:13300"

cluster: ## Create the k3d cluster only
	@bash scripts/cluster-up.sh

monitoring: ## Install kube-prometheus-stack, Sloth SLO rules and the Grafana dashboard
	@bash scripts/install-monitoring.sh

argocd: ## Install ArgoCD
	@bash scripts/install-argocd.sh

gitea: ## Install the in-cluster Gitea git server
	@bash scripts/install-gitea.sh

images: ## Build the demo images and import them into k3d
	@bash scripts/build-images.sh

app: ## Create the demo namespace, admin secret and webhook receiver
	@bash scripts/install-app.sh

gitops: ## Publish the GitOps payload and create the ArgoCD Application
	@bash scripts/bootstrap-gitops.sh

demo: up ## Run all four scenarios and write evidence to results/
	@$(PY) scripts/scenarios.py demo
	@$(PY) scripts/summarize.py

test: venv ## Run unit tests plus the live scenario assertions
	@$(PY) -m pytest tests/unit -q
	@$(PY) scripts/scenarios.py test
	@$(PY) scripts/summarize.py

venv: ## Create the local virtualenv with test/report dependencies
	@if command -v uv >/dev/null 2>&1; then \
		[ -x $(PY) ] || uv venv --python python3 .venv; \
		uv pip install --python $(PY) -q -r requirements-dev.txt; \
	else \
		[ -x $(PY) ] || python3 -m venv .venv; \
		$(PY) -m pip install -q -r requirements-dev.txt; \
	fi

unit: venv ## Unit tests only (no cluster required)
	@$(PY) -m pytest tests/unit -q

report: venv ## Regenerate summary, charts and diagrams from existing raw data
	@$(PY) scripts/summarize.py

publish: ## Publish a new app image tag to GitOps: make publish APP_TAG=1.1.0
	@bash scripts/publish-gitops.sh $(APP_TAG)

status: ## Show cluster, ArgoCD and SLO status
	@bash scripts/status.sh

logs: ## Tail the checkout-api logs
	@kubectl -n demo logs -l app.kubernetes.io/name=checkout-api --all-containers=true --tail=100 -f

clean: ## Delete the cluster (keeps results/)
	@k3d cluster delete $(CLUSTER_NAME) 2>/dev/null || echo "cluster $(CLUSTER_NAME) already gone"

clean-all: clean ## Delete the cluster and explain how to clear results/
	@echo "Cluster removed. Evidence is preserved in results/ on purpose:"
	@echo "this host's safety policy blocks automated recursive deletion, so clear it manually:"
	@echo "  delete the results/ subdirectories (logs, metrics, charts, raw, dashboards, diagrams)"
