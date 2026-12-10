"""Score search against the pages the species index names: hit@1, hit@10, recall@10,
and MRR@10 per question kind, journal, and held-out or tuning years."""

import argparse
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from loon_graphrag.embed import SentenceTransformerEmbedder
from loon_graphrag.index import DEFAULT_ALIAS, DEFAULT_URL, indexed_model
from loon_graphrag.issue import FLICKER, LOON, Publication, journal_name
from loon_graphrag.pages import PageSource
from loon_graphrag.search import DEFAULT_SIZE, DocumentKind, SearchFilters, SearchResult, search
from loon_graphrag.search_questions import (
    DEFAULT_PER_STRATUM,
    DEFAULT_SEED,
    Question,
    QuestionKind,
    QuestionSet,
    load_or_build,
)
from loon_graphrag.species_names import NameDictionary, load_names, normalize
from loon_graphrag.tagging import (
    DEFAULT_CHUNK_DIR,
    DEFAULT_REFERENCE_DIR,
    DEFAULT_SETTINGS,
    load_settings,
)

logger = logging.getLogger(__name__)

DEFAULT_EVAL_DIR = Path("data/eval")
QUESTIONS_FILE = "questions.json"
RUNS_DIR = "runs"
TOP = DEFAULT_SIZE
# The species index the questions come from lists journal pages only, so scores stay on
# page chunks unless a run asks for accounts too.
JOURNAL_ONLY = SearchFilters(publication=Publication.JOURNAL, kind=DocumentKind.PAGE)
WITH_ACCOUNTS = SearchFilters(publication=Publication.JOURNAL)
METRICS = ("hit_at_1", "hit_at_10", "recall_at_10", "mrr_at_10")
PROGRESS_EVERY = 100
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

type Searcher = Callable[[str], Sequence[SearchResult]]
type TaxaOf = Callable[[str], frozenset[str]]
"""The species a bird name resolves to; none for a name that resolves to no species."""


@dataclass(frozen=True)
class RankedPage:
    """
    One distinct page in a result list. A chunk with no printed page has no page to
    cite, so `page` is None and it can never be correct. An account cites its report's
    pages, `page` to `last_page`, and `taxa` are the species it is about.
    """

    volume: int
    page: int | None
    source: PageSource
    last_page: int | None = None
    taxa: frozenset[str] = frozenset()

    def covered(self, volume: int, pages: Set[int], taxa: Set[str]) -> set[int]:
        """
        @param taxa: the species the question asks about; none for a question about an
            article or a whole report.
        @returns the question's pages this entry cites. An account cites none when the
            question asks about other species.
        """
        if self.page is None or volume != self.volume:
            return set()
        if self.source is PageSource.REPORT and taxa and not self.taxa & taxa:
            return set()
        return set(range(self.page, (self.last_page or self.page) + 1)) & pages


@dataclass(frozen=True)
class Outcome:
    """
    @param ranked: the first TOP distinct pages search returned, best first.
    @param ranks: 1-based ranks in `ranked` of the relevant pages.
    @param found: the question's pages the ranked entries cite.
    """

    question: Question
    ranked: tuple[RankedPage, ...]
    ranks: tuple[int, ...]
    found: frozenset[int]

    @property
    def recall(self) -> float:
        return len(self.found) / len(self.question.pages)

    @property
    def reciprocal_rank(self) -> float:
        return 1 / self.ranks[0] if self.ranks else 0.0


@dataclass(frozen=True)
class Metrics:
    queries: int
    hit_at_1: float
    hit_at_10: float
    recall_at_10: float
    mrr_at_10: float


@dataclass(frozen=True)
class SourceCount:
    """Ranked pages from one page source, and how many were relevant."""

    pages: int
    relevant: int


@dataclass(frozen=True)
class Run:
    label: str | None
    set_id: str
    tune_years: frozenset[int]
    metrics: Mapping[str, Metrics]
    sources: Mapping[PageSource, SourceCount]


class RunLabelError(ValueError):
    """search_scores: a run label is not a plain file name."""

    def __init__(self, label: str) -> None:
        super().__init__(
            f"search_scores: a label is letters, digits, '.', '_', and '-', got {label!r}"
        )
        self.label = label


