import json
from datetime import datetime, timedelta, timezone

from kubernetes.client import (
    CoreV1Event,
    V1Container,
    V1ContainerState,
    V1ContainerStateTerminated,
    V1ContainerStateWaiting,
    V1ContainerStatus,
    V1Deployment,
    V1DeploymentCondition,
    V1DeploymentList,
    V1DeploymentSpec,
    V1DeploymentStatus,
    V1EnvVar,
    V1EnvVarSource,
    CoreV1EventList,
    V1LabelSelector,
    V1ObjectMeta,
    V1ObjectReference,
    V1Pod,
    V1PodList,
    V1PodSpec,
    V1PodStatus,
    V1PodTemplateSpec,
    V1ResourceRequirements,
    V1SecretKeySelector,
)
from kubernetes.client.exceptions import ApiException

from sre_mcp.kube import KINDS, KubeTools
from sre_mcp.masking import Masker

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


def container(name="checkout", limit="10Mi", env=None):
    return V1Container(
        name=name,
        image=f"ghcr.io/demo:{name}",
        resources=V1ResourceRequirements(limits={"memory": limit}, requests={"memory": "5Mi"}),
        env=env or [],
    )


def pod(name, labels=None, oom=False, waiting=None, env=None):
    state = V1ContainerState(waiting=V1ContainerStateWaiting(reason=waiting)) if waiting else V1ContainerState()
    last = V1ContainerState(terminated=V1ContainerStateTerminated(reason="OOMKilled", exit_code=137)) if oom else None
    return V1Pod(
        metadata=V1ObjectMeta(name=name, labels=labels or {"app": name.split("-")[0]}),
        spec=V1PodSpec(containers=[container(name.split("-")[0], env=env)], node_name="node-1"),
        status=V1PodStatus(
            phase="Running",
            container_statuses=[
                V1ContainerStatus(
                    name=name.split("-")[0], image="ghcr.io/demo", image_id="x", ready=not oom,
                    restart_count=5 if oom else 0, state=state, last_state=last,
                )
            ],
        ),
    )


def deployment(name, updated=1, available=1, progressing="True", env=None):
    return V1Deployment(
        metadata=V1ObjectMeta(name=name, labels={"app": name}, annotations={"deployment.kubernetes.io/revision": "3"}),
        spec=V1DeploymentSpec(
            replicas=1,
            selector=V1LabelSelector(match_labels={"app": name}),
            template=V1PodTemplateSpec(spec=V1PodSpec(containers=[container(name, env=env)])),
        ),
        status=V1DeploymentStatus(
            replicas=2, ready_replicas=available, updated_replicas=updated, available_replicas=available,
            conditions=[V1DeploymentCondition(type="Progressing", status=progressing, reason="ProgressDeadlineExceeded",
                                              message="ReplicaSet has timed out progressing.")],
        ),
    )


def event(obj, reason, message, minutes_ago, kind="Pod", type_="Warning"):
    return CoreV1Event(
        metadata=V1ObjectMeta(name=f"{obj}.1"),
        involved_object=V1ObjectReference(kind=kind, name=obj),
        reason=reason, message=message, type=type_, count=1,
        last_timestamp=NOW - timedelta(minutes=minutes_ago),
    )


class FakeCore:
    def __init__(self, pods=(), events=(), error=None):
        self.pods, self.events, self.error = list(pods), list(events), error

    def list_namespaced_pod(self, namespace, **kw):
        if self.error:
            raise self.error
        return V1PodList(items=self.pods)

    def read_namespaced_pod(self, name, namespace, **kw):
        for p in self.pods:
            if p.metadata.name == name:
                return p
        raise ApiException(status=404, reason="Not Found")

    def list_namespaced_event(self, namespace, **kw):
        return CoreV1EventList(items=self.events)


class FakeApps:
    def __init__(self, deployments=()):
        self.deployments = list(deployments)

    def list_namespaced_deployment(self, namespace, **kw):
        return V1DeploymentList(items=self.deployments)

    def read_namespaced_deployment(self, name, namespace, **kw):
        return next(d for d in self.deployments if d.metadata.name == name)


def tools(core=None, apps=None):
    return KubeTools(core or FakeCore(), apps or FakeApps(), None, Masker(["flagd"], ["paymentFailure"], []),
                     ["otel-demo"], now=lambda: NOW)


def test_oomkilled_pod_shows_reason_and_limit():
    out = tools(FakeCore([pod("checkout-abc", oom=True)])).get_resources("pods")
    assert "OOMKilled" in out and "10Mi" in out and '"redemarrages":5' in out


