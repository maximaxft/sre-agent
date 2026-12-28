"""Plays every fault and measures how long its alert takes to arrive."""

import json
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

from sre_lab.catalog import Fault
from sre_lab.faults import Lab

MAX_DELAY_S = 300


@dataclass(frozen=True)
class Result:
    id: str
    nom: str
    alerte: str | None = None
    delai_s: float | None = None
    resolue: bool | None = None  # only for transient faults

    @property
    def ok(self) -> bool:
        return self.delai_s is not None and self.delai_s < MAX_DELAY_S and self.resolue is not False


def _names(content: dict) -> list[str]:
    return [alert["labels"].get("alertname") for alert in content["payload"]["alerts"]]


def first_alert_after(alerts_dir: Path, since: datetime, names: list[str], status: str = "firing") -> Path | None:
    """File names start with the reception time, so sorting them is chronological."""
    for path in sorted(alerts_dir.glob("*.json")):
        content = json.loads(path.read_text(encoding="utf-8"))
        if (
            datetime.fromisoformat(content["received_at"]) > since
            and content["payload"].get("status") == status
            and set(names) & set(_names(content))
        ):
            return path
    return None


def _wait_for(check: Callable, timeout_s: float, poll_s: float):
    deadline = time.monotonic() + timeout_s
    while not (found := check()) and time.monotonic() < deadline:
        time.sleep(poll_s)
    return found


def wait_lab_ready(lab: Lab, timeout_s: float = 900, poll_s: float = 10) -> None:
    """Wait until Argo CD applied the current commit and no alert is active."""
    head = lab.runner.run(["git", "rev-parse", "HEAD"], cwd=lab.gitops_dir).strip()
    reason = ""

    def ready() -> bool:
        nonlocal reason
        app = json.loads(lab.kubectl("get", "application", "otel-demo", "-o", "json", namespace="argocd"))
        sync = app["status"].get("sync", {})
        health = app["status"].get("health", {}).get("status")
        if sync.get("status") != "Synced" or head not in sync.get("revisions", []) or health != "Healthy":
            reason = f"Argo CD is {sync.get('status')} / {health}"
            return False
        proxy = f"/api/v1/namespaces/{lab.namespace}/services/prometheus:9090/proxy/api/v1/alerts"
        alerts = json.loads(lab.kubectl("get", "--raw", proxy))["data"]["alerts"]
        reason = "active alerts: " + ", ".join(sorted({a["labels"]["alertname"] for a in alerts}))
        return not alerts

    if not _wait_for(ready, timeout_s, poll_s):
        raise TimeoutError(f"the lab is not back to normal after {timeout_s:.0f} s ({reason})")


def _verify(lab, fault: Fault, alerts_dir: Path, out_dir: Path, timeout_s: float, poll_s: float) -> Result:
    started = datetime.now(timezone.utc)
    lab.inject(fault)
    names = fault.attendu.alertes
    found = _wait_for(lambda: first_alert_after(alerts_dir, started, names), timeout_s, poll_s)
    if found is None:
        return Result(fault.id, fault.nom)

    saved = out_dir / "alerts" / f"{fault.id}.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    content = json.loads(found.read_text(encoding="utf-8"))
    # Alertmanager also lists recently resolved alerts, which belong to the previous fault.
    payload = content["payload"]
    payload["alerts"] = [a for a in payload["alerts"] if a.get("status") != "resolved"]
    saved.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    received = datetime.fromisoformat(content["received_at"])
    resolved = None
    if fault.attendu.rien_a_corriger:
        resolved = bool(
            _wait_for(lambda: first_alert_after(alerts_dir, received, names, "resolved"), timeout_s, poll_s)
        )
    name = next(n for n in _names(content) if n in names)
    return Result(fault.id, fault.nom, name, (received - started).total_seconds(), resolved)


def _write_report(results: list[Result], path: Path) -> None:
    lines = [
        f"# Vérification du labo, {date.today().isoformat()}",
        "",
        f"Objectif : une alerte en moins de {MAX_DELAY_S} s pour chaque panne.",
        "",
        "| N° | Panne | Alerte reçue | Délai (s) | OK |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        delay = "—" if r.delai_s is None else f"{r.delai_s:.0f}"
        lines.append(f"| {r.id} | {r.nom} | {r.alerte or '—'} | {delay} | {'✓' if r.ok else '✗'} |")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def run_all(
    lab,
    faults: list[Fault],
    alerts_dir: Path,
    out_dir: Path,
    timeout_s: float = 600,
    wait_ready: Callable[[], None] | None = None,
    poll_s: float = 5,
    report_name: str = "labo",
) -> list[Result]:
    wait_ready = wait_ready or (lambda: wait_lab_ready(lab))
    report = out_dir / "results" / f"{date.today().isoformat()}-{report_name}.md"
    results: list[Result] = []
    for fault in faults:
        lab.reset()
        wait_ready()
        print(f"{fault.id} {fault.nom}...", flush=True)
        try:
            results.append(_verify(lab, fault, alerts_dir, out_dir, timeout_s, poll_s))
        finally:
            lab.reset()
        print(f"   {results[-1]}", flush=True)
        _write_report(results, report)  # after each fault, so an interruption loses nothing
    return results
