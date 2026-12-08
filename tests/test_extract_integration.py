"""Runs the real Docling extractor on journal PDFs in $LOON_PDF_DIR; skipped when unset."""

import json
import os
import re
from pathlib import Path

import pytest

from loon_graphrag.extract import extract_folder
from loon_graphrag.pages import PageSource

PDF_DIR = os.environ.get("LOON_PDF_DIR")
# The running header shapes the sample issues print, as whole lines. A bare page number
# is left out: a one-number paragraph in body text is too likely to match.
HEADER_LINE = re.compile(
    r"\d{1,3}\s*-\s*the flick\S*,? \d{4}"
    r"|\d{1,3}\s+the (?:flick\S*|loon(?: vol\. \d+| volume \d+)?)"
    r"|(?:[a-z]+,? \d{4})\s+\d{1,3}",
    re.IGNORECASE,
)

pytestmark = pytest.mark.skipif(not PDF_DIR, reason="LOON_PDF_DIR is not set")


@pytest.fixture(scope="module")
def extracted(tmp_path_factory):
    out_dir = tmp_path_factory.mktemp("chunks")
    return {path.stem: (path, chunks) for path, chunks, _ in extract_folder(Path(PDF_DIR), out_dir)}


def test_every_pdf_yields_a_jsonl_file_matching_its_chunks(extracted):
    assert sorted(extracted) == sorted(p.stem for p in Path(PDF_DIR).glob("*.pdf"))
    for path, chunks in extracted.values():
        lines = path.read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["id"] for line in lines] == [c.id for c in chunks]
        assert len({c.id for c in chunks}) == len(chunks)


def test_header_page_numbers_rise_with_pdf_pages(extracted):
    for _, chunks in extracted.values():
        numbered = sorted(
            {(c.pdf_page, c.printed_page) for c in chunks if c.page_source is PageSource.HEADER}
        )
        printed = [n for _, n in numbered]
        assert printed == sorted(printed)


def test_chunk_text_holds_no_running_header_line(extracted):
    for _, chunks in extracted.values():
        header_lines = [
            (c.id, line)
            for c in chunks
            for line in c.text.splitlines()
            if HEADER_LINE.fullmatch(line.strip())
        ]
        assert header_lines == []


@pytest.mark.parametrize(
    ("slug", "pdf_page", "printed_page"),
    [pytest.param("1957-3", 5, 91, id="1957-3"), pytest.param("2018-4", 5, 141, id="2018-4")],
)
def test_spot_check_printed_page(extracted, slug, pdf_page, printed_page):
    if slug not in extracted:
        pytest.skip(f"{slug}.pdf is not in LOON_PDF_DIR")
    _, chunks = extracted[slug]
    assert {c.printed_page for c in chunks if c.pdf_page == pdf_page} == {printed_page}
