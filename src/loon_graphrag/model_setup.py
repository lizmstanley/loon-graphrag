"""Ask which model to use, check it answers, and save the choice in `.env`."""

import argparse
import getpass
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from loon_graphrag.model_client import (
    DEFAULT_MODEL,
    OPENAI_COMPATIBLE,
    ModelDependencyError,
    ModelRequest,
    ModelServiceError,
    Turn,
)
from loon_graphrag.model_settings import (
    ANTHROPIC,
    ANTHROPIC_KEY_VAR,
    API_KEY_VAR,
    BASE_URL_VAR,
    ENV_FILE,
    MODEL_VAR,
    PROVIDER_VAR,
    ModelSettings,
    ModelSettingsError,
    Provider,
    build_client,
    read_env_file,
    resolve_settings,
)

MAX_TRIES = 3
OLLAMA_URL = "http://localhost:11434/v1"
LM_STUDIO_URL = "http://localhost:1234/v1"
CHECK_REQUEST = ModelRequest(
    system="Reply with JSON only.",
    turns=(Turn("user", 'Reply with {"ok": true}.'),),
    schema={
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    },
)


class KeyRule(Enum):
    REQUIRED = "required"
    OPTIONAL = "optional"
    NONE = "none"


@dataclass(frozen=True)
class Preset:
    """@param base_url: None when the user must type the address."""

    label: str
    provider: Provider
    base_url: str | None
    key: KeyRule
    model: str | None = None


PRESETS = (
    Preset("Claude, through the Anthropic API", ANTHROPIC, None, KeyRule.OPTIONAL, DEFAULT_MODEL),
    Preset("OpenAI", OPENAI_COMPATIBLE, "https://api.openai.com/v1", KeyRule.REQUIRED),
    Preset(
        "Gemini, through its OpenAI-compatible endpoint",
        OPENAI_COMPATIBLE,
        "https://generativelanguage.googleapis.com/v1beta/openai",
        KeyRule.REQUIRED,
    ),
    Preset("Ollama, on this computer", OPENAI_COMPATIBLE, OLLAMA_URL, KeyRule.NONE),
    Preset("LM Studio, on this computer", OPENAI_COMPATIBLE, LM_STUDIO_URL, KeyRule.NONE),
    Preset("Another OpenAI-compatible service", OPENAI_COMPATIBLE, None, KeyRule.OPTIONAL),
)


