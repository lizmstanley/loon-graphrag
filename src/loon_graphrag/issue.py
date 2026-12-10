"""Issue identity: which publication, title, volume, and issue a file holds."""

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

FIRST_LOON_YEAR = 1964
FIRST_VOLUME_YEAR = 1929
FLICKER = "The Flicker"
LOON = "The Loon"
NEWSLETTER = "Minnesota Birding"
NEWSLETTER_SLUG = "minnesota-birding"

_JOURNAL_FILE_NAME = re.compile(r"(?P<year>\d{4})(?:-(?P<issue>\d{1,2}))?")
MONTH_PATTERN = "0[1-9]|1[0-2]"
"""A two-digit month, as newsletter file names give it."""
_NEWSLETTER_FILE_NAME = re.compile(
    rf"{NEWSLETTER_SLUG}-(?P<year>\d{{4}})-(?P<issue>{MONTH_PATTERN})"
)


class Publication(StrEnum):
    """The journal (*The Flicker*, then *The Loon*) or the *Minnesota Birding* newsletter."""

    JOURNAL = "journal"
    NEWSLETTER = "newsletter"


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
    """
    issue: a file name is not `<year>`, `<year>-<issue>`, or
    `minnesota-birding-<year>-<month>` with the expected suffix.
    """

    def __init__(self, path: Path, suffix: str) -> None:
        super().__init__(
            f"issue: expected <year>{suffix}, <year>-<issue>{suffix}, or "
            f"{NEWSLETTER_SLUG}-<year>-<month>{suffix}, got {path.name}"
        )
        self.path = path


def journal_name(year: int) -> str:
    return LOON if year >= FIRST_LOON_YEAR else FLICKER


def volume_number(year: int) -> int:
    return year - FIRST_VOLUME_YEAR + 1


@dataclass(frozen=True)
class Issue:
    """
    One issue, or a whole year when `issue` is None: what a year PDF and its chunk file
    hold, or a year's pages whose issue is unknown. A newsletter issue's `issue` is its
    month, and it has no volume.
    """

    year: int
    issue: int | None = None
    publication: Publication = Publication.JOURNAL

    @property
    def journal(self) -> str:
        """The title the issue is cited by."""
        if self.publication is Publication.NEWSLETTER:
            return NEWSLETTER
        return journal_name(self.year)

    @property
    def volume(self) -> int | None:
        if self.publication is Publication.NEWSLETTER:
            return None
        return volume_number(self.year)

    @property
    def slug(self) -> str:
        """
        The file name stem. A newsletter slug starts with the title, so a newsletter
        issue's chunk IDs never share a prefix with a journal file's.
        """
        if self.publication is Publication.NEWSLETTER:
            return f"{NEWSLETTER_SLUG}-{self.year}-{self.issue:02}"
        return str(self.year) if self.issue is None else f"{self.year}-{self.issue}"


def issue_from_path(path: Path, suffix: str = ".pdf") -> Issue:
    """
    @param path: a file named `<year>`, `<year>-<issue>`, or
        `minnesota-birding-<year>-<month>` plus the suffix, such as a PDF or its chunk
        file.
    @returns the publication, year, and issue the file name names.
    @raises IssueFileNameError: the name does not match, or names month 0 or past 12.
    """
    if path.suffix.lower() != suffix:
        raise IssueFileNameError(path, suffix)
    newsletter = _NEWSLETTER_FILE_NAME.fullmatch(path.stem)
    if newsletter is not None:
        return Issue(int(newsletter["year"]), int(newsletter["issue"]), Publication.NEWSLETTER)
    match = _JOURNAL_FILE_NAME.fullmatch(path.stem)
    if match is None:
        raise IssueFileNameError(path, suffix)
    issue = match["issue"]
    return Issue(year=int(match["year"]), issue=None if issue is None else int(issue))
