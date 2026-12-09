"""A language model behind one small interface, so tests run with a fake."""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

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

    @property
    def cache_scope(self) -> Mapping[str, str]:
        """Joins the cache key, so replies from one service are never reused for another."""
        ...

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
    """Claude through the Anthropic API. The SDK retries rate limits and server errors."""

    def __init__(self, model: str = DEFAULT_MODEL, api_key: str | None = None) -> None:
        """@param api_key: None lets the SDK find one, as from `ant auth login`'s profile."""
        try:
            import anthropic
        except ImportError as err:
            raise ModelDependencyError() from err
        self._client = anthropic.Anthropic(api_key=api_key)
        self._model = model

    @property
    def model(self) -> str:
        return self._model

    @property
    def cache_scope(self) -> Mapping[str, str]:
        """Empty, so Claude replies keep the cache keys runs before other services wrote."""
        return {}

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


OPENAI_COMPATIBLE = "openai-compatible"
HTTP_ATTEMPTS = 3
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504})
# A local model on a laptop can take minutes on one long article.
REQUEST_TIMEOUT = httpx.Timeout(600.0, connect=10.0)


class ModelServiceError(RuntimeError):
    """model_client: an OpenAI-compatible service refused a request."""

    def __init__(self, base_url: str, status: int, detail: str) -> None:
        super().__init__(f"model_client: {base_url} returned {status}: {detail}")
        self.base_url = base_url
        self.status = status


class OpenAICompatibleModelClient:
    """
    Any service that takes OpenAI chat completions requests: OpenAI, Gemini's
    OpenAI-compatible endpoint, or a local Ollama or LM Studio server. The reply schema goes
    in response_format; a server that ignores it still meets the invalid-reply retry.
    """

    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """@param transport: replaces the network in tests."""
        self._model = model
        self._base_url = base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(headers=headers, timeout=REQUEST_TIMEOUT, transport=transport)

    @property
    def model(self) -> str:
        return self._model

    @property
    def cache_scope(self) -> Mapping[str, str]:
        return {"provider": OPENAI_COMPATIBLE, "base_url": self._base_url}

    def complete(self, request: ModelRequest) -> ModelReply:
        body = self._post(_chat_body(self._model, request))
        try:
            counts = body.get("usage") or {}
            usage = Usage(counts.get("prompt_tokens", 0), counts.get("completion_tokens", 0))
            choice = body["choices"][0]
            message = choice["message"]
            is_cut = choice.get("finish_reason") in ("length", "content_filter")
            text = None if is_cut or message.get("refusal") else message.get("content")
        except (AttributeError, KeyError, IndexError, TypeError) as err:
            raise ModelServiceError(self._base_url, 200, "not a chat completion") from err
        return ModelReply(text, usage)

    def _post(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """
        Retries rate limits, server errors, and lost connections, waiting 1 then 2 seconds.

        @raises ModelServiceError: the service refused the request, or kept failing.
        """
        url = f"{self._base_url}/chat/completions"
        for attempt in range(HTTP_ATTEMPTS):
            is_last = attempt == HTTP_ATTEMPTS - 1
            try:
                response = self._http.post(url, json=payload)
            except httpx.TransportError as err:
                if is_last:
                    raise ModelServiceError(self._base_url, 0, type(err).__name__) from err
                time.sleep(2**attempt)
                continue
            if response.is_success:
                try:
                    return response.json()
                except ValueError as err:
                    raise ModelServiceError(
                        self._base_url, response.status_code, "reply is not JSON"
                    ) from err
            if is_last or response.status_code not in RETRY_STATUSES:
                raise ModelServiceError(self._base_url, response.status_code, _detail(response))
            time.sleep(2**attempt)
        raise AssertionError("unreachable: the last attempt returns or raises")


def _detail(response: httpx.Response) -> str:
    """A refused key's reply can quote the key back, so it is not shown."""
    if response.status_code in (401, 403):
        return "the key was refused"
    return response.text[:500]


def _chat_body(model: str, request: ModelRequest) -> dict[str, Any]:
    """No output token limit: OpenAI's newer models refuse max_tokens and local servers
    default to none, so a cut-off reply comes back as finish_reason length."""
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": request.system},
            *({"role": turn.role, "content": turn.text} for turn in request.turns),
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "reply", "strict": True, "schema": dict(request.schema)},
        },
    }
