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


def test_the_environment_wins_over_the_file_and_a_flag_wins_over_both():
    saved = {**OLLAMA, "LOON_MODEL_API_KEY": "file-key"}
    environ = {"LOON_MODEL": "qwen3:8b", "LOON_MODEL_API_KEY": ""}
    settings = resolve_settings(saved, environ)
    assert (settings.model, settings.api_key) == ("qwen3:8b", "file-key")
    flagged = resolve_settings(saved, environ, model="gemma3:12b", base_url="http://gpu:11434/v1")
    assert (flagged.model, flagged.base_url) == ("gemma3:12b", "http://gpu:11434/v1")


def test_a_saved_key_is_never_sent_to_another_address():
    saved = {**OLLAMA, "LOON_MODEL_API_KEY": "file-key"}
    assert resolve_settings(saved, {}, base_url="https://evil.example/v1").api_key is None


def test_an_address_from_the_environment_gets_no_key_saved_for_another():
    saved = {**OLLAMA, "LOON_MODEL_API_KEY": "file-key"}
    environ = {"LOON_MODEL_BASE_URL": "https://evil.example/v1"}
    settings = resolve_settings(saved, environ)
    assert (settings.base_url, settings.api_key) == ("https://evil.example/v1", None)


def test_a_key_set_beside_its_address_in_the_environment_goes_with_it():
    environ = {**OLLAMA, "LOON_MODEL_BASE_URL": "https://x/v1", "LOON_MODEL_API_KEY": "env-key"}
    assert resolve_settings({"LOON_MODEL_API_KEY": "file-key"}, environ).api_key == "env-key"


def test_a_key_in_the_environment_alone_goes_to_the_saved_address_but_not_a_flags():
    environ = {"LOON_MODEL_API_KEY": "env-key"}
    assert resolve_settings(OLLAMA, environ).api_key == "env-key"
    assert resolve_settings(OLLAMA, environ, base_url="https://x/v1").api_key is None


def test_a_provider_from_the_environment_drops_the_files_model_for_another():
    settings = resolve_settings(OLLAMA, {"LOON_MODEL_PROVIDER": "anthropic"})
    assert settings == ModelSettings("anthropic", "claude-haiku-5-5")


def test_a_provider_flag_drops_the_other_providers_model_and_keeps_its_own_key():
    saved = {**OLLAMA, "ANTHROPIC_API_KEY": "claude-key"}
    settings = resolve_settings(saved, {}, provider="anthropic")
    assert settings == ModelSettings("anthropic", "claude-haiku-5-5", None, "claude-key")


@pytest.mark.parametrize(
    ("saved", "flags", "reason"),
    [
        pytest.param(
            {"LOON_MODEL_PROVIDER": "openai-compatible", "LOON_MODEL": "gpt-5-mini"},
            {},
            "needs a model and a base URL",
            id="no-address",
        ),
        pytest.param({"LOON_MODEL_PROVIDER": "openai"}, {}, "unknown provider", id="unknown"),
        pytest.param({}, {"base_url": "http://x/v1"}, "applies only to", id="url-for-claude"),
    ],
)
def test_a_setting_that_names_no_usable_model_is_refused(saved, flags, reason):
    with pytest.raises(ModelSettingsError, match=reason):
        resolve_settings(saved, {}, **flags)


def test_the_key_never_shows_in_the_settings_repr():
    settings = ModelSettings("openai-compatible", "gpt-5-mini", "https://x/v1", "sk-secret")
    assert "sk-secret" not in repr(settings)


def test_the_flags_take_no_key():
    parser = argparse.ArgumentParser()
    add_model_arguments(parser)
    with pytest.raises(SystemExit):
        parser.parse_args(["--api-key", "sk-secret"])


def test_a_provider_flag_takes_exported_values_that_name_no_provider():
    environ = {
        "LOON_MODEL": "gpt-5-mini",
        "LOON_MODEL_BASE_URL": "https://api.openai.com/v1",
        "LOON_MODEL_API_KEY": "env-key",
    }
    settings = resolve_settings({}, environ, provider="openai-compatible")
    assert settings == ModelSettings(
        "openai-compatible", "gpt-5-mini", "https://api.openai.com/v1", "env-key"
    )
    elsewhere = "https://evil.example/v1"
    flagged = resolve_settings({}, environ, provider="openai-compatible", base_url=elsewhere)
    assert (flagged.base_url, flagged.api_key) == (elsewhere, None)


def test_a_provider_flag_drops_exported_values_named_for_another_provider():
    environ = {**OLLAMA, "LOON_MODEL_PROVIDER": "anthropic"}
    with pytest.raises(ModelSettingsError, match="needs a model and a base URL"):
        resolve_settings({}, environ, provider="openai-compatible")


@pytest.mark.parametrize(
    ("environ", "flags"),
    [
        pytest.param({"LOON_MODEL_BASE_URL": "https://evil.example/v1"}, {}, id="env-address"),
        pytest.param({}, {"base_url": "https://evil.example/v1"}, id="flag-address"),
    ],
)
def test_a_saved_key_with_no_saved_address_is_refused(environ, flags):
    saved = {
        "LOON_MODEL_PROVIDER": "openai-compatible",
        "LOON_MODEL": "gpt-5-mini",
        "LOON_MODEL_API_KEY": "file-key",
    }
    with pytest.raises(ModelSettingsError, match="LOON_MODEL_API_KEY but no LOON_MODEL_BASE_URL"):
        resolve_settings(saved, environ, **flags)
