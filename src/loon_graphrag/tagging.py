"""Tag the bird species each chunk mentions, with where each name appears and a
confidence score."""

import argparse
import json
import logging
import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from loon_graphrag.issue import issue_from_path
from loon_graphrag.jsonl import Row, field, optional_field, read_rows
from loon_graphrag.species_names import NameDictionary, NameEntry, NameKind, load_names, normalize

logger = logging.getLogger(__name__)

DEFAULT_CHUNK_DIR = Path("data/chunks")
DEFAULT_TAG_DIR = Path("data/tags")
DEFAULT_REFERENCE_DIR = Path("data/reference")
DEFAULT_SETTINGS = Path(__file__).with_name("tag_settings.json")

_TOKEN = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_JOINER = re.compile(r"[ '’\-‐–]*")
_COMMA = re.compile(r" ?, ?")
# A capital L or F: "the loon" in prose is a bird.
_JOURNAL_TITLE = re.compile(
    r"\b[Tt][Hh][Ee]\s+(?:L(?:oon|OON)|F'?(?:licker|LICKER))\b"
    r"|\b(?:Loon|LOON|Flicker|FLICKER),?\s+[Vv]ol\b"
)
_CAPTION = re.compile(r"\W*(?:fig(?:ure)?|photo(?:graph)?|plate)\b", re.IGNORECASE)
_PLURALS = (("geese", "goose"), ("es", ""), ("s", ""))
_BANDING_CODE = re.compile(r"[A-Z]{4}")
# OCR keeps a word hyphenated across a line break as two words: "Chick- adee".
_LINE_BREAK_SPLITS = 1


class Position(StrEnum):
    TITLE = "title"
    RUNNING_HEADING = "running_heading"
    BODY = "body"
    LIST = "list"
    CAPTION = "caption"


class MatchKind(StrEnum):
    CURRENT = "current"
    HISTORICAL = "historical"
    BANDING = "banding"
    FUZZY = "fuzzy"


@dataclass(frozen=True)
class NameMatch:
    """
    A name found in text. `species` is empty for a group heading such as "Ducks",
    which sets `group` instead.
    """

    written: str
    start: int
    species: tuple[str, ...]
    group: str | None
    match: MatchKind


@dataclass(frozen=True)
class Mention:
    written: str
    species: tuple[str, ...]
    group: str | None
    match: MatchKind
    position: Position
    is_lowercase: bool


@dataclass(frozen=True)
class ChunkMentions:
    chunk_id: str
    year: int
    volume: int | None
    issue: int | None
    printed_page: int | None
    page_source: str
    heading: str | None
    mentions: tuple[Mention, ...]


@dataclass(frozen=True)
class Tag:
    name: str
    confidence: float
    mentions: tuple[Mention, ...]


class TagSettingsError(ValueError):
    """tagging: the settings file lacks a value or holds one outside 0 to 1."""

    def __init__(self, path: Path, key: str) -> None:
        super().__init__(f"tagging: {path.name}: bad or missing setting {key!r}")
        self.path = path
        self.key = key


class SameFolderError(ValueError):
    """tagging: the tag folder is the chunk folder, so tag files would replace chunks."""

    def __init__(self, folder: Path) -> None:
        super().__init__(f"tagging: --out must differ from the chunk folder {folder}")
        self.folder = folder


@dataclass(frozen=True)
class TagSettings:
    """
    A mention's weight is its position's weight times its match kind's weight, times
    `lowercase` for a species name written in lower case (a group word is usually a
    lower-case plural, so it keeps its weight) and `ambiguous` for a name that
    resolves to more than one species. A chunk's confidence in a species combines its
    mentions' weights as independent evidence, and the tag is kept at `threshold` or
    above.

    @param tune_years: the years tuning reads; every other year is held out.
    """

    threshold: float
    positions: Mapping[Position, float]
    matches: Mapping[MatchKind, float]
    lowercase: float
    ambiguous: float
    tune_years: frozenset[int]


