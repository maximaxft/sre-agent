"""Breaks the lab on purpose, and repairs it."""

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from sre_lab.catalog import Fault
from sre_lab.runner import CommandError, Runner
from sre_lab.values_edit import set_value

VALUES_FILE = "otel-demo/values.yaml"
BASELINE_TAG = "baseline"
# Must never describe the fault: the agent reads this history.
COMMIT_MESSAGE = "chore: update values"
FLAGS_KEY = "demo.flagd.json"
LIVE_FLAGS_FILE = "/app/data/demo.flagd.json"
NETWORK_RETRY_DELAYS_S = (5, 15, 30)


class FaultActiveError(RuntimeError):
    pass


class Lab:
    def __init__(
        self,
        runner: Runner,
        gitops_dir: Path,
        state_file: Path,
        namespace: str = "otel-demo",
        context: str = "kind-sre-lab",
    ):
        self.runner = runner
        self.gitops_dir = gitops_dir
        self.state_file = state_file
        self.namespace = namespace
        self.context = context
        self.sleep = time.sleep

    def active(self) -> str | None:
        return self._state().get("active")

    def _state(self) -> dict:
        if not self.state_file.exists():
            return {}
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def inject(self, fault: Fault) -> None:
        if self.active() is not None:
            raise FaultActiveError(f"fault {self.active()} is already active: run `make reset` first")
        injection = fault.injection
        if injection.type == "gitops_value":
            self._update_values(lambda text: set_value(text, injection.path, injection.value))
            self._save_state(fault)
            return
        self._set_flags({injection.flag: injection.variant})
        self._save_state(fault, flag=True)
        if injection.type == "transient_flag":
            try:
                self.sleep(injection.duration_s)
            finally:
                self._set_flags({injection.flag: "off"})

    def reset(self) -> bool:
        """Return the lab to its healthy state. True if anything had to change."""
        baseline = self._git("show", f"{BASELINE_TAG}:{VALUES_FILE}")
        values_changed = self._update_values(lambda _: baseline)
        flags_changed = self._set_flags(None)
        state = self._state()
        if state.get("flag") and state.get("component"):
            # Stuck requests and leaked memory outlive the flag that caused them.
            # The state stays until the restart succeeds, so a new reset retries it.
            self._restart(state["component"])
        self.state_file.unlink(missing_ok=True)
        return values_changed or flags_changed

    def kubectl(self, *args: str, namespace: str | None = None, stdin: str | None = None) -> str:
        # The context is always explicit, so that a fault never reaches another cluster.
        command = ["kubectl", "--context", self.context, "-n", namespace or self.namespace, *args]
        return self.runner.run(command, stdin=stdin)

    def _restart(self, deployment: str) -> None:
        self.kubectl("rollout", "restart", f"deploy/{deployment}")
        self.kubectl("rollout", "status", f"deploy/{deployment}", "--timeout=180s")

    def _git(self, *args: str) -> str:
        if not (self.gitops_dir / ".git").exists():
            raise RuntimeError(f"no GitOps clone in {self.gitops_dir}: run `make gitops-init` first")
        return self.runner.run(["git", *args], cwd=self.gitops_dir)

    def _git_network(self, *args: str) -> str:
        """Retry for a while: a full verification lasts about an hour."""
        for delay in NETWORK_RETRY_DELAYS_S:
            try:
                return self._git(*args)
            except CommandError:
                self.sleep(delay)
        return self._git(*args)

    def _save_state(self, fault: Fault, flag: bool = False) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        state = {
            "active": fault.id,
            "since": datetime.now(timezone.utc).isoformat(),
            "component": fault.attendu.composant,
            "flag": flag,
        }
        self.state_file.write_text(json.dumps(state), encoding="utf-8")

    def _update_values(self, edit) -> bool:
        if self._git("status", "--porcelain").strip():
            raise RuntimeError(f"{self.gitops_dir} has uncommitted changes: commit or discard them first")
        self._git_network("pull", "--ff-only")
        path = self.gitops_dir / VALUES_FILE
        before = path.read_text(encoding="utf-8")
        after = edit(before)
        if after == before:
            return False
        head = self._git("rev-parse", "HEAD").strip()
        try:
            path.write_text(after, encoding="utf-8", newline="\n")
            self._git("add", VALUES_FILE)
            self._git("commit", "-m", COMMIT_MESSAGE)
            self._git_network("push")
        except Exception:
            self._git("reset", "--hard", head)
            raise
        # Argo CD polls Git every few minutes; this makes it look now. The commit
        # is pushed either way, so a failure here must not hide the change.
        try:
            self.kubectl(
                "annotate", "application", "otel-demo", "argocd.argoproj.io/refresh=normal", "--overwrite",
                namespace="argocd",
            )
        except CommandError as error:
            print(f"warning: pushed, but Argo CD could not be asked to sync now ({error}). "
                  "It will apply the change within 3 minutes.", file=sys.stderr)
        return True

    def _set_flags(self, variants: dict[str, str] | None) -> bool:
        """Apply flag variants, or turn every flag off when given None."""
        configmap = json.loads(self.kubectl("get", "configmap", "flagd-config", "-o", "json"))
        config = json.loads(configmap["data"][FLAGS_KEY])
        flags = config["flags"]
        # The two copies can disagree after a partial failure: compare with both.
        live = json.loads(self._flagd("cat", LIVE_FLAGS_FILE))["flags"]
        changed = False
        for name, variant in (variants or dict.fromkeys(flags, "off")).items():
            if variant not in flags.get(name, {}).get("variants", {}):
                raise ValueError(f"flag {name} has no variant {variant!r}")
            changed |= variant != flags[name]["defaultVariant"]
            changed |= variant != live.get(name, {}).get("defaultVariant")
            flags[name]["defaultVariant"] = variant
        if not changed:
            return False
        content = json.dumps(config, indent=2)
        configmap["data"][FLAGS_KEY] = content
        self.kubectl("replace", "-f", "-", stdin=json.dumps(configmap))
        # flagd copies its ConfigMap at startup, then watches the copy. Editing the
        # copy avoids a restart, which would block some orders for several seconds
        # and raise false latency alerts.
        self._flagd("sh", "-c", f"cat > {LIVE_FLAGS_FILE}", stdin=content)
        return True

    def _flagd(self, *command: str, stdin: str | None = None) -> str:
        """Run a command next to flagd, which shares its flag file with flagd-ui."""
        exec_args = ("exec", "-i") if stdin is not None else ("exec",)
        return self.kubectl(*exec_args, "deploy/flagd", "-c", "flagd-ui", "--", *command, stdin=stdin)
