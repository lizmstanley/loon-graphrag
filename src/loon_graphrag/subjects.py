"""Ask a language model which species each article and note is about, and what kind of
record it reports."""

import argparse
import hashlib
import json
import logging
from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from loon_graphrag.articles import (
    Article,
    ChunkText,
    group_articles,
    issue_files,
    read_chunks,
    read_tagged_species,
)
from loon_graphrag.issue import Issue
from loon_graphrag.jsonl import JsonlFieldError, Row, field, optional_field, read_rows
from loon_graphrag.model_client import (
    DEFAULT_MODEL,
    EFFORT,
    MAX_OUTPUT_TOKENS,
    NO_USAGE,
    AnthropicModelClient,
    ModelClient,
    ModelRequest,
    Turn,
    Usage,
    cost,
)
from loon_graphrag.sections import SEASONAL_REPORT_PAGES, SeasonalPages, load_seasonal_pages
from loon_graphrag.tagging import (
    DEFAULT_CHUNK_DIR,
    DEFAULT_REFERENCE_DIR,
    DEFAULT_SETTINGS,
    DEFAULT_TAG_DIR,
    load_settings,
)

logger = logging.getLogger(__name__)

DEFAULT_SUBJECT_DIR = Path("data/subjects")
DEFAULT_CACHE_DIR = Path("data/model_cache")
MAX_ATTEMPTS = 3


class RecordKind(StrEnum):
    FIRST_STATE_RECORD = "first_state_record"
    RARE_RECORD = "rare_record"
    NESTING = "nesting"
    UNUSUAL_DATE = "unusual_date"
    HIGH_COUNT = "high_count"
    BEHAVIOR = "behavior"
    STATUS_OR_STUDY = "status_or_study"
    OTHER = "other"


class Status(StrEnum):
    ANSWERED = "answered"
    NO_CANDIDATES = "no_candidates"
    FAILED = "failed"


SYSTEM_PROMPT = """\
You read one article or note from The Flicker or The Loon, the journal of the Minnesota \
Ornithologists' Union, and decide which bird species it is about.

A species is a subject when the heading names it or the article is mainly about it: \
the bird whose sighting, nest, count, behavior, status, or study the article is written \
to report. Most notes have one subject, the bird their heading names. An article whose \
heading names no species, such as a field trip account, has as subjects only the \
species most of its text is about. These are not subjects, even when the text reports \
them: species listed as also seen, the birds of a trip or a day's list, species \
mentioned in passing, one compared with the subject, prey or habitat context, and a \
name in a reference. An article about no species, such as club business, has none.

Choose subjects only from the candidate species. A name tagger found them in the text \
and gives each its current name, so the text may use an older name or show OCR errors.

For each subject give:
- page: the printed page, from the [p. N] markers, where the text about it starts. A \
species that is the subject of notes starting on different pages appears once for each page.
- record_kinds, every one that applies:
  - first_state_record: the first record for Minnesota.
  - rare_record: a rare or out-of-range bird that is not a first state record, such as a \
second state record or a first county record.
  - nesting: nests, eggs, young, or other breeding evidence.
  - unusual_date: an early, late, or out-of-season date.
  - high_count: an unusually large number of birds.
  - behavior: feeding, display, interaction, or other behavior.
  - status_or_study: a status account, survey, population trend, or research.
  - other: anything else the article reports about the species.
- counties: the Minnesota counties where the birds were, as the text names them or as a \
named place in the text clearly places them, written as "Hennepin" without "County". \
Empty when the text places them in no county.

Reply with JSON only."""

SUBJECT_FIELDS = frozenset({"species", "page", "record_kinds", "counties"})
CORRECTION = "That reply was invalid: {reason}. Reply again with JSON that follows the schema."


@dataclass(frozen=True)
class Subject:
    species: str
    page: int
    record_kinds: tuple[RecordKind, ...]
    counties: tuple[str, ...]


@dataclass(frozen=True)
class Answer:
    """
    @param usage: tokens for every attempt, the invalid ones included.
    @param is_cached: read from the cache, so this run spent nothing on it.
    """

    subjects: tuple[Subject, ...]
    usage: Usage
    is_cached: bool


@dataclass(frozen=True)
class Example:
    """A worked article and its answer, shown to the model before the real one."""

    article: Article
    answer: str


