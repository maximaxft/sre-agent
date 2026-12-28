import os
from pathlib import Path

import pytest

from sre_agent.config import (
    ConfigError,
    load_config,
    load_dotenv,
    provider_of,
    render_init,
)

ROOT = Path(__file__).resolve().parents[2]


def write(tmp_path, text):
    path = tmp_path / "sre-agent.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_need_only_the_repo(tmp_path):
    cfg = load_config(write(tmp_path, "gitops: {repo: me/sre-lab-gitops}"))
    assert cfg.agent.model == "anthropic:claude-sonnet-5-5" and cfg.agent.max_tokens == 400_000
    assert cfg.agent.max_turns == 30 and cfg.agent.max_budget_usd == 1.0
    assert cfg.memory.enabled is False and cfg.testing.target == ""


def test_unknown_key_names_the_key(tmp_path):
    with pytest.raises(ConfigError, match="agent.modle"):
        load_config(write(tmp_path, "gitops: {repo: a/b}\nagent: {modle: x}"))


def test_repo_must_be_owner_slash_name(tmp_path):
    with pytest.raises(ConfigError, match="gitops.repo"):
        load_config(write(tmp_path, "gitops: {repo: https://github.com/a/b.git}"))


def test_extra_categories_extend_the_closed_list(tmp_path):
    cfg = load_config(write(tmp_path, "gitops: {repo: a/b}\ndiagnosis: {extra_categories: [quota]}"))
    assert cfg.categories()[-1] == "quota" and "limite_memoire" in cfg.categories()


def test_missing_file_is_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match="sre-agent init"):
        load_config(tmp_path / "absent.yaml")


def test_model_needs_a_provider_prefix(tmp_path):
    with pytest.raises(ConfigError, match="agent.model"):
        load_config(write(tmp_path, "gitops: {repo: a/b}\nagent: {model: claude-sonnet-5-5}"))


def test_init_picks_the_provider_whose_key_is_set(tmp_path):
    cfg = load_config(write(tmp_path, render_init(lab=False, repo="a/b", env={"GOOGLE_API_KEY": "x"})))
    assert provider_of(cfg.agent.model) == "google_genai" and cfg.agent.pricing is not None


def test_init_prefers_anthropic_then_openai_then_google(tmp_path):
    env = {"GOOGLE_API_KEY": "x", "OPENAI_API_KEY": "y"}
    assert provider_of(load_config(write(tmp_path, render_init(False, "a/b", env))).agent.model) == "openai"
    env["ANTHROPIC_API_KEY"] = "z"
    assert provider_of(load_config(write(tmp_path, render_init(False, "a/b", env))).agent.model) == "anthropic"


def test_init_without_any_key_keeps_anthropic_and_says_what_to_set(tmp_path):
    text = render_init(False, "a/b", {})
    assert "ANTHROPIC_API_KEY" in text
    assert provider_of(load_config(write(tmp_path, text)).agent.model) == "anthropic"


def test_init_never_writes_a_key_value(tmp_path):
    assert "secret-value" not in render_init(False, "a/b", {"ANTHROPIC_API_KEY": "secret-value"})


def test_init_output_loads_and_lab_hides_flagd(tmp_path):
    cfg = load_config(write(tmp_path, render_init(lab=True, repo="me/sre-lab-gitops", env={})))
    assert "flagd" in cfg.masking.hidden_names
    assert "paymentFailure" in cfg.masking.hidden_terms
    assert len(cfg.masking.hidden_terms) == 22
    assert cfg.masking.hidden_attribute_prefixes == ["feature_flag"]
    assert cfg.cluster.kubeconfig_env == "SRE_READER_KUBECONFIG"


def test_without_lab_nothing_is_hidden(tmp_path):
    cfg = load_config(write(tmp_path, render_init(lab=False, repo="a/b", env={})))
    assert cfg.masking.hidden_names == [] and cfg.masking.hidden_terms == []


def test_committed_example_matches_the_rendering():
    expected = render_init(lab=False, repo="<owner>/sre-lab-gitops", env={})
    assert (ROOT / "examples" / "sre-agent.yaml").read_text(encoding="utf-8") == expected


def test_dotenv_fills_only_missing_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("A", "kept")
    monkeypatch.delenv("B", raising=False)
    (tmp_path / ".env").write_text("A=new\nB=two\n# comment\n\n")
    load_dotenv(tmp_path / ".env")
    assert os.environ["A"] == "kept" and os.environ["B"] == "two"


def test_dotenv_missing_file_is_fine(tmp_path):
    load_dotenv(tmp_path / ".env")


def test_init_command_writes_once_and_refuses_to_overwrite(tmp_path, monkeypatch, capsys):
    from sre_agent.cli import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GOOGLE_API_KEY", "do-not-print")
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert main(["init", "--repo", "me/gitops"]) == 0
    assert provider_of(load_config(tmp_path / "sre-agent.yaml").agent.model) == "google_genai"
    assert main(["init", "--repo", "me/gitops"]) == 1
    assert "do-not-print" not in capsys.readouterr().out
