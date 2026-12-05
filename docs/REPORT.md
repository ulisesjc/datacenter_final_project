# On-Demand Game Server Orchestration Platform

**CSCI 4253 Final Project Report**

**Participants:** Ulises Cortez

**Code:** https://github.com/ulisesjc/datacenter_final_project

---

## 1. Project goals: what was accomplished

Friends who want to play Minecraft together need someone to host a server. Commercial
hosts charge a flat monthly fee for a machine that runs 24/7, even though the server sits
empty most of the time.

This project built a small cloud platform that runs a Minecraft server **only while
people are playing** and keeps the world safe in between. From a web page, a user can
create a server, get an address to paste into Minecraft, and play. Behind the page, the
platform:

- **starts each server as an isolated container on Kubernetes** with its own memory and
  CPU limits, and gives it its own network port;
- **saves the world to Google Cloud Storage** when the server shuts down, deletes the
  server's container to free the compute, and **restores the world** the next time it starts;
- **watches player activity** and shuts down servers that have been empty for 10 minutes;
- **reports a server as `PENDING`** instead of overloading the machine when it is full,
  and starts it automatically once there is room.

All of this runs on Google Cloud and was measured there:

| Goal from the proposal | Result |
|---|---|
| Joinable within about 2 minutes | ✅ all 20 measured starts joinable within **102 s** (median 79 s new world, 65 s restored) |
| Worlds survive shutdown and restore | ✅ verified on GCP by hand and automatically over repeated cycles |
| Empty servers shut down on time; busy ones never | ✅ empty server stopped within the timeout + one check interval; a server with a player on it was never stopped |
| When full, new requests wait instead of overloading | ✅ **7** servers fit on one VM; the 8th waited as `PENDING`, then started automatically |

The project uses the four cloud technologies from the proposal: a **REST API**,
**containers** orchestrated by Kubernetes, **object storage** (Google Cloud Storage), and a
**database** (SQLite).

---

## 2. Software and hardware components

### Hardware

| Component | Role |
|---|---|
| Google Compute Engine VM, `e2-standard-4` (4 vCPU, 16 GB RAM), Ubuntu 24.04 | Runs the whole platform (one-node k3s cluster), static external IP |
| Development laptop (Apple Silicon Mac) | Development and local testing with k3d (k3s inside Docker) |
| Player computers | Minecraft Java Edition client, web browser |

### Software

| Component | Role |
|---|---|
| **k3s** (Kubernetes) | Runs everything as containers; schedules game servers, enforces limits, runs readiness checks |
| **Docker** | Builds the container images |
| **FastAPI** (Python) + uvicorn | REST API, serves the web page, runs the lifecycle workers and idle reaper |
| **HTML / CSS / JavaScript** | Web page that calls the API with `fetch()` |
| **Kubernetes Python client** | API controls pods and services, reads status, runs commands in containers |
| **SQLite** (on a Kubernetes persistent volume) | Server state, ports, last activity, event log |
| **`itzg/minecraft-server`** image, **Paper** 26.1.2 on Java 25 | The Minecraft server, with RCON and a health check built in |
| **Backup sidecar / restore init container** (Python, written for this project) | Archive and upload worlds; download and unpack them |
| **Google Cloud Storage** | Stores world archives while servers are off |
| **RCON** (client written for this project) | Player counts and save-before-shutdown |
| **Google Cloud IAM and firewall** | VM service account limited to the bucket; firewall limited to known IPs |
| **pytest**, **Mineflayer** (Node.js) | Automated tests and scripted bot players for experiments |

---

## 3. Architecture

![Architecture](figures/architecture.png)

*Figure 1. The system as built. Blue boxes are code and containers written for this
project; gray boxes are third-party software; orange is Google Cloud.*

Everything runs in a k3s cluster on one VM. The **API pod** holds the REST API, which also
serves the web page, the background **lifecycle workers**, the **idle reaper**, and the
**SQLite** database on a persistent volume. Each running Minecraft server is a **game
server pod** with three containers sharing one volume (`/data`, the world files):

