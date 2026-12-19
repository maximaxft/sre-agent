from pathlib import Path

import pytest

from sre_lab.catalog import load_faults

FAULTS_DIR = Path(__file__).parents[1] / "evals/faults"
CATEGORIES = {
    "limite_memoire", "limite_cpu", "image_introuvable", "variable_erronee", "replicas",
    "config_manquante", "dependance_injoignable", "fuite_memoire", "contention",
    "erreur_applicative", "autre",
}


def test_catalog_has_eleven_faults():
    assert list(load_faults(FAULTS_DIR)) == [f"{i:02d}" for i in range(11)]


def test_categories_are_known():
    found = {f.attendu.categorie for f in load_faults(FAULTS_DIR).values()} - {None}
    assert found <= CATEGORIES


def test_pr_faults_are_gitops():
    faults = load_faults(FAULTS_DIR).values()
    expected = {"06", "07", "08", "09", "10"}
    assert {f.id for f in faults if f.attendu.correctif_par_pr} == expected
    assert {f.id for f in faults if f.injection.type == "gitops_value"} == expected


def test_only_the_transient_case_has_nothing_to_fix():
    assert [f.id for f in load_faults(FAULTS_DIR).values() if f.attendu.rien_a_corriger] == ["00"]


@pytest.mark.parametrize(
    "text",
    [
        'id: "42"\nnom: x\ninjection: {type: flag, flag: a, variant: b}\n',
        'id: "42"\nnom: x\ninjection: {type: flag}\nattendu: {cause: c, correctif_par_pr: false, alertes: [A]}\n',
        'id: "42"\nnom: x\ninjection: {type: nope}\nattendu: {cause: c, correctif_par_pr: false, alertes: [A]}\n',
        "- a list\n",
        "a: [unclosed\n",
    ],
)
def test_invalid_file_is_reported(tmp_path, text):
    (tmp_path / "42.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="42.yaml"):
        load_faults(tmp_path)