class RunExistsError(ValueError):
    """search_scores: a run with this label is already saved."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"search_scores: {path} exists; choose another label or delete it")
        self.path = path


class RunMismatchError(ValueError):
    """search_scores: two runs answered different question sets or split years differently,
    so they don't compare."""

    def __init__(self, label: str, difference: str) -> None:
        super().__init__(f"search_scores: run {label!r} used other {difference}")
        self.label = label
        self.difference = difference


class RunFileError(ValueError):
    """search_scores: a saved run file is not one this module wrote."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"search_scores: {path} is not a saved run")
        self.path = path


def ranked_pages(
    results: Iterable[SearchResult], taxa_of: TaxaOf | None = None
) -> tuple[RankedPage, ...]:
    """
    Results collapsed to distinct pages, so three chunks from one page count once, cut
    to the first TOP. Chunks with no printed page collapse by PDF page. Each account
    stays its own entry, cited by its report's pages, with the species its heading
    resolves to by `taxa_of`.
    """
    pages: dict[tuple[str, int | str], RankedPage] = {}
    for result in results:
        if result.page_source is PageSource.REPORT:
            key = ("account", result.id)
            taxa = taxa_of(result.heading or "") if taxa_of else frozenset()
            page = RankedPage(
                result.volume, result.printed_page, PageSource.REPORT, result.last_page, taxa
            )
        elif result.printed_page is None or result.page_source is PageSource.NONE:
            key = ("pdf", _pdf_page_of(result.id))
            page = RankedPage(result.volume, None, PageSource.NONE)
        else:
            key = ("printed", f"{result.volume}-p{result.printed_page}")
            page = RankedPage(result.volume, result.printed_page, result.page_source)
        pages.setdefault(key, page)
    return tuple(pages.values())[:TOP]


def _pdf_page_of(chunk_id: str) -> str:
    """`1934-2-p5-0` is on `1934-2-p5`: the chunk ID is its file, PDF page, and position."""
    return chunk_id.rpartition("-")[0]


def outcome(
    question: Question, results: Iterable[SearchResult], taxa_of: TaxaOf | None = None
) -> Outcome:
    """
    @param taxa_of: resolves the species an account is about and a question asks about,
        so an account counts only for its own species. Without it, any account counts.
    """
    ranked = ranked_pages(results, taxa_of)
    relevant = set(question.pages)
    names = [row["species"] for row in question.sources if "species" in row]
    taxa = frozenset().union(*map(taxa_of, names)) if taxa_of else frozenset()
    covered = [page.covered(question.volume, relevant, taxa) for page in ranked]
    ranks = tuple(rank for rank, pages in enumerate(covered, start=1) if pages)
    return Outcome(question, ranked, ranks, frozenset().union(*covered))


def name_taxa(dictionary: NameDictionary) -> TaxaOf:
    def taxa_of(name: str) -> frozenset[str]:
        entry = dictionary.names.get(normalize(name))
        return frozenset(entry.species) if entry else frozenset()

    return taxa_of


def metrics(outcomes: Sequence[Outcome]) -> Metrics:
    n = len(outcomes)
    return Metrics(
        queries=n,
        hit_at_1=sum(1 in o.ranks for o in outcomes) / n,
        hit_at_10=sum(bool(o.ranks) for o in outcomes) / n,
        recall_at_10=sum(o.recall for o in outcomes) / n,
        mrr_at_10=sum(o.reciprocal_rank for o in outcomes) / n,
    )


def scopes(tune_years: Set[int]) -> list[tuple[str, Callable[[Question], bool]]]:
    """All questions, held-out and tuning years, each journal, then each kind, each
    kind per journal, and each kind in held-out and in tuning years."""

    def held_out(question: Question) -> bool:
        return question.year not in tune_years

    def in_journal(journal: str) -> Callable[[Question], bool]:
        return lambda q: journal_name(q.year) == journal

    def of_kind(kind: QuestionKind, journal: str | None = None) -> Callable[[Question], bool]:
        return lambda q: q.kind is kind and journal in (None, journal_name(q.year))

    def of_kind_in(kind: QuestionKind, is_held_out: bool) -> Callable[[Question], bool]:
        return lambda q: q.kind is kind and held_out(q) is is_held_out

    return [
        ("all", lambda q: True),
        ("held-out years", held_out),
        ("tuning years", lambda q: not held_out(q)),
        (FLICKER, in_journal(FLICKER)),
        (LOON, in_journal(LOON)),
        *(
            (label, keep)
            for kind in QuestionKind
            for label, keep in (
                (kind.value, of_kind(kind)),
                (f"{kind.value} / {FLICKER}", of_kind(kind, FLICKER)),
                (f"{kind.value} / {LOON}", of_kind(kind, LOON)),
                (f"{kind.value} / held-out years", of_kind_in(kind, True)),
                (f"{kind.value} / tuning years", of_kind_in(kind, False)),
            )
        ),
    ]


def score_run(
    outcomes: Sequence[Outcome], set_id: str, tune_years: Set[int], label: str | None
) -> Run:
    by_scope = {
        name: metrics(kept)
        for name, keep in scopes(tune_years)
        if (kept := [o for o in outcomes if keep(o.question)])
    }
    return Run(label, set_id, frozenset(tune_years), by_scope, source_counts(outcomes))


def source_counts(outcomes: Iterable[Outcome]) -> dict[PageSource, SourceCount]:
    """
    Ranked pages per page source. An inferred page can be off by one, so its share of
    relevant pages beside the header pages' shows how far to trust it.
    """
    pages = {source: 0 for source in PageSource}
    relevant = {source: 0 for source in PageSource}
    for o in outcomes:
        for rank, page in enumerate(o.ranked, start=1):
            pages[page.source] += 1
            relevant[page.source] += rank in o.ranks
    return {source: SourceCount(pages[source], relevant[source]) for source in PageSource}


def run_questions(
    questions: Sequence[Question], searcher: Searcher, taxa_of: TaxaOf | None = None
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for n, question in enumerate(questions, start=1):
        outcomes.append(outcome(question, searcher(question.query), taxa_of))
        if n % PROGRESS_EVERY == 0:
            logger.info("Searched %d of %d questions.", n, len(questions))
    return outcomes


def report(run: Run, earlier: Run | None = None) -> list[str]:
    """Each scope's metrics, and with `earlier`, each metric's change since it."""
    header = f"{'scope':<34} {'queries':>7}  " + "  ".join(f"{m:>16}" for m in METRICS)
    lines = [header]
    for name, now in run.metrics.items():
        before = earlier.metrics.get(name) if earlier else None
        cells = "  ".join(_cell(now, before, m) for m in METRICS)
        lines.append(f"{name:<34} {now.queries:>7}  {cells}")
    lines.append("")
    lines.append(f"{'page source':<12} {'pages':>7} {'relevant':>8} {'share':>6}")
    for source, count in run.sources.items():
        share = f"{count.relevant / count.pages:.3f}" if count.pages else "-"
        lines.append(f"{source.value:<12} {count.pages:>7} {count.relevant:>8} {share:>6}")
    return lines


def _cell(now: Metrics, before: Metrics | None, name: str) -> str:
    value = getattr(now, name)
    if before is None:
        return f"{value:>16.3f}"
    return f"{value:.3f} ({value - getattr(before, name):+.3f})".rjust(16)


def set_notes(questions: QuestionSet, is_built: bool) -> list[str]:
    dropped = ", ".join(f"{kind.value} {n}" for kind, n in questions.dropped.items())
    origin = "built" if is_built else "reused"
    return [
        f"Question set {questions.set_id} ({origin}): {len(questions.questions)} questions "
        f"from {len(questions.issues)} extracted issues, seed {questions.seed}, "
        f"up to {questions.per_stratum} per kind and decade.",
        f"Left out with a page no chunk cites: {dropped}.",
    ]


def run_path(runs_dir: Path, label: str) -> Path:
    """@raises RunLabelError: the label is not a plain file name."""
    if not _LABEL.fullmatch(label):
        raise RunLabelError(label)
    return runs_dir / f"{label}.json"


def save_run(path: Path, run: Run, outcomes: Sequence[Outcome], index: str) -> None:
    """@raises RunExistsError: a run is already saved at `path`."""
    body = {
        "label": run.label,
        "question_set": run.set_id,
        "tune_years": sorted(run.tune_years),
        "index": index,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "metrics": {name: asdict(m) for name, m in run.metrics.items()},
        "sources": {source.value: asdict(c) for source, c in run.sources.items()},
        "results": [
            {
                "query": o.question.query,
                "ranks": list(o.ranks),
                "pages": [[p.volume, p.page, p.source.value, p.last_page] for p in o.ranked],
            }
            for o in outcomes
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(json.dumps(body, indent=1) + "\n")
    except FileExistsError as err:
        raise RunExistsError(path) from err


def read_run(path: Path) -> Run:
    """
    @raises FileNotFoundError: no run is saved at `path`.
    @raises RunFileError: the file does not hold a saved run.
    """
    text = path.read_text(encoding="utf-8")
    try:
        body = json.loads(text)
        return Run(
            label=body["label"],
            set_id=body["question_set"],
            tune_years=frozenset(int(year) for year in body["tune_years"]),
            metrics={name: Metrics(**m) for name, m in body["metrics"].items()},
            sources={PageSource(s): SourceCount(**c) for s, c in body["sources"].items()},
        )
    except (KeyError, TypeError, ValueError) as err:
        raise RunFileError(path) from err


def check_comparable(set_id: str, tune_years: Set[int], earlier: Run) -> None:
    """
    @raises RunMismatchError: the earlier run answered another question set, or held out
        other years.
    """
    if set_id != earlier.set_id:
        raise RunMismatchError(earlier.label or "", "questions")
    if tune_years != earlier.tune_years:
        raise RunMismatchError(earlier.label or "", "tuning years")


def main(argv: Sequence[str] | None = None) -> None:
    from opensearchpy import OpenSearch

    parser = argparse.ArgumentParser(
        prog="loon-search-score",
        description="Score search against the pages the species index names.",
    )
    parser.add_argument("chunk_dir", type=Path, nargs="?", default=DEFAULT_CHUNK_DIR)
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS, help="for tuning years")
    parser.add_argument("--eval-dir", type=Path, default=DEFAULT_EVAL_DIR)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--per-stratum",
        type=int,
        default=DEFAULT_PER_STRATUM,
        help="questions per kind and decade",
    )
    parser.add_argument("--regenerate", action="store_true", help="build the question set again")
    parser.add_argument("--label", help="save this run under a label")
    parser.add_argument("--compare", metavar="LABEL", help="compare with a saved run")
    parser.add_argument(
        "--accounts",
        action="store_true",
        help="rank seasonal report species accounts too; an account is correct when its "
        "report's pages hold a relevant page and it is about the question's species",
    )
    parser.add_argument("--url", default=DEFAULT_URL, help="OpenSearch URL")
    parser.add_argument("--index", default=DEFAULT_ALIAS, help="index alias")
    args = parser.parse_args(argv)
    if args.per_stratum < 1:
        parser.error("--per-stratum must be at least 1")
    runs_dir = args.eval_dir / RUNS_DIR
    try:
        save_to = run_path(runs_dir, args.label) if args.label else None
        earlier = read_run(run_path(runs_dir, args.compare)) if args.compare else None
    except (RunLabelError, RunFileError, FileNotFoundError) as err:
        parser.error(str(err))
    if save_to is not None and save_to.exists():
        parser.error(str(RunExistsError(save_to)))
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for chatty in ("opensearch", "httpx"):
        logging.getLogger(chatty).setLevel(logging.WARNING)
    questions, is_built = load_or_build(
        args.eval_dir / QUESTIONS_FILE,
        args.reference,
        lambda: load_names(args.reference),
        args.chunk_dir,
        args.per_stratum,
        args.seed,
        is_regenerate=args.regenerate,
    )
    for line in set_notes(questions, is_built):
        logger.info("%s", line)
    tune_years = load_settings(args.settings).tune_years
    if earlier is not None:
        try:
            check_comparable(questions.set_id, tune_years, earlier)
        except RunMismatchError as err:
            parser.error(str(err))
    client = OpenSearch(hosts=[args.url], timeout=60)
    embedder = SentenceTransformerEmbedder(indexed_model(client, args.index))
    filters = WITH_ACCOUNTS if args.accounts else JOURNAL_ONLY
    taxa_of = name_taxa(load_names(args.reference)) if args.accounts else None
    outcomes = run_questions(
        questions.questions,
        lambda query: search(client, embedder, query, filters, alias=args.index, size=TOP),
        taxa_of,
    )
    run = score_run(outcomes, questions.set_id, tune_years, args.label)
    for line in report(run, earlier):
        logger.info("%s", line)
    if save_to is not None:
        save_run(save_to, run, outcomes, args.index)
        logger.info("Saved run %s to %s.", args.label, save_to)


if __name__ == "__main__":
    main()
