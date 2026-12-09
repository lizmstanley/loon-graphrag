"""Score species tags against the species index by volume and printed page, and tune the
tag settings on one set of years while scoring on the rest."""

import argparse
import dataclasses
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from pathlib import Path

from loon_graphrag.issue import FIRST_LOON_YEAR, FIRST_VOLUME_YEAR, Issue
from loon_graphrag.jsonl import field, optional_field, read_rows
from loon_graphrag.species_names import NameDictionary, load_names, normalize
from loon_graphrag.state_checklist import StateList, load_state_list
from loon_graphrag.tagging import (
    DEFAULT_CHUNK_DIR,
    DEFAULT_REFERENCE_DIR,
    DEFAULT_SETTINGS,
    DEFAULT_TAG_DIR,
    ChunkMentions,
    MatchKind,
    Position,
    TagSettings,
    chunk_mentions,
    load_settings,
    settings_json,
    tags,
)

logger = logging.getLogger(__name__)

SPECIES_PAGES = "species_pages.jsonl"
_PRINTED_INDEX = re.compile(r"\W*index to\b", re.IGNORECASE)
WEIGHT_GRID = tuple(i / 10 for i in range(11))
THRESHOLD_GRID = tuple(i / 20 for i in range(1, 20))
MAX_TUNING_PASSES = 5
MAX_PAGE_OFFSET = 6
MIN_OFFSET_GAIN = 0.2
DEFAULT_TOP = 15

type PageKey = tuple[int, int]
"""Volume and printed page."""
type Pair = tuple[int, int, str]
"""Volume, printed page, and a species or group name."""


class TuningStartError(ValueError):
    """tag_scores: the starting settings leave a kind of name unable to tag."""

    def __init__(self) -> None:
        super().__init__(
            "tag_scores: a body mention under some match kind falls below the threshold"
        )


@dataclass(frozen=True)
class Truth:
    """
    The species index's mentions, by page. Rows with year 0 have no volume, and a
    blank name has nothing to match, so both are left out and counted.

    @param unresolved: names that are neither a species nor a group, with row counts.
    """

    species: frozenset[Pair]
    groups: frozenset[Pair]
    year_zero_rows: int
    blank_rows: int
    unresolved: Counter[str]


@dataclass(frozen=True)
class Predictions:
    """
    @param pages: each page some chunk cites, and the issue that printed it, with no
        issue number when the chunk has none. Only these pages are scored.
    @param unpaged_chunks: chunks with no printed page, which cannot be scored.
    @param index_pages: pages of the printed volume index, left out of scoring.
    """

    pages: dict[PageKey, Issue]
    species: frozenset[Pair]
    groups: frozenset[Pair]
    unpaged_chunks: int
    index_pages: int


@dataclass(frozen=True)
class TaggedChunk:
    issue: Issue
    printed_page: int | None
    heading: str | None
    species: list[str]
    groups: list[str]


@dataclass(frozen=True)
class Score:
    true_positives: int
    false_positives: int
    false_negatives: int

    @property
    def precision(self) -> float:
        return _ratio(self.true_positives, self.true_positives + self.false_positives)

    @property
    def recall(self) -> float:
        return _ratio(self.true_positives, self.true_positives + self.false_negatives)

    @property
    def f1(self) -> float:
        return _ratio(2 * self.precision * self.recall, self.precision + self.recall)


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def load_truth(reference_dir: Path, dictionary: NameDictionary) -> Truth:
    """
    Names resolve as tags do, so a renamed species in the index matches its tag.

    @raises JsonlFieldError: a row lacks a string `species` or an integer `year`,
        `first`, or `last`.
    """
    path = reference_dir / SPECIES_PAGES
    species: set[Pair] = set()
    groups: set[Pair] = set()
    year_zero = blank = 0
    unresolved: Counter[str] = Counter()
    for line, row in read_rows(path):
        name = field(path, line, row, "species", str).strip()
        year = field(path, line, row, "year", int)
        pages = range(field(path, line, row, "first", int), field(path, line, row, "last", int) + 1)
        key = normalize(name)
        entry = dictionary.names.get(key)
        if year == 0:
            year_zero += 1
        elif not key:
            blank += 1
        elif entry and len(entry.species) == 1:
            species.update(_pairs(year, pages, entry.species[0]))
        elif group := dictionary.groups.get(key):
            groups.update(_pairs(year, pages, group))
        else:
            unresolved[name] += 1
    return Truth(frozenset(species), frozenset(groups), year_zero, blank, unresolved)


