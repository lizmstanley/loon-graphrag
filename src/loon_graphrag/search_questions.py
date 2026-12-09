"""Search questions built from the species index, each with the printed pages a correct
answer cites."""

import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from loon_graphrag.graph import ARTICLE_INDEX, SPECIES_PAGES, headline_slug
from loon_graphrag.issue import FIRST_VOLUME_YEAR, issue_from_path, volume_number
from loon_graphrag.jsonl import Row, field, optional_field, read_rows
from loon_graphrag.pages import PageSource
from loon_graphrag.sections import SEASONAL_REPORT_PAGES
from loon_graphrag.species_names import NameDictionary, NameKind, normalize
from loon_graphrag.subject_scores import RECORDS_COMMITTEE
from loon_graphrag.synonyms import ChangeKind, curated_names

DEFAULT_SEED = 12
DEFAULT_PER_STRATUM = 20
_CHANGE_YEAR = re.compile(r"\b(?:18|19|20)\d\d\b")
_HISTORICAL_KINDS = {
    ChangeKind.RENAMED: NameKind.RENAMED,
    ChangeKind.LUMPED: NameKind.LUMPED,
}


class QuestionKind(StrEnum):
    ARTICLE = "article"
    SPECIES_YEAR = "species-year"
    HISTORICAL_NAME = "historical-name"
    SEASONAL_REPORT = "seasonal-report"
    SPECIES_SEASON = "species-season"


@dataclass(frozen=True)
class Question:
    """
    @param year: the year of the volume that prints the relevant pages.
    @param pages: the printed pages a correct result cites, in that volume.
    @param sources: the reference rows the question was built from.
    """

    kind: QuestionKind
    query: str
    year: int
    pages: tuple[int, ...]
    sources: tuple[Row, ...]

    @property
    def volume(self) -> int:
        return volume_number(self.year)

    @property
    def decade(self) -> int:
        return self.year // 10 * 10


