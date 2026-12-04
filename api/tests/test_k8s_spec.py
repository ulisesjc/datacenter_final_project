"""Checks the generated pod/service manifests without needing a cluster."""
import json

import pytest
from kubernetes import client
from kubernetes.client.rest import ApiException

from app.config import Settings
from app.k8s import K8sError, KubeOrchestrator, _api_error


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


def test_ops_env_only_when_configured():
    def mc_env(o):
        pod = client.ApiClient().sanitize_for_serialization(o.build_pod("x"))
        return {e["name"]: e.get("value") for e in pod["spec"]["containers"][0]["env"]}

    assert "OPS" not in mc_env(orch())
    # offline mode: names become offline UUIDs (value taken from a real server's log)
    assert mc_env(orch(mc_ops="tester"))["OPS"] == "dd823a0c-b94a-369f-acd6-ddd287e3180e"
    # online mode: names pass through for the image to look up
    assert mc_env(orch(mc_ops="tester, alice", mc_online_mode="TRUE"))["OPS"] == "tester,alice"


def test_pod_spec_gcs_with_key():
    pod = client.ApiClient().sanitize_for_serialization(
        orch(storage_backend="gcs", gcs_bucket="b", gcs_key_secret="gcs-key").build_pod("x")
    )
    vols = {v["name"] for v in pod["spec"]["volumes"]}
    assert vols == {"world", "gcs-key"}
    backup_env = {e["name"]: e.get("value") for e in pod["spec"]["containers"][1]["env"]}
    assert backup_env["GOOGLE_APPLICATION_CREDENTIALS"] == "/var/secrets/gcs/key.json"
    assert backup_env["GCS_BUCKET"] == "b"


class FakeCore:
    """Mimics the apiserver: re-creating a NodePort service whose port is taken
    returns 422 (not 409), which is what broke resume-after-restart."""

    def __init__(self):
        self.services, self.pods = {}, {}

    def _get(self, store, name):
        if name not in store:
            raise ApiException(status=404, reason="Not Found")
        return store[name]

    def read_namespaced_service(self, name, ns):
        return self._get(self.services, name)

    def read_namespaced_pod(self, name, ns):
        return self._get(self.pods, name)

    def create_namespaced_service(self, ns, body):
        port = body.spec.ports[0].node_port
        if any(s.spec.ports[0].node_port == port for s in self.services.values()):
            raise ApiException(status=422, reason="Unprocessable Entity")
        self.services[body.metadata.name] = body

    def create_namespaced_pod(self, ns, body):
        if body.metadata.name in self.pods:
            raise ApiException(status=409, reason="Conflict")
        self.pods[body.metadata.name] = body

    def delete_namespaced_pod(self, name, ns):
        self.pods.pop(name)

    def delete_namespaced_service(self, name, ns):
        self.services.pop(name)


def test_create_is_idempotent_when_resuming_a_start():
    o = orch()
    o.core = FakeCore()
    o.create("abc", 30100)
    o.core.pods.clear()           # API died after creating the service but before the pod
    o.create("abc", 30100)        # resumed by reconcile() on the new API pod
    o.create("abc", 30100)        # and again with both objects present
    assert set(o.core.services) == {"mc-abc"} and set(o.core.pods) == {"mc-abc"}


def test_create_rejects_existing_service_on_other_port():
    o = orch()
    o.core = FakeCore()
    o.create("abc", 30100)
    with pytest.raises(K8sError, match="already exists on port 30100"):
        o.create("abc", 30101)


def test_api_errors_are_one_line():
    e = ApiException(status=422, reason="Unprocessable Entity")
    e.body = json.dumps({"message": 'Service "mc-x" is invalid: provided port is already allocated'})
    assert _api_error(e) == 'Kubernetes API 422: Service "mc-x" is invalid: provided port is already allocated'
    assert _api_error(ApiException(status=500, reason="Internal Server Error")) == \
        "Kubernetes API 500: Internal Server Error"


def test_service_spec():
    svc = client.ApiClient().sanitize_for_serialization(orch().build_service("x", 30105))
    assert svc["spec"]["type"] == "NodePort"
    assert svc["spec"]["ports"][0]["nodePort"] == 30105
    assert svc["spec"]["selector"] == {"mc-platform/server-id": "x"}
