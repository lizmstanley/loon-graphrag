"""A local Model Context Protocol server over stdio: search the journal and newsletter,
fetch a cited page, and look up a species' names and the species index's articles about
it."""

from __future__ import annotations

import argparse
import logging
import os
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from loon_graphrag import graph, index
from loon_graphrag.embed import EmbedDependencyError, Embedder, SentenceTransformerEmbedder
from loon_graphrag.issue import FIRST_VOLUME_YEAR, Publication
from loon_graphrag.search import (
    DEFAULT_SIZE,
    MAX_SIZE,
    Passage,
    SearchFilters,
    SearchQueryError,
    SearchResult,
    SearchYearsError,
    check_input,
    page_passages,
    passage,
    search,
)
from loon_graphrag.sections import Section
from loon_graphrag.species_graph import (
    DEFAULT_ARTICLES,
    MAX_ARTICLES,
    GraphError,
    IndexedArticle,
    IndexedArticles,
    NameMatch,
    SpeciesGraph,
    SpeciesHistory,
)

if TYPE_CHECKING:
    from opensearchpy import OpenSearch

logger = logging.getLogger(__name__)

SERVER_NAME = "loon-graphrag"
GRAPH_RETRY_SECONDS = 2.0
INSTRUCTIONS = """\
The archive of The Flicker (1929-1963) and The Loon (1964-present), the journal of the
Minnesota Ornithologists' Union, and of Minnesota Birding (2013-present), its newsletter.
Cite every claim with the citation a result carries. Search finds current and historical
bird names alike. Species tools read the bird name graph and the journal's published
species index; they need Neo4j running.\
"""

type Journal = Literal["The Flicker", "The Loon"]


class Archive(Protocol):
    def search(self, query: str, filters: SearchFilters, size: int) -> list[SearchResult]: ...

    def page(self, volume: int, page: int, issue: int | None) -> list[Passage]: ...

    def passage(self, chunk_id: str) -> Passage | None: ...


class Graph(Protocol):
    def match(self, name: str) -> NameMatch: ...

    def history(self, taxa: Sequence[str]) -> list[SpeciesHistory]: ...

    def articles(self, match: NameMatch, limit: int) -> IndexedArticles: ...


class SearchHit(BaseModel):
    citation: str
    chunk_id: str
    publication: str
    journal: str
    year: int
    volume: int | None
    issue: int | None
    printed_page: int | None
    pdf_page: int | None
    section: str
    heading: str | None
    passage: str


class PageText(BaseModel):
    citation: str
    chunk_id: str
    publication: str
    journal: str
    year: int
    volume: int | None
    issue: int | None
    printed_page: int | None
    pdf_page: int | None
    section: str
    heading: str | None
    text: str


class Name(BaseModel):
    name: str
    kind: str


class Species(BaseModel):
    name: str
    scientific_name: str
    category: str
    family: str
    family_scientific_name: str
    order: str
    other_names: list[Name]


class Article(BaseModel):
    citation: str
    headline: str
    journal: str
    year: int
    volume: int
    issue: int
    first_page: int
    last_page: int
    indexed_under: list[str]
    index_types: list[str]


class SpeciesArticles(BaseModel):
    species: list[str]
    total: int
    articles: list[Article]


class OpenSearchArchive:
    """Loads the embedding model on the first search, so the server starts quickly."""

    def __init__(self, client: OpenSearch, alias: str) -> None:
        self._client = client
        self._alias = alias
        self._embedder: Embedder | None = None
        self._lock = threading.Lock()

    def search(self, query: str, filters: SearchFilters, size: int) -> list[SearchResult]:
        check_input(query, filters, size)
        return search(self._client, self._model(), query, filters, alias=self._alias, size=size)

    def page(self, volume: int, page: int, issue: int | None) -> list[Passage]:
        return page_passages(self._client, volume, page, issue, alias=self._alias)

    def passage(self, chunk_id: str) -> Passage | None:
        return passage(self._client, chunk_id, alias=self._alias)

    def _model(self) -> Embedder:
        with self._lock:
            if self._embedder is None:
                model = index.indexed_model(self._client, self._alias)
                self._embedder = SentenceTransformerEmbedder(model)
            return self._embedder


