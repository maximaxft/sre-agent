"""Kubeconfig of the agent's read-only account, built from the lab cluster."""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Callable

import yaml

from sre_lab.runner import Runner

CONTEXT = "kind-sre-lab"
NAME = "sre-agent-reader"


def build_kubeconfig(server: str, ca_data: str, token: str) -> str:
    return yaml.safe_dump(
        {
            "apiVersion": "v1",
            "kind": "Config",
            "clusters": [{"name": "sre-lab", "cluster": {"server": server, "certificate-authority-data": ca_data}}],
            "users": [{"name": NAME, "user": {"token": token}}],
            "contexts": [{"name": NAME, "context": {"cluster": "sre-lab", "user": NAME, "namespace": "otel-demo"}}],
            "current-context": NAME,
        },
        sort_keys=False,
    )


def write_reader_kubeconfig(
    runner: Runner, target: Path, wait_s: float = 30, sleep: Callable[[float], None] = time.sleep
) -> None:
    view = json.loads(runner.run(["kubectl", "config", "view", "--raw", "--minify", "--context", CONTEXT, "-o", "json"]))
    cluster = view["clusters"][0]["cluster"]
    token = ""
    deadline = int(wait_s)
    for _ in range(deadline + 1):
        token = runner.run([
            "kubectl", "--context", CONTEXT, "-n", "sre-agent", "get", "secret", f"{NAME}-token",
            "-o", "jsonpath={.data.token}",
        ]).strip()
        if token:
            break
        sleep(1)
    if not token:
        raise RuntimeError(f"the {NAME}-token Secret has no token yet: run `make agent-access` again")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        build_kubeconfig(cluster["server"], cluster["certificate-authority-data"], base64.b64decode(token).decode()),
        encoding="utf-8",
    )
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
