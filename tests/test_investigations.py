import asyncio
import json
from datetime import datetime, timedelta, timezone

import yaml

from orchestrator.investigations import Investigations
from sre_agent.agent.diagnosis import ToolCall, parse_diagnosis
from sre_agent.agent.runner import InvestigationResult
from sre_agent.config import Config, render_init

T0 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc)
GOOD = {"statut": "panne", "cause": "Tag d'image inexistant", "composant": "checkout",
        "categorie": "image_introuvable",
        "preuves": [{"outil": "get_events", "appel": "get_events()", "extrait": "Back-off"}],
        "confiance": "haute", "correctif": None}


def config(**agent) -> Config:
    data = yaml.safe_load(render_init(True, "o/r", {}))
    data["agent"].update(agent)
    return Config.model_validate(data)


def payload(group="g1", status="firing", name="PodsNotReady"):
    return {"status": status, "groupKey": group,
            "alerts": [{"status": status, "labels": {"alertname": name, "group": group}, "annotations": {},
                        "startsAt": "x"}]}


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


def ok_result(cfg):
    d = parse_diagnosis(GOOD, cfg.categories())
    return InvestigationResult("ok", diagnosis=d, raw=GOOD, calls=[ToolCall("get_events", {"n": 1}, "Back-off x")],
                               evidence=[True], tokens=1200, cost_usd=0.01, turns=3, duration_ms=900)


def make(tmp_path, run=None, **agent):
    cfg = config(**agent)
    started = []

    async def default_run(p, c, path):
        started.append(p)
        return ok_result(cfg)

    clock = Clock()
    inv = Investigations(cfg, tmp_path / "sre-agent.yaml", tmp_path / "data", run=run or default_run, now=clock)
    return inv, started, clock


def drain(inv):
    async def go():
        task = asyncio.create_task(inv.worker())
        await inv.queue.join()
        task.cancel()

    asyncio.run(go())


def test_resolved_payload_starts_nothing(tmp_path):
    inv, started, _ = make(tmp_path)
    assert inv.submit(payload(status="resolved")) is None
    assert inv.queue.qsize() == 0


def test_same_group_within_dedup_window_starts_once(tmp_path):
    inv, _, clock = make(tmp_path, dedup_minutes=60)
    assert inv.submit(payload("g1"))
    clock.t = T0 + timedelta(minutes=30)
    assert inv.submit(payload("g1")) is None
    clock.t = T0 + timedelta(minutes=61)
    assert inv.submit(payload("g1"))
    assert inv.queue.qsize() == 2


def test_new_group_starts_its_own_investigation(tmp_path):
    inv, started, _ = make(tmp_path)
    a, b = inv.submit(payload("g1")), inv.submit(payload("g2"))
    assert a and b and a != b
    drain(inv)
    assert len(started) == 2
    assert len(list((tmp_path / "data" / "investigations").iterdir())) == 2


def test_a_crashing_investigation_does_not_stop_the_queue(tmp_path):
    cfg = config()
    calls = []

    async def run(p, c, path):
        calls.append(p)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return ok_result(cfg)

    inv, _, _ = make(tmp_path, run=run)
    inv.submit(payload("g1"))
    inv.submit(payload("g2"))
    drain(inv)
    folders = sorted((tmp_path / "data" / "investigations").iterdir())
    statuses = sorted(json.loads((f / "diagnosis.json").read_text(encoding="utf-8"))["statut_enquete"] for f in folders)
    assert statuses == ["echec", "ok"]


