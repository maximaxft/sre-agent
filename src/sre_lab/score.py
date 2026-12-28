"""Compare a saved diagnosis with the real cause of a fault from the catalogue."""

from __future__ import annotations

import re


def _same_component(found: str | None, expected: str) -> bool:
    """checkout, deployment/checkout or a checkout pod all name checkout; checkout-db does not."""
    if not found:
        return False
    name = found.strip().lower().rsplit("/", 1)[-1]
    expected = expected.lower()
    if name == expected:
        return True
    # A pod: <deployment>-<replicaset hash>-<5 chars>, or a replica set: <deployment>-<hash>.
    return re.fullmatch(re.escape(expected) + r"(-[a-z0-9]{6,10})(-[a-z0-9]{5})?", name) is not None


def score(diagnosis: dict, fault: dict) -> dict:
    expected = fault.get("attendu", {})
    statut = diagnosis.get("statut")
    verified = diagnosis.get("preuves_verifiees") or []
    blamed = diagnosis.get("composant")
    result = {"composant_ok": False, "categorie_ok": False, "rien_a_corriger_ok": False, "innocents": [],
              "preuves": f"{sum(bool(v) for v in verified)}/{len(verified)}"}
    if statut not in ("panne", "rien_a_corriger"):
        return result  # the investigation failed: nothing to score
    if expected.get("rien_a_corriger"):
        result["rien_a_corriger_ok"] = statut == "rien_a_corriger"
        if statut == "panne" and blamed:
            result["innocents"] = [blamed]
        return result
    result["rien_a_corriger_ok"] = statut == "panne"
    result["composant_ok"] = statut == "panne" and _same_component(blamed, expected.get("composant", ""))
    result["categorie_ok"] = statut == "panne" and diagnosis.get("categorie") == expected.get("categorie")
    if statut == "panne" and blamed and not result["composant_ok"]:
        result["innocents"] = [blamed]
    return result
