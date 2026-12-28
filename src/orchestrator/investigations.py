"""File d'attente des enquêtes : une à la fois, sans doublon, chacune rangée dans son dossier."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

from sre_agent.agent.runner import InvestigationResult, investigate
from sre_agent.config import Config

log = logging.getLogger("sre_agent.investigations")

Run = Callable[[dict, Config, Path], Awaitable[InvestigationResult]]


def _alertname(payload: dict) -> str:
    alerts = payload.get("alerts") or [{}]
    name = str((alerts[0].get("labels") or {}).get("alertname", ""))
    return re.sub(r"[^A-Za-z0-9_-]", "", name)[:64] or "unknown"


def _alert_keys(payload: dict) -> list[str]:
    """One key per firing alert: Alertmanager's fingerprint, or its labels. A group can hold several
    alerts, and a new one in a group already investigated is a new problem."""
    keys = []
    for a in payload.get("alerts", []):
        if a.get("status", "firing") == "firing":
            keys.append(str(a.get("fingerprint") or json.dumps(a.get("labels") or {}, sort_keys=True)))
    return keys


def new_id(payload: dict, now: datetime) -> str:
    return f"{now:%Y%m%dT%H%M%SZ}-{_alertname(payload)}"


def _firing(payload: dict) -> bool:
    if payload.get("status") == "resolved":
        return False
    return any(a.get("status", "firing") == "firing" for a in payload.get("alerts", []))


def result_record(result: InvestigationResult, model: str) -> dict:
    """The diagnosis keeps its own statut (panne / rien_a_corriger); the run's is statut_enquete."""
    record = result.diagnosis.model_dump() if result.diagnosis else {"statut": result.statut}
    record.update(
        statut_enquete=result.statut, modele=model, jetons=result.tokens, jetons_estimes=result.tokens_estimated,
        cout_usd=result.cost_usd, tours=result.turns, duree_ms=result.duration_ms,
        appels_refuses=result.refused, preuves_verifiees=result.evidence,
    )
    if result.error:
        record["erreur"] = result.error
    if result.statut != "ok":
        record["brut"] = result.raw
    return record


def save_result(folder_root: Path, investigation_id: str, payload: dict, result: InvestigationResult,
                model: str) -> Path:
    folder_root.mkdir(parents=True, exist_ok=True)
    folder, n = folder_root / investigation_id, 2
    while folder.exists():
        folder, n = folder_root / f"{investigation_id}-{n}", n + 1
    folder.mkdir()
    dump = lambda obj: json.dumps(obj, ensure_ascii=False, indent=2, default=str)  # noqa: E731
    (folder / "alert.json").write_text(dump(payload), encoding="utf-8")
    (folder / "diagnosis.json").write_text(dump(result_record(result, model)), encoding="utf-8")
    lines = (json.dumps({"outil": c.name, "entree": c.input, "sortie": c.output}, ensure_ascii=False, default=str)
             for c in result.calls)
    (folder / "calls.jsonl").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return folder


class Investigations:
    def __init__(self, config: Config, config_path: Path, data_dir: Path, run: Run = investigate,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.config, self.config_path, self.run, self.now = config, config_path, run, now
        self.folder = data_dir / "investigations"
        self.queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()
        self._started: dict[str, datetime] = {}
        self._ids: set[str] = set()

    def submit(self, payload: dict) -> Optional[str]:
        """Met l'alerte en file ; renvoie l'identifiant de l'enquête, ou None si elle est ignorée."""
        if not _firing(payload):
            log.info("alerte ignorée : résolue (%s)", _alertname(payload))
            return None
        now = self.now()
        window = timedelta(minutes=self.config.agent.dedup_minutes)
        keys = _alert_keys(payload)
        fresh = [k for k in keys if k not in self._started or now - self._started[k] >= window]
        if not fresh:
            log.info("alerte ignorée : ses alertes sont déjà en enquête (%s)", _alertname(payload))
            return None
        for key in keys:
            self._started[key] = now
        base = investigation_id = new_id(payload, now)
        n = 2
        while investigation_id in self._ids:
            investigation_id, n = f"{base}-{n}", n + 1
        self._ids.add(investigation_id)
        self.queue.put_nowait((investigation_id, payload))
        log.info("enquête %s en file", investigation_id)
        return investigation_id

    def save(self, investigation_id: str, payload: dict, result: InvestigationResult) -> Path:
        return save_result(self.folder, investigation_id, payload, result, self.config.agent.model)

    async def worker(self) -> None:
        while True:
            investigation_id, payload = await self.queue.get()
            try:
                try:
                    result = await self.run(payload, self.config, self.config_path)
                except Exception as exc:
                    result = InvestigationResult("echec", error=f"{type(exc).__name__}: {exc}")
                folder = self.save(investigation_id, payload, result)
                log.info("enquête %s : %s (%s)", investigation_id, result.statut, folder)
            except Exception:
                log.exception("enquête %s : impossible d'enregistrer le résultat", investigation_id)
            finally:
                self.queue.task_done()
