"""Une enquête complète : outils MCP en lecture seule, graphe, diagnostic et vérification des preuves."""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool

from sre_agent.agent.diagnosis import Diagnosis, ToolCall, verify_evidence
from sre_agent.agent.graph import Limits, build_graph
from sre_agent.agent.model import load_model
from sre_agent.agent.prompt import alert_prompt, system_prompt
from sre_agent.agent.runbooks import load_runbooks, runbook_tool
from sre_agent.config import PROVIDERS, Config
from sre_mcp.masking import Masker
from sre_mcp.server import TOOL_NAMES

RUNBOOKS_DIR = Path(__file__).resolve().parents[3] / "runbooks"


@dataclass
class InvestigationResult:
    statut: Literal["ok", "invalide", "echec"]
    diagnosis: Optional[Diagnosis] = None
    raw: Any = None
    calls: list[ToolCall] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    evidence: list[bool] = field(default_factory=list)
    tokens: int = 0
    tokens_estimated: bool = False
    cost_usd: Optional[float] = None
    turns: int = 0
    duration_ms: int = 0
    error: str = ""


def _hidden_env() -> set[str]:
    return {"KUBECONFIG"} | {p.key_env for p in PROVIDERS.values() if p.key_env}


def mcp_server_config(config: Config, config_path: Path) -> dict:
    """Le serveur d'outils ne reçoit ni la clé du modèle ni le kubeconfig administrateur."""
    hidden = _hidden_env()
    env = {k: v for k, v in os.environ.items() if k not in hidden}
    reader = config.cluster.kubeconfig_env
    if reader in os.environ:
        env[reader] = os.environ[reader]
    return {"sre": {"transport": "stdio", "command": sys.executable,
                    "args": ["-m", "sre_mcp.server", "--config", str(config_path)], "env": env}}


def masker_of(config: Config) -> Masker:
    m = config.masking
    return Masker(m.hidden_names, m.hidden_terms, m.hidden_attribute_prefixes)


def limits_of(config: Config) -> Limits:
    a = config.agent
    return Limits(a.max_turns, a.max_tokens, a.max_budget_usd, a.pricing)


def _check_tools(tools: list[BaseTool]) -> str:
    names = {t.name for t in tools}
    extra, missing = sorted(names - set(TOOL_NAMES)), sorted(set(TOOL_NAMES) - names)
    if extra:
        return f"le serveur expose un outil inattendu : {', '.join(extra)}"
    if missing:
        return f"il manque des outils au serveur : {', '.join(missing)}"
    return ""


async def _run(payload: dict, config: Config, model: BaseChatModel, tools: list[BaseTool],
               runbooks_dir: Path, start: float) -> InvestigationResult:
    problem = _check_tools(tools)
    if problem:
        return InvestigationResult("echec", error=problem, duration_ms=_ms(start))
    books = load_runbooks(runbooks_dir)
    limits = limits_of(config)
    graph = build_graph(model, list(tools) + [runbook_tool(books)], config.categories(), limits)
    state = await graph.ainvoke(
        {"messages": [SystemMessage(system_prompt(books)), HumanMessage(alert_prompt(masker_of(config).deep(payload)))],
         "turns": 0},
        {"recursion_limit": limits.max_turns * 2 + 10},
    )
    tin, tout = state.get("input_tokens", 0), state.get("output_tokens", 0)
    d = state.get("diagnosis")
    calls = state.get("calls", [])
    return InvestigationResult(
        statut=state.get("statut") or "echec", diagnosis=d, raw=state.get("raw"), calls=calls,
        refused=state.get("refused", []), evidence=verify_evidence(d, calls) if d else [],
        tokens=tin + tout, tokens_estimated=state.get("estimated", False), cost_usd=limits.cost(tin, tout),
        turns=state.get("turns", 0), duration_ms=_ms(start), error=state.get("error", ""),
    )


def describe_error(exc: BaseException) -> str:
    """The innermost cause: the MCP client wraps errors in nested exception groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}"


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


async def investigate(payload: dict, config: Config, config_path: Path, *, model: Optional[BaseChatModel] = None,
                      tools: Optional[list[BaseTool]] = None, runbooks_dir: Path = RUNBOOKS_DIR) -> InvestigationResult:
    start = time.monotonic()
    try:
        model = model if model is not None else load_model(config)
        if tools is not None:
            return await _run(payload, config, model, tools, runbooks_dir, start)
        from langchain_mcp_adapters.client import MultiServerMCPClient
        from langchain_mcp_adapters.tools import load_mcp_tools

        client = MultiServerMCPClient(mcp_server_config(config, config_path))
        async with client.session("sre") as session:
            return await _run(payload, config, model, await load_mcp_tools(session), runbooks_dir, start)
    except Exception as exc:
        return InvestigationResult("echec", error=describe_error(exc), duration_ms=_ms(start))
