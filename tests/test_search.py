import pytest

from loon_graphrag.issue import Publication
from loon_graphrag.pages import PageSource
from loon_graphrag.search import (
    MAX_SIZE,
    RANKED_YEAR_BOOST,
    DocumentKind,
    SearchFilters,
    SearchQueryError,
    SearchResult,
    SearchSizeError,
    SearchYearsError,
    format_citation,
    main,
    page_passages,
    result_from_hit,
    search,
    search_body,
)
from loon_graphrag.sections import Section

VECTOR = [0.6, 0.8]


def subqueries(body):
    keyword, knn = body["query"]["hybrid"]["queries"]
    return keyword["bool"], knn["knn"]["embedding"]


def result(**fields):
    defaults = {
        "id": "2018-4-p12-0",
        "journal": "The Loon",
        "year": 2018,
        "volume": 90,
        "issue": 4,
        "pdf_page": 12,
        "printed_page": 141,
        "page_source": PageSource.HEADER,
        "section": Section.ARTICLE,
        "heading": "Notes of Interest",
        "passage": "A Roseate Spoonbill",
        "score": 0.03,
    }
    return SearchResult(**{**defaults, **fields})


def test_keyword_match_is_fuzzy_on_text_and_heading():
    keyword, _ = subqueries(search_body("Rosate Spoonbil", VECTOR, SearchFilters(), 10))
    match = keyword["must"]["multi_match"]
    assert match == {
        "query": "Rosate Spoonbil",
        "fields": ["text", "heading"],
        "fuzziness": "AUTO",
    }


def test_knn_takes_the_query_vector_and_result_count():
    _, knn = subqueries(search_body("loons", VECTOR, SearchFilters(), 7))
    assert knn == {"vector": VECTOR, "k": 7}


def test_filters_apply_to_both_keyword_and_vector_results():
    filters = SearchFilters(years=range(1950, 1960), journal="The Flicker", section=Section.ARTICLE)
    keyword, knn = subqueries(search_body("loons", VECTOR, filters, 10))
    expected = [
        {"range": {"year": {"gte": 1950, "lte": 1959}}},
        {"term": {"journal": "The Flicker"}},
        {"term": {"section": "article"}},
    ]
    assert keyword["filter"] == expected
    assert knn["filter"] == {"bool": {"filter": expected}}


@pytest.mark.parametrize(
    ("publication", "clause"),
    [
        pytest.param(
            Publication.JOURNAL,
            {"bool": {"must_not": {"term": {"publication": "newsletter"}}}},
            id="journal-includes-documents-with-no-publication",
        ),
        pytest.param(
            Publication.NEWSLETTER, {"term": {"publication": "newsletter"}}, id="newsletter"
        ),
    ],
)
def test_publication_filter(publication, clause):
    filters = SearchFilters(publication=publication)
    keyword, knn = subqueries(search_body("loons", VECTOR, filters, 10))
    assert keyword["filter"] == [clause]
    assert knn["filter"] == {"bool": {"filter": [clause]}}


@pytest.mark.parametrize(
    ("kind", "clause"),
    [
        pytest.param(DocumentKind.ACCOUNT, {"term": {"kind": "account"}}, id="accounts"),
        pytest.param(
            DocumentKind.PAGE,
            {"bool": {"must_not": {"term": {"kind": "account"}}}},
            id="pages-are-every-chunk-kind",
        ),
    ],
)
def test_kind_filter(kind, clause):
    keyword, knn = subqueries(search_body("loons", VECTOR, SearchFilters(kind=kind), 10))
    assert keyword["filter"] == [clause]
    assert knn["filter"] == {"bool": {"filter": [clause]}}


def test_no_publication_filter_searches_both():
    keyword, knn = subqueries(search_body("loons", VECTOR, SearchFilters(), 10))
    assert keyword["filter"] == []
    assert "filter" not in knn


def test_one_year_filters_to_that_year():
    keyword, _ = subqueries(
        search_body("loons", VECTOR, SearchFilters(years=range(1957, 1958)), 10)
    )
    assert keyword["filter"] == [{"range": {"year": {"gte": 1957, "lte": 1957}}}]


