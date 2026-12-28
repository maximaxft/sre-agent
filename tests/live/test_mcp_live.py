"""Runs the real MCP server on the lab (make test-live)."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "sre-agent.yaml"
KUBECONFIG = ROOT / "data" / "sre-reader.kubeconfig"

pytestmark = pytest.mark.live


def server_params():
    from mcp import StdioServerParameters

    if not CONFIG.is_file() or not KUBECONFIG.is_file():
        pytest.skip("run make agent-access and make agent-config first")
    env = {k: v for k, v in os.environ.items() if k != "KUBECONFIG"}
    env["SRE_READER_KUBECONFIG"] = str(KUBECONFIG)
    return StdioServerParameters(command=sys.executable, args=["-m", "sre_mcp.server", "--config", str(CONFIG)],
                                 env=env, cwd=str(ROOT))


async def call_all():
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    async with stdio_client(server_params()) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = sorted(t.name for t in (await session.list_tools()).tools)
            calls = {
                "deployments": ("get_resources", {"kind": "deployments"}),
                "events": ("get_events", {}),
                "metrics": ("query_metrics", {"promql": "up"}),
                "logs": ("search_logs", {"service": "checkout"}),
                "traces": ("get_traces", {"service": "frontend"}),
                "changes": ("get_recent_changes", {}),
            }
            out = {}
            for key, (name, args) in calls.items():
                result = await session.call_tool(name, args)
                out[key] = json.loads(result.content[0].text)
            return names, out


def test_real_server_answers_every_tool_without_leaking_flagd():
    names, out = asyncio.run(call_all())
    assert names == sorted(["get_resources", "get_events", "query_metrics", "search_logs", "get_traces",
                            "get_recent_changes"])
    for key, value in out.items():
        assert "erreur" not in value, (key, value)
        assert "flagd" not in json.dumps(value).lower(), key
    assert any(d["nom"] == "checkout" for d in out["deployments"]["objets"])
    assert out["metrics"]["series"]
    assert isinstance(out["logs"]["lignes"], list)
    assert out["traces"]["traces"]
    assert isinstance(out["changes"]["commits"], list)
