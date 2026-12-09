"""Split page text into cited chunks sized for an embedding model."""

import re
from collections import Counter
from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass
from enum import StrEnum

from loon_graphrag.issue import Issue, IssueSource, PageIssue, Publication
from loon_graphrag.pages import (
    PageSource,
    is_running_title,
    page_number_in_header,
    resolve_printed_pages,
)

# About 350 tokens of English: inside the 512-token window most embedding models take.
MAX_CHUNK_CHARS = 1500
_MAX_RUNNING_TITLE_CHARS = 40
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


class BlockKind(StrEnum):
    HEADING = "heading"
    TEXT = "text"
    TABLE = "table"


class ChunkKind(StrEnum):
    TEXT = "text"
    TABLE = "table"


@dataclass(frozen=True)
class PageItem:
    """One layout item on a PDF page, in reading order, before header removal."""

    kind: BlockKind
    text: str
    is_furniture: bool = False


@dataclass(frozen=True)
class Block:
    kind: BlockKind
    text: str


@dataclass(frozen=True)
class Page:
    pdf_page: int
    header_page: int | None
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class Chunk:
    """
    `journal` is the title the chunk is cited by. A newsletter chunk has no volume, and
    its `issue` is its month.
    """

    id: str
    publication: Publication
    journal: str
    year: int
    volume: int | None
    issue: int | None
    issue_source: IssueSource
    pdf_page: int
    printed_page: int | None
    page_source: PageSource
    heading: str | None
    kind: ChunkKind
    text: str


def is_running_line(text: str) -> bool:
    """A running header or footer: a page number, or a short journal title or date line."""
    if page_number_in_header(text) is not None:
        return True
    return len(text) <= _MAX_RUNNING_TITLE_CHARS and is_running_title(text)


def read_pages(pages: Sequence[tuple[int, Sequence[PageItem]]]) -> list[Page]:
    """
    Drop running headers and footers from an issue's pages and read their printed numbers.

    Only items the layout model marked as furniture are candidates, so body text that
    names the journal stays. Furniture is a running line when it is a page number,
    journal title, or date, or when the same furniture text recurs on another page,
    as an article's running title does. Other furniture, such as an author's sign-off
    placed at the page foot, stays as text.

    @param pages: each PDF page's 1-based index and its layout items in reading order.
    @returns per page, its body blocks and the first page number its headers give.
    """
    furniture_pages = Counter(
        text
        for _, items in pages
        for text in {_normalized(item.text) for item in items if item.is_furniture}
    )
    repeated = {text for text, count in furniture_pages.items() if count > 1}
    return [_read_page(pdf_page, items, repeated) for pdf_page, items in pages]


def _read_page(pdf_page: int, items: Sequence[PageItem], repeated: Set[str]) -> Page:
    header_numbers = [
        n
        for item in items
        if item.is_furniture and (n := page_number_in_header(item.text)) is not None
    ]
    blocks = tuple(
        Block(BlockKind.TEXT if item.is_furniture else item.kind, item.text)
        for item in items
        if item.text.strip() and not (item.is_furniture and _is_running(item.text, repeated))
    )
    return Page(pdf_page, header_numbers[0] if header_numbers else None, blocks)


def _is_running(text: str, repeated: Set[str]) -> bool:
    return is_running_line(text) or _normalized(text) in repeated


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def chunk_pdf(
    pdf: Issue,
    pages: Sequence[Page],
    issues: Sequence[PageIssue],
) -> list[Chunk]:
    """
    Chunk a PDF's pages. A chunk never crosses a page, so it cites one printed page.
    A heading carries over to the next page until a new heading or a new issue starts.

    @param pdf: the PDF the pages come from.
    @param pages: every page of the PDF, in PDF page order.
    @param issues: per page, its issue.
    @returns the chunks in reading order.
    """
    printed = resolve_printed_pages([page.header_page for page in pages])
    chunks: list[Chunk] = []
    heading: str | None = None
    previous_part: int | None = None
    for page, (printed_page, source), issue in zip(pages, printed, issues, strict=True):
        if issue.part != previous_part:
            heading = None
        previous_part = issue.part
        sections, heading = _sections(page.blocks, heading)
        pieces = [piece for section in sections for piece in _section_pieces(*section)]
        chunks.extend(
            Chunk(
                id=f"{pdf.slug}-p{page.pdf_page}-{index}",
                publication=pdf.publication,
                journal=pdf.journal,
                year=pdf.year,
                volume=pdf.volume,
                issue=issue.number,
                issue_source=issue.source,
                pdf_page=page.pdf_page,
                printed_page=printed_page,
                page_source=source,
                heading=section_heading,
                kind=kind,
                text=text,
            )
            for index, (section_heading, kind, text) in enumerate(pieces)
        )
    return chunks


