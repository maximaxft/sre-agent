import asyncio
import json
from pathlib import Path

import pytest

from sre_agent.agent.prompt import alert_prompt, system_prompt
from sre_agent.agent.runner import investigate
from sre_agent.agent.runbooks import load_runbooks, runbook_tool
from sre_agent.config import Config, render_init
from .fakes import FakeChat, ai_calls, ai_text, fake_tools, tool

import yaml

RUNBOOKS = Path(__file__).resolve().parents[2] / "runbooks"
PAYLOAD = {"alerts": [{"status": "firing", "labels": {"alertname": "PodsNotReady", "deployment": "checkout"},
                       "annotations": {"summary": "pods non prêts"}, "startsAt": "2026-12-28T10:00:00Z"}]}
GOOD = {"statut": "panne", "cause": "Tag d'image inexistant", "composant": "checkout",
        "categorie": "image_introuvable",
        "preuves": [{"outil": "get_events", "appel": "get_events()", "extrait": "Back-off pulling image"}],
        "confiance": "haute", "correctif": None}


def config(**agent) -> Config:
    data = yaml.safe_load(render_init(True, "o/sre-lab-gitops", {}))
    data["agent"].update(agent)
    return Config.model_validate(data)


def run(fake, tools=None, cfg=None):
    return asyncio.run(investigate(PAYLOAD, cfg or config(), Path("sre-agent.yaml"), model=fake,
                                   tools=tools if tools is not None else fake_tools()))


def test_unknown_tool_call_is_refused_and_not_run():
    fake = FakeChat(responses=[ai_calls("delete_pod", {}), ai_text("fini")], diagnoses=[GOOD])
    r = run(fake, fake_tools({"get_events": "Back-off pulling image"}))
    assert r.refused == ["delete_pod"]
    assert all(c.name != "delete_pod" for c in r.calls)
    tool_msgs = [m for m in fake.seen[1] if m.type == "tool"]
    assert "refusé" in tool_msgs[0].content


def test_server_with_an_extra_tool_is_refused():
    fake = FakeChat(responses=[ai_text("fini")], diagnoses=[GOOD])
    r = run(fake, fake_tools() + [tool("exec")])
    assert r.statut == "echec" and "exec" in r.error and fake.index == 0


def test_calls_are_collected_and_evidence_verified():
    fake = FakeChat(responses=[ai_calls("get_events", {"namespace": "otel-demo"}), ai_text("fini")], diagnoses=[GOOD])
    r = run(fake, fake_tools({"get_events": json.dumps({"evenements": [{"message": "Back-off pulling image x"}]})}))
    assert r.statut == "ok" and r.diagnosis.composant == "checkout"
    assert [c.name for c in r.calls] == ["get_events"] and r.calls[0].input == {"namespace": "otel-demo"}
    assert r.evidence == [True]
    assert r.turns == 2 and r.tokens > 0 and r.duration_ms >= 0


def test_token_ceiling_stops_the_investigation():
    fake = FakeChat(responses=[ai_calls("get_events", {}, usage=(300_000, 0)), ai_calls("get_events", {}, usage=(300_000, 0)),
                               ai_text("fini")], diagnoses=[GOOD])
    r = run(fake)
    assert r.statut == "echec" and "plafond de jetons" in r.error and fake.structured_calls == 0


def test_budget_applies_only_with_pricing():
    big = [ai_calls("get_events", {}, usage=(100_000, 40_000))] * 2 + [ai_text("fini", usage=(1000, 10))]
    r = run(FakeChat(responses=big, diagnoses=[GOOD]), cfg=config(pricing=None))
    assert r.statut == "ok" and r.cost_usd is None
    priced = config(pricing={"input_per_mtok": 3.0, "output_per_mtok": 15.0})
    r = run(FakeChat(responses=big, diagnoses=[GOOD]), cfg=priced)
    assert r.statut == "echec" and "plafond de coût" in r.error and r.cost_usd > 1.0


def test_max_turns_forces_the_diagnosis():
    fake = FakeChat(responses=[ai_calls("get_events", {})], diagnoses=[GOOD])
    r = run(fake, cfg=config(max_turns=30))
    assert r.turns == 30 and fake.index == 30 and fake.structured_calls == 1 and r.statut == "ok"
    last = fake.structured_inputs[0]
    assert last[-1].type == "human"  # every tool call got an answer before the diagnosis request


def test_invalid_diagnosis_gets_one_retry_then_invalid():
    bad = {**GOOD, "categorie": "inventee"}
    fake = FakeChat(responses=[ai_text("fini")], diagnoses=[bad, bad])
    r = run(fake)
    assert r.statut == "invalide" and r.raw == bad and fake.structured_calls == 2
    assert "categorie" in fake.structured_inputs[1][-1].content


def test_invalid_then_valid_is_ok():
    fake = FakeChat(responses=[ai_text("fini")], diagnoses=[{**GOOD, "preuves": []}, GOOD])
    assert run(fake).statut == "ok"


def test_tokens_are_estimated_when_the_model_gives_no_usage():
    fake = FakeChat(responses=[ai_text("x" * 400, usage=None)], diagnoses=[GOOD])
    r = run(fake)
    assert r.tokens_estimated and r.tokens >= 100


def test_model_error_gives_a_failed_result():
    class Broken(FakeChat):
        def _generate(self, *a, **k):
            raise RuntimeError("API down")

    r = run(Broken(responses=[ai_text("x")]))
    assert r.statut == "echec" and "API down" in r.error


def test_read_runbook_returns_the_file():
    books = load_runbooks(RUNBOOKS)
    t = runbook_tool(books)
    assert t.name == "read_runbook"
    assert "OOMKilled" in asyncio.run(t.ainvoke({"name": "memoire"}))
    assert "inconnu" in asyncio.run(t.ainvoke({"name": "nope"}))


def test_three_runbooks_have_name_and_description():
    books = load_runbooks(RUNBOOKS)
    assert set(books) == {"memoire", "deploiement-bloque", "dependance-injoignable"}
    for b in books.values():
        assert b.description and b.body and len(b.body.splitlines()) <= 60
        assert not any(w in b.body.lower() for w in ("claude", "anthropic", "openai", "gemini", "flagd"))


def test_system_prompt_lists_runbooks():
    text = system_prompt(load_runbooks(RUNBOOKS))
    assert "deploiement-bloque" in text and "mot pour mot" in text


def test_alert_prompt_keeps_firing_alerts_only():
    payload = {"alerts": [PAYLOAD["alerts"][0], {"status": "resolved", "labels": {"alertname": "Old"},
                                                 "annotations": {}, "startsAt": "x", "generatorURL": "http://x"}]}
    text = alert_prompt(payload)
    assert "PodsNotReady" in text and "Old" not in text and "<alerte>" in text and "</alerte>" in text
