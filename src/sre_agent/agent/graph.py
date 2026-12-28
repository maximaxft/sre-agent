"""Le graphe LangGraph de l'enquête, écrit à la main pour garder la main sur les outils et les limites.

agent → (guard | submit | ask → agent)* → fin. Le garde n'exécute que les outils autorisés ; les plafonds de
jetons et de coût sont vérifiés après chaque réponse du modèle.

Le diagnostic est lui-même un outil, rendre_diagnostic, lié au modèle dès le premier tour : la liste
d'outils ne change jamais pendant l'enquête et aucun appel n'est forcé. Certains fournisseurs refusent
l'un ou l'autre (un raisonnement lié à la liste d'outils, ou un choix d'outil imposé).
"""

from __future__ import annotations

import operator
from dataclasses import dataclass
from typing import Annotated, Any, Optional, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from sre_agent.agent.diagnosis import (
    Diagnosis,
    InvalidDiagnosis,
    ToolCall,
    diagnosis_model,
    parse_diagnosis,
)
from sre_agent.agent.prompt import diagnosis_request
from sre_agent.agent.runbooks import RUNBOOK_TOOL
from sre_agent.config import Pricing
from sre_mcp.server import TOOL_NAMES

ALLOWED = frozenset(TOOL_NAMES) | {RUNBOOK_TOOL}
DIAG_TOOL = "rendre_diagnostic"
MAX_DIAGNOSIS_ATTEMPTS = 2
CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class Limits:
    max_turns: int = 30
    max_tokens: int = 400_000
    max_budget_usd: float = 1.0
    pricing: Optional[Pricing] = None

    def cost(self, input_tokens: int, output_tokens: int) -> Optional[float]:
        if self.pricing is None:
            return None
        return (input_tokens * self.pricing.input_per_mtok + output_tokens * self.pricing.output_per_mtok) / 1e6


class State(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], add_messages]
    calls: Annotated[list[ToolCall], operator.add]
    refused: Annotated[list[str], operator.add]
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]
    estimated: bool
    turns: int
    attempts: int
    asks: int
    statut: str
    error: str
    diagnosis: Optional[Diagnosis]
    raw: Any


def _chars(messages: list[BaseMessage]) -> int:
    return sum(len(str(m.content)) + len(str(getattr(m, "tool_calls", "") or "")) for m in messages)


def _usage(sent: list[BaseMessage], reply: Optional[BaseMessage]) -> tuple[int, int, bool]:
    usage = getattr(reply, "usage_metadata", None)
    if usage:
        return int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)), False
    return _chars(sent) // CHARS_PER_TOKEN, _chars([reply] if reply else []) // CHARS_PER_TOKEN, True


def _text(output: Any) -> str:
    """La sortie d'un outil en texte : les outils MCP rendent une chaîne ou une liste de blocs."""
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        parts = [b.get("text", "") if isinstance(b, dict) else str(b) for b in output]
        return "\n".join(parts)
    return str(output)


def _raw_of(message: Any) -> Any:
    if isinstance(message, AIMessage):
        if message.tool_calls:
            return message.tool_calls[0]["args"]
        return message.content
    return message


def diagnosis_tool(categories: list[str]) -> BaseTool:
    def rendre_diagnostic(**kwargs: Any) -> str:
        return "reçu"

    return StructuredTool.from_function(
        rendre_diagnostic, name=DIAG_TOOL, args_schema=diagnosis_model(categories), infer_schema=False,
        description="Rends le diagnostic final de l'enquête. Appelle cet outil une seule fois, quand tu as tes preuves.",
    )


def _answer_all(calls: list[dict], text: str) -> list[ToolMessage]:
    return [ToolMessage(text, tool_call_id=c["id"], name=c["name"]) for c in calls]


