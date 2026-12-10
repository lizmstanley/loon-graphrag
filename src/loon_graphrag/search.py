"""Hybrid keyword and vector search over the journal and newsletter chunks and the
seasonal report species accounts, with page citations."""

from __future__ import annotations

import argparse
import calendar
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from loon_graphrag.embed import Embedder, SentenceTransformerEmbedder
from loon_graphrag.fetch import year_range
from loon_graphrag.index import (
    ACCOUNT_KIND,
    DEFAULT_ALIAS,
    DEFAULT_URL,
    PUBLICATION_FIELD,
    indexed_model,
    search_pipeline_name,
)
from loon_graphrag.issue import FLICKER, LOON, Publication
from loon_graphrag.pages import PageSource
from loon_graphrag.question_dates import read_dates
from loon_graphrag.sections import Section

if TYPE_CHECKING:
    from opensearchpy import OpenSearch

DEFAULT_SIZE = 10
MAX_SIZE = 100
RANKED_YEAR_BOOST = 3.0
HIGHLIGHT_START = "**"
HIGHLIGHT_END = "**"
FRAGMENT_SEPARATOR = " … "
RESULT_FIELDS = (
    PUBLICATION_FIELD,
    "journal",
    "year",
    "volume",
    "issue",
    "pdf_page",
    "printed_page",
    "page_source",
    "section",
    "heading",
    "report",
    "last_page",
)


class DocumentKind(StrEnum):
    """A page chunk from a PDF, or a seasonal report species account."""

    PAGE = "page"
    ACCOUNT = ACCOUNT_KIND


class SearchQueryError(ValueError):
    """search: the query text is blank."""

    def __init__(self) -> None:
        super().__init__("search: the query is blank")


class SearchSizeError(ValueError):
    """search: the result count is outside 1 to MAX_SIZE."""

    def __init__(self, size: int) -> None:
        super().__init__(f"search: result count must be 1 to {MAX_SIZE}, got {size}")
        self.size = size


class SearchYearsError(ValueError):
    """search: the year range holds no years."""

    def __init__(self, years: range) -> None:
        super().__init__(f"search: the year range is empty: {years.start} to {years.stop - 1}")
        self.years = years


@dataclass(frozen=True)
class SearchFilters:
    years: range | None = None
    journal: str | None = None
    section: Section | None = None
    publication: Publication | None = None
    kind: DocumentKind | None = None


@dataclass(frozen=True)
class SearchResult:
    """
    A newsletter result has no volume, and its `issue` is its month. An account has no
    PDF page; its `report` (`Fall 1984`) is set, and its pages run from its printed
    page to `last_page`.
    """

    id: str
    journal: str
    year: int
    volume: int | None
    issue: int | None
    pdf_page: int | None
    printed_page: int | None
    page_source: PageSource
    section: Section
    heading: str | None
    passage: str
    score: float
    publication: Publication = Publication.JOURNAL
    report: str | None = None
    last_page: int | None = None

    @property
    def citation(self) -> str:
        return format_citation(self)


@dataclass(frozen=True)
class Passage:
    """One chunk's or account's whole text, with the fields its citation needs."""

    id: str
    journal: str
    year: int
    volume: int | None
    issue: int | None
    pdf_page: int | None
    printed_page: int | None
    page_source: PageSource
    section: Section
    heading: str | None
    text: str
    publication: Publication = Publication.JOURNAL
    report: str | None = None
    last_page: int | None = None

    @property
    def citation(self) -> str:
        return format_citation(self)


def format_citation(result: SearchResult | Passage) -> str:
    """
    `*The Loon* Vol. 90, No. 4 (2018), p. 141` or `*Minnesota Birding*, November 2022,
    p. 4`, in Markdown. An account cites its report's pages and season: `*The Loon*
    Vol. 57, No. 1 (1985), pp. 18-40, Fall 1984 seasonal report`. A chunk with no
    printed page number cites its PDF page instead, and a journal chunk with no known
    issue leaves it out.
    """
    if result.report is not None:
        pages = f"pp. {result.printed_page}-{result.last_page}"
        cited = cite(result.journal, result.volume, result.issue, result.year, pages)
        return f"{cited}, {result.report} seasonal report"
    page = f"p. {result.printed_page}" if result.printed_page else f"PDF p. {result.pdf_page}"
    if result.publication is Publication.NEWSLETTER:
        return f"*{result.journal}*, {calendar.month_name[result.issue]} {result.year}, {page}"
    return cite(result.journal, result.volume, result.issue, result.year, page)


def cite(journal: str, volume: int, issue: int | None, year: int, pages: str) -> str:
    """@param pages: as printed after the year, such as `p. 141` or `pp. 45-46`."""
    number = "" if issue is None else f", No. {issue}"
    return f"*{journal}* Vol. {volume}{number} ({year}), {pages}"


