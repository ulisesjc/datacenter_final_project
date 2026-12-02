import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "api"))
sys.path.insert(0, os.path.join(ROOT, "sidecar"))

import worldstore  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.lifecycle import Lifecycle  # noqa: E402
from app.orchestrator import FakeOrchestrator  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


@pytest.fixture
def env(tmp_path):
    settings = Settings(
        db_path=str(tmp_path / "test.db"),
        shared_password="pw",
        secret_key="k",
        orchestrator="fake",
        port_range_start=30100,
        port_range_end=30102,
        idle_timeout_s=600,
        reaper_interval_s=60,
        startup_timeout_s=60,
        poll_interval_s=0.01,
        storage_backend="local",
        local_archive_dir=str(tmp_path / "archive"),
    )
    store = worldstore.LocalStore(settings.local_archive_dir)
    orch = FakeOrchestrator(store, ready_after_s=0.05)
    db = Database(settings.db_path)
    clock = FakeClock()
    lc = Lifecycle(settings, db, orch, store, clock=clock)
    yield lc, orch, clock
    lc.join_all()
