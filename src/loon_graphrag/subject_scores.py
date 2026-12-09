"""Score article subjects against the species index of articles and notes, by volume and
page."""

import argparse
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from pathlib import Path

from loon_graphrag.issue import FIRST_LOON_YEAR, FIRST_VOLUME_YEAR
from loon_graphrag.jsonl import field, optional_field, read_rows
from loon_graphrag.species_names import NameDictionary, load_names, normalize
from loon_graphrag.state_checklist import BASE_PERIOD, RARE, StateList, load_state_list
from loon_graphrag.subjects import DEFAULT_SUBJECT_DIR, RecordKind, Status
from loon_graphrag.tag_scores import PageKey, Pair, score
from loon_graphrag.tagging import DEFAULT_REFERENCE_DIR, DEFAULT_SETTINGS, load_settings

logger = logging.getLogger(__name__)

ARTICLE_INDEX = "article_index.jsonl"
DEFAULT_TOP = 15
RECORDS_COMMITTEE = re.compile(r"records committee", re.IGNORECASE)
CHECKED_KINDS = (RecordKind.FIRST_STATE_RECORD, RecordKind.RARE_RECORD)


@dataclass(frozen=True)
class IndexEntry:
    volume: int
    page: int
    headline: str
    species: str


@dataclass(frozen=True)
class IndexTruth:
    """
    @param unresolved: index names that resolve to no single species, with row counts.
    """

    entries: tuple[IndexEntry, ...]
    unresolved: Counter[str]


@dataclass(frozen=True)
class SubjectRecord:
    """
    @param is_failed: the article got no valid reply, so it has no subjects to score.
    @param rarity_claims: each subject with a kind in CHECKED_KINDS, with that kind.
    """

    year: int
    volume: int
    first_page: int
    last_page: int
    heading: str | None
    subjects: frozenset[str]
    is_failed: bool
    rarity_claims: frozenset[tuple[str, RecordKind]]


@dataclass(frozen=True)
class Alignment:
    """
    Each index entry belongs to the record whose pages hold its first page, the one that
    starts latest when two do. Records that start on the same page score as one, as two
    notes sharing a page do. A failed record still takes its index entries, so they are
    not scored against the article before it, and its key is left out.

    @param truth: index species by (volume, the record's first page).
    @param predicted: record subjects, on the pages `truth` scores.
    @param headlines: index headlines by scored key.
    @param headings: record headings by scored key.
    @param uncovered: index entries whose first page no record covers, though it falls
        between the first and last page the records of its volume cover. Entries outside
        that span are from issues not extracted, and are not counted.
    @param unindexed: records, failed ones aside, the index has no entry for.
    @param failed_species: index species that belong to a failed record.
    """

    truth: frozenset[Pair]
    predicted: frozenset[Pair]
    keys: frozenset[PageKey]
    headlines: Mapping[PageKey, tuple[str, ...]]
    headings: Mapping[PageKey, tuple[str, ...]]
    uncovered: int
    unindexed: int
    failed_species: int


def load_index(reference_dir: Path, dictionary: NameDictionary) -> IndexTruth:
    """
    `page2` is blank for a one-page note. Names resolve as tags do.

    @raises JsonlFieldError: a row lacks a string `species` or `headline`, or an integer
        `vol` or `page1`.
    """
    path = reference_dir / ARTICLE_INDEX
    entries: list[IndexEntry] = []
    unresolved: Counter[str] = Counter()
    for line, row in read_rows(path):
        name = field(path, line, row, "species", str).strip()
        entry = dictionary.names.get(normalize(name))
        if entry is None or len(entry.species) != 1:
            unresolved[name] += 1
            continue
        entries.append(
            IndexEntry(
                volume=field(path, line, row, "vol", int),
                page=field(path, line, row, "page1", int),
                headline=field(path, line, row, "headline", str),
                species=entry.species[0],
            )
        )
    return IndexTruth(tuple(entries), unresolved)


def read_records(subject_dir: Path) -> tuple[SubjectRecord, ...]:
    """
    @raises FileNotFoundError: the folder holds no subject files.
    @raises JsonlFieldError: a line lacks a field or holds the wrong type.
    """
    paths = sorted(subject_dir.glob("*.jsonl"))
    if not paths:
        raise FileNotFoundError(f"subject_scores: no subject files in {subject_dir}")
    records: list[SubjectRecord] = []
    for path in paths:
        for line, row in read_rows(path):
            subjects = field(path, line, row, "subjects", list)
            records.append(
                SubjectRecord(
                    year=field(path, line, row, "year", int),
                    volume=field(path, line, row, "volume", int),
                    first_page=field(path, line, row, "first_page", int),
                    last_page=field(path, line, row, "last_page", int),
                    heading=optional_field(path, line, row, "heading", str),
                    subjects=frozenset(field(path, line, s, "species", str) for s in subjects),
                    is_failed=field(path, line, row, "status", str) == Status.FAILED,
                    rarity_claims=frozenset(
                        (field(path, line, s, "species", str), RecordKind(kind))
                        for s in subjects
                        for kind in field(path, line, s, "record_kinds", list)
                        if kind in CHECKED_KINDS
                    ),
                )
            )
    return tuple(records)


