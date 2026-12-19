"""Loads the fault catalog: how to inject each fault, and its real cause."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

REQUIRED_FIELDS = {
    "gitops_value": ("path", "value"),
    "flag": ("flag", "variant"),
    "transient_flag": ("flag", "variant", "duration_s"),
}


@dataclass(frozen=True)
class Injection:
    type: Literal["gitops_value", "flag", "transient_flag"]
    path: str | None = None
    value: Any = None
    flag: str | None = None
    variant: str | None = None
    duration_s: int | None = None

    def __post_init__(self):
        if self.type not in REQUIRED_FIELDS:
            raise ValueError(f"unknown injection type {self.type!r}")
        missing = [name for name in REQUIRED_FIELDS[self.type] if getattr(self, name) is None]
        if missing:
            raise ValueError(f"injection {self.type} needs {', '.join(missing)}")


@dataclass(frozen=True)
class Expected:
    cause: str
    correctif_par_pr: bool
    alertes: list[str]
    composant: str | None = None
    categorie: str | None = None
    rien_a_corriger: bool = False


@dataclass(frozen=True)
class Fault:
    id: str
    nom: str
    injection: Injection
    attendu: Expected


def _load(path: Path) -> Fault:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return Fault(
            id=data["id"],
            nom=data["nom"],
            injection=Injection(**data["injection"]),
            attendu=Expected(**data["attendu"]),
        )
    except KeyError as error:
        raise ValueError(f"{path.name}: missing field {error}") from error
    except (TypeError, ValueError, yaml.YAMLError) as error:
        raise ValueError(f"{path.name}: {error}") from error


def load_faults(faults_dir: Path) -> dict[str, Fault]:
    faults = (_load(path) for path in sorted(faults_dir.glob("*.yaml")))
    return {fault.id: fault for fault in faults}
