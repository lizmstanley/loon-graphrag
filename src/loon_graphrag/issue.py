"""Journal issue identity: which journal, volume, and issue a file holds."""

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

FIRST_LOON_YEAR = 1964
FIRST_VOLUME_YEAR = 1929
FLICKER = "The Flicker"
LOON = "The Loon"

_ISSUE_FILE_NAME = re.compile(r"(?P<year>\d{4})-(?P<issue>\d{1,2})")
_PDF_FILE_NAME = re.compile(r"(?P<year>\d{4})(?:-(?P<issue>\d{1,2}))?")


class IssueSource(StrEnum):
    """How a page's issue number was found."""

    FILE_NAME = "file_name"
    FRONT_MATTER = "front_matter"
    BOUNDARY = "boundary"
    NONE = "none"


@dataclass(frozen=True)
class PageIssue:
    """
    A page's issue number and how it was found. `part` counts the issues found in the
    PDF from 0 and is None on a page between two issues, so it marks where an issue
    ends even when its number is unknown.
    """

    number: int | None
    source: IssueSource
    part: int | None


class IssueFileNameError(ValueError):
    """issue: a file name is not `<year>-<issue>` with the expected suffix."""

    def __init__(self, path: Path, suffix: str) -> None:
        super().__init__(f"issue: expected <year>-<issue>{suffix}, got {path.name}")
        self.path = path


class PdfFileNameError(ValueError):
    """issue: a PDF file name is not `<year>.pdf` or `<year>-<issue>.pdf`."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"issue: expected <year>.pdf or <year>-<issue>.pdf, got {path.name}")
        self.path = path


def journal_name(year: int) -> str:
    return LOON if year >= FIRST_LOON_YEAR else FLICKER


def volume_number(year: int) -> int:
    return year - FIRST_VOLUME_YEAR + 1


@dataclass(frozen=True)
class Issue:
    year: int
    issue: int

    @property
    def journal(self) -> str:
        return journal_name(self.year)

    @property
    def volume(self) -> int:
        return volume_number(self.year)

    @property
    def slug(self) -> str:
        return f"{self.year}-{self.issue}"


@dataclass(frozen=True)
class JournalPdf:
    """One PDF: a single issue, or a whole year when `issue` is None."""

    year: int
    issue: int | None = None

    @property
    def journal(self) -> str:
        return journal_name(self.year)

    @property
    def volume(self) -> int:
        return volume_number(self.year)

    @property
    def slug(self) -> str:
        return str(self.year) if self.issue is None else f"{self.year}-{self.issue}"


def issue_from_path(path: Path, suffix: str = ".pdf") -> Issue:
    """
    @param path: a file named `<year>-<issue>` plus the suffix, such as a journal PDF or
        its chunk file.
    @returns the issue the file name names.
    @raises IssueFileNameError: the name does not match.
    """
    match = _ISSUE_FILE_NAME.fullmatch(path.stem)
    if match is None or path.suffix.lower() != suffix:
        raise IssueFileNameError(path, suffix)
    return Issue(year=int(match["year"]), issue=int(match["issue"]))


def pdf_from_path(path: Path) -> JournalPdf:
    """
    @param path: a PDF named `<year>.pdf` or `<year>-<issue>.pdf`.
    @returns the year and issue the file name names.
    @raises PdfFileNameError: the name matches neither.
    """
    match = _PDF_FILE_NAME.fullmatch(path.stem)
    if match is None or path.suffix.lower() != ".pdf":
        raise PdfFileNameError(path)
    issue = match["issue"]
    return JournalPdf(year=int(match["year"]), issue=None if issue is None else int(issue))
