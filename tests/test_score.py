import json

from sre_lab.__main__ import main
from sre_lab.score import score

FAULT_07 = {"id": "07", "attendu": {"composant": "recommendation", "categorie": "image_introuvable"}}
FAULT_00 = {"id": "00", "attendu": {"rien_a_corriger": True}}


def diag(**over):
    base = {"statut": "panne", "composant": "recommendation", "categorie": "image_introuvable",
            "preuves_verifiees": [True, True, False]}
    return {**base, **over}


def test_right_component_and_category():
    s = score(diag(), FAULT_07)
    assert s == {"composant_ok": True, "categorie_ok": True, "rien_a_corriger_ok": True, "innocents": [],
                 "preuves": "2/3"}


def test_component_written_with_its_kind_or_as_a_pod_still_counts():
    assert score(diag(composant="deployment/recommendation"), FAULT_07)["composant_ok"]
    assert score(diag(composant="recommendation-7d9f8c-abcde"), FAULT_07)["composant_ok"]
    assert not score(diag(composant="recommendations-db"), FAULT_07)["composant_ok"]


def test_wrong_component_counts_as_innocent_blamed():
    s = score(diag(composant="frontend", categorie="erreur_applicative"), FAULT_07)
    assert s["composant_ok"] is False and s["categorie_ok"] is False and s["innocents"] == ["frontend"]


def test_fault_00_expects_nothing_to_fix():
    ok = score({"statut": "rien_a_corriger", "composant": None, "preuves_verifiees": []}, FAULT_00)
    assert ok["rien_a_corriger_ok"] is True and ok["innocents"] == [] and ok["preuves"] == "0/0"
    bad = score(diag(composant="payment"), FAULT_00)
    assert bad["rien_a_corriger_ok"] is False and bad["innocents"] == ["payment"]


def test_failed_investigation_scores_nothing():
    s = score({"statut": "echec", "erreur": "x"}, FAULT_07)
    assert s["composant_ok"] is False and s["rien_a_corriger_ok"] is False and s["innocents"] == []


def test_score_command_prints_the_result(tmp_path, capsys):
    (tmp_path / "diagnosis.json").write_text(json.dumps(diag()), encoding="utf-8")
    assert main(["score", "07", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["composant_ok"] is True
