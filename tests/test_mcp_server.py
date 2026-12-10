"""Each tool through an in-process MCP client, against a fake archive and graph."""

import asyncio
from dataclasses import dataclass, field

import pytest

pytest.importorskip("mcp")

from mcp import Client  # noqa: E402

from loon_graphrag.issue import Publication  # noqa: E402
from loon_graphrag.mcp_server import create_server  # noqa: E402
from loon_graphrag.pages import PageSource  # noqa: E402
from loon_graphrag.search import Passage, SearchResult, check_input  # noqa: E402
from loon_graphrag.sections import Section  # noqa: E402
from loon_graphrag.species_graph import (  # noqa: E402
    GraphLoginError,
    GraphUnavailableError,
    IndexedArticle,
    IndexedArticles,
    NameMatch,
    OtherName,
    SpeciesHistory,
)

CITED = {
    "journal": "The Loon",
    "year": 2018,
    "volume": 90,
    "issue": 2,
    "pdf_page": 7,
    "printed_page": 45,
    "page_source": PageSource.HEADER,
    "section": Section.ARTICLE,
    "heading": "Notes of Interest",
}
CITATION = "*The Loon* Vol. 90, No. 2 (2018), p. 45"
GRAY_JAY = NameMatch(("Gray Jay",), ("Canada Jay",))
CANADA_JAY = SpeciesHistory(
    name="Canada Jay",
    sci_name="Perisoreus canadensis",
    category="species",
    family="Jays, Magpies, and Crows",
    family_sci_name="Corvidae",
    order="Passeriformes",
    other_names=(OtherName("Gray Jay", "renamed"),),
)
SAX_ZIM = IndexedArticle(
    headline="Gray Jays at Sax-Zim",
    journal="The Loon",
    year=2018,
    volume=90,
    issue=2,
    first_page=45,
    last_page=46,
    names=("Canada Jay", "Gray Jay"),
    index_types=("N", "NP"),
)


@dataclass
class FakeArchive:
    calls: list[tuple] = field(default_factory=list)
    passages: tuple[Passage, ...] = ()
    results: tuple[SearchResult, ...] = ()

    def search(self, query, filters, size):
        self.calls.append((query, filters, size))
        check_input(query, filters, size)
        if self.results:
            return list(self.results)
        return [SearchResult(id="2018-2-p7-0", **CITED, passage="**Gray** **Jay**", score=0.03)]

    def page(self, volume, page, issue):
        self.calls.append((volume, page, issue))
        return list(self.passages)

    def passage(self, chunk_id):
        self.calls.append((chunk_id,))
        return next((p for p in self.passages if p.id == chunk_id), None)


@dataclass
class FakeGraph:
    error: Exception | None = None
    matches: dict[str, NameMatch] = field(default_factory=lambda: {"gray jay": GRAY_JAY})
    calls: list[tuple] = field(default_factory=list)

    def match(self, name):
        if self.error is not None:
            raise self.error
        return self.matches.get(name.casefold(), NameMatch((), ()))

    def history(self, taxa):
        self.calls.append(("history", tuple(taxa)))
        return [CANADA_JAY]

    def articles(self, match, limit):
        self.calls.append(("articles", match, limit))
        return IndexedArticles(total=3, articles=(SAX_ZIM,))


def call(archive, graph, tool, arguments):
    async def run():
        async with Client(create_server(archive, graph)) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(run())


def passage(chunk_id, text):
    return Passage(id=chunk_id, **CITED, text=text)


def error_text(result):
    assert result.is_error
    [content] = result.content
    return content.text


def test_search_passes_years_journal_section_and_size():
    archive = FakeArchive()
    arguments = {
        "query": "Gray Jay",
        "first_year": 1960,
        "last_year": 1969,
        "journal": "The Loon",
        "section": "article",
        "size": 3,
    }
    result = call(archive, FakeGraph(), "search_journal", arguments)
    [(query, filters, size)] = archive.calls
    assert (query, filters.years, filters.journal, filters.section, size) == (
        "Gray Jay",
        range(1960, 1970),
        "The Loon",
        Section.ARTICLE,
        3,
    )
    [hit] = result.structured_content["result"]
    assert (hit["citation"], hit["chunk_id"], hit["passage"]) == (
        CITATION,
        "2018-2-p7-0",
        "**Gray** **Jay**",
    )


def test_search_limits_to_one_publication_and_returns_newsletter_hits():
    snowy_owl = SearchResult(
        id="minnesota-birding-2022-11-p6-0",
        **{**CITED, "journal": "Minnesota Birding", "year": 2022, "volume": None, "issue": 11},
        passage="a **Snowy Owl**",
        score=0.02,
        publication=Publication.NEWSLETTER,
    )
    archive = FakeArchive(results=(snowy_owl,))
    arguments = {"query": "Snowy Owl", "publication": "newsletter"}
    result = call(archive, FakeGraph(), "search_journal", arguments)
    [(_, filters, _)] = archive.calls
    assert filters.publication is Publication.NEWSLETTER
    [hit] = result.structured_content["result"]
    assert (hit["citation"], hit["publication"], hit["volume"], hit["issue"]) == (
        "*Minnesota Birding*, November 2022, p. 45",
        "newsletter",
        None,
        11,
    )


