# Components (draft for the report)

Draft text for the report's *"Describes, in detail, all the components: purpose, why you
chose this component (advantages and disadvantages), interactions with other components"*.
It describes the system as built; where that differs from the proposal, it says so.
Edit freely.

![Architecture](figures/architecture.png)

*Figure: The system as built. Blue boxes are code and containers written for this
project; gray boxes are third-party software; orange is Google Cloud.*

---

## 1. Google Compute Engine VM

**Purpose.** The machine everything runs on: one `e2-standard-4` (4 vCPU, 16 GB RAM)
running Ubuntu 24.04, with a static external IP that players connect to. A firewall rule
opens only the web page port (30080) and the game ports (30100–30109), and only to
allowed IP addresses. The VM runs as a dedicated service account whose only permission is
reading and writing the world bucket.

**Why.** A single VM is the cheapest way to get a real cloud deployment, and it can be
stopped when not in use (it costs about $0.13/hour while running).

- *Advantages:* simple, cheap, full control; the attached service account means no
  password or key file is stored anywhere for Cloud Storage access.
- *Disadvantages:* one machine caps the whole platform (7 servers, see *Capabilities and
  limits*) and is a single point of failure. A managed service (GKE) would add autoscaling
  and redundancy, but at a higher cost and complexity than this project needed.

**Interactions.** Hosts the k3s cluster; its service account gives the pods their Cloud
Storage access; its static IP is the address shown to players.

## 2. k3s (Kubernetes)

**Purpose.** Runs every part of the platform as containers: it schedules each game server
pod, enforces its memory and CPU limits, restarts crashed containers, runs the readiness
check that says when a server is joinable, and exposes each server on its own port.

**Why.** k3s is a complete, certified Kubernetes in a single small binary, built for small
machines; one command installs it. The same k3s also runs locally inside Docker (via k3d),
so the whole system was developed and tested on a laptop before moving to the cloud.

- *Advantages:* real Kubernetes features (scheduling against resource requests, probes,
  RBAC, persistent volumes) with very low overhead (about 1.8 GiB of RAM measured with no
  game servers running); identical behaviour locally and in the cloud.
- *Disadvantages:* a single-node cluster has no failover. k3s also starts extra
  components this project doesn't use (e.g. the Traefik ingress), and Traefik's randomly
  chosen ports once collided with the game port range during testing; the API now skips
  any port already used in the cluster.

**Interactions.** The API talks to the Kubernetes API to create, inspect, exec into, and
delete pods and services. Its scheduler is what reports a new server as `PENDING` when
the VM is full. An RBAC role limits the API to its own namespace, plus read-only listing
of services cluster-wide (for the port check).

## 3. Containers (Docker images)

**Purpose.** Package each piece so it runs the same everywhere. Three images are used:
`mc-api` (the API, built for this project), `mc-sidecar` (backup and restore, built for
this project), and `itzg/minecraft-server` (third-party, the game server).

**Why.** Kubernetes runs containers, and containers give each game server isolation
(its own filesystem, memory and CPU limits) from the others on the same VM.

- *Advantages:* reproducible builds (every Python dependency is pinned, after a new
  FastAPI release broke a fresh build mid-project); isolation between servers.
- *Disadvantages:* images are built on the VM itself because the development laptop
  (Apple Silicon, ARM) and the VM (x86) need different builds; a container registry would
  avoid rebuilding there.

**Interactions.** k3s runs them; the game server pod combines all three kinds.

## 4. REST API (FastAPI, Python)

**Purpose.** The only entry point for users. It serves the web page, checks the shared
password, and provides the operations: create, start, stop, delete, get status, list
servers, and a per-server event log. Slow work (starting a pod, archiving a world) runs in
background threads, so every request returns immediately with the server's new status.

**Why.** FastAPI is a light, fast Python framework with automatic request validation and
built-in API documentation, and Python has an official Kubernetes client library.

- *Advantages:* small and readable code; easy to test (the test suite runs the real API
  against a simulated cluster); the auto-generated docs at `/docs` show every endpoint.
- *Disadvantages:* keeping state in SQLite means only one copy of the API can run; work
  done in threads is lost if the API crashes, so the API **resumes** unfinished starts and
  stops when it comes back (tested by killing it mid-operation).

**Interactions.** Receives HTTP from the web page; reads and writes SQLite; calls the
Kubernetes API; talks RCON to game servers; tells the backup sidecar to archive.