@dataclass(frozen=True)
class QuestionSet:
    """
    @param issues: the chunk files the set was built from, by issue, such as `1957-3`,
        or `1935` for a whole-year file.
    @param dropped: per kind, questions left out because no chunk cites one of their
        relevant pages, before sampling.
    """

    issues: tuple[str, ...]
    seed: int
    per_stratum: int
    dropped: Mapping[QuestionKind, int]
    questions: tuple[Question, ...]

    @property
    def set_id(self) -> str:
        """A hash of the questions, so two runs can tell they answered the same ones."""
        text = json.dumps([_question_json(q) for q in self.questions], sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


class QuestionSetFileError(ValueError):
    """search_questions: the question set file is not one this module wrote."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"search_questions: {path} is not a question set file")
        self.path = path


@dataclass(frozen=True)
class _SpeciesYear:
    pages: frozenset[int]
    rows: tuple[Row, ...]


type SpeciesYears = Mapping[tuple[str, int], _SpeciesYear]


def build_questions(reference_dir: Path, dictionary: NameDictionary) -> Iterator[Question]:
    """
    Every question of every kind, in a stable order.

    @raises JsonlFieldError: a reference row lacks a field or holds the wrong type.
    @raises CuratedNameError: the curated names file is malformed.
    """
    species_years = _species_years(reference_dir / SPECIES_PAGES, dictionary)
    reports = list(_seasonal_reports(reference_dir / SEASONAL_REPORT_PAGES))
    yield from article_questions(reference_dir / ARTICLE_INDEX)
    yield from species_year_questions(species_years)
    yield from historical_name_questions(species_years, dictionary)
    yield from seasonal_report_questions(reports)
    yield from species_season_questions(reports, species_years)


def article_questions(path: Path) -> Iterator[Question]:
    """
    One per article whose headline no other article shares, leaving out the Records
    Committee proceedings. An article is one (volume, first page, headline slug); its
    last page is the latest `page2` at or after its first page.
    """
    articles: dict[tuple[int, int, str], list[tuple[int, Row]]] = defaultdict(list)
    for line, row in read_rows(path):
        headline = field(path, line, row, "headline", str).strip()
        if RECORDS_COMMITTEE.search(headline):
            continue
        key = (field(path, line, row, "vol", int), field(path, line, row, "page1", int))
        articles[(*key, headline_slug(headline))].append((line, row))
    per_slug = Counter(slug for _, _, slug in articles)
    for (volume, first, slug), rows in articles.items():
        if per_slug[slug] != 1:
            continue
        last = max(first, *(_last_page(path, line, row, first) for line, row in rows))
        yield Question(
            kind=QuestionKind.ARTICLE,
            query=rows[0][1]["headline"].strip(),
            year=volume + FIRST_VOLUME_YEAR - 1,
            pages=tuple(range(first, last + 1)),
            sources=tuple(row for _, row in rows),
        )


def _last_page(path: Path, line: int, row: Row, first: int) -> int:
    """`page2` is a string, blank for a one-page note; a few come before `page1`."""
    text = field(path, line, row, "page2", str).strip()
    return int(text) if text.isdigit() and int(text) >= first else first


def _species_years(path: Path, dictionary: NameDictionary) -> dict[tuple[str, int], _SpeciesYear]:
    """
    Pages per (current species, year). Rows with year 0, a blank name, or a name that
    resolves to no single species (a group heading such as "Duck") are left out.
    """
    pages: defaultdict[tuple[str, int], set[int]] = defaultdict(set)
    rows: defaultdict[tuple[str, int], list[Row]] = defaultdict(list)
    for line, row in read_rows(path):
        year = field(path, line, row, "year", int)
        entry = dictionary.names.get(normalize(field(path, line, row, "species", str)))
        if not year or entry is None or len(entry.species) != 1:
            continue
        first = field(path, line, row, "first", int)
        key = (entry.species[0], year)
        pages[key].update(range(first, field(path, line, row, "last", int) + 1))
        rows[key].append(row)
    return {key: _SpeciesYear(frozenset(pages[key]), tuple(rows[key])) for key in pages}


def species_year_questions(species_years: SpeciesYears) -> Iterator[Question]:
    for (species, year), found in species_years.items():
        yield Question(
            kind=QuestionKind.SPECIES_YEAR,
            query=f"{species} {year}",
            year=year,
            pages=tuple(sorted(found.pages)),
            sources=found.rows,
        )


def historical_name_questions(
    species_years: SpeciesYears, dictionary: NameDictionary
) -> Iterator[Question]:
    """
    One per renamed or lumped curated name that resolves to one current species, and
    year that species is indexed in before the change. The change year is the first
    year the row's note gives, as in "AOU 2000"; a note with no year allows every year.
    The relevant pages are those of the current species.
    """
    by_species: defaultdict[str, list[int]] = defaultdict(list)
    for species, year in species_years:
        by_species[species].append(year)
    for row in curated_names():
        entry = dictionary.names.get(normalize(row.name))
        if entry is None or len(entry.species) != 1:
            continue
        if entry.kind is not _HISTORICAL_KINDS.get(row.kind):
            continue
        [species] = entry.species
        change = _CHANGE_YEAR.search(row.note)
        before = int(change[0]) if change else None
        curated = {"name": row.name, "kind": row.kind.value, "current": list(row.current)}
        for year in sorted(by_species[species]):
            if before is not None and year >= before:
                continue
            found = species_years[(species, year)]
            yield Question(
                kind=QuestionKind.HISTORICAL_NAME,
                query=f"{row.name} {year}",
                year=year,
                pages=tuple(sorted(found.pages)),
                sources=(curated, *found.rows),
            )


@dataclass(frozen=True)
class _Report:
    season: str
    year: int
    published: int
    pages: range
    row: Row


def _seasonal_reports(path: Path) -> Iterator[_Report]:
    """Reports with a blank season or a first page of 0 are left out: what they cover
    is unknown."""
    for line, row in read_rows(path):
        season = field(path, line, row, "season", str).strip()
        first = field(path, line, row, "first", int)
        if not season or first < 1:
            continue
        yield _Report(
            season=season,
            year=field(path, line, row, "year", int),
            published=field(path, line, row, "issue", int),
            pages=range(first, field(path, line, row, "last", int) + 1),
            row=row,
        )


def seasonal_report_questions(reports: Iterable[_Report]) -> Iterator[Question]:
    for report in reports:
        yield Question(
            kind=QuestionKind.SEASONAL_REPORT,
            query=f"{report.season} {report.year} seasonal report",
            year=report.published,
            pages=tuple(report.pages),
            sources=(report.row,),
        )


def species_season_questions(
    reports: Iterable[_Report], species_years: SpeciesYears
) -> Iterator[Question]:
    """
    One per report and species indexed on its pages. A species' rows sit under the year
    of the volume that printed the report.
    """
    by_year: defaultdict[int, list[tuple[str, _SpeciesYear]]] = defaultdict(list)
    for (species, year), found in species_years.items():
        by_year[year].append((species, found))
    for report in reports:
        for species, found in by_year[report.published]:
            pages = sorted(found.pages.intersection(report.pages))
            if not pages:
                continue
            rows = tuple(r for r in found.rows if set(_row_pages(r)).intersection(report.pages))
            yield Question(
                kind=QuestionKind.SPECIES_SEASON,
                query=f"{species} {report.season} {report.year}",
                year=report.published,
                pages=tuple(pages),
                sources=(report.row, *rows),
            )


def _row_pages(row: Row) -> range:
    return range(row["first"], row["last"] + 1)


def extracted_issues(chunk_dir: Path) -> tuple[str, ...]:
    """
    @returns the issue slug of each chunk file, sorted.
    @raises FileNotFoundError: the folder holds no chunk files.
    @raises IssueFileNameError: a chunk file is not named `<year>` or `<year>-<issue>`.
    """
    paths = sorted(chunk_dir.glob("*.jsonl"))
    if not paths:
        raise FileNotFoundError(f"search_questions: no chunk files in {chunk_dir}")
    return tuple(sorted(issue_from_path(path, ".jsonl").slug for path in paths))


def extracted_pages(chunk_dir: Path) -> frozenset[tuple[int, int]]:
    """
    The (year, printed page) pairs some chunk cites. `issue_pages` start pages can sit
    several pages off the printed headers, and a page with no printed number can't be
    cited, so the chunks decide which pages a question can be scored on.

    @raises JsonlFieldError: a chunk lacks an integer `year`, a string `page_source`, or
        holds a `printed_page` that is not an integer.
    """
    pages: set[tuple[int, int]] = set()
    for path in sorted(chunk_dir.glob("*.jsonl")):
        for line, row in read_rows(path):
            page = optional_field(path, line, row, "printed_page", int)
            if page is not None and field(path, line, row, "page_source", str) != PageSource.NONE:
                pages.add((field(path, line, row, "year", int), page))
    return frozenset(pages)


def is_extracted(question: Question, pages: frozenset[tuple[int, int]]) -> bool:
    return all((question.year, page) in pages for page in question.pages)


def sample(questions: Iterable[Question], per_stratum: int, seed: int) -> tuple[Question, ...]:
    """Up to `per_stratum` questions per (kind, decade), chosen at random with `seed`."""
    strata: defaultdict[tuple[QuestionKind, int], list[Question]] = defaultdict(list)
    for question in questions:
        strata[(question.kind, question.decade)].append(question)
    rng = random.Random(seed)
    return tuple(
        question
        for key in sorted(strata)
        for question in rng.sample(strata[key], min(per_stratum, len(strata[key])))
    )


def build_set(
    reference_dir: Path,
    dictionary: NameDictionary,
    chunk_dir: Path,
    per_stratum: int,
    seed: int,
) -> QuestionSet:
    """
    @raises FileNotFoundError: the chunk folder holds no chunk files.
    @raises JsonlFieldError: a reference row or chunk lacks a field or holds the wrong type.
    @raises CuratedNameError: the curated names file is malformed.
    """
    issues = extracted_issues(chunk_dir)
    pages = extracted_pages(chunk_dir)
    kept: list[Question] = []
    dropped: Counter[QuestionKind] = Counter()
    for question in build_questions(reference_dir, dictionary):
        if is_extracted(question, pages):
            kept.append(question)
        else:
            dropped[question.kind] += 1
    return QuestionSet(
        issues=issues,
        seed=seed,
        per_stratum=per_stratum,
        dropped={kind: dropped[kind] for kind in QuestionKind},
        questions=sample(kept, per_stratum, seed),
    )


def write_set(path: Path, questions: QuestionSet) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "issues": list(questions.issues),
        "seed": questions.seed,
        "per_stratum": questions.per_stratum,
        "dropped": {kind.value: n for kind, n in questions.dropped.items()},
        "questions": [_question_json(q) for q in questions.questions],
    }
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8")


def _question_json(question: Question) -> Row:
    return {**asdict(question), "kind": question.kind.value, "pages": list(question.pages)}


def read_set(path: Path) -> QuestionSet:
    """@raises QuestionSetFileError: the file does not hold a question set."""
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        return QuestionSet(
            issues=tuple(body["issues"]),
            seed=int(body["seed"]),
            per_stratum=int(body["per_stratum"]),
            dropped={QuestionKind(kind): int(n) for kind, n in body["dropped"].items()},
            questions=tuple(
                Question(
                    kind=QuestionKind(q["kind"]),
                    query=q["query"],
                    year=int(q["year"]),
                    pages=tuple(int(page) for page in q["pages"]),
                    sources=tuple(q["sources"]),
                )
                for q in body["questions"]
            ),
        )
    except (KeyError, TypeError, ValueError) as err:
        raise QuestionSetFileError(path) from err


def load_or_build(
    path: Path,
    reference_dir: Path,
    dictionary_of: Callable[[], NameDictionary],
    chunk_dir: Path,
    per_stratum: int,
    seed: int,
    *,
    is_regenerate: bool,
) -> tuple[QuestionSet, bool]:
    """
    The set at `path` when it was built from the same chunk files, seed, and sample
    size, otherwise a new set written to `path`. Chunk files are compared by name.

    @param dictionary_of: loads the name dictionary, only when the set is built.
    @returns the set, and whether it was built.
    @raises QuestionSetFileError: the file at `path` does not hold a question set.
    """
    if path.exists() and not is_regenerate:
        stored = read_set(path)
        wanted = (extracted_issues(chunk_dir), seed, per_stratum)
        if (stored.issues, stored.seed, stored.per_stratum) == wanted:
            return stored, False
    built = build_set(reference_dir, dictionary_of(), chunk_dir, per_stratum, seed)
    write_set(path, built)
    return built, True