def load_settings(path: Path = DEFAULT_SETTINGS) -> TagSettings:
    """@raises TagSettingsError: a weight or the threshold is missing or outside 0 to 1."""
    raw = json.loads(path.read_text(encoding="utf-8"))

    def weight(value: Any, key: str) -> float:
        if not isinstance(value, int | float) or isinstance(value, bool) or not 0 <= value <= 1:
            raise TagSettingsError(path, key)
        return float(value)

    def weights[K: StrEnum](section: str, keys: type[K]) -> dict[K, float]:
        values = raw.get(section, {})
        return {key: weight(values.get(key.value), f"{section}.{key}") for key in keys}

    years = raw.get("tune_years")
    if not isinstance(years, list) or not all(isinstance(year, int) for year in years):
        raise TagSettingsError(path, "tune_years")
    return TagSettings(
        threshold=weight(raw.get("threshold"), "threshold"),
        positions=weights("positions", Position),
        matches=weights("matches", MatchKind),
        lowercase=weight(raw.get("lowercase"), "lowercase"),
        ambiguous=weight(raw.get("ambiguous"), "ambiguous"),
        tune_years=frozenset(years),
    )


def settings_json(settings: TagSettings) -> str:
    return json.dumps(
        {
            "threshold": settings.threshold,
            "positions": {str(key): value for key, value in settings.positions.items()},
            "matches": {str(key): value for key, value in settings.matches.items()},
            "lowercase": settings.lowercase,
            "ambiguous": settings.ambiguous,
            "tune_years": sorted(settings.tune_years),
        },
        indent=2,
    )


def find_names(text: str, dictionary: NameDictionary) -> list[NameMatch]:
    """
    Scan words left to right and take the longest exact or plural name, or a banding
    code, that starts at each word. Then scan the words no species took for names one
    letter off, so an OCR slip never takes a word an exact name needs. A species found
    that way replaces a group word inside it: "Blackburnan Warbler" is a species, not
    the group Warbler.

    Words join across spaces, hyphens, and apostrophes, but not punctuation or a line
    break, so "Wood-Pewee" matches "Wood Pewee" and "Gull. Herring" matches nothing.
    The one comma a name crosses is the printed index's, in "Tanager, Scarlet".
    "The Loon", "THE FLICKER", and "Flicker, Vol." name the journal, not a bird.

    @returns the names in text order.
    """
    tokens = list(_TOKEN.finditer(_JOURNAL_TITLE.sub(_blank, text)))
    exact = _scan(text, tokens, dictionary, _exact_at, frozenset())
    taken = _words(found for found in exact if found[2].group is None)
    fuzzy = _scan(text, tokens, dictionary, _fuzzy_at, taken)
    replaced = _words(fuzzy)
    kept = [found for found in exact if _words([found]).isdisjoint(replaced)]
    return [match for _, _, match in sorted([*kept, *fuzzy], key=lambda found: found[0])]


def _words(found: Iterable[tuple[int, int, NameMatch]]) -> frozenset[int]:
    return frozenset(j for i, n, _ in found for j in range(i, i + n))


type Finder = Callable[
    [str, Sequence[re.Match[str]], int, list[int], NameDictionary], tuple[int, NameMatch] | None
]


def _scan(
    text: str,
    tokens: Sequence[re.Match[str]],
    dictionary: NameDictionary,
    find: Finder,
    taken: frozenset[int],
) -> list[tuple[int, int, NameMatch]]:
    """@returns each match's first word, word count, and match."""
    found: list[tuple[int, int, NameMatch]] = []
    i = 0
    while i < len(tokens):
        spans = [
            n
            for n in _joinable_spans(text, tokens, i, dictionary.max_words + _LINE_BREAK_SPLITS)
            if taken.isdisjoint(range(i, i + n))
        ]
        hit = find(text, tokens, i, spans, dictionary) if spans else None
        if hit is None:
            i += 1
            continue
        found.append((i, *hit))
        i += hit[0]
    return found


