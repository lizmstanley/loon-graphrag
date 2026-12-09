"""Starts `loon-mcp` over stdio with the MCP SDK's own client, against the OpenSearch at
$OPENSEARCH_URL and a Neo4j port nothing listens on. Skipped when OpenSearch is
unreachable, except under CI, where the workflow starts one."""

import asyncio
import sys
from pathlib import Path

import pytest
from conftest import OPENSEARCH_URL, chunk_row, write_jsonl

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters  # noqa: E402

from loon_graphrag.index import index_folder  # noqa: E402

SERVER = Path(sys.executable).parent / "loon-mcp"
CLOSED_NEO4J = "bolt://127.0.0.1:9"
TOOLS = ["get_page", "search_journal", "species_history", "species_index_articles"]
GRAY_JAY = "A Gray Jay took suet at a feeder near Ely."


def index_chunks(client, alias, tmp_path, reference_dir, embedder):
    chunk_dir = tmp_path / "chunks"
    chunk_dir.mkdir()
    write_jsonl(chunk_dir / "2018-4.jsonl", [chunk_row("2018-4-p2-0", GRAY_JAY, printed_page=120)])
    for _ in index_folder(client, alias, chunk_dir, reference_dir, embedder):
        pass


def over_stdio(alias, calls):
    """@returns the tool names the server lists, and each call's result."""
    server = StdioServerParameters(
        command=str(SERVER),
        args=["--url", OPENSEARCH_URL, "--index", alias, "--neo4j-url", CLOSED_NEO4J],
    )

    async def run():
        async with Client(server) as client:
            tools = await client.list_tools()
            results = [await client.call_tool(name, arguments) for name, arguments in calls]
            return sorted(tool.name for tool in tools.tools), results

    return asyncio.run(run())


def test_lists_tools_and_answers_without_neo4j(client, alias, tmp_path, reference_dir, embedder):
    index_chunks(client, alias, tmp_path, reference_dir, embedder)
    calls = [
        ("get_page", {"volume": 90, "page": 120}),
        ("search_journal", {"query": " "}),
        ("species_history", {"name": "Gray Jay"}),
    ]
    tools, (page, blank, history) = over_stdio(alias, calls)
    assert tools == TOOLS
    [row] = page.structured_content["result"]
    assert (row["citation"], row["text"]) == ("*The Loon* Vol. 90, No. 4 (2018), p. 120", GRAY_JAY)
    assert blank.is_error and "search: the query is blank" in blank.content[0].text
    assert history.is_error and "Neo4j is unreachable" in history.content[0].text


def test_search_cites_its_hits(client, alias, tmp_path, reference_dir):
    pytest.importorskip("sentence_transformers")
    from loon_graphrag.embed import SentenceTransformerEmbedder

    index_chunks(client, alias, tmp_path, reference_dir, SentenceTransformerEmbedder())
    _, [result] = over_stdio(alias, [("search_journal", {"query": "Canada Jay", "size": 1})])
    [hit] = result.structured_content["result"]
    assert (hit["chunk_id"], hit["citation"]) == (
        "2018-4-p2-0",
        "*The Loon* Vol. 90, No. 4 (2018), p. 120",
    )
