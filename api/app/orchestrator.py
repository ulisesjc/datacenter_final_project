"""Orchestrator interface + an in-memory fake.

The lifecycle code only talks to this interface, so it can run against
Kubernetes (`k8s.KubeOrchestrator`) or against `FakeOrchestrator` for unit
tests and for clicking through the UI without a cluster.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

import worldstore
import worldsync


class Phase(str, Enum):
    MISSING = "MISSING"              # no pod exists
    UNSCHEDULABLE = "UNSCHEDULABLE"  # pod exists but cluster has no room (Pending)
    STARTING = "STARTING"            # scheduled, containers starting / world loading
    READY = "READY"                  # readiness probe passing — players can join
    FAILED = "FAILED"                # crashed, image pull error, OOMKilled...


@dataclass
class PodStatus:
    phase: Phase
    detail: str = ""


class BackupError(Exception):
    pass


class Orchestrator(Protocol):
    def create(self, server_id: str, port: int) -> None: ...
    def status(self, server_id: str) -> PodStatus: ...
    def rcon(self, server_id: str, cmd: str) -> str: ...
    def backup(self, server_id: str) -> dict: ...
    def delete(self, server_id: str) -> None: ...
    def list_ids(self) -> set[str]: ...
    def ports_in_use(self) -> set[int]: ...


class FakeOrchestrator:
    """Simulates pods in memory. Worlds live in temp dirs and really go through
    worldsync backup/restore, so persistence logic is exercised end to end."""

    def __init__(self, store: worldstore.Store, ready_after_s: float = 2.0):
        self.store = store
        self.ready_after_s = ready_after_s
        self.capacity: int | None = None          # max concurrent pods; None = unlimited
        self.players: dict[str, int] = {}         # server_id -> online players (tests set this)
        self.fail_backup: set[str] = set()
        self.rcon_down: set[str] = set()
        self.foreign_ports: set[int] = set()      # node ports held by other services (tests set this)
        self._pods: dict[str, dict] = {}
        self._lock = threading.Lock()

    def data_dir(self, server_id: str) -> str:
        return self._pods[server_id]["dir"]

    def create(self, server_id: str, port: int) -> None:
        d = tempfile.mkdtemp(prefix=f"fake-mc-{server_id}-")
        worldsync.restore(server_id, data_dir=d, store=self.store, chown=False)
        level = os.path.join(d, "world", "level.dat")
        if not os.path.exists(level):  # "generate" a new world
            os.makedirs(os.path.dirname(level), exist_ok=True)
            with open(level, "w") as f:
                f.write(f"world for {server_id}\n")
        with self._lock:
            self._pods[server_id] = {"dir": d, "created": time.monotonic(), "port": port}

    def status(self, server_id: str) -> PodStatus:
        with self._lock:
            pod = self._pods.get(server_id)
            if pod is None:
                return PodStatus(Phase.MISSING)
            if self.capacity is not None:
                order = sorted(self._pods, key=lambda k: self._pods[k]["created"])
                if order.index(server_id) >= self.capacity:
                    pod["created"] = time.monotonic()  # clock starts once "scheduled"
                    return PodStatus(Phase.UNSCHEDULABLE, "0/1 nodes are available: Insufficient memory")
            if time.monotonic() - pod["created"] >= self.ready_after_s:
                return PodStatus(Phase.READY)
            return PodStatus(Phase.STARTING, "world loading")

    def rcon(self, server_id: str, cmd: str) -> str:
        if server_id in self.rcon_down or server_id not in self._pods:
            raise ConnectionError("rcon unreachable")
        if cmd == "list":
            n = self.players.get(server_id, 0)
            return f"There are {n} of a max of 20 players online: "
        return "ok"

    def backup(self, server_id: str) -> dict:
        if server_id in self.fail_backup:
            raise BackupError("simulated upload failure")
        return worldsync.backup(server_id, data_dir=self.data_dir(server_id), store=self.store)

    def delete(self, server_id: str) -> None:
        with self._lock:
            pod = self._pods.pop(server_id, None)
        if pod:
            shutil.rmtree(pod["dir"], ignore_errors=True)

    def list_ids(self) -> set[str]:
        with self._lock:
            return set(self._pods)

    def ports_in_use(self) -> set[int]:
        with self._lock:
            return set(self.foreign_ports) | {p["port"] for p in self._pods.values()}