def _pairs(year: int, pages: range, name: str) -> Iterator[Pair]:
    volume = year - FIRST_VOLUME_YEAR + 1
    return ((volume, page, name) for page in pages)


def read_tags(tag_dir: Path) -> Predictions:
    """
    @param tag_dir: a folder of tag files written by `loon-tag`.
    @raises FileNotFoundError: the folder holds no tag files.
    @raises JsonlFieldError: a line lacks a field or holds the wrong type.
    """
    paths = sorted(tag_dir.glob("*.jsonl"))
    if not paths:
        raise FileNotFoundError(f"tag_scores: no tag files in {tag_dir}")
    return _predictions(row for path in paths for row in _tag_rows(path))


def _tag_rows(path: Path) -> Iterator[TaggedChunk]:
    for line, row in read_rows(path):
        yield TaggedChunk(
            issue=Issue(
                field(path, line, row, "year", int),
                optional_field(path, line, row, "issue", int),
            ),
            printed_page=optional_field(path, line, row, "printed_page", int),
            heading=optional_field(path, line, row, "heading", str),
            species=[field(path, line, tag, "species", str) for tag in row.get("species", [])],
            groups=[field(path, line, tag, "group", str) for tag in row.get("groups", [])],
        )


def predict(chunks: Iterable[ChunkMentions], settings: TagSettings) -> Predictions:
    """The tags `loon-tag` would write with these settings, without writing them."""
    return _predictions(_chunk_tags(chunk, settings) for chunk in chunks)


def _chunk_tags(chunk: ChunkMentions, settings: TagSettings) -> TaggedChunk:
    species, groups = tags(chunk.mentions, settings)
    return TaggedChunk(
        issue=Issue(chunk.year, chunk.issue),
        printed_page=chunk.printed_page,
        heading=chunk.heading,
        species=[tag.name for tag in species],
        groups=[tag.name for tag in groups],
    )


def _predictions(chunks: Iterable[TaggedChunk]) -> Predictions:
    """
    The printed volume index lists every species of the volume, mostly as sub-entries
    such as "Common, 15" under "Grackle" that name no species alone. The species index
    records those pages too, so they would measure index layout, not tagging.
    """
    pages: dict[PageKey, Issue] = {}
    index_pages: set[PageKey] = set()
    species: set[Pair] = set()
    groups: set[Pair] = set()
    unpaged = 0
    for chunk in chunks:
        if chunk.printed_page is None:
            unpaged += 1
            continue
        page = (chunk.issue.volume, chunk.printed_page)
        if chunk.issue.issue is not None or page not in pages:
            pages[page] = chunk.issue
        if chunk.heading and is_printed_index(chunk.heading):
            index_pages.add(page)
        species.update((*page, name) for name in chunk.species)
        groups.update((*page, name) for name in chunk.groups)
    return Predictions(
        pages={page: issue for page, issue in pages.items() if page not in index_pages},
        species=frozenset(pair for pair in species if pair[:2] not in index_pages),
        groups=frozenset(pair for pair in groups if pair[:2] not in index_pages),
        unpaged_chunks=unpaged,
        index_pages=len(index_pages),
    )


def is_printed_index(heading: str) -> bool:
    return _PRINTED_INDEX.match(heading) is not None


def score(truth: Set[Pair], predicted: Set[Pair], pages: Set[PageKey]) -> Score:
    """Compare on the given pages only."""
    expected = {pair for pair in truth if pair[:2] in pages}
    found = {pair for pair in predicted if pair[:2] in pages}
    return Score(len(expected & found), len(found - expected), len(expected - found))


