"""Bird names as the journal prints them, each resolved to its current species."""

import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from loon_graphrag.jsonl import field, read_rows
from loon_graphrag.synonyms import CuratedName, curated_names, display_name, earlier_names

AOU = "aou.jsonl"
MIN_NAME_CHARS = 4
MIN_FUZZY_CHARS = 7
_FORM = re.compile(r"(?P<species>[^(]+?)\s*\(")
_QUALIFIER = re.compile(r"\s*\(.*")
_POSSESSIVE_AFTER_S = re.compile(r"s['’]s\b")
_CODE_WORDS = re.compile(r"[^\W\d_]+")
_NOT_SPECIES = re.compile(r"\bsp\.|/| x ", re.IGNORECASE)
_CODE_LETTERS = {1: (4,), 2: (2, 2), 3: (1, 1, 2)}
_HYBRID = re.compile(r" x ", re.IGNORECASE)
_SPUH = "sp."
SPECIES = "species"


class NameKind(StrEnum):
    """
    Where a name comes from: an `aou` name, an `aou` clements_name, an earlier name in
    `clements.jsonl`, or a curated row's kind.
    """

    CURRENT = "current"
    CLEMENTS = "clements"
    HISTORICAL = "historical"
    RENAMED = "renamed"
    SPLIT = "split"
    LUMPED = "lumped"
    MISSPELLING = "misspelling"


@dataclass(frozen=True)
class NameEntry:
    """A name's current species: more than one when a name was split and either could
    be meant, as with "Traill's Flycatcher"."""

    species: tuple[str, ...]
    kind: NameKind


@dataclass(frozen=True)
class AouName:
    bird_name: str
    alpha: str
    clements_name: str


@dataclass(frozen=True)
class NameDictionary:
    """
    Lookups take a key from `normalize`, so case, spacing, hyphens, and apostrophes
    never decide a match.

    @param names: species names by key.
    @param groups: group headings, such as "Duck", by key.
    @param banding: four-letter banding codes, upper case, to their species.
    @param max_words: the most words any name in `names` or `groups` holds.
    @param near_misses: each key with one letter deleted, to the keys it came from.
    """

    names: Mapping[str, NameEntry]
    groups: Mapping[str, str]
    banding: Mapping[str, str]
    max_words: int
    near_misses: Mapping[str, frozenset[str]]

    def fuzzy(self, key: str) -> NameEntry | None:
        """
        @returns the entry whose key is one edit (insert, delete, or substitute) from
            `key`, or None when none is, or when they disagree on the species.
        """
        if len(key) < MIN_FUZZY_CHARS:
            return None
        deletions = set(_deletions(key))
        keys = set(self.near_misses.get(key, ()))
        keys.update(d for d in deletions if d in self.names)
        keys.update(k for d in deletions for k in self.near_misses.get(d, ()))
        entries = {self.names[k] for k in keys if _one_edit_apart(key, k)}
        species = {entry.species for entry in entries}
        return entries.pop() if len(species) == 1 else None


def normalize(name: str) -> str:
    """
    Letters only, case folded: "Wood-Pewee", "Wood Pewee", and "WOODPEWEE" agree, and
    so do "Ross's" and "Ross'".
    """
    folded = _POSSESSIVE_AFTER_S.sub("s", name.casefold())
    return "".join(char for char in folded if char.isalpha())


def load_names(reference_dir: Path) -> NameDictionary:
    """
    A name resolves by the first of these that has it, each compared by `normalize`:
    the curated names, `aou` names, `aou` clements_names where they differ, then
    earlier names from `clements.jsonl`. The curated names come first because an old
    name can still be the current name of another bird: "Common Moorhen" is the Old
    World species in `aou`, but in a Minnesota journal it means Common Gallinule.
    Species names shorter than MIN_NAME_CHARS letters, such as "Ou", are left out: in
    the journal they are OCR fragments and plural endings, never a bird.

    @raises JsonlFieldError: an `aou` row lacks a string `bird_name`, `alpha`, or
        `clements_name`, or a `clements` row lacks a string `bird_name` or `alpha`.
    @raises CuratedNameError: the curated names file is malformed.
    """
    rows = list(_aou_names(reference_dir / AOU))
    species_of = _species_by_name([row.bird_name for row in rows])
    entries: dict[str, NameEntry] = {}
    written: list[str] = []
    for name, entry in _all_names(rows, species_of, reference_dir):
        key = normalize(name)
        if len(key) >= MIN_NAME_CHARS and entries.setdefault(key, entry) is entry:
            written.append(name)
    groups = _groups(rows, entries)
    return NameDictionary(
        names=entries,
        groups=groups,
        banding=_banding_codes(rows),
        max_words=max(_word_count(name) for name in [*written, *groups.values()]),
        near_misses=_near_misses(entries),
    )


def _aou_names(path: Path) -> Iterator[AouName]:
    for line, row in read_rows(path):
        yield AouName(
            bird_name=field(path, line, row, "bird_name", str),
            alpha=field(path, line, row, "alpha", str),
            clements_name=field(path, line, row, "clements_name", str),
        )