def test_ranked_year_scores_its_keyword_matches_higher():
    keyword, _ = subqueries(search_body("loons", VECTOR, SearchFilters(), 10, ranked_year=1990))
    assert keyword["should"] == {"term": {"year": {"value": 1990, "boost": RANKED_YEAR_BOOST}}}
    assert "should" not in subqueries(search_body("loons", VECTOR, SearchFilters(), 10))[0]


def test_highlights_text_and_returns_a_passage_when_no_term_matches():
    highlight = search_body("loons", VECTOR, SearchFilters(), 10)["highlight"]
    assert highlight["pre_tags"] == highlight["post_tags"] == ["**"]
    assert highlight["fields"]["text"]["no_match_size"] > 0


def test_citation_names_journal_volume_issue_year_and_printed_page():
    assert format_citation(result()) == "*The Loon* Vol. 90, No. 4 (2018), p. 141"


def test_citation_without_a_printed_page_cites_the_pdf_page():
    cited = format_citation(
        result(journal="The Flicker", year=1957, volume=29, issue=3, printed_page=None, pdf_page=5)
    )
    assert cited == "*The Flicker* Vol. 29, No. 3 (1957), PDF p. 5"


@pytest.mark.parametrize(
    ("printed_page", "page"),
    [pytest.param(4, "p. 4", id="printed"), pytest.param(None, "PDF p. 6", id="pdf-page")],
)
def test_newsletter_citation_names_title_month_year_and_page(printed_page, page):
    newsletter = result(
        id="minnesota-birding-2022-11-p6-0",
        publication=Publication.NEWSLETTER,
        journal="Minnesota Birding",
        year=2022,
        volume=None,
        issue=11,
        pdf_page=6,
        printed_page=printed_page,
    )
    assert format_citation(newsletter) == f"*Minnesota Birding*, November 2022, {page}"


def test_account_citation_names_the_report_pages_and_season():
    account = result(
        id="account-1984-fall-lesser-black-backed-gull",
        year=1985,
        volume=57,
        issue=1,
        pdf_page=None,
        printed_page=18,
        page_source=PageSource.REPORT,
        report="Fall 1984",
        last_page=40,
    )
    assert format_citation(account) == (
        "*The Loon* Vol. 57, No. 1 (1985), pp. 18-40, Fall 1984 seasonal report"
    )


def test_citation_without_a_known_issue_leaves_it_out():
    cited = format_citation(result(journal="The Flicker", year=1938, volume=10, issue=None))
    assert cited == "*The Flicker* Vol. 10 (1938), p. 141"


def test_result_from_hit_joins_highlight_fragments():
    hit = {
        "_id": "2018-4-p12-0",
        "_score": 0.032,
        "_source": {
            "journal": "The Loon",
            "year": 2018,
            "volume": 90,
            "issue": 4,
            "pdf_page": 12,
            "printed_page": 141,
            "page_source": "inferred",
            "section": "seasonal_report",
            "heading": None,
        },
        "highlight": {"text": ["a **Roseate Spoonbill**", "in **Bloomington**"]},
    }
    assert result_from_hit(hit) == result(
        page_source=PageSource.INFERRED,
        section=Section.SEASONAL_REPORT,
        heading=None,
        passage="a **Roseate Spoonbill** … in **Bloomington**",
        score=0.032,
    )


class RecordingClient:
    def __init__(self):
        self.bodies = []

    def search(self, index, body, search_pipeline):
        self.bodies.append(body)
        return {"hits": {"hits": []}}


