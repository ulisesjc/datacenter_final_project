# Presentation video plan (target 6–6½ minutes, limit 4–7)

The rubric's points per section are shown next to each one. Times are approximate; the
script is written to be read at a normal pace (~150 words/min). Everything a slide needs is
in `docs/REPORT.md` and `docs/figures/`.

| # | Section | Rubric points | Time |
|---|---|---|---|
| 1 | Intro | 5 | 0:00–0:15 |
| 2 | Project overview | 15 | 0:15–1:00 |
| 3 | Components and interactions | 25 | 1:00–3:00 |
| 4 | **Live demo** | 15 | 3:00–4:45 |
| 5 | Testing and debugging | 15 | 4:45–5:45 |
| 6 | Workload and bottlenecks | (part of "working system") | 5:45–6:30 |

---

## Slide 1: Title (0:00–0:15)

**On screen:** "On-Demand Game Server Orchestration Platform" · Ulises Cortez · CSCI 4253

> Hi, I'm Ulises Cortez, and this is my final project: an on-demand game server
> orchestration platform that runs Minecraft servers on Kubernetes in Google Cloud.

## Slide 2: The problem and the goal (0:15–1:00)

**On screen:**
- Hosting a server for friends = paying for a machine that's on 24/7
- Most of that time, nobody is playing
- Goal: run a server only while people play, keep the world in between
- Result: one click to a joinable server in under 2 minutes; idle servers shut down;
  worlds saved to Cloud Storage

> When friends want to play Minecraft together, someone has to host a server. Hosting
> companies charge a monthly fee for a machine that runs all day, even though the server
> is empty most of the time. My goal was a platform that uses compute only while people
> are actually playing. From a web page you create a server and get an address to paste
> into Minecraft. When everyone leaves, the platform saves the world to Google Cloud
> Storage and deletes the server's container, so it stops using any compute. Next time
> you click start, your world comes back. It uses the four cloud technologies from my
> proposal: a REST API, containers on Kubernetes, object storage, and a database.

## Slide 3: Architecture (1:00–2:00)

**On screen:** `docs/figures/architecture.png` (full slide)

> Everything runs in a k3s Kubernetes cluster on one Google Compute Engine VM. On the
> left, players use a web browser and the Minecraft client. The web page talks to the
> API pod, a FastAPI REST API, which also runs background workers, an idle reaper, and a
> SQLite database on a persistent volume. To start a server, the API asks the Kubernetes
> API to create a game server pod and a NodePort service, which gives that server its own
> port on the VM. Each game server pod has three containers sharing one volume with the
> world files: a restore container that downloads the saved world from Cloud Storage
> before the game starts, the Minecraft server itself, and a backup sidecar that archives
> and uploads the world when the server shuts down. The API talks to Minecraft over RCON
> to count players and to save the world before a backup.

## Slide 4: How a server starts and stops (2:00–3:00)

**On screen:** the state diagram from REPORT.md section 4.1, plus two short lists:
- **Start:** STARTING → create pod and port → restore world → readiness check → READY + address
- **Stop:** idle 10 min or user → STOPPING → save-all → back up to Cloud Storage → delete pod → ARCHIVED
- **Safety:** a backup failure keeps the server running; if the cluster is full, PENDING;
  the API resumes its work after a crash

> Each server moves through a few states stored in SQLite. Every change is an atomic
> compare-and-set, so two requests can never start or stop the same server twice. When you
> click create, the API returns immediately and does the slow work in the background: it
> creates the pod, the restore container pulls your world, and once Kubernetes' readiness
> check passes the server is READY and the page shows its address. Every minute, the idle
> reaper asks each server how many players are online. After ten minutes empty, it saves
> the world, uploads it, and only then deletes the pod. If the upload fails, the server
> keeps running and it tries again, so a world is never lost. If the VM is full, a new
> server waits as PENDING instead of overloading the machine. And if the API itself
> crashes, it picks up unfinished starts and stops when it comes back.

## Slide 5 / screen recording: Live demo (3:00–4:45)

See the **demo checklist** below. Suggested flow, narrating as you go:

1. **Web page**: log in, click **Create server**. Show it going to STARTING.
2. **Terminal** (`kubectl -n mc-platform get pods -w`): the pod appears and goes
   `Init` → `Running 2/2`. *(Cut or speed up the ~70 s wait in editing, or talk over it.)*
