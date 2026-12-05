# Build Plan — On-Demand Game Server Orchestration Platform

This plan turns the CSCI4253 design doc into ordered, testable milestones.
Each phase ends with something you can demo. Phases 0–2 are scaffolded in
this repo already; the checkboxes track what is left.

## Repository layout

```
api/                    FastAPI service (REST API + web page + idle reaper)
  app/config.py         All settings, read from env vars
  app/db.py             SQLite schema + atomic status transitions + port allocation
  app/orchestrator.py   Orchestrator interface + FakeOrchestrator (no cluster needed)
  app/k8s.py            KubeOrchestrator: builds pod/service specs, exec, status
  app/rcon.py           Minimal RCON client + "list" output parser
  app/lifecycle.py      Start / provision / stop+archive / delete workflows, reaper tick
  app/main.py           HTTP routes, shared-password auth, background loop
  app/static/           index.html / app.js / style.css (fetch()-based UI)
  tests/                pytest suite (runs against FakeOrchestrator + local storage)
sidecar/                Backup sidecar image
  worldstore.py         Storage backends: GCS and local directory (shared with API)
  worldsync.py          CLI: restore | backup | purge | idle
k8s/                    Namespace, RBAC, API deployment, secret template
bots/                   Mineflayer bots for simulated players
Makefile                Common dev commands
```

## Server state machine

```
            POST /servers               pod Ready
  (new) ─────────────────▶ STARTING ─────────────────▶ READY
                              │  ▲ unschedulable           │
                              ▼  │ scheduled               │ idle timeout / POST /stop
                            PENDING                         ▼
                              │ timeout / crash          STOPPING ── save-all, backup sidecar,
                              ▼                             │         delete pod + service
                            FAILED ◀── backup ok but ───────┤
                              │        pod lost              ▼
                              └──── POST /start ───────▶ ARCHIVED ── POST /start ──▶ STARTING
```

