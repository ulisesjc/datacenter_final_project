# On-Demand Game Server Orchestration Platform

CSCI4253 final project. A small platform that launches Minecraft servers on
Kubernetes (k3s) when friends want to play, archives the world to Google Cloud
Storage when they leave, and restores it next time.

See **[PLAN.md](PLAN.md)** for the build plan, state machine, and test plan.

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