- `restore`, an init container that downloads the saved world before the server starts;
- `minecraft`, the game server;
- `backup`, a sidecar that archives and uploads the world when the API asks it to.

A **NodePort service** gives each server its own port (30100–30109) on the VM's public IP.
Worlds live in **Cloud Storage** while servers are off.

---

## 4. How the components interact

### 4.1 Server states

Each server moves through these states, stored in SQLite:

```
            create / start             pod ready
  (new) ─────────────────▶ STARTING ───────────────▶ READY
                              │  ▲                     │  empty too long, or
               VM is full     ▼  │ room appears        │  user clicks Stop
                            PENDING                     ▼
                                                     STOPPING ── save, back up, delete pod
                                                        │
       FAILED ◀── crash, timeout, pod lost             ▼
         └──────────── start ──────────▶ STARTING ◀── ARCHIVED (world in Cloud Storage)
```

Every change is an atomic **compare-and-set** in SQLite: it only succeeds if the server
is still in the expected state. This is what prevents two simultaneous requests from both
starting, or both stopping, the same server. Every change is also written to an event log
with a timestamp, visible at `GET /servers/{id}/events`.

### 4.2 Creating or starting a server

1. The user clicks **Create** (or **Start**). The page sends `POST /servers` (or
   `POST /servers/{id}/start`).
2. The API records the server as `STARTING` and assigns it a free port, skipping any port
   already used in the cluster. It **returns immediately**; the rest happens in a
   background thread.
3. The API asks the Kubernetes API to create the server's NodePort service and pod. This
   step is idempotent, so it can safely be repeated after a crash.
4. Kubernetes schedules the pod. If there is not enough memory or CPU, the pod waits and
   the API marks the server `PENDING`; it starts by itself when room appears.
5. The `restore` init container downloads `worlds/<id>/world.tar.gz` from Cloud Storage
   (if it exists) and unpacks it into `/data`. Then Minecraft starts.
6. Kubernetes' readiness check (`mc-health`) passes once the server answers a status
   ping. The API, checking every 3 s, sets the server to `READY` with its address
   (`VM_IP:port`) and starts its idle clock.
7. The page, refreshing every 3 s, shows the address; the player pastes it into Minecraft.

If the pod crashes, or the server isn't ready within 5 minutes, the API deletes the pod
and marks the server `FAILED` with the reason. The world in Cloud Storage is untouched.

### 4.3 Idle detection and shutdown

1. Every 60 s the **idle reaper** asks each `READY` server for its player count over RCON
   (`list`). If players are online, it records the time.
2. If a server has had no players for longer than the idle timeout (10 min), the reaper
   starts a shutdown. A user can also click **Stop**.
3. The server becomes `STOPPING`. The API sends `save-off` and `save-all flush` over RCON
   so the world on disk is complete, then runs `worldsync.py backup` inside the `backup`
   sidecar using the Kubernetes exec API. The sidecar packs the world, verifies the
   archive, keeps the previous one as `world.prev.tar.gz`, and uploads.
4. **Only after a successful upload** does the API delete the pod and service. That frees
   the memory, CPU and port. The server becomes `ARCHIVED`.

Safety rules: if the backup fails, the server is put back to `READY` and kept running,
and the reaper tries again a minute later, so a failed upload never loses a world. If a
server's player count can't be read, the reaper leaves it running.

### 4.4 Recovering from an API crash

The API's background work lives in threads, so a crash interrupts it. When the API starts,
it **reconciles**: it resumes every server left in `STARTING`, `PENDING` or `STOPPING`, and
deletes game pods that the database has no record of. This was tested by killing the API
pod in the middle of a start and in the middle of a stop.

### 4.5 REST API

| Method and path | Effect |
|---|---|
| `POST /login` | shared password + display name → signed token |
| `GET /servers`, `GET /servers/{id}` | list servers / one server's status, address, players |
| `POST /servers` | create and start a server (returns at once) |
| `POST /servers/{id}/start` | restore the saved world and start |
| `POST /servers/{id}/stop` | save, archive, and release the server's compute and port |
| `DELETE /servers/{id}` | same as stop; with `?purge=true` also deletes the server and its saved world |
| `GET /servers/{id}/events` | the server's state-change log |