def build_graph(model: BaseChatModel, tools: list[BaseTool], categories: list[str], limits: Limits):
    by_name = {t.name: t for t in tools if t.name in ALLOWED}
    bound = model.bind_tools(list(by_name.values()) + [diagnosis_tool(categories)])

    async def agent(state: State) -> dict:
        sent = state["messages"]
        reply = await bound.ainvoke(sent)
        i, o, est = _usage(sent, reply)
        update: dict = {"messages": [reply], "turns": state.get("turns", 0) + 1, "input_tokens": i,
                        "output_tokens": o, "estimated": state.get("estimated", False) or est}
        total_in, total_out = state.get("input_tokens", 0) + i, state.get("output_tokens", 0) + o
        cost = limits.cost(total_in, total_out)
        if total_in + total_out > limits.max_tokens:
            update.update(statut="echec", error=f"plafond de jetons atteint ({total_in + total_out} > {limits.max_tokens})")
        elif cost is not None and cost > limits.max_budget_usd:
            update.update(statut="echec", error=f"plafond de coût atteint ({cost:.2f} $ > {limits.max_budget_usd} $)")
        return update

    def after_agent(state: State) -> str:
        if state.get("error"):
            return END
        calls = getattr(state["messages"][-1], "tool_calls", None) or []
        if any(c["name"] == DIAG_TOOL for c in calls):
            return "submit"
        if calls and state.get("turns", 0) < limits.max_turns:
            return "guard"
        return "ask"

    async def guard(state: State) -> dict:
        messages, calls, refused = [], [], []
        for call in state["messages"][-1].tool_calls:
            name, args = call["name"], call.get("args") or {}
            tool = by_name.get(name)
            if tool is None:
                refused.append(name)
                messages.append(ToolMessage(f"outil refusé : {name} n'est pas un outil autorisé ; rien n'a été exécuté",
                                            tool_call_id=call["id"], name=name, status="error"))
                continue
            try:
                output = _text(await tool.ainvoke(args))
            except Exception as exc:  # the investigation goes on: the model sees the error
                output = f"erreur : {type(exc).__name__}: {exc}"
            calls.append(ToolCall(name, dict(args), output))
            messages.append(ToolMessage(output, tool_call_id=call["id"], name=name))
        return {"messages": messages, "calls": calls, "refused": refused}

    def submit(state: State) -> dict:
        calls = state["messages"][-1].tool_calls
        diag = next(c for c in calls if c["name"] == DIAG_TOOL)
        raw = diag.get("args")
        attempts = state.get("attempts", 0) + 1
        try:
            d = parse_diagnosis(raw, categories)
        except InvalidDiagnosis as exc:
            if attempts >= MAX_DIAGNOSIS_ATTEMPTS:
                return {"statut": "invalide", "raw": raw, "error": str(exc), "attempts": attempts}
            others = [c for c in calls if c is not diag]
            answers = [ToolMessage(f"{exc}. Corrige ces points et rappelle {DIAG_TOOL}.", tool_call_id=diag["id"],
                                   name=DIAG_TOOL, status="error")]
            answers += _answer_all(others, f"non exécuté : appel fait en même temps que {DIAG_TOOL}")
            return {"messages": answers, "attempts": attempts}
        return {"statut": "ok", "diagnosis": d, "raw": raw, "attempts": attempts}

    def ask(state: State) -> dict:
        asks = state.get("asks", 0) + 1
        if asks > MAX_DIAGNOSIS_ATTEMPTS:
            return {"statut": "invalide", "raw": _raw_of(state["messages"][-1]), "asks": asks,
                    "error": f"le modèle n'a pas rendu de diagnostic avec {DIAG_TOOL}"}
        pending = getattr(state["messages"][-1], "tool_calls", None) or []
        messages = _answer_all(pending, "non exécuté : nombre maximal de tours atteint")
        messages.append(HumanMessage(diagnosis_request(categories)))
        return {"messages": messages, "asks": asks}

    def after_step(state: State) -> str:
        return END if state.get("statut") else "agent"

    g = StateGraph(State)
    g.add_node("agent", agent)
    g.add_node("guard", guard)
    g.add_node("submit", submit)
    g.add_node("ask", ask)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", after_agent, ["guard", "submit", "ask", END])
    g.add_edge("guard", "agent")
    g.add_conditional_edges("submit", after_step, ["agent", END])
    g.add_conditional_edges("ask", after_step, ["agent", END])
    return g.compile()
