"""Indexes synthetic chunks into the OpenSearch at $OPENSEARCH_URL (default
http://localhost:9200). Skipped when it is unreachable, except under CI, where the
workflow starts one."""

import pytest
from conftest import FakeEmbedder, chunk_row, write_jsonl

from loon_graphrag.index import (
    PUBLICATION_FIELD,
    SEARCH_ANALYZER,
    SYNONYM_FILTER,
    IndexModelError,
    ensure_index,
    index_body,
    index_folder,
)
from loon_graphrag.sections import Section

CHUNKS = [
    chunk_row("2018-4-p10-0", "A Gray Jay on Lake Superior at Duluth.", printed_page=150),
    chunk_row("2018-4-p2-0", "A Barn Owl nested in a silo.", printed_page=120),
    chunk_row("2018-4-p1-0", "Contents and notices.", printed_page=None),
]


def run(client, alias, chunk_dir, reference_dir, embedder):
    return {
        path.stem: sections
        for path, sections in index_folder(client, alias, chunk_dir, reference_dir, embedder)
    }


def text_hits(client, alias, query, kind="match"):
    body = {"query": {kind: {"text": query}}}
    return sorted(hit["_id"] for hit in client.search(index=alias, body=body)["hits"]["hits"])


def tokens(client, alias, text):
    response = client.indices.analyze(index=alias, body={"analyzer": SEARCH_ANALYZER, "text": text})
    return {token["token"] for token in response["tokens"]}


def test_index_counts_sections_and_reruns_without_duplicates(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)

    first = run(client, alias, chunk_dir, reference_dir, embedder)
    run(client, alias, chunk_dir, reference_dir, embedder)

    assert first["2018-4"] == {
        Section.SEASONAL_REPORT: 1,
        Section.ARTICLE: 1,
        Section.UNKNOWN: 1,
    }
    assert client.count(index=alias)["count"] == len(CHUNKS)
    assert client.get(index=alias, id="2018-4-p10-0")["_source"]["section"] == "seasonal_report"


def test_rerun_deletes_chunks_the_file_no_longer_holds(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    other_issue = chunk_row("2018-3-p1-0", "Another issue.", issue=3)
    other_year = chunk_row("2017-4-p1-0", "Another year.", year=2017)
    write_jsonl(chunk_dir / "2018-3.jsonl", [other_issue])
    write_jsonl(chunk_dir / "2017-4.jsonl", [other_year])
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)

    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS[:2])
    run(client, alias, chunk_dir, reference_dir, embedder)

    ids = [hit["_id"] for hit in client.search(index=alias)["hits"]["hits"]]
    assert sorted(ids) == sorted(
        [other_issue["id"], other_year["id"], *(c["id"] for c in CHUNKS[:2])]
    )


def test_year_file_reruns_without_touching_the_issue_file_of_that_year(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    year_chunks = [
        chunk_row("2018-p10-0", "Spring field notes.", issue=1),
        chunk_row("2018-p1-0", "A back cover.", issue=None, printed_page=None),
    ]
    write_jsonl(chunk_dir / "2018.jsonl", year_chunks)
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)

    write_jsonl(chunk_dir / "2018.jsonl", year_chunks[:1])
    counts = run(client, alias, chunk_dir, reference_dir, embedder)

    hits = client.search(index=alias, body={"size": 20})["hits"]["hits"]
    assert counts["2018"].total() == 1
    assert sorted(hit["_id"] for hit in hits) == sorted(["2018-p10-0", *(c["id"] for c in CHUNKS)])
    assert client.get(index=alias, id="2018-p10-0")["_source"]["issue"] == 1