---

## 5. Components in detail

### 5.1 Google Compute Engine VM

**Purpose.** The machine everything runs on: one `e2-standard-4` (4 vCPU, 16 GB RAM)
with a static external IP that players connect to. A firewall rule opens only the web page
port (30080) and the game ports (30100–30109), and only to allowed IP addresses. The VM
runs as a dedicated service account whose only permission is reading and writing the
world bucket.

**Why this component.** A single VM is the cheapest way to get a real cloud deployment,
and it can be stopped when not in use (about $0.13/hour while running).

- *Advantages:* simple, cheap, full control. The attached service account means no
  password or key file for Cloud Storage is stored anywhere.
- *Disadvantages:* one machine caps the whole platform (7 servers, see section 7) and is
  a single point of failure. A managed service (GKE) would add autoscaling and redundancy,
  but at more cost and complexity than this project needed.

**Interactions.** Hosts the k3s cluster. Its service account gives the pods access to
Cloud Storage. Its static IP is the address shown to players.

### 5.2 k3s (Kubernetes)

**Purpose.** Runs every part of the platform as containers. It schedules each game
server pod, enforces its memory and CPU limits, restarts crashed containers, runs the
readiness check that says when a server is joinable, and exposes each server on its own
port.

**Why this component.** k3s is a complete, certified Kubernetes in a single small binary,
made for small machines, and one command installs it. The same k3s also runs locally
inside Docker (k3d), so the whole system was developed and tested on a laptop before
moving to the cloud.

- *Advantages:* real Kubernetes features (scheduling against resource requests, probes,
  RBAC, persistent volumes) with low overhead, about 1.8 GiB of RAM measured with no game
  servers running. It behaves the same locally and in the cloud.
- *Disadvantages:* a single-node cluster has no failover. k3s also starts components this
  project doesn't use, such as the Traefik ingress, whose randomly chosen ports once
  collided with the game port range during testing. The API now skips any port already in
  use in the cluster.

**Interactions.** The API creates, inspects, runs commands in, and deletes pods and
services through the Kubernetes API. The scheduler is what holds a new server as `PENDING`
when the VM is full. An RBAC role limits the API to its own namespace, plus read-only
listing of services cluster-wide for the port check.

### 5.3 Containers (Docker images)

**Purpose.** Package each piece so it runs the same everywhere. There are three images:

- `mc-api`: the API, written for this project
- `mc-sidecar`: backup and restore, written for this project
- `itzg/minecraft-server`: the game server (third-party)

**Why this component.** Kubernetes runs containers, and containers isolate each game
server (its own filesystem, memory and CPU limits) from the others on the same VM.

- *Advantages:* builds are reproducible. Every Python dependency is pinned, a change
  made after a new FastAPI release broke a fresh build mid-project. Servers are isolated
  from each other.
- *Disadvantages:* images are built on the VM itself, because the development laptop
  (ARM) and the VM (x86) need different builds. A container registry would avoid that.

**Interactions.** k3s runs them. The game server pod combines all three kinds.

### 5.4 REST API (FastAPI, Python)

**Purpose.** The only entry point for users. It serves the web page, checks the shared
password, and provides the operations in section 4.5. Slow work (starting a pod, archiving
a world) runs in background threads, so every request returns at once with the server's
new status.

**Why this component.** FastAPI is a light, fast Python framework with automatic request
validation and generated API documentation (`/docs`), and Python has an official
Kubernetes client.

- *Advantages:* small, readable code. It is easy to test: the test suite runs the real API
  against a simulated cluster.
- *Disadvantages:* keeping state in SQLite means only one copy of the API can run. Work in
  threads is lost if the API crashes, which is why it resumes unfinished work on startup
  (section 4.4).

**Interactions.** Receives HTTP from the web page; reads and writes SQLite; calls the
Kubernetes API; talks RCON to game servers; tells the backup sidecar to archive.

