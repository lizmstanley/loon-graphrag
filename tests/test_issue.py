from pathlib import Path

import pytest

from loon_graphrag.issue import (
    Issue,
    IssueFileNameError,
    JournalPdf,
    PdfFileNameError,
    issue_from_path,
    pdf_from_path,
)


@pytest.mark.parametrize(
    ("name", "journal", "volume"),
    [
        pytest.param("1929-1.pdf", "The Flicker", 1, id="first-volume"),
        pytest.param("1963-4.pdf", "The Flicker", 35, id="last-flicker"),
        pytest.param("1964-1.pdf", "The Loon", 36, id="first-loon"),
        pytest.param("1984-4.pdf", "The Loon", 56, id="loon-vol-56"),
        pytest.param("2018.pdf", "The Loon", 90, id="year-loon-vol-90"),
    ],
)
def test_pdf_from_path(name, journal, volume):
    pdf = pdf_from_path(Path("/pdfs") / name)
    assert (pdf.journal, pdf.volume) == (journal, volume)


@pytest.mark.parametrize(
    ("name", "pdf", "slug"),
    [
        pytest.param("1957-3.pdf", JournalPdf(year=1957, issue=3), "1957-3", id="issue"),
        pytest.param("1957.pdf", JournalPdf(year=1957), "1957", id="year"),
        pytest.param("1957.PDF", JournalPdf(year=1957), "1957", id="upper-case-suffix"),
    ],
)
def test_pdf_from_path_reads_year_and_issue(name, pdf, slug):
    parsed = pdf_from_path(Path(name))
    assert (parsed, parsed.slug) == (pdf, slug)


@pytest.mark.parametrize("name", ["loon.pdf", "1957-3.txt", "1957_3.pdf", "57-3.pdf"])
def test_issue_from_path_rejects_other_names(name):
    with pytest.raises(IssueFileNameError, match="issue: expected"):
        issue_from_path(Path(name))


def test_issue_from_path_reads_a_chunk_file_name():
    assert issue_from_path(Path("2018-4.jsonl"), ".jsonl") == Issue(year=2018, issue=4)


def test_issue_from_path_names_the_expected_suffix():
    with pytest.raises(
        IssueFileNameError, match=r"expected <year>-<issue>\.jsonl, got notes\.jsonl"
    ):
        issue_from_path(Path("notes.jsonl"), ".jsonl")


@pytest.mark.parametrize(
    "name", ["loon.pdf", "1957-3.txt", "1957_3.pdf", "57-3.pdf", "1957-.pdf", "19570.pdf"]
)
def test_pdf_from_path_rejects_other_names(name):
    with pytest.raises(PdfFileNameError, match="issue: expected"):
        pdf_from_path(Path(name))
