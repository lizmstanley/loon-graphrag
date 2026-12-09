"""Bird name synonym rules: historical and current names of the same bird."""

import csv
import re
from dataclasses import dataclass
from enum import StrEnum
from importlib.resources import files
from pathlib import Path

from loon_graphrag.jsonl import field, read_rows

CLEMENTS = "clements.jsonl"
CURATED_NAMES = "historical_names.tsv"
_CURATED_COLUMNS = ["name", "kind", "current", "minnesota", "note"]
_CURRENT_SEPARATOR = ";"
_QUALIFIED = re.compile(r"(?P<name>[^(]+?)\s*\((?P<qualifier>[^)]+)\)")


class ChangeKind(StrEnum):
    RENAMED = "renamed"
    SPLIT = "split"
    LUMPED = "lumped"
    MISSPELLING = "misspelling"


@dataclass(frozen=True)
class CuratedName:
    """
    One row of `historical_names.tsv`.

    @param current: the current names it became, each an `aou` bird_name or
        clements_name.
    @param minnesota: for a split, the one current name a Minnesota record means, or
        None when either could be meant.
    """

    name: str
    kind: ChangeKind
    current: tuple[str, ...]
    minnesota: str | None
    note: str

    @property
    def targets(self) -> tuple[str, ...]:
        """The current names a Minnesota record under this name means."""
        return (self.minnesota,) if self.minnesota else self.current


class CuratedNameError(ValueError):
    """synonyms: a row of the curated names file is malformed."""

    def __init__(self, line: int, column: str) -> None:
        super().__init__(f"synonyms: {CURATED_NAMES} line {line}: bad {column!r}")
        self.line = line
        self.column = column


def curated_names() -> list[CuratedName]:
    """
    Historical names the reference data lacks, from `historical_names.tsv`.

    @raises CuratedNameError: a row has the wrong columns, an unknown kind, a split
        whose Minnesota name is not one of its current names, or another kind with
        other than one current name.
    """
    text = files("loon_graphrag").joinpath(CURATED_NAMES).read_text(encoding="utf-8")
    numbered = [
        (number, line)
        for number, line in enumerate(text.splitlines(), start=1)
        if line.strip() and not line.startswith("#")
    ]
    header, *rows = numbered
    if header[1].split("\t") != _CURATED_COLUMNS:
        raise CuratedNameError(header[0], "header")
    reader = csv.reader((line for _, line in rows), delimiter="\t", quoting=csv.QUOTE_NONE)
    return [_curated_name(number, cells) for (number, _), cells in zip(rows, reader, strict=True)]


def _curated_name(line: int, cells: list[str]) -> CuratedName:
    if len(cells) != len(_CURATED_COLUMNS):
        raise CuratedNameError(line, "columns")
    name, kind_text, current, minnesota, note = (cell.strip() for cell in cells)
    if kind_text not in ChangeKind:
        raise CuratedNameError(line, "kind")
    kind = ChangeKind(kind_text)
    names = tuple(part.strip() for part in current.split(_CURRENT_SEPARATOR) if part.strip())
    if kind is not ChangeKind.SPLIT and (len(names) != 1 or minnesota):
        raise CuratedNameError(line, "current")
    if minnesota and minnesota not in names:
        raise CuratedNameError(line, "minnesota")
    if not name or not names:
        raise CuratedNameError(line, "name")
    return CuratedName(name, kind, names, minnesota or None, note)


def curated_rules() -> list[str]:
    """
    Rules in the Solr synonyms format from the curated names. Names that mean the same
    bird share one rule with it: renamings, misspellings, and splits with one
    Minnesota species. A lumped name or a split with no Minnesota species gets its own
    rule per current name, so two forms of one species, or the two species of a
    split, do not become synonyms of each other.
    """
    shared: dict[str, list[str]] = {}
    rules: list[list[str]] = []
    for row in curated_names():
        if row.kind is ChangeKind.LUMPED or len(row.targets) > 1:
            rules.extend([row.name, target] for target in row.targets)
        elif (target := row.targets[0]) in shared:
            shared[target].insert(-1, row.name)
        else:
            shared[target] = [row.name, target]
            rules.append(shared[target])
    return [", ".join(name.replace(",", r"\,") for name in rule) for rule in rules]


def reference_rules(reference_dir: Path) -> list[str]:
    """
    The species index records an earlier name in a row's `alpha` field, written
    family first ("Owl, Barn") beside a renamed `bird_name` ("American Barn Owl").

    @returns one "earlier, current" rule per row whose two names differ.
    @raises JsonlFieldError: a row lacks a string `bird_name` or `alpha`.
    """
    return [f"{earlier}, {current}" for earlier, current in earlier_names(reference_dir)]


def earlier_names(reference_dir: Path) -> list[tuple[str, str]]:
    """
    @returns (earlier, current) display names from `clements.jsonl`, for each row whose
        `alpha` name differs from its `bird_name`.
    @raises JsonlFieldError: a row lacks a string `bird_name` or `alpha`.
    """
    path = reference_dir / CLEMENTS
    pairs = (
        (
            display_name(field(path, line, row, "alpha", str)),
            display_name(field(path, line, row, "bird_name", str)),
        )
        for line, row in read_rows(path)
    )
    return [(earlier, current) for earlier, current in pairs if _differ(earlier, current)]


def display_name(name: str) -> str:
    """
    The name as running text prints it: "Owl, Barn" and "Redpoll (Common)" both read
    "Barn Owl" and "Common Redpoll".
    """
    name = " ".join(name.split())
    if qualified := _QUALIFIED.fullmatch(name):
        name = f"{qualified['qualifier']} {qualified['name']}"
    family, comma, species = name.partition(", ")
    return f"{species} {family}" if comma else name


def _differ(a: str, b: str) -> bool:
    return a.casefold() != b.casefold()


def synonym_rules(reference_dir: Path) -> list[str]:
    """Curated rules then reference-data rules, each once, in a stable order."""
    rules: dict[str, str] = {}
    for rule in [*curated_rules(), *reference_rules(reference_dir)]:
        rules.setdefault(rule.casefold(), rule)
    return list(rules.values())
