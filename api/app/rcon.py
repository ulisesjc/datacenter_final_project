"""Minimal Source RCON client (the protocol Minecraft uses on port 25575).

Packet: <int32 length><int32 request id><int32 type><payload bytes>\\x00\\x00
Types: 3 = login, 2 = command, 0 = response. Little-endian throughout.
"""
from __future__ import annotations

import re
import socket
import struct

LOGIN, COMMAND, RESPONSE = 3, 2, 0


class RconError(Exception):
    pass


def _send(sock: socket.socket, req_id: int, ptype: int, payload: str) -> None:
    body = struct.pack("<ii", req_id, ptype) + payload.encode("utf-8") + b"\x00\x00"
    sock.sendall(struct.pack("<i", len(body)) + body)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise RconError("connection closed")
        buf += chunk
    return buf


def _recv(sock: socket.socket) -> tuple[int, int, str]:
    (length,) = struct.unpack("<i", _recv_exact(sock, 4))
    data = _recv_exact(sock, length)
    req_id, ptype = struct.unpack("<ii", data[:8])
    return req_id, ptype, data[8:-2].decode("utf-8", errors="replace")


def command(host: str, port: int, password: str, cmd: str, timeout: float = 5.0) -> str:
    with socket.create_connection((host, port), timeout=timeout) as sock:
        _send(sock, 1, LOGIN, password)
        req_id, _, _ = _recv(sock)
        if req_id == -1:
            raise RconError("authentication failed")
        _send(sock, 2, COMMAND, cmd)
        _, _, body = _recv(sock)
        return body


_LIST_RE = re.compile(r"There are (\d+)")


def parse_player_count(list_output: str) -> int:
    """Parse the reply to `list`, e.g. 'There are 2 of a max of 20 players online: a, b'."""
    m = _LIST_RE.search(list_output)
    if not m:
        raise RconError(f"unexpected 'list' output: {list_output!r}")
    return int(m.group(1))
