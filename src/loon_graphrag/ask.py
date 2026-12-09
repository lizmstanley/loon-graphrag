"""Answer a question from journal and newsletter passages, with each claim cited to its page."""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loon_graphrag.embed import Embedder, SentenceTransformerEmbedder
from loon_graphrag.fetch import year_range
from loon_graphrag.index import DEFAULT_ALIAS, DEFAULT_URL, indexed_model
from loon_graphrag.issue import FLICKER, LOON, Publication
from loon_graphrag.model_client import (
    NO_USAGE,
    ModelRequest,
    Turn,
    Usage,
    cost,
)
from loon_graphrag.model_replies import (
    DEFAULT_CACHE_DIR,
    CheckedModel,
    InvalidReplyError,
    NoValidReplyError,
)
from loon_graphrag.model_settings import add_model_arguments, build_client, settings_from_args
from loon_graphrag.search import (
    DEFAULT_SIZE,
    Passage,
    SearchFilters,
    SearchQueryError,
    SearchSizeError,
    SearchYearsError,
    check_input,
    passages_by_id,
    search,
)

if TYPE_CHECKING:
    from opensearchpy import OpenSearch

logger = logging.getLogger(__name__)

NOT_FOUND = "The passages found don't answer this question."

SYSTEM_PROMPT = """\
You answer questions about birds in Minnesota from passages of The Flicker and The Loon, \
the journal of the Minnesota Ornithologists' Union. The passages come from a search over \
OCR text of scanned pages, so they can hold misread letters, and many will not be about \
the question.

Use only the passages. Add nothing you know from elsewhere, even when you are sure of it.

Answer in a few claims. Each claim is one short sentence that states one fact and cites \
the IDs of the passages that state it. Leave out a fact a passage only hints at.

When the passages don't hold the answer, set answered to false and give no claims. Set \
answered to true only when the claims answer the question.

Reply with JSON only."""

REPLY_FIELDS = frozenset({"answered", "claims"})
CLAIM_FIELDS = frozenset({"statement", "passages"})


type Retriever = Callable[[str], Sequence[Passage]]


@dataclass(frozen=True)
class Claim:
    statement: str
    passage_ids: tuple[str, ...]


@dataclass(frozen=True)
class Answer:
    """
    @param claims: empty when the passages don't hold the answer.
    @param usage: tokens for every attempt, the invalid ones included.
    @param is_cached: read from the cache, so this run spent nothing on it.
    """

    question: str
    passages: tuple[Passage, ...]
    claims: tuple[Claim, ...]
    usage: Usage
    is_cached: bool

    @property
    def is_answered(self) -> bool:
        return bool(self.claims)

    def cited(self) -> tuple[Passage, ...]:
        """The passages the claims cite, in order of first citation."""
        by_id = {passage.id: passage for passage in self.passages}
        ids = dict.fromkeys(i for claim in self.claims for i in claim.passage_ids)
        return tuple(by_id[i] for i in ids)


class PassageTextError(LookupError):
    """ask: the index holds no document for a chunk search returned."""

    def __init__(self, chunk_id: str) -> None:
        super().__init__(f"ask: no indexed text for chunk {chunk_id}")
        self.chunk_id = chunk_id


def search_passages(
    client: OpenSearch,
    embedder: Embedder,
    question: str,
    filters: SearchFilters,
    *,
    alias: str = DEFAULT_ALIAS,
    size: int = DEFAULT_SIZE,
) -> list[Passage]:
    """
    Hybrid search, then each result's whole chunk text, since search returns only
    highlighted fragments.

    @raises SearchQueryError, SearchSizeError, SearchYearsError: as `check_input`.
    @raises PassageTextError: a result's chunk is gone from the index.
    """
    results = search(client, embedder, question, filters, alias=alias, size=size)
    if not results:
        return []
    found = {p.id: p for p in passages_by_id(client, [r.id for r in results], alias=alias)}
    missing = next((r.id for r in results if r.id not in found), None)
    if missing is not None:
        raise PassageTextError(missing)
    return [found[r.id] for r in results]


def schema(passages: Sequence[Passage]) -> dict[str, Any]:
    claim = {
        "type": "object",
        "properties": {
            "statement": {"type": "string"},
            "passages": {
                "type": "array",
                "items": {"type": "string", "enum": [passage.id for passage in passages]},
            },
        },
        "required": ["statement", "passages"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "answered": {"type": "boolean"},
            "claims": {"type": "array", "items": claim},
        },
        "required": ["answered", "claims"],
        "additionalProperties": False,
    }


def render_passages(passages: Sequence[Passage]) -> str:
    """Each passage under its ID and citation, then its heading and text."""
    blocks = []
    for passage in passages:
        lines = [f"[ID {passage.id}] {passage.citation}"]
        if passage.heading:
            lines.append(f"Heading: {passage.heading}")
        lines.append(passage.text)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def render(question: str, passages: Sequence[Passage]) -> str:
    return f"Question: {question}\n\nPassages:\n\n{render_passages(passages)}"


def request(question: str, passages: Sequence[Passage]) -> ModelRequest:
    return ModelRequest(
        system=SYSTEM_PROMPT,
        turns=(Turn("user", render(question, passages)),),
        schema=schema(passages),
    )


