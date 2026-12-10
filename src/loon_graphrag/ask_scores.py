"""Score loon-ask on questions built from article headlines in held-out years: the share
answered with a citation into the right article, and the share of claims their cited
passages don't support."""

import argparse
import json
import logging
import random
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence, Set
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from loon_graphrag.ask import (
    Answer,
    Claim,
    Retriever,
    answer,
    quiet_logging,
    render_passages,
    search_passages,
    usage_line,
)
from loon_graphrag.embed import SentenceTransformerEmbedder
from loon_graphrag.graph import ARTICLE_INDEX
from loon_graphrag.index import DEFAULT_ALIAS, DEFAULT_URL, indexed_model
from loon_graphrag.issue import Publication, journal_name, volume_number
from loon_graphrag.jsonl import Row
from loon_graphrag.model_client import (
    NO_USAGE,
    ModelRequest,
    Turn,
    Usage,
)
from loon_graphrag.model_replies import (
    DEFAULT_CACHE_DIR,
    CheckedModel,
    InvalidReplyError,
    NoValidReplyError,
    Reply,
)
from loon_graphrag.model_settings import add_model_arguments, build_client, settings_from_args
from loon_graphrag.search import (
    DEFAULT_SIZE,
    MAX_SIZE,
    DocumentKind,
    Passage,
    SearchFilters,
    SearchSizeError,
)
from loon_graphrag.search_questions import article_questions, extracted_pages, is_extracted
from loon_graphrag.tagging import (
    DEFAULT_CHUNK_DIR,
    DEFAULT_REFERENCE_DIR,
    DEFAULT_SETTINGS,
    load_settings,
)

logger = logging.getLogger(__name__)

DEFAULT_EVAL_DIR = Path("data/eval")
QUESTIONS_FILE = "ask_questions.json"
RESULTS_FILE = "ask_results.jsonl"
DEFAULT_PER_KIND = 14
DEFAULT_SEED = 15
PROGRESS_EVERY = 10
# The species index the questions come from lists journal pages only, so scores stay on
# page chunks.
JOURNAL_ONLY = SearchFilters(publication=Publication.JOURNAL, kind=DocumentKind.PAGE)

_NESTING = re.compile(r"\bnest|\bbreed|\bbrood", re.IGNORECASE)
_FIRST_STATE = re.compile(
    r"\bminnesota's first\b|\bfirst (?:minnesota|state)\b"
    r"|\bfirst\b.*\b(?:for|in) minnesota\b(?! point)",
    re.IGNORECASE,
)
_NARROWER_FIRST = re.compile(
    r"\b(?:(?:over)?winter\w*|summer|spring|fall|autumn|adult|immature|century|recovery|banded"
    r"|specimen|gray-headed"
    r"|county|northern|southern|duluth|january|february|march|april|may|june|july|august"
    r"|september|october|november|december)\b",
    re.IGNORECASE,
)
_UNUSUAL = re.compile(
    r"\bunusual|\brare\b|\blate\b|\bearly\b|\bwinter(?:ing)?\b|\brecords?\b|\bsighting",
    re.IGNORECASE,
)


class AskKind(StrEnum):
    FIRST_STATE_RECORD = "first-state-record"
    NESTING = "nesting"
    UNUSUAL = "unusual"


TEMPLATES = {
    AskKind.FIRST_STATE_RECORD: "When and where was the first {species} found in Minnesota?",
    AskKind.NESTING: "What did {journal} report in {year} about {species} nesting in Minnesota?",
    AskKind.UNUSUAL: "What unusual observation of {species} did {journal} report in {year}?",
}