3. **Web page**: READY with the address. Copy it.
4. **Minecraft**: Direct Connect, join, **place a distinctive block** (e.g. a gold block
   next to you).
5. **Web page**: click **Stop**. STOPPING, then ARCHIVED. In the terminal the pod
   disappears.
6. **Terminal**: `gcloud storage ls -l gs://ulises-minecraft/worlds/**` shows the world
   archive that was just uploaded.
7. **Web page**: click **Start**. When READY, rejoin in Minecraft: **the block is still
   there**.
8. *(Optional, 15 s)* Show `GET /servers/<id>/events` or the API log with the state
   changes and timestamps.

> Narration hint for step 6: "the server's compute is gone, but the world is sitting in
> Cloud Storage." For step 7: "and when I start it again, it comes back from storage, block
> and all."

## Slide 6: Testing and debugging (4:45–5:45)

**On screen:**
- Built in stages: simulated cluster → local k3s → GCP, same manifests
- 32 automated tests + Mineflayer bot experiments
- Bugs found (pick 3–4 from REPORT.md section 6.2):
  - Minecraft needed Java 25: found by reproducing the container in Docker
  - Killing the API mid-start broke recovery: found by a crash test, fixed
  - New FastAPI release crash-looped the cloud deploy: found with `kubectl logs --previous`, dependencies pinned
  - Experiment showed 990 s startups: the API's own log showed 70 s; it was the test client's network

> I built this in stages: first the API with a simulated cluster, then a real local k3s
> cluster, then the same deployment on Google Cloud. I debugged with kubectl logs,
> describe and events, and with an event log the API keeps for every state change. There
> are 32 automated tests, and I used Mineflayer bots as fake players for end-to-end
> experiments. Testing found real bugs. *(Tell 2–3 of the bugs, one sentence each.)* My
> favourite: the first capacity run showed servers taking 990 seconds to start, but the
> API's own log said 70. The problem was my test client's connections hanging, not the
> platform. So I switched to measuring with server-side timestamps.

## Slide 7: Workload and bottlenecks (5:45–6:30)

**On screen:** `capacity_memory.png` and `latency_runs.png` side by side, plus:
- 7 servers per e2-standard-4 VM; 8th waits as PENDING
- Joinable in 79 s median (new world), 65 s (restored); max 102 s, all under 2 minutes
- Bottlenecks: memory (~1.8 GiB per server, even idle); ~20 s of each start is
  downloading the server; one VM; one API instance

> On one 16-gigabyte VM, seven servers fit. The eighth is held as PENDING and starts by
> itself when another one stops. Players can join in about 80 seconds for a new world and
> 65 for a restored one, always under two minutes. The main bottleneck is memory: each
> server holds about 1.8 gigabytes even when empty, so capacity scales with RAM. About 20
> seconds of every start is spent downloading the server software, which could be built
> into the image. And everything runs on one VM with one API instance, which is what my
> planned extensions, Redis and node autoscaling, would fix. Thanks for watching.

---

## Demo checklist

**Before recording**
- [ ] Start the VM: `gcloud compute instances start mc-node --zone=us-central1-a`
- [ ] If your IP changed, update the firewall (from your Mac):
      `gcloud compute firewall-rules update mc-platform --source-ranges=$(curl -s ifconfig.me)/32`
- [ ] Open `http://34.122.179.145:30080` and log in (password: on the VM,
      `kubectl -n mc-platform get secret mc-secrets -o jsonpath='{.data.shared-password}' | base64 -d`)
- [ ] In the Minecraft Launcher, use your **26.1.2** installation
- [ ] Terminal 1: `gcloud compute ssh mc-node --zone=us-central1-a`, then
      `kubectl -n mc-platform get pods -w`
- [ ] Terminal 2 (Mac): ready to run `gcloud storage ls -l gs://ulises-minecraft/worlds/**`
- [ ] Do one practice run first, so the Paper download is cached and nothing surprises you
- [ ] Make the browser and terminal fonts large enough to read in the video

**Tips**
- A start takes about 70 s. Cut it in editing ("a minute later…") or explain the
  architecture slide while it runs.
- Don't show the shared password on screen. Log in before you start recording.
- If something fails, the page shows the reason, and that's a fine thing to show too.

**After recording**
- [ ] Delete demo servers you don't want to keep (Delete button)
- [ ] Stop the VM: `gcloud compute instances stop mc-node --zone=us-central1-a`