**Server lifecycle.** Each server moves through `STARTING → READY → STOPPING → ARCHIVED`,
plus `PENDING` (waiting for room on the VM) and `FAILED`. Every change is an atomic
"compare-and-set" in SQLite (it only succeeds if the server is still in the expected
state), so two requests can never both start or both stop the same server.

## 5. Web page (HTML, CSS, JavaScript)

**Purpose.** What users see: log in with a name and the shared password, create servers,
start, stop and delete them, and see each one's status, address, player count and when
it will shut down if left empty.

**Why.** Plain HTML and JavaScript with `fetch()`: no build step and nothing to install.

- *Advantages:* tiny, served by the API itself; it refreshes every 3 s, so status changes
  appear without reloading.
- *Disadvantages:* polling every 3 s is simple but wasteful compared to pushing updates;
  the page is plain HTTP, so the password is not encrypted in transit (acceptable for a
  class demo with the firewall limited to known IPs, not for public use).

**Interactions.** Calls the REST API only.

## 6. SQLite

**Purpose.** Stores each server's name, owner, status, port, address, last time a player
was seen, whether a saved world exists, and a log of every status change with timestamps.
It lives on a Kubernetes persistent volume, so it survives the API pod being replaced.

**Why.** No separate database server to run, and the data is small.

- *Advantages:* zero setup; transactions make the compare-and-set status changes and
  port allocation safe; the event log made debugging easy and provided the server-side
  timings used in the experiments.
- *Disadvantages:* one file on one disk means one API instance and no sharing across
  machines. The proposal's first extension (Redis) addresses this.

**Interactions.** Read and written only by the API.

## 7. Kubernetes Python client

**Purpose.** How the API controls the cluster: build pod and service definitions, create
and delete them, read pod status (to detect "ready", "waiting for room" and crashes),
list ports in use, and run commands inside containers (`exec`).

**Why.** The official library, with a typed model for every Kubernetes object.

- *Advantages:* complete; pod specs are written as Python objects and checked by unit
  tests without needing a cluster.
- *Disadvantages:* verbose; some error cases are surprising. For example, re-creating a
  service that already exists returns "port already allocated" rather than "already
  exists", which caused a real bug when resuming after a crash (now fixed by checking
  first).

**Interactions.** Used by the API; talks to the Kubernetes API server.

## 8. Minecraft server container (`itzg/minecraft-server`, Paper)

**Purpose.** The game itself. Configured entirely through environment variables
(version, memory, RCON password). Ships with `mc-health`, used as the readiness check:
Kubernetes only marks the pod ready once the server answers a status ping.

**Why.** The most widely used Minecraft server image; it handles downloading the server,
accepting the EULA, and configuration. Paper is a faster drop-in replacement for the
official server.

- *Advantages:* no custom server image to maintain; built-in RCON and health check.
- *Disadvantages:* it downloads the server jar and default configs from the internet on
  every start (about 20 s per start, measured), because each pod starts with an empty
  disk. Version compatibility also needed care: "latest" Minecraft required Java 25, and
  the test bots don't support the newest version, so the platform pins Paper 26.1.2 on the
  Java 25 image.

**Interactions.** Players connect to it through its NodePort service; the API sends it
RCON commands; it shares the `/data` volume (the world files) with the backup containers.

## 9. Backup sidecar and restore init container

**Purpose.** Move worlds between the pod and Cloud Storage. Both use the same small
Python program (`worldsync.py`):

- **restore** runs as an *init container*: before Minecraft starts, it downloads the
  server's saved world (if one exists) and unpacks it into `/data`.
- **backup** runs as a *sidecar* that sits idle until, at shutdown, the API runs
  `worldsync.py backup` inside it. It packs the world into a `.tar.gz`, leaving out files
  the server re-downloads (jars, libraries, logs), checks the archive reads back
  correctly, keeps the previous archive as `world.prev.tar.gz`, and uploads.

**Why.** Separating storage from the game server keeps the Minecraft image unmodified and
lets the backup code be tested on its own. Kubernetes init containers and sidecars exist
for exactly this pattern.

- *Advantages:* the world is always saved before the pod is deleted: **if the backup
  fails, the API keeps the server running** instead of deleting it, and the reaper
  retries a minute later. A failed upload never destroys a world.
