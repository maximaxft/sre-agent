import json

import yaml

from sre_agent import check, cli
from sre_agent.agent.diagnosis import parse_diagnosis
from sre_agent.agent.runner import InvestigationResult
from sre_agent.config import Config, render_init

GOOD = {"statut": "panne", "cause": "Tag d'image inexistant", "composant": "checkout",
        "categorie": "image_introuvable",
        "preuves": [{"outil": "get_events", "appel": "x", "extrait": "Back-off"},
                    {"outil": "get_events", "appel": "x", "extrait": "autre"}],
        "confiance": "haute", "correctif": None}
PAYLOAD = {"status": "firing", "alerts": [{"status": "firing", "labels": {"alertname": "PodsNotReady"}}]}


def write_config(tmp_path, model=None):
    data = yaml.safe_load(render_init(True, "o/r", {}))
    if model:
        data["agent"]["model"] = model
    path = tmp_path / "sre-agent.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_investigate_command_accepts_receiver_files_and_bare_payloads(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = write_config(tmp_path)
    seen = []

    async def fake(payload, config, config_path, **kw):
        seen.append(payload)
        d = parse_diagnosis(GOOD, config.categories())
        return InvestigationResult("ok", diagnosis=d, evidence=[True, False], cost_usd=0.02)

    monkeypatch.setattr(cli, "investigate", fake)
    (tmp_path / "received.json").write_text(json.dumps({"received_at": "t", "payload": PAYLOAD}), encoding="utf-8")
    (tmp_path / "bare.json").write_text(json.dumps(PAYLOAD), encoding="utf-8")
    assert cli.main(["investigate", "received.json", "--config", str(path)]) == 0
    assert cli.main(["investigate", "bare.json", "--config", str(path)]) == 0
    assert seen == [PAYLOAD, PAYLOAD]
    out = capsys.readouterr().out
    assert "checkout" in out and "image_introuvable" in out and "1/2" in out and "0.02" in out
    folders = list((tmp_path / "data" / "investigations").iterdir())
    assert len(folders) == 2 and all((f / "diagnosis.json").is_file() for f in folders)


def stub_remote_checks(monkeypatch):
    monkeypatch.setattr(check, "check_reader", lambda config: (True, "read-only account"))
    monkeypatch.setattr(check, "check_gitops", lambda config: (True, "o/r answers"))


def test_config_check_never_prints_the_key(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    stub_remote_checks(monkeypatch)
    cli.main(["config", "check", "--config", str(write_config(tmp_path, "anthropic:claude-sonnet-5-5"))])
    captured = capsys.readouterr()
    assert "sk-ant-test" not in captured.out + captured.err
    assert "ANTHROPIC_API_KEY" in captured.out


def test_config_check_names_the_missing_key_for_the_chosen_provider(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    stub_remote_checks(monkeypatch)
    code = cli.main(["config", "check", "--config", str(write_config(tmp_path, "google_genai:gemini-4-hydrogen"))])
    out = capsys.readouterr().out
    assert code == 1
    assert any(line.startswith("✗") and "GOOGLE_API_KEY" in line for line in out.splitlines())


def test_config_check_reports_a_bad_file(tmp_path, capsys):
    bad = tmp_path / "sre-agent.yaml"
    bad.write_text("gitops: {repo: o/r}\nunknown: 1\n", encoding="utf-8")
    assert cli.main(["config", "check", "--config", str(bad)]) == 1
    assert "unknown" in capsys.readouterr().out


def test_unknown_provider_gives_a_warning_not_a_failure(tmp_path, capsys, monkeypatch):
    stub_remote_checks(monkeypatch)
    monkeypatch.setattr(check, "_package_installed", lambda module: True)
    cli.main(["config", "check", "--config", str(write_config(tmp_path, "mistralai:mistral-large"))])
    out = capsys.readouterr().out
    assert "!" in out and "cannot check" in out
