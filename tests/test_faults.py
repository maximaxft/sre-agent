import json
import subprocess
from pathlib import Path

import pytest
import yaml

from sre_lab.catalog import load_faults
from sre_lab.faults import FaultActiveError, Lab
from sre_lab.runner import CommandError, SubprocessRunner

ROOT = Path(__file__).parents[1]
FAULTS = load_faults(ROOT / "evals/faults")
TEMPLATE = ROOT / "lab/gitops-template/otel-demo/values.yaml"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


class FakeCluster:
    """Runs git for real, and stands in for kubectl with an in-memory ConfigMap."""

    def __init__(self):
        flags = {
            name: {"state": "ENABLED", "variants": {"off": 0, "on": 1, "50%": 0.5, "100%": 1}, "defaultVariant": "off"}
            for name in ("paymentFailure", "cartFailure")
        }
        self.configmap = {"data": {"demo.flagd.json": json.dumps({"flags": flags})}}
        self.live = flags
        self.kubectl = []
        self.real = SubprocessRunner()
        self.fail_once = set()  # kubectl verbs that fail on their next call

    def run(self, args, cwd=None, stdin=None):
        if args[0] != "kubectl":
            return self.real.run(args, cwd=cwd, stdin=stdin)
        assert args[1:3] == ["--context", "kind-sre-lab"]
        self.kubectl.append(" ".join(args[3:]))
        verb = args[5]
        if verb in self.fail_once:
            self.fail_once.discard(verb)
            raise CommandError(args, 1, "connection refused")
        if "exec" in args and stdin is None:
            return json.dumps({"flags": self.live})
        if "replace" in args:
            self.configmap = json.loads(stdin)
        if "exec" in args:
            self.live = json.loads(stdin)["flags"]
        if "get" in args:
            return json.dumps(self.configmap)
        return ""

    def variants(self):
        flags = json.loads(self.configmap["data"]["demo.flagd.json"])["flags"]
        return {name: flag["defaultVariant"] for name, flag in flags.items()}

    def live_variants(self):
        return {name: flag["defaultVariant"] for name, flag in self.live.items()}

    def writes(self):
        return [c for c in self.kubectl if " get " not in c and not c.endswith(" cat /app/data/demo.flagd.json")]


@pytest.fixture
def setup(tmp_path):
    remote, clone = tmp_path / "remote.git", tmp_path / "gitops"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(clone))
    git(clone, "config", "user.name", "t")
    git(clone, "config", "user.email", "t@example.com")
    git(clone, "checkout", "-q", "-B", "main")
    (clone / "otel-demo").mkdir()
    (clone / "otel-demo/values.yaml").write_bytes(TEMPLATE.read_bytes())
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "chore: initial values")
    git(clone, "tag", "baseline")
    git(clone, "push", "-q", "-u", "origin", "main")
    cluster = FakeCluster()
    return Lab(cluster, clone, tmp_path / "state.json"), cluster, clone, remote


def values(clone):
    return yaml.safe_load((clone / "otel-demo/values.yaml").read_text(encoding="utf-8"))


def test_gitops_fault_commits_with_banal_message(setup):
    lab, cluster, clone, remote = setup
    lab.inject(FAULTS["06"])

    assert git(remote, "log", "-1", "--format=%B", "main") == "chore: update values"
    assert values(clone)["components"]["checkout"]["resources"]["limits"]["memory"] == "10Mi"
    assert cluster.kubectl == ["-n argocd annotate application otel-demo argocd.argoproj.io/refresh=normal --overwrite"]
    assert lab.active() == "06"


def test_flag_fault_changes_flagd_without_restarting_it(setup):
    lab, cluster, clone, _ = setup
    head = git(clone, "rev-parse", "HEAD")
    lab.inject(FAULTS["01"])

    assert cluster.variants() == {"paymentFailure": "50%", "cartFailure": "off"}
    assert cluster.live_variants() == cluster.variants()
    assert not any("restart" in call for call in cluster.kubectl)
    assert git(clone, "rev-parse", "HEAD") == head
    assert lab.active() == "01"


def test_unknown_variant_is_refused(setup):
    lab, cluster, _, _ = setup
    with pytest.raises(ValueError, match="kafkaQueueProblems"):
        lab.inject(FAULTS["04"])
    assert lab.active() is None
    assert cluster.writes() == []


def test_transient_fault_turns_itself_off(setup):
    lab, cluster, _, _ = setup
    seen = []
    lab.sleep = lambda seconds: seen.append((seconds, cluster.variants()["paymentFailure"]))
    lab.inject(FAULTS["00"])

    assert seen == [(180, "100%")]
    assert cluster.variants()["paymentFailure"] == "off"


def test_second_fault_is_refused(setup):
    lab, cluster, clone, _ = setup
    lab.inject(FAULTS["06"])
    head, calls = git(clone, "rev-parse", "HEAD"), len(cluster.kubectl)

    with pytest.raises(FaultActiveError, match="make reset"):
        lab.inject(FAULTS["07"])

    assert git(clone, "rev-parse", "HEAD") == head
    assert len(cluster.kubectl) == calls
    assert lab.active() == "06"


def test_reset_when_clean_does_nothing(setup):
    lab, cluster, clone, _ = setup
    head = git(clone, "rev-parse", "HEAD")

    assert lab.reset() is False
    assert git(clone, "rev-parse", "HEAD") == head
    assert cluster.writes() == []