def parse_reply(text: str | None, passage_ids: frozenset[str]) -> tuple[Claim, ...]:
    """
    @returns the claims, empty when the reply says the passages don't hold the answer.
    @raises InvalidReplyError: no text, not JSON, a missing or extra field, a claim with
        no statement or no passage, a passage ID not among those sent, or claims that
        disagree with `answered`.
    """
    if text is None:
        raise InvalidReplyError("no reply text")
    try:
        reply = json.loads(text)
    except json.JSONDecodeError as err:
        raise InvalidReplyError("not JSON") from err
    if not isinstance(reply, dict) or set(reply) != REPLY_FIELDS:
        raise InvalidReplyError('expected an object with only "answered" and "claims"')
    answered, items = reply["answered"], reply["claims"]
    if not isinstance(answered, bool) or not isinstance(items, list):
        raise InvalidReplyError('"answered" is not true or false, or "claims" is not a list')
    claims = tuple(_claim(item, passage_ids) for item in items)
    if answered and not claims:
        raise InvalidReplyError("answered is true but there are no claims")
    if not answered and claims:
        raise InvalidReplyError("answered is false but there are claims")
    return claims


def _claim(item: Any, passage_ids: frozenset[str]) -> Claim:
    if not isinstance(item, dict) or set(item) != CLAIM_FIELDS:
        raise InvalidReplyError("a claim needs exactly statement and passages")
    statement, cited = item["statement"], item["passages"]
    if not isinstance(statement, str) or not statement.strip():
        raise InvalidReplyError("a claim has no statement")
    if not isinstance(cited, list) or not cited:
        raise InvalidReplyError(f"the claim {statement!r} cites no passage")
    if not all(isinstance(i, str) for i in cited):
        raise InvalidReplyError(f"the claim {statement!r} cites a passage ID that is not text")
    unknown = [i for i in cited if i not in passage_ids]
    if unknown:
        raise InvalidReplyError(f"{unknown[0]!r} is not the ID of a passage sent")
    return Claim(statement.strip(), tuple(dict.fromkeys(cited)))


def answer(model: CheckedModel, retrieve: Retriever, question: str) -> Answer:
    """
    No passages: the answer is that they don't hold it, and the model is not asked.

    @raises NoValidReplyError: no attempt returned a valid reply.
    """
    passages = tuple(retrieve(question))
    if not passages:
        return Answer(question, (), (), NO_USAGE, is_cached=False)
    ids = frozenset(passage.id for passage in passages)
    reply = model.ask(
        request(question, passages), lambda text: parse_reply(text, ids), repr(question)
    )
    return Answer(question, passages, reply.value, reply.usage, reply.is_cached)


def format_answer(result: Answer) -> str:
    """Each claim with its citation numbers, then the numbered citations."""
    if not result.is_answered:
        return NOT_FOUND
    cited = result.cited()
    number = {passage.id: n for n, passage in enumerate(cited, start=1)}
    claims = [
        f"{claim.statement} [{', '.join(str(number[i]) for i in claim.passage_ids)}]"
        for claim in result.claims
    ]
    sources = [f"[{number[p.id]}] {p.citation}" for p in cited]
    return "\n".join(claims) + "\n\n" + "\n".join(sources)


def usage_line(model: str, usage: Usage, is_cached: bool) -> str:
    dollars = cost(model, usage)
    price = "no known price" if dollars is None else f"${dollars:.4f}"
    origin = ", from the cache" if is_cached else ""
    tokens = f"{usage.input_tokens:,} input and {usage.output_tokens:,} output tokens"
    return f"{tokens}, {price}{origin}"


def quiet_logging() -> None:
    """This package's messages, and only warnings from the libraries, whose request logs
    would bury the answer."""
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    logging.getLogger("loon_graphrag").setLevel(logging.INFO)


def main(argv: Sequence[str] | None = None) -> None:
    from opensearchpy import OpenSearch

    parser = argparse.ArgumentParser(
        prog="loon-ask",
        description="Answer a question from the journal and newsletter, citing each page.",
    )
    parser.add_argument("question", help="a question in plain words")
    parser.add_argument("--years", type=year_range, help="a year or range: 1957, 1950-1959")
    parser.add_argument("--journal", choices=[FLICKER, LOON])
    parser.add_argument(
        "--publication",
        type=Publication,
        choices=list(Publication),
        help="only the journal or only the newsletter; both by default",
    )
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE, help="passages to send")
    add_model_arguments(parser)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--url", default=DEFAULT_URL, help="OpenSearch URL")
    parser.add_argument("--index", default=DEFAULT_ALIAS, help="index alias")
    args = parser.parse_args(argv)
    filters = SearchFilters(years=args.years, journal=args.journal, publication=args.publication)
    try:
        check_input(args.question, filters, args.size)
    except (SearchQueryError, SearchSizeError, SearchYearsError) as err:
        parser.error(str(err))
    settings = settings_from_args(parser, args)
    quiet_logging()
    client = OpenSearch(hosts=[args.url], timeout=60)
    embedder = SentenceTransformerEmbedder(indexed_model(client, args.index))
    model = CheckedModel(build_client(settings), args.cache)

    def retrieve(question: str) -> list[Passage]:
        return search_passages(
            client, embedder, question, filters, alias=args.index, size=args.size
        )

    try:
        result = answer(model, retrieve, args.question)
    except NoValidReplyError as err:
        raise SystemExit(str(err)) from err
    print(format_answer(result))
    logger.info("%s", usage_line(settings.model, result.usage, result.is_cached))


if __name__ == "__main__":
    main()