class InvalidReplyError(ValueError):
    """subjects: a model reply is not JSON that follows the article's schema."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"subjects: invalid reply: {reason}")
        self.reason = reason


class NoValidReplyError(RuntimeError):
    """subjects: every attempt at an article returned an invalid reply."""

    def __init__(self, article_id: str, attempts: int, reason: str, usage: Usage) -> None:
        super().__init__(f"subjects: {article_id}: {attempts} invalid replies, last: {reason}")
        self.article_id = article_id
        self.reason = reason
        self.usage = usage


class HeldOutExampleError(ValueError):
    """subjects: a prompt example comes from a held-out year, which would leak the answer
    into the reported score."""

    def __init__(self, path: Path, line: int, year: int) -> None:
        super().__init__(f"subjects: {path.name} line {line}: {year} is a held-out year")
        self.path = path
        self.line = line
        self.year = year


def article_pages(article: Article) -> list[int]:
    return list(range(article.first_page, article.last_page + 1))


def schema(article: Article) -> dict[str, Any]:
    subject = {
        "type": "object",
        "properties": {
            "species": {"type": "string", "enum": list(article.candidates)},
            "page": {"type": "integer", "enum": article_pages(article)},
            "record_kinds": {
                "type": "array",
                "items": {"type": "string", "enum": [kind.value for kind in RecordKind]},
            },
            "counties": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["species", "page", "record_kinds", "counties"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"subjects": {"type": "array", "items": subject}},
        "required": ["subjects"],
        "additionalProperties": False,
    }


def parse_reply(text: str | None, article: Article) -> tuple[Subject, ...]:
    """
    @raises InvalidReplyError: no text, not JSON, a missing or extra field, a species
        not among the article's candidates or named twice on one page, a page outside the
        article, or an unknown record kind.
    """
    if text is None:
        raise InvalidReplyError("no reply text")
    try:
        reply = json.loads(text)
    except json.JSONDecodeError as err:
        raise InvalidReplyError("not JSON") from err
    if not isinstance(reply, dict) or set(reply) != {"subjects"}:
        raise InvalidReplyError('expected an object with only "subjects"')
    if not isinstance(reply["subjects"], list):
        raise InvalidReplyError('"subjects" is not a list')
    candidates, pages = frozenset(article.candidates), frozenset(article_pages(article))
    subjects = tuple(_subject(item, candidates, pages) for item in reply["subjects"])
    if len({(subject.species, subject.page) for subject in subjects}) < len(subjects):
        raise InvalidReplyError("a species is named twice on one page")
    return subjects


def _subject(item: Any, candidates: Set[str], pages: Set[int]) -> Subject:
    if not isinstance(item, dict) or set(item) != SUBJECT_FIELDS:
        raise InvalidReplyError("a subject needs exactly species, page, record_kinds, and counties")
    species, page = item["species"], item["page"]
    kinds, counties = item["record_kinds"], item["counties"]
    if not isinstance(species, str) or species not in candidates:
        raise InvalidReplyError(f"{species!r} is not a candidate species")
    if not isinstance(page, int) or isinstance(page, bool) or page not in pages:
        raise InvalidReplyError(f"{page!r} is not a page of the article")
    if not isinstance(kinds, list) or not all(kind in RecordKind for kind in kinds):
        raise InvalidReplyError(f"unknown record kind in {kinds!r}")
    if not isinstance(counties, list) or not all(isinstance(c, str) for c in counties):
        raise InvalidReplyError("counties is not a list of strings")
    return Subject(
        species,
        page,
        tuple(RecordKind(kind) for kind in kinds),
        tuple(county.strip() for county in counties if county.strip()),
    )


def _issue_part(issue: Issue) -> str:
    return "" if issue.issue is None else f", issue {issue.issue}"


def render(article: Article) -> str:
    """The article's citation, heading, candidates, and text, with a marker at each
    printed page."""
    issue = article.issue
    pages = (
        f"{article.first_page}"
        if article.first_page == article.last_page
        else f"{article.first_page}-{article.last_page}"
    )
    lines = [
        f"Journal: {issue.journal}, volume {issue.volume}{_issue_part(issue)} ({issue.year})",
        f"Pages: {pages}",
        f"Heading: {article.heading or '(none)'}",
        f"Candidate species: {'; '.join(article.candidates)}",
        "",
        "Text:",
    ]
    page: int | None = None
    for chunk in article.chunks:
        if chunk.printed_page is not None and chunk.printed_page != page:
            page = chunk.printed_page
            lines.append(f"[p. {page}]")
        lines.append(chunk.text)
    return "\n".join(lines)


def request(article: Article, examples: Sequence[Example]) -> ModelRequest:
    shown = [
        turn
        for example in examples
        for turn in (Turn("user", render(example.article)), Turn("assistant", example.answer))
    ]
    return ModelRequest(
        system=SYSTEM_PROMPT,
        turns=(*shown, Turn("user", render(article))),
        schema=schema(article),
    )


class SubjectFinder:
    """
    Asks the model about one article at a time and caches each valid reply on disk under
    a hash of everything the request sends, so a rerun spends nothing.
    """

    def __init__(
        self, client: ModelClient, cache_dir: Path, examples: Sequence[Example] = ()
    ) -> None:
        self._client = client
        self._cache_dir = cache_dir
        self._examples = tuple(examples)

    def answer(self, article: Article) -> Answer:
        """
        An invalid reply is retried with the reason it failed, up to MAX_ATTEMPTS.

        @raises NoValidReplyError: no attempt returned a valid reply.
        """
        first = request(article, self._examples)
        path = self._cache_dir / f"{self._key(first)}.json"
        if path.is_file():
            cached = json.loads(path.read_text(encoding="utf-8"))
            usage = Usage(cached["input_tokens"], cached["output_tokens"])
            return Answer(parse_reply(cached["text"], article), usage, is_cached=True)
        current, usage, reason = first, NO_USAGE, ""
        for _ in range(MAX_ATTEMPTS):
            reply = self._client.complete(current)
            usage += reply.usage
            try:
                subjects = parse_reply(reply.text, article)
            except InvalidReplyError as err:
                reason = err.reason
                current = _retry(first, current, reply.text, reason)
                continue
            self._store(path, reply.text, usage)
            return Answer(subjects, usage, is_cached=False)
        raise NoValidReplyError(article.article_id, MAX_ATTEMPTS, reason, usage)

    def _key(self, first: ModelRequest) -> str:
        payload = {
            "model": self._client.model,
            "effort": EFFORT,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": first.system,
            "turns": [[turn.role, turn.text] for turn in first.turns],
            "schema": first.schema,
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


def load_examples(path: Path, tune_years: Set[int]) -> list[Example]:
    """
    Each line holds an article's `year`, `issue`, `heading`, `first_page`, `last_page`,
    `candidates`, and `text`, and the `answer` the model should give.

    @raises HeldOutExampleError: an example's year is not a tuning year.
    @raises InvalidReplyError: an answer does not follow its article's schema.
    @raises JsonlFieldError: a line lacks a field or holds the wrong type.
    """
    examples: list[Example] = []
    for line, row in read_rows(path):
        year = field(path, line, row, "year", int)
        if year not in tune_years:
            raise HeldOutExampleError(path, line, year)
        issue = Issue(year, field(path, line, row, "issue", int))
        first = field(path, line, row, "first_page", int)
        candidates = tuple(field(path, line, row, "candidates", list))
        if not all(isinstance(name, str) for name in candidates):
            raise JsonlFieldError(path, line, "candidates")
        heading = optional_field(path, line, row, "heading", str)
        text = field(path, line, row, "text", str)
        chunk = ChunkText(f"example-{line}", issue, first, heading, text)
        article = Article(
            article_id=chunk.chunk_id,
            issue=issue,
            heading=chunk.heading,
            first_page=first,
            last_page=field(path, line, row, "last_page", int),
            chunks=(chunk,),
            candidates=candidates,
        )
        answer = json.dumps(field(path, line, row, "answer", dict))
        parse_reply(answer, article)
        examples.append(Example(article, answer))
    return examples


def subject_row(article: Article, model: str, outcome: Answer | NoValidReplyError | None) -> Row:
    """
    @param outcome: the answer, the error after the last invalid reply, or None when the
        article has no candidate species and was not sent.
    """
    issue = article.issue
    row: Row = {
        "article_id": article.article_id,
        "year": issue.year,
        "volume": issue.volume,
        "issue": issue.issue,
        "first_page": article.first_page,
        "last_page": article.last_page,
        "heading": article.heading,
        "chunk_ids": [chunk.chunk_id for chunk in article.chunks],
        "candidates": list(article.candidates),
        "model": model,
    }
    if outcome is None:
        return {**row, "status": str(Status.NO_CANDIDATES), "subjects": []}
    if isinstance(outcome, NoValidReplyError):
        return {**row, "status": str(Status.FAILED), "error": outcome.reason, "subjects": []}
    return {
        **row,
        "status": str(Status.ANSWERED),
        "subjects": [
            {
                "species": s.species,
                "page": s.page,
                "record_kinds": [str(kind) for kind in s.record_kinds],
                "counties": list(s.counties),
            }
            for s in outcome.subjects
        ],
        "input_tokens": outcome.usage.input_tokens,
        "output_tokens": outcome.usage.output_tokens,
        "cached": outcome.is_cached,
    }


@dataclass(frozen=True)
class IssueRun:
    """
    @param spent: tokens this run paid for.
    @param fresh: tokens the issue costs with no cache.
    """

    issue: Issue
    path: Path
    articles: int
    sent: int
    failed: int
    spent: Usage
    fresh: Usage


def find_subjects(
    chunk_dir: Path,
    tag_dir: Path,
    out_dir: Path,
    seasonal: SeasonalPages,
    finder: SubjectFinder,
    model: str,
) -> Iterator[IssueRun]:
    """
    Write one subject file per chunk file, one line per article.

    @raises FileNotFoundError: no chunk files, or a chunk file with no tag file.
    """
    files = issue_files(chunk_dir, tag_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for issue, chunk_path, tag_path in files:
        grouping = group_articles(
            list(read_chunks(chunk_path)), read_tagged_species(tag_path), seasonal
        )
        rows: list[Row] = []
        spent = fresh = NO_USAGE
        failed = 0
        for article in grouping.articles:
            outcome = _ask(finder, article)
            if isinstance(outcome, Answer):
                fresh += outcome.usage
                spent += NO_USAGE if outcome.is_cached else outcome.usage
            elif isinstance(outcome, NoValidReplyError):
                failed += 1
                fresh += outcome.usage
                spent += outcome.usage
            rows.append(subject_row(article, model, outcome))
        out = out_dir / chunk_path.name
        out.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        sent = sum(1 for article in grouping.articles if article.candidates)
        yield IssueRun(issue, out, len(rows), sent, failed, spent, fresh)


def _ask(finder: SubjectFinder, article: Article) -> Answer | NoValidReplyError | None:
    if not article.candidates:
        return None
    try:
        return finder.answer(article)
    except NoValidReplyError as err:
        logger.warning("%s", err)
        return err


def dry_run(chunk_dir: Path, tag_dir: Path, seasonal: SeasonalPages) -> Iterator[str]:
    """Group the articles and describe them without calling the model."""
    for issue, chunk_path, tag_path in issue_files(chunk_dir, tag_dir):
        grouping = group_articles(
            list(read_chunks(chunk_path)), read_tagged_species(tag_path), seasonal
        )
        sent = [article for article in grouping.articles if article.candidates]
        chars = sum(len(render(article)) for article in sent)
        yield (
            f"{issue.slug}: {len(grouping.articles)} articles, {len(sent)} to send "
            f"(about {chars:,} characters); left out: {grouping.seasonal} seasonal report chunks, "
            f"{grouping.printed_index} printed index runs, {grouping.unpaged} runs with no page"
        )
        for article in grouping.articles:
            yield (
                f"  p. {article.first_page}-{article.last_page} {article.heading!r}: "
                f"{len(article.candidates)} candidates"
            )


def _seasonal_pages(reference_dir: Path) -> SeasonalPages:
    if (reference_dir / SEASONAL_REPORT_PAGES).is_file():
        return load_seasonal_pages(reference_dir)
    logger.warning(
        "No %s in %s: seasonal report pages are unknown and get sent as articles.",
        SEASONAL_REPORT_PAGES,
        reference_dir,
    )
    return {}


def _issue_line(run: IssueRun, model: str) -> str:
    spent, fresh = cost(model, run.spent), cost(model, run.fresh)
    dollars = (
        f"${spent:.4f} this run, ${fresh:.4f} uncached"
        if spent is not None and fresh is not None
        else "no known price"
    )
    return (
        f"{run.path}: {run.articles} articles, {run.sent} sent, {run.failed} failed; "
        f"{run.fresh.input_tokens:,} input and {run.fresh.output_tokens:,} output tokens "
        f"uncached; {dollars}"
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-subjects",
        description="Decide which species each article and note is about, with a language model.",
    )
    parser.add_argument(
        "chunk_dir", type=Path, nargs="?", default=DEFAULT_CHUNK_DIR, help="folder of chunk files"
    )
    parser.add_argument("--tags", type=Path, default=DEFAULT_TAG_DIR, help="folder of tag files")
    parser.add_argument("--out", type=Path, default=DEFAULT_SUBJECT_DIR)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--examples", type=Path, help="JSON Lines file of worked examples")
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS, help="for tuning years")
    parser.add_argument(
        "--reference", type=Path, default=DEFAULT_REFERENCE_DIR, help="for seasonal report pages"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="list the articles without calling the model"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    seasonal = _seasonal_pages(args.reference)
    if args.dry_run:
        for line in dry_run(args.chunk_dir, args.tags, seasonal):
            logger.info("%s", line)
        return
    tune_years = load_settings(args.settings).tune_years
    examples = load_examples(args.examples, tune_years) if args.examples else []
    finder = SubjectFinder(AnthropicModelClient(args.model), args.cache, examples)
    runs = list(find_subjects(args.chunk_dir, args.tags, args.out, seasonal, finder, args.model))
    for run in runs:
        logger.info("%s", _issue_line(run, args.model))
    if any(run.failed for run in runs):
        raise SystemExit("subjects: some articles got no valid reply; run again to retry them")


if __name__ == "__main__":
    main()