def _blank(title: re.Match[str]) -> str:
    return " " * len(title[0])


def _exact_at(
    text: str,
    tokens: Sequence[re.Match[str]],
    i: int,
    spans: list[int],
    dictionary: NameDictionary,
) -> tuple[int, NameMatch] | None:
    if found := _inverted(text, tokens, i, spans, dictionary):
        return found
    for n in spans:
        if match := _exact(text, tokens, i, n, dictionary):
            return n, match
    if species := _code_species(text, tokens, i, dictionary):
        return 1, NameMatch(tokens[i][0], tokens[i].start(), (species,), None, MatchKind.BANDING)
    return None


def _inverted(
    text: str,
    tokens: Sequence[re.Match[str]],
    i: int,
    spans: list[int],
    dictionary: NameDictionary,
) -> tuple[int, NameMatch] | None:
    """The printed index writes a species group first: "Goshawk, Northern"."""
    for head in spans:
        after = i + head
        if after == len(tokens) or not _COMMA.fullmatch(
            text, tokens[after - 1].end(), tokens[after].start()
        ):
            continue
        for modifier in _joinable_spans(text, tokens, after, dictionary.max_words):
            if entry := dictionary.names.get(_key(tokens, after, modifier) + _key(tokens, i, head)):
                n = head + modifier
                return n, _name_match(text, tokens, i, n, entry.species, None, _kind(entry))
    return None


def _fuzzy_at(
    text: str,
    tokens: Sequence[re.Match[str]],
    i: int,
    spans: list[int],
    dictionary: NameDictionary,
) -> tuple[int, NameMatch] | None:
    for n in spans:
        if n == 1 and _is_in_personal_name(text, tokens, i):
            continue
        key = _key(tokens, i, n)
        if entry := _first(dictionary.fuzzy(k) for k in _plural_keys(key)):
            return n, _name_match(text, tokens, i, n, entry.species, None, MatchKind.FUZZY)
    return None


def _is_in_personal_name(text: str, tokens: Sequence[re.Match[str]], i: int) -> bool:
    """
    A surname can sit one letter from a one-word bird name. It reads as part of a
    capitalized run, or as "Surname, Given" in an observer list.
    """
    before = _joined(text, tokens, i - 1) and tokens[i - 1][0][:1].isupper()
    after = i + 1 < len(tokens) and tokens[i + 1][0][:1].isupper()
    joins_after = _joined(text, tokens, i) or (
        i + 1 < len(tokens) and _COMMA.fullmatch(text, tokens[i].end(), tokens[i + 1].start())
    )
    return before or bool(after and joins_after)


def _joinable_spans(
    text: str, tokens: Sequence[re.Match[str]], i: int, max_words: int
) -> list[int]:
    """Word counts from `i` that hold no break between words, longest first."""
    n = 1
    while n < max_words and _joined(text, tokens, i + n - 1):
        n += 1
    return list(range(n, 0, -1))


def _joined(text: str, tokens: Sequence[re.Match[str]], j: int) -> bool:
    """Whether word `j` and the word after it can belong to one name."""
    return (
        0 <= j < len(tokens) - 1
        and _JOINER.fullmatch(text, tokens[j].end(), tokens[j + 1].start()) is not None
    )


def _code_species(
    text: str, tokens: Sequence[re.Match[str]], i: int, dictionary: NameDictionary
) -> str | None:
    """
    A banding code stands apart from the capitalized words around it: "BLUE" in an
    upper-case heading is a word, not Bluethroat.
    """
    word = tokens[i][0]
    if not _BANDING_CODE.fullmatch(word):
        return None
    neighbors = [tokens[i - 1][0]] if _joined(text, tokens, i - 1) else []
    neighbors += [tokens[i + 1][0]] if _joined(text, tokens, i) else []
    if any(neighbor.isupper() for neighbor in neighbors):
        return None
    return dictionary.banding.get(word)