def _species_by_name(bird_names: list[str]) -> dict[str, str]:
    """A form such as "Redpoll (Hoary)" counts as its species when `aou` lists that."""
    known = set(bird_names)
    forms = {name: _FORM.match(name) for name in bird_names}
    return {
        name: form["species"] if form and form["species"] in known else name
        for name, form in forms.items()
    }


def _all_names(
    rows: list[AouName], species_of: Mapping[str, str], reference_dir: Path
) -> Iterator[tuple[str, NameEntry]]:
    aou_name = {row.clements_name: row.bird_name for row in rows} | {
        row.bird_name: row.bird_name for row in rows
    }
    yield from _curated_names(curated_names(), aou_name, species_of)
    for row in rows:
        current = NameEntry((species_of[row.bird_name],), NameKind.CURRENT)
        yield row.bird_name, current
        yield display_name(row.bird_name), current
    yield from (
        (row.clements_name, NameEntry((species_of[row.bird_name],), NameKind.CLEMENTS))
        for row in rows
    )
    historical = {
        normalize(row.bird_name): NameEntry((species_of[row.bird_name],), NameKind.HISTORICAL)
        for row in rows
    }
    for earlier, current in earlier_names(reference_dir):
        if entry := historical.get(normalize(current)):
            yield earlier, entry


def _curated_names(
    curated: list[CuratedName], aou_name: Mapping[str, str], species_of: Mapping[str, str]
) -> Iterator[tuple[str, NameEntry]]:
    """
    A curated name resolves to the species of its targets, and is left out when `aou`
    lacks one. A respelling of its only target, such as "Eastern Wood Pewee", is left to
    the `aou` name, so it stays current.
    """
    for row in curated:
        if any(target not in aou_name for target in row.targets):
            continue
        species = tuple(dict.fromkeys(species_of[aou_name[target]] for target in row.targets))
        if {normalize(row.name)} != {normalize(name) for name in species}:
            yield row.name, NameEntry(species, NameKind(row.kind))


def _groups(rows: list[AouName], names: Mapping[str, NameEntry]) -> dict[str, str]:
    """
    The printed index lists a species under its group, the part of `alpha` before the
    comma: "Duck" for "Duck, Wood". A group that is also a species name stays a species.
    Genus-level rows write the group in lower case ("grackle, Quiscalus"); the index
    capitalizes it.
    """
    headings = (_QUALIFIER.sub("", row.alpha).strip().partition(",") for row in rows)
    groups = {
        normalize(group): group[:1].upper() + group[1:] for group, comma, _ in headings if comma
    }
    return {key: group for key, group in groups.items() if key and key not in names}


def _banding_codes(rows: list[AouName]) -> dict[str, str]:
    """
    Four-letter codes built by the bird-banding rule from each species' name. A code
    two species share is left out, since the published exceptions are not in the data.
    """
    codes = {
        row.bird_name: code
        for row in rows
        if not _NOT_SPECIES.search(row.bird_name) and "(" not in row.bird_name
        if (code := banding_code(row.bird_name))
    }
    counts = Counter(codes.values())
    return {code: name for name, code in codes.items() if counts[code] == 1}


def taxon_category(name: str, scispecies: str) -> str:
    """
    @param scispecies: the `aou` species epithet, "sp." for a genus-level bird such as
        "Empidonax flycatcher" or a form such as "Redpoll (Hoary)".
    @returns SPECIES, "slash", "hybrid", "form", or "spuh".
    """
    if "/" in name:
        return "slash"
    if _HYBRID.search(name):
        return "hybrid"
    if scispecies == _SPUH:
        return "form" if "(" in name else "spuh"
    return SPECIES


def banding_code(name: str) -> str | None:
    """
    "Common Loon" is COLO, "Black-capped Chickadee" BCCH, "Black-and-white Warbler"
    BAWW. Hyphens split words.

    @returns the code, or None when a word is too short to give its letters.
    """
    words = _CODE_WORDS.findall(name.replace("'", "").replace("’", ""))
    lengths = _CODE_LETTERS.get(len(words), (1, 1, 1, 1))
    if not words or any(len(word) < n for word, n in zip(words, lengths, strict=False)):
        return None
    return "".join(word[:n] for word, n in zip(words, lengths, strict=False)).upper()


def _word_count(name: str) -> int:
    return len(_CODE_WORDS.findall(name))


def _near_misses(names: Mapping[str, NameEntry]) -> dict[str, frozenset[str]]:
    misses: dict[str, set[str]] = {}
    for key in names:
        if len(key) >= MIN_FUZZY_CHARS:
            for deletion in _deletions(key):
                misses.setdefault(deletion, set()).add(key)
    return {deletion: frozenset(keys) for deletion, keys in misses.items()}


def _one_edit_apart(a: str, b: str) -> bool:
    """Sharing a deletion also matches an insert plus a delete elsewhere: two edits."""
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) <= 1
    shorter, longer = sorted((a, b), key=len)
    return len(longer) - len(shorter) == 1 and shorter in set(_deletions(longer))


def _deletions(key: str) -> Iterator[str]:
    return (key[:i] + key[i + 1 :] for i in range(len(key)))
