"""Runs the promtool unit tests against the rules shipped in the GitOps template."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
VALUES = ROOT / "lab/gitops-template/otel-demo/values.yaml"
PROMETHEUS_IMAGE = "prom/prometheus:v3.5.0"


def docker_is_running() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.mark.skipif(not docker_is_running(), reason="promtool runs in Docker")
def test_alert_rules_pass_promtool(tmp_path):
    values = yaml.safe_load(VALUES.read_text(encoding="utf-8"))
    rules = values["prometheus"]["serverFiles"]["alerting_rules.yml"]
    (tmp_path / "rules.yml").write_text(yaml.safe_dump(rules), encoding="utf-8")
    shutil.copy(Path(__file__).with_name("alert_rules_test.yml"), tmp_path)

    result = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{tmp_path}:/w", "--entrypoint", "promtool",
         PROMETHEUS_IMAGE, "test", "rules", "/w/alert_rules_test.yml"],
        capture_output=True, text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