### 5.5 Web page (HTML, CSS, JavaScript)

**Purpose.** What users see. They log in with a name and the shared password; create,
start, stop and delete servers; and see each one's status, address, player count, and
when it will shut down if left empty.

**Why this component.** Plain HTML and JavaScript using `fetch()`: no build step and
nothing to install.

- *Advantages:* tiny and served by the API itself. It refreshes every 3 s, so status
  changes appear without reloading.
- *Disadvantages:* polling is simpler but more wasteful than pushing updates. The page is
  plain HTTP, so the password isn't encrypted in transit. That is acceptable for a class
  demo with the firewall limited to known IPs, but not for public use.

**Interactions.** Calls the REST API only.

### 5.6 SQLite

**Purpose.** Stores each server's name, owner, status, port, address, last time a player
was seen, and whether a saved world exists, plus a log of every status change. It lives on
a Kubernetes persistent volume, so it survives the API pod being replaced.

**Why this component.** No separate database server to run, and the data is small.

- *Advantages:* zero setup. Transactions make the compare-and-set status changes and port
  allocation safe. The event log made debugging much easier and provided the server-side
  timings used in the experiments.
- *Disadvantages:* one file on one disk means one API instance and no sharing between
  machines. The proposal's first extension (Redis) addresses this.

**Interactions.** Read and written only by the API.

### 5.7 Kubernetes Python client

**Purpose.** How the API controls the cluster: build pod and service definitions, create
and delete them, read pod status (to detect "ready", "waiting for room" and crashes), list
ports in use, and run commands inside containers (`exec`).

**Why this component.** It's the official library, with a typed model for every
Kubernetes object.

- *Advantages:* complete. Pod definitions are Python objects, checked by unit tests
  without a cluster.
- *Disadvantages:* verbose, and some errors are surprising. Re-creating a service that
  already exists returns "port already allocated" instead of "already exists", which caused
  a real bug when resuming after a crash (section 6.2).

**Interactions.** Used by the API to talk to the Kubernetes API server.

### 5.8 Minecraft server container (`itzg/minecraft-server`, Paper)

**Purpose.** The game itself, configured entirely by environment variables (version,
memory, RCON password). It includes `mc-health`, used as the readiness check: Kubernetes
only marks the pod ready once the server answers a status ping.

**Why this component.** It's the most widely used Minecraft server image. It handles
downloading the server, accepting the EULA, and configuration. Paper is a faster drop-in
replacement for the official server.

- *Advantages:* no custom server image to maintain. RCON and the health check are built in.
- *Disadvantages:* it downloads the server jar and default configs from the internet on
  every start (about 20 s per start, measured), because each pod starts with an empty
  disk. Versions also needed care: "latest" Minecraft required Java 25, and the test bots
  don't support the newest release. The platform therefore pins Paper 26.1.2 on the
  Java 25 image.

**Interactions.** Players connect to it through its NodePort service. The API sends it
RCON commands. It shares the `/data` volume with the backup containers.

### 5.9 Backup sidecar and restore init container

**Purpose.** Move worlds between the pod and Cloud Storage. Both use the same small Python
program, `worldsync.py`:

- **restore** runs as an *init container*. Before Minecraft starts, it downloads the
  server's saved world, if there is one, and unpacks it into `/data`.
- **backup** runs as a *sidecar* that stays idle until the API runs
  `worldsync.py backup` inside it at shutdown. It packs the world into a `.tar.gz`, leaving
  out files the server downloads again (jars, libraries, logs). It checks that the archive
  reads back correctly, keeps the previous archive, and uploads.

**Why this component.** Keeping storage separate from the game server leaves the
Minecraft image unmodified and lets the backup code be tested on its own. Init containers
and sidecars are the standard Kubernetes pattern for this.

- *Advantages:* the world is always saved before the pod is deleted, and a failed backup
  keeps the server running.
- *Disadvantages:* the whole world is uploaded on every stop, so shutdown time grows with
  world size. Worlds in testing were 0.8–7 MB.