def test_waiting_reason_is_shown():
    out = tools(FakeCore([pod("recommendation-x", waiting="ImagePullBackOff")])).get_resources("pods")
    assert "ImagePullBackOff" in out


def test_flagd_objects_and_events_are_hidden():
    core = FakeCore(
        [pod("flagd-123", labels={"app.kubernetes.io/name": "flagd"}), pod("cart-1")],
        [event("flagd-123", "BackOff", "restarting", 1), event("cart-1", "Killing", "stop", 1)],
    )
    t = tools(core, FakeApps([deployment("flagd"), deployment("cart")]))
    for out in (t.get_resources("pods"), t.get_events(), t.get_resources("deployments")):
        assert "flagd" not in out.lower()
    assert "cart" in t.get_events()


def test_hidden_object_cannot_be_read_by_name():
    t = tools(FakeCore([pod("flagd-123")]))
    assert "erreur" in json.loads(t.get_resources("pods", name="flagd-123"))


def test_env_from_secret_is_a_reference_not_a_value():
    env = [V1EnvVar(name="DB", value_from=V1EnvVarSource(secret_key_ref=V1SecretKeySelector(name="db", key="url")))]
    out = tools(apps=FakeApps([deployment("checkout", env=env)])).get_resources("deployments", name="checkout")
    assert "secretKeyRef: db/url" in out


def test_secret_like_env_value_is_masked():
    env = [V1EnvVar(name="DB_PASSWORD", value="hunter2"), V1EnvVar(name="PAYMENT_ADDR", value="payment:8080")]
    out = tools(apps=FakeApps([deployment("checkout", env=env)])).get_resources("deployments", name="checkout")
    assert "hunter2" not in out and "payment:8080" in out


def test_namespace_outside_config_is_refused():
    out = json.loads(tools().get_resources("pods", namespace="kube-system"))
    assert "kube-system" in out["erreur"] and "otel-demo" in out["erreur"]


def test_unknown_kind_lists_allowed_kinds():
    out = json.loads(tools().get_resources("secrets"))
    assert all(kind in out["erreur"] for kind in KINDS)


def test_event_window_and_limit_are_bounded():
    events = [event("cart-1", "BackOff", f"n{i}", i) for i in range(500)]
    out = json.loads(tools(FakeCore(events=events)).get_events(minutes=99999, limit=99999))
    assert len(out["evenements"]) <= 200
    assert out["periode_minutes"] == 360
    assert out["evenements"][0]["message"] == "n0"  # newest first


def test_events_filter_by_object_and_type():
    events = [event("cart-1", "BackOff", "a", 1), event("payment-1", "Pulled", "b", 1, type_="Normal")]
    t = tools(FakeCore(events=events))
    assert [e["objet"] for e in json.loads(t.get_events(object_name="cart"))["evenements"]] == ["Pod/cart-1"]
    assert len(json.loads(t.get_events(warnings_only=True))["evenements"]) == 1


def test_api_error_is_reported_as_text():
    out = json.loads(tools(FakeCore(error=ApiException(status=503, reason="Service Unavailable"))).get_resources("pods"))
    assert out == {"erreur": "503 Service Unavailable"}


def test_deployment_summary_shows_stuck_rollout():
    out = json.loads(tools(apps=FakeApps([deployment("recommendation", updated=0, available=1, progressing="False")]))
                     .get_resources("deployments"))
    d = out["objets"][0]
    assert d["replicas"]["a_jour"] == 0 and d["replicas"]["disponibles"] == 1
    assert {"type": "Progressing", "statut": "False", "raison": "ProgressDeadlineExceeded",
            "message": "ReplicaSet has timed out progressing."} in d["conditions"]


def test_list_is_capped_at_50_objects():
    out = json.loads(tools(FakeCore([pod(f"cart-{i}") for i in range(80)])).get_resources("pods"))
    assert len(out["objets"]) == 50 and out["total"] == 80


def test_hidden_names_in_container_names_are_masked():
    p = pod("shipping-1")
    p.status.init_container_statuses = [V1ContainerStatus(
        name="wait-for-flagd", image="busybox", image_id="x", ready=True, restart_count=0, state=V1ContainerState())]
    assert "flagd" not in tools(FakeCore([p])).get_resources("pods").lower()


def test_cut_lists_and_lowered_requests_are_marked():
    out = json.loads(tools(FakeCore([pod(f"cart-{i}") for i in range(80)])).get_resources("pods"))
    assert out["tronque"] is True
    events = [event("cart-1", "BackOff", f"n{i}", i) for i in range(5)]
    out = json.loads(tools(FakeCore(events=events)).get_events(minutes=99999, limit=99999))
    assert out["tronque"] is True and out["bornes"]["minutes"] == {"demande": 99999, "applique": 360}