def align(index: Iterable[IndexEntry], records: Sequence[SubjectRecord]) -> Alignment:
    by_volume: defaultdict[int, list[SubjectRecord]] = defaultdict(list)
    for record in records:
        by_volume[record.volume].append(record)
    starts = {volume: sorted(rs, key=lambda r: r.first_page) for volume, rs in by_volume.items()}
    truth: set[Pair] = set()
    headlines: defaultdict[PageKey, set[str]] = defaultdict(set)
    uncovered = 0
    for entry in index:
        volume = starts.get(entry.volume, [])
        key = _covering_start(volume, entry.page)
        if key is None:
            if _is_within(volume, entry.page):
                uncovered += 1
            continue
        truth.add((entry.volume, key, entry.species))
        headlines[(entry.volume, key)].add(entry.headline)
    failed = {(r.volume, r.first_page) for r in records if r.is_failed}
    keys = frozenset(headlines.keys() - failed)
    predicted: set[Pair] = set()
    headings: defaultdict[PageKey, set[str]] = defaultdict(set)
    for record in records:
        key = (record.volume, record.first_page)
        if key in keys:
            predicted.update((*key, species) for species in record.subjects)
            headings[key].add(record.heading or "(none)")
    return Alignment(
        truth=frozenset(pair for pair in truth if pair[:2] in keys),
        predicted=frozenset(predicted),
        keys=keys,
        headlines={key: tuple(sorted(headlines[key])) for key in keys},
        headings={key: tuple(sorted(names)) for key, names in headings.items()},
        uncovered=uncovered,
        unindexed=len({(r.volume, r.first_page) for r in records} - headlines.keys() - failed),
        failed_species=sum(1 for pair in truth if pair[:2] in failed),
    )


def _covering_start(records: Sequence[SubjectRecord], page: int) -> int | None:
    """
    @param records: sorted by first page.
    @returns the first page of the latest-starting record that holds `page`.
    """
    holding = [record for record in records if record.first_page <= page <= record.last_page]
    return holding[-1].first_page if holding else None


def _is_within(records: Sequence[SubjectRecord], page: int) -> bool:
    return bool(records) and records[0].first_page <= page <= max(r.last_page for r in records)


