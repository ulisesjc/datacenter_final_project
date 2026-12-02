"""Backup sidecar CLI.

    python worldsync.py restore <server_id>   # init container: pull world into /data
    python worldsync.py backup  <server_id>   # exec'd by the API before shutdown
    python worldsync.py purge   <server_id>   # delete all archives for a server
    python worldsync.py idle                  # sidecar main process: wait for exec calls

`backup` prints a single JSON line on success, e.g.
    {"ok": true, "bytes": 1234567, "sha256": "...", "files": 812}
and exits non-zero on any failure, so the API knows not to delete the pod.
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import sys
import tarfile
import tempfile
import time

import worldstore

DATA_DIR = os.environ.get("DATA_DIR", "/data")
MC_UID = int(os.environ.get("MC_UID", "1000"))
MC_GID = int(os.environ.get("MC_GID", "1000"))

# Top-level entries under /data that the server re-downloads/regenerates on boot.
EXCLUDE_TOP = {"libraries", "versions", "logs", "cache", ".cache", "crash-reports", "bundler", ".rcon-cli.env", ".rcon-cli.yaml"}


def _excluded(rel: str) -> bool:
    top = rel.split("/", 1)[0]
    if top in EXCLUDE_TOP:
        return True
    if "/" not in rel and rel.endswith(".jar"):  # server jar at top level
        return True
    return rel.endswith("session.lock")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(server_id: str, data_dir: str = DATA_DIR, store: worldstore.Store | None = None) -> dict:
    store = store or worldstore.from_env()
    files = 0
    with tempfile.TemporaryDirectory() as tmp:
        archive = os.path.join(tmp, "world.tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            for root, dirs, names in os.walk(data_dir):
                rel_root = os.path.relpath(root, data_dir)
                rel_root = "" if rel_root == "." else rel_root
                dirs[:] = [d for d in dirs if not _excluded(os.path.join(rel_root, d))]
                for name in names:
                    rel = os.path.join(rel_root, name)
                    if _excluded(rel):
                        continue
                    tar.add(os.path.join(root, name), arcname=rel, recursive=False)
                    files += 1
        if files == 0:
            raise RuntimeError(f"nothing to back up in {data_dir}")

        # Verify the archive reads back cleanly before it replaces the last good one.
        with tarfile.open(archive, "r:gz") as tar:
            n = sum(1 for _ in tar)
        if n != files:
            raise RuntimeError(f"archive verification failed: wrote {files} files, read {n}")

        key = worldstore.world_key(server_id)
        if store.exists(key):
            store.copy(key, worldstore.prev_key(server_id))
        store.upload(archive, key)
        return {"ok": True, "bytes": os.path.getsize(archive), "sha256": _sha256(archive), "files": files}


def restore(server_id: str, data_dir: str = DATA_DIR, store: worldstore.Store | None = None, chown: bool = True) -> dict:
    store = store or worldstore.from_env()
    key = worldstore.world_key(server_id)
    if not store.exists(key):
        return {"ok": True, "restored": False}
    with tempfile.TemporaryDirectory() as tmp:
        archive = os.path.join(tmp, "world.tar.gz")
        store.download(key, archive)
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(data_dir, filter="data")  # "data" filter blocks path traversal
            files = len(tar.getmembers())
    if chown:
        for root, dirs, names in os.walk(data_dir):
            for p in [root, *(os.path.join(root, n) for n in dirs + names)]:
                os.lchown(p, MC_UID, MC_GID)
    return {"ok": True, "restored": True, "files": files}


def purge(server_id: str, store: worldstore.Store | None = None) -> dict:
    store = store or worldstore.from_env()
    store.delete(worldstore.world_key(server_id))
    store.delete(worldstore.prev_key(server_id))
    return {"ok": True}


def idle() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        time.sleep(3600)


def main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == "idle":
        idle()
        return 0
    if len(argv) != 2 or argv[0] not in {"restore", "backup", "purge"}:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, server_id = argv
    try:
        result = {"restore": restore, "backup": backup, "purge": purge}[cmd](server_id)
    except Exception as e:  # noqa: BLE001 — report any failure as JSON + non-zero exit
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
