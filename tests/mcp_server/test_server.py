import asyncio
import json

import pytest

from sre_agent.config import Config
from sre_mcp.server import TOOL_NAMES, WriteAccessError, assert_read_only, build_server, load_reader_config

CFG = Config.model_validate({"gitops": {"repo": "me/gitops"}, "cluster": {"kubeconfig_env": "SRE_READER_KUBECONFIG"}})


class FakeKube:
    def __init__(self):
        self.calls = 0

    def get_resources(self, kind, name="", namespace=""):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("boom")
        return json.dumps({"kind": kind})

    def get_events(self, **kw):
        return "{}"


class FakeTelemetry:
    def query_metrics(self, promql, minutes=0):
        return json.dumps({"requete": promql, "minutes": minutes})

    def search_logs(self, **kw):
        return "{}"

    def get_traces(self, service, **kw):
        return "{}"


class FakeChanges:
    def get_recent_changes(self, hours=24, limit=10):
        return json.dumps({"hours": hours})


class FakeAuthz:
    def __init__(self, allowed=()):
        self.allowed = set(allowed)
        self.asked = []

    def __call__(self, verb, resource, namespace):
        self.asked.append((verb, resource, namespace))
        return (verb, resource) in self.allowed


def server():
    return build_server(CFG, FakeKube(), FakeTelemetry(), FakeChanges())


def text(result):
    blocks = result[0] if isinstance(result, tuple) else result
    return blocks[0].text


def test_exactly_the_six_tools_are_exposed():
    tools = asyncio.run(server().list_tools())
    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    assert all(t.description for t in tools)


def test_arguments_reach_the_tool():
    out = asyncio.run(server().call_tool("query_metrics", {"promql": "up", "minutes": 30}))
    assert json.loads(text(out)) == {"requete": "up", "minutes": 30}


def test_a_write_capable_account_is_refused():
    with pytest.raises(WriteAccessError, match="refuse de démarrer"):
        assert_read_only(FakeAuthz(allowed={("create", "pods")}), ["otel-demo"])


def test_secret_readers_are_refused():
    with pytest.raises(WriteAccessError):
        assert_read_only(FakeAuthz(allowed={("get", "secrets")}), ["otel-demo"])


def test_read_only_account_passes():
    authz = FakeAuthz(allowed={("get", "pods"), ("list", "pods")})
    assert_read_only(authz, ["otel-demo", "other"])
    asked = set(authz.asked)
    for verb in ("create", "patch", "delete"):
        for resource in ("pods", "deployments", "configmaps", "secrets"):
            assert (verb, resource, "other") in asked


def test_tool_crash_returns_an_error_and_server_survives():
    s = server()
    first = json.loads(text(asyncio.run(s.call_tool("get_resources", {"kind": "pods"}))))
    assert "erreur" in first and "boom" in first["erreur"]
    second = json.loads(text(asyncio.run(s.call_tool("get_resources", {"kind": "pods"}))))
    assert second == {"kind": "pods"}


def test_missing_kubeconfig_variable_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("SRE_READER_KUBECONFIG", raising=False)
    monkeypatch.setenv("KUBECONFIG", "/admin/config")
    with pytest.raises(SystemExit, match="SRE_READER_KUBECONFIG"):
        load_reader_config(CFG)


def test_kubeconfig_file_must_exist(monkeypatch, tmp_path):
    monkeypatch.setenv("SRE_READER_KUBECONFIG", str(tmp_path / "missing"))
    with pytest.raises(SystemExit, match="missing"):
        load_reader_config(CFG)


class LeakyTelemetry(FakeTelemetry):
    def search_logs(self, **kw):
        raise RuntimeError("Max retries exceeded with url: /proxy/otel-logs-*/_search?source=%2Aflagd%2A token=abcdefgh")

    def get_traces(self, service, **kw):
        return json.dumps({"erreur": "Jaeger injoignable : http://flagd:4000 refused"})


def test_every_tool_answer_goes_through_the_masker_errors_included():
    cfg = Config.model_validate({"gitops": {"repo": "me/gitops"}, "masking": {"hidden_names": ["flagd"]}})
    s = build_server(cfg, FakeKube(), LeakyTelemetry(), FakeChanges())
    for tool, args in (("search_logs", {}), ("get_traces", {"service": "x"})):
        out = text(asyncio.run(s.call_tool(tool, args)))
        assert "flagd" not in out.lower() and "abcdefgh" not in out
        json.loads(out)
