"""Kubernetes-backed orchestrator.

Each game server is one pod + one NodePort service, both named `mc-<id>`:

    pod mc-<id>
      initContainer  restore    (sidecar image) pull world archive -> /data
      container      minecraft  (itzg/minecraft-server) RCON on 25575, readiness = mc-health
      container      backup     (sidecar image) idles; API execs `worldsync.py backup <id>`
      volume         world      emptyDir shared by all three
    service mc-<id>  NodePort <port> -> pod:25565
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid

from kubernetes import client, config
from kubernetes.client.rest import ApiException
from kubernetes.stream import stream

from . import rcon
from .config import Settings
from .orchestrator import BackupError, Phase, PodStatus

log = logging.getLogger("k8s")

MANAGED_LABEL = "app.kubernetes.io/managed-by"
MANAGED_VALUE = "mc-platform"
ID_LABEL = "mc-platform/server-id"
SECRET_NAME = "mc-secrets"   # holds rcon-password (see k8s/secret.example.yaml)
ARCHIVE_MOUNT = "/archive"   # where the local backend's hostPath is mounted in the pod
GCS_KEY_MOUNT = "/var/secrets/gcs"

FAILED_WAIT_REASONS = {
    "CrashLoopBackOff", "ErrImagePull", "ImagePullBackOff", "InvalidImageName",
    "CreateContainerConfigError", "CreateContainerError",
}


def _name(server_id: str) -> str:
    return f"mc-{server_id}"


def offline_uuid(name: str) -> str:
    """The UUID an offline-mode server gives a player: Java's
    UUID.nameUUIDFromBytes("OfflinePlayer:" + name), an MD5-based version-3 UUID."""
    return str(uuid.UUID(bytes=hashlib.md5(f"OfflinePlayer:{name}".encode()).digest(), version=3))


def ops_value(names: str, online_mode: str) -> str:
    """Value for the image's OPS variable. The image looks names up in Mojang's
    online account database, whose UUIDs don't match an offline-mode server's,
    so in offline mode we pass the offline UUIDs instead."""
    entries = [n.strip() for n in names.split(",") if n.strip()]
    if online_mode.upper() != "FALSE":
        return ",".join(entries)
    return ",".join(e if len(e.replace("-", "")) == 32 else offline_uuid(e) for e in entries)


class K8sError(Exception):
    """A Kubernetes API failure, with a one-line message fit for the UI."""


def _api_error(e: ApiException) -> str:
    """ApiException's str() includes every response header; keep just the server's message."""
    try:
        message = json.loads(e.body)["message"]
    except Exception:  # noqa: BLE001 — body missing or not JSON
        message = e.reason
    return f"Kubernetes API {e.status}: {message}"


class KubeOrchestrator:
    def __init__(self, settings: Settings):
        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config()
        self.s = settings
        self.core = client.CoreV1Api()

    # ---------- spec builders ----------
    def _storage_env(self) -> list[client.V1EnvVar]:
        s = self.s
        env = [
            client.V1EnvVar(name="STORAGE_BACKEND", value=s.storage_backend),
            client.V1EnvVar(name="GCS_BUCKET", value=s.gcs_bucket),
            client.V1EnvVar(name="LOCAL_ARCHIVE_DIR", value=ARCHIVE_MOUNT),
            client.V1EnvVar(name="DATA_DIR", value="/data"),
        ]
        if s.gcs_key_secret:
            env.append(client.V1EnvVar(name="GOOGLE_APPLICATION_CREDENTIALS", value=f"{GCS_KEY_MOUNT}/key.json"))
        return env

    def _sidecar_mounts(self) -> list[client.V1VolumeMount]:
        mounts = [client.V1VolumeMount(name="world", mount_path="/data")]
        if self.s.storage_backend == "local":
            mounts.append(client.V1VolumeMount(name="archive", mount_path=ARCHIVE_MOUNT))
        if self.s.gcs_key_secret:
            mounts.append(client.V1VolumeMount(name="gcs-key", mount_path=GCS_KEY_MOUNT, read_only=True))
        return mounts

    def build_pod(self, server_id: str) -> client.V1Pod:
        s = self.s
        labels = {MANAGED_LABEL: MANAGED_VALUE, ID_LABEL: server_id}

        volumes = [client.V1Volume(name="world", empty_dir=client.V1EmptyDirVolumeSource())]
        if s.storage_backend == "local":
            volumes.append(client.V1Volume(
                name="archive",
                host_path=client.V1HostPathVolumeSource(path=s.local_archive_dir, type="DirectoryOrCreate"),
            ))
        if s.gcs_key_secret:
            volumes.append(client.V1Volume(name="gcs-key", secret=client.V1SecretVolumeSource(secret_name=s.gcs_key_secret)))

        restore = client.V1Container(
            name="restore",
            image=s.sidecar_image,
            image_pull_policy=s.image_pull_policy,
            args=["restore", server_id],
            env=self._storage_env(),
            volume_mounts=self._sidecar_mounts(),
            security_context=client.V1SecurityContext(run_as_user=0),  # needs root to chown to uid 1000
        )

        def env(name: str, value: str) -> client.V1EnvVar:
            return client.V1EnvVar(name=name, value=value)

        extra_env = [env("OPS", ops_value(s.mc_ops, s.mc_online_mode))] if s.mc_ops else []
        minecraft = client.V1Container(
            name="minecraft",
            image=s.mc_image,
            image_pull_policy=s.image_pull_policy,
            env=extra_env + [
                env("EULA", "TRUE"),
                env("TYPE", s.mc_type),
                env("VERSION", s.mc_version),
                env("MEMORY", s.mc_memory),
                env("ONLINE_MODE", s.mc_online_mode),
                env("ENABLE_RCON", "true"),
                env("MOTD", f"mc-platform server {server_id}"),
                env("ENABLE_AUTOPAUSE", "false"),
                client.V1EnvVar(
                    name="RCON_PASSWORD",
                    value_from=client.V1EnvVarSource(
                        secret_key_ref=client.V1SecretKeySelector(name=SECRET_NAME, key="rcon-password")
                    ),
                ),
            ],
            ports=[
                client.V1ContainerPort(name="minecraft", container_port=25565),
                client.V1ContainerPort(name="rcon", container_port=25575),
            ],
            resources=client.V1ResourceRequirements(
                requests={"memory": s.mem_request, "cpu": s.cpu_request},
                limits={"memory": s.mem_limit, "cpu": s.cpu_limit},
            ),
            readiness_probe=client.V1Probe(
                _exec=client.V1ExecAction(command=["mc-health"]),
                initial_delay_seconds=20, period_seconds=5, timeout_seconds=5, failure_threshold=3,
            ),
            volume_mounts=[client.V1VolumeMount(name="world", mount_path="/data")],
        )

        backup = client.V1Container(
            name="backup",
            image=s.sidecar_image,
            image_pull_policy=s.image_pull_policy,
            args=["idle"],
            env=self._storage_env(),
            volume_mounts=self._sidecar_mounts(),
            resources=client.V1ResourceRequirements(
                requests={"memory": "64Mi", "cpu": "10m"},
                limits={"memory": "256Mi", "cpu": "500m"},
            ),
        )

        return client.V1Pod(
            metadata=client.V1ObjectMeta(name=_name(server_id), labels=labels),
            spec=client.V1PodSpec(
                init_containers=[restore],
                containers=[minecraft, backup],
                volumes=volumes,
                termination_grace_period_seconds=30,
                restart_policy="Always",
            ),
        )

    def build_service(self, server_id: str, port: int) -> client.V1Service:
        return client.V1Service(
            metadata=client.V1ObjectMeta(
                name=_name(server_id), labels={MANAGED_LABEL: MANAGED_VALUE, ID_LABEL: server_id}
            ),
            spec=client.V1ServiceSpec(
                type="NodePort",
                selector={ID_LABEL: server_id},
                ports=[client.V1ServicePort(name="minecraft", port=25565, target_port=25565, node_port=port)],
            ),
        )

    # ---------- Orchestrator interface ----------
    def create(self, server_id: str, port: int) -> None:
        """Idempotent, so a start can be resumed after an API restart.

        Existing objects are checked for first instead of relying on a 409:
        re-creating a NodePort service that already holds its port fails with
        422 "provided port is already allocated", not 409 AlreadyExists.
        """
        ns = self.s.namespace
        try:
            svc = self._read(self.core.read_namespaced_service, server_id)
            if svc is None:
                self.core.create_namespaced_service(ns, self.build_service(server_id, port))
            elif svc.spec.ports[0].node_port != port:
                raise K8sError(f"service {_name(server_id)} already exists on port "
                               f"{svc.spec.ports[0].node_port}, expected {port}")
            if self._read_pod(server_id) is None:
                self.core.create_namespaced_pod(ns, self.build_pod(server_id))
        except ApiException as e:
            raise K8sError(_api_error(e)) from e

    def _read(self, read_fn, server_id: str):
        try:
            return read_fn(_name(server_id), self.s.namespace)
        except ApiException as e:
            if e.status == 404:
                return None
            raise

    def _read_pod(self, server_id: str) -> client.V1Pod | None:
        return self._read(self.core.read_namespaced_pod, server_id)

    def status(self, server_id: str) -> PodStatus:
        pod = self._read_pod(server_id)
        if pod is None:
            return PodStatus(Phase.MISSING)
        if pod.metadata.deletion_timestamp:
            return PodStatus(Phase.FAILED, "pod is terminating")
        st = pod.status
        if st.phase in ("Failed", "Succeeded"):
            return PodStatus(Phase.FAILED, f"pod phase {st.phase}: {st.reason or ''}")

        for cond in st.conditions or []:
            if cond.type == "PodScheduled" and cond.status == "False" and cond.reason == "Unschedulable":
                return PodStatus(Phase.UNSCHEDULABLE, cond.message or "unschedulable")

        for cs in (st.init_container_statuses or []) + (st.container_statuses or []):
            waiting = cs.state.waiting if cs.state else None
            if waiting and waiting.reason in FAILED_WAIT_REASONS:
                return PodStatus(Phase.FAILED, f"{cs.name}: {waiting.reason}: {waiting.message or ''}")

        mc = next((c for c in st.container_statuses or [] if c.name == "minecraft"), None)
        if mc is not None and mc.ready:
            return PodStatus(Phase.READY)
        return PodStatus(Phase.STARTING, st.phase or "")

    def _exec(self, server_id: str, container: str, command: list[str], timeout: int) -> tuple[int, str, str]:
        resp = stream(
            self.core.connect_get_namespaced_pod_exec,
            _name(server_id), self.s.namespace,
            container=container, command=command,
            stderr=True, stdin=False, stdout=True, tty=False,
            _preload_content=False,
        )
        out, err = [], []
        try:
            resp.run_forever(timeout=timeout)
            out.append(resp.read_stdout() or "")
            err.append(resp.read_stderr() or "")
        finally:
            resp.close()
        code = resp.returncode
        return (code if code is not None else -1), "".join(out), "".join(err)

    def rcon(self, server_id: str, cmd: str) -> str:
        if self.s.rcon_mode == "exec":
            code, out, err = self._exec(server_id, "minecraft", ["rcon-cli", cmd], timeout=15)
            if code != 0:
                raise rcon.RconError(f"rcon-cli exit {code}: {err.strip()}")
            return out
        pod = self._read_pod(server_id)
        if pod is None or not pod.status.pod_ip:
            raise rcon.RconError("pod has no IP")
        return rcon.command(pod.status.pod_ip, 25575, self.s.rcon_password, cmd)

    def backup(self, server_id: str) -> dict:
        code, out, err = self._exec(
            server_id, "backup", ["python", "/app/worldsync.py", "backup", server_id], timeout=600
        )
        last = (out.strip().splitlines() or [""])[-1]
        try:
            result = json.loads(last)
        except json.JSONDecodeError:
            result = {"ok": False, "error": f"unparseable output: {out[-500:]!r} {err[-500:]!r}"}
        if code != 0 or not result.get("ok"):
            raise BackupError(result.get("error") or f"exit code {code}")
        return result

    def delete(self, server_id: str) -> None:
        ns = self.s.namespace
        for fn in (self.core.delete_namespaced_pod, self.core.delete_namespaced_service):
            try:
                fn(_name(server_id), ns)
            except ApiException as e:
                if e.status != 404:
                    raise K8sError(_api_error(e)) from e

    def ports_in_use(self) -> set[int]:
        """Every node port allocated anywhere in the cluster (needs the cluster-wide
        'list services' permission in k8s/rbac.yaml)."""
        svcs = self.core.list_service_for_all_namespaces()
        return {p.node_port for s in svcs.items for p in (s.spec.ports or []) if p.node_port}

    def list_ids(self) -> set[str]:
        pods = self.core.list_namespaced_pod(self.s.namespace, label_selector=f"{MANAGED_LABEL}={MANAGED_VALUE}")
        return {p.metadata.labels[ID_LABEL] for p in pods.items if ID_LABEL in (p.metadata.labels or {})}
