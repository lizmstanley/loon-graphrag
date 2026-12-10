"""Searches synthetic chunks in the OpenSearch at $OPENSEARCH_URL (default
http://localhost:9200). Skipped when it is unreachable, except under CI, where the
workflow starts one."""

import pytest
from conftest import account_row, chunk_row, county_row, issue_row, write_jsonl

from loon_graphrag.index import index_accounts, index_folder, indexed_model
from loon_graphrag.issue import Publication
from loon_graphrag.search import DocumentKind, SearchFilters, page_passages, passage, search
from loon_graphrag.seasonal_accounts import COUNTIES, SEASONAL_REPORTS
from loon_graphrag.sections import Section
from loon_graphrag.volumes import ISSUE_PAGES

SPOONBILL = "A Roseate Spoonbill fed in a pond in Bloomington."
GRAY_JAY = "A Gray Jay took suet at a feeder near Ely."
NEWSLETTER_ID = "minnesota-birding-2018-03-p4-0"
CHUNKS = [
    chunk_row("2018-4-p10-0", SPOONBILL, printed_page=150),
    chunk_row("2018-4-p2-0", GRAY_JAY, printed_page=120),
    {
        **chunk_row("1957-3-p4-0", "Loons nested on Koochiching lakes.", year=1957, issue=3),
        "journal": "The Flicker",
    },
    {
        **chunk_row(
            NEWSLETTER_ID, "A Snowy Owl hunted the Duluth harbor.", issue=3, printed_page=150
        ),
        "publication": "newsletter",
        "journal": "Minnesota Birding",
        "volume": None,
    },
]
RRF_RANK_CONSTANT = 60


@pytest.fixture
def indexed(client, alias, tmp_path, reference_dir, embedder):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS[:2])
    write_jsonl(chunk_dir / "1957-3.jsonl", CHUNKS[2:3])
    write_jsonl(chunk_dir / "minnesota-birding-2018-03.jsonl", CHUNKS[3:])
    for _ in index_folder(client, alias, chunk_dir, reference_dir, embedder):
        pass
    return alias


def ids(results):
    return [result.id for result in results]


def test_first_in_both_lists_scores_the_fused_rank_of_one_twice(client, indexed, embedder):
    [top, *_] = search(client, embedder, SPOONBILL, alias=indexed)
    assert top.id == "2018-4-p10-0"
    assert top.score == pytest.approx(2 / (RRF_RANK_CONSTANT + 1))


def test_misspelled_words_still_match_and_are_highlighted(client, indexed, embedder):
    [top, *_] = search(client, embedder, "Rosate Spoonbil Blomington", alias=indexed)
    assert top.id == "2018-4-p10-0"
    assert "**Roseate**" in top.passage
    assert "**Bloomington**" in top.passage


def test_current_name_finds_the_historical_name(client, indexed, embedder):
    [top, *_] = search(client, embedder, "Canada Jay", alias=indexed)
    assert top.id == "2018-4-p2-0"
    assert "**Gray**" in top.passage


def test_result_carries_its_citation(client, indexed, embedder):
    [top, *_] = search(client, embedder, "Koochiching", alias=indexed)
    assert top.citation == "*The Flicker* Vol. 29, No. 3 (1957), p. 150"
    assert top.section is Section.ARTICLE


def test_newsletter_result_carries_its_citation(client, indexed, embedder):
    [top, *_] = search(client, embedder, "Snowy Owl harbor", alias=indexed)
    assert (top.id, top.publication) == (NEWSLETTER_ID, Publication.NEWSLETTER)
    assert top.citation == "*Minnesota Birding*, March 2018, p. 150"
    assert top.section is Section.ARTICLE


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        pytest.param(SearchFilters(years=range(1950, 1960)), ["1957-3-p4-0"], id="years"),
        pytest.param(
            SearchFilters(journal="The Loon"), ["2018-4-p10-0", "2018-4-p2-0"], id="journal"
        ),
        pytest.param(
            SearchFilters(section=Section.SEASONAL_REPORT), ["2018-4-p10-0"], id="section"
        ),
        pytest.param(
            SearchFilters(publication=Publication.JOURNAL),
            ["1957-3-p4-0", "2018-4-p10-0", "2018-4-p2-0"],
            id="journal-publication",
        ),
        pytest.param(
            SearchFilters(publication=Publication.NEWSLETTER),
            [NEWSLETTER_ID],
            id="newsletter-publication",
        ),
    ],
)
def test_filters_limit_both_keyword_and_vector_results(
    client, indexed, embedder, filters, expected
):
    results = search(client, embedder, "Koochiching loons", filters, alias=indexed)
    assert sorted(ids(results)) == expected


def test_size_caps_the_results(client, indexed, embedder):
    assert len(search(client, embedder, "loons", alias=indexed, size=1)) == 1


def test_indexed_model_names_the_model_the_index_was_built_with(client, indexed, embedder):
    assert indexed_model(client, indexed) == embedder.model_name


def test_a_page_is_found_by_volume_and_printed_page(client, indexed):
    [found] = page_passages(client, 90, 150, alias=indexed)
    assert (found.id, found.text) == ("2018-4-p10-0", SPOONBILL)
    assert found.citation == "*The Loon* Vol. 90, No. 4 (2018), p. 150"