def test_reset_restores_baseline(setup):
    lab, _, clone, remote = setup
    lab.inject(FAULTS["06"])

    assert lab.reset() is True
    path = "otel-demo/values.yaml"
    assert git(remote, "show", f"main:{path}") == git(clone, "show", f"baseline:{path}")
    assert git(remote, "log", "-1", "--format=%B", "main") == "chore: update values"
    assert lab.active() is None


def test_reset_turns_flags_off(setup):
    lab, cluster, _, _ = setup
    lab.inject(FAULTS["02"])

    assert lab.reset() is True
    assert set(cluster.variants().values()) == {"off"}
    assert set(cluster.live_variants().values()) == {"off"}
    assert lab.active() is None


def test_push_failure_leaves_no_state(setup):
    lab, cluster, clone, remote = setup
    head = git(clone, "rev-parse", "HEAD")
    hook = remote / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", newline="\n")
    hook.chmod(0o755)
    lab.sleep = lambda seconds: None

    with pytest.raises(CommandError, match="git push"):
        lab.inject(FAULTS["06"])

    assert lab.active() is None
    assert git(clone, "rev-parse", "HEAD") == head
    assert git(clone, "status", "--porcelain") == ""
    assert cluster.kubectl == []


def test_uncommitted_changes_are_never_lost(setup):
    lab, _, clone, _ = setup
    (clone / "otel-demo/values.yaml").write_text("mine: true\n")

    with pytest.raises(RuntimeError, match="uncommitted"):
        lab.inject(FAULTS["06"])
    with pytest.raises(RuntimeError, match="uncommitted"):
        lab.reset()

    assert (clone / "otel-demo/values.yaml").read_text() == "mine: true\n"


def test_missing_clone_says_what_to_do(tmp_path):
    with pytest.raises(RuntimeError, match="make gitops-init"):
        Lab(FakeCluster(), tmp_path / "missing", tmp_path / "state.json").reset()


class FlakyNetwork(FakeCluster):
    """Fails the first calls to one git command, like a machine waking from sleep."""

    def __init__(self, command, failures):
        super().__init__()
        self.command, self.failures = command, failures

    def run(self, args, cwd=None, stdin=None):
        if args[:2] == ["git", self.command] and self.failures > 0:
            self.failures -= 1
            raise CommandError(args, 1, "Could not resolve host: github.com")
        return super().run(args, cwd=cwd, stdin=stdin)


@pytest.mark.parametrize("command", ["pull", "push"])
def test_a_short_network_failure_is_retried(setup, command):
    lab, _, _, remote = setup
    lab.runner = FlakyNetwork(command, failures=2)
    lab.sleep = lambda seconds: None
    lab.inject(FAULTS["06"])

    assert git(remote, "log", "-1", "--format=%B", "main") == "chore: update values"
    assert lab.active() == "06"


def test_reset_restarts_the_component_a_flag_damaged(setup):
    """Stuck requests or leaked memory outlive the flag that caused them."""
    lab, cluster, _, _ = setup
    lab.inject(FAULTS["02"])
    cluster.kubectl.clear()
    lab.reset()

    assert cluster.writes()[-2:] == [
        "-n otel-demo rollout restart deploy/cart",
        "-n otel-demo rollout status deploy/cart --timeout=180s",
    ]


def test_reset_of_a_git_fault_restarts_nothing(setup):
    lab, cluster, _, _ = setup
    lab.inject(FAULTS["06"])
    lab.reset()

    assert not any("restart" in call for call in cluster.kubectl)


def test_a_failed_live_write_is_repaired_by_the_next_reset(setup):
    """The ConfigMap and flagd's live copy can disagree after a partial failure."""
    lab, cluster, _, _ = setup
    lab.inject(FAULTS["01"])
    cluster.fail_once.add("exec")
    with pytest.raises(CommandError):
        lab.reset()

    assert lab.active() == "01"
    assert lab.reset() is True
    assert set(cluster.live_variants().values()) == {"off"}
    assert lab.active() is None


def test_a_failed_live_write_is_repaired_by_a_new_inject(setup):
    lab, cluster, _, _ = setup
    cluster.fail_once.add("exec")
    with pytest.raises(CommandError):
        lab.inject(FAULTS["01"])
    lab.reset()
    lab.inject(FAULTS["01"])

    assert cluster.live_variants()["paymentFailure"] == "50%"


def test_reset_retries_the_restart_that_failed(setup):
    lab, cluster, _, _ = setup
    lab.inject(FAULTS["02"])
    cluster.fail_once.add("rollout")
    with pytest.raises(CommandError):
        lab.reset()
    cluster.kubectl.clear()
    lab.reset()

    assert "-n otel-demo rollout restart deploy/cart" in cluster.writes()
    assert lab.active() is None


def test_a_failed_argo_refresh_still_records_the_fault(setup, capsys):
    """The commit is pushed, so Argo CD applies it anyway at its next poll."""
    lab, cluster, _, remote = setup
    cluster.fail_once.add("annotate")
    lab.inject(FAULTS["06"])

    assert git(remote, "log", "-1", "--format=%B", "main") == "chore: update values"
    assert lab.active() == "06"
    assert "Argo CD" in capsys.readouterr().err