def test_search_with_only_a_first_year_runs_to_this_year():
    archive = FakeArchive()
    call(archive, FakeGraph(), "search_journal", {"query": "loons", "first_year": 2000})
    [(_, filters, _)] = archive.calls
    assert filters.years.start == 2000
    assert filters.years.stop > 2026


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param({"query": "  "}, "search: the query is blank", id="blank"),
        pytest.param(
            {"query": "loons", "first_year": 1990, "last_year": 1980},
            "search: the year range is empty",
            id="years-reversed",
        ),
    ],
)
def test_search_reports_bad_input(arguments, message):
    assert message in error_text(call(FakeArchive(), FakeGraph(), "search_journal", arguments))


def test_page_returns_every_passage_with_its_citation_in_order():
    archive = FakeArchive(
        passages=(passage("2018-2-p7-0", "First"), passage("2018-2-p7-1", "Next"))
    )
    result = call(archive, FakeGraph(), "get_page", {"volume": 90, "page": 45})
    assert archive.calls == [(90, 45, None)]
    rows = result.structured_content["result"]
    assert [(row["citation"], row["text"]) for row in rows] == [
        (CITATION, "First"),
        (CITATION, "Next"),
    ]


def test_page_passes_the_issue_when_given():
    archive = FakeArchive(passages=(passage("2018-2-p7-0", "First"),))
    call(archive, FakeGraph(), "get_page", {"volume": 90, "page": 45, "issue": 2})
    assert archive.calls == [(90, 45, 2)]


def test_page_by_chunk_id_returns_that_passage():
    archive = FakeArchive(
        passages=(passage("2018-2-p7-0", "First"), passage("2018-2-p7-1", "Next"))
    )
    result = call(archive, FakeGraph(), "get_page", {"chunk_id": "2018-2-p7-1"})
    [row] = result.structured_content["result"]
    assert row["text"] == "Next"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param({}, "give a volume and a page, or a chunk_id alone", id="nothing"),
        pytest.param({"volume": 90}, "give a volume and a page", id="volume-only"),
        pytest.param(
            {"volume": 90, "page": 45, "chunk_id": "2018-2-p7-0"},
            "or a chunk_id alone",
            id="both",
        ),
        pytest.param({"issue": 2, "chunk_id": "2018-2-p7-0"}, "or a chunk_id alone", id="issue"),
        pytest.param({"volume": 90, "page": 999}, "no text for Vol. 90, p. 999", id="no-page"),
        pytest.param({"chunk_id": "nope"}, "no passage has the chunk_id 'nope'", id="no-chunk"),
    ],
)
def test_page_reports_what_it_cannot_find(arguments, message):
    assert message in error_text(call(FakeArchive(), FakeGraph(), "get_page", arguments))


def test_history_of_an_old_name_is_its_current_species():
    graph = FakeGraph()
    result = call(FakeArchive(), graph, "species_history", {"name": "Gray Jay"})
    assert graph.calls == [("history", ("Canada Jay",))]
    [species] = result.structured_content["result"]
    assert (species["name"], species["family_scientific_name"]) == ("Canada Jay", "Corvidae")
    assert species["other_names"] == [{"name": "Gray Jay", "kind": "renamed"}]


def test_species_tools_report_an_unknown_name():
    graph = FakeGraph(matches={})
    for tool in ("species_history", "species_index_articles"):
        text = error_text(call(FakeArchive(), graph, tool, {"name": "Gray Jay"}))
        assert "no bird name matches 'Gray Jay'" in text
    assert graph.calls == []


def test_history_reports_a_name_of_no_single_species():
    graph = FakeGraph(matches={"hummingbird sp.": NameMatch(("Hummingbird sp.",), ())})
    result = call(FakeArchive(), graph, "species_history", {"name": "Hummingbird sp."})
    assert "names no single species" in error_text(result)
    assert graph.calls == []


def test_articles_of_a_name_of_no_single_species_are_its_own():
    unresolved = NameMatch(("Hummingbird sp.",), ())
    graph = FakeGraph(matches={"hummingbird sp.": unresolved})
    arguments = {"name": "Hummingbird sp."}
    result = call(FakeArchive(), graph, "species_index_articles", arguments)
    assert graph.calls == [("articles", unresolved, 50)]
    assert result.structured_content["species"] == []


def test_articles_carry_citations_and_the_full_count():
    graph = FakeGraph()
    arguments = {"name": "Gray Jay", "limit": 1}
    result = call(FakeArchive(), graph, "species_index_articles", arguments)
    assert graph.calls == [("articles", GRAY_JAY, 1)]
    found = result.structured_content
    assert (found["species"], found["total"]) == (["Canada Jay"], 3)
    [article] = found["articles"]
    assert article["citation"] == "*The Loon* Vol. 90, No. 2 (2018), pp. 45-46"
    assert article["indexed_under"] == ["Canada Jay", "Gray Jay"]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(GraphUnavailableError(), "Neo4j is unreachable", id="down"),
        pytest.param(GraphLoginError(), "check NEO4J_PASSWORD", id="login"),
    ],
)
def test_when_the_graph_fails_species_tools_say_why_and_search_still_works(error, message):
    archive = FakeArchive(passages=(passage("2018-2-p7-0", "First"),))
    graph = FakeGraph(error=error)
    for tool in ("species_history", "species_index_articles"):
        text = error_text(call(archive, graph, tool, {"name": "Gray Jay"}))
        assert message in text
    assert not call(archive, graph, "search_journal", {"query": "Gray Jay"}).is_error
    assert not call(archive, graph, "get_page", {"volume": 90, "page": 45}).is_error
