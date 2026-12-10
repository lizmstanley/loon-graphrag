import pytest
from conftest import chunk_row, write_jsonl

from loon_graphrag.index import (
    ACCOUNT_PROPERTIES,
    CHUNK_FIELDS,
    INDEX_ANALYZER,
    PUBLICATION_FIELD,
    SEARCH_ANALYZER,
    SYNONYM_FILTER,
    account_document,
    bulk_actions,
    chunk_documents,
    index_body,
)
from loon_graphrag.jsonl import JsonlFieldError
from loon_graphrag.seasonal_accounts import Account, Report
from loon_graphrag.sections import Section

SEASONAL = {2018: (range(148, 185),)}


def test_mapping_is_strict_and_maps_every_chunk_field(embedder):
    mappings = index_body(embedder, [])["mappings"]
    assert mappings["dynamic"] == "strict"
    assert set(mappings["properties"]) == {
        *CHUNK_FIELDS,
        PUBLICATION_FIELD,
        "section",
        *ACCOUNT_PROPERTIES,
        "embedding",
    }


def test_mapping_sizes_the_vector_to_the_model_and_names_it(embedder):
    mappings = index_body(embedder, [])["mappings"]
    embedding = mappings["properties"]["embedding"]
    assert (embedding["type"], embedding["dimension"]) == ("knn_vector", 8)
    assert mappings["_meta"] == {"embedding_model": "fake-hash"}


@pytest.mark.parametrize("name", ["text", "heading"])
def test_text_fields_add_synonyms_at_search_time_only(embedder, name):
    body = index_body(embedder, ["Gray Jay, Canada Jay"])
    analyzers = body["settings"]["analysis"]["analyzer"]
    mapped = body["mappings"]["properties"][name]
    assert SYNONYM_FILTER not in analyzers[mapped["analyzer"]]["filter"]
    assert SYNONYM_FILTER in analyzers[mapped["search_analyzer"]]["filter"]
    assert (mapped["analyzer"], mapped["search_analyzer"]) == (INDEX_ANALYZER, SEARCH_ANALYZER)


def test_synonym_filter_holds_the_rules(embedder):
    rules = ["Gray Jay, Canada Jay", "Blue Goose, Snow Goose"]
    synonyms = index_body(embedder, rules)["settings"]["analysis"]["filter"][SYNONYM_FILTER]
    assert synonyms == {"type": "synonym_graph", "synonyms": rules}


def test_chunk_documents_label_each_chunk_with_its_section(tmp_path):
    path = write_jsonl(
        tmp_path / "2018-4.jsonl",
        [
            chunk_row("2018-4-p5-0", "Spring report.", printed_page=150),
            chunk_row("2018-4-p1-0", "An article.", printed_page=120),
            chunk_row("2018-4-p2-0", "No page number.", printed_page=None),
        ],
    )
    documents = list(chunk_documents(path, SEASONAL))
    assert [d["section"] for d in documents] == [
        Section.SEASONAL_REPORT,
        Section.ARTICLE,
        Section.UNKNOWN,
    ]
    assert documents[0] == {
        **chunk_row("2018-4-p5-0", "Spring report."),
        "publication": "journal",
        "section": "seasonal_report",
    }


def test_newsletter_chunks_keep_their_publication_and_are_never_seasonal_reports(tmp_path):
    row = {
        **chunk_row("minnesota-birding-2018-03-p4-0", "Field trip."),
        "publication": "newsletter",
    }
    path = write_jsonl(tmp_path / "minnesota-birding-2018-03.jsonl", [row])
    [document] = chunk_documents(path, SEASONAL)
    assert (document["publication"], document["section"]) == ("newsletter", "article")


def test_chunk_documents_reject_an_unknown_publication(tmp_path):
    row = {**chunk_row("a", "x"), "publication": "checklist"}
    path = write_jsonl(tmp_path / "2018-4.jsonl", [row])
    with pytest.raises(JsonlFieldError, match="field 'publication'"):
        list(chunk_documents(path, SEASONAL))


def test_chunk_documents_drop_fields_the_mapping_lacks(tmp_path):
    path = write_jsonl(tmp_path / "2018-4.jsonl", [{**chunk_row("a", "x"), "extra": 1}])
    [document] = chunk_documents(path, SEASONAL)
    assert "extra" not in document


@pytest.mark.parametrize(
    ("change", "field"),
    [
        pytest.param({"printed_page": "150"}, "printed_page", id="string-page"),
        pytest.param({"year": None}, "year", id="null-year"),
    ],
)
def test_chunk_documents_reject_bad_fields(tmp_path, change, field):
    path = write_jsonl(tmp_path / "2018-4.jsonl", [{**chunk_row("a", "x"), **change}])
    with pytest.raises(JsonlFieldError, match=f"field '{field}'"):
        list(chunk_documents(path, SEASONAL))


def test_chunk_documents_reject_a_missing_field(tmp_path):
    row = chunk_row("a", "x")
    del row["text"]
    path = write_jsonl(tmp_path / "2018-4.jsonl", [row])
    with pytest.raises(JsonlFieldError, match="field 'text'"):
        list(chunk_documents(path, SEASONAL))


@pytest.mark.parametrize("text", ["", "  \n"], ids=["empty", "whitespace"])
def test_chunk_documents_reject_blank_text(tmp_path, text):
    path = write_jsonl(tmp_path / "2018-4.jsonl", [chunk_row("a", text)])
    with pytest.raises(JsonlFieldError, match="field 'text'"):
        list(chunk_documents(path, SEASONAL))


def test_bulk_actions_embed_in_batches_and_key_by_chunk_id(embedder):
    documents = [{"id": f"c{n}", "text": f"text {n}"} for n in range(3)]
    actions = list(bulk_actions("loon-chunks", documents, embedder, batch_size=2))
    assert embedder.batches == [["text 0", "text 1"], ["text 2"]]
    assert [a["_id"] for a in actions] == ["c0", "c1", "c2"]
    assert actions[2]["_source"] == {
        "id": "c2",
        "text": "text 2",
        "embedding": embedder.embed(["text 2"])[0],
    }


def test_account_document_cites_its_report_in_the_printing_volume():
    report = Report("1984-Fall", 1984, "Fall", 1985, 1, 18, 40)
    account = Account(
        "account-1984-fall-gull", "Lesser Black-backed Gull", report, "10/19 Dakota.", (), ()
    )
    document = account_document(account)
    assert document == {
        "id": "account-1984-fall-gull",
        PUBLICATION_FIELD: "journal",
        "journal": "The Loon",
        "year": 1985,
        "volume": 57,
        "issue": 1,
        "pdf_page": None,
        "printed_page": 18,
        "page_source": "report",
        "heading": "Lesser Black-backed Gull",
        "kind": "account",
        "text": "Lesser Black-backed Gull, Fall 1984: 10/19 Dakota.",
        "section": Section.SEASONAL_REPORT.value,
        "report": "Fall 1984",
        "last_page": 40,
    }
    assert set(document) - {"embedding"} <= set(CHUNK_FIELDS) | {
        PUBLICATION_FIELD,
        "section",
        *ACCOUNT_PROPERTIES,
    }
