"""sre-agent config check: is everything in place to investigate? Never prints a secret value."""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from pathlib import Path

from sre_agent.config import PROVIDERS, Config, ConfigError, load_config, provider_of

# The LangChain integration package of each provider in PROVIDERS.
PROVIDER_MODULES = {
    "anthropic": "langchain_anthropic",
    "openai": "langchain_openai",
    "google_genai": "langchain_google_genai",
    "ollama": "langchain_ollama",
}


@dataclass(frozen=True)
class Check:
    state: str  # "ok", "fail" or "warn"
    text: str

    def line(self, ascii_only: bool = False) -> str:
        marks = {"ok": "[ok]", "fail": "[x]", "warn": "[!]"} if ascii_only else {"ok": "✓", "fail": "✗", "warn": "!"}
        return marks[self.state] + " " + self.text


def _package_installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def check_model(config: Config) -> list[Check]:
    name = provider_of(config.agent.model)
    provider = PROVIDERS.get(name)
    if provider is None:
        return [Check("warn", f"provider {name} is not in the known list: cannot check its package or its key")]
    checks = []
    if _package_installed(PROVIDER_MODULES[name]):
        checks.append(Check("ok", f"provider {name}: package installed"))
    else:
        checks.append(Check("fail", f"provider {name}: package missing, run pip install sre-agent[{provider.package}]"))
    if provider.key_env:
        if os.environ.get(provider.key_env):
            checks.append(Check("ok", f"{provider.key_env} is set"))
        else:
            checks.append(Check("fail", f"{provider.key_env} is not set: put it in .env or in the environment"))
    else:
        checks.append(_check_ollama())
    return checks


def _check_ollama() -> Check:
    import httpx

    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    if "://" not in host:
        host = "http://" + host
    try:
        httpx.get(f"{host}/api/tags", timeout=5).raise_for_status()
    except Exception as exc:
        return Check("fail", f"the Ollama server does not answer on {host} ({type(exc).__name__})")
    return Check("ok", f"the Ollama server answers on {host}")


def check_reader(config: Config) -> tuple[bool, str]:
    from kubernetes import config as kube_config

    from sre_mcp.server import WriteAccessError, _kube_authz, assert_read_only, load_reader_config

    try:
        path = load_reader_config(config)
    except SystemExit as exc:
        return False, str(exc)
    try:
        api_client = kube_config.new_client_from_config(config_file=str(path))
        assert_read_only(_kube_authz(api_client), config.cluster.namespaces)
    except WriteAccessError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"cannot use {config.cluster.kubeconfig_env}: {type(exc).__name__}"
    return True, f"{config.cluster.kubeconfig_env}: read-only account, no access to Secrets"


def check_gitops(config: Config) -> tuple[bool, str]:
    import httpx

    token = os.environ.get(config.gitops.token_env, "") if config.gitops.token_env else ""
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = httpx.get(f"https://api.github.com/repos/{config.gitops.repo}", headers=headers, timeout=10)
    except httpx.HTTPError as exc:
        return False, f"GitHub unreachable ({type(exc).__name__})"
    if response.status_code != 200:
        return False, f"GitOps repository {config.gitops.repo}: GitHub answered {response.status_code}"
    return True, f"GitOps repository {config.gitops.repo} answers"


def run_checks(config_path: Path) -> list[Check]:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        return [Check("fail", str(exc))]
    checks = [Check("ok", f"{config_path} is valid")]
    checks += check_model(config)
    for probe in (check_reader, check_gitops):
        ok, text = probe(config)
        checks.append(Check("ok" if ok else "fail", text))
    return checks
