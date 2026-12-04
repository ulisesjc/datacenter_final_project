"""Server lifecycle workflows: provision, stop+archive, purge, idle reaping,
and recovery after an API restart.

Slow work runs in background threads so HTTP requests return immediately.
Correctness under concurrency comes from two things:
  * db.transition() compare-and-set on status, so only one caller wins a state change;
  * a per-server lock around "touch the cluster" steps, so a stop can never
    interleave with a half-finished pod creation.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from typing import Callable

import worldsync
import worldstore

from . import rcon
from .config import Settings
from .db import (ACTIVE, ARCHIVED, FAILED, PENDING, READY, STARTABLE, STARTING, STOPPING, Database)
from .orchestrator import Orchestrator, Phase

log = logging.getLogger("lifecycle")


class Conflict(Exception):
    """The requested action isn't valid in the server's current state."""


class NotFound(Exception):
    pass


class Lifecycle:
    def __init__(self, settings: Settings, db: Database, orch: Orchestrator, store: worldstore.Store,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        self.s = settings
        self.db = db
        self.orch = orch
        self.store = store
        self.clock = clock
        self.sleep = sleep
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._threads: list[threading.Thread] = []

    # ---------- helpers ----------
    def _spawn(self, fn, *args) -> None:
        t = threading.Thread(target=fn, args=args, daemon=True, name=f"{fn.__name__}-{args[0]}")
        self._threads.append(t)
        t.start()

    def join_all(self, timeout: float = 30) -> None:
        """Wait for background work (used by tests and graceful shutdown)."""
        deadline = time.monotonic() + timeout
        while self._threads:
            t = self._threads.pop(0)
            t.join(max(0.0, deadline - time.monotonic()))

    def _get(self, server_id: str) -> dict:
        row = self.db.get(server_id)
        if row is None:
            raise NotFound(server_id)
        return row

    def _address(self, port: int) -> str:
        return f"{self.s.node_address}:{port}"

    def _foreign_ports(self) -> set[int]:
        """Node ports already taken in the cluster (e.g. k3s's Traefik picks two at
        random), so we never hand one out. Best effort: on error, assume none."""
        try:
            return self.orch.ports_in_use()
        except Exception as e:  # noqa: BLE001
            log.warning("could not list node ports in use: %s", e)
            return set()

    # ---------- user actions ----------
    def create(self, name: str, owner: str) -> dict:
        row = self.db.create(name, owner, self.s.ports, exclude=self._foreign_ports())
        self._spawn(self.provision, row["id"])
        return row

    def start(self, server_id: str) -> dict:
        row = self._get(server_id)
        if row["status"] not in STARTABLE:
            raise Conflict(f"server is {row['status']}")
        if not self.db.transition(server_id, STARTABLE, STARTING, allocate_port=self.s.ports,
                                  exclude_ports=self._foreign_ports(),
                                  address=None, player_count=None, stop_intent=None):
            raise Conflict("server changed state concurrently")
        self._spawn(self.provision, server_id)
        return self._get(server_id)

    def stop(self, server_id: str, reason: str = "stopped by user", purge: bool = False) -> dict:
        row = self._get(server_id)
        if row["status"] not in (READY, STARTING, PENDING):
            raise Conflict(f"server is {row['status']}")
        if not self.db.transition(server_id, [row["status"]], STOPPING, message=reason,
                                  stop_intent="purge" if purge else "archive"):
            raise Conflict("server changed state concurrently")
        self._spawn(self.stop_worker, server_id, row["status"])
        return self._get(server_id)

    def delete(self, server_id: str, purge: bool) -> dict | None:
        """DELETE /servers/{id}: shut down (archive) if running; with purge, also
        remove the record and every saved copy of the world."""
        row = self._get(server_id)
        if row["status"] in (READY, STARTING, PENDING):
            return self.stop(server_id, "delete requested", purge=purge)
        if row["status"] == STOPPING:
            raise Conflict("server is already stopping")
        if not purge:
            raise Conflict(f"server is already {row['status']}; pass purge=true to remove it")
        self._purge(server_id)
        return None

    # ---------- background workflows ----------
    def provision(self, server_id: str) -> None:
        with self._locks[server_id]:
            row = self.db.get(server_id)
            if row is None or row["status"] not in (STARTING, PENDING):
                return  # stopped before we got going
            try:
                self.orch.create(server_id, row["port"])
            except Exception as e:  # noqa: BLE001
                log.exception("create failed for %s", server_id)
                self._fail(server_id, f"could not create pod: {e}")
                return

        started = self.clock()
        while True:
            row = self.db.get(server_id)
            if row is None or row["status"] not in (STARTING, PENDING):
                return  # user stopped it, or it already finished
            try:
                st = self.orch.status(server_id)
            except Exception as e:  # noqa: BLE001 — transient API error; keep polling
                log.warning("status check failed for %s: %s", server_id, e)
                st = None

            now = self.clock()
            if st is None:
                pass
            elif st.phase == Phase.READY:
                self.db.transition(server_id, [STARTING, PENDING], READY,
                                   address=self._address(row["port"]), player_count=0,
                                   last_player_seen=now)  # idle clock starts at "ready"
                return
            elif st.phase == Phase.UNSCHEDULABLE:
                if row["status"] == STARTING:
                    self.db.transition(server_id, [STARTING], PENDING, message=f"waiting for capacity: {st.detail}")
                elif now - started > self.s.pending_timeout_s:
                    self._fail(server_id, "gave up waiting for cluster capacity")
                    return
            elif st.phase == Phase.STARTING:
                if row["status"] == PENDING:  # got scheduled: restart the startup clock
                    self.db.transition(server_id, [PENDING], STARTING, message="scheduled")
                    started = now
                elif now - started > self.s.startup_timeout_s:
                    self._fail(server_id, f"not ready after {self.s.startup_timeout_s}s ({st.detail})")
                    return
            else:  # FAILED or MISSING
                self._fail(server_id, f"pod {st.phase.value.lower()}: {st.detail}")
                return
            self.sleep(self.s.poll_interval_s)

    def stop_worker(self, server_id: str, prev_status: str | None) -> None:
        with self._locks[server_id]:
            row = self.db.get(server_id)
            if row is None or row["status"] != STOPPING:
                return
            purge = row["stop_intent"] == "purge"
            try:
                phase = self.orch.status(server_id).phase
            except Exception as e:  # noqa: BLE001
                self._stop_failed(server_id, f"could not read pod status: {e}")
                return

            # Back up only if players could have changed the world: the server
            # was READY (or, after an API restart, the pod is still ready).
            needs_backup = not purge and phase != Phase.MISSING and (
                prev_status == READY or (prev_status is None and phase == Phase.READY)
            )
            if needs_backup:
                try:
                    self.orch.rcon(server_id, "save-off")
                    self.orch.rcon(server_id, "save-all flush")
                except Exception as e:  # noqa: BLE001
                    # Files on disk are still the last autosave; back them up anyway.
                    # The previous archive is kept as world.prev.tar.gz for rollback.
                    self.db.note(server_id, f"save-all over RCON failed ({e}); backing up last autosave")
                try:
                    result = self.orch.backup(server_id)
                except Exception as e:  # noqa: BLE001
                    try:
                        self.orch.rcon(server_id, "save-on")
                    except Exception:  # noqa: BLE001
                        pass
                    self._stop_failed(server_id, f"backup failed, server kept running: {e}")
                    return
                self.db.note(server_id, f"backup ok: {result.get('bytes')} bytes, "
                                        f"{result.get('files')} files, sha256 {str(result.get('sha256'))[:12]}")
                self.db.update(server_id, has_archive=1)

            try:
                self.orch.delete(server_id)
                self._wait_gone(server_id)
            except Exception as e:  # noqa: BLE001
                self._stop_failed(server_id, f"could not delete pod: {e}")
                return

            if purge:
                self._purge(server_id)
            else:
                self.db.transition(server_id, [STOPPING], ARCHIVED, message=row["message"],
                                   port=None, address=None, player_count=None, stop_intent=None)

    def _wait_gone(self, server_id: str, timeout: float = 90) -> None:
        deadline = self.clock() + timeout
        while self.orch.status(server_id).phase != Phase.MISSING:
            if self.clock() > deadline:
                raise TimeoutError("pod still terminating")
            self.sleep(1)

    def _stop_failed(self, server_id: str, message: str) -> None:
        """Abort a stop without losing anything: go back to READY so the reaper retries."""
        log.error("server=%s %s", server_id, message)
        self.db.transition(server_id, [STOPPING], READY, message=message, stop_intent=None)

    def _fail(self, server_id: str, message: str) -> None:
        try:
            self.orch.delete(server_id)
        except Exception:  # noqa: BLE001
            log.exception("cleanup after failure also failed for %s", server_id)
        self.db.transition(server_id, ACTIVE, FAILED, message=message,
                           port=None, address=None, player_count=None, stop_intent=None)

    def _purge(self, server_id: str) -> None:
        worldsync.purge(server_id, store=self.store)
        self.db.delete(server_id)

    # ---------- idle reaper ----------
    def reap_once(self) -> None:
        now = self.clock()
        for row in self.db.list([READY]):
            sid = row["id"]
            try:
                if self.orch.status(sid).phase == Phase.MISSING:
                    self._fail(sid, "pod disappeared (node restart or manual delete); world restored from last archive on next start")
                    continue
                players = rcon.parse_player_count(self.orch.rcon(sid, "list"))
            except Exception as e:  # noqa: BLE001
                # Can't verify it's empty -> never shut it down on this tick.
                log.warning("reaper: could not query %s: %s", sid, e)
                self.db.update(sid, player_count=None)
                continue

            if players > 0:
                self.db.update(sid, player_count=players, last_player_seen=now)
                continue
            self.db.update(sid, player_count=0)
            idle_for = now - (row["last_player_seen"] or row["updated_at"])
            if idle_for >= self.s.idle_timeout_s:
                try:
                    self.stop(sid, reason=f"idle for {int(idle_for)}s (timeout {self.s.idle_timeout_s}s)")
                except Conflict:
                    pass  # someone else is already stopping it

    # ---------- recovery ----------
    def reconcile(self) -> None:
        """Run once at startup: resume work interrupted by an API restart and
        delete pods the database doesn't know about."""
        for row in self.db.list([STARTING, PENDING]):
            self._spawn(self.provision, row["id"])
        for row in self.db.list([STOPPING]):
            self._spawn(self.stop_worker, row["id"], None)
        try:
            known = {r["id"] for r in self.db.list(ACTIVE)}
            for orphan in self.orch.list_ids() - known:
                log.warning("deleting orphan pod for unknown server %s", orphan)
                self.orch.delete(orphan)
        except Exception:  # noqa: BLE001
            log.exception("orphan cleanup failed")
