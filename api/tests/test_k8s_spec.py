"""Checks the generated pod/service manifests without needing a cluster."""
from kubernetes import client

from app.config import Settings
from app.k8s import KubeOrchestrator


def orch(**kw) -> KubeOrchestrator:
    o = KubeOrchestrator.__new__(KubeOrchestrator)  # skip kubeconfig loading
    o.s = Settings(**kw)
    return o


def test_pod_spec_local_backend():
    pod = client.ApiClient().sanitize_for_serialization(orch(storage_backend="local").build_pod("abc123"))
    assert pod["metadata"]["name"] == "mc-abc123"
    spec = pod["spec"]
    assert [c["name"] for c in spec["initContainers"]] == ["restore"]
    assert [c["name"] for c in spec["containers"]] == ["minecraft", "backup"]
    mc = spec["containers"][0]
    assert mc["readinessProbe"]["exec"]["command"] == ["mc-health"]
    assert mc["resources"]["limits"]["memory"] == "2Gi"
    env = {e["name"]: e for e in mc["env"]}
    assert env["EULA"]["value"] == "TRUE"
    assert env["RCON_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == "mc-secrets"
    vols = {v["name"] for v in spec["volumes"]}
    assert vols == {"world", "archive"}


def test_pod_spec_gcs_with_key():
    pod = client.ApiClient().sanitize_for_serialization(
        orch(storage_backend="gcs", gcs_bucket="b", gcs_key_secret="gcs-key").build_pod("x")
    )
    vols = {v["name"] for v in pod["spec"]["volumes"]}
    assert vols == {"world", "gcs-key"}
    backup_env = {e["name"]: e.get("value") for e in pod["spec"]["containers"][1]["env"]}
    assert backup_env["GOOGLE_APPLICATION_CREDENTIALS"] == "/var/secrets/gcs/key.json"
    assert backup_env["GCS_BUCKET"] == "b"


def test_service_spec():
    svc = client.ApiClient().sanitize_for_serialization(orch().build_service("x", 30105))
    assert svc["spec"]["type"] == "NodePort"
    assert svc["spec"]["ports"][0]["nodePort"] == 30105
    assert svc["spec"]["selector"] == {"mc-platform/server-id": "x"}
