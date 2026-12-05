# On-Demand Game Server Orchestration Platform

CSCI4253 final project. A small platform that launches Minecraft servers on
Kubernetes (k3s) when friends want to play, archives the world to Google Cloud
Storage when they leave, and restores it next time.

- **[Project report](docs/REPORT.md)**: goals, components, architecture, testing,
  measured results and bottlenecks. LaTeX source for the PDF:
  [`docs/report.tex`](docs/report.tex) (uses the images in `docs/figures/`)
- [Build plan](PLAN.md): phases, state machine, test plan
- Experiment data: [`bots/results/`](bots/results/); charts: [`docs/figures/`](docs/figures/)

![Architecture](docs/figures/architecture.png)

## Quick start

```bash
make venv          # create .venv and install dependencies
make test          # unit + API tests (no cluster needed)
make dev           # run the API + web page with simulated pods
open http://localhost:8000          # password: changeme
```

### On a local k3s cluster (k3d)

```bash
brew install k3d
make cluster       # k3s in Docker; forwards :30080 (UI) and :30100-30109 (games)
make images        # build mc-api + mc-sidecar and import them into the cluster
make deploy        # namespace, RBAC, random secrets, API deployment
open http://localhost:30080
```

Join a server from Minecraft Java Edition at the address the page shows
(e.g. `localhost:30100`), or with bots:

```bash
cd bots && npm install && node join.js localhost 30100 2 120
```

Useful while debugging: `make logs`, `make status`,
`kubectl -n mc-platform describe pod mc-<id>`,
`kubectl -n mc-platform logs mc-<id> -c minecraft`, and
`GET /servers/<id>/events` for the state-transition log.

## Google Cloud

Cost: an `e2-standard-4` is ~$0.13/hour. Stop the VM when not in use
(`gcloud compute instances stop mc-node --zone=us-central1-a`); worlds stay in the bucket.

### 1. Cloud resources (from your Mac)

Replace `PROJECT_ID` and `BUCKET` (bucket names are globally unique).

```bash
gcloud config set project PROJECT_ID
gcloud services enable compute.googleapis.com storage.googleapis.com

gcloud storage buckets create gs://BUCKET --location=us-central1 --uniform-bucket-level-access
gcloud iam service-accounts create mc-platform
gcloud storage buckets add-iam-policy-binding gs://BUCKET \
  --member=serviceAccount:mc-platform@PROJECT_ID.iam.gserviceaccount.com \
  --role=roles/storage.objectAdmin

gcloud compute addresses create mc-ip --region=us-central1
gcloud compute instances create mc-node --zone=us-central1-a \
  --machine-type=e2-standard-4 --boot-disk-size=30GB \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --address=mc-ip --tags=mc-platform \
  --service-account=mc-platform@PROJECT_ID.iam.gserviceaccount.com --scopes=cloud-platform
gcloud compute firewall-rules create mc-platform \
  --allow=tcp:30080,tcp:30100-30109 --target-tags=mc-platform

gcloud compute addresses describe mc-ip --region=us-central1 --format='value(address)'   # note this IP
```

The VM runs as the `mc-platform` service account, so pods reach the bucket
through the metadata server — no key file needed.

### 2. Set up the VM

```bash
gcloud compute ssh mc-node --zone=us-central1-a

# on the VM:
sudo apt-get update && sudo apt-get install -y make git
curl -sfL https://get.k3s.io | sh -s - --write-kubeconfig-mode 644
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
exit                                  # log out and back in so the docker group applies
```

### 3. Deploy

```bash
gcloud compute ssh mc-node --zone=us-central1-a

# on the VM:
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
echo 'export KUBECONFIG=/etc/rancher/k3s/k3s.yaml' >> ~/.bashrc
kubectl get nodes                     # one node, Ready

git clone https://github.com/ulisesjc/datacenter_final_project.git
cd datacenter_final_project
printf 'BUCKET=YOUR_BUCKET\nADDRESS=YOUR_STATIC_IP\n' > cloud.env

make images-k3s                       # build amd64 images, load into k3s
make deploy-cloud                     # prints the shared password and the UI URL
```

Open `http://YOUR_STATIC_IP:30080`. Players connect to `YOUR_STATIC_IP:30100` (etc.).
On the VM, always use `make deploy-cloud` — plain `make deploy` switches storage back
to the local folder. After pulling new code: `git pull && make images-k3s && make restart`.

Check saved worlds: `gcloud storage ls -l gs://BUCKET/worlds/**`

## Experiments

One script per success criterion in `bots/`. They talk to the platform over its REST
API, use bots as players, print PASS/FAIL, and save CSV to `bots/results/`. Every
server they create is deleted at the end (also on Ctrl+C). Run them from your Mac
against the VM (your IP must be allowed through the firewall); Node 22+ recommended.

```bash
cd bots && npm install
export API_URL=http://YOUR_STATIC_IP:30080 MC_PASSWORD=<shared password>
```

Some need API settings changed first. Run those `kubectl` lines **on the VM**; each
restarts the API (fine between experiments, nothing is lost).

```bash
# 1. Latency (~15 min)
node latency.js --runs 10

# 2. Persistence (~20 min) — the bot must be an operator to place blocks
#    VM:  kubectl -n mc-platform set env deploy/mc-api MC_OPS=tester
node persist.js --cycles 20
#    VM:  kubectl -n mc-platform set env deploy/mc-api MC_OPS-          (undo: anyone could claim "tester")

# 3. Idle reaping (~10 min)
#    VM:  kubectl -n mc-platform set env deploy/mc-api IDLE_TIMEOUT_S=120 REAPER_INTERVAL_S=30
node reaper.js --timeout 120 --interval 30
#    VM:  kubectl -n mc-platform set env deploy/mc-api IDLE_TIMEOUT_S=600 REAPER_INTERVAL_S=60

# 4. Resource limits (~6 min) — needs IDLE_TIMEOUT_S longer than the run (600 is fine)
node capacity.js --max 10           # VM, in another terminal: kubectl -n mc-platform top pods
```

## How it works

| Piece | Where |
|---|---|
| REST API, auth, web page | `api/app/main.py`, `api/app/static/` |
| Lifecycle (provision, stop+archive, reaper, recovery) | `api/app/lifecycle.py` |
| SQLite state + atomic transitions + port allocation | `api/app/db.py` |
| Pod / Service specs, exec, readiness | `api/app/k8s.py` |
| RCON client | `api/app/rcon.py` |
| Backup sidecar (restore / backup / purge) | `sidecar/worldsync.py`, `sidecar/worldstore.py` |
| Kubernetes manifests | `k8s/` |
| Simulated players | `bots/` |

Configuration is entirely through environment variables — see
`api/app/config.py` for every option and its default.