@pytest.mark.parametrize(
    ("query", "filters", "searched", "years", "section", "ranked_year"),
    [
        pytest.param(
            "Canada Jay 1990", None, "Canada Jay", (1990, 1991), None, 1990, id="bare year"
        ),
        pytest.param(
            "Fall 1984 seasonal report",
            None,
            "Fall seasonal report",
            (1984, 1985),
            "seasonal_report",
            None,
            id="season with a year",
        ),
        pytest.param(
            "Canada Jay 1990",
            SearchFilters(years=range(1964, 2000)),
            "Canada Jay",
            (1964, 1999),
            None,
            None,
            id="caller years win",
        ),
        pytest.param(
            "Fall 1984 seasonal report",
            SearchFilters(section=Section.ARTICLE),
            "Fall seasonal report",
            (1984, 1985),
            "article",
            None,
            id="caller section wins",
        ),
        pytest.param("Canada Jay", None, "Canada Jay", None, None, None, id="no date"),
    ],
)
def test_search_reads_dates_from_the_query(
    embedder, query, filters, searched, years, section, ranked_year
):
    client = RecordingClient()
    search(client, embedder, query, filters)
    keyword, _ = subqueries(client.bodies[0])
    expected = []
    if years is not None:
        expected.append({"range": {"year": {"gte": years[0], "lte": years[1]}}})
    if section is not None:
        expected.append({"term": {"section": section}})
    assert embedder.batches == [[searched]]
    assert keyword["must"]["multi_match"]["query"] == searched
    assert keyword["filter"] == expected
    assert keyword.get("should", {}).get("term", {}).get("year", {}).get("value") == ranked_year


def test_result_from_hit_reads_the_publication():
    hit = {
        "_id": "minnesota-birding-2022-11-p6-0",
        "_score": 0.02,
        "_source": {
            "publication": "newsletter",
            "journal": "Minnesota Birding",
            "year": 2022,
            "volume": None,
            "issue": 11,
            "pdf_page": 6,
            "printed_page": 4,
            "page_source": "header",
            "section": "article",
            "heading": None,
        },
        "highlight": {"text": ["a **Snowy Owl**"]},
    }
    found = result_from_hit(hit)
    assert (found.publication, found.citation) == (
        Publication.NEWSLETTER,
        "*Minnesota Birding*, November 2022, p. 4",
    )


class FakeClient:
    def __init__(self, ids):
        self.ids = ids
        self.bodies = []

    def search(self, index, body):
        self.bodies.append(body)
        return {"hits": {"hits": [passage_hit(chunk_id) for chunk_id in self.ids]}}


def passage_hit(chunk_id):
    pdf_page = int(chunk_id.split("-p")[1].split("-")[0])
    source = {
        "journal": "The Loon",
        "year": 2018,
        "volume": 90,
        "issue": 4,
        "pdf_page": pdf_page,
        "printed_page": 141,
        "page_source": "header",
        "section": "article",
        "heading": None,
        "text": chunk_id,
    }
    return {"_id": chunk_id, "_source": source}


def test_page_passages_come_in_reading_order():
    client = FakeClient(["2018-4-p13-0", "2018-4-p12-10", "2018-4-p12-2", "2018-4-p12-0"])
    passages = page_passages(client, 90, 141)
    assert [p.id for p in passages] == [
        "2018-4-p12-0",
        "2018-4-p12-2",
        "2018-4-p12-10",
        "2018-4-p13-0",
    ]
    assert passages[0].citation == "*The Loon* Vol. 90, No. 4 (2018), p. 141"


@pytest.mark.parametrize(
    ("query", "filters", "size", "error"),
    [
        pytest.param("  ", None, 10, SearchQueryError, id="blank query"),
        pytest.param("loons", None, 0, SearchSizeError, id="no results asked"),
        pytest.param("loons", None, MAX_SIZE + 1, SearchSizeError, id="too many results"),
        pytest.param(
            "loons", SearchFilters(years=range(1960, 1950)), 10, SearchYearsError, id="empty years"
        ),
    ],
)
def test_search_rejects_bad_input_before_calling_opensearch(embedder, query, filters, size, error):
    with pytest.raises(error):
        search(None, embedder, query, filters, size=size)
    assert embedder.batches == []


@pytest.mark.parametrize(
    "argv", [["  "], ["loons", "--size", "0"]], ids=["blank query", "no results asked"]
)
def test_cli_rejects_bad_input_before_connecting_or_loading_a_model(monkeypatch, argv):
    def fail(*_args, **_kwargs):
        raise AssertionError("called before input was checked")

    monkeypatch.setattr("loon_graphrag.search.SentenceTransformerEmbedder", fail)
    monkeypatch.setattr("opensearchpy.OpenSearch", fail)
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
