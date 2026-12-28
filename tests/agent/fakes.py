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


class _Structured:
    def __init__(self, parent: "FakeChat"):
        self.parent = parent

    async def ainvoke(self, messages: Any, *args: Any, **kwargs: Any) -> dict:
        self.parent.structured_inputs.append(list(messages))
        diag = self.parent.diagnoses[min(self.parent.diag_index, len(self.parent.diagnoses) - 1)]
        self.parent.diag_index += 1
        raw = AIMessage(content="", tool_calls=[{"name": "Diagnostic", "args": diag, "id": "d", "type": "tool_call"}])
        raw.usage_metadata = {"input_tokens": 50, "output_tokens": 50, "total_tokens": 100}
        return {"raw": raw, "parsed": None, "parsing_error": None}


class FakeChat(BaseChatModel):
    """Rend des réponses fixées d'avance ; la dernière se répète si la liste s'épuise."""

    responses: list[AIMessage]
    diagnoses: list[dict] = []
    index: int = 0
    diag_index: int = 0
    structured_calls: int = 0
    structured_inputs: list = []
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(list(messages))
        msg = self.responses[min(self.index, len(self.responses) - 1)]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=msg.model_copy(deep=True))])

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        self.structured_calls += 1
        return _Structured(self)


def tool(name: str, output: str = "{}") -> StructuredTool:
    async def run(**kwargs: Any) -> str:
        return output

    return StructuredTool.from_function(coroutine=run, name=name, description=f"faux {name}",
                                        args_schema={"type": "object", "properties": {}})


def fake_tools(outputs: dict[str, str] | None = None) -> list[StructuredTool]:
    outputs = outputs or {}
    return [tool(n, outputs.get(n, "{}")) for n in TOOL_NAMES]
