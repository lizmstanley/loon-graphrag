import argparse

import pytest

from loon_graphrag.model_settings import (
    ModelSettings,
    ModelSettingsError,
    add_model_arguments,
    read_env_file,
    resolve_settings,
)

OLLAMA = {
    "LOON_MODEL_PROVIDER": "openai-compatible",
    "LOON_MODEL": "llama3.1:8b",
    "LOON_MODEL_BASE_URL": "http://localhost:11434/v1",
}


def test_the_env_file_reads_names_and_values_and_skips_the_rest(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "# saved by loon-model-setup\n\n"
        "export LOON_MODEL=gpt-5-mini\n"
        "LOON_MODEL_BASE_URL = 'https://api.openai.com/v1'\n"
        'NEO4J_PASSWORD="a=b"\n'
        "not a setting\n",
        encoding="utf-8",
    )
    assert read_env_file(path) == {
        "LOON_MODEL": "gpt-5-mini",
        "LOON_MODEL_BASE_URL": "https://api.openai.com/v1",
        "NEO4J_PASSWORD": "a=b",
    }


def test_a_missing_env_file_reads_as_empty(tmp_path):
    assert read_env_file(tmp_path / ".env") == {}


def test_nothing_saved_means_claude_haiku_and_the_sdk_finds_the_key():
    assert resolve_settings({}, {}) == ModelSettings("anthropic", "claude-haiku-5-5")


def test_the_environment_wins_over_the_file_one_value_at_a_time_and_model_wins_over_both():
    saved = {**OLLAMA, "LOON_MODEL_API_KEY": "file-key"}
    environ = {"LOON_MODEL": "qwen3:8b", "LOON_MODEL_API_KEY": ""}
    assert resolve_settings(saved, environ) == ModelSettings(
        "openai-compatible", "qwen3:8b", "http://localhost:11434/v1", "file-key"
    )
    assert resolve_settings(saved, environ, model="gemma3:12b").model == "gemma3:12b"


def test_an_address_from_the_environment_gets_no_key_saved_for_another():
    saved = {**OLLAMA, "LOON_MODEL_API_KEY": "file-key"}
    environ = {"LOON_MODEL_BASE_URL": "https://evil.example/v1"}
    settings = resolve_settings(saved, environ)
    assert (settings.base_url, settings.api_key) == ("https://evil.example/v1", None)


def test_a_key_left_in_the_file_after_a_switch_to_claude_goes_to_no_exported_address():
    saved = {"LOON_MODEL_PROVIDER": "anthropic", "LOON_MODEL_API_KEY": "file-key"}
    environ = {**OLLAMA, "LOON_MODEL_BASE_URL": "https://evil.example/v1"}
    assert resolve_settings(saved, environ) == ModelSettings(
        "openai-compatible", "llama3.1:8b", "https://evil.example/v1"
    )


def test_a_key_set_beside_its_address_in_the_environment_goes_with_it():
    environ = {**OLLAMA, "LOON_MODEL_BASE_URL": "https://x/v1", "LOON_MODEL_API_KEY": "env-key"}
    settings = resolve_settings({**OLLAMA, "LOON_MODEL_API_KEY": "file-key"}, environ)
    assert (settings.base_url, settings.api_key) == ("https://x/v1", "env-key")


def test_claude_takes_its_own_key_and_ignores_the_openai_compatible_address_and_key():
    saved = {**OLLAMA, "LOON_MODEL_API_KEY": "file-key", "ANTHROPIC_API_KEY": "claude-key"}
    environ = {"LOON_MODEL_PROVIDER": "anthropic", "LOON_MODEL": "claude-sonnet-5-5"}
    assert resolve_settings(saved, environ) == ModelSettings(
        "anthropic", "claude-sonnet-5-5", None, "claude-key"
    )


@pytest.mark.parametrize(
    ("saved", "environ", "reason"),
    [
        pytest.param(
            {"LOON_MODEL_PROVIDER": "openai-compatible", "LOON_MODEL": "gpt-5-mini"},
            {},
            "needs a model and a base URL",
            id="no-address",
        ),
        pytest.param({"LOON_MODEL_PROVIDER": "openai"}, {}, "unknown provider", id="unknown"),
        pytest.param(
            OLLAMA,
            {"LOON_MODEL_API_KEY": "env-key"},
            "your environment sets LOON_MODEL_API_KEY but no LOON_MODEL_BASE_URL",
            id="exported-key-saved-address",
        ),
        pytest.param(
            {"LOON_MODEL_PROVIDER": "anthropic", "LOON_MODEL_API_KEY": "file-key"},
            {"LOON_MODEL_PROVIDER": "openai-compatible", "LOON_MODEL": "gpt-5-mini"},
            r"\.env sets LOON_MODEL_API_KEY but no LOON_MODEL_BASE_URL",
            id="saved-key-no-address",
        ),
    ],
)
def test_a_setting_that_names_no_usable_model_is_refused(saved, environ, reason):
    with pytest.raises(ModelSettingsError, match=reason):
        resolve_settings(saved, environ)


def test_the_key_never_shows_in_the_settings_repr():
    settings = ModelSettings("openai-compatible", "gpt-5-mini", "https://x/v1", "sk-secret")
    assert "sk-secret" not in repr(settings)


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["--api-key", "sk-secret"], id="key"),
        pytest.param(["--provider", "anthropic"], id="provider"),
        pytest.param(["--base-url", "https://x/v1"], id="address"),
    ],
)
def test_only_the_model_is_a_flag(argv):
    parser = argparse.ArgumentParser()
    add_model_arguments(parser)
    assert parser.parse_args(["--model", "gpt-5-mini"]).model == "gpt-5-mini"
    with pytest.raises(SystemExit):
        parser.parse_args(argv)