def search_body(
    query: str,
    vector: Sequence[float],
    filters: SearchFilters,
    size: int,
    ranked_year: int | None = None,
) -> dict[str, Any]:
    """
    A hybrid query: a fuzzy keyword match on the text and heading, so OCR misreads one
    or two letters off still match, and a k-NN match on the query's embedding. Each
    applies the filters itself, so both lists hold `size` matching chunks to fuse.

    @param ranked_year: keyword matches from this year's volume rank above the rest.
    """
    clauses = _filter_clauses(filters)
    keyword: dict[str, Any] = {
        "bool": {
            "must": {
                "multi_match": {"query": query, "fields": ["text", "heading"], "fuzziness": "AUTO"}
            },
            "filter": clauses,
        }
    }
    if ranked_year is not None:
        keyword["bool"]["should"] = {
            "term": {"year": {"value": ranked_year, "boost": RANKED_YEAR_BOOST}}
        }
    knn: dict[str, Any] = {"vector": list(vector), "k": size}
    if clauses:
        knn["filter"] = {"bool": {"filter": clauses}}
    return {
        "size": size,
        "_source": list(RESULT_FIELDS),
        "query": {"hybrid": {"queries": [keyword, {"knn": {"embedding": knn}}]}},
        "highlight": {
            "pre_tags": [HIGHLIGHT_START],
            "post_tags": [HIGHLIGHT_END],
            "fields": {
                "text": {"fragment_size": 200, "number_of_fragments": 2, "no_match_size": 300}
            },
        },
    }


def _filter_clauses(filters: SearchFilters) -> list[dict[str, Any]]:
    clauses: list[dict[str, Any]] = []
    if filters.years is not None:
        last = filters.years.stop - 1
        clauses.append({"range": {"year": {"gte": filters.years.start, "lte": last}}})
    if filters.journal is not None:
        clauses.append({"term": {"journal": filters.journal}})
    if filters.section is not None:
        clauses.append({"term": {"section": filters.section.value}})
    if filters.publication is Publication.JOURNAL:
        newsletter = {"term": {PUBLICATION_FIELD: Publication.NEWSLETTER.value}}
        clauses.append({"bool": {"must_not": newsletter}})
    elif filters.publication is not None:
        clauses.append({"term": {PUBLICATION_FIELD: filters.publication.value}})
    account = {"term": {"kind": ACCOUNT_KIND}}
    if filters.kind is DocumentKind.ACCOUNT:
        clauses.append(account)
    elif filters.kind is DocumentKind.PAGE:
        clauses.append({"bool": {"must_not": account}})
    return clauses


def result_from_hit(hit: dict[str, Any]) -> SearchResult:
    return SearchResult(
        **_cited_fields(hit),
        passage=FRAGMENT_SEPARATOR.join(hit["highlight"]["text"]),
        score=hit["_score"],
    )


def _cited_fields(hit: dict[str, Any]) -> dict[str, Any]:
    source = hit["_source"]
    return {
        "id": hit["_id"],
        "publication": Publication(source.get(PUBLICATION_FIELD, Publication.JOURNAL)),
        "journal": source["journal"],
        "year": source["year"],
        "volume": source["volume"],
        "issue": source["issue"],
        "pdf_page": source["pdf_page"],
        "printed_page": source["printed_page"],
        "page_source": PageSource(source["page_source"]),
        "section": Section(source["section"]),
        "heading": source["heading"],
        "report": source.get("report"),
        "last_page": source.get("last_page"),
    }


def check_input(query: str, filters: SearchFilters, size: int) -> None:
    """
    @raises SearchQueryError: the query is blank.
    @raises SearchSizeError: `size` is below 1 or above MAX_SIZE.
    @raises SearchYearsError: the filter's year range is empty.
    """
    if not query.strip():
        raise SearchQueryError()
    if not 1 <= size <= MAX_SIZE:
        raise SearchSizeError(size)
    if filters.years is not None and not filters.years:
        raise SearchYearsError(filters.years)