def test_an_issue_narrows_a_page_to_that_issue(client, indexed):
    assert [p.id for p in page_passages(client, 90, 150, 4, alias=indexed)] == ["2018-4-p10-0"]
    assert page_passages(client, 90, 150, 3, alias=indexed) == []


def test_a_passage_is_found_by_chunk_id(client, indexed):
    assert passage(client, "2018-4-p2-0", alias=indexed).text == GRAY_JAY
    assert passage(client, "2018-4-p2-9", alias=indexed) is None


@pytest.fixture
def two_years(client, alias, tmp_path, reference_dir, embedder):
    """The same note in 2017, 2018, and 2019: only the text's year tells them apart."""
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    for year in (2017, 2018, 2019):
        write_jsonl(
            chunk_dir / f"{year}-4.jsonl",
            [chunk_row(f"{year}-4-p2-0", GRAY_JAY, year=year, printed_page=120)],
        )
    for _ in index_folder(client, alias, chunk_dir, reference_dir, embedder):
        pass
    return alias


def test_a_year_in_the_query_finds_that_volume_and_the_next(client, two_years, embedder):
    results = search(client, embedder, "Gray Jay 2018", alias=two_years)
    assert sorted(ids(results)) == ["2018-4-p2-0", "2019-4-p2-0"]


def test_a_year_filter_from_the_caller_wins_over_the_query(client, two_years, embedder):
    filters = SearchFilters(years=range(2017, 2018))
    results = search(client, embedder, "Gray Jay 2018", filters, alias=two_years)
    assert ids(results) == ["2017-4-p2-0"]


GULL = "account-2018-spring-lesser-black-backed-gull"


def write_accounts(reference_dir, *rows):
    write_jsonl(reference_dir / SEASONAL_REPORTS, rows)


@pytest.fixture
def with_accounts(client, indexed, reference_dir, embedder):
    """Accounts of the 2018 spring report, which the fourth issue prints on pages 148-184."""
    hennepin = county_row("Hennepin", "Southeast", "South", "CE", "27")
    write_jsonl(reference_dir / COUNTIES, [hennepin])
    write_jsonl(
        reference_dir / ISSUE_PAGES, [issue_row(2018, "1", "40", "noissue", "141", last="200")]
    )
    write_accounts(
        reference_dir,
        account_row(2018, "Spring", "Lesser Black-backed Gull", "4/2 Hennepin QRS (Lake Calhoun)."),
        account_row(2018, "Spring", "Snowy Owl", "4/9 Hennepin XYZ."),
    )
    index_accounts(client, indexed, reference_dir, embedder)
    return indexed


def test_an_account_is_found_alone_with_its_report_citation(client, with_accounts, embedder):
    filters = SearchFilters(kind=DocumentKind.ACCOUNT)
    query = "Lesser Black-backed Gull spring 2018"
    [top, *_] = search(client, embedder, query, filters, alias=with_accounts)
    assert top.id == GULL
    assert top.citation == (
        "*The Loon* Vol. 90, No. 4 (2018), pp. 148-184, Spring 2018 seasonal report"
    )
    assert passage(client, GULL, alias=with_accounts).text == (
        "Lesser Black-backed Gull, Spring 2018: 4/2 Hennepin (Lake Calhoun)."
    )


def test_the_page_kind_leaves_accounts_out(client, with_accounts, embedder):
    filters = SearchFilters(kind=DocumentKind.PAGE)
    query = "Lesser Black-backed Gull Hennepin"
    assert GULL not in ids(search(client, embedder, query, filters, alias=with_accounts))
    assert page_passages(client, 90, 148, alias=with_accounts) == []


def test_a_rerun_deletes_accounts_the_file_no_longer_holds(
    client, with_accounts, reference_dir, embedder
):
    write_accounts(reference_dir, account_row(2018, "Spring", "Lesser Black-backed Gull", "4/2."))
    index_accounts(client, with_accounts, reference_dir, embedder)
    accounts = client.search(index=with_accounts, body={"query": {"term": {"kind": "account"}}})
    assert [hit["_id"] for hit in accounts["hits"]["hits"]] == [GULL]


def test_skip_indexed_embeds_no_account_when_the_index_holds_them_all(
    client, with_accounts, reference_dir, embedder
):
    embedder.batches.clear()

    accounts = index_accounts(client, with_accounts, reference_dir, embedder, skip_indexed=True)

    assert len(accounts.accounts) == 2
    assert embedder.batches == []


def test_skip_indexed_indexes_the_accounts_when_one_is_missing(
    client, with_accounts, reference_dir, embedder
):
    write_accounts(
        reference_dir,
        account_row(2018, "Spring", "Lesser Black-backed Gull", "4/2 Hennepin QRS (Lake Calhoun)."),
        account_row(2018, "Spring", "Snowy Owl", "4/9 Hennepin XYZ."),
        account_row(2018, "Spring", "Merlin", "4/12 Hennepin."),
    )

    index_accounts(client, with_accounts, reference_dir, embedder, skip_indexed=True)

    accounts = client.count(index=with_accounts, body={"query": {"term": {"kind": "account"}}})
    assert accounts["count"] == 3
