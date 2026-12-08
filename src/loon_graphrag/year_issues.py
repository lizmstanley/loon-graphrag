"""Find which issue each page of a whole-year PDF belongs to, from the pages alone."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from loon_graphrag.chunks import PageItem, is_running_line
from loon_graphrag.issue import IssueSource, PageIssue

# The journal is quarterly. Years with fewer issues print fewer, never more.
ISSUES_PER_VOLUME = 4
# A cover or masthead line; longer items are body text, where a reference such as
# `(Vol. 57, No. 2)` cites an earlier issue.
_MAX_FRONT_MATTER_CHARS = 60
# The year follows the month or season directly, so a section's running title such as
# `The 2017 Fall Season` does not count as the issue date.
_ISSUE_DATE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|spring|summer|fall|autumn|winter)"
    r"[a-z]*\.?,?\s+(?:19|20)\d\d\b",
    re.IGNORECASE,
)
_AUTUMN = "aut"
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DATE_RANK = {
    **{month: rank for rank, month in enumerate(_MONTHS)},
    "spr": _MONTHS.index("apr"),
    "sum": _MONTHS.index("jul"),
    "fal": _MONTHS.index("oct"),
}
_WINTER = "win"
_OPENING_WINTER = _MONTHS.index("jan")
_CLOSING_WINTER = _MONTHS.index("dec")
_QUARTER_MONTHS = range(2, 5)


@dataclass
class _Segment:
    """Pages from one issue's first to last page that names it."""

    first: int
    last: int
    number: int | None
    date: str | None


def front_matter_issue(text: str, volume: int) -> int | None:
    """
    The issue number a cover or masthead line prints, such as `VOLUME 90 — NUMBER 4`,
    `VOLUME 10 DECEMBER, 1938 NUMBERS 3, 4`, or `Vol. 29, No. 3`. A combined issue
    gives its first number.

    @param text: a short line of front matter.
    @param volume: the volume the PDF holds; a line naming another volume is a reference.
        A cut-off cover word such as `LUME 57` still counts as the volume label.
    @returns the issue number, or None when the text is not such a line.
    """
    match = re.search(
        rf"(?:\bvol(?:ume)?|lume)\.?\s*{volume}(?!\d)[\s,.\-—–]*"
        r"(?:[a-z]+\.?,?\s+(?:19|20)\d\d[\s,.]*)?"
        r"n(?:o|umbers?)\.?\s*(\d{1,2})(?!\d)",
        text,
        re.IGNORECASE,
    )
    if match is None:
        return None
    number = int(match[1])
    return number if 1 <= number <= ISSUES_PER_VOLUME else None


def header_issue_date(text: str) -> str | None:
    """
    The month or season a running header or footer names, such as `September, 1957  91`
    or `Spring 2018 3`, as a short key; the same key on two pages means the same issue.

    @returns the key, or None when the text is not a running line that names a date.
    """
    if not is_running_line(text):
        return None
    match = _ISSUE_DATE.search(text)
    if match is None:
        return None
    key = match[1].lower()[:3]
    return "fal" if key == _AUTUMN else key


def find_issues(pages: Sequence[Sequence[PageItem]], volume: int) -> list[PageIssue]:
    """
    Give each page of a whole-year PDF its issue number, or none.

    A page names its issue by a cover or masthead line that prints the number, or by
    the month or season in its running header. An issue runs from the first page that
    names it to the last. Pages before the first issue belong to it, and pages after
    the last belong to that one; pages between two issues, such as a back cover and
    the next cover, get none.

    An issue's number comes from its front matter. When no page prints it, the number
    is its position, but only when the year has all four issues and every printed
    number matches its position; otherwise it is left unknown.

    @param pages: each page's layout items, in PDF page order.
    @param volume: the volume the PDF holds.
    @returns per page, its issue.
    """
    numbers = [_page_issue_number(items, volume) for items in pages]
    dates = _drop_stray_dates([_page_issue_date(items) for items in pages])
    segments = _segments(numbers, dates)
    labels = _segment_labels(segments)
    resolved = [PageIssue(None, IssueSource.NONE, None)] * len(pages)
    for k, (segment, (number, source)) in enumerate(zip(segments, labels, strict=True)):
        first = 0 if k == 0 else segment.first
        last = len(pages) - 1 if k == len(segments) - 1 else segment.last
        for i in range(first, last + 1):
            resolved[i] = PageIssue(number, source, k)
    return resolved


