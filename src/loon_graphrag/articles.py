"""Group a chunk file's chunks into its articles and notes, each with the species its chunks
are tagged with."""

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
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
# A note opens with its title in capitals, then a dash, or the text runs straight on when
# extraction dropped the dash: "RUFF AT CARLOS AVERY - On", "IN LAKE COUNTYSince".
_NOTE_TITLE = re.compile(
    r"[*\s]*(?P<title>[A-Z0-9][^a-z\n]*[A-Z)])(?:\s*[-\u2013\u2014]+|(?=[A-Z][a-z]))"
)
_TITLE_WORD = re.compile(r"[A-Z]{2,}")
# An annotated species list in one article titles each entry the same way, with a bird's
# name of at most four words, so a shorter title opens a note only after one ends.
_LONG_TITLE_WORDS = 5
_SEPARATOR = re.compile(r"[*\s]+")
_ADDRESS_END = re.compile(
    r"(?:\b\d{5}(?:-\d{4})?|Minnesota|Minn|Wisconsin|Iowa|Michigan|Dakota|Ontario|Manitoba)\W*$"
)
_ADDRESS_LENGTH = 70
_ZIP_CODE = re.compile(r"\d{5}(?:-\d{4})?\W*")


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
    A run of chunks under one heading, with the article-part headings after it, or one
    note of such a run.

    @param heading: the note's title for a note, else the run's heading.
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
    @param articles: one per article or note.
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
        if all(chunk.printed_page is None for chunk in run):
            unpaged += 1
        elif is_printed_index(run[0].heading or ""):
            index_runs += 1
        else:
            articles.extend(_article(note, tagged) for note in _notes(run))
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
        or _is_label(chunk.heading)
        or " ".join(c.text for c in run).strip().casefold() == "by"
    )


def _is_article_part(heading: str | None) -> bool:
    return heading is not None and _ARTICLE_PART.fullmatch(heading) is not None


def _is_label(heading: str | None) -> bool:
    """A heading in capitals ending in a colon can head a report's part, so only a mixed
    case one counts."""
    return heading is not None and heading.endswith(":") and not heading.isupper()


@dataclass(frozen=True)
class _Note:
    """
    @param note_id: its first chunk's ID, plus the paragraph it opens at when not the first.
    @param title: None when the note has no title of its own or holds several notes.
    """

    note_id: str
    title: str | None
    chunks: tuple[ChunkText, ...]


def _notes(run: Sequence[ChunkText]) -> list[_Note]:
    """
    Splits chunks at note titles. Paragraphs of a split chunk keep its chunk ID and are
    joined back with the blank line that separated them. A title before any text with a
    printed page names the note it is in instead of splitting, so every note has text and
    a page. A note on a chunk with no printed page has nothing to cite, so it stays in the
    note before, which then goes back to the run's heading, since it holds several notes.
    """
    notes: list[_Note] = []
    note_id, title, pieces = run[0].chunk_id, None, []
    ended, has_paged_text = True, False
    for chunk in run:
        paragraphs: list[str] = []
        for index, paragraph in enumerate(chunk.text.split("\n\n")):
            is_paged = chunk.printed_page is not None
            opened = _opened_title(paragraph, ended)
            if opened is not None and not is_paged:
                title = None
            elif opened is not None and has_paged_text:
                if paragraphs:
                    pieces.append(replace(chunk, text="\n\n".join(paragraphs)))
                notes.append(_Note(note_id, title, tuple(pieces)))
                note_id = chunk.chunk_id if index == 0 else f"{chunk.chunk_id}#{index}"
                pieces, paragraphs = [], []
                title = opened
            elif opened is not None:
                title = opened
            paragraphs.append(paragraph)
            ended = _ends_note(paragraph)
            has_paged_text = has_paged_text or (
                is_paged and _SEPARATOR.fullmatch(paragraph) is None
            )
        pieces.append(replace(chunk, text="\n\n".join(paragraphs)))
    notes.append(_Note(note_id, title, tuple(pieces)))
    return notes


def _opened_title(paragraph: str, follows_note_end: bool) -> str | None:
    """
    @param follows_note_end: the run starts here, or the paragraph before ends a note.
    @returns the title of the note the paragraph opens, or None.
    """
    match = _NOTE_TITLE.match(paragraph)
    if match is None:
        return None
    title = match["title"].strip()
    words = _TITLE_WORD.findall(title)
    if len(words) < 2 or sum(len(word) for word in words) < 10:
        return None
    return title if follows_note_end or len(title.split()) >= _LONG_TITLE_WORDS else None


def _ends_note(paragraph: str) -> bool:
    """
    A separator of asterisks, or the author's address: "Name, street, City, MN 55804."
    An address's commas sit near the line's end, which tells it from a sentence that has
    commas early and ends in a state's name.
    """
    last_line = paragraph.strip().rsplit("\n", 1)[-1]
    tail = last_line[-_ADDRESS_LENGTH:]
    return (
        _SEPARATOR.fullmatch(paragraph) is not None
        or _ZIP_CODE.fullmatch(last_line) is not None
        or (tail.count(",") >= 2 and _ADDRESS_END.search(tail) is not None)
    )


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


def _article(note: _Note, tagged: Mapping[str, Sequence[str]]) -> Article:
    """A species tagged on a chunk split across notes is a candidate in each of them."""
    pages = [chunk.printed_page for chunk in note.chunks if chunk.printed_page is not None]
    counts: dict[str, int] = {}
    for chunk in note.chunks:
        for species in tagged.get(chunk.chunk_id, ()):
            counts[species] = counts.get(species, 0) + 1
    return Article(
        article_id=note.note_id,
        issue=note.chunks[0].issue,
        heading=note.title or note.chunks[0].heading,
        first_page=min(pages),
        last_page=max(pages),
        chunks=note.chunks,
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