def search(
    client: OpenSearch,
    embedder: Embedder,
    query: str,
    filters: SearchFilters | None = None,
    *,
    alias: str = DEFAULT_ALIAS,
    size: int = DEFAULT_SIZE,
) -> list[SearchResult]:
    """
    Rank chunks by reciprocal rank fusion of keyword and vector results, in the search
    pipeline `loon-index` creates. Years and seasons in the query become filters, as
    `read_dates` reads them, and only the rest of its words are searched. A filter the
    caller passes wins over one read from the query.

    @param embedder: the model the index was built with, as `indexed_model` names it.
    @returns up to `size` results, best first.
    @raises SearchQueryError, SearchSizeError, SearchYearsError: as `check_input`.
    """
    filters = filters or SearchFilters()
    check_input(query, filters, size)
    dates = read_dates(query)
    is_question_years = filters.years is None and dates.years is not None
    filters = replace(
        filters,
        years=dates.years if is_question_years else filters.years,
        section=filters.section or dates.section,
    )
    ranked_year = dates.ranked_year if is_question_years else None
    [vector] = embedder.embed([dates.text])
    response = client.search(
        index=alias,
        body=search_body(dates.text, vector, filters, size, ranked_year),
        search_pipeline=search_pipeline_name(alias),
    )
    return [result_from_hit(hit) for hit in response["hits"]["hits"]]


def page_passages(
    client: OpenSearch,
    volume: int,
    page: int,
    issue: int | None = None,
    *,
    alias: str = DEFAULT_ALIAS,
) -> list[Passage]:
    """
    @param issue: only this issue's page, for a volume that numbers pages per issue.
    @returns every journal chunk whose printed page is `page` in `volume`, in reading
        order. Accounts are left out: they cite their report's first page.
    """
    filters = [{"term": {"volume": volume}}, {"term": {"printed_page": page}}]
    if issue is not None:
        filters.append({"term": {"issue": issue}})
    query = {"bool": {"filter": filters, "must_not": {"term": {"kind": ACCOUNT_KIND}}}}
    return sorted(_passages(client, alias, query), key=_reading_order)


def passage(client: OpenSearch, chunk_id: str, *, alias: str = DEFAULT_ALIAS) -> Passage | None:
    """@returns the chunk with this ID, or None when the index has none."""
    found = _passages(client, alias, {"ids": {"values": [chunk_id]}})
    return found[0] if found else None


def passages_by_id(
    client: OpenSearch, chunk_ids: Sequence[str], *, alias: str = DEFAULT_ALIAS
) -> list[Passage]:
    """@returns the chunks with these IDs that the index holds, up to MAX_SIZE, in no order."""
    return _passages(client, alias, {"ids": {"values": list(chunk_ids)}})


def _passages(client: OpenSearch, alias: str, query: dict[str, Any]) -> list[Passage]:
    body = {"size": MAX_SIZE, "_source": [*RESULT_FIELDS, "text"], "query": query}
    return [passage_from_hit(hit) for hit in client.search(index=alias, body=body)["hits"]["hits"]]


def passage_from_hit(hit: dict[str, Any]) -> Passage:
    return Passage(**_cited_fields(hit), text=hit["_source"]["text"])


def _reading_order(found: Passage) -> tuple[int, str, int]:
    """A chunk ID ends in its position on the PDF page: `2018-4-p12-3`."""
    prefix, _, position = found.id.rpartition("-")
    return found.pdf_page, prefix, int(position)


def format_result(rank: int, result: SearchResult) -> str:
    lines = [f"{rank}. {result.citation} · {result.section}"]
    if result.heading:
        lines.append(f"   {result.heading}")
    lines.append(f"   {result.passage}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> None:
    from opensearchpy import OpenSearch

    parser = argparse.ArgumentParser(
        prog="loon-search", description="Search the indexed journal and newsletter chunks."
    )
    parser.add_argument("query", help="words to search for")
    parser.add_argument("--years", type=year_range, help="a year or range: 1957, 1950-1959")
    parser.add_argument("--journal", choices=[FLICKER, LOON])
    parser.add_argument("--section", type=Section, choices=list(Section))
    parser.add_argument(
        "--publication",
        type=Publication,
        choices=list(Publication),
        help="only the journal or only the newsletter; both by default",
    )
    parser.add_argument(
        "--kind",
        type=DocumentKind,
        choices=list(DocumentKind),
        help="only page chunks or only seasonal report species accounts; both by default",
    )
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE, help="results to show")
    parser.add_argument("--url", default=DEFAULT_URL, help="OpenSearch URL")
    parser.add_argument("--index", default=DEFAULT_ALIAS, help="index alias")
    args = parser.parse_args(argv)
    filters = SearchFilters(
        years=args.years,
        journal=args.journal,
        section=args.section,
        publication=args.publication,
        kind=args.kind,
    )
    try:
        check_input(args.query, filters, args.size)
    except (SearchQueryError, SearchSizeError) as err:
        parser.error(str(err))
    client = OpenSearch(hosts=[args.url], timeout=60)
    embedder = SentenceTransformerEmbedder(indexed_model(client, args.index))
    results = search(client, embedder, args.query, filters, alias=args.index, size=args.size)
    if not results:
        print("No results.")
        return
    print("\n\n".join(format_result(rank, result) for rank, result in enumerate(results, 1)))


if __name__ == "__main__":
    main()