**Interactions.** Reads and writes the shared `/data` volume. Uploads to and downloads
from Cloud Storage. The API triggers the backup through the Kubernetes exec API.

### 5.10 Google Cloud Storage

**Purpose.** Keeps every world while its server is off, at `worlds/<id>/world.tar.gz`,
plus the previous version for one-step rollback.

**Why this component.** Cheap, durable object storage that is independent of the VM.
That independence is what lets the platform delete a server's compute completely without
losing the world.

- *Advantages:* worlds survive the pod being deleted, the VM being stopped, or the VM being
  lost. Each upload replaces the old object in one step, so a half-finished upload never
  leaves a corrupt world. Access uses the VM's service account, with no key files.
- *Disadvantages:* every start of an existing world needs a download first. Even so,
  restored worlds started about 18 s faster than new ones, because the terrain already
  exists.

**Interactions.** The backup sidecar writes to it, the restore init container reads from
it, and the API deletes from it when a server is permanently removed.

### 5.11 RCON

**Purpose.** Minecraft's remote console protocol. The API uses it to ask how many players
are online (`list`) and to save the world to disk right before a backup.

**Why this component.** It's built into the Minecraft server, so no plugin is needed. The
client is about 60 lines of Python.

- *Advantages:* simple and direct. The RCON port is reachable only inside the cluster.
- *Disadvantages:* it requires polling. If RCON can't be reached, the reaper treats the
  server as busy and never shuts it down. That is safe, but it could keep a broken server
  running.

**Interactions.** The API's idle reaper and stop workflow call the Minecraft container.

### 5.12 Idle reaper

**Purpose.** The part of the API that saves money (section 4.3).

**Why this component.** It's a loop inside the API rather than a separate service, which
is all that's needed at this scale.

- *Advantages:* simple. It was measured to stop empty servers on time and never stop a
  server with a player on it.
- *Disadvantages:* it's only as precise as its check interval: shutdown happens between
  the timeout and the timeout plus 60 s. It only runs while the API is up.

**Interactions.** Uses RCON for player counts, SQLite for the last-seen time, and the
lifecycle code to shut a server down.

### 5.13 Testing tools: pytest, simulated cluster, Mineflayer bots

**Purpose.** Test the system automatically (section 6).

**Why this component.** Real players can't be used for repeatable tests. Mineflayer is the
standard library for scripted Minecraft clients.

- *Advantages:* repeatable, measurable tests of the real system, including on GCP.
- *Disadvantages:* Mineflayer supports only some Minecraft versions, which forced the
  version pin. The bots also need the server's offline mode (no Microsoft login), which
  must not be used for real play without a firewall or a whitelist.

**Interactions.** Bots connect to game servers like players do. The scripts call the
REST API.

---

## 6. Debugging and testing

### 6.1 How the system was debugged

The platform was built in stages, each run end to end before moving on:

1. **API with a simulated cluster** on the laptop, with no Kubernetes at all. This tested
   the lifecycle logic and the web page.
2. **API on the laptop driving a real local cluster** (k3d). The Minecraft pods were real,
   but errors appeared directly in a terminal.
3. **API inside the local cluster**, deployed with the same manifests used in the cloud.
4. **The same deployment on the GCP VM**, with Cloud Storage replacing a local folder.

The main tools:

- `kubectl get pods -w`, `kubectl describe pod`, `kubectl logs` (including `--previous`
  for a crashed container), and Kubernetes events. Events are kept for an hour, even after
  a pod is deleted.
- The API's **event log** (`GET /servers/{id}/events`), which records every status change
  with a server-side timestamp and the reason for it.
- Reproducing a failing container directly with `docker run` and the same settings.
- Inspecting the SQLite database and the bucket (`gcloud storage ls`).

### 6.2 Bugs found and fixed

