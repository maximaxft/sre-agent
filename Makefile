SHELL := bash
-include lab.mk

ifeq ($(OS),Windows_NT)
  PYTHON ?= py -3.11
  PY := .venv/Scripts/python
else
  PYTHON ?= python3
  PY := .venv/bin/python
endif

ARGOCD_VERSION := v3.6.7
GITOPS_DIR ?= ../sre-lab-gitops
KUBECTL := kubectl --context kind-sre-lab
export GITOPS_DIR GITOPS_REPO_URL
comma := ,
# owner/name of the GitOps repository, taken from its URL.
GITOPS_REPO = $(patsubst %.git,%,$(subst https://github.com/,,$(GITOPS_REPO_URL)))

.PHONY: venv test test-live agent-config agent-access run investigate check up down app argocd-password gitops-init receiver fault reset verify-faults check-gitops-url

# Create the Python environment and turn on the secret check before each commit.
venv:
	$(PYTHON) -m venv .venv
	$(PY) -m pip install -q -e .[dev$(if $(EXTRAS),$(comma)$(EXTRAS))]
	git config core.hooksPath .githooks

test:
	$(PY) -m pytest -q

# Tests that need the running lab (make up, make agent-access, make agent-config).
test-live:
	$(PY) -m pytest -q -m live

# Create the cluster and Argo CD, then the demo if GITOPS_REPO_URL is set.
up:
	kind get clusters 2>/dev/null | grep -qx sre-lab || kind create cluster --config lab/kind-config.yaml
	$(KUBECTL) create namespace argocd --dry-run=client -o yaml | $(KUBECTL) apply -f -
	$(KUBECTL) apply -n argocd --server-side --force-conflicts \
	  -f https://raw.githubusercontent.com/argoproj/argo-cd/$(ARGOCD_VERSION)/manifests/install.yaml
	$(KUBECTL) -n argocd rollout status deploy/argocd-server --timeout=300s
	$(if $(GITOPS_REPO_URL),$(MAKE) app)

down:
	kind delete cluster --name sre-lab

check-gitops-url:
	@test -n "$(GITOPS_REPO_URL)" || { echo "Set GITOPS_REPO_URL: copy lab.mk.example to lab.mk"; exit 1; }

# Deploy the demo application through Argo CD.
app: check-gitops-url
	envsubst '$$GITOPS_REPO_URL' < lab/argocd/otel-demo-app.yaml.tpl | $(KUBECTL) apply -f -
	$(KUBECTL) -n argocd wait application/otel-demo --for=jsonpath='{.status.sync.status}'=Synced --timeout=600s
	$(KUBECTL) -n otel-demo wait deploy --all --for=condition=Available --timeout=900s

argocd-password:
	@$(KUBECTL) -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo

# Push the reference values and move the "baseline" tag to them.
gitops-init: check-gitops-url
	test -d "$(GITOPS_DIR)/.git" || git clone "$(GITOPS_REPO_URL)" "$(GITOPS_DIR)"
	cp -r lab/gitops-template/. "$(GITOPS_DIR)/"
	cd "$(GITOPS_DIR)" && git checkout -q -B main && git add -A && \
	  { git diff --cached --quiet || git commit -q -m "chore: update values"; } && \
	  git push -u origin main && git tag -f baseline && git push -f origin baseline

# Receive the alerts on port 9095. Local only by default: the alerts end up
# in front of the agent, so nobody else on the network should be able to post them.
RECEIVER_HOST ?= 127.0.0.1
receiver:
	$(PY) -m uvicorn orchestrator.receiver:app --host $(RECEIVER_HOST) --port 9095

# Break something: make fault F=06
fault:
	@test -n "$(F)" || { echo "usage: make fault F=06"; exit 1; }
	$(PY) -m sre_lab fault $(F)

reset:
	$(PY) -m sre_lab reset

# Play every fault (about 1 h), or a single one with ONLY=06.
verify-faults:
	@curl -fsS -o /dev/null http://localhost:9095/healthz || { echo "Start the receiver first: make receiver"; exit 1; }
	$(PY) -m sre_lab verify $(if $(ONLY),--only $(ONLY))

# Write sre-agent.yaml for the lab; the model provider follows the API key that is set.
agent-config: check-gitops-url
	$(PY) -m sre_agent init --lab --repo $(GITOPS_REPO) $(if $(FORCE),--force)

# Read-only account of the agent, and its kubeconfig in data/ (ignored by Git).
agent-access:
	$(KUBECTL) apply -f lab/rbac/reader.yaml
	$(PY) -m sre_lab reader-kubeconfig

# The agent reads the cluster through the read-only kubeconfig of make agent-access.
READER_ENV = SRE_READER_KUBECONFIG="$${SRE_READER_KUBECONFIG:-data/sre-reader.kubeconfig}"

# Receive the alerts on port 9095 and investigate them, one at a time.
run:
	$(READER_ENV) $(PY) -m sre_agent run

# Investigate one saved alert: make investigate A=data/alerts/<file>.json
investigate:
	@test -n "$(A)" || { echo "usage: make investigate A=data/alerts/<file>.json"; exit 1; }
	$(READER_ENV) $(PY) -m sre_agent investigate "$(A)"

# Check the model, the cluster access and the GitOps repository.
check:
	$(READER_ENV) $(PY) -m sre_agent config check