JUDGE_PROMPT = """\
You check one statement against passages from The Flicker and The Loon, the journal of the \
Minnesota Ornithologists' Union. The passages are OCR text of scanned pages, so they can \
hold misread letters.

The statement is supported only when the passages state its fact: the species, dates, \
places, and counts it gives must match. It is not supported when the passages only hint \
at it, when it needs knowledge from elsewhere, or when it adds a detail they don't give.

Reply with JSON only."""

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"supported": {"type": "boolean"}},
    "required": ["supported"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class AskQuestion:
    """
    @param pages: the article's printed pages; an answer citing one of them is correct.
    @param headline: the article index headline the question was built from.
    """

    kind: AskKind
    question: str
    year: int
    pages: tuple[int, ...]
    headline: str

    @property
    def volume(self) -> int:
        return volume_number(self.year)


@dataclass(frozen=True)
class QuestionSet:
    seed: int
    per_kind: int
    tune_years: frozenset[int]
    questions: tuple[AskQuestion, ...]


@dataclass(frozen=True)
class JudgedClaim:
    """@param is_supported: None when the judge gave no valid reply."""

    claim: Claim
    is_supported: bool | None


@dataclass(frozen=True)
class Outcome:
    """
    @param passages: what search returned for the question.
    @param answer: None when the model gave no valid reply.
    @param spent: tokens this run paid for, judging included.
    @param fresh: tokens the question costs with no cache.
    """

    question: AskQuestion
    passages: tuple[Passage, ...]
    answer: Answer | None
    claims: tuple[JudgedClaim, ...]
    spent: Usage
    fresh: Usage

    @property
    def is_retrieved(self) -> bool:
        """Search returned a passage from the article, so a correct answer was possible."""
        return self._in_article(self.passages)

    @property
    def is_correct(self) -> bool:
        return self.answer is not None and self._in_article(self.answer.cited())

    def _in_article(self, passages: Iterable[Passage]) -> bool:
        q = self.question
        return any(p.volume == q.volume and p.printed_page in q.pages for p in passages)


@dataclass(frozen=True)
class Score:
    questions: int
    retrieved: int
    correct: int
    not_found: int
    failed: int
    claims: int
    unsupported: int
    unjudged: int

    @property
    def retrieved_share(self) -> float:
        return self.retrieved / self.questions

    @property
    def correct_share(self) -> float:
        return self.correct / self.questions

    @property
    def unsupported_share(self) -> float | None:
        judged = self.claims - self.unjudged
        return self.unsupported / judged if judged else None


class AskQuestionFileError(ValueError):
    """ask_scores: the question set file is not one this module wrote."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"ask_scores: {path} is not an ask question set file")
        self.path = path


def headline_kind(headline: str) -> AskKind | None:
    """A nesting record first, then a first state record, then any other unusual
    observation; None for a headline that states no such fact."""
    if _NESTING.search(headline):
        return AskKind.NESTING
    if _FIRST_STATE.search(headline) and not _NARROWER_FIRST.search(headline):
        return AskKind.FIRST_STATE_RECORD
    if _UNUSUAL.search(headline):
        return AskKind.UNUSUAL
    return None


def build_questions(
    reference_dir: Path, chunk_dir: Path, tune_years: Set[int], per_kind: int, seed: int
) -> tuple[AskQuestion, ...]:
    """
    Up to `per_kind` questions per kind, chosen at random with `seed`, from held-out
    articles the index gives one species and whose pages some chunk cites. Articles that
    make the same question become one: within a year, one question over all their pages;
    across years, the earliest, such as the first of two first state records.

    @raises JsonlFieldError: a reference row or chunk lacks a field or holds the wrong type.
    """
    pages = extracted_pages(chunk_dir)
    by_text: dict[str, AskQuestion] = {}
    for article in article_questions(reference_dir / ARTICLE_INDEX):
        if article.year in tune_years or len(article.sources) != 1:
            continue
        if not is_extracted(article, pages):
            continue
        species, kind = article.sources[0].get("species"), headline_kind(article.query)
        if kind is None or not isinstance(species, str) or not species.strip():
            continue
        text = TEMPLATES[kind].format(
            species=species.strip(), journal=journal_name(article.year), year=article.year
        )
        question = AskQuestion(kind, text, article.year, article.pages, article.query)
        by_text[text] = _merge(by_text.get(text), question)
    by_kind: defaultdict[AskKind, list[AskQuestion]] = defaultdict(list)
    for question in by_text.values():
        by_kind[question.kind].append(question)
    rng = random.Random(seed)
    return tuple(
        question
        for kind in AskKind
        for question in rng.sample(by_kind[kind], min(per_kind, len(by_kind[kind])))
    )


def _merge(kept: AskQuestion | None, new: AskQuestion) -> AskQuestion:
    if kept is None or new.year < kept.year:
        return new
    if new.year > kept.year:
        return kept
    first = min(kept, new, key=lambda q: q.pages)
    return replace(first, pages=tuple(sorted({*kept.pages, *new.pages})))


def write_set(path: Path, questions: QuestionSet) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "seed": questions.seed,
        "per_kind": questions.per_kind,
        "tune_years": sorted(questions.tune_years),
        "questions": [
            {
                "kind": q.kind.value,
                "question": q.question,
                "year": q.year,
                "pages": list(q.pages),
                "headline": q.headline,
            }
            for q in questions.questions
        ],
    }
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")


def read_set(path: Path) -> QuestionSet:
    """@raises AskQuestionFileError: the file does not hold a question set."""
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        return QuestionSet(
            seed=int(body["seed"]),
            per_kind=int(body["per_kind"]),
            tune_years=frozenset(int(year) for year in body["tune_years"]),
            questions=tuple(
                AskQuestion(
                    kind=AskKind(q["kind"]),
                    question=str(q["question"]),
                    year=int(q["year"]),
                    pages=tuple(int(page) for page in q["pages"]),
                    headline=str(q["headline"]),
                )
                for q in body["questions"]
            ),
        )
    except (KeyError, TypeError, ValueError) as err:
        raise AskQuestionFileError(path) from err


def load_or_build(
    path: Path,
    reference_dir: Path,
    chunk_dir: Path,
    tune_years: Set[int],
    per_kind: int,
    seed: int,
    *,
    is_regenerate: bool,
) -> tuple[QuestionSet, bool]:
    """
    The set at `path` when it was built with the same seed, sample size, and tuning
    years, otherwise a new set written to `path`.

    @returns the set, and whether it was built.
    @raises AskQuestionFileError: the file at `path` does not hold a question set.
    """
    wanted = (seed, per_kind, frozenset(tune_years))
    if path.exists() and not is_regenerate:
        stored = read_set(path)
        if (stored.seed, stored.per_kind, stored.tune_years) == wanted:
            return stored, False
    questions = build_questions(reference_dir, chunk_dir, tune_years, per_kind, seed)
    built = QuestionSet(seed, per_kind, frozenset(tune_years), questions)
    write_set(path, built)
    return built, True


def judge_request(claim: Claim, passages: Sequence[Passage]) -> ModelRequest:
    text = f"Statement: {claim.statement}\n\nPassages:\n\n{render_passages(passages)}"
    return ModelRequest(system=JUDGE_PROMPT, turns=(Turn("user", text),), schema=JUDGE_SCHEMA)


def parse_verdict(text: str | None) -> bool:
    """@raises InvalidReplyError: no text, not JSON, or not only a true or false `supported`."""
    if text is None:
        raise InvalidReplyError("no reply text")
    try:
        reply = json.loads(text)
    except json.JSONDecodeError as err:
        raise InvalidReplyError("not JSON") from err
    if not isinstance(reply, dict) or set(reply) != {"supported"}:
        raise InvalidReplyError('expected an object with only "supported"')
    if not isinstance(reply["supported"], bool):
        raise InvalidReplyError('"supported" is not true or false')
    return reply["supported"]


def _paid(reply: Reply[Any]) -> Usage:
    return NO_USAGE if reply.is_cached else reply.usage


def score_question(model: CheckedModel, retrieve: Retriever, question: AskQuestion) -> Outcome:
    """Answer the question, then judge each claim against the passages it cites."""
    passages = tuple(retrieve(question.question))
    try:
        result = answer(model, lambda _: passages, question.question)
    except NoValidReplyError as err:
        logger.warning("%s", err)
        return Outcome(question, passages, None, (), err.usage, err.usage)
    spent = NO_USAGE if result.is_cached else result.usage
    fresh = result.usage
    judged: list[JudgedClaim] = []
    for claim in result.claims:
        cited = [p for p in result.passages if p.id in claim.passage_ids]
        try:
            verdict = model.ask(judge_request(claim, cited), parse_verdict, repr(claim.statement))
        except NoValidReplyError as err:
            logger.warning("%s", err)
            judged.append(JudgedClaim(claim, None))
            spent, fresh = spent + err.usage, fresh + err.usage
            continue
        judged.append(JudgedClaim(claim, verdict.value))
        spent, fresh = spent + _paid(verdict), fresh + verdict.usage
    return Outcome(question, passages, result, tuple(judged), spent, fresh)


def run_questions(
    model: CheckedModel, retrieve: Retriever, questions: Sequence[AskQuestion]
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for n, question in enumerate(questions, start=1):
        outcomes.append(score_question(model, retrieve, question))
        if n % PROGRESS_EVERY == 0:
            logger.info("Answered %d of %d questions.", n, len(questions))
    return outcomes


def score(outcomes: Iterable[Outcome]) -> Score:
    outcomes = list(outcomes)
    claims = [judged for o in outcomes for judged in o.claims]
    return Score(
        questions=len(outcomes),
        retrieved=sum(o.is_retrieved for o in outcomes),
        correct=sum(o.is_correct for o in outcomes),
        not_found=sum(o.answer is not None and not o.answer.is_answered for o in outcomes),
        failed=sum(o.answer is None for o in outcomes),
        claims=len(claims),
        unsupported=sum(judged.is_supported is False for judged in claims),
        unjudged=sum(judged.is_supported is None for judged in claims),
    )


def scopes() -> list[tuple[str, Callable[[Outcome], bool]]]:
    def of_kind(kind: AskKind) -> Callable[[Outcome], bool]:
        return lambda o: o.question.kind is kind

    return [("all", lambda o: True), *((kind.value, of_kind(kind)) for kind in AskKind)]


def report(outcomes: Sequence[Outcome]) -> list[str]:
    header = (
        f"{'scope':<20} {'questions':>9} {'retrieved':>9} {'correct':>8} {'not found':>9} "
        f"{'failed':>6} {'claims':>6} {'unsupported':>11}"
    )
    lines = [header]
    for name, keep in scopes():
        kept = [o for o in outcomes if keep(o)]
        if not kept:
            continue
        s = score(kept)
        unsupported = "-" if s.unsupported_share is None else f"{s.unsupported_share:.3f}"
        lines.append(
            f"{name:<20} {s.questions:>9} {s.retrieved_share:>9.3f} {s.correct_share:>8.3f} "
            f"{s.not_found:>9} {s.failed:>6} {s.claims:>6} {unsupported:>11}"
        )
    return lines


def result_row(o: Outcome) -> Row:
    q = o.question
    row: Row = {
        "kind": q.kind.value,
        "question": q.question,
        "year": q.year,
        "pages": list(q.pages),
        "headline": q.headline,
        "retrieved": o.is_retrieved,
        "correct": o.is_correct,
    }
    if o.answer is None:
        return {**row, "status": "failed", "claims": []}
    by_id = {p.id: p for p in o.answer.passages}
    return {
        **row,
        "status": "answered" if o.answer.is_answered else "not_found",
        "claims": [
            {
                "statement": judged.claim.statement,
                "citations": [by_id[i].citation for i in judged.claim.passage_ids],
                "supported": judged.is_supported,
            }
            for judged in o.claims
        ],
    }


def write_results(path: Path, outcomes: Iterable[Outcome]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(result_row(o)) + "\n" for o in outcomes)
    path.write_text(text, encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> None:
    from opensearchpy import OpenSearch

    parser = argparse.ArgumentParser(
        prog="loon-ask-score",
        description="Score loon-ask on questions built from held-out article headlines.",
    )
    parser.add_argument("chunk_dir", type=Path, nargs="?", default=DEFAULT_CHUNK_DIR)
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS, help="for tuning years")
    parser.add_argument("--eval-dir", type=Path, default=DEFAULT_EVAL_DIR)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--per-kind", type=int, default=DEFAULT_PER_KIND, help="questions per kind")
    parser.add_argument("--regenerate", action="store_true", help="build the question set again")
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE, help="passages per question")
    add_model_arguments(parser)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--url", default=DEFAULT_URL, help="OpenSearch URL")
    parser.add_argument("--index", default=DEFAULT_ALIAS, help="index alias")
    args = parser.parse_args(argv)
    if args.per_kind < 1:
        parser.error("--per-kind must be at least 1")
    if not 1 <= args.size <= MAX_SIZE:
        parser.error(str(SearchSizeError(args.size)))
    settings = settings_from_args(parser, args)
    quiet_logging()
    tune_years = load_settings(args.settings).tune_years
    questions, is_built = load_or_build(
        args.eval_dir / QUESTIONS_FILE,
        args.reference,
        args.chunk_dir,
        tune_years,
        args.per_kind,
        args.seed,
        is_regenerate=args.regenerate,
    )
    origin = "built" if is_built else "reused"
    logger.info("Question set (%s): %d questions.", origin, len(questions.questions))
    client = OpenSearch(hosts=[args.url], timeout=60)
    embedder = SentenceTransformerEmbedder(indexed_model(client, args.index))
    model = CheckedModel(build_client(settings), args.cache)

    def retrieve(question: str) -> list[Passage]:
        return search_passages(
            client, embedder, question, JOURNAL_ONLY, alias=args.index, size=args.size
        )

    outcomes = run_questions(model, retrieve, questions.questions)
    for line in report(outcomes):
        logger.info("%s", line)
    spent = sum((o.spent for o in outcomes), NO_USAGE)
    fresh = sum((o.fresh for o in outcomes), NO_USAGE)
    logger.info("This run: %s", usage_line(settings.model, spent, is_cached=False))
    logger.info("Uncached: %s", usage_line(settings.model, fresh, is_cached=False))
    results = args.eval_dir / RESULTS_FILE
    write_results(results, outcomes)
    logger.info("Wrote each answer and its judged claims to %s.", results)


if __name__ == "__main__":
    main()