| Symptom | How it was found | Cause and fix |
|---|---|---|
| New servers went `FAILED` with `CrashLoopBackOff` | Ran the same image in Docker and read its log | "Latest" Minecraft needs **Java 25**; the image was pinned to Java 21. Switched to the Java 25 image |
| Killing the API mid-start left the server `FAILED` ("port already allocated") | Crash-recovery test plus the API log | Re-creating an existing NodePort service gives an unexpected error. Made pod and service creation check first, so it can be repeated safely |
| Test bots couldn't join ("No data available for version 26.3") | Bot error output | Mineflayer doesn't support the newest Minecraft. Pinned Paper **26.1.2**, verified a bot joins |
| On the fresh GCP build, the API restarted every minute | `kubectl logs --previous` showed a `TypeError` on every request | A **new FastAPI release** broke request handling. Pinned every Python dependency to known-good versions |
| The persistence bot couldn't place blocks ("Unknown command") | Read `ops.json` inside the pod | In offline mode a player's ID is derived from the name, but operator rights were given to the online account's ID. The API now passes the offline ID |
| A test server failed: "port 30203 already allocated" | Listed every service in the cluster | k3s's **Traefik** had taken a random port inside the game range. The API now skips every port in use in the cluster |
| Startup times of 500–990 s in the first GCP capacity run | API event log showed 70 s for the same servers | The experiment script's HTTP requests to the VM sometimes **hung for minutes**. Added timeouts, and measured from server-side timestamps |
| Capacity test results wrong in another run | The script's own check | The idle reaper stopped empty test servers mid-test. The script now detects this and fails clearly; the test runs with a longer timeout |

### 6.3 Automated tests (pytest, 32 tests)

These run in about 2 s with no cluster, using a simulated Kubernetes that still runs the
real backup and restore code:

- full lifecycle over HTTP (login → create → ready → stop → archived → purge)
- a world change surviving 5 stop/start cycles
- a failed backup keeping the server running
- reaper timing: an empty server stops after the timeout, a server with players never
  stops, a server whose player count can't be read never stops
- port allocation: unique ports, ports held by other services skipped, a clean error
  when all ports are used
- `PENDING` when full, then `READY` when room appears
- concurrent start/stop requests rejected
- recovery after a restart: unfinished work resumed, unknown pods deleted
- the Kubernetes pod and service definitions, the RCON protocol, and the archive contents

### 6.4 End-to-end tests and experiments

The scripts in `bots/` drive the real system through its REST API, using Mineflayer bots
as players. Each prints PASS/FAIL and saves CSV to `bots/results/`.

| Test | Where | Result |
|---|---|---|
| Startup latency (`latency.js`, 10 new + 10 restored) | GCP | PASS: all joinable within 102 s |
| Capacity (`capacity.js`) | GCP | PASS: 7 servers; 8th `PENDING`, then `READY` 86 s after one stopped |
| Block survives stop → archive → restore | GCP, by hand | PASS |
| Persistence over repeated cycles (`persist.js`) | local k3s, 3 cycles | PASS: all blocks present after every restore |
| Idle reaper timing (`reaper.js`) | local k3s (60 s timeout) | PASS: empty server stopped at 69 s (expected 60–75 s); occupied server never stopped |
| Idle reaper, by hand | local k3s (120 s timeout) | stopped at 133 s (expected 120–150 s) |
| API killed while starting / stopping | local k3s | PASS after the fix in 6.2 |

---

## 7. The working system: workload, capabilities and bottlenecks

**Test setup:** the GCP VM above. Each game server reserves 2 GiB of memory and 0.5 CPU
(limits: 2 GiB, 2 CPU).

### 7.1 Concurrent servers: 7 per VM

Servers were started one at a time until there was no room
(`bots/results/capacity-2026-12-04T21-03-44.csv`):

- **7 servers** ran at once; each became ready in 66–75 s.
- The **8th was reported `PENDING`** within 4 s, with Kubernetes' reason *"Insufficient
  cpu, Insufficient memory"*. It did not crash or slow the running servers.
- When one server was stopped, the waiting server **started by itself and was ready 86 s
  later**.

![Memory as servers start](figures/capacity_memory.png)

