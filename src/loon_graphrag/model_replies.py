"""Ask a language model for a reply that code checks: an invalid reply goes back with the
reason it failed, and each valid one is cached on disk."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from loon_graphrag.model_client import (
    EFFORT,
    MAX_OUTPUT_TOKENS,
    NO_USAGE,
    ModelClient,
    ModelRequest,
    Turn,
    Usage,
)

DEFAULT_CACHE_DIR = Path("data/model_cache")
MAX_ATTEMPTS = 3
CORRECTION = "That reply was invalid: {reason}. Reply again with JSON that follows the schema."


class InvalidReplyError(ValueError):
    """model_replies: a model reply is not JSON that follows the request's schema."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"model_replies: invalid reply: {reason}")
        self.reason = reason


class NoValidReplyError(RuntimeError):
    """model_replies: every attempt at a request returned an invalid reply."""

    def __init__(self, label: str, attempts: int, reason: str, usage: Usage) -> None:
        super().__init__(f"model_replies: {label}: {attempts} invalid replies, last: {reason}")
        self.label = label
        self.reason = reason
        self.usage = usage


@dataclass(frozen=True)
class Reply[T]:
    """
    @param usage: tokens for every attempt, the invalid ones included.
    @param is_cached: read from the cache, so this run spent nothing on it.
    """

    value: T
    usage: Usage
    is_cached: bool


type Parser[T] = Callable[[str | None], T]


class CheckedModel:
    """
    Sends one request at a time and caches each valid reply on disk under a hash of the
    model and everything the request sends, so a rerun spends nothing.
    """

    def __init__(self, client: ModelClient, cache_dir: Path) -> None:
        self._client = client
        self._cache_dir = cache_dir

    @property
    def model(self) -> str:
        return self._client.model

    def ask[T](self, first: ModelRequest, parse: Parser[T], label: str) -> Reply[T]:
        """
        An invalid reply is retried with the reason it failed, up to MAX_ATTEMPTS.

        @param parse: reads the reply text, raising InvalidReplyError when it is invalid.
        @param label: names the request in the error.
        @raises NoValidReplyError: no attempt returned a valid reply.
        """
        path = self._cache_dir / f"{self._key(first)}.json"
        if path.is_file():
            cached = json.loads(path.read_text(encoding="utf-8"))
            usage = Usage(cached["input_tokens"], cached["output_tokens"])
            return Reply(parse(cached["text"]), usage, is_cached=True)
        current, usage, reason = first, NO_USAGE, ""
        for _ in range(MAX_ATTEMPTS):
            reply = self._client.complete(current)
            usage += reply.usage
            try:
                value = parse(reply.text)
            except InvalidReplyError as err:
                reason = err.reason
                current = _retry(first, current, reply.text, reason)
                continue
            self._store(path, reply.text, usage)
            return Reply(value, usage, is_cached=False)
        raise NoValidReplyError(label, MAX_ATTEMPTS, reason, usage)

    def _key(self, first: ModelRequest) -> str:
        payload = {
            "model": self._client.model,
            "effort": EFFORT,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": first.system,
            "turns": [[turn.role, turn.text] for turn in first.turns],
            "schema": first.schema,
            **self._client.cache_scope,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _store(self, path: Path, text: str | None, usage: Usage) -> None:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        body = {
            "text": text,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        }
        partial = path.with_suffix(".part")
        partial.write_text(json.dumps(body), encoding="utf-8")
        partial.replace(path)


def _retry(
    first: ModelRequest, current: ModelRequest, text: str | None, reason: str
) -> ModelRequest:
    """A reply with no text has nothing to correct, so the first request goes again."""
    if text is None:
        return first
    turns = (
        *current.turns,
        Turn("assistant", text),
        Turn("user", CORRECTION.format(reason=reason)),
    )
    return ModelRequest(current.system, turns, current.schema)
