"""Label a printed page as a seasonal report or an article from `seasonal_report_pages`."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path

from loon_graphrag.jsonl import field, read_rows

SEASONAL_REPORT_PAGES = "seasonal_report_pages.jsonl"


class Section(StrEnum):
    SEASONAL_REPORT = "seasonal_report"
    ARTICLE = "article"
    UNKNOWN = "unknown"


type SeasonalPages = Mapping[int, Sequence[range]]
"""Per volume year, the printed page ranges its seasonal reports fill."""


def load_seasonal_pages(reference_dir: Path) -> SeasonalPages:
    """
    A report's `issue` field is the year of the volume that printed it. For most
    winter seasons that is the year after the season's own `year`.

    @raises JsonlFieldError: a row lacks an integer `issue`, `first`, or `last`.
    """
    path = reference_dir / SEASONAL_REPORT_PAGES
    by_volume_year: defaultdict[int, list[range]] = defaultdict(list)
    for line, row in read_rows(path):
        first = field(path, line, row, "first", int)
        last = field(path, line, row, "last", int)
        by_volume_year[field(path, line, row, "issue", int)].append(range(first, last + 1))
    return {year: tuple(pages) for year, pages in by_volume_year.items()}


def section_of(year: int, printed_page: int | None, seasonal: SeasonalPages) -> Section:
    if printed_page is None:
        return Section.UNKNOWN
    if any(printed_page in pages for pages in seasonal.get(year, ())):
        return Section.SEASONAL_REPORT
    return Section.ARTICLE
