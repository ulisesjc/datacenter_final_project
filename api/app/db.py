"""SQLite persistence for server metadata.

Status changes go through `transition()`, an atomic compare-and-set: it only
succeeds if the server is currently in one of the expected states. That is
what stops two concurrent requests from both starting (or both stopping) the
same server. Every transition is also written to the `events` table.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
import uuid
from typing import Any, Iterable

log = logging.getLogger("db")

STARTING = "STARTING"
PENDING = "PENDING"
READY = "READY"
STOPPING = "STOPPING"
ARCHIVED = "ARCHIVED"
FAILED = "FAILED"

ACTIVE = (STARTING, PENDING, READY, STOPPING)  # states that may hold a pod and a port
STARTABLE = (ARCHIVED, FAILED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS servers (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    owner            TEXT NOT NULL,
    status           TEXT NOT NULL,
    port             INTEGER UNIQUE,
    address          TEXT,
    player_count     INTEGER,
    last_player_seen REAL,
    has_archive      INTEGER NOT NULL DEFAULT 0,
    stop_intent      TEXT,               -- 'archive' | 'purge' while STOPPING
    message          TEXT,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id   TEXT NOT NULL,
    ts          REAL NOT NULL,
    from_status TEXT,
    to_status   TEXT,
    message     TEXT
);
CREATE INDEX IF NOT EXISTS events_server ON events(server_id, id);
"""


class NoPortAvailable(Exception):
    pass


class Database:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._lock = threading.RLock()

    # ---------- helpers ----------
    def _event(self, server_id: str, frm: str | None, to: str | None, message: str | None) -> None:
        self._conn.execute(
            "INSERT INTO events(server_id, ts, from_status, to_status, message) VALUES (?,?,?,?,?)",
            (server_id, time.time(), frm, to, message),
        )
        if frm or to:
            log.info("server=%s %s -> %s %s", server_id, frm, to, message or "")
        else:
            log.info("server=%s %s", server_id, message or "")

    def _free_port(self, ports: range, exclude: set[int] = frozenset()) -> int:
        used = {r[0] for r in self._conn.execute("SELECT port FROM servers WHERE port IS NOT NULL")}
        for p in ports:
            if p not in used and p not in exclude:
                return p
        raise NoPortAvailable(f"all ports {ports.start}-{ports.stop - 1} are in use")

    # ---------- reads ----------
    def get(self, server_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM servers WHERE id=?", (server_id,)).fetchone()
        return dict(row) if row else None

    def list(self, statuses: Iterable[str] | None = None) -> list[dict]:
        with self._lock:
            if statuses:
                statuses = list(statuses)
                marks = ",".join("?" * len(statuses))
                rows = self._conn.execute(
                    f"SELECT * FROM servers WHERE status IN ({marks}) ORDER BY created_at", statuses
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM servers ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def events(self, server_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, from_status, to_status, message FROM events WHERE server_id=? ORDER BY id",
                (server_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- writes ----------
    def create(self, name: str, owner: str, ports: range, exclude: set[int] = frozenset()) -> dict:
        """Insert a new server in STARTING with a freshly allocated port.
        `exclude`: ports taken by something outside this database (see Orchestrator.ports_in_use)."""
        server_id = uuid.uuid4().hex[:8]
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                port = self._free_port(ports, exclude)
                self._conn.execute(
                    "INSERT INTO servers(id,name,owner,status,port,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                    (server_id, name, owner, STARTING, port, now, now),
                )
                self._event(server_id, None, STARTING, f"created by {owner}, port {port}")
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return self.get(server_id)  # type: ignore[return-value]

    def transition(
        self,
        server_id: str,
        expected: Iterable[str],
        new_status: str,
        message: str | None = None,
        allocate_port: range | None = None,
        exclude_ports: set[int] = frozenset(),
        **fields: Any,
    ) -> bool:
        """Atomically move a server to `new_status` iff it is in one of `expected`.

        Extra keyword args become column updates in the same transaction. If
        `allocate_port` is given, a free port from that range is assigned too.
        Returns False (changing nothing) if the current status didn't match.
        """
        expected = list(expected)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT status FROM servers WHERE id=?", (server_id,)).fetchone()
                if row is None or row["status"] not in expected:
                    self._conn.execute("ROLLBACK")
                    return False
                if allocate_port is not None:
                    fields["port"] = self._free_port(allocate_port, exclude_ports)
                fields.update(status=new_status, updated_at=time.time(), message=message)
                cols = ", ".join(f"{k}=?" for k in fields)
                self._conn.execute(f"UPDATE servers SET {cols} WHERE id=?", (*fields.values(), server_id))
                self._event(server_id, row["status"], new_status, message)
                self._conn.execute("COMMIT")
                return True
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def update(self, server_id: str, **fields: Any) -> None:
        """Update non-status columns (player counts, messages...)."""
        if not fields:
            return
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(f"UPDATE servers SET {cols} WHERE id=?", (*fields.values(), server_id))

    def note(self, server_id: str, message: str) -> None:
        """Record a non-transition event (backup size, reaper decision, ...)."""
        with self._lock:
            self._event(server_id, None, None, message)

    def delete(self, server_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM servers WHERE id=?", (server_id,))
            self._event(server_id, None, None, "record deleted")
