"""The MOU Records Committee's annotated checklist of Minnesota birds: each species'
state status, breeding record, and annotation."""

import argparse
import json
import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from pypdf import PdfReader

from loon_graphrag.jsonl import field, optional_field, read_rows
from loon_graphrag.species_names import AOU, SPECIES, NameDictionary, normalize, taxon_category

logger = logging.getLogger(__name__)

STATE_CHECKLIST = "state_checklist.jsonl"
DEFAULT_REFERENCE_DIR = Path("data/reference")
BASE_PERIOD = range(2014, 2024)
"""The years the October 2024 edition's statuses rest on."""

_SPECIES_LINE = re.compile(
    r"^\s*(?P<breeding>\*(?P<breeding_note>[IH])?)?\s*(?P<name>[A-Z][^()]*?)\s*"
    r"\((?P<sci_name>[A-Z][a-z]+ [a-z]+)\)+\s*\.[\s.]*"
    r"(?P<status>[RCAEX])(?P<evidence>[SO])?\s*$"
)
_REMOVED_LINE = re.compile(
    r"^\s*(?P<name>[A-Z][^()]*?)\s*\((?P<sci_name>[A-Z][a-z]+ [a-z]+)\)\.?\s*$"
)
_HEADING = re.compile(r"^\s*(?:Order [A-Z][a-z]+|Family [A-Z][a-z]+:.*)\s*$")
_PAGE_NUMBER = re.compile(r"^\s*\d+\s*$")
_SPECIES_TOTAL = re.compile(r"includes (\d+) species")
_APPENDIX_A = re.compile(r"^\s*Appendix A\s*$")
_APPENDIX_B = re.compile(r"^\s*Appendix B\s*$")
_SPACES = re.compile(r"[ \t]+")


class Status(StrEnum):
    REGULAR = "R"
    CASUAL = "C"
    ACCIDENTAL = "A"
    EXTIRPATED = "E"
    EXTINCT = "X"


RARE = frozenset({Status.CASUAL, Status.ACCIDENTAL})


@dataclass(frozen=True)
class ChecklistEntry:
    """
    @param status: None for a species removed from the checklist (Appendix A).
    @param evidence: "S" for sight records only, "O" for uncertain origin.
    @param breeding_note: "I" when a breeding bird was injured, "H" when one of the pair
        was, or may have been, another species.
    """

    name: str
    sci_name: str
    status: Status | None
    evidence: str | None
    breeding: bool
    breeding_note: str | None
    annotation: str


@dataclass(frozen=True)
class StateList:
    """
    @param listed: species on the checklist, by the taxon their name resolves to.
    @param removed: species removed from the checklist, by the taxon their name
        resolves to.
    @param unresolved: listed names that resolve to no single taxon.
    @param aou_species: every `aou` taxon that is a species, not a spuh, slash,
        hybrid, or form, so on the state list or not.
    """

    listed: Mapping[str, ChecklistEntry]
    removed: Mapping[str, ChecklistEntry]
    unresolved: tuple[str, ...]
    aou_species: frozenset[str]

    def unlisted_species(self, taxon: str) -> bool:
        """Whether the taxon is a species the state list lacks."""
        return taxon in self.aou_species and taxon not in self.listed

    def status_label(self, taxon: str) -> str:
        """@returns the taxon's status letter, "removed", or "not listed"."""
        if entry := self.listed.get(taxon):
            return f"{entry.status}"
        return "removed" if taxon in self.removed else "not listed"


class ChecklistParseError(ValueError):
    """state_checklist: the text does not hold the species count it states."""

    def __init__(self, stated: int | None, found: int) -> None:
        super().__init__(f"state_checklist: the checklist states {stated} species, found {found}")
        self.stated = stated
        self.found = found


class DuplicateTaxonError(ValueError):
    """state_checklist: two listed species resolve to one taxon."""

    def __init__(self, taxon: str, names: tuple[str, str]) -> None:
        super().__init__(
            f"state_checklist: {names[0]!r} and {names[1]!r} both resolve to {taxon!r}"
        )
        self.taxon = taxon
        self.names = names


def pdf_text(pdf: Path) -> str:
    """
    @returns the PDF's text layer, one printed line per line. Each run of spaces is one
        space, since the text layer pads words set in italics.
    @raises pypdf.errors.PdfReadError: the file is not a readable PDF.
    """
    lines = (
        _SPACES.sub(" ", line)
        for page in PdfReader(pdf).pages
        for line in page.extract_text().splitlines()
    )
    return "\n".join(lines)


