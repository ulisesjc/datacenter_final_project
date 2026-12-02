import os
import socket
import struct
import threading

import pytest
import worldstore
import worldsync

from app import rcon


def test_parse_player_count():
    assert rcon.parse_player_count("There are 0 of a max of 20 players online: ") == 0
    assert rcon.parse_player_count("There are 3 of a max of 20 players online: a, b, c") == 3
    with pytest.raises(rcon.RconError):
        rcon.parse_player_count("Unknown command")


def _fake_rcon_server(password: str):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def handle():
        conn, _ = srv.accept()
        with conn:
            for _ in range(2):
                (n,) = struct.unpack("<i", conn.recv(4))
                data = conn.recv(n)
                req_id, ptype = struct.unpack("<ii", data[:8])
                payload = data[8:-2].decode()
                if ptype == rcon.LOGIN:
                    rid = req_id if payload == password else -1
                    body = struct.pack("<ii", rid, 2) + b"\x00\x00"
                else:
                    body = struct.pack("<ii", req_id, 0) + f"echo:{payload}".encode() + b"\x00\x00"
                conn.sendall(struct.pack("<i", len(body)) + body)
                if ptype == rcon.LOGIN and payload != password:
                    return
        srv.close()

    threading.Thread(target=handle, daemon=True).start()
    return srv.getsockname()[1]


def test_rcon_roundtrip():
    port = _fake_rcon_server("secret")
    assert rcon.command("127.0.0.1", port, "secret", "list") == "echo:list"


def test_rcon_bad_password():
    port = _fake_rcon_server("secret")
    with pytest.raises(rcon.RconError):
        rcon.command("127.0.0.1", port, "wrong", "list")


def test_backup_excludes_regenerable_files_and_restores(tmp_path):
    data = tmp_path / "data"
    (data / "world" / "region").mkdir(parents=True)
    (data / "world" / "level.dat").write_bytes(b"level")
    (data / "world" / "region" / "r.0.0.mca").write_bytes(b"chunks")
    (data / "world" / "session.lock").write_bytes(b"")
    (data / "server.properties").write_text("motd=x")
    (data / "paper-1.21.jar").write_bytes(b"jar")
    (data / "libraries" / "x").mkdir(parents=True)
    (data / "libraries" / "x" / "lib.jar").write_bytes(b"lib")
    (data / "logs").mkdir()
    (data / "logs" / "latest.log").write_text("log")

    store = worldstore.LocalStore(str(tmp_path / "archive"))
    result = worldsync.backup("abc", data_dir=str(data), store=store)
    assert result["ok"] and result["files"] == 3

    out = tmp_path / "restored"
    out.mkdir()
    r = worldsync.restore("abc", data_dir=str(out), store=store, chown=False)
    assert r["restored"]
    assert (out / "world" / "region" / "r.0.0.mca").read_bytes() == b"chunks"
    assert not (out / "paper-1.21.jar").exists()
    assert not (out / "libraries").exists()

    # second backup rotates the previous archive
    worldsync.backup("abc", data_dir=str(data), store=store)
    assert store.exists(worldstore.prev_key("abc"))


def test_restore_without_archive_is_noop(tmp_path):
    store = worldstore.LocalStore(str(tmp_path / "archive"))
    assert worldsync.restore("new", data_dir=str(tmp_path), store=store, chown=False) == {"ok": True, "restored": False}


def test_backup_of_empty_dir_fails(tmp_path):
    store = worldstore.LocalStore(str(tmp_path / "archive"))
    with pytest.raises(RuntimeError):
        worldsync.backup("x", data_dir=str(tmp_path), store=store)
    assert not os.path.exists(tmp_path / "archive" / "worlds" / "x")