def test_saved_folder_has_alert_diagnosis_and_calls(tmp_path):
    inv, _, _ = make(tmp_path)
    cfg = config()
    folder = inv.save("20261228T100000Z-PodsNotReady", payload(), ok_result(cfg))
    assert folder.name == "20261228T100000Z-PodsNotReady"
    assert json.loads((folder / "alert.json").read_text(encoding="utf-8")) == payload()
    d = json.loads((folder / "diagnosis.json").read_text(encoding="utf-8"))
    assert d["composant"] == "checkout" and d["statut"] == "panne" and d["statut_enquete"] == "ok"
    assert d["modele"] == cfg.agent.model
    assert d["jetons"] == 1200 and d["cout_usd"] == 0.01 and d["tours"] == 3 and d["duree_ms"] == 900
    assert d["appels_refuses"] == [] and d["preuves_verifiees"] == [True]
    [line] = (folder / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(line) == {"outil": "get_events", "entree": {"n": 1}, "sortie": "Back-off x"}


def test_same_second_same_alert_gets_distinct_folders(tmp_path):
    inv, _, _ = make(tmp_path)
    r = ok_result(config())
    a = inv.save("20261228T100000Z-X", payload(), r)
    b = inv.save("20261228T100000Z-X", payload(), r)
    assert a != b and b.is_dir()


def test_invalid_result_keeps_the_raw_answer(tmp_path):
    inv, _, _ = make(tmp_path)
    folder = inv.save("id-X", payload(), InvestigationResult("invalide", raw={"statut": "?"}, error="diagnostic invalide"))
    d = json.loads((folder / "diagnosis.json").read_text(encoding="utf-8"))
    assert d["statut"] == d["statut_enquete"] == "invalide" and d["brut"] == {"statut": "?"} and d["erreur"] == "diagnostic invalide"


def alert(fp, service, status="firing"):
    return {"status": status, "fingerprint": fp, "annotations": {}, "startsAt": "x",
            "labels": {"alertname": "ServiceHighErrorRate", "service_name": service}}


def test_a_new_alert_in_an_already_investigated_group_starts_an_investigation(tmp_path):
    inv, _, clock = make(tmp_path, dedup_minutes=60)
    group = {"status": "firing", "groupKey": "same", "alerts": [alert("a1", "checkout")]}
    assert inv.submit(group)
    clock.t = T0 + timedelta(minutes=10)
    assert inv.submit({**group, "alerts": [alert("a1", "checkout")]}) is None
    assert inv.submit({**group, "alerts": [alert("a1", "checkout"), alert("b2", "payment")]})


def test_only_resolved_alerts_in_a_firing_group_start_nothing(tmp_path):
    inv, _, _ = make(tmp_path)
    assert inv.submit({"status": "firing", "groupKey": "g", "alerts": [alert("a1", "x", "resolved")]}) is None


def test_alerts_about_hidden_objects_start_nothing(tmp_path):
    inv, _, _ = make(tmp_path)
    hidden = {"status": "firing", "groupKey": "g", "alerts": [alert("f1", "flagd")]}
    assert inv.submit(hidden) is None
    mixed = {"status": "firing", "groupKey": "g", "alerts": [alert("f1", "flagd"), alert("p1", "payment")]}
    assert inv.submit(mixed)
    _, queued, *_ = inv.queue.get_nowait()
    assert [a["labels"]["service_name"] for a in queued["alerts"]] == ["payment"]


def test_the_queue_is_bounded(tmp_path):
    cfg = config()

    async def run(p, c, path):
        return ok_result(cfg)

    inv = Investigations(cfg, tmp_path / "x.yaml", tmp_path / "data", run=run, now=Clock(), max_queue=2)
    assert inv.submit({"status": "firing", "alerts": [alert("a", "a")]})
    assert inv.submit({"status": "firing", "alerts": [alert("b", "b")]})
    assert inv.submit({"status": "firing", "alerts": [alert("c", "c")]}) is None
    drain(inv)
    assert inv.submit({"status": "firing", "alerts": [alert("c", "c")]})  # dropped, not remembered


def test_a_queued_alert_resolved_before_its_turn_is_skipped(tmp_path):
    inv, started, clock = make(tmp_path)
    inv.submit({"status": "firing", "alerts": [alert("a1", "checkout")]})
    clock.t = T0 + timedelta(minutes=2)
    inv.submit({"status": "resolved", "alerts": [alert("a1", "checkout", "resolved")]})
    drain(inv)
    assert started == []