def create_server(archive: Archive, species_graph: Graph) -> MCPServer:
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)

    @server.tool()
    def search_journal(
        query: Annotated[str, Field(description="words or a question to search for")],
        first_year: Annotated[int | None, Field(ge=FIRST_VOLUME_YEAR)] = None,
        last_year: Annotated[int | None, Field(ge=FIRST_VOLUME_YEAR)] = None,
        journal: Journal | None = None,
        section: Section | None = None,
        publication: Publication | None = None,
        size: Annotated[int, Field(ge=1, le=MAX_SIZE)] = DEFAULT_SIZE,
    ) -> list[SearchHit]:
        """
        Search the journal's and the newsletter's text by keyword and meaning together,
        best match first; `publication` limits it to one. Each hit carries its citation
        and up to two passages, matched words in **bold**. A newsletter hit has no
        volume, and its issue is its month.
        """
        filters = SearchFilters(_years(first_year, last_year), journal, section, publication)
        try:
            results = archive.search(query, filters, size)
        except (SearchQueryError, SearchYearsError, EmbedDependencyError) as err:
            raise ToolError(str(err)) from err
        return [_hit(result) for result in results]

    @server.tool()
    def get_page(
        volume: Annotated[int | None, Field(ge=1)] = None,
        page: Annotated[int | None, Field(ge=1, description="printed page number")] = None,
        issue: Annotated[int | None, Field(ge=1, description="issue number, if cited")] = None,
        chunk_id: Annotated[str | None, Field(min_length=1)] = None,
    ) -> list[PageText]:
        """
        The whole text of a cited journal page, by volume and printed page, in reading
        order; or of one passage, journal or newsletter, by the chunk_id a search hit
        carries. A few volumes number pages from 1 in each issue, so give the issue to
        get only its page.
        """
        if chunk_id is not None and volume is None and page is None and issue is None:
            found = archive.passage(chunk_id)
            if found is None:
                raise ToolError(f"archive: no passage has the chunk_id {chunk_id!r}")
            return [_page_text(found)]
        if chunk_id is not None or volume is None or page is None:
            raise ToolError("archive: give a volume and a page, or a chunk_id alone")
        passages = archive.page(volume, page, issue)
        if not passages:
            raise ToolError(f"archive: no text for Vol. {volume}, p. {page}")
        return [_page_text(found) for found in passages]

    @server.tool()
    def species_history(
        name: Annotated[str, Field(min_length=1, description="a current or historical name")],
    ) -> list[Species]:
        """
        A bird's current name, scientific name, family, and every other name it has
        had, each with its kind: renamed, split, lumped, misspelling, historical, and
        more. An old name that split returns each species it became.
        """
        match = _match(species_graph, name)
        if not match.taxa:
            raise ToolError(f"species graph: {name!r} names no single species, such as a group")
        return [_species(found) for found in _graph_call(species_graph.history, match.taxa)]

    @server.tool()
    def species_index_articles(
        name: Annotated[str, Field(min_length=1, description="a current or historical name")],
        limit: Annotated[int, Field(ge=1, le=MAX_ARTICLES)] = DEFAULT_ARTICLES,
    ) -> SpeciesArticles:
        """
        The articles the journal's published species index lists under any name of a
        bird, oldest first. This reads the printed index, not the journal text. A name
        that is no single species, such as "Hummingbird sp.", lists its own articles.
        """
        match = _match(species_graph, name)
        found = _graph_call(species_graph.articles, match, limit)
        return SpeciesArticles(
            species=list(match.taxa),
            total=found.total,
            articles=[_article(article) for article in found.articles],
        )

    return server


def _years(first: int | None, last: int | None) -> range | None:
    if first is None and last is None:
        return None
    start = FIRST_VOLUME_YEAR if first is None else first
    end = datetime.now(UTC).year if last is None else last
    return range(start, end + 1)


def _match(species_graph: Graph, name: str) -> NameMatch:
    match = _graph_call(species_graph.match, name)
    if not match.names:
        raise ToolError(f"species graph: no bird name matches {name!r}")
    return match


def _graph_call[**P, R](call: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    try:
        return call(*args, **kwargs)
    except GraphError as err:
        raise ToolError(f"{err}. Species tools need Neo4j; search and pages still work.") from err


def _hit(result: SearchResult) -> SearchHit:
    return SearchHit(
        citation=result.citation,
        chunk_id=result.id,
        publication=result.publication.value,
        journal=result.journal,
        year=result.year,
        volume=result.volume,
        issue=result.issue,
        printed_page=result.printed_page,
        pdf_page=result.pdf_page,
        section=result.section.value,
        heading=result.heading,
        passage=result.passage,
    )


def _page_text(found: Passage) -> PageText:
    return PageText(
        citation=found.citation,
        chunk_id=found.id,
        publication=found.publication.value,
        journal=found.journal,
        year=found.year,
        volume=found.volume,
        issue=found.issue,
        printed_page=found.printed_page,
        pdf_page=found.pdf_page,
        section=found.section.value,
        heading=found.heading,
        text=found.text,
    )


def _species(found: SpeciesHistory) -> Species:
    return Species(
        name=found.name,
        scientific_name=found.sci_name,
        category=found.category,
        family=found.family,
        family_scientific_name=found.family_sci_name,
        order=found.order,
        other_names=[Name(name=n.name, kind=n.kind) for n in found.other_names],
    )


def _article(article: IndexedArticle) -> Article:
    return Article(
        citation=article.citation,
        headline=article.headline,
        journal=article.journal,
        year=article.year,
        volume=article.volume,
        issue=article.issue,
        first_page=article.first_page,
        last_page=article.last_page,
        indexed_under=list(article.names),
        index_types=list(article.index_types),
    )


def main(argv: Sequence[str] | None = None) -> None:
    from neo4j import GraphDatabase
    from opensearchpy import OpenSearch

    parser = argparse.ArgumentParser(
        prog="loon-mcp", description="Serve the journal archive to an MCP client over stdio."
    )
    parser.add_argument("--url", default=index.DEFAULT_URL, help="OpenSearch URL")
    parser.add_argument("--index", default=index.DEFAULT_ALIAS, help="index alias")
    parser.add_argument("--neo4j-url", default=graph.DEFAULT_URL, help="Neo4j URL")
    parser.add_argument("--neo4j-user", default=graph.DEFAULT_USER)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("opensearch").setLevel(logging.WARNING)
    archive = OpenSearchArchive(OpenSearch(hosts=[args.url], timeout=60), args.index)
    password = os.environ.get(graph.PASSWORD_ENV, graph.DEFAULT_PASSWORD)
    with GraphDatabase.driver(
        args.neo4j_url,
        auth=(args.neo4j_user, password),
        # A closed port otherwise retries for 30 seconds before the tool can answer.
        max_transaction_retry_time=GRAPH_RETRY_SECONDS,
    ) as driver:
        create_server(archive, SpeciesGraph(driver)).run("stdio")


if __name__ == "__main__":
    main()
