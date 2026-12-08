"""A language model behind one small interface, so tests run with a fake."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

DEFAULT_MODEL = "claude-haiku-5-5"
MAX_OUTPUT_TOKENS = 16000
EFFORT = "medium"
# Dollars per million input and output tokens, for prompts of 100K tokens or fewer.
PRICES: Mapping[str, tuple[float, float]] = {"claude-haiku-5-5": (0.10, 0.50)}


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class ModelRequest:
    """
    @param schema: the JSON Schema the reply must follow.
    """

    system: str
    turns: tuple[Turn, ...]
    schema: Mapping[str, Any]


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens
        )


NO_USAGE = Usage(0, 0)


@dataclass(frozen=True)
class ModelReply:
    """
    @param text: the reply's text, or None when the model declined or ran out of tokens.
    """

    text: str | None
    usage: Usage


class ModelClient(Protocol):
    @property
    def model(self) -> str: ...

    def complete(self, request: ModelRequest) -> ModelReply: ...


def cost(model: str, usage: Usage) -> float | None:
    """@returns dollars, or None for a model with no known price."""
    price = PRICES.get(model)
    if price is None:
        return None
    return (usage.input_tokens * price[0] + usage.output_tokens * price[1]) / 1_000_000


class ModelDependencyError(RuntimeError):
    """model_client: the anthropic package is not installed."""

    def __init__(self) -> None:
        super().__init__("model_client: anthropic is missing; install with `uv sync --extra model`")


class AnthropicModelClient:
    """
    Claude through the Anthropic API. The SDK reads the API key from the environment
    and retries rate limits and server errors itself.
    """

    def __init__(self, model: str = DEFAULT_MODEL) -> None:
        try:
            import anthropic
        except ImportError as err:
            raise ModelDependencyError() from err
        self._client = anthropic.Anthropic()
        self._model = model

    @property
    def model(self) -> str:
        return self._model

    def complete(self, request: ModelRequest) -> ModelReply:
        response = self._client.messages.create(
            model=self._model,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=request.system,
            messages=[{"role": turn.role, "content": turn.text} for turn in request.turns],
            output_config={
                "effort": EFFORT,
                "format": {"type": "json_schema", "schema": dict(request.schema)},
            },
        )
        usage = Usage(response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason in ("refusal", "max_tokens"):
            return ModelReply(None, usage)
        return ModelReply(_text(response.content), usage)


def _text(blocks: Sequence[Any]) -> str | None:
    return next((block.text for block in blocks if block.type == "text"), None)
