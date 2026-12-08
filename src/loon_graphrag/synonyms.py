"""Bird name synonym rules: historical and current names of the same bird."""

import re
from importlib.resources import files
from pathlib import Path

from loon_graphrag.jsonl import field, read_rows

CLEMENTS = "clements.jsonl"
_QUALIFIED = re.compile(r"(?P<name>[^(]+?)\s*\((?P<qualifier>[^)]+)\)")


def curated_rules() -> list[str]:
    """
    Historical names the reference data lacks, from `historical_names.txt`: one group
    of equivalent names per line, comma-separated, in the Solr synonyms format.
    """
    text = files("loon_graphrag").joinpath("historical_names.txt").read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and line[0] != "#"]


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
