"""Le diagnostic structuré que rend l'agent, sa validation et la vérification des preuves.

Une preuve n'est retenue que si son extrait figure vraiment dans la sortie de l'outil cité :
c'est ce qui sépare un diagnostic fondé d'une supposition du modèle.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

TOOL_PREFIX = "mcp__sre__"


class InvalidDiagnosis(ValueError):
    """Le diagnostic rendu par le modèle ne respecte pas le format attendu."""


class Preuve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outil: str = Field(description="Nom de l'outil appelé, par exemple get_events.")
    appel: str = Field(max_length=200, description="L'appel tel qu'il a été fait, arguments compris.")
    extrait: str = Field(max_length=500, description="Texte copié tel quel depuis la sortie de l'outil.")


class Correctif(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(max_length=500)
    fichier: Optional[str] = Field(default=None, description="Fichier du dépôt GitOps à modifier.")
    changement: Optional[str] = Field(default=None, max_length=1000, description="Le changement proposé.")


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    statut: Literal["panne", "rien_a_corriger"]
    cause: str = Field(max_length=500, description="La cause racine, en une ou deux phrases.")
    composant: Optional[str] = Field(default=None, description="Le service ou l'objet en cause.")
    categorie: Optional[str] = Field(default=None, description="Une des catégories autorisées.")
    preuves: list[Preuve] = Field(default_factory=list, max_length=10)
    confiance: Literal["faible", "moyenne", "haute"]
    correctif: Optional[Correctif] = None
    incidents_similaires: list[str] = Field(default_factory=list)


@lru_cache(maxsize=32)
def _model_for(categories: tuple[str, ...]) -> type[Diagnosis]:
    category_type = Optional[Literal[categories]] if categories else Optional[str]  # type: ignore[valid-type]
    return create_model(
        "Diagnostic",
        __base__=Diagnosis,
        categorie=(category_type, Field(default=None, description="Une des catégories autorisées.")),
    )


def diagnosis_model(categories: list[str]) -> type[Diagnosis]:
    """Le modèle Pydantic dont le champ categorie n'accepte que les catégories données."""
    return _model_for(tuple(categories))


def output_schema(categories: list[str]) -> dict:
    """Le schéma JSON du diagnostic, catégories énumérées."""
    return diagnosis_model(categories).model_json_schema()


def _as_dict(raw: Any) -> dict:
    if isinstance(raw, BaseModel):
        return raw.model_dump()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise InvalidDiagnosis(f"le diagnostic n'est pas du JSON valide : {exc.msg}") from None
    if not isinstance(raw, dict):
        raise InvalidDiagnosis("le diagnostic doit être un objet JSON")
    return raw


def parse_diagnosis(raw: Any, categories: list[str]) -> Diagnosis:
    """Valide le diagnostic ; lève InvalidDiagnosis avec un message lisible par le modèle."""
    data = _as_dict(raw)
    try:
        d = diagnosis_model(categories).model_validate(data)
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'racine'} : {e['msg']}" for e in exc.errors()
        )
        raise InvalidDiagnosis(f"diagnostic invalide : {errors}") from None
    if d.statut == "panne":
        missing = [f for f in ("composant", "categorie") if not getattr(d, f)]
        if missing:
            raise InvalidDiagnosis(f"une panne doit indiquer : {', '.join(missing)}")
        if not d.preuves:
            raise InvalidDiagnosis("une panne doit citer au moins une preuve")
    return d


@dataclass(frozen=True)
class ToolCall:
    name: str
    input: dict
    output: str


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


# Fields where a tool repeats the agent's own request: quoting them proves nothing.
ECHOED_FIELDS = ("requete", "service", "erreur", "kind", "espace", "depot", "branche")
MIN_EXTRACT_CHARS = 8  # without spaces: "a" or "OK" is found anywhere


def _searchable(output: str) -> str:
    """What a backend actually said: the output without the echoed request, quotes unescaped."""
    try:
        data = json.loads(output)
    except (json.JSONDecodeError, TypeError):
        return _norm(output)
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k not in ECHOED_FIELDS}
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))  # the tools write compact JSON
    return _norm(raw) + "\n" + _norm(raw.replace('\\"', '"').replace("\\n", " "))


def _bare(name: str) -> str:
    return name[len(TOOL_PREFIX):] if name.startswith(TOOL_PREFIX) else name


def verify_evidence(d: Diagnosis, calls: list[ToolCall]) -> list[bool]:
    """Pour chaque preuve : l'outil a-t-il été appelé et l'extrait figure-t-il dans sa sortie ?"""
    outputs: dict[str, list[str]] = {}
    for call in calls:
        outputs.setdefault(_bare(call.name), []).append(_searchable(call.output))
    result = []
    for p in d.preuves:
        needle = _norm(p.extrait)
        long_enough = len(re.sub(r"\s", "", needle)) >= MIN_EXTRACT_CHARS
        result.append(long_enough and any(needle in o for o in outputs.get(_bare(p.outil), [])))
    return result
