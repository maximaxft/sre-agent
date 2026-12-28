"""The pre-commit hook must stop a commit that contains a key."""

import shutil
import subprocess
from pathlib import Path

import pytest

HOOKS = Path(__file__).parents[1] / ".githooks"
# Assembled here so that this file does not look like a leak itself.
FAKE_KEY = "ghp" + "_" + "a8Kd03mZq7LwX2vB9nTr5YcE1uHs6JfP4gQo"


def scanner_available() -> bool:
    if shutil.which("gitleaks"):
        return True
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not scanner_available(), reason="needs gitleaks or Docker")


def commit(repo, content):
    (repo / "config.py").write_text(content)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    return subprocess.run(
        ["git", "-c", f"core.hooksPath={HOOKS.as_posix()}", "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-m", "x"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def test_commit_with_a_key_is_blocked(repo):
    result = commit(repo, f'key = "{FAKE_KEY}"\n')
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert "secret" in output
    assert FAKE_KEY not in output


def test_clean_commit_passes(repo):
    result = commit(repo, 'key = os.environ["ANTHROPIC_API_KEY"]\n')
    assert result.returncode == 0, result.stderr
