"""Retrieves passages for loon-ask from synthetic chunks in the OpenSearch at
$OPENSEARCH_URL (default http://localhost:9200). Skipped when it is unreachable, except
under CI, where the workflow starts one."""

from conftest import chunk_row, write_jsonl

from loon_graphrag.ask import search_passages
from loon_graphrag.index import index_folder
from loon_graphrag.search import SearchFilters

LONG_TEXT = (
    "A Roseate Spoonbill fed in a pond in Bloomington. "
    + "The observers watched it sweep its bill through the shallows. " * 12
    + "It stayed until dusk."
)


def test_each_passage_holds_its_whole_chunk_text_and_citation(
    client, alias, tmp_path, reference_dir, embedder
):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(
        chunk_dir / "2018-4.jsonl",
        [
            chunk_row("2018-4-p10-0", LONG_TEXT, printed_page=150),
            chunk_row("2018-4-p2-0", "A Gray Jay took suet near Ely.", printed_page=120),
        ],
    )
    for _ in index_folder(client, alias, chunk_dir, reference_dir, embedder):
        pass
    [top, *_] = search_passages(client, embedder, "Roseate Spoonbill", SearchFilters(), alias=alias)
    assert top.id == "2018-4-p10-0"
    assert top.text == LONG_TEXT
    assert (top.citation, top.volume, top.printed_page) == (
        "*The Loon* Vol. 90, No. 4 (2018), p. 150",
        90,
        150,
    )