def test_a_chunk_with_no_issue_is_indexed_with_a_null_issue(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018.jsonl", [chunk_row("2018-p1-0", "A cover.", issue=None)])
    run(client, alias, chunk_dir, reference_dir, embedder)

    assert client.get(index=alias, id="2018-p1-0")["_source"]["issue"] is None


def test_rerun_with_an_empty_chunk_file_deletes_that_issue(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)

    write_jsonl(chunk_dir / "2018-4.jsonl", [])
    counts = run(client, alias, chunk_dir, reference_dir, embedder)

    assert counts["2018-4"].total() == 0
    assert client.count(index=alias)["count"] == 0


def test_current_and_historical_names_analyze_alike_and_find_each_other(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)

    assert tokens(client, alias, "Canada Jay") == tokens(client, alias, "Gray Jay")
    assert text_hits(client, alias, "Canada Jay") == ["2018-4-p10-0"]
    assert text_hits(client, alias, "American Barn Owl") == ["2018-4-p2-0"]


def test_phrase_with_a_synonym_and_a_stop_word_finds_the_other_name(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)

    phrase = "Canada Jay on Lake Superior"
    assert text_hits(client, alias, phrase, "match_phrase") == ["2018-4-p10-0"]


def test_vector_search_finds_a_chunk_by_its_own_embedding(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)

    [vector] = embedder.embed([CHUNKS[1]["text"]])
    body = {"size": 1, "query": {"knn": {"embedding": {"vector": vector, "k": 1}}}}
    [hit] = client.search(index=alias, body=body)["hits"]["hits"]
    assert hit["_id"] == CHUNKS[1]["id"]


def test_ensure_index_replaces_changed_synonyms_in_place(client, alias, embedder):
    ensure_index(client, alias, embedder, ["Gray Jay, Canada Jay"])
    ensure_index(client, alias, embedder, ["Blue Goose, Snow Goose"])

    settings = client.indices.get_settings(index=alias)[f"{alias}-v1"]["settings"]["index"]
    assert settings["analysis"]["filter"][SYNONYM_FILTER]["synonyms"] == ["Blue Goose, Snow Goose"]
    assert tokens(client, alias, "Blue Goose") == tokens(client, alias, "Snow Goose")


def test_ensure_index_adds_the_publication_to_an_index_built_before_it(client, alias, embedder):
    body = index_body(embedder, [])
    del body["mappings"]["properties"][PUBLICATION_FIELD]
    client.indices.create(index=f"{alias}-v1", body={**body, "aliases": {alias: {}}})
    old = {**chunk_row("2018-4-p10-0", "A Gray Jay."), "section": "article"}
    [vector] = embedder.embed([old["text"]])
    client.index(index=alias, id=old["id"], body={**old, "embedding": vector}, refresh=True)

    ensure_index(client, alias, embedder, [])

    [mapping] = client.indices.get_mapping(index=alias).values()
    assert mapping["mappings"]["properties"][PUBLICATION_FIELD] == {"type": "keyword"}
    source = client.get(index=alias, id=old["id"])["_source"]
    assert source[PUBLICATION_FIELD] == "journal"
    assert source["embedding"] == pytest.approx(vector, rel=1e-6)


def test_newsletter_file_reruns_without_touching_the_journal_files_of_that_year(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018.jsonl", [chunk_row("2018-p3-0", "A Merlin.", issue=None)])
    newsletter = {
        **chunk_row("minnesota-birding-2018-03-p3-0", "A Snowy Owl.", issue=3),
        "publication": "newsletter",
        "journal": "Minnesota Birding",
        "volume": None,
    }
    write_jsonl(chunk_dir / "minnesota-birding-2018-03.jsonl", [newsletter])

    run(client, alias, chunk_dir, reference_dir, embedder)
    write_jsonl(chunk_dir / "minnesota-birding-2018-03.jsonl", [])
    (chunk_dir / "2018.jsonl").unlink()
    run(client, alias, chunk_dir, reference_dir, embedder)

    assert text_hits(client, alias, "Merlin") == ["2018-p3-0"]
    assert text_hits(client, alias, "Snowy Owl") == []


class OtherModel(FakeEmbedder):
    model_name = "other-hash"


def test_ensure_index_rejects_another_model_of_the_same_size(client, alias, embedder):
    ensure_index(client, alias, embedder, [])
    with pytest.raises(IndexModelError, match=r"from fake-hash \(8 dimensions\)"):
        ensure_index(client, alias, OtherModel(), [])


def run_skipping(client, alias, chunk_dir, reference_dir, embedder):
    indexed = index_folder(client, alias, chunk_dir, reference_dir, embedder, skip_indexed=True)
    return {path.stem: sections.total() for path, sections in indexed}


def test_skip_indexed_embeds_only_files_the_index_lacks(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)
    write_jsonl(chunk_dir / "2017-4.jsonl", [chunk_row("2017-4-p1-0", "A Merlin.", year=2017)])
    embedder.batches.clear()

    counts = run_skipping(client, alias, chunk_dir, reference_dir, embedder)

    assert counts == {"2017-4": 1}
    assert embedder.batches == [["A Merlin."]]
    assert client.count(index=alias)["count"] == len(CHUNKS) + 1


def test_skip_indexed_indexes_a_file_whose_ids_changed(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)
    run(client, alias, chunk_dir, reference_dir, embedder)
    write_jsonl(chunk_dir / "2018-4.jsonl", [*CHUNKS[:2], chunk_row("2018-4-p3-0", "A Mallard.")])

    counts = run_skipping(client, alias, chunk_dir, reference_dir, embedder)

    assert counts == {"2018-4": 3}
    assert text_hits(client, alias, "Contents") == []
    assert text_hits(client, alias, "Mallard") == ["2018-4-p3-0"]


def test_skip_indexed_indexes_a_file_left_part_indexed(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS[:1])
    run(client, alias, chunk_dir, reference_dir, embedder)
    write_jsonl(chunk_dir / "2018-4.jsonl", CHUNKS)

    counts = run_skipping(client, alias, chunk_dir, reference_dir, embedder)

    assert counts == {"2018-4": len(CHUNKS)}
    assert client.count(index=alias)["count"] == len(CHUNKS)
