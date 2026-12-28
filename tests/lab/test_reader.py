from pathlib import Path

import pytest
import yaml

from sre_lab.reader import build_kubeconfig, write_reader_kubeconfig

ROOT = Path(__file__).resolve().parents[2]


def load_manifests(path):
    return [doc for doc in yaml.safe_load_all((ROOT / path).read_text(encoding="utf-8")) if doc]


def rules():
    docs = load_manifests("lab/rbac/reader.yaml")
    return [rule for doc in docs if doc["kind"] in ("Role", "ClusterRole") for rule in doc["rules"]]


def test_reader_role_only_reads():
    for rule in rules():
        assert set(rule["verbs"]) <= {"get", "list", "watch"}


def test_reader_cannot_see_secrets_or_configmaps():
    resources = {r for rule in rules() for r in rule["resources"]}
    assert not resources & {"secrets", "configmaps", "*"}
    assert all("*" not in rule.get("apiGroups", []) for rule in rules())


def test_proxy_is_limited_to_the_three_backends():
    proxy = [r for r in rules() if "services/proxy" in r["resources"]]
    assert len(proxy) == 1 and proxy[0]["resources"] == ["services/proxy"]
    assert proxy[0]["resourceNames"] == ["prometheus:9090", "opensearch:9200", "jaeger:16686"]
    assert proxy[0]["verbs"] == ["get"]


def test_bindings_point_to_the_reader_account():
    docs = load_manifests("lab/rbac/reader.yaml")
    for doc in docs:
        if doc["kind"] in ("RoleBinding", "ClusterRoleBinding"):
            assert doc["subjects"] == [{"kind": "ServiceAccount", "name": "sre-agent-reader", "namespace": "sre-agent"}]


def test_kubeconfig_uses_the_token_and_one_context():
    cfg = yaml.safe_load(build_kubeconfig("https://127.0.0.1:6443", "Q0E=", "tok"))
    assert cfg["users"][0]["user"]["token"] == "tok"
    assert cfg["current-context"] == "sre-agent-reader" and len(cfg["contexts"]) == 1
    assert cfg["clusters"][0]["cluster"]["certificate-authority-data"] == "Q0E="


class FakeKubectl:
    def __init__(self, token_after=0):
        self.calls = 0
        self.token_after = token_after

    def run(self, args, cwd=None, stdin=None):
        if args[:3] == ["kubectl", "config", "view"]:
            return '{"clusters":[{"cluster":{"server":"https://127.0.0.1:6443","certificate-authority-data":"Q0E="}}]}'
        self.calls += 1
        return "dG9r" if self.calls > self.token_after else ""


def test_written_file_waits_for_the_token(tmp_path):
    target = tmp_path / "reader.kubeconfig"
    write_reader_kubeconfig(FakeKubectl(token_after=2), target, sleep=lambda s: None)
    assert yaml.safe_load(target.read_text())["users"][0]["user"]["token"] == "tok"


def test_token_that_never_comes_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="token"):
        write_reader_kubeconfig(FakeKubectl(token_after=10**6), tmp_path / "k", sleep=lambda s: None)
