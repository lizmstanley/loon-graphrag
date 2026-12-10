"""Extract journal and newsletter PDFs into JSON Lines files of cited chunks with Docling."""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from loon_graphrag.chunks import (
    BlockKind,
    Chunk,
    Page,
    PageItem,
    chunk_pdf,
    read_pages,
    table_markdown,
)
from loon_graphrag.issue import Issue, IssueSource, PageIssue, issue_from_path
from loon_graphrag.pages import PageSource, resolve_printed_pages
from loon_graphrag.year_issues import find_issues

if TYPE_CHECKING:
    from docling.document_converter import DocumentConverter
    from docling_core.types.doc import DoclingDocument

logger = logging.getLogger(__name__)

DEFAULT_OUT_DIR = Path("data/chunks")


class ExtractDependencyError(RuntimeError):
    """extract: Docling is not installed."""

    def __init__(self) -> None:
        super().__init__("extract: Docling is missing; install with `uv sync --extra extract`")


@dataclass(frozen=True)
class Extracted:
    """One PDF's output, with how many pages got their printed page and issue each way."""

    out_path: Path
    chunks: list[Chunk]
    page_sources: Counter[PageSource]
    issue_sources: Counter[IssueSource]


@dataclass(frozen=True)
class ExtractFailed:
    """One PDF Docling could not convert, so it has no chunk file."""

    pdf_path: Path
    reason: str


def extract_folder(
    pdf_dir: Path, out_dir: Path, *, is_forced: bool = False
) -> Iterator[Extracted | ExtractFailed]:
    """
    Extract every `<year>.pdf`, `<year>-<issue>.pdf`, and
    `minnesota-birding-<year>-<month>.pdf` in a folder, writing a chunk file of the same
    name for each. A PDF whose chunk file exists is skipped, so a rerun after an
    interruption picks up where it stopped.

    @param pdf_dir: folder of journal or newsletter PDFs.
    @param out_dir: folder for the JSON Lines files; created if missing.
    @param is_forced: extract every PDF, even one whose chunk file exists.
    @returns per PDF as each one finishes: its output, or why Docling failed on it.
    @raises NotADirectoryError: pdf_dir is not a folder.
    @raises IssueFileNameError: a PDF is named neither way.
    @raises ExtractDependencyError: Docling is not installed.
    """
    if not pdf_dir.is_dir():
        raise NotADirectoryError(f"extract: not a folder: {pdf_dir}")
    paths = sorted(pdf_dir.glob("*.pdf"))
    pdfs = [(path, issue_from_path(path)) for path in paths]
    out_dir.mkdir(parents=True, exist_ok=True)
    pending = pending_pdfs(pdfs, out_dir, is_forced=is_forced)
    logger.info(
        "Skipping %d of %d PDFs whose chunk file exists; --force extracts them again.",
        len(pdfs) - len(pending),
        len(pdfs),
    )
    if not pending:
        return
    converter = _converter()
    from docling.datamodel.base_models import ConversionStatus

    converted = {ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS}
    for path, pdf in pending:
        result = converter.convert(path, raises_on_error=False)
        if result.status not in converted:
            reason = "; ".join(error.error_message for error in result.errors)
            yield ExtractFailed(path, reason or result.status.value)
            continue
        page_items = list(_page_items(result.document))
        pages = read_pages(page_items)
        issues = _page_issues(pdf, [items for _, items in page_items])
        chunks = chunk_pdf(pdf, pages, issues)
        out_path = chunk_path(out_dir, pdf)
        _write_jsonl(out_path, chunks)
        yield Extracted(
            out_path, chunks, _page_sources(pages), Counter(issue.source for issue in issues)
        )


def chunk_path(out_dir: Path, pdf: Issue) -> Path:
    return out_dir / f"{pdf.slug}.jsonl"


def pending_pdfs(
    pdfs: Sequence[tuple[Path, Issue]], out_dir: Path, *, is_forced: bool
) -> list[tuple[Path, Issue]]:
    """The PDFs to extract: all when forced, else those with no chunk file yet."""
    return [(path, pdf) for path, pdf in pdfs if is_forced or not chunk_path(out_dir, pdf).exists()]


def _page_issues(pdf: Issue, pages: Sequence[Sequence[PageItem]]) -> list[PageIssue]:
    """Per page, its issue: from the file name for an issue PDF, else from the pages."""
    if pdf.issue is None:
        return find_issues(pages, pdf.volume)
    return [PageIssue(pdf.issue, IssueSource.FILE_NAME, 0)] * len(pages)


def _page_sources(pages: Sequence[Page]) -> Counter[PageSource]:
    return Counter(source for _, source in resolve_printed_pages([p.header_page for p in pages]))


