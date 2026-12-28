"""The read-only MCP server (security barrier 2).

Run as: python -m sre_mcp.server --config sre-agent.yaml
It loads only the kubeconfig named by cluster.kubeconfig_env, refuses to start
if that account can write or read Secrets, and exposes six read tools.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Callable

from mcp.server.fastmcp import FastMCP

from sre_agent.config import Config, ConfigError, load_config
from sre_mcp.masking import Masker, finish

TOOL_NAMES = ("get_resources", "get_events", "query_metrics", "search_logs", "get_traces", "get_recent_changes")
WRITE_VERBS = ("create", "patch", "delete")
GUARDED_RESOURCES = {"pods": "", "deployments": "apps", "configmaps": "", "secrets": ""}

# can_i(verb, resource, namespace) -> bool
Authz = Callable[[str, str, str], bool]


class WriteAccessError(RuntimeError):
    pass


def assert_read_only(authz: Authz, namespaces: list[str]) -> None:
    """Refuse an account that can write, or read Secrets, in a watched namespace."""
    allowed = []
    for namespace in namespaces:
        for verb in WRITE_VERBS:
            for resource in GUARDED_RESOURCES:
                if authz(verb, resource, namespace):
                    allowed.append(f"{verb} {resource} in {namespace}")
        if authz("get", "secrets", namespace):
            allowed.append(f"get secrets in {namespace}")
    if allowed:
        raise WriteAccessError(
            "ce compte peut écrire ou lire des Secrets, le serveur MCP refuse de démarrer : " + ", ".join(allowed)
        )


def load_reader_config(config: Config) -> Path:
    """The path of the read-only kubeconfig; never falls back to ~/.kube/config."""
    variable = config.cluster.kubeconfig_env
    value = os.environ.get(variable, "")
    if not value:
        raise SystemExit(f"{variable} is not set: it must name the read-only kubeconfig (see make agent-access)")
    path = Path(value)
    if not path.is_file():
        raise SystemExit(f"{variable} names {path}, which does not exist")
    return path


def _safe(call: Callable[[], str], masker: Masker) -> str:
    """The single exit of every tool: errors included, nothing leaves without the masker."""
    try:
        out = call()
    except Exception as error:  # a tool must never take the server down
        out = finish({"erreur": f"{type(error).__name__}: {error}"[:500]})
    return masker.text(out)


def build_server(config: Config, kube, telemetry, changes) -> FastMCP:
    server = FastMCP("sre")
    m = config.masking
    masker = Masker(m.hidden_names, m.hidden_terms, m.hidden_attribute_prefixes)

    @server.tool()
    def get_resources(kind: str, name: str = "", namespace: str = "") -> str:
        """State of Kubernetes objects. kind: pods, deployments, replicasets, statefulsets,
        daemonsets, services, endpoints, jobs or nodes. Without name: a summary of at most
        50 objects; with name: the detail of one object (containers, limits, env, conditions)."""
        return _safe(lambda: kube.get_resources(kind=kind, name=name, namespace=namespace), masker)

    @server.tool()
    def get_events(object_name: str = "", namespace: str = "", minutes: int = 60,
                   warnings_only: bool = False, limit: int = 50) -> str:
        """Kubernetes events, newest first. minutes: 1-360, limit: 1-200.
        object_name keeps events whose object name contains it."""
        return _safe(lambda: kube.get_events(object_name=object_name, namespace=namespace, minutes=minutes,
                                             warnings_only=warnings_only, limit=limit), masker)

    @server.tool()
    def query_metrics(promql: str, minutes: int = 0) -> str:
        """A PromQL query on Prometheus. minutes=0: instant value; otherwise a range of
        1-360 minutes with at most 60 points. At most 20 series."""
        return _safe(lambda: telemetry.query_metrics(promql=promql, minutes=minutes), masker)

    @server.tool()
    def search_logs(service: str = "", text: str = "", minutes: int = 15, severity: str = "",
                    limit: int = 50) -> str:
        """Application logs, newest first. service: exact service name; text: a phrase in the
        message; severity: e.g. error. minutes: 1-120, limit: 1-200, messages cut at 500 chars."""
        return _safe(lambda: telemetry.search_logs(service=service, text=text, minutes=minutes,
                                                   severity=severity, limit=limit), masker)

    @server.tool()
    def get_traces(service: str, minutes: int = 15, errors_only: bool = False, limit: int = 5) -> str:
        """Recent traces of a service from Jaeger: spans with duration, status, attributes and
        exceptions. minutes: 1-60, limit: 1-20 traces, at most 50 spans per trace."""
        return _safe(lambda: telemetry.get_traces(service=service, minutes=minutes,
                                                  errors_only=errors_only, limit=limit), masker)

    @server.tool()
    def get_recent_changes(hours: int = 24, limit: int = 10) -> str:
        """Recent commits of the GitOps repository with their diff. hours: 1-168, limit: 1-30,
        diffs cut at 4000 characters per commit."""
        return _safe(lambda: changes.get_recent_changes(hours=hours, limit=limit), masker)

    return server


def _kube_authz(api_client) -> Authz:
    from kubernetes import client

    authorization = client.AuthorizationV1Api(api_client)

    def can_i(verb: str, resource: str, namespace: str) -> bool:
        review = client.V1SelfSubjectAccessReview(
            spec=client.V1SelfSubjectAccessReviewSpec(
                resource_attributes=client.V1ResourceAttributes(
                    verb=verb, resource=resource, namespace=namespace, group=GUARDED_RESOURCES.get(resource, "")
                )
            )
        )
        return bool(authorization.create_self_subject_access_review(review).status.allowed)

    return can_i


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sre_mcp.server")
    parser.add_argument("--config", default="sre-agent.yaml")
    args = parser.parse_args(argv)
    try:
        config = load_config(Path(args.config))
    except ConfigError as error:
        raise SystemExit(str(error)) from None

    import httpx
    from kubernetes import client
    from kubernetes import config as kube_config

    from sre_mcp.changes import ChangesTool
    from sre_mcp.kube import KubeTools
    from sre_mcp.telemetry import TelemetryTools, kube_proxy

    kubeconfig = load_reader_config(config)
    api_client = kube_config.new_client_from_config(config_file=str(kubeconfig))
    try:
        assert_read_only(_kube_authz(api_client), config.cluster.namespaces)
    except WriteAccessError as error:
        raise SystemExit(str(error)) from None

    masking = config.masking
    masker = Masker(masking.hidden_names, masking.hidden_terms, masking.hidden_attribute_prefixes)
    namespace = config.cluster.namespaces[0]
    kube = KubeTools(client.CoreV1Api(api_client), client.AppsV1Api(api_client), client.BatchV1Api(api_client),
                     masker, config.cluster.namespaces)
    telemetry = TelemetryTools(kube_proxy(api_client, namespace), masker)
    token = os.environ.get(config.gitops.token_env, "") if config.gitops.token_env else ""
    changes = ChangesTool(config.gitops.repo, config.gitops.branch, masker,
                          httpx.Client(base_url="https://api.github.com"), token=token)
    build_server(config, kube, telemetry, changes).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