def report(alignment: Alignment, tune_years: Set[int], top: int) -> list[str]:
    """Scores on the held-out years, which the reported score comes from, then the
    tuning years, the held-out years of each journal and each decade, and the largest
    disagreements."""

    def held_out(key: PageKey) -> bool:
        return _year(key) not in tune_years

    decades = sorted({_year(key) // 10 * 10 for key in alignment.keys if held_out(key)})
    subsets: list[tuple[str, Callable[[PageKey], bool]]] = [
        ("held-out years", held_out),
        ("tuning years", lambda key: not held_out(key)),
        ("all years", lambda key: True),
        (
            "held-out, no RC",
            lambda key: held_out(key) and not _is_records_committee(alignment, key),
        ),
        ("held-out Flicker", lambda key: held_out(key) and _year(key) < FIRST_LOON_YEAR),
        ("held-out Loon", lambda key: held_out(key) and _year(key) >= FIRST_LOON_YEAR),
        *((f"held-out {d}s", _in_decade(d, held_out)) for d in decades),
    ]
    lines = [
        f"{'subset':<16} {'articles':>8}  {'P':>5} {'R':>5} {'F1':>5}  "
        f"{'tp':>5} {'fp':>5} {'fn':>5}"
    ]
    for label, keep in subsets:
        keys = {key for key in alignment.keys if keep(key)}
        if keys:
            s = score(alignment.truth, alignment.predicted, keys)
            lines.append(
                f"{label:<16} {len(keys):>8}  {s.precision:>5.3f} {s.recall:>5.3f} {s.f1:>5.3f}  "
                f"{s.true_positives:>5} {s.false_positives:>5} {s.false_negatives:>5}"
            )
    return lines + list(_disagreements(alignment, top))


def _year(key: PageKey) -> int:
    return key[0] + FIRST_VOLUME_YEAR - 1


def _in_decade(decade: int, held_out: Callable[[PageKey], bool]) -> Callable[[PageKey], bool]:
    return lambda key: held_out(key) and _year(key) // 10 * 10 == decade


def _is_records_committee(alignment: Alignment, key: PageKey) -> bool:
    return any(RECORDS_COMMITTEE.search(headline) for headline in alignment.headlines[key])


def _disagreements(alignment: Alignment, top: int) -> Iterator[str]:
    missed = alignment.truth - alignment.predicted
    extra = alignment.predicted - alignment.truth
    by_key = Counter(pair[:2] for pair in missed | extra)
    yield ""
    yield f"Most missed species (in the index, not a subject): {_counts(missed, top)}"
    yield f"Most extra species (a subject, not in the index): {_counts(extra, top)}"
    yield "Articles with the most disagreements:"
    for key, _ in sorted(by_key.items(), key=lambda item: (-item[1], item[0]))[:top]:
        volume, page = key
        yield (
            f"  {volume}:{page} {' / '.join(alignment.headings.get(key, ('(no record)',)))}"
            f" | index: {' / '.join(alignment.headlines[key])}"
        )
        yield f"    missed: {_names(missed, key)}; extra: {_names(extra, key)}"


def _counts(pairs: Iterable[Pair], top: int) -> str:
    counts = Counter(name for _, _, name in pairs)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:top]
    return ", ".join(f"{name} ({n})" for name, n in ranked) or "none"


def _names(pairs: Iterable[Pair], key: PageKey) -> str:
    return ", ".join(sorted(name for v, p, name in pairs if (v, p) == key)) or "none"


def state_checks(records: Iterable[SubjectRecord], state: StateList, top: int) -> list[str]:
    """
    A first state record or rare record should be of a species the state checklist
    ranks Casual or Accidental. The checklist's status rests on its base period, so
    claims from other years are listed apart. Spuhs, slashes, hybrids, and forms are
    not checklist species, so they are left out.
    """
    first, last = BASE_PERIOD.start, BASE_PERIOD.stop - 1
    periods: list[tuple[str, Callable[[int], bool]]] = [
        (f"base period, {first} to {last}", lambda year: year in BASE_PERIOD),
        (f"before the base period, to {first - 1}", lambda year: year < first),
        (f"after the base period, from {last + 1}", lambda year: year > last),
    ]
    lines = ["", "Rare and first state record subjects whose species is not Casual or Accidental:"]
    for label, keep in periods:
        claims = [
            (species, kind)
            for record in records
            if keep(record.year)
            for species, kind in record.rarity_claims
            if species in state.aou_species
        ]
        off = [(species, kind) for species, kind in claims if _is_mismatch(species, state)]
        lines.append(f"  {label}: {len(off)} of {len(claims)} claims")
        lines += [f"    {kind}: {_status_counts(off, kind, state, top)}" for kind in CHECKED_KINDS]
    return lines


def _is_mismatch(species: str, state: StateList) -> bool:
    entry = state.listed.get(species)
    return entry is None or entry.status not in RARE


def _status_counts(
    claims: Sequence[tuple[str, RecordKind]], kind: RecordKind, state: StateList, top: int
) -> str:
    counts = Counter(species for species, k in claims if k == kind)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:top]
    return ", ".join(f"{s} ({state.status_label(s)}) {n}" for s, n in ranked) or "none"


def _notes(truth: IndexTruth, records: Sequence[SubjectRecord], alignment: Alignment) -> list[str]:
    unresolved = ", ".join(f"{name} ({n})" for name, n in truth.unresolved.most_common())
    return [
        "",
        f"Index entries on pages no subject record covers, not scored: {alignment.uncovered}.",
        f"Subject records with no index entry, not scored: {alignment.unindexed}.",
        f"Articles with no valid reply, not scored: {sum(r.is_failed for r in records)}, "
        f"holding {alignment.failed_species} index species.",
        f"Index names that resolve to no single species: {unresolved or 'none'}.",
    ]


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="loon-subjects-score",
        description="Score article subjects against the species index of articles and notes.",
    )
    parser.add_argument(
        "subject_dir",
        type=Path,
        nargs="?",
        default=DEFAULT_SUBJECT_DIR,
        help="folder of subject files",
    )
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS, help="for tuning years")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP, help="disagreements to list")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    dictionary = load_names(args.reference)
    truth = load_index(args.reference, dictionary)
    records = read_records(args.subject_dir)
    alignment = align(truth.entries, records)
    tune_years = load_settings(args.settings).tune_years
    state = load_state_list(args.reference, dictionary)
    lines = report(alignment, tune_years, args.top) + _notes(truth, records, alignment)
    for line in lines + state_checks(records, state, args.top):
        logger.info("%s", line)


if __name__ == "__main__":
    main()
