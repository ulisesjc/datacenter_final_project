VENV      ?= .venv
PY        := $(VENV)/bin/python
CLUSTER   ?= mc
NS        := mc-platform
export PYTHONPATH := $(CURDIR)/api:$(CURDIR)/sidecar

# Cloud settings (BUCKET, ADDRESS) live in cloud.env on the VM — see README "Google Cloud".
-include cloud.env

.PHONY: venv test dev dev-kube cluster images secret deploy restart logs status clean-cluster \
        images-k3s deploy-cloud check-cloud-env

venv:
	python3 -m venv $(VENV)
	$(VENV)/bin/pip install -q -r api/requirements-dev.txt

test:
	cd api && $(CURDIR)/$(PY) -m pytest -q

# API on your laptop with simulated pods — no cluster needed. http://localhost:8000 (password: changeme)
dev:
	ORCHESTRATOR=fake STORAGE_BACKEND=local LOCAL_ARCHIVE_DIR=./data/archive \
	IDLE_TIMEOUT_S=120 REAPER_INTERVAL_S=15 \
	$(VENV)/bin/uvicorn app.main:create_app --factory --reload --app-dir api

# API on your laptop driving the real k3d cluster (RCON tunnelled through kubectl exec).
dev-kube:
	ORCHESTRATOR=kube RCON_MODE=exec STORAGE_BACKEND=local LOCAL_ARCHIVE_DIR=/var/lib/mc-archive \
	RCON_PASSWORD=$$(kubectl -n $(NS) get secret mc-secrets -o jsonpath='{.data.rcon-password}' | base64 -d) \
	$(VENV)/bin/uvicorn app.main:create_app --factory --app-dir api

# Local k3s-in-docker cluster. Forwards the UI port and the game-port range to localhost.
cluster:
	k3d cluster create $(CLUSTER) --agents 0 \
	  -p "30080:30080@server:0" -p "30100-30109:30100-30109@server:0"
	kubectl apply -f k8s/namespace.yaml

images:
	docker build -f api/Dockerfile -t mc-api:dev .
	docker build -f sidecar/Dockerfile -t mc-sidecar:dev .
	k3d image import mc-api:dev mc-sidecar:dev -c $(CLUSTER)

# Creates mc-secrets with random values if it doesn't exist yet; prints the shared password.
secret:
	@kubectl apply -f k8s/namespace.yaml >/dev/null
	@kubectl -n $(NS) get secret mc-secrets >/dev/null 2>&1 || kubectl -n $(NS) create secret generic mc-secrets \
	  --from-literal=shared-password=$$(openssl rand -hex 6) \
	  --from-literal=secret-key=$$(openssl rand -hex 32) \
	  --from-literal=rcon-password=$$(openssl rand -hex 16)
	@echo "shared password: $$(kubectl -n $(NS) get secret mc-secrets -o jsonpath='{.data.shared-password}' | base64 -d)"

deploy: secret
	kubectl apply -f k8s/namespace.yaml -f k8s/rbac.yaml -f k8s/api.yaml
	kubectl -n $(NS) rollout status deploy/mc-api
	@echo "UI: http://localhost:30080"

restart:
	kubectl -n $(NS) rollout restart deploy/mc-api

logs:
	kubectl -n $(NS) logs -f deploy/mc-api

status:
	kubectl -n $(NS) get pods,svc -o wide

clean-cluster:
	k3d cluster delete $(CLUSTER)

# ---------- Google Cloud VM (plain k3s, no k3d) ----------

# Build on the VM itself (it's amd64; images built on an Apple Silicon Mac are arm64)
# and load them straight into k3s's container runtime.
images-k3s:
	docker build -f api/Dockerfile -t mc-api:dev .
	docker build -f sidecar/Dockerfile -t mc-sidecar:dev .
	docker save mc-api:dev mc-sidecar:dev | sudo k3s ctr images import -

check-cloud-env:
	@test -n "$(BUCKET)" -a -n "$(ADDRESS)" || { \
	  echo "Missing cloud settings. Create cloud.env with:"; \
	  echo "  BUCKET=<your-gcs-bucket>"; echo "  ADDRESS=<the VM's static external IP>"; exit 1; }

# Same as deploy, then switch world storage to GCS and advertise the VM's public IP.
# Always use this on the VM: plain `make deploy` resets storage to the local folder.
deploy-cloud: check-cloud-env deploy
	kubectl -n $(NS) set env deploy/mc-api STORAGE_BACKEND=gcs GCS_BUCKET=$(BUCKET) NODE_ADDRESS=$(ADDRESS)
	kubectl -n $(NS) rollout status deploy/mc-api
	@echo "UI: http://$(ADDRESS):30080"
