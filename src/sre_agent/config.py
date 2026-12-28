"""The sre-agent.yaml file: one validated configuration, no secrets inside."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

CATEGORIES = [
    "limite_memoire",
    "limite_cpu",
    "image_introuvable",
    "variable_erronee",
    "replicas",
    "config_manquante",
    "dependance_injoignable",
    "fuite_memoire",
    "contention",
    "erreur_applicative",
    "autre",
]

# The flags of the OpenTelemetry Demo (chart 0.43.1, ConfigMap flagd-config).
# They name the injected fault in clear, so the lab hides them from the agent.
LAB_FLAG_NAMES = [
    "adFailure",
    "adHighCpu",
    "adManualGc",
    "aiRunawayAgent",
    "aiSlowResponse",
    "cartFailure",
    "cartMetricCardinalityOverflow",
    "emailMemoryLeak",
    "emitRawPii",
    "failedReadinessProbe",
    "imageSlowLoad",
    "intlShippingSlowdown",
    "kafkaConsumerDead",
    "kafkaQueueProblems",
    "loadGeneratorFloodHomepage",
    "paymentFailure",
    "paymentUnreachable",
    "productCatalogFailure",
    "productCatalogLockContention",
    "recommendationCacheFailure",
    "valkeyMemoryPressure",
    "webInteractionSlowdown",
]


@dataclass(frozen=True)
class Provider:
    package: str  # the pip extra: pip install sre-agent[<package>]
    key_env: str | None  # the variable that holds the API key, if any
    default_model: str
    input_per_mtok: float | None  # dollars per million tokens
    output_per_mtok: float | None
    priced_on: str  # when the prices were read on the provider's page


# Order matters: `sre-agent init` picks the first provider whose key is set.
PROVIDERS: dict[str, Provider] = {
    "anthropic": Provider("anthropic", "ANTHROPIC_API_KEY", "claude-sonnet-5-5", 2.0, 10.0, "2026-12-28"),
    "openai": Provider("openai", "OPENAI_API_KEY", "gpt-6.2-sol", 2.0, 10.0, "2026-12-28"),
    "google_genai": Provider("google", "GOOGLE_API_KEY", "gemini-4-hydrogen", 1.5, 7.5, "2026-12-28"),
    "ollama": Provider("ollama", None, "llama3.1", None, None, ""),
}


def provider_of(model: str) -> str:
    return model.split(":", 1)[0]


class ConfigError(Exception):
    pass


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Cluster(_Section):
    kubeconfig_env: str = "KUBECONFIG"
    namespaces: list[str] = Field(default_factory=lambda: ["otel-demo"], min_length=1)


class Pricing(_Section):
    input_per_mtok: float = Field(ge=0)
    output_per_mtok: float = Field(ge=0)


class Agent(_Section):
    model: str = "anthropic:claude-sonnet-5-5"
    max_turns: int = Field(30, ge=1)
    max_tokens: int = Field(400_000, ge=1000)
    max_budget_usd: float = Field(1.0, gt=0)
    pricing: Pricing | None = None
    dedup_minutes: int = Field(60, ge=0)
    data_dir: str = "data"

    @field_validator("model")
    @classmethod
    def _provider_prefix(cls, value: str) -> str:
        provider, _, name = value.partition(":")
        if not provider or not name:
            raise ValueError('use the form "<provider>:<model>", for example "anthropic:claude-sonnet-5-5"')
        return value


class Gitops(_Section):
    repo: str
    branch: str = "main"
    allowed_paths: list[str] = Field(default_factory=lambda: ["otel-demo/**"])
    token_env: str = ""

    @field_validator("repo")
    @classmethod
    def _owner_slash_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.<>-]+/[A-Za-z0-9_.-]+", value):
            raise ValueError('use the form "owner/name", for example "me/sre-lab-gitops"')
        return value


class Masking(_Section):
    hidden_names: list[str] = Field(default_factory=list)
    hidden_terms: list[str] = Field(default_factory=list)
    hidden_attribute_prefixes: list[str] = Field(default_factory=list)


class Diagnosis(_Section):
    extra_categories: list[str] = Field(default_factory=list)


class Memory(_Section):
    enabled: bool = False
    backend: Literal["files"] = "files"
    path: str = "./memory/incidents"
    max_results: int = Field(5, ge=1)
    poll_minutes: int = Field(5, ge=1)
    git_repo: str = ""


class Preprod(_Section):
    kubeconfig_env: str = "SRE_TEST_KUBECONFIG"
    namespace_prefix: str = "sre-test-"


class Ephemeral(_Section):
    host_kubeconfig_env: str = "SRE_TEST_KUBECONFIG"
    namespace_prefix: str = "sre-test-"


class Testing(_Section):
    enabled: bool = True
    target: Literal["", "preprod", "ephemeral"] = ""
    timeout_minutes: int = Field(10, ge=1)
    on_fix_failed: Literal["no_pr", "draft_pr"] = "no_pr"
    fixtures: list[str] = Field(default_factory=list)
    dependencies: dict[str, list[str]] = Field(default_factory=dict)
    allow_same_cluster: bool = False
    preprod: Preprod = Field(default_factory=Preprod)
    ephemeral: Ephemeral = Field(default_factory=Ephemeral)


class Config(_Section):
    cluster: Cluster = Field(default_factory=Cluster)
    agent: Agent = Field(default_factory=Agent)
    gitops: Gitops
    masking: Masking = Field(default_factory=Masking)
    diagnosis: Diagnosis = Field(default_factory=Diagnosis)
    memory: Memory = Field(default_factory=Memory)
    testing: Testing = Field(default_factory=Testing)

    def categories(self) -> list[str]:
        return CATEGORIES + [c for c in self.diagnosis.extra_categories if c not in CATEGORIES]


def load_config(path: Path) -> Config:
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"{path} not found: create it with `sre-agent init`")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must be a YAML mapping")
    try:
        return Config.model_validate(data)
    except ValidationError as error:
        lines = []
        for problem in error.errors():
            where = ".".join(str(part) for part in problem["loc"])
            reason = "unknown key" if problem["type"] == "extra_forbidden" else problem["msg"]
            lines.append(f"  {where}: {reason}")
        raise ConfigError(f"{path} is invalid:\n" + "\n".join(lines)) from None


def load_dotenv(path: Path) -> None:
    """Set the KEY=VALUE lines of a .env file that are not already set."""
    path = Path(path)
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def choose_provider(env: Mapping[str, str]) -> tuple[str, str]:
    """Return the provider to use and why, from the keys that are set."""
    for name, provider in PROVIDERS.items():
        if provider.key_env and env.get(provider.key_env):
            return name, f"{provider.key_env} is set"
    return "anthropic", "no API key found: set ANTHROPIC_API_KEY (or another provider's key) and run init again"


def render_init(lab: bool, repo: str, env: Mapping[str, str]) -> str:
    """The commented sre-agent.yaml written by `sre-agent init`."""
    name, why = choose_provider(env)
    provider = PROVIDERS[name]
    pricing = (
        f"  pricing:                          # dollars per million tokens, read on {provider.priced_on}\n"
        f"    input_per_mtok: {provider.input_per_mtok}\n"
        f"    output_per_mtok: {provider.output_per_mtok}\n"
        if provider.input_per_mtok is not None
        else "  pricing: null                     # unknown: max_budget_usd is not applied\n"
    )
    others = ", ".join(
        f"{n} ({p.key_env or 'no key'})" for n, p in PROVIDERS.items() if n != name
    )
    if lab:
        kubeconfig_env = "SRE_READER_KUBECONFIG"
        names = "[flagd]"
        terms = "\n" + "".join(f"    - {term}\n" for term in LAB_FLAG_NAMES)
        prefixes = "[feature_flag]"
    else:
        kubeconfig_env, names, terms, prefixes = "KUBECONFIG", "[]", " []\n", "[]"
    return f"""\
