import pytest

from sre_agent.agent import model as model_mod
from sre_agent.agent.model import ModelSetupError, load_model
from sre_agent.config import Config


def cfg(model: str) -> Config:
    return Config.model_validate({"gitops": {"repo": "o/r"}, "agent": {"model": model}})


def test_missing_provider_package_names_the_extra(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "x")

    def boom(*a, **k):
        raise ImportError("Initializing ChatGoogleGenerativeAI requires the langchain-google-genai package")

    monkeypatch.setattr(model_mod, "init_chat_model", boom)
    with pytest.raises(ModelSetupError, match=r"pip install sre-agent\[google\]"):
        load_model(cfg("google_genai:gemini-4-hydrogen"))


def test_missing_key_names_the_variable(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(model_mod, "init_chat_model", lambda *a, **k: pytest.fail("should not build"))
    with pytest.raises(ModelSetupError, match="GOOGLE_API_KEY"):
        load_model(cfg("google_genai:gemini-4-hydrogen"))


def test_key_value_is_never_in_the_error(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secretvalue")

    def boom(*a, **k):
        raise ImportError("missing langchain-anthropic")

    monkeypatch.setattr(model_mod, "init_chat_model", boom)
    with pytest.raises(ModelSetupError) as exc:
        load_model(cfg("anthropic:claude-sonnet-5-5"))
    assert "secretvalue" not in str(exc.value)


def test_model_string_is_passed_to_langchain(monkeypatch):
    seen = {}
    monkeypatch.setattr(model_mod, "init_chat_model", lambda m, **k: seen.setdefault("m", m))
    load_model(cfg("ollama:llama3.1"))
    assert seen["m"] == "ollama:llama3.1"
