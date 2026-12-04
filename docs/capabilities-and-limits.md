# Capabilities and Limits (draft for the report)

Draft text for the report's *"Explain the working system, what kind of workload can it
handle, where are potential bottlenecks?"* and *"capabilities and limits"* sections.
Every number below comes from a real run; the source is named next to it. Edit freely.

**Test setup.** One Google Cloud `e2-standard-4` VM (4 vCPU, 16 GB RAM) running k3s.
Game servers are Paper 26.1.2 (`itzg/minecraft-server:java25`), each with a 2 GiB memory
reservation/limit, a 0.5 CPU reservation and a 2 CPU limit. World archives are stored in
Google Cloud Storage. Experiments were driven by scripts in `bots/` that use the public
REST API and Mineflayer bots as players. Raw data is in `bots/results/`.

---

## What the system can handle

### Concurrent servers: 7 per VM

Servers were started one at a time until the cluster had no room (`capacity.js`,
`bots/results/capacity-2026-12-04T21-03-44.csv`).

- **7 servers** ran at once on one VM; each became ready in 66–75 s.
- The **8th request was reported `PENDING`** within 4 s, with Kubernetes' reason
  *"Insufficient cpu, Insufficient memory"*. It did not crash, retry in a loop, or slow
  the running servers. It stayed `PENDING` until room appeared.
- When one running server was stopped (world saved to Cloud Storage, pod deleted), the
  pending server **started automatically and was ready 86 s later**.

![Memory on the VM as servers start](figures/capacity_memory.png)

*Figure 1. Memory used on the VM while servers were added one at a time. At 7 servers the
VM used 13.4 GiB of the 15.6 GiB Kubernetes can use (85%). The 8th request was held as PENDING until server 1 was stopped.*

### Time until a player can join: under 2 minutes

Ten runs each of a brand-new world (*cold*) and a world restored from Cloud Storage
(*warm*) (`latency.js`, `bots/results/latency-2026-12-04T21-15-19.csv`).

| | Request → READY (median, range) | Request → player in world (median, max) |
|---|---|---|
| New world | 69 s (63–90 s) | 79 s (max 102 s) |
| Restored from Cloud Storage | 51 s (48–75 s) | 65 s (max 92 s) |

Every one of the 20 starts was joinable within the 120 s goal set in the proposal.
Restoring a saved world is about 18 s faster than generating a new one, because the
terrain already exists and only has to be loaded.

![Time to a joinable server](figures/latency_runs.png)

*Figure 2. Each dot is one run. READY times come from the API's own event log; the
API checks pod status every 3 s, so they are accurate to about ±3 s.*

![Where the startup time goes](figures/latency_breakdown.png)

*Figure 3. Most of the wait is the Minecraft server starting; the player's client
connecting adds about 11–12 s.*

### Other verified behaviour

- **Worlds persist across shutdowns.** A block placed in the world survived stop →
  archive to Cloud Storage → restore, tested by hand on the GCP deployment and
  automatically (`persist.js`, 3 cycles) on a local k3s cluster.
- **Idle servers are shut down on time; occupied ones are not.** With a 120 s timeout an
  empty server was stopped after 133 s (local cluster, by hand). In the automated test
  (`reaper.js`, 60 s timeout, 15 s check interval, local cluster) the empty server stopped
  after 69 s (expected 60–75 s), and a server with a bot connected was never stopped.
- **The API recovers from crashes.** Killing the API pod while a server was starting, and
  again while one was stopping, did not leave anything stuck: the restarted API finished
  both operations. (This test found and fixed a real bug.)

---

## Bottlenecks and limits

### 1. Memory on a single VM (the limit that ends up binding)

Each running server used **1.55–1.81 GiB** of its 2 GiB limit (Figure 4), almost all of it
Java heap, and the memory is held even when nobody is playing. With seven servers the VM
used 13.4 GiB of the 15.6 GiB available, about 1.8 GiB of which is k3s itself (measured with
no game servers running). Memory, not CPU, is what a running server costs, so **the number of
servers grows with RAM**: a 32 GB VM would fit roughly twice as many. Lowering the 2 GiB
per-server heap would fit more servers but risks lag or crashes with many players or
large worlds.

![Per-server memory and CPU](figures/per_server_memory.png)

*Figure 4. Memory and CPU of each server at the busiest moment. Idle servers use under
0.1 of a CPU core.*

### 2. CPU reservations, not CPU use

Kubernetes also reported *Insufficient cpu* for the 8th server even though running
servers used only 0.03–0.07 CPU each. That is because each server **reserves** 0.5 CPU,
and 8 × 0.5 plus the cluster's own components exceeds the 4 vCPUs. Here the reservation
and the memory limit happen to run out at the same point; lowering the CPU reservation
would leave memory as the only limit, but would not add servers on this VM.

### 3. Startup is CPU-heavy and partly spent downloading

A starting server uses **about 1.9 CPU cores** (Figure 4: "starting up"), close to its 2-core
limit, for roughly a minute. The capacity test started servers one after another; starting
several at the same moment would make them compete for the VM's 4 cores and each would
take longer (not measured).

Of the ~66 s it took one server to start (from its pod being created to Minecraft's
"Done"), the log shows about **20 s were spent downloading the Paper server jar and
default config files from the internet**. This happens on every start because each pod
begins with an empty disk. Building those files into the container image, or caching them
on the node, would remove most of that time and the dependency on outside websites.

### 4. Ports

Each server needs its own port, and the platform hands out 10 (30100–30109). On this VM
memory runs out at 7 first, but on a larger VM the port range becomes the limit until it
is widened. The proposal's planned extension, `mc-router`, removes this limit by routing
every server through the standard port by hostname.

### 5. One API instance

Server state lives in SQLite on one disk, so only one copy of the API can run. Its work
is light (start/stop requests, a check of each server once a minute), so it is not a
bottleneck at this scale, but it is a single point of failure: while it restarts
(about 10 s), nobody can start or stop servers, though running games are unaffected.
The proposal's Redis extension would allow several API instances.

### 6. One VM

Everything runs on one machine, so the VM's size caps the whole platform, and if the VM
goes down every server goes with it. Saved worlds stay safe in Cloud Storage. Adding VMs
(the proposal's node-autoscaling extension) would raise capacity and remove this single
point of failure.

### Not measured

- **Players per server.** All tests used one bot per server; how many players one server
  can handle before it lags was not tested.
- **Large worlds.** Test worlds were small (0.8–7 MB archives). Larger worlds will take
  longer to archive on shutdown and to restore on start.