*Figure 2. Memory used on the VM as servers were added. With seven servers the VM used
13.4 GiB of the 15.6 GiB available to Kubernetes (85%).*

### 7.2 Time until a player can join: under 2 minutes

Ten runs each of a new world and a world restored from Cloud Storage
(`bots/results/latency-2026-12-04T21-15-19.csv`):

| | Request → READY (median, range) | Request → player in world (median, max) |
|---|---|---|
| New world | 69 s (63–90 s) | 79 s (max 102 s) |
| Restored from Cloud Storage | 51 s (48–75 s) | 65 s (max 92 s) |

![Time to a joinable server](figures/latency_runs.png)

*Figure 3. Each dot is one run. READY times come from the API's own event log; the API
checks pod status every 3 s, so they are accurate to about ±3 s.*

![Where the startup time goes](figures/latency_breakdown.png)

*Figure 4. Most of the wait is the Minecraft server starting. The player's client
connecting adds about 11–12 s.*

### 7.3 Bottlenecks and limits

**1. Memory on one VM is the binding limit.** Each running server used **1.55–1.81 GiB**
of its 2 GiB, and it holds that memory even when nobody is playing (Figure 5). Capacity
therefore grows with RAM: a 32 GB VM would fit roughly twice as many servers. A smaller
per-server memory limit would fit more servers, at the risk of lag or crashes with many
players or large worlds.

![Per-server memory and CPU](figures/per_server_memory.png)

*Figure 5. Memory and CPU of each server at the busiest moment. Idle servers use under
0.1 CPU core.*

**2. CPU reservations, not CPU use.** Kubernetes also reported *Insufficient cpu*,
although running servers used only 0.03–0.07 CPU. That is because each server reserves
0.5 CPU, and 8 × 0.5 plus the cluster's own components exceeds 4 vCPUs. Lowering the
reservation would leave memory as the only limit, but would not add servers on this VM.

**3. Startup is CPU-heavy and partly spent downloading.** A starting server uses
**about 1.9 CPU cores** for around a minute. Servers were started one after another;
starting several at the same moment would make them compete for 4 cores (not measured).
About **20 s of each start is spent downloading** the Paper jar and default configs from
the internet, because every pod starts with an empty disk. Building those files into the
image would remove most of that time and the dependency on outside websites.

**4. Ports.** The platform hands out 10 game ports. On this VM memory runs out first, at 7
servers. On a larger VM the port range becomes the limit, until it is widened or replaced
by hostname routing (`mc-router`, a planned extension).

**5. One API instance.** SQLite on one disk allows only one copy of the API. Its work is
light, so it isn't a bottleneck at this scale, but it is a single point of failure: while
it restarts (about 10 s), nobody can start or stop servers. Running games are not affected.

**6. One VM.** Everything runs on one machine, so if the VM goes down every server goes
with it. Saved worlds stay safe in Cloud Storage. More VMs (node autoscaling, a planned
extension) would raise capacity and remove this single point of failure.

**Not measured:** how many players one server can handle (every test used one bot per
server), and archive and restore times for large worlds (test worlds were 0.8–7 MB).

---

## 8. Future work

In the order planned in the proposal:

1. **Redis** for live server state, allowing several API instances.
2. A **job queue** (Redis Streams) with separate worker services for starts and stops.
3. **Per-world distributed locks**, replacing the SQLite compare-and-set, with a test
   that fires many simultaneous start and stop requests.
4. **`mc-router`**, so every server is reachable on the standard port by name.
5. **Node autoscaling**, adding and removing VMs as demand changes.

Smaller improvements found during this project: bake the server jar into the image (about
20 s faster starts), serve the web page over HTTPS, and push status updates to the page
instead of polling.

---

## Appendix: running it

See the repository's `README.md` for full instructions. In short:

```bash
make venv && make test          # unit tests, no cluster needed
make dev                        # API + web page with a simulated cluster
make cluster images deploy      # local k3s cluster (k3d)
# On the GCP VM (see README "Google Cloud"):
make images-k3s && make deploy-cloud
```
