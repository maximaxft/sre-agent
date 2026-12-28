import json

import pytest

from sre_agent.agent.diagnosis import (
    InvalidDiagnosis,
    ToolCall,
    diagnosis_model,
    output_schema,
    parse_diagnosis,
    verify_evidence,
)
from sre_agent.config import CATEGORIES


def fault(**over):
    base = {
        "statut": "panne",
        "cause": "Tag d'image inexistant",
        "composant": "recommendation",
        "categorie": "image_introuvable",
        "preuves": [{"outil": "get_events", "appel": "get_events()", "extrait": "Back-off pulling image"}],
        "confiance": "haute",
        "correctif": {"description": "remettre le tag", "fichier": "otel-demo/values.yaml", "changement": "tag: 2.0"},
    }
    return {**base, **over}


def test_schema_lists_the_categories():
    schema = json.dumps(output_schema(CATEGORIES))
    assert all(c in schema for c in CATEGORIES)
    assert "quota" in json.dumps(output_schema(CATEGORIES + ["quota"]))


def test_model_rejects_categories_outside_the_list():
    model = diagnosis_model(["a"])
    with pytest.raises(Exception):
        model.model_validate(fault(categorie="b"))


def test_valid_fault_parses():
    d = parse_diagnosis(fault(), CATEGORIES)
    assert d.composant == "recommendation" and d.preuves[0].outil == "get_events" and d.incidents_similaires == []


def test_a_pydantic_object_or_json_text_is_accepted():
    model = diagnosis_model(CATEGORIES)
    assert parse_diagnosis(model.model_validate(fault()), CATEGORIES).statut == "panne"
    assert parse_diagnosis(json.dumps(fault()), CATEGORIES).statut == "panne"


@pytest.mark.parametrize("missing", ["composant", "categorie"])
def test_fault_needs_component_category_and_proof(missing):
    with pytest.raises(InvalidDiagnosis, match=missing):
        parse_diagnosis(fault(**{missing: None}), CATEGORIES)
    with pytest.raises(InvalidDiagnosis, match="preuve"):
        parse_diagnosis(fault(preuves=[]), CATEGORIES)


def test_nothing_to_fix_is_valid_without_component():
    d = parse_diagnosis(
        {"statut": "rien_a_corriger", "cause": "Alerte passagère, tout est revenu à la normale", "composant": None,
         "categorie": None, "preuves": [], "confiance": "moyenne", "correctif": None},
        CATEGORIES,
    )
    assert d.statut == "rien_a_corriger"


def test_unknown_category_is_invalid():
    with pytest.raises(InvalidDiagnosis, match="categorie"):
        parse_diagnosis(fault(categorie="inventee"), CATEGORIES)


def test_garbage_is_invalid():
    for raw in (None, "not json", 42, {"statut": "panne"}):
        with pytest.raises(InvalidDiagnosis):
            parse_diagnosis(raw, CATEGORIES)


def test_long_texts_are_refused():
    with pytest.raises(InvalidDiagnosis):
        parse_diagnosis(fault(cause="x" * 501), CATEGORIES)


def events_call(text):
    return ToolCall("get_events", {}, json.dumps({"evenements": [{"message": text}]}))


def test_evidence_is_verified_against_real_outputs():
    d = parse_diagnosis(fault(preuves=[
        {"outil": "get_events", "appel": "get_events()", "extrait": "back-off   PULLING image"},
        {"outil": "get_events", "appel": "get_events()", "extrait": "image deleted by admin"},
    ]), CATEGORIES)
    assert verify_evidence(d, [events_call('Back-off pulling image "ghcr.io/x:0.0.0"')]) == [True, False]


def test_quotes_escaped_in_json_still_match():
    d = parse_diagnosis(fault(preuves=[
        {"outil": "get_events", "appel": "x", "extrait": 'pulling image "ghcr.io/x:0.0.0"'}]), CATEGORIES)
    assert verify_evidence(d, [events_call('Back-off pulling image "ghcr.io/x:0.0.0"')]) == [True]


def test_evidence_from_a_tool_never_called_is_not_verified():
    d = parse_diagnosis(fault(preuves=[{"outil": "search_logs", "appel": "x", "extrait": "Back-off pulling image"}]),
                        CATEGORIES)
    assert verify_evidence(d, [events_call("Back-off pulling image")]) == [False]


def test_tool_prefix_is_optional():
    d = parse_diagnosis(fault(preuves=[{"outil": "mcp__sre__get_events", "appel": "x", "extrait": "Back-off"}]),
                        CATEGORIES)
    assert verify_evidence(d, [events_call("Back-off pulling image")]) == [True]


def test_the_agents_own_request_echoed_in_the_output_is_not_evidence():
    out = json.dumps({"requete": "sum(rate(x[5m])) # payment pods OOMKilled", "series": [{"valeur": "3"}]})
    d = parse_diagnosis(fault(preuves=[{"outil": "query_metrics", "appel": "x", "extrait": "payment pods OOMKilled"}]),
                        CATEGORIES)
    assert verify_evidence(d, [ToolCall("query_metrics", {}, out)]) == [False]


def test_tiny_extracts_are_not_evidence():
    d = parse_diagnosis(fault(preuves=[{"outil": "get_events", "appel": "x", "extrait": "a"},
                                       {"outil": "get_events", "appel": "x", "extrait": "Back-off"}]), CATEGORIES)
    assert verify_evidence(d, [events_call("Back-off pulling image")]) == [False, True]


def test_an_extract_copied_from_compact_json_still_matches():
    out = json.dumps({"objets": [{"nom": "shipping", "replicas": {"voulus": 0, "prets": 0}}]}, separators=(",", ":"))
    d = parse_diagnosis(fault(preuves=[{"outil": "get_resources", "appel": "x",
                                        "extrait": '"nom":"shipping","replicas":{"voulus":0'}]), CATEGORIES)
    assert verify_evidence(d, [ToolCall("get_resources", {}, out)]) == [True]
