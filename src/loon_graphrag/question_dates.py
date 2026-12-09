"""Read the years and seasons a search question names, so search can filter on them."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from loon_graphrag.issue import FIRST_VOLUME_YEAR
from loon_graphrag.sections import Section

SEASONS = ("spring", "summer", "fall", "winter")

_YEAR = r"\d{4}"
_THROUGH = r"\s*(?:-|–|\bto\b)\s*"
_LAST_YEAR = r"\d{4}|\d{2}"
_DATES = re.compile(
    rf"\b(?P<season>{'|'.join(SEASONS)})(?:\s+of)?\s+(?P<season_year>{_YEAR})"
    rf"(?:{_THROUGH}(?P<season_last>{_LAST_YEAR}))?\b"
    rf"|\b(?P<first>{_YEAR}){_THROUGH}(?P<last>{_LAST_YEAR})\b"
    rf"|\b(?P<decade>\d{{3}}0)'?s\b"
    rf"|\b(?P<year>{_YEAR})\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class QuestionDates:
    """
    @param text: the question with its year words removed; season words stay, since
        they tell apart the reports one volume prints.
    @param years: the volume years the dates call for, or None when it names none.
    @param section: `SEASONAL_REPORT` when every date is a season with a year.
    @param ranked_year: the one bare year the question names, whose volume ranks
        above the next year's.
    """

    text: str
    years: range | None = None
    section: Section | None = None
    ranked_year: int | None = None


@dataclass(frozen=True)
class _Date:
    years: range
    is_season: bool
    is_bare_year: bool


def read_dates(question: str, current_year: int | None = None) -> QuestionDates:
    """
    A bare year Y calls for volumes Y and Y+1, since a sighting late in Y can be
    printed in the next volume's reports. A season with year Y does too: a report is
    printed in its season's year or the next. A range or a decade calls for its years;
    a range may end in two digits, as in 1950-59. A season with a range calls for the
    range and the year after it.
    Several dates call for the span from the first year to the last. A four-digit
    number outside the archive's years is not a date.

    @param current_year: the last year a volume can have; this year by default.
    """
    last_year = current_year or datetime.now(UTC).year
    dates: list[_Date] = []
    kept: list[str] = []
    end = 0
    for match in _DATES.finditer(question):
        date = _date_of(match, last_year)
        if date is None:
            continue
        dates.append(date)
        kept.append(question[end : match.start()])
        kept.append(match["season"] or "")
        end = match.end()
    if not dates:
        return QuestionDates(text=question)
    kept.append(question[end:])
    text = " ".join("".join(kept).split())
    return QuestionDates(
        text=text or question,
        years=range(min(d.years.start for d in dates), max(d.years.stop for d in dates)),
        section=Section.SEASONAL_REPORT if all(d.is_season for d in dates) else None,
        ranked_year=dates[0].years.start if len(dates) == 1 and dates[0].is_bare_year else None,
    )


def _date_of(match: re.Match[str], last_year: int) -> _Date | None:
    def is_archive_year(year: int) -> bool:
        return FIRST_VOLUME_YEAR <= year <= last_year

    if match["season"]:
        first = int(match["season_year"])
        last = _last_year(first, match["season_last"] or match["season_year"])
        if not (is_archive_year(first) and is_archive_year(last) and first <= last):
            return None
        return _Date(range(first, last + 2), is_season=True, is_bare_year=False)
    if match["first"]:
        first = int(match["first"])
        last = _last_year(first, match["last"])
        if not (is_archive_year(first) and is_archive_year(last) and first <= last):
            return None
        return _Date(range(first, last + 1), is_season=False, is_bare_year=False)
    if match["decade"]:
        decade = int(match["decade"])
        if not (is_archive_year(decade + 9) or is_archive_year(decade)):
            return None
        return _Date(range(decade, decade + 10), is_season=False, is_bare_year=False)
    year = int(match["year"])
    if not is_archive_year(year):
        return None
    return _Date(range(year, year + 2), is_season=False, is_bare_year=True)


def _last_year(first: int, last: str) -> int:
    """`59` after 1950 is 1959, and `00` after 1999 is 2000: a two-digit end is the
    first year at or after `first` that ends in those digits."""
    if len(last) == 4:
        return int(last)
    year = first // 100 * 100 + int(last)
    return year if year >= first else year + 100