def _converter() -> DocumentConverter:
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as err:
        raise ExtractDependencyError() from err
    options = PdfPipelineOptions(do_ocr=False, do_table_structure=True)
    return DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )


def _page_items(document: DoclingDocument) -> Iterator[tuple[int, list[PageItem]]]:
    """Every PDF page with its layout items in reading order, empty pages included."""
    from docling_core.types.doc import ContentLayer, DocItemLabel, TableItem

    headings = {DocItemLabel.TITLE, DocItemLabel.SECTION_HEADER}
    by_page: defaultdict[int, list[PageItem]] = defaultdict(list)
    layers = {ContentLayer.BODY, ContentLayer.FURNITURE}
    for item, _ in document.iterate_items(included_content_layers=layers):
        if not getattr(item, "prov", None):
            continue
        is_furniture = item.content_layer is ContentLayer.FURNITURE
        if isinstance(item, TableItem):
            grid = [[_join_hyphenated(cell.text) for cell in row] for row in item.data.grid]
            table = PageItem(BlockKind.TABLE, table_markdown(grid), is_furniture)
            by_page[item.prov[0].page_no].append(table)
            continue
        if not hasattr(item, "text"):
            continue
        kind = BlockKind.HEADING if item.label in headings else BlockKind.TEXT
        spans = [(p.page_no, p.charspan[0], p.charspan[1]) for p in item.prov]
        for page_no, text in text_by_page(item.text, spans):
            by_page[page_no].append(PageItem(kind, _join_hyphenated(text), is_furniture))
    for page_no in sorted(document.pages):
        yield page_no, by_page[page_no]


def text_by_page(text: str, spans: Sequence[tuple[int, int, int]]) -> list[tuple[int, str]]:
    """
    Split an item's text by page. The layout model joins a paragraph that runs onto the
    next page into one item, with a character span per page region.

    A region's start is one past the text before the join. When the join removed or
    kept a line-end hyphen instead of adding a space, the start overshoots by up to two
    characters, so each page break moves to the end of the word it falls in.

    @param text: the item's text.
    @param spans: (page, start, end) per region, in reading order.
    @returns per page the item touches, in order, the text on that page.
    """
    firsts = [
        (page, start)
        for i, (page, start, _) in enumerate(spans)
        if i == 0 or spans[i - 1][0] != page
    ]
    if len(firsts) == 1:
        return [(firsts[0][0], text)]
    cuts = [0, *(_word_end(text, start - 2) for _, start in firsts[1:]), len(text)]
    return [
        (page, text[begin:end].strip())
        for (page, _), begin, end in zip(firsts, cuts, cuts[1:], strict=False)
    ]


def _word_end(text: str, index: int) -> int:
    space = text.find(" ", max(index, 0))
    return len(text) if space == -1 else space


def _join_hyphenated(text: str) -> str:
    """The text layer marks a word broken across lines with a soft hyphen and a space."""
    return "".join(part.lstrip() if i else part for i, part in enumerate(text.split("\xad")))


def _write_jsonl(path: Path, chunks: Sequence[Chunk]) -> None:
    partial = path.with_suffix(".jsonl.partial")
    with partial.open("w", encoding="utf-8") as file:
        file.writelines(json.dumps(asdict(chunk), ensure_ascii=False) + "\n" for chunk in chunks)
    partial.replace(path)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-extract",
        description="Extract journal or newsletter PDFs into cited text chunks.",
    )
    parser.add_argument(
        "pdf_dir",
        type=Path,
        help="folder of <year>.pdf, <year>-<issue>.pdf, or minnesota-birding-<year>-<month>.pdf",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="output folder")
    parser.add_argument(
        "--force", action="store_true", help="extract PDFs whose chunk file exists too"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    failed = 0
    for result in extract_folder(args.pdf_dir, args.out, is_forced=args.force):
        if isinstance(result, ExtractFailed):
            failed += 1
            logger.error("%s: failed: %s", result.pdf_path, result.reason)
            continue
        pages = result.page_sources
        issues = result.issue_sources
        logger.info(
            "%s: %d chunks; printed page from header %d, inferred %d, none %d; "
            "issue from file name %d, front matter %d, boundary %d, none %d",
            result.out_path,
            len(result.chunks),
            pages[PageSource.HEADER],
            pages[PageSource.INFERRED],
            pages[PageSource.NONE],
            issues[IssueSource.FILE_NAME],
            issues[IssueSource.FRONT_MATTER],
            issues[IssueSource.BOUNDARY],
            issues[IssueSource.NONE],
        )
    if failed:
        raise SystemExit(f"extract: {failed} PDFs failed; see the log for each reason")


if __name__ == "__main__":
    main()
