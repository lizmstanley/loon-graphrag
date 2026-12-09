"""Which model answers: settings saved in `.env`, which the environment overrides, and
`--model` for one run."""

import argparse
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from loon_graphrag.model_client import (
    DEFAULT_MODEL,
    OPENAI_COMPATIBLE,
    AnthropicModelClient,
    ModelClient,
    OpenAICompatibleModelClient,
)

ENV_FILE = Path(".env")
ANTHROPIC = "anthropic"
PROVIDERS = (ANTHROPIC, OPENAI_COMPATIBLE)
PROVIDER_VAR = "LOON_MODEL_PROVIDER"
MODEL_VAR = "LOON_MODEL"
BASE_URL_VAR = "LOON_MODEL_BASE_URL"
API_KEY_VAR = "LOON_MODEL_API_KEY"
ANTHROPIC_KEY_VAR = "ANTHROPIC_API_KEY"

type Provider = Literal["anthropic", "openai-compatible"]


class ModelSettingsError(ValueError):
    """model_settings: the saved settings and environment name no usable model."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"model_settings: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class ModelSettings:
    """
    @param base_url: the OpenAI-compatible service's address; None for Anthropic.
    @param api_key: None for a local server, or for Claude to use `ant auth login`'s profile.
    """

    provider: Provider
    model: str
    base_url: str | None = None
    api_key: str | None = field(default=None, repr=False)


def read_env_file(path: Path) -> dict[str, str]:
    """
    `NAME=value` lines; blank lines, `#` comments, an `export ` prefix, and quotes around a
    value are allowed. A missing file reads as empty.
    """
    if not path.is_file():
        return {}
    pairs = (_pair(line) for line in path.read_text(encoding="utf-8").splitlines())
    return dict(pair for pair in pairs if pair is not None)


def _pair(line: str) -> tuple[str, str] | None:
    text = line.strip().removeprefix("export ").strip()
    if not text or text.startswith("#") or "=" not in text:
        return None
    name, value = (part.strip() for part in text.split("=", 1))
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return name, value


def resolve_settings(
    saved: Mapping[str, str], environ: Mapping[str, str], model: str | None = None
) -> ModelSettings:
    """
    Each value comes from the environment, else the saved file, else its default, and `model`
    wins over both. The address and key come as a pair: from the environment when it sets
    either, else from the saved file, so a key goes only to the address set beside it.

    @raises ModelSettingsError: an unknown provider, an OpenAI-compatible one with no model
        or address, or a key with no address beside it.
    """
    provider = _value(PROVIDER_VAR, saved, environ) or ANTHROPIC
    if provider not in PROVIDERS:
        raise ModelSettingsError(f"unknown provider {provider!r}; expected one of {PROVIDERS}")
    chosen_model = model or _value(MODEL_VAR, saved, environ)
    if provider == ANTHROPIC:
        key = _value(ANTHROPIC_KEY_VAR, saved, environ)
        return ModelSettings(ANTHROPIC, chosen_model or DEFAULT_MODEL, api_key=key)
    base_url, key = _address_and_key(saved, environ)
    if not chosen_model or not base_url:
        raise ModelSettingsError(
            f"{OPENAI_COMPATIBLE} needs a model and a base URL; run loon-model-setup"
        )
    return ModelSettings(OPENAI_COMPATIBLE, chosen_model, base_url, key)


def _value(name: str, saved: Mapping[str, str], environ: Mapping[str, str]) -> str | None:
    return environ.get(name) or saved.get(name) or None


def _address_and_key(
    saved: Mapping[str, str], environ: Mapping[str, str]
) -> tuple[str | None, str | None]:
    """@raises ModelSettingsError: the source of the pair sets a key but no address."""
    from_environ = bool(environ.get(BASE_URL_VAR) or environ.get(API_KEY_VAR))
    source, where = (environ, "your environment") if from_environ else (saved, str(ENV_FILE))
    base_url = source.get(BASE_URL_VAR) or None
    key = source.get(API_KEY_VAR) or None
    if key and not base_url:
        raise ModelSettingsError(
            f"{where} sets {API_KEY_VAR} but no {BASE_URL_VAR}, so the key has no address "
            "to go to; set both there, or run loon-model-setup"
        )
    return base_url, key


def build_client(settings: ModelSettings) -> ModelClient:
    if settings.provider == ANTHROPIC:
        return AnthropicModelClient(settings.model, settings.api_key)
    if settings.base_url is None:
        raise ModelSettingsError(f"{OPENAI_COMPATIBLE} needs a base URL")
    return OpenAICompatibleModelClient(settings.model, settings.base_url, settings.api_key)


def add_model_arguments(parser: argparse.ArgumentParser) -> None:
    """The provider, address, and key are never flags: switching provider means running
    setup again, and the shell would keep a key in its history."""
    parser.add_argument("--model", help=f"overrides the saved model; default {DEFAULT_MODEL}")


def settings_from_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> ModelSettings:
    """Reads `.env` in the current folder; a bad combination exits through the parser."""
    try:
        return resolve_settings(read_env_file(ENV_FILE), os.environ, args.model)
    except ModelSettingsError as err:
        parser.error(err.reason)