def _page_issue_number(items: Sequence[PageItem], volume: int) -> int | None:
    """The layout model may split a masthead such as `VOLUME 10` / `NUMBERS 1, 2` into
    two items, so each pair of adjacent short items is read as one line too."""
    lines = [
        line
        for item in items
        if len(line := " ".join(item.text.split())) <= _MAX_FRONT_MATTER_CHARS
    ]
    candidates = [*lines, *(f"{a} {b}" for a, b in pairwise(lines))]
    numbers = (front_matter_issue(line, volume) for line in candidates)
    return next((n for n in numbers if n is not None), None)


def _page_issue_date(items: Sequence[PageItem]) -> str | None:
    dates = (header_issue_date(item.text) for item in items if item.is_furniture)
    return next((d for d in dates if d is not None), None)


def _drop_stray_dates(dates: Sequence[str | None]) -> list[str | None]:
    """
    Drop a date that differs from its two nearest dates when those agree: a misread or a
    date in body text the layout model marked as furniture. The nearest dates are the
    ones on both sides, or the next two for the first and last dated pages.

    The first or last dated page may be the only dated page of its issue, so its date
    stays when it falls one quarter from the next two: before them for the first, after
    them for the last.
    """
    dated = [i for i, d in enumerate(dates) if d is not None]
    cleaned = list(dates)
    for k, i in enumerate(dated):
        if 0 < k < len(dated) - 1:
            nearest = [dated[k - 1], dated[k + 1]]
            is_own_issue = False
        elif k == 0:
            nearest = dated[k + 1 : k + 3]
            is_own_issue = bool(nearest) and _is_next_issue(
                dates[i], dates[nearest[0]], _OPENING_WINTER
            )
        else:
            nearest = dated[max(k - 2, 0) : k]
            is_own_issue = _is_next_issue(dates[nearest[-1]], dates[i], _CLOSING_WINTER)
        is_stray = len(nearest) == 2 and dates[nearest[0]] == dates[nearest[1]] != dates[i]
        if is_stray and not is_own_issue:
            cleaned[i] = None
    return cleaned


def _is_next_issue(earlier: str | None, later: str | None, winter: int) -> bool:
    """
    Whether `later` falls one quarter after `earlier`, give or take a month.

    @param winter: the month Winter stands for; it can open or close a volume.
    """
    rank = {**_DATE_RANK, _WINTER: winter}
    if earlier not in rank or later not in rank:
        return False
    return rank[later] - rank[earlier] in _QUARTER_MONTHS


def _segments(numbers: Sequence[int | None], dates: Sequence[str | None]) -> list[_Segment]:
    segments: list[_Segment] = []
    for i, (number, date) in enumerate(zip(numbers, dates, strict=True)):
        if number is None and date is None:
            continue
        current = segments[-1] if segments else None
        if current is None or _starts_issue(current, len(segments), number, date):
            segments.append(_Segment(i, i, number, date))
            continue
        current.last = i
        current.number = current.number or number
        current.date = current.date or date
    return segments


def _starts_issue(current: _Segment, position: int, number: int | None, date: str | None) -> bool:
    """
    A page starts a new issue when it prints a number other than the current issue's,
    unless the current issue has no number yet and the page shares its header date or
    the number is its position, as on a back cover. A page also starts one when its
    header date differs and it prints no number.

    @param position: the current issue's 1-based position in the year.
    """
    if number is not None and number != current.number:
        names_current = current.number is None and (date == current.date or number == position)
        return not names_current
    is_new_date = date is not None and current.date is not None and date != current.date
    return is_new_date and number is None


def _segment_labels(segments: Sequence[_Segment]) -> list[tuple[int | None, IssueSource]]:
    is_positional = len(segments) == ISSUES_PER_VOLUME and all(
        s.number in (None, k + 1) for k, s in enumerate(segments)
    )
    return [_label(s.number, k + 1, is_positional) for k, s in enumerate(segments)]


def _label(
    number: int | None, position: int, is_positional: bool
) -> tuple[int | None, IssueSource]:
    if number is not None:
        return number, IssueSource.FRONT_MATTER
    if is_positional:
        return position, IssueSource.BOUNDARY
    return None, IssueSource.NONE