# sre-agent configuration. Secrets never go here: each one is read from the
# environment variable this file names (or from a .env file, ignored by Git).

cluster:
  kubeconfig_env: {kubeconfig_env}     # variable holding the path of a read-only kubeconfig
  namespaces: [otel-demo]               # namespaces the agent may read

agent:
  model: "{name}:{provider.default_model}"   # chosen because {why}
  # Other providers: {others}. Install one with pip install sre-agent[<extra>].
  max_turns: 30                         # model round trips per investigation
  max_tokens: 400000                    # input + output tokens per investigation
  max_budget_usd: 1.0                   # applied only when pricing is known
{pricing}  dedup_minutes: 60                     # same alert group within this delay: no new investigation
  data_dir: data                        # where alerts and investigations are stored

gitops:
  repo: {repo}           # owner/name of the GitOps repository
  branch: main                          # branch Argo CD deploys
  allowed_paths: ["otel-demo/**"]       # files a fix may touch
  token_env: ""                         # variable holding a read-only GitHub token (optional)

masking:
  hidden_names: {names}                 # objects whose name contains one of these are never shown
  hidden_terms:{terms}  hidden_attribute_prefixes: {prefixes}   # span attributes dropped before the agent sees them

diagnosis:
  extra_categories: []                  # cause categories added to the built-in list

memory:
  enabled: false                        # memory of past incidents (later stage)

testing:
  enabled: true                         # before/after test of a fix (later stage)
  target: ""                            # "", "preprod" or "ephemeral"
"""
