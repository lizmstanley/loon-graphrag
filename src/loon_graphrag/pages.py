"""Printed page numbers from running headers and footers."""

import re
from collections.abc import Sequence
from enum import StrEnum

_LEADING_NUMBER = re.compile(r"^(\d{1,3})(?!\d)")
_TRAILING_NUMBER = re.compile(r"(?<![\d.])(\d{1,3})$")
_VOLUME_LABEL = re.compile(r"(?:vol|volume|number|no)\.?\s*$", re.IGNORECASE)
_RUNNING_TITLE = re.compile(
    r"\bthe\s+(?:flick|loon)|\b(?:19|20)\d\d\b"
    r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
    r"|spring|summer|fall|winter)\b",
    re.IGNORECASE,
)


class PageSource(StrEnum):
    """How a printed page was found: `report` is a seasonal report's pages from the
    reference file, for a species account."""

    HEADER = "header"
    INFERRED = "inferred"
    NONE = "none"
    REPORT = "report"


def page_number_in_header(text: str) -> int | None:
    """
    Read the printed page number from one running header or footer line, such as
    `19 - The Flicker, 1936`, `September, 1957  91`, or `214  The Loon Vol. 56`.

    @param text: the header or footer text.
    @returns the page number, or None when the text is not a numbered running header.
    """
    line = " ".join(text.split())
    if line.isdigit():
        return int(line) if len(line) <= 3 else None
    if _RUNNING_TITLE.search(line) is None:
        return None
    if leading := _LEADING_NUMBER.search(line):
        return int(leading[1])
    trailing = _TRAILING_NUMBER.search(line)
    if trailing is None or _VOLUME_LABEL.search(line[: trailing.start()]):
        return None
    return int(trailing[1])


def is_running_title(text: str) -> bool:
    """A journal title or issue date, as running headers print them."""
    return _RUNNING_TITLE.search(text) is not None


def resolve_printed_pages(
    header_pages: Sequence[int | None],
) -> list[tuple[int | None, PageSource]]:
    """
    Fill in printed page numbers for pages whose header gave none or a misread one.

    Printed page minus PDF page index is the page offset. A header number whose
    offset differs from the agreeing offsets of the header pages on both sides is
    an OCR misread and is dropped. A page between two header pages is inferred
    only when both agree on the offset, so plates and covers do not shift a
    citation. Pages before the first or after the last header page get none.

    @param header_pages: the number read from each page's header, in PDF page order.
    @returns per page, the printed number and how it was found.
    """
    anchors = [(i, n - i) for i, n in enumerate(header_pages) if n is not None]
    trusted = [anchor for k, anchor in enumerate(anchors) if not _is_misread(anchors, k)]
    resolved: list[tuple[int | None, PageSource]] = [(None, PageSource.NONE)] * len(header_pages)
    for i, offset in trusted:
        resolved[i] = (i + offset, PageSource.HEADER)
    for (left, offset), (right, right_offset) in zip(trusted, trusted[1:], strict=False):
        if right_offset != offset:
            continue
        for i in range(left + 1, right):
            resolved[i] = (i + offset, PageSource.INFERRED)
    return resolved


def _is_misread(anchors: Sequence[tuple[int, int]], k: int) -> bool:
    if k == 0 or k == len(anchors) - 1:
        return False
    return anchors[k - 1][1] == anchors[k + 1][1] != anchors[k][1]
