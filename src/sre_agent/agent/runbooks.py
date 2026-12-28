"""Les runbooks : des méthodes d'enquête en Markdown que l'agent lit à la demande."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from langchain_core.tools import BaseTool, StructuredTool

RUNBOOK_TOOL = "read_runbook"


@dataclass(frozen=True)
class Runbook:
    name: str
    description: str
    body: str


def _split(text: str, path: Path) -> tuple[dict, str]:
    if not text.startswith("---"):
        raise ValueError(f"{path.name} : l'en-tête --- name/description manque")
    _, header, body = text.split("---", 2)
    meta = yaml.safe_load(header) or {}
    if not meta.get("name") or not meta.get("description"):
        raise ValueError(f"{path.name} : l'en-tête doit contenir name et description")
    return meta, body.strip()


def load_runbooks(folder: Path) -> dict[str, Runbook]:
    books = {}
    for path in sorted(folder.glob("*.md")):
        meta, body = _split(path.read_text(encoding="utf-8"), path)
        books[str(meta["name"])] = Runbook(str(meta["name"]), str(meta["description"]).strip(), body)
    return books


def runbook_tool(books: dict[str, Runbook]) -> BaseTool:
    def read_runbook(name: str) -> str:
        """Lit un runbook par son nom (voir la liste dans la consigne)."""
        book = books.get(name)
        if book is None:
            return f"runbook inconnu : {name} ; disponibles : {', '.join(sorted(books)) or 'aucun'}"
        return book.body

    return StructuredTool.from_function(read_runbook, name=RUNBOOK_TOOL)
