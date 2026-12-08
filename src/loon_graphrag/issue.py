"""Journal issue identity: which journal, volume, and issue a PDF holds."""

import re
from dataclasses import dataclass
from pathlib import Path

FIRST_LOON_YEAR = 1964
FIRST_VOLUME_YEAR = 1929

_FILE_NAME = re.compile(r"(?P<year>\d{4})-(?P<issue>\d{1,2})")


class IssueFileNameError(ValueError):
    """issue: a PDF file name is not `<year>-<issue>.pdf`."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"issue: expected <year>-<issue>.pdf, got {path.name}")
        self.path = path


@dataclass(frozen=True)
class Issue:
    year: int
    issue: int

    @property
    def journal(self) -> str:
        return "The Loon" if self.year >= FIRST_LOON_YEAR else "The Flicker"

    @property
    def volume(self) -> int:
        return self.year - FIRST_VOLUME_YEAR + 1

    @property
    def slug(self) -> str:
        return f"{self.year}-{self.issue}"


def issue_from_path(path: Path) -> Issue:
    """
    @param path: a PDF named `<year>-<issue>.pdf`.
    @returns the issue the file name names.
    @raises IssueFileNameError: the name does not match.
    """
    match = _FILE_NAME.fullmatch(path.stem)
    if match is None or path.suffix.lower() != ".pdf":
        raise IssueFileNameError(path)
    return Issue(year=int(match["year"]), issue=int(match["issue"]))
