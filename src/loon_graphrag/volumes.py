"""Which issue printed each page of a year's volume, from `issue_pages`."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from loon_graphrag import jsonl
from loon_graphrag.jsonl import JsonlFieldError, Row, read_rows

ISSUE_PAGES = "issue_pages.jsonl"
ISSUE_COLUMNS = ("spring", "summer", "fall", "winter")
NO_ISSUE = "noissue"


@dataclass(frozen=True)
class Volume:
    """One year's printed pages, each with the ID (`1957-3`) of the issue that holds it."""

    year: int
    issue_of: Mapping[int, str]

    def pages(self, first: int, last: int) -> list[int]:
        return [page for page in range(first, last + 1) if page in self.issue_of]

    def issue_number(self, page: int) -> int | None:
        issue_id = self.issue_of.get(page)
        return None if issue_id is None else int(issue_id.rpartition("-")[2])


def read_volumes(path: Path) -> tuple[dict[int, Volume], int]:
    """
    Each issue runs from its first page to the page before the next published issue;
    the last runs to the year's `last` page. An issue's number is its column's
    position, so a year without a summer issue has issues 1, 3, and 4. An issue that
    starts on the same page as the next one has no pages.

    @returns each year's volume, and how many issues have no pages.
    @raises JsonlFieldError: a row's year or a page column is not a number.
    """
    volumes: dict[int, Volume] = {}
    empty = 0
    for line, row in read_rows(path):
        year = _number(path, line, row, "year")
        starts = [
            (_number(path, line, row, column), number)
            for number, column in enumerate(ISSUE_COLUMNS, start=1)
            if row.get(column) != NO_ISSUE
        ]
        ends = [first - 1 for first, _ in starts[1:]] + [_number(path, line, row, "last")]
        spans = [
            (number, range(first, last + 1))
            for (first, number), last in zip(starts, ends, strict=True)
        ]
        empty += sum(not pages for _, pages in spans)
        issue_of = {page: f"{year}-{number}" for number, pages in spans for page in pages}
        volumes[year] = Volume(year, issue_of)
    return volumes, empty


def _number(path: Path, line: int, row: Row, name: str) -> int:
    text = jsonl.field(path, line, row, name, str)
    if not text.isdigit():
        raise JsonlFieldError(path, line, name)
    return int(text)