def page_offsets(truth: Truth, predictions: Predictions) -> dict[Issue, int]:
    """
    In some issues every index page sits the same number of pages from the number
    printed on the page. A tag on the right page would then count as wrong twice, so
    each issue is scored at the shift that agrees best with the index.

    The shift is fit on the labels it is scored against, so a small issue could find
    a lucky one. A shift is kept only when it beats no shift by MIN_OFFSET_GAIN in F1;
    a real one does by far more.

    @returns per issue, the shift within MAX_PAGE_OFFSET with the best species F1; the
        smallest shift wins a tie.
    """
    return {issue: _offset(truth, predictions, issue) for issue in set(predictions.pages.values())}


def _offset(truth: Truth, predictions: Predictions, issue: Issue) -> int:
    shifts = sorted(range(-MAX_PAGE_OFFSET, MAX_PAGE_OFFSET + 1), key=abs)
    f1 = {shift: _shifted_f1(truth, predictions, issue, shift) for shift in shifts}
    best = max(shifts, key=f1.__getitem__)
    return best if f1[best] - f1[0] >= MIN_OFFSET_GAIN else 0


def _shifted_f1(truth: Truth, predictions: Predictions, issue: Issue, shift: int) -> float:
    pages = {page for page, of in predictions.pages.items() if of == issue}
    found = {(v, p + shift, name) for v, p, name in predictions.species if (v, p) in pages}
    return score(truth.species, found, {(v, p + shift) for v, p in pages}).f1


def aligned(predictions: Predictions, offsets: Mapping[Issue, int]) -> Predictions:
    """The predictions with each issue's pages moved by its offset."""

    def move(pairs: frozenset[Pair]) -> frozenset[Pair]:
        return frozenset((v, p + offsets[predictions.pages[(v, p)]], name) for v, p, name in pairs)

    pages = {(v, p + offsets[issue]): issue for (v, p), issue in predictions.pages.items()}
    return Predictions(
        pages,
        move(predictions.species),
        move(predictions.groups),
        predictions.unpaged_chunks,
        predictions.index_pages,
    )


def tune(chunks: Sequence[ChunkMentions], truth: Truth, start: TagSettings) -> TagSettings:
    """
    Coordinate ascent on species F1 over the tuning years: try each value on its grid
    for one setting at a time, keep a change only when it scores strictly higher, and
    stop after a pass with no change. A current-name match keeps weight 1, so the other
    weights are measured against it. Page offsets come from the starting settings and
    stay fixed while tuning.

    The species index leaves out many mentions, so it can reward dropping a whole kind
    of name. Every kind of name must still tag on its own in body text, since the tags
    exist to find species under every name the journal used.

    @raises TuningStartError: the starting settings already drop a kind of name.
    """
    if not tags_every_name_kind(start):
        raise TuningStartError()
    tuning = [chunk for chunk in chunks if chunk.year in start.tune_years]
    offsets = page_offsets(truth, predict(tuning, start))
    best, best_f1 = start, _tuning_f1(tuning, truth, start, offsets)
    for _ in range(MAX_TUNING_PASSES):
        improved = False
        for grid, change in _knobs():
            for value in grid:
                candidate = change(best, value)
                if not tags_every_name_kind(candidate):
                    continue
                f1 = _tuning_f1(tuning, truth, candidate, offsets)
                if f1 > best_f1:
                    best, best_f1, improved = candidate, f1, True
        if not improved:
            break
    return best


def tags_every_name_kind(settings: TagSettings) -> bool:
    """Whether one capitalized body mention reaches the threshold under every match kind."""
    body = settings.positions[Position.BODY]
    return all(weight * body >= settings.threshold for weight in settings.matches.values())


type Knob = tuple[tuple[float, ...], Callable[[TagSettings, float], TagSettings]]


def _knobs() -> list[Knob]:
    def position(key: Position) -> Callable[[TagSettings, float], TagSettings]:
        return lambda s, v: dataclasses.replace(s, positions={**s.positions, key: v})

    def match(key: MatchKind) -> Callable[[TagSettings, float], TagSettings]:
        return lambda s, v: dataclasses.replace(s, matches={**s.matches, key: v})

    return [
        *((WEIGHT_GRID, position(key)) for key in Position),
        *((WEIGHT_GRID, match(key)) for key in MatchKind if key is not MatchKind.CURRENT),
        (WEIGHT_GRID, lambda s, v: dataclasses.replace(s, lowercase=v)),
        (WEIGHT_GRID, lambda s, v: dataclasses.replace(s, ambiguous=v)),
        (THRESHOLD_GRID, lambda s, v: dataclasses.replace(s, threshold=v)),
    ]


