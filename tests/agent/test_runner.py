from pathlib import Path

import yaml

from sre_agent.agent.runner import mcp_server_config
from sre_agent.config import Config, render_init


def test_mcp_server_env_has_no_model_key_and_no_admin_kubeconfig(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("KUBECONFIG", "admin")
    monkeypatch.setenv("SRE_READER_KUBECONFIG", "reader")
    cfg = Config.model_validate(yaml.safe_load(render_init(True, "o/r", {})))
    conf = mcp_server_config(cfg, Path("x/sre-agent.yaml"))["sre"]
    env = conf["env"]
    assert not {"ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "KUBECONFIG"} & set(env)
    assert env["SRE_READER_KUBECONFIG"] == "reader"
    assert conf["transport"] == "stdio" and conf["args"][:2] == ["-m", "sre_mcp.server"]
    assert conf["args"][-1].endswith("sre-agent.yaml")
