# On-Demand Game Server Orchestration Platform

CSCI 4253 final project by Ulises Cortez.

A website that starts Minecraft servers on Kubernetes when my friends want to play.
When everyone leaves, it saves the world to Google Cloud Storage and shuts the server
off. Next time you start it, the world comes back.

The full write-up is in `docs/report.tex` (also readable as [docs/REPORT.md](docs/REPORT.md)).

![Architecture](docs/figures/architecture-diagram.png)

## Code layout

```
api/        FastAPI app: REST API, web page, idle reaper, SQLite
sidecar/    backup/restore container (moves worlds to and from Cloud Storage)
k8s/        Kubernetes manifests
bots/       Mineflayer bots and the experiment scripts
docs/       report, figures, video plan
```

Settings are environment variables, listed in `api/app/config.py`.

## Run it locally

Needs Python 3, Docker, kubectl and k3d.

```bash
make venv          # install Python dependencies
make test          # run the tests (no cluster needed)
make dev           # run the API with fake servers at http://localhost:8000 (password: changeme)
```

With real Minecraft servers on a local k3s cluster:

```bash
make cluster       # create the k3d cluster
make images        # build the images and load them into it
make deploy        # deploy the API (prints the password)
```

Then open http://localhost:30080 and join in Minecraft 26.1.2 at the address shown
(for example `localhost:30100`).

## Run it on Google Cloud

1. On your computer, create the bucket, a service account that can only use it,
   a static IP, the VM and a firewall rule. Replace `PROJECT_ID` and `BUCKET`.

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
  --allow=tcp:30080,tcp:30100-30109 --target-tags=mc-platform \
  --source-ranges=$(curl -s ifconfig.me)/32
```

2. On the VM (`gcloud compute ssh mc-node --zone=us-central1-a`), install k3s and Docker,
   then log out and back in:

```bash
sudo apt-get update && sudo apt-get install -y make git
curl -sfL https://get.k3s.io | sh -s - --write-kubeconfig-mode 644
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
```

3. Still on the VM, deploy:

```bash
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
git clone https://github.com/ulisesjc/datacenter_final_project.git
cd datacenter_final_project
printf 'BUCKET=YOUR_BUCKET\nADDRESS=YOUR_VM_IP\n' > cloud.env
make images-k3s
make deploy-cloud  # prints the password
```

The site is at `http://YOUR_VM_IP:30080`. Use `make deploy-cloud` on the VM, not
`make deploy` (that one saves worlds locally instead of to the bucket).

The VM costs about $0.13 an hour, so stop it when you're done:
`gcloud compute instances stop mc-node --zone=us-central1-a`

## Experiments

The scripts in `bots/` use bots as players and save their results to `bots/results/`.
Run them from your computer:

```bash
cd bots && npm install
export API_URL=http://YOUR_VM_IP:30080 MC_PASSWORD=<password>
node latency.js --runs 10       # how long until a server is joinable
node capacity.js --max 10       # how many servers fit on the VM
```

`persist.js` and `reaper.js` need a setting changed on the API first; the comment at
the top of each file says which.
