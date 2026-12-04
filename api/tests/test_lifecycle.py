import os
import threading

import pytest
import worldstore

from app.db import ARCHIVED, FAILED, PENDING, READY, STARTING, NoPortAvailable
from app.lifecycle import Conflict


def wait_ready(lc, sid):
    lc.join_all()
    return lc.db.get(sid)


def test_create_becomes_ready_with_address(env):
    lc, orch, _ = env
    row = lc.create("survival", "alice")
    assert row["status"] == STARTING and row["port"] == 30100
    row = wait_ready(lc, row["id"])
    assert row["status"] == READY
    assert row["address"] == "localhost:30100"


def test_stop_archives_world_and_releases_port(env):
    lc, orch, _ = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    lc.stop(sid)
    lc.join_all()
    row = lc.db.get(sid)
    assert row["status"] == ARCHIVED
    assert row["port"] is None and row["has_archive"] == 1
    assert sid not in orch.list_ids()
    assert lc.store.exists(worldstore.world_key(sid))


def test_world_change_survives_many_cycles(env):
    """Persistence criterion: a change made in the world survives stop/start."""
    lc, orch, _ = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    for i in range(5):
        marker = os.path.join(orch.data_dir(sid), "world", "placed_block.txt")
        with open(marker, "a") as f:
            f.write(f"block {i}\n")
        lc.stop(sid)
        lc.join_all()
        lc.start(sid)
        wait_ready(lc, sid)
        with open(os.path.join(orch.data_dir(sid), "world", "placed_block.txt")) as f:
            assert f.read().splitlines() == [f"block {j}" for j in range(i + 1)]


def test_failed_backup_keeps_server_running(env):
    lc, orch, _ = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    orch.fail_backup.add(sid)
    lc.stop(sid)
    lc.join_all()
    row = lc.db.get(sid)
    assert row["status"] == READY
    assert "backup failed" in row["message"]
    assert sid in orch.list_ids()  # pod NOT deleted -> no data loss


def test_reaper_stops_idle_server_after_timeout(env):
    lc, orch, clock = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    clock.advance(599)
    lc.reap_once()
    assert lc.db.get(sid)["status"] == READY
    clock.advance(2)
    lc.reap_once()
    lc.join_all()
    assert lc.db.get(sid)["status"] == ARCHIVED
    assert "idle" in lc.db.get(sid)["message"]


def test_reaper_never_stops_server_with_players(env):
    lc, orch, clock = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    orch.players[sid] = 2
    for _ in range(30):
        clock.advance(60)
        lc.reap_once()
    assert lc.db.get(sid)["status"] == READY
    assert lc.db.get(sid)["player_count"] == 2


def test_reaper_skips_server_it_cannot_query(env):
    lc, orch, clock = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    orch.rcon_down.add(sid)
    clock.advance(10_000)
    lc.reap_once()
    assert lc.db.get(sid)["status"] == READY


def test_idle_clock_resets_when_players_leave(env):
    lc, orch, clock = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    orch.players[sid] = 1
    clock.advance(500)
    lc.reap_once()          # player seen at t+500
    orch.players[sid] = 0
    clock.advance(500)
    lc.reap_once()          # idle only 500s
    assert lc.db.get(sid)["status"] == READY


def test_ports_are_unique_and_exhaustion_is_reported(env):
    lc, orch, _ = env
    ids = [lc.create(f"s{i}", "a")["id"] for i in range(3)]
    ports = {lc.db.get(i)["port"] for i in ids}
    assert ports == {30100, 30101, 30102}
    with pytest.raises(NoPortAvailable):
        lc.create("one-too-many", "a")


def test_ports_held_by_other_services_are_skipped(env):
    """k3s's Traefik grabs random node ports; we must never hand those out."""
    lc, orch, _ = env
    orch.foreign_ports = {30100}
    sid = lc.create("s", "a")["id"]
    assert lc.db.get(sid)["port"] == 30101
    wait_ready(lc, sid)
    lc.stop(sid)
    lc.join_all()
    orch.foreign_ports = {30100, 30101}
    lc.start(sid)                       # restart allocates again, also skipping foreign ports
    assert lc.db.get(sid)["port"] == 30102
    lc.join_all()


def test_port_listing_failure_does_not_block_creation(env):
    lc, orch, _ = env
    orch.ports_in_use = lambda: (_ for _ in ()).throw(RuntimeError("forbidden"))
    sid = lc.create("s", "a")["id"]
    assert lc.db.get(sid)["port"] == 30100
    lc.join_all()


def test_unschedulable_reports_pending_then_starts(env):
    lc, orch, _ = env
    orch.capacity = 1
    a = lc.create("a", "x")["id"]
    wait_ready(lc, a)
    b = lc.create("b", "x")["id"]
    # let provision observe the unschedulable pod
    for _ in range(200):
        if lc.db.get(b)["status"] == PENDING:
            break
        threading.Event().wait(0.01)
    assert lc.db.get(b)["status"] == PENDING
    lc.stop(a)
    lc.join_all()
    assert lc.db.get(b)["status"] == READY


def test_double_start_and_stop_conflict(env):
    lc, orch, _ = env
    sid = lc.create("s", "a")["id"]
    with pytest.raises(Conflict):
        lc.start(sid)  # already starting
    wait_ready(lc, sid)
    lc.stop(sid)
    with pytest.raises(Conflict):
        lc.stop(sid)   # already stopping
    lc.join_all()


def test_purge_removes_record_and_archives(env):
    lc, orch, _ = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    lc.stop(sid)
    lc.join_all()
    lc.delete(sid, purge=True)
    assert lc.db.get(sid) is None
    assert not lc.store.exists(worldstore.world_key(sid))


def test_pod_disappearing_marks_failed(env):
    lc, orch, _ = env
    sid = lc.create("s", "a")["id"]
    wait_ready(lc, sid)
    orch.delete(sid)
    lc.reap_once()
    row = lc.db.get(sid)
    assert row["status"] == FAILED and row["port"] is None


def test_reconcile_deletes_orphans_and_resumes_starts(env):
    lc, orch, _ = env
    orch.create("ghost", 30199)
    sid = lc.db.create("s", "a", lc.s.ports)["id"]  # STARTING, but no provision thread
    lc.reconcile()
    lc.join_all()
    assert "ghost" not in orch.list_ids()
    assert lc.db.get(sid)["status"] == READY
