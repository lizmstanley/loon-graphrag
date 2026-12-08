"""Group a chunk file's chunks into its articles and notes, each with the species its chunks
are tagged with."""

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from loon_graphrag.issue import Issue, issue_from_path
from loon_graphrag.jsonl import field, optional_field, read_rows
from loon_graphrag.sections import SeasonalPages, Section, section_of
from loon_graphrag.tag_scores import is_printed_index

# Headings inside one article. They start no article of their own.
_ARTICLE_PART = re.compile(
    r"\W*(?:abstract|summary|introduction|methods?|study areas?|results?|discussion"
    r"|conclusions?|acknowledge?ments?|literature cited|references|tables?|figures?)\W*",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ChunkText:
    chunk_id: str
    issue: Issue
    printed_page: int | None
    heading: str | None
    text: str


@dataclass(frozen=True)
class Article:
    """
    A run of chunks under one heading, with the article-part headings after it.

    @param candidates: species tagged on its chunks, most-tagged first.
    """

    article_id: str
    issue: Issue
    heading: str | None
    first_page: int
    last_page: int
    chunks: tuple[ChunkText, ...]
    candidates: tuple[str, ...]


@dataclass(frozen=True)
class Grouping:
    """
    @param unpaged: runs with no printed page on any chunk, so nothing to cite.
    @param seasonal: chunks on seasonal report pages.
    @param printed_index: runs in the printed volume index.
    """

    articles: tuple[Article, ...]
    unpaged: int
    seasonal: int
    printed_index: int


def read_chunks(path: Path) -> Iterator[ChunkText]:
    """
    @param path: a chunk file written by `loon-extract`.
    @raises JsonlFieldError: a chunk lacks a field or holds the wrong type.
    """
    for line, row in read_rows(path):
        yield ChunkText(
            chunk_id=field(path, line, row, "id", str),
            issue=Issue(
                field(path, line, row, "year", int),
                optional_field(path, line, row, "issue", int),
            ),
            printed_page=optional_field(path, line, row, "printed_page", int),
            heading=optional_field(path, line, row, "heading", str),
            text=field(path, line, row, "text", str),
        )


def read_tagged_species(path: Path) -> dict[str, tuple[str, ...]]:
    """
    @param path: a tag file written by `loon-tag`.
    @returns per chunk ID, its species tags.
    @raises JsonlFieldError: a line lacks a field or holds the wrong type.
    """
    return {
        field(path, line, row, "chunk_id", str): tuple(
            field(path, line, tag, "species", str) for tag in row.get("species", [])
        )
        for line, row in read_rows(path)
    }


def group_articles(
    chunks: Sequence[ChunkText],
    tagged: Mapping[str, Sequence[str]],
    seasonal: SeasonalPages,
) -> Grouping:
    """
    A new run starts where the heading changes. Extraction carries a heading over page
    breaks, so a run covers consecutive pages. A run under an article-part heading such
    as "Literature Cited" joins the run before it.

    Chunks on seasonal report pages are left out first, except an article's text that
    runs on to a report's first page under its own heading. A note printed after a
    report can sit under the report's last heading, and it still makes a run of its own.

    @param chunks: one chunk file's chunks in reading order.
    @param tagged: species tags by chunk ID; a chunk with none may be absent.
    @param seasonal: seasonal report pages; empty when unknown.
    """
    kept = _outside_reports(chunks, seasonal)
    runs = _runs(kept)
    unpaged = index_runs = 0
    articles: list[Article] = []
    for run in runs:
        pages = [chunk.printed_page for chunk in run if chunk.printed_page is not None]
        if not pages:
            unpaged += 1
        elif is_printed_index(run[0].heading or ""):
            index_runs += 1
        else:
            articles.append(_article(run, min(pages), max(pages), tagged))
    return Grouping(tuple(articles), unpaged, len(chunks) - len(kept), index_runs)


def _runs(chunks: Iterable[ChunkText]) -> list[list[ChunkText]]:
    runs: list[list[ChunkText]] = []
    for chunk in chunks:
        if runs and _continues(runs[-1], chunk):
            runs[-1].append(chunk)
        else:
            runs.append([chunk])
    return runs


def _continues(run: Sequence[ChunkText], chunk: ChunkText) -> bool:
    """
    A run never crosses into another issue of a year file. Extraction can read an
    author's name as a heading, so a title whose only text is "by" runs on under the name.
    """
    return chunk.issue == run[-1].issue and (
        chunk.heading == run[-1].heading
        or _is_article_part(chunk.heading)
        or " ".join(c.text for c in run).strip().casefold() == "by"
    )


def _is_article_part(heading: str | None) -> bool:
    return heading is not None and _ARTICLE_PART.fullmatch(heading) is not None


def _outside_reports(chunks: Iterable[ChunkText], seasonal: SeasonalPages) -> list[ChunkText]:
    kept: list[ChunkText] = []
    for chunk in chunks:
        if not _is_seasonal(chunk, seasonal) or _runs_onto_report(chunk, kept, seasonal):
            kept.append(chunk)
    return kept


def _is_seasonal(chunk: ChunkText, seasonal: SeasonalPages) -> bool:
    section = section_of(chunk.issue.year, chunk.printed_page, seasonal)
    return section is Section.SEASONAL_REPORT


def _runs_onto_report(chunk: ChunkText, kept: Sequence[ChunkText], seasonal: SeasonalPages) -> bool:
    """Whether the chunk carries on the article before it on a report's first page."""
    starts = {pages.start for pages in seasonal.get(chunk.issue.year, ())}
    return bool(kept) and kept[-1].heading == chunk.heading and chunk.printed_page in starts


def _article(
    run: Sequence[ChunkText], first: int, last: int, tagged: Mapping[str, Sequence[str]]
) -> Article:
    counts: dict[str, int] = {}
    for chunk in run:
        for species in tagged.get(chunk.chunk_id, ()):
            counts[species] = counts.get(species, 0) + 1
    return Article(
        article_id=run[0].chunk_id,
        issue=run[0].issue,
        heading=run[0].heading,
        first_page=first,
        last_page=last,
        chunks=tuple(run),
        candidates=tuple(sorted(counts, key=lambda name: (-counts[name], name))),
    )


def issue_files(chunk_dir: Path, tag_dir: Path) -> list[tuple[Issue, Path, Path]]:
    """
    Checks every file before returning, so a run stops before it spends anything.

    @returns per chunk file, its issue, the chunk file, and the tag file of the same name.
    @raises FileNotFoundError: the chunk folder holds no chunk files, or a chunk file has
        no tag file.
    @raises IssueFileNameError: a chunk file is not named `<year>.jsonl` or
        `<year>-<issue>.jsonl`.
    """
    paths = sorted(chunk_dir.glob("*.jsonl"))
    if not paths:
        raise FileNotFoundError(f"articles: no chunk files in {chunk_dir}")
    files = [(issue_from_path(path, ".jsonl"), path, tag_dir / path.name) for path in paths]
    for _, _, tags in files:
        if not tags.is_file():
            raise FileNotFoundError(f"articles: no tag file {tags}; run loon-tag first")
    return files
