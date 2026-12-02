"""FastAPI entry point: REST API, web page, and the idle-reaper loop."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import worldstore

from . import config
from .db import Database, NoPortAvailable
from .lifecycle import Conflict, Lifecycle, NotFound

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("api")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


class LoginIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    password: str


class CreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)


def build_lifecycle(settings: config.Settings) -> Lifecycle:
    db = Database(settings.db_path)
    store = worldstore.from_env()
    if settings.orchestrator == "kube":
        from .k8s import KubeOrchestrator
        orch = KubeOrchestrator(settings)
    else:
        from .orchestrator import FakeOrchestrator
        orch = FakeOrchestrator(store)
    return Lifecycle(settings, db, orch, store)


def create_app(lc: Lifecycle | None = None, run_reaper: bool = True) -> FastAPI:
    settings = lc.s if lc else config.load()
    lc = lc or build_lifecycle(settings)

    async def reaper_loop() -> None:
        while True:
            await asyncio.sleep(settings.reaper_interval_s)
            try:
                await asyncio.to_thread(lc.reap_once)
            except Exception:  # noqa: BLE001 — never let the loop die
                log.exception("reaper tick failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info("orchestrator=%s storage=%s ports=%s-%s idle_timeout=%ss",
                 settings.orchestrator, settings.storage_backend,
                 settings.port_range_start, settings.port_range_end, settings.idle_timeout_s)
        await asyncio.to_thread(lc.reconcile)
        task = asyncio.create_task(reaper_loop()) if run_reaper else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Minecraft Server Orchestrator", lifespan=lifespan)
    app.state.lc = lc

    # ---------- auth: one shared password, signed bearer token carrying a display name ----------
    def _sign(name: str) -> str:
        return hmac.new(settings.secret_key.encode(), name.encode(), hashlib.sha256).hexdigest()

    def current_user(authorization: str = Header(default="")) -> str:
        token = authorization.removeprefix("Bearer ").strip()
        try:
            b64, sig = token.split(".", 1)
            name = base64.urlsafe_b64decode(b64.encode()).decode()
        except Exception:  # noqa: BLE001
            raise HTTPException(401, "missing or malformed token")
        if not hmac.compare_digest(sig, _sign(name)):
            raise HTTPException(401, "invalid token")
        return name

    def view(row: dict) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "owner": row["owner"],
            "status": row["status"],
            "address": row["address"],
            "port": row["port"],
            "player_count": row["player_count"],
            "last_player_seen": row["last_player_seen"],
            "idle_shutdown_at": (row["last_player_seen"] + settings.idle_timeout_s)
            if row["status"] == "READY" and row["last_player_seen"] else None,
            "has_archive": bool(row["has_archive"]),
            "message": row["message"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def handle(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except NotFound:
            raise HTTPException(404, "server not found")
        except Conflict as e:
            raise HTTPException(409, str(e))
        except NoPortAvailable as e:
            raise HTTPException(503, str(e))

    # ---------- routes ----------
    @app.get("/healthz")
    def healthz():
        return {"ok": True, "time": time.time()}

    @app.post("/login")
    def login(body: LoginIn):
        if not hmac.compare_digest(body.password, settings.shared_password):
            raise HTTPException(401, "wrong password")
        b64 = base64.urlsafe_b64encode(body.name.encode()).decode()
        return {"token": f"{b64}.{_sign(body.name)}", "name": body.name}

    @app.get("/servers")
    def list_servers(user: str = Depends(current_user)):
        return [view(r) for r in lc.db.list()]

    @app.post("/servers", status_code=202)
    def create_server(body: CreateIn, user: str = Depends(current_user)):
        return view(handle(lc.create, body.name, user))

    @app.get("/servers/{server_id}")
    def get_server(server_id: str, user: str = Depends(current_user)):
        row = lc.db.get(server_id)
        if row is None:
            raise HTTPException(404, "server not found")
        return view(row)

    @app.post("/servers/{server_id}/start", status_code=202)
    def start_server(server_id: str, user: str = Depends(current_user)):
        return view(handle(lc.start, server_id))

    @app.post("/servers/{server_id}/stop", status_code=202)
    def stop_server(server_id: str, user: str = Depends(current_user)):
        return view(handle(lc.stop, server_id, f"stopped by {user}"))

    @app.delete("/servers/{server_id}", status_code=202)
    def delete_server(server_id: str, purge: bool = Query(False), user: str = Depends(current_user)):
        row = handle(lc.delete, server_id, purge)
        return view(row) if row else {"id": server_id, "deleted": True}

    @app.get("/servers/{server_id}/events")
    def server_events(server_id: str, user: str = Depends(current_user)):
        return lc.db.events(server_id)

    @app.get("/")
    def index():
        return FileResponse(os.path.join(STATIC_DIR, "index.html"))

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
# Run with:  uvicorn app.main:create_app --factory
