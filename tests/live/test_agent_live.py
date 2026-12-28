"""The real MCP client on the lab, driven by the fake model: no paid model (make test-live)."""

import asyncio
from pathlib import Path

import pytest

from agent.fakes import FakeChat, ai_calls
from sre_agent.agent.graph import DIAG_TOOL
from sre_agent.agent.runner import investigate, mcp_server_config
from sre_agent.config import load_config
from sre_mcp.server import TOOL_NAMES

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "sre-agent.yaml"
KUBECONFIG = ROOT / "data" / "sre-reader.kubeconfig"

pytestmark = pytest.mark.live

DIAG = {"statut": "rien_a_corriger", "cause": "test de fumée", "composant": None, "categorie": None,
        "preuves": [], "confiance": "faible", "correctif": None}


@pytest.fixture
def lab(monkeypatch):
    if not CONFIG.is_file() or not KUBECONFIG.is_file():
        pytest.skip("run make agent-access and make agent-config first")
    monkeypatch.setenv("SRE_READER_KUBECONFIG", str(KUBECONFIG))
    return load_config(CONFIG)


def test_real_server_exposes_exactly_the_read_tools(lab):
    from langchain_mcp_adapters.client import MultiServerMCPClient

    async def names():
        return sorted(t.name for t in await MultiServerMCPClient(mcp_server_config(lab, CONFIG)).get_tools())

    assert asyncio.run(names()) == sorted(TOOL_NAMES)


def test_graph_runs_on_the_lab_without_leaking_the_flag_service(lab):
    fake = FakeChat(responses=[ai_calls("get_resources", {"kind": "deployments"}), ai_calls(DIAG_TOOL, DIAG)])
    r = asyncio.run(investigate({"alerts": []}, lab, CONFIG, model=fake))
    assert r.statut == "ok", r.error
    out = r.calls[0].output
    assert "checkout" in out and "flagd" not in out.lower()
