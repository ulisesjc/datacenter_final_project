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
