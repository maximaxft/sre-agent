"""Un faux modèle de chat et de faux outils MCP, pour faire tourner l'agent sans fournisseur."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool

from sre_mcp.server import TOOL_NAMES


def ai_calls(name: str, args: dict, usage: tuple[int, int] | None = (100, 20)) -> AIMessage:
    msg = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{name}", "type": "tool_call"}])
    if usage:
        msg.usage_metadata = {"input_tokens": usage[0], "output_tokens": usage[1], "total_tokens": sum(usage)}
    return msg


def ai_text(text: str, usage: tuple[int, int] | None = (100, 20)) -> AIMessage:
    msg = AIMessage(content=text)
    if usage:
        msg.usage_metadata = {"input_tokens": usage[0], "output_tokens": usage[1], "total_tokens": sum(usage)}
    return msg


class FakeChat(BaseChatModel):
    """Rend des réponses fixées d'avance ; la dernière se répète si la liste s'épuise."""

    responses: list[AIMessage]
    index: int = 0
    seen: list = []
    bound: list = []

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(list(messages))
        msg = self.responses[min(self.index, len(self.responses) - 1)]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=msg.model_copy(deep=True))])

    def bind_tools(self, tools, **kwargs):
        self.bound.append([t.name for t in tools])
        return self


def tool(name: str, output: str = "{}") -> StructuredTool:
    async def run(**kwargs: Any) -> str:
        return output

    return StructuredTool.from_function(coroutine=run, name=name, description=f"faux {name}",
                                        args_schema={"type": "object", "properties": {}})


def fake_tools(outputs: dict[str, str] | None = None) -> list[StructuredTool]:
    outputs = outputs or {}
    return [tool(n, outputs.get(n, "{}")) for n in TOOL_NAMES]