class SetupError(RuntimeError):
    """model_setup: no usable answer, or the test call failed; nothing was saved."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"model_setup: {reason}; nothing was saved")
        self.reason = reason


type Ask = Callable[[str], str]


def run_setup(
    env_path: Path,
    environ: Mapping[str, str],
    ask: Ask = input,
    ask_secret: Ask = getpass.getpass,
    say: Callable[[str], None] = print,
) -> ModelSettings:
    """
    Writes the settings only after the test call succeeds.

    @raises SetupError: an answer stayed invalid, or the model did not answer.
    """
    saved = read_env_file(env_path)
    preset = _choose_preset(ask, say)
    model = _ask_value(ask, "Model", preset.model)
    base_url = (
        None if preset.provider == ANTHROPIC else _ask_value(ask, "Base URL", preset.base_url)
    )
    typed_key = _ask_key(preset, ask_secret)
    key = typed_key
    if preset.provider == ANTHROPIC and key is None:
        key = environ.get(ANTHROPIC_KEY_VAR) or saved.get(ANTHROPIC_KEY_VAR)
    settings = ModelSettings(preset.provider, model, base_url, key)
    say(f"Sending one test request to {model}...")
    say(check_settings(settings))
    updates = _updates(settings, typed_key)
    write_env_file(env_path, updates)
    say(
        f"Saved to {env_path}, readable only by you. Every model command uses it; "
        "--provider, --model, and --base-url override it for one run."
    )
    overridden = _overridden(read_env_file(env_path), environ)
    if overridden:
        say(f"Your environment sets {', '.join(overridden)}, which wins over the saved choice.")
    return settings


def _overridden(saved: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """The names, never the values, of the variables the environment sets that change a
    saved setting, as the model commands resolve them. A setting that changes only because
    another variable switched the provider names nothing of its own."""
    alone = resolve_settings(saved, {})
    try:
        actual = resolve_settings(saved, environ)
    except ModelSettingsError:
        return [PROVIDER_VAR] if environ.get(PROVIDER_VAR) else []
    key_var = ANTHROPIC_KEY_VAR if actual.provider == ANTHROPIC else API_KEY_VAR
    names = {"provider": PROVIDER_VAR, "model": MODEL_VAR, "base_url": BASE_URL_VAR}
    names["api_key"] = key_var
    return [
        var
        for name, var in names.items()
        if getattr(alone, name) != getattr(actual, name)
        and environ.get(var)
        and environ.get(var) == getattr(actual, name)
    ]


def _choose_preset(ask: Ask, say: Callable[[str], None]) -> Preset:
    for number, preset in enumerate(PRESETS, start=1):
        say(f"{number}. {preset.label}")
    for _ in range(MAX_TRIES):
        answer = ask("Provider [1]: ").strip() or "1"
        if answer.isdigit() and 1 <= int(answer) <= len(PRESETS):
            return PRESETS[int(answer) - 1]
        say(f"Enter a number from 1 to {len(PRESETS)}.")
    raise SetupError("no provider chosen")


def _ask_value(ask: Ask, name: str, default: str | None) -> str:
    prompt = f"{name} [{default}]: " if default else f"{name}: "
    for _ in range(MAX_TRIES):
        answer = ask(prompt).strip() or default
        if answer:
            return answer
    raise SetupError(f"no {name.lower()} given")


def _ask_key(preset: Preset, ask_secret: Ask) -> str | None:
    """@returns the typed key, or None when the preset needs none or the user typed none."""
    if preset.key is KeyRule.NONE:
        return None
    if preset.key is KeyRule.OPTIONAL:
        hint = "keep the saved key or `ant auth login`" if preset.provider == ANTHROPIC else "none"
        return ask_secret(f"API key (hidden; empty for {hint}): ").strip() or None
    for _ in range(MAX_TRIES):
        key = ask_secret("API key (hidden): ").strip()
        if key:
            return key
    raise SetupError("no API key given")


def check_settings(settings: ModelSettings) -> str:
    """
    @returns a line with the tokens the test call took.
    @raises SetupError: the call failed, or the reply was not the JSON asked for.
    """
    try:
        reply = build_client(settings).complete(CHECK_REQUEST)
    except (ModelDependencyError, ModelServiceError, *_sdk_errors()) as err:
        raise SetupError(f"{type(err).__name__}: {err}") from err
    if not _is_ok(reply.text):
        raise SetupError(f"the model replied {reply.text!r}, not the JSON asked for")
    tokens = f"{reply.usage.input_tokens} input and {reply.usage.output_tokens} output tokens"
    return f"The model answered, using {tokens}."


def _sdk_errors() -> tuple[type[Exception], ...]:
    """The Anthropic SDK's base error, when it is installed."""
    try:
        import anthropic
    except ImportError:
        return ()
    return (anthropic.AnthropicError,)


def _is_ok(text: str | None) -> bool:
    if text is None:
        return False
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return isinstance(value, dict) and isinstance(value.get("ok"), bool)


def _updates(settings: ModelSettings, typed_key: str | None) -> dict[str, str | None]:
    """
    None removes a line. Claude keeps a saved key the user left blank; an OpenAI-compatible
    service drops one, so a key for one service is never sent to another.
    """
    updates: dict[str, str | None] = {
        PROVIDER_VAR: settings.provider,
        MODEL_VAR: settings.model,
        BASE_URL_VAR: settings.base_url,
    }
    if settings.provider == ANTHROPIC:
        if typed_key is not None:
            updates[ANTHROPIC_KEY_VAR] = typed_key
        return updates
    return {**updates, API_KEY_VAR: typed_key}


def write_env_file(path: Path, updates: Mapping[str, str | None]) -> None:
    """
    Replaces or removes each named line, keeps every other line, and appends new names.
    The file is readable only by its owner, from the moment it exists.
    """
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    kept: list[str] = []
    for line in lines:
        name = line.strip().removeprefix("export ").split("=", 1)[0].strip()
        if name not in updates:
            kept.append(line)
        elif updates[name] is not None:
            kept.append(f"{name}={updates[name]}")
    present = {line.split("=", 1)[0] for line in kept}
    kept += [f"{n}={v}" for n, v in updates.items() if v is not None and n not in present]
    partial = path.with_name(path.name + ".part")
    partial.unlink(missing_ok=True)
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write("".join(line + "\n" for line in kept))
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-model-setup",
        description=f"Choose the model that answers, check it, and save it in {ENV_FILE}.",
    )
    parser.parse_args(argv)
    try:
        run_setup(ENV_FILE, os.environ)
    except SetupError as err:
        raise SystemExit(str(err)) from err
    except (EOFError, KeyboardInterrupt) as err:
        raise SystemExit("model_setup: cancelled; nothing was saved") from err


if __name__ == "__main__":
    main()
