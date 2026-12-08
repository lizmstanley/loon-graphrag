"""Journal issue identity: which journal, volume, and issue a PDF holds."""

import re
from dataclasses import dataclass
from pathlib import Path

FIRST_LOON_YEAR = 1964
FIRST_VOLUME_YEAR = 1929
FLICKER = "The Flicker"
LOON = "The Loon"

_FILE_NAME = re.compile(r"(?P<year>\d{4})-(?P<issue>\d{1,2})")


class IssueFileNameError(ValueError):
    """issue: a file name is not `<year>-<issue>` with the expected suffix."""

    def __init__(self, path: Path, suffix: str) -> None:
        super().__init__(f"issue: expected <year>-<issue>{suffix}, got {path.name}")
        self.path = path


@dataclass(frozen=True)
class Issue:
    year: int
    issue: int

    @property
    def journal(self) -> str:
        return LOON if self.year >= FIRST_LOON_YEAR else FLICKER

    @property
    def volume(self) -> int:
        return self.year - FIRST_VOLUME_YEAR + 1

    @property
    def slug(self) -> str:
        return f"{self.year}-{self.issue}"


def issue_from_path(path: Path, suffix: str = ".pdf") -> Issue:
    """
    @param path: a file named `<year>-<issue>` plus the suffix, such as a journal PDF or
        its chunk file.
    @returns the issue the file name names.
    @raises IssueFileNameError: the name does not match.
    """
    match = _FILE_NAME.fullmatch(path.stem)
    if match is None or path.suffix.lower() != suffix:
        raise IssueFileNameError(path, suffix)
    return Issue(year=int(match["year"]), issue=int(match["issue"]))