- *Disadvantages:* the whole world is uploaded on every stop, so shutdown time grows with
  world size (worlds in testing were 0.8–7 MB).

**Interactions.** Reads and writes the shared `/data` volume; uploads to and downloads
from Cloud Storage; the backup is triggered by the API through the Kubernetes exec API.

## 10. Google Cloud Storage

**Purpose.** Keeps every world while its server is off: `worlds/<id>/world.tar.gz`, plus
the previous version for one-step rollback.

**Why.** Cheap, durable object storage that is independent of the VM, which is what lets
the platform delete a server's compute completely without losing the world.

- *Advantages:* worlds survive the pod, the VM being stopped, or the VM being lost; each
  upload replaces the old object in one step, so a half-finished upload never leaves a
  corrupt world; access uses the VM's service account (no key files).
- *Disadvantages:* restoring requires a download before every start (restored worlds
  were still about 18 s faster to start than new ones, because the terrain already exists).

**Interactions.** Written by the backup sidecar, read by the restore init container, and
deleted from by the API when a server is permanently removed.

## 11. RCON

**Purpose.** Minecraft's remote console protocol. The API uses it to ask each server
how many players are online (`list`) and to save the world to disk (`save-off`,
`save-all flush`) right before a backup.

**Why.** Built into the Minecraft server, so no plugin is needed. The client is about 60
lines of Python written for this project.

- *Advantages:* simple and direct; the port is reachable only inside the cluster.
- *Disadvantages:* requires polling (the reaper checks every 60 s). When RCON can't be
  reached, the reaper treats the server as busy and never shuts it down, which is safe but
  could keep a broken server running.

**Interactions.** The API's idle reaper and stop workflow call the Minecraft container.

## 12. Idle reaper

**Purpose.** The part of the API that saves money. Every 60 s it asks every running server
for its player count. If players are online it records the time; if a server has been
empty longer than the idle timeout (10 minutes by default), it starts the normal
stop-and-archive shutdown.

**Why.** It runs inside the API process rather than as a separate service: a loop is all
that's needed at this scale.

- *Advantages:* simple; measured to shut empty servers down on time and never shut down a
  server with a player on it.
- *Disadvantages:* only as precise as its check interval (shutdown happens between the
  timeout and the timeout plus 60 s); runs only while the API is up.

**Interactions.** Uses RCON for player counts, SQLite for the last-seen time, and the
lifecycle code for shutdown.

## 13. Testing tools: Mineflayer bots, pytest, simulated cluster

**Purpose.** Test the system automatically.

- **pytest** suite (32 tests): runs the real API and lifecycle logic against a
  **simulated cluster** in memory, which exercises the real backup/restore code. It
  covers concurrency conflicts, port allocation, failed backups, the reaper, crash recovery
  and the Kubernetes pod definitions.
- **Mineflayer** (Node.js) bots join servers as players. Four experiment scripts use them
  with the REST API to measure startup time, check persistence over repeated
  stop/restore cycles, check reaper timing, and find the VM's capacity. Each script
  prints PASS/FAIL and writes CSV.

**Why.** Real players can't be used for repeatable tests; Mineflayer is the standard
library for scripted Minecraft clients.

- *Advantages:* repeatable, measurable tests of the real system, including on GCP.
- *Disadvantages:* Mineflayer only supports some Minecraft versions, which forced
  pinning the server version, and the bots require the server's offline mode (no Microsoft
  login), which must not be used for real play without a firewall or whitelist.

**Interactions.** Bots connect to game servers like a player; scripts call the REST API.

---

## Changes from the proposal

- **New states:** `PENDING` (waiting for room on the VM) and `FAILED` (with a reason),
  in addition to the proposed `STARTING`, `READY`, `STOPPING` and `ARCHIVED`.
- **New endpoint:** `POST /servers/{id}/stop` archives a server; `DELETE /servers/{id}`
  does the same, or with `?purge=true` permanently deletes the server and its saved world.
- **Crash recovery:** after a restart, the API resumes unfinished starts and stops, and
  deletes game pods it has no record of.
- **Safety rules:** a failed backup keeps the server running; a server whose player count
  can't be read is never shut down.
- **Minecraft version pinned** to Paper 26.1.2 on Java 25 (for the test bots and for
  reproducible results), and every Python dependency pinned.
- **A local storage option** (a folder on the node instead of Cloud Storage) for
  development without cloud costs.
