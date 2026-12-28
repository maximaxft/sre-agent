"""Le graphe LangGraph de l'enquête, écrit à la main pour garder la main sur les outils et les limites.

agent → (guard → agent)* → diagnose. Le garde n'exécute que les outils autorisés ; les plafonds de jetons
et de coût sont vérifiés après chaque réponse du modèle.
"""

from __future__ import annotations

import operator
from dataclasses import dataclass
from typing import Annotated, Any, Optional, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel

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


def build_graph(model: BaseChatModel, tools: list[BaseTool], categories: list[str], limits: Limits):
    by_name = {t.name: t for t in tools if t.name in ALLOWED}
    bound = model.bind_tools(list(by_name.values()))
    schema = diagnosis_model(categories)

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
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None) and state.get("turns", 0) < limits.max_turns:
            return "guard"
        return "diagnose"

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

    async def diagnose(state: State) -> dict:
        sent = list(state["messages"])
        last = sent[-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            sent += [ToolMessage("non exécuté : nombre maximal de tours atteint", tool_call_id=c["id"], name=c["name"])
                     for c in last.tool_calls]
        sent.append(HumanMessage(diagnosis_request(categories)))
        used_in = used_out = 0
        estimated = state.get("estimated", False)
        raw, error = None, ""
        for _ in range(2):
            out = await model.with_structured_output(schema, include_raw=True).ainvoke(sent)
            if isinstance(out, dict) and "raw" in out:
                reply, parsed = out.get("raw"), out.get("parsed")
            else:
                reply, parsed = None, out
            i, o, est = _usage(sent, reply)
            used_in, used_out, estimated = used_in + i, used_out + o, estimated or (reply is not None and est)
            raw = parsed.model_dump() if isinstance(parsed, BaseModel) else (parsed if parsed is not None else _raw_of(reply))
            try:
                d = parse_diagnosis(parsed if parsed is not None else raw, categories)
            except InvalidDiagnosis as exc:
                error = str(exc)
                sent = sent + [HumanMessage(f"{exc}. Corrige ces points et rends le diagnostic à nouveau.")]
                continue
            return {"statut": "ok", "diagnosis": d, "raw": raw, "input_tokens": used_in,
                    "output_tokens": used_out, "estimated": estimated}
        return {"statut": "invalide", "raw": raw, "error": error, "input_tokens": used_in,
                "output_tokens": used_out, "estimated": estimated}

    g = StateGraph(State)
    g.add_node("agent", agent)
    g.add_node("guard", guard)
    g.add_node("diagnose", diagnose)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", after_agent, ["guard", "diagnose", END])
    g.add_edge("guard", "agent")
    g.add_edge("diagnose", END)
    return g.compile()