* Every transition is a compare-and-set in SQLite (`UPDATE … WHERE status IN (…)`)
  so two requests can never both start or stop the same server, and every
  transition is written to the `events` table (the design doc's "log every
  state transition").
* If the backup fails, the pod is **not** deleted: the server returns to
  `READY` with an error message and the reaper retries on its next tick.
  Losing a world is worse than wasting a few minutes of compute.
* If RCON can't be reached, the reaper treats the server as active (never
  shuts down a server it can't verify is empty).

### API surface (matches the design doc)

| Method & path                    | Effect |
|----------------------------------|--------|
| `POST /login`                    | shared password + display name → bearer token |
| `GET /servers`                   | list servers |
| `POST /servers`                  | create + start a server (202, returns id immediately) |
| `GET /servers/{id}`              | status, address, player count, last activity |
| `POST /servers/{id}/start`       | restore archived world and start |
| `POST /servers/{id}/stop`        | save, archive to storage, release pod + port |
| `DELETE /servers/{id}`           | stop+archive if running (doc's semantics); with `?purge=true` also deletes the record and saved world |
| `GET /servers/{id}/events`       | state-transition log for debugging |
| `GET /healthz`                   | liveness for the API pod |

## Phase 0 — Local environment (½ day)

- [x] `brew install k3d` (k3s inside Docker — the same k3s you'll run on the VM).
- [x] `make cluster` — creates a k3d cluster that forwards the UI port (30080)
      and a small game-port range (30100–30109) to localhost.
- [x] `make venv test` — runs the unit tests (no cluster needed).
- [x] `make dev` — runs the API on your laptop with `ORCHESTRATOR=fake`
      so you can click through the UI before touching Kubernetes.

## Phase 1 — One Minecraft pod by hand (½ day)

Goal: prove the pod spec works before the API depends on it.

- [x] `make images` — builds `mc-api` and `mc-sidecar`, imports them into k3d.
- [x] Run the API locally against the cluster with `ORCHESTRATOR=kube`,
      `RCON_MODE=exec` (your laptop can't reach pod IPs; exec tunnels through the API server).
- [x] Create one server through the UI, watch `kubectl -n mc-platform get pods -w`,
      `kubectl describe pod`, and join it with a Minecraft client at `localhost:3010x`.
- [x] Tune `MC_MEMORY` / limits until startup is < 2 min (success criterion 1).

## Phase 2 — Full lifecycle in-cluster (1–2 days)

- [x] `make deploy` — applies namespace, RBAC, secret, PVC, API deployment.
- [x] Verify stop → archive → start restores the world using the **local** storage
      backend (`STORAGE_BACKEND=local`, hostPath on the node).
- [x] Verify the reaper: create a server, don't join, confirm it archives after
      `IDLE_TIMEOUT_S` + `REAPER_INTERVAL_S`.
- [x] Kill the API pod mid-start and mid-stop; confirm `reconcile()` on boot
      resumes the work (servers aren't stuck in `STARTING`/`STOPPING`).

## Phase 3 — Google Cloud (1 day)

- [x] Create a GCS bucket; create a service account with `roles/storage.objectAdmin`
      on that bucket only.
- [x] Create the `e2-standard-4` VM (Ubuntu), open firewall for `tcp:30080,30100-30199`.
- [x] Install k3s: `curl -sfL https://get.k3s.io | sh -`.
- [x] Either attach the service account to the VM (pods get credentials from the
      metadata server — no key file) **or** create `gcs-key` secret from a JSON key.
- [x] Set `STORAGE_BACKEND=gcs`, `GCS_BUCKET`, `NODE_ADDRESS=<VM external IP>` in
      `k8s/api.yaml`, push images (or build on the VM and `k3s ctr images import`).
- [x] End-to-end: play with a friend, let it idle, confirm the tarball lands in the
      bucket (`gcloud storage ls gs://BUCKET/worlds/`), restart, confirm the world.

## Phase 4 — Testing against success criteria (1–2 days)

Scripts in `bots/` drive the REST API and Mineflayer bots, print PASS/FAIL, and
write CSV to `bots/results/`. Each cleans up the servers it creates (also on Ctrl+C).
Run them on the VM's real setup — see README "Experiments" for the exact commands.

- [x] **Provisioning latency** — `latency.js --runs 10`: request → READY and
      request → bot spawned, cold (new world) vs warm (restore from GCS). Target ≤ 120 s.
- [~] **Persistence** (3 cycles on local k3s; by hand on GCP) — `persist.js --cycles 20`: each cycle the bot verifies every
      earlier block, places a new one, then stop → archive → restore. Needs `MC_OPS=tester`.
- [~] **Idle reaping accuracy** (local k3s, 60 s timeout) — `reaper.js --timeout 120 --interval 30` with matching
      `IDLE_TIMEOUT_S`/`REAPER_INTERVAL_S`: empty server stops within [timeout, timeout+interval];
      occupied server never stops, then stops within ±interval of the timeout after the bot leaves.
- [x] **Resource limits** — `capacity.js --max 10`: create until one is `PENDING`
      (Insufficient memory), check it stays PENDING, stop one, time until it's READY.
      Watch `kubectl -n mc-platform top pods` during the run.

Dry runs on a local k3d cluster (2 latency runs, 3 persistence cycles, 60 s reaper,
3 GB reservations) all passed: cold join 38–47 s, warm join 26–30 s; idle server
reaped at 69 s (60–75 s expected); overflow server PENDING then READY 30 s after a stop.

## Phase 5 — Report and demo

- [x] Architecture diagram updated: `docs/figures/architecture.png`.
- [x] Graphs: `docs/figures/` (latency, capacity memory, per-server usage). Report: `docs/REPORT.md`.
- [ ] Presentation video with live demo — plan and script in `docs/VIDEO.md`.

## Phase 6 — Extensions (only if time allows, in the doc's order)

1. Redis for live state (replace `db.py` status fields; keep SQLite for history).
2. Redis Stream job queue + separate worker deployment (move `lifecycle.provision`
   / `lifecycle.stop_worker` into the worker).
3. Per-world Redis lock (`SET world:{id} NX PX …`) replacing the SQLite CAS, plus a
   concurrency test firing many simultaneous start/stop requests.
4. `mc-router` for hostname routing on port 25565.
5. Node autoscaling.

## Known risks / decisions to revisit

* **SQLite on a PVC** forces a single API replica (deployment uses `Recreate`).
  That's fine for the base project and is exactly what extension 1 fixes.
* **`ONLINE_MODE=FALSE`** is needed for bots but lets anyone pick any username.
  Turn it back on (or enable a whitelist) for real play.
* **emptyDir world volume** means the world lives only as long as the pod. That's
  deliberate (compute released ⇒ storage released); the backup step is the only
  path to persistence, which is why a failed backup blocks deletion.
