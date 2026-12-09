import stat

import pytest
from conftest import FakeModelClient

from loon_graphrag import model_setup
from loon_graphrag.model_settings import ModelSettings, read_env_file
from loon_graphrag.model_setup import SetupError, run_setup


class Script:
    """Answers each prompt in order and records the prompts asked."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0)


@pytest.fixture
def built(monkeypatch):
    """Replaces the real client with one that answers the test call."""
    settings: list[ModelSettings] = []

    def build(chosen):
        settings.append(chosen)
        return FakeModelClient('{"ok": true}')

    monkeypatch.setattr(model_setup, "build_client", build)
    return settings


def setup(env, answers, secrets=(), said=None, environ=None):
    ask_secret = Script(*secrets)
    lines = [] if said is None else said
    settings = run_setup(env, environ or {}, Script(*answers), ask_secret, lines.append)
    return settings, ask_secret


def test_a_local_server_asks_no_key_and_drops_a_saved_one(tmp_path, built):
    env = tmp_path / ".env"
    env.write_text("NEO4J_PASSWORD=pw\nLOON_MODEL_API_KEY=sk-openai\n", encoding="utf-8")
    settings, ask_secret = setup(env, ["4", "llama3.1:8b", ""])
    assert settings == ModelSettings(
        "openai-compatible", "llama3.1:8b", "http://localhost:11434/v1"
    )
    assert built == [settings]
    assert ask_secret.prompts == []
    assert read_env_file(env) == {
        "NEO4J_PASSWORD": "pw",
        "LOON_MODEL_PROVIDER": "openai-compatible",
        "LOON_MODEL": "llama3.1:8b",
        "LOON_MODEL_BASE_URL": "http://localhost:11434/v1",
    }


def test_the_saved_file_is_readable_only_by_its_owner(tmp_path, built):
    env = tmp_path / ".env"
    env.write_text("NEO4J_PASSWORD=pw\n", encoding="utf-8")
    env.chmod(0o644)
    setup(env, ["2", "gpt-5-mini", ""], ["sk-openai"])
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_a_typed_key_is_saved_and_never_said(tmp_path, built):
    env = tmp_path / ".env"
    said: list[str] = []
    settings, ask_secret = setup(env, ["3", "gemini-3-flash", ""], ["", "gm-key"], said)
    assert settings.api_key == "gm-key"
    assert settings.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert len(ask_secret.prompts) == 2
    assert read_env_file(env)["LOON_MODEL_API_KEY"] == "gm-key"
    assert not any("gm-key" in line for line in said)


def test_claude_with_a_blank_key_keeps_the_saved_one(tmp_path, built):
    env = tmp_path / ".env"
    env.write_text(
        "ANTHROPIC_API_KEY=sk-ant\nLOON_MODEL_PROVIDER=openai-compatible\n"
        "LOON_MODEL_BASE_URL=http://localhost:1234/v1\n",
        encoding="utf-8",
    )
    settings, _ = setup(env, ["", ""], [""])
    assert settings == ModelSettings("anthropic", "claude-haiku-5-5", None, "sk-ant")
    assert read_env_file(env) == {
        "ANTHROPIC_API_KEY": "sk-ant",
        "LOON_MODEL_PROVIDER": "anthropic",
        "LOON_MODEL": "claude-haiku-5-5",
    }


def test_a_failed_test_call_saves_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(model_setup, "build_client", lambda settings: FakeModelClient(None))
    env = tmp_path / ".env"
    env.write_text("NEO4J_PASSWORD=pw\n", encoding="utf-8")
    with pytest.raises(SetupError, match="not the JSON asked for"):
        setup(env, ["5", "qwen3-8b", ""])
    assert env.read_text(encoding="utf-8") == "NEO4J_PASSWORD=pw\n"


def test_a_provider_number_out_of_range_is_asked_again_then_refused(tmp_path, built):
    with pytest.raises(SetupError, match="no provider chosen"):
        setup(tmp_path / ".env", ["9", "x", "0"])
    assert not (tmp_path / ".env").exists()
    assert built == []


def test_setup_names_each_saved_setting_the_environment_overrides(tmp_path, built):
    said: list[str] = []
    environ = {"LOON_MODEL_API_KEY": "sk-old", "LOON_MODEL": "gpt-5-mini"}
    setup(tmp_path / ".env", ["2", "gpt-5-mini", ""], ["sk-new"], said, environ)
    assert said[-1] == (
        "Your environment sets LOON_MODEL_API_KEY, which wins over the saved choice."
    )
    assert not any("sk-old" in line or "sk-new" in line for line in said)


def test_setup_names_no_variable_that_the_chosen_provider_ignores(tmp_path, built):
    said: list[str] = []
    environ = {"LOON_MODEL_BASE_URL": "http://localhost:11434/v1"}
    setup(tmp_path / ".env", ["1", ""], [""], said, environ)
    assert said[-1].startswith("Saved to ")


def test_setup_names_only_the_provider_when_the_environment_switches_it(tmp_path, built):
    said: list[str] = []
    environ = {"LOON_MODEL_PROVIDER": "anthropic", "LOON_MODEL_BASE_URL": "http://x:11434/v1"}
    setup(tmp_path / ".env", ["2", "gpt-5-mini", ""], ["sk-new"], said, environ)
    assert said[-1] == (
        "Your environment sets LOON_MODEL_PROVIDER, which wins over the saved choice."
    )