def _sections(
    blocks: Sequence[Block], heading: str | None
) -> tuple[list[tuple[str | None, list[Block]]], str | None]:
    """
    Group a page's blocks under their heading. Adjacent headings, such as a title and
    its byline, join into one.

    @returns the sections that hold body blocks, and the heading in force at page end.
    """
    sections: list[tuple[str | None, list[Block]]] = [(heading, [])]
    joins_previous = False
    for block in blocks:
        if block.kind is not BlockKind.HEADING:
            sections[-1][1].append(block)
            joins_previous = False
            continue
        title = " ".join(block.text.split())
        if joins_previous:
            sections[-1] = (f"{sections[-1][0]} {title}", sections[-1][1])
        else:
            sections.append((title, []))
        joins_previous = True
    return [s for s in sections if s[1]], sections[-1][0]


def _section_pieces(
    heading: str | None, blocks: Sequence[Block]
) -> Iterator[tuple[str | None, ChunkKind, str]]:
    paragraphs: list[str] = []
    for block in blocks:
        if block.kind is not BlockKind.TABLE:
            paragraphs.append(" ".join(block.text.split()))
            continue
        yield from ((heading, ChunkKind.TEXT, t) for t in _pack_paragraphs(paragraphs))
        paragraphs = []
        yield from ((heading, ChunkKind.TABLE, t) for t in split_table(block.text))
    yield from ((heading, ChunkKind.TEXT, t) for t in _pack_paragraphs(paragraphs))


def _pack_paragraphs(paragraphs: Sequence[str]) -> list[str]:
    pieces = [piece for p in paragraphs for piece in _split_long(p)]
    return pack(pieces, "\n\n")


def _split_long(text: str) -> list[str]:
    if len(text) <= MAX_CHUNK_CHARS:
        return [text]
    sentences = [s for sentence in _SENTENCE_END.split(text) for s in _split_words(sentence)]
    return pack(sentences, " ")


def _split_words(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    if len(text) <= limit:
        return [text]
    return pack(text.split(" "), " ", limit)


def pack(pieces: Sequence[str], separator: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """
    Join pieces in order into as few strings as fit under the limit.
    A single piece over the limit stays whole.
    """
    packed: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + len(separator) + len(piece) > limit:
            packed.append(current)
            current = ""
        current = f"{current}{separator}{piece}" if current else piece
    if current:
        packed.append(current)
    return packed


def table_markdown(rows: Sequence[Sequence[str]]) -> str:
    """A compact Markdown table, first row as header, without the column padding that
    would spend the chunk size on spaces."""
    if not rows:
        return ""
    lines = ["| " + " | ".join(_cell(text) for text in row) + " |" for row in rows]
    separator = "|" + "---|" * len(rows[0])
    return "\n".join([lines[0], separator, *lines[1:]])


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def split_table(markdown: str) -> list[str]:
    """
    Split a Markdown table into row groups under the size limit, each repeating the
    header row and separator so it reads as a table on its own. A row over the limit,
    as when the layout model reads a page of index text as one table, splits at words;
    a header that large is not repeated.
    """
    markdown = markdown.strip()
    if len(markdown) <= MAX_CHUNK_CHARS:
        return [markdown]
    lines = markdown.splitlines()
    header = "\n".join(lines[:2])
    if len(header) > MAX_CHUNK_CHARS // 4:
        return pack([piece for line in lines for piece in _split_words(line)], "\n")
    room = MAX_CHUNK_CHARS - len(header) - 1
    rows = [piece for row in lines[2:] for piece in _split_words(row, room)]
    return [f"{header}\n{group}" for group in pack(rows, "\n", room)]
