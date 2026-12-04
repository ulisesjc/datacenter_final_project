"""All runtime settings, read once from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str):
    return field(default_factory=lambda: os.environ.get(name, default))


def _int(name: str, default: int):
    return field(default_factory=lambda: int(os.environ.get(name, default)))


def _float(name: str, default: float):
    return field(default_factory=lambda: float(os.environ.get(name, default)))


@dataclass(frozen=True)
class Settings:
    # --- API / auth ---
    db_path: str = _env("DB_PATH", "./data/servers.db")
    shared_password: str = _env("SHARED_PASSWORD", "changeme")
    secret_key: str = _env("SECRET_KEY", "dev-secret-change-me")

    # --- Orchestration ---
    orchestrator: str = _env("ORCHESTRATOR", "fake")  # fake | kube
    namespace: str = _env("NAMESPACE", "mc-platform")
    node_address: str = _env("NODE_ADDRESS", "localhost")  # what players type in, minus the port
    port_range_start: int = _int("PORT_RANGE_START", 30100)
    port_range_end: int = _int("PORT_RANGE_END", 30109)  # inclusive

    # --- Timing ---
    idle_timeout_s: int = _int("IDLE_TIMEOUT_S", 600)
    reaper_interval_s: int = _int("REAPER_INTERVAL_S", 60)
    startup_timeout_s: int = _int("STARTUP_TIMEOUT_S", 300)
    pending_timeout_s: int = _int("PENDING_TIMEOUT_S", 1800)
    poll_interval_s: float = _float("POLL_INTERVAL_S", 3.0)

    # --- Game server pod ---
    # Minecraft 26.1+ needs Java 25. If you pin MC_VERSION to an older release, a java21 tag also works.
    mc_image: str = _env("MC_IMAGE", "itzg/minecraft-server:java25")
    # Pinned rather than LATEST: (1) Mineflayer test bots only speak versions they
    # have protocol data for (26.3 fails, 26.1.x works); (2) an upgrade can't sneak
    # in between test runs. Worlds can't be opened by an OLDER version than saved them.
    mc_version: str = _env("MC_VERSION", "26.1.2")
    mc_type: str = _env("MC_TYPE", "PAPER")
    mc_memory: str = _env("MC_MEMORY", "1536M")  # JVM heap; keep below MEM_LIMIT
    mc_online_mode: str = _env("MC_ONLINE_MODE", "FALSE")  # FALSE lets Mineflayer bots join
    # Comma-separated usernames made server operators. The persistence experiment needs
    # its bot ("tester") to be op so it can /setblock. In offline mode anyone can claim a
    # name, so only set this while experimenting, with the firewall limited to your IP.
    mc_ops: str = _env("MC_OPS", "")
    mem_request: str = _env("MEM_REQUEST", "2Gi")
    mem_limit: str = _env("MEM_LIMIT", "2Gi")
    cpu_request: str = _env("CPU_REQUEST", "500m")
    cpu_limit: str = _env("CPU_LIMIT", "2")
    sidecar_image: str = _env("SIDECAR_IMAGE", "mc-sidecar:dev")
    image_pull_policy: str = _env("IMAGE_PULL_POLICY", "IfNotPresent")
    rcon_password: str = _env("RCON_PASSWORD", "rcon-dev-password")
    # tcp:  connect to <pod IP>:25575 (API runs inside the cluster)
    # exec: run rcon-cli inside the pod via the k8s exec API (API runs on your laptop)
    rcon_mode: str = _env("RCON_MODE", "tcp")

    # --- World storage ---
    storage_backend: str = _env("STORAGE_BACKEND", "local")  # local | gcs
    gcs_bucket: str = _env("GCS_BUCKET", "")
    gcs_key_secret: str = _env("GCS_KEY_SECRET", "")  # optional k8s secret holding key.json
    local_archive_dir: str = _env("LOCAL_ARCHIVE_DIR", "/var/lib/mc-archive")

    @property
    def ports(self) -> range:
        return range(self.port_range_start, self.port_range_end + 1)


def load() -> Settings:
    return Settings()