def parse(text: str) -> list[ChecklistEntry]:
    """
    Reads the main species list, from its first species line to Appendix A, then the
    removed species of Appendix A. Appendix B's first records are left out.

    @param text: the checklist one printed line per line, as `pdf_text` gives it.
    @raises ChecklistParseError: the main list's species count differs from the count
        the introduction states.
    """
    lines = text.splitlines()
    appendix_a = _index(lines, _APPENDIX_A)
    appendix_b = _index(lines, _APPENDIX_B)
    listed = list(_entries(lines[:appendix_a], _SPECIES_LINE))
    stated = _SPECIES_TOTAL.search(text)
    if stated is None or int(stated[1]) != len(listed):
        raise ChecklistParseError(int(stated[1]) if stated else None, len(listed))
    return listed + list(_entries(lines[appendix_a + 1 : appendix_b], _REMOVED_LINE))


def _index(lines: Sequence[str], pattern: re.Pattern[str]) -> int:
    return next(i for i, line in enumerate(lines) if pattern.match(line))


def _entries(lines: Sequence[str], heading: re.Pattern[str]) -> Iterator[ChecklistEntry]:
    """Each line `heading` matches starts an entry; the lines after it, up to the next,
    are its annotation. Lines before the first match are left out."""
    match: re.Match[str] | None = None
    annotation: list[str] = []
    for line in lines:
        if next_match := heading.match(line):
            if match:
                yield _entry(match, annotation)
            match, annotation = next_match, []
        elif match and line.strip() and not _is_page_furniture(line):
            annotation.append(line.strip())
    if match:
        yield _entry(match, annotation)


def _is_page_furniture(line: str) -> bool:
    return bool(_PAGE_NUMBER.match(line) or _HEADING.match(line))


def _entry(match: re.Match[str], annotation: list[str]) -> ChecklistEntry:
    groups = match.groupdict()
    status = groups.get("status")
    return ChecklistEntry(
        name=groups["name"],
        sci_name=groups["sci_name"],
        status=Status(status) if status else None,
        evidence=groups.get("evidence"),
        breeding=bool(groups.get("breeding")),
        breeding_note=groups.get("breeding_note"),
        annotation=" ".join(annotation),
    )


def read_checklist(reference_dir: Path) -> Iterator[ChecklistEntry]:
    """
    @raises JsonlFieldError: a row lacks a field or holds the wrong type.
    """
    path = reference_dir / STATE_CHECKLIST
    for line, row in read_rows(path):
        status = optional_field(path, line, row, "status", str)
        yield ChecklistEntry(
            name=field(path, line, row, "name", str),
            sci_name=field(path, line, row, "sci_name", str),
            status=Status(status) if status else None,
            evidence=optional_field(path, line, row, "evidence", str),
            breeding=field(path, line, row, "breeding", bool),
            breeding_note=optional_field(path, line, row, "breeding_note", str),
            annotation=field(path, line, row, "annotation", str),
        )


def load_state_list(reference_dir: Path, dictionary: NameDictionary) -> StateList:
    """
    A checklist name resolves as any other name does, to its single species. A removed
    species that resolves to a listed one, as Thayer's Gull does to Iceland Gull, is
    left out of `removed`, since its records now count as the listed species.

    @raises JsonlFieldError: a checklist row lacks a field or holds the wrong type, or
        an `aou` row lacks a string `bird_name` or `scispecies`.
    @raises DuplicateTaxonError: two listed species resolve to one taxon.
    """
    listed: dict[str, ChecklistEntry] = {}
    removed: dict[str, ChecklistEntry] = {}
    unresolved: list[str] = []
    for entry in read_checklist(reference_dir):
        found = dictionary.names.get(normalize(entry.name))
        taxon = found.species[0] if found and len(found.species) == 1 else None
        if entry.status is None:
            if taxon:
                removed[taxon] = entry
        elif taxon is None:
            unresolved.append(entry.name)
        elif taxon in listed:
            raise DuplicateTaxonError(taxon, (listed[taxon].name, entry.name))
        else:
            listed[taxon] = entry
    removed = {taxon: entry for taxon, entry in removed.items() if taxon not in listed}
    return StateList(listed, removed, tuple(unresolved), _aou_species(reference_dir / AOU))


def _aou_species(path: Path) -> frozenset[str]:
    names = (
        (field(path, line, row, "bird_name", str), field(path, line, row, "scispecies", str))
        for line, row in read_rows(path)
    )
    return frozenset(name for name, epithet in names if taxon_category(name, epithet) == SPECIES)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-checklist",
        description="Parse the annotated state checklist PDF into a reference file.",
    )
    parser.add_argument("pdf", type=Path, help="the checklist PDF")
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    write_checklist(args.reference, parse(pdf_text(args.pdf)))


def write_checklist(reference_dir: Path, entries: Sequence[ChecklistEntry]) -> None:
    out = reference_dir / STATE_CHECKLIST
    out.write_text("".join(json.dumps(asdict(e)) + "\n" for e in entries), encoding="utf-8")
    listed = sum(entry.status is not None for entry in entries)
    logger.info("Wrote %d listed and %d removed species to %s", listed, len(entries) - listed, out)


if __name__ == "__main__":
    main()