def _tuning_f1(
    chunks: Sequence[ChunkMentions],
    truth: Truth,
    settings: TagSettings,
    offsets: Mapping[Issue, int],
) -> float:
    predictions = aligned(predict(chunks, settings), offsets)
    return score(truth.species, predictions.species, predictions.pages.keys()).f1


def report(
    truth: Truth, predictions: Predictions, settings: TagSettings, state: StateList, top: int
) -> list[str]:
    """Scores per split, journal, held-out journal and decade, and issue at each issue's
    page offset, then the largest disagreements and the tagged species off the state
    list."""
    offsets = page_offsets(truth, predictions)
    predictions = aligned(predictions, offsets)
    pages = predictions.pages

    def held_out(issue: Issue) -> bool:
        return issue.year not in settings.tune_years

    decades = sorted({issue.year // 10 * 10 for issue in pages.values() if held_out(issue)})
    subsets: list[tuple[str, Callable[[Issue], bool]]] = [
        ("all", lambda issue: True),
        ("tuning years", lambda issue: not held_out(issue)),
        ("held-out years", held_out),
        ("The Flicker", lambda issue: issue.year < FIRST_LOON_YEAR),
        ("The Loon", lambda issue: issue.year >= FIRST_LOON_YEAR),
        ("held-out Flicker", lambda issue: held_out(issue) and issue.year < FIRST_LOON_YEAR),
        ("held-out Loon", lambda issue: held_out(issue) and issue.year >= FIRST_LOON_YEAR),
        *((f"held-out {d}s", _in_decade(d, held_out)) for d in decades),
        *((_label(issue), _is(issue)) for issue in sorted(set(pages.values()), key=_order)),
    ]
    lines = [
        f"{'subset':<16} {'pages':>5}  {'species P':>9} {'R':>5} {'F1':>5}  "
        f"{'tp':>5} {'fp':>5} {'fn':>5}  {'groups P':>8} {'R':>5} {'F1':>5}"
    ]
    for label, keep in subsets:
        kept = {page for page, issue in pages.items() if keep(issue)}
        if kept:
            lines.append(_score_line(label, kept, truth, predictions))
    lines += _notes(truth, predictions, offsets)
    lines += _disagreements(truth, predictions, top)
    lines += off_state_list(predictions.species, state, top)
    return lines


def _is(issue: Issue) -> Callable[[Issue], bool]:
    return lambda other: other == issue


def _in_decade(decade: int, held_out: Callable[[Issue], bool]) -> Callable[[Issue], bool]:
    return lambda issue: held_out(issue) and issue.year // 10 * 10 == decade


def _order(issue: Issue) -> tuple[int, int]:
    return issue.year, issue.issue or 0


def _label(issue: Issue) -> str:
    return issue.slug if issue.issue is not None else f"{issue.year} no issue"


def _score_line(label: str, pages: Set[PageKey], truth: Truth, predictions: Predictions) -> str:
    s = score(truth.species, predictions.species, pages)
    g = score(truth.groups, predictions.groups, pages)
    return (
        f"{label:<16} {len(pages):>5}  {s.precision:>9.3f} {s.recall:>5.3f} {s.f1:>5.3f}  "
        f"{s.true_positives:>5} {s.false_positives:>5} {s.false_negatives:>5}  "
        f"{g.precision:>8.3f} {g.recall:>5.3f} {g.f1:>5.3f}"
    )


def _notes(truth: Truth, predictions: Predictions, offsets: Mapping[Issue, int]) -> list[str]:
    unresolved = ", ".join(f"{name} ({n})" for name, n in truth.unresolved.most_common())
    shifts = ", ".join(
        f"{_label(issue)} {offsets[issue]:+d}" for issue in sorted(offsets, key=_order)
    )
    return [
        "",
        f"Index page minus printed page, per issue: {shifts}.",
        f"Left out of the species index: {truth.year_zero_rows} rows with year 0, "
        f"{truth.blank_rows} with no name.",
        f"Index names that resolve to no species or group: {unresolved or 'none'}.",
        f"Chunks with no printed page, not scored: {predictions.unpaged_chunks}.",
        f"Printed volume index pages, not scored: {predictions.index_pages}.",
    ]


def _disagreements(truth: Truth, predictions: Predictions, top: int) -> list[str]:
    pages = predictions.pages.keys()
    expected = {pair for pair in truth.species if pair[:2] in pages}
    missed = expected - predictions.species
    extra = predictions.species - expected
    by_page = Counter(pair[:2] for pair in missed | extra)
    return [
        "",
        f"Most missed species (in the index, not tagged): {_counts(missed, top)}",
        f"Most extra species (tagged, not in the index): {_counts(extra, top)}",
        "Pages with the most disagreements (volume:page missed/extra): "
        + ", ".join(
            f"{v}:{p} {_on((v, p), missed)}/{_on((v, p), extra)}"
            for (v, p), _ in _most_common(by_page, top)
        ),
    ]


def off_state_list(pairs: Set[Pair], state: StateList, top: int) -> list[str]:
    """
    A tagged species the state checklist lacks is likely an OCR slip or a misidentified
    bird. Spuhs, slashes, hybrids, and forms are not checklist species, so they are left
    out.
    """
    species = {pair for pair in pairs if state.unlisted_species(pair[2])}
    removed = {pair for pair in species if pair[2] in state.removed}
    unlisted = species - removed
    names = ", ".join(state.unresolved) or "none"
    return [
        "",
        f"Tagged species not on the state list: {len({p[2] for p in unlisted})} species, "
        f"{len(unlisted)} page tags; most tagged: {_counts(unlisted, top)}",
        f"Tagged species removed from the state list: {_counts(removed, top)}",
        f"State checklist names that resolve to no single species: {names}.",
    ]


def _counts(pairs: Iterable[Pair], top: int) -> str:
    counts = Counter(name for _, _, name in pairs)
    return ", ".join(f"{name} ({n})" for name, n in _most_common(counts, top)) or "none"


def _most_common[K: (str, PageKey)](counts: Counter[K], top: int) -> list[tuple[K, int]]:
    """Ties in key order, so two runs print the same lists."""
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:top]


def _on(page: PageKey, pairs: Set[Pair]) -> int:
    return sum(1 for pair in pairs if pair[:2] == page)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-tag-score",
        description="Score species tags against the species index; --tune also tunes them.",
    )
    parser.add_argument(
        "tag_dir", type=Path, nargs="?", default=DEFAULT_TAG_DIR, help="folder of tag files"
    )
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    parser.add_argument(
        "--tune",
        action="store_true",
        help="tune on the chunk files instead of reading tag files, and write the settings",
    )
    parser.add_argument("--chunks", type=Path, default=DEFAULT_CHUNK_DIR, help="for --tune")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP, help="disagreements to list")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    dictionary = load_names(args.reference)
    truth = load_truth(args.reference, dictionary)
    settings = load_settings(args.settings)
    state = load_state_list(args.reference, dictionary)
    if args.tune:
        settings, predictions = _tune_and_write(
            args.chunks, args.settings, dictionary, truth, settings
        )
    else:
        predictions = read_tags(args.tag_dir)
    for line in report(truth, predictions, settings, state, args.top):
        logger.info("%s", line)


def _tune_and_write(
    chunk_dir: Path,
    settings_path: Path,
    dictionary: NameDictionary,
    truth: Truth,
    settings: TagSettings,
) -> tuple[TagSettings, Predictions]:
    paths = sorted(chunk_dir.glob("*.jsonl"))
    if not paths:
        raise FileNotFoundError(f"tag_scores: no chunk files in {chunk_dir}")
    chunks = [chunk for path in paths for chunk in chunk_mentions(path, dictionary)]
    tuned = tune(chunks, truth, settings)
    settings_path.write_text(settings_json(tuned) + "\n", encoding="utf-8")
    logger.info("Wrote tuned settings to %s; run loon-tag to tag with them.\n", settings_path)
    return tuned, predict(chunks, tuned)


if __name__ == "__main__":
    main()
