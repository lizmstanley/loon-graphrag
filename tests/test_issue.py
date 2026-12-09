from pathlib import Path

import pytest

from loon_graphrag.issue import Issue, IssueFileNameError, Publication, issue_from_path


@pytest.mark.parametrize(
    ("name", "journal", "volume"),
    [
        pytest.param("1929-1.pdf", "The Flicker", 1, id="first-volume"),
        pytest.param("1963-4.pdf", "The Flicker", 35, id="last-flicker"),
        pytest.param("1964-1.pdf", "The Loon", 36, id="first-loon"),
        pytest.param("1984-4.pdf", "The Loon", 56, id="loon-vol-56"),
        pytest.param("2018.pdf", "The Loon", 90, id="year-loon-vol-90"),
        pytest.param("minnesota-birding-2022-11.pdf", "Minnesota Birding", None, id="newsletter"),
    ],
)
def test_issue_from_path_names_journal_and_volume(name, journal, volume):
    issue = issue_from_path(Path("/pdfs") / name)
    assert (issue.journal, issue.volume) == (journal, volume)


@pytest.mark.parametrize(
    ("name", "suffix", "issue", "slug"),
    [
        pytest.param("1957-3.pdf", ".pdf", Issue(year=1957, issue=3), "1957-3", id="issue"),
        pytest.param("1957.pdf", ".pdf", Issue(year=1957), "1957", id="year"),
        pytest.param("1957.PDF", ".pdf", Issue(year=1957), "1957", id="upper-case-suffix"),
        pytest.param("2018-4.jsonl", ".jsonl", Issue(year=2018, issue=4), "2018-4", id="chunks"),
        pytest.param("2018.jsonl", ".jsonl", Issue(year=2018), "2018", id="year-chunks"),
        pytest.param(
            "minnesota-birding-2022-03.jsonl",
            ".jsonl",
            Issue(2022, 3, Publication.NEWSLETTER),
            "minnesota-birding-2022-03",
            id="newsletter-chunks",
        ),
    ],
)
def test_issue_from_path_reads_year_and_issue(name, suffix, issue, slug):
    parsed = issue_from_path(Path(name), suffix)
    assert (parsed, parsed.slug) == (issue, slug)


@pytest.mark.parametrize(
    "name",
    [
        "loon.pdf",
        "1957-3.txt",
        "1957_3.pdf",
        "57-3.pdf",
        "1957-.pdf",
        "19570.pdf",
        "minnesota-birding-2022.pdf",
        "minnesota-birding-2022-3.pdf",
        "minnesota-birding-2022-00.pdf",
        "minnesota-birding-2022-13.pdf",
    ],
)
def test_issue_from_path_rejects_other_names(name):
    with pytest.raises(IssueFileNameError, match="issue: expected"):
        issue_from_path(Path(name))


def test_issue_from_path_names_the_expected_suffix():
    with pytest.raises(
        IssueFileNameError,
        match=r"expected <year>\.jsonl, <year>-<issue>\.jsonl, or "
        r"minnesota-birding-<year>-<month>\.jsonl, got notes\.jsonl",
    ):
        issue_from_path(Path("notes.jsonl"), ".jsonl")