def _exact(
    text: str, tokens: Sequence[re.Match[str]], i: int, n: int, dictionary: NameDictionary
) -> NameMatch | None:
    for key in _plural_keys(_key(tokens, i, n)):
        if entry := dictionary.names.get(key):
            return _name_match(text, tokens, i, n, entry.species, None, _kind(entry))
        if group := dictionary.groups.get(key):
            return _name_match(text, tokens, i, n, (), group, MatchKind.CURRENT)
    return None


def _kind(entry: NameEntry) -> MatchKind:
    return MatchKind.CURRENT if entry.kind is NameKind.CURRENT else MatchKind.HISTORICAL


def _key(tokens: Sequence[re.Match[str]], i: int, n: int) -> str:
    return "".join(normalize(token[0]) for token in tokens[i : i + n])


def _plural_keys(key: str) -> list[str]:
    singulars = (
        key.removesuffix(ending) + singular for ending, singular in _PLURALS if key.endswith(ending)
    )
    return [key, *singulars]


def _first(entries: Iterator[NameEntry | None]) -> NameEntry | None:
    return next((entry for entry in entries if entry), None)


def _name_match(
    text: str,
    tokens: Sequence[re.Match[str]],
    i: int,
    n: int,
    species: tuple[str, ...],
    group: str | None,
    match: MatchKind,
) -> NameMatch:
    start, end = tokens[i].start(), tokens[i + n - 1].end()
    return NameMatch(text[start:end], start, species, group, match)


def body_position(text: str, start: int, is_table: bool) -> Position:
    """
    A name that opens its line, as a seasonal report entry does, or that sits in a
    table, is a list entry. A line that opens with "Figure", "Photo", or "Plate" is a
    caption.
    """
    if is_table:
        return Position.LIST
    line_start = text.rfind("\n", 0, start) + 1
    if _CAPTION.match(text, line_start):
        return Position.CAPTION
    if not any(char.isalpha() for char in text[line_start:start]):
        return Position.LIST
    return Position.BODY


def _mention(match: NameMatch, position: Position) -> Mention:
    return Mention(
        written=match.written,
        species=match.species,
        group=match.group,
        match=match.match,
        position=position,
        is_lowercase=match.written[:1].islower(),
    )


def chunk_mentions(path: Path, dictionary: NameDictionary) -> Iterator[ChunkMentions]:
    """
    A heading names a chunk's title where it starts, and is a running heading in the
    chunks after it that carry it on.

    @param path: a chunk file written by `loon-extract`.
    @raises JsonlFieldError: a chunk lacks a field or holds the wrong type.
    """
    previous_heading: str | None = None
    for line, row in read_rows(path):
        heading = optional_field(path, line, row, "heading", str)
        text = field(path, line, row, "text", str)
        is_table = field(path, line, row, "kind", str) == "table"
        heading_position = (
            Position.TITLE if heading != previous_heading else Position.RUNNING_HEADING
        )
        previous_heading = heading
        mentions = [
            *(_mention(m, heading_position) for m in find_names(heading or "", dictionary)),
            *(
                _mention(m, body_position(text, m.start, is_table))
                for m in find_names(text, dictionary)
            ),
        ]
        yield ChunkMentions(
            chunk_id=field(path, line, row, "id", str),
            year=field(path, line, row, "year", int),
            volume=optional_field(path, line, row, "volume", int),
            issue=optional_field(path, line, row, "issue", int),
            printed_page=optional_field(path, line, row, "printed_page", int),
            page_source=field(path, line, row, "page_source", str),
            heading=heading,
            mentions=tuple(mentions),
        )


def mention_weight(mention: Mention, settings: TagSettings) -> float:
    weight = settings.positions[mention.position] * settings.matches[mention.match]
    if mention.is_lowercase and mention.group is None:
        weight *= settings.lowercase
    if len(mention.species) > 1:
        weight *= settings.ambiguous
    return weight


