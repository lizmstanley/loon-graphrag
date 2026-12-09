"""Which model answers: settings saved in `.env`, which the environment and then command-line
flags override."""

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
    """model_settings: the saved settings, environment, and flags don't name a usable model."""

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


@dataclass(frozen=True)
class _Layer:
    """One source of settings: the saved file or the environment."""

    provider: str
    model: str | None
    base_url: str | None
    api_key: str | None = field(repr=False)


def _layer(values: Mapping[str, str], provider: str) -> _Layer:
    """@param provider: the provider when this source names none."""
    return _Layer(
        values.get(PROVIDER_VAR) or provider,
        values.get(MODEL_VAR) or None,
        values.get(BASE_URL_VAR) or None,
        values.get(API_KEY_VAR) or None,
    )


def resolve_settings(
    saved: Mapping[str, str],
    environ: Mapping[str, str],
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> ModelSettings:
    """
    Each value comes from its flag, else the environment, else the saved file. A model and
    address belong to the provider of the source that set them, so a source naming another
    provider than the chosen one adds neither. Environment values that name no provider
    belong to the chosen one: the flag's, else the saved one. An OpenAI-compatible key goes
    only to the address set beside it in the same source; a key exported with no address
    goes to the saved address, never to an address from a flag.

    @raises ModelSettingsError: an unknown provider, an OpenAI-compatible one with no model
        or address, or a saved OpenAI-compatible key with no saved address.
    """
    file = _layer(saved, ANTHROPIC)
    env = _layer(environ, provider or file.provider)
    chosen = provider or env.provider
    if chosen == ANTHROPIC and base_url:
        raise ModelSettingsError(f"--base-url applies only to {OPENAI_COMPATIBLE}")
    if chosen not in PROVIDERS:
        raise ModelSettingsError(f"unknown provider {chosen!r}; expected one of {PROVIDERS}")
    layers = [layer for layer in (env, file) if layer.provider == chosen]
    chosen_model = model or next((lay.model for lay in layers if lay.model), None)
    if chosen == ANTHROPIC:
        key = environ.get(ANTHROPIC_KEY_VAR) or saved.get(ANTHROPIC_KEY_VAR) or None
        return ModelSettings(ANTHROPIC, chosen_model or DEFAULT_MODEL, api_key=key)
    if file.provider == chosen and file.api_key and not file.base_url:
        raise ModelSettingsError(
            f"{ENV_FILE} has {API_KEY_VAR} but no {BASE_URL_VAR}, so the key has no address "
            "to go to; run loon-model-setup, or add the address beside the key"
        )
    chosen_url = base_url or next((lay.base_url for lay in layers if lay.base_url), None)
    if not chosen_model or not chosen_url:
        raise ModelSettingsError(
            f"{OPENAI_COMPATIBLE} needs a model and a base URL; run loon-model-setup, "
            "or pass --model and --base-url"
        )
    keys = (lay.api_key for lay in layers if lay.api_key and _is_key_for(lay, chosen_url, base_url))
    key = next(keys, None)
    return ModelSettings(OPENAI_COMPATIBLE, chosen_model, chosen_url, key)


def _is_key_for(layer: _Layer, chosen_url: str, flag_url: str | None) -> bool:
    if layer.base_url is None:
        return flag_url is None
    return layer.base_url == chosen_url


def build_client(settings: ModelSettings) -> ModelClient:
    if settings.provider == ANTHROPIC:
        return AnthropicModelClient(settings.model, settings.api_key)
    if settings.base_url is None:
        raise ModelSettingsError(f"{OPENAI_COMPATIBLE} needs a base URL")
    return OpenAICompatibleModelClient(settings.model, settings.base_url, settings.api_key)


def add_model_arguments(parser: argparse.ArgumentParser) -> None:
    """The flags that override the saved model for one run. A key is never a flag, since
    the shell would keep it in its history."""
    parser.add_argument("--provider", choices=PROVIDERS, help="overrides the saved provider")
    parser.add_argument("--model", help=f"overrides the saved model; default {DEFAULT_MODEL}")
    parser.add_argument("--base-url", help=f"the {OPENAI_COMPATIBLE} service's address")


def settings_from_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> ModelSettings:
    """Reads `.env` in the current folder; a bad combination exits through the parser."""
    try:
        return resolve_settings(
            read_env_file(ENV_FILE), os.environ, args.provider, args.model, args.base_url
        )
    except ModelSettingsError as err:
        parser.error(err.reason)
