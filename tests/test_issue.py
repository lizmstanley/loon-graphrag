from pathlib import Path

import pytest

from loon_graphrag.issue import Issue, IssueFileNameError, issue_from_path


@pytest.mark.parametrize(
    ("name", "journal", "volume"),
    [
        pytest.param("1929-1.pdf", "The Flicker", 1, id="first-volume"),
        pytest.param("1963-4.pdf", "The Flicker", 35, id="last-flicker"),
        pytest.param("1964-1.pdf", "The Loon", 36, id="first-loon"),
        pytest.param("1984-4.pdf", "The Loon", 56, id="loon-vol-56"),
        pytest.param("2018-4.pdf", "The Loon", 90, id="loon-vol-90"),
    ],
)
def test_issue_from_path(name, journal, volume):
    issue = issue_from_path(Path("/pdfs") / name)
    assert (issue.journal, issue.volume) == (journal, volume)


def test_issue_from_path_reads_year_and_issue():
    assert issue_from_path(Path("1957-3.pdf")) == Issue(year=1957, issue=3)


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