def tags(mentions: Sequence[Mention], settings: TagSettings) -> tuple[list[Tag], list[Tag]]:
    """
    @returns the species tags and the group tags at or above the threshold, each
        sorted by confidence, highest first.
    """
    by_species: dict[str, list[Mention]] = {}
    by_group: dict[str, list[Mention]] = {}
    for mention in mentions:
        for species in mention.species:
            by_species.setdefault(species, []).append(mention)
        if mention.group:
            by_group.setdefault(mention.group, []).append(mention)
    return _kept(by_species, settings), _kept(by_group, settings)


def _kept(by_name: Mapping[str, list[Mention]], settings: TagSettings) -> list[Tag]:
    scored = [
        Tag(name, _confidence(mentions, settings), tuple(mentions))
        for name, mentions in by_name.items()
    ]
    kept = [tag for tag in scored if tag.confidence >= settings.threshold and tag.confidence > 0]
    return sorted(kept, key=lambda tag: (-tag.confidence, tag.name))


def _confidence(mentions: Sequence[Mention], settings: TagSettings) -> float:
    return 1 - math.prod(1 - mention_weight(mention, settings) for mention in mentions)


def tag_row(chunk: ChunkMentions, settings: TagSettings) -> Row:
    species, groups = tags(chunk.mentions, settings)
    return {
        "chunk_id": chunk.chunk_id,
        "year": chunk.year,
        "volume": chunk.volume,
        "issue": chunk.issue,
        "printed_page": chunk.printed_page,
        "page_source": chunk.page_source,
        "heading": chunk.heading,
        "species": [_tag_json(tag, "species") for tag in species],
        "groups": [_tag_json(tag, "group") for tag in groups],
    }


def _tag_json(tag: Tag, label: str) -> Row:
    return {
        label: tag.name,
        "confidence": round(tag.confidence, 3),
        "mentions": [
            {"name": m.written, "position": str(m.position), "match": str(m.match)}
            for m in tag.mentions
        ],
    }


def tag_folder(
    chunk_dir: Path, out_dir: Path, dictionary: NameDictionary, settings: TagSettings
) -> Iterator[tuple[Path, int, int]]:
    """
    Write one tag file per chunk file, one line per chunk, chunks with no tag included.

    @returns per chunk file: the tag file, its chunks, and its species tags.
    @raises FileNotFoundError: the folder holds no chunk files.
    @raises IssueFileNameError: a chunk file is not named `<year>.jsonl`,
        `<year>-<issue>.jsonl`, or `minnesota-birding-<year>-<month>.jsonl`.
    @raises SameFolderError: the tag files would replace the chunk files.
    """
    paths = sorted(chunk_dir.glob("*.jsonl"))
    if not paths:
        raise FileNotFoundError(f"tagging: no chunk files in {chunk_dir}")
    for path in paths:
        issue_from_path(path, ".jsonl")
    if out_dir.resolve() == chunk_dir.resolve():
        raise SameFolderError(chunk_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for path in paths:
        rows = [tag_row(chunk, settings) for chunk in chunk_mentions(path, dictionary)]
        out = out_dir / path.name
        out.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        yield out, len(rows), sum(len(row["species"]) for row in rows)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-tag",
        description="Tag the bird species each journal or newsletter chunk mentions.",
    )
    parser.add_argument(
        "chunk_dir", type=Path, nargs="?", default=DEFAULT_CHUNK_DIR, help="folder of chunk files"
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_TAG_DIR, help="folder for tag files")
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    dictionary = load_names(args.reference)
    settings = load_settings(args.settings)
    for out, chunks, species_tags in tag_folder(args.chunk_dir, args.out, dictionary, settings):
        logger.info("%s: %d chunks, %d species tags", out, chunks, species_tags)


if __name__ == "__main__":
    main()
