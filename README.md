# loon-graphrag

Hybrid search, a knowledge graph, and an MCP server over *The Flicker* (1929-1963) and *The Loon* (1964-present), the journal of the Minnesota Ornithologists' Union, plus *Minnesota Birding* (2013-present), its newsletter.

The journal exists as scanned PDFs with no search. This project extracts layout-aware text from them, indexes it in OpenSearch for keyword and vector search, maps species, historical bird names, counties, and articles in Neo4j, and serves cited results to AI assistants over MCP.

- Full write-up: [Making 95 years of The Loon searchable](https://lizstanley.com/blog/searching-the-loon/)
- Interactive walkthrough: [Slide deck](https://lizstanley.com/loon-graphrag/deck/) (arrow keys to navigate, `n` for speaker notes; source in [docs/deck](docs/deck/index.html))

## Architecture

```text
Scanned PDFs (1929-2024) + MOU reference indexes + AOS/Clements bird checklists
       |
       +--> Docling layout extraction ----------> Page chunks (76,476 journal + 4,962 newsletter)
       |                                              |
       +--> Seasonal report accounts (59,531) --------+--> OpenSearch (fuzzy BM25 + bge-small-en-v1.5 vectors, RRF hybrid)
       |                                              |        + date/season query parsing & historical bird name synonyms
       |                                              |
       |                                              +--> Rule-based species tagger (tuned on held-out years)
       |                                              +--> LLM article subject classifier (JSON schema validated, cached)
       |
       +--> Reference loader -------------------> Neo4j knowledge graph (taxa, historical names, counties, issues, pages, articles)
                                                      |
                                                      v
                                    loon-mcp (stdio MCP server) & loon-ask (cited QA)
```

Key design choices:

- **Idempotent, resumable pipeline:** Every download, extraction, indexing, tagging, and LLM stage checkpoints its work and resumes cleanly after interruption; model responses are content-hash cached on disk.
- **Shared taxonomy resolution:** Search synonyms, species tagging, and Neo4j all resolve current names, historical renames/splits/lumps (`historical_names.tsv`), and AOS/Clements checklists through one shared name table (so "Gray Jay" finds "Canada Jay").
- **Held-out evaluation against human ground truth:** Tagging, article subject classification, hybrid retrieval, and cited QA are all scored against the MOU's hand-built species index on held-out years (tuning years end in `4` or `7`; all other years are held out).
- **Local-first MCP server:** `loon-mcp` runs over stdio against local OpenSearch and Neo4j with no API key required; the connected client (Claude, Gemini, Cursor, VS Code) supplies the model.

## Headline evaluation results

Measured on the full public archive (1929-2024): **373 journal PDFs** (16,800 PDF pages, 76,476 chunks), **67 newsletter issues** (908 pages, 4,962 chunks), **59,531 seasonal report species accounts**, and a Neo4j graph of **17,020 pages, 3,672 articles, 375 issues, 87 counties, and 2,487 bird names pointing at 2,304 taxa** (full graph load in ~44 seconds).

| Task | Evaluation set | Headline result | Notes |
|---|---|---|---|
| **Hybrid search** (`loon-search-score`) | 929 queries across 5 query types | Hit@1 **0.460** (baseline 0.080), Hit@10 **0.799**, Recall@10 **0.650**, MRR@10 **0.580** | Adding date/season parsing + species accounts drove the jump; *The Loon* species-season Hit@10 is **0.949**, seasonal reports **0.958** |
| **Cited QA** (`loon-ask-score`) | 42 held-out article questions (`claude-haiku-5-5`, 10 passages) | **95.2%** retrieved (40/42), **88.1%** citing the source article (37/42), **6.9%** unsupported claims (9/130) | ~$0.05 uncached for all 42 questions + judge calls |
| **Species tagging** (`loon-tag-score`) | 11,739 held-out pages vs. human species index | Held-out F1 **0.874** (P 0.850, R 0.898) | **0.925 F1** on *The Loon* (1964-2024), **0.90+** every decade from the 1970s on (**0.962** in the 2020s); **0.550** on 1929-1963 *The Flicker* scans |
| **Article subjects** (`loon-subjects-score`) | 1,570 held-out article start pages (`claude-haiku-5-5`) | Held-out F1 **0.760** (P 0.873, R 0.674) | **0.843 F1** (R 0.823) excluding Records Committee proceedings; full archive run cost **$3.93** uncached ($3.38 cached) |

Every PDF extracted with zero failures. Remaining error concentration is well-characterized: older 1929-1950s *The Flicker* scans often lack readable printed page headers, and Records Committee proceedings list dozens of voted species per page. See [Evaluation and run results](docs/evaluation.md) for full per-decade tables, wall-clock runtimes, search examples, and gap analysis.

## Quick start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Docker Desktop](https://www.docker.com/products/docker-desktop/) (on Linux, Docker Engine with the Compose plugin works too). uv installs the right Python for you.

1. Start Docker.
2. Get the code: `git clone https://github.com/lizmstanley/loon-graphrag.git`, or on the GitHub page choose Code, then Download ZIP, and unzip it.
3. In a terminal, in the `loon-graphrag` folder, run:

   ```sh
   uv run --all-extras loon-setup
   ```

   `--all-extras` installs the packages for extraction, search, the graph, and the MCP server. The first run downloads them, PyTorch among them, which comes to a few GB.

That's it. Setup starts OpenSearch and Neo4j in Docker, downloads the MOU reference data, the bird names, and the last ten public years of the journal and newsletter, extracts the text, indexes it with the seasonal report accounts, and loads the graph. Before it starts, it prints what it still has to download and about how long it will take. The default ten years download about 280 MB and take about 6 hours on a CPU, most of it extracting text from the PDFs, so leave it running. On a 12-core machine with no GPU, one year's journal took 17 minutes to extract and another took an hour.

- `--years 1950-1959` sets up other years. `--all` sets up every public year: about 1.2 GB, and a day and a half on a CPU.
- Stop it any time with Ctrl-C. Running the same command again picks up where it stopped, and a later run with more years downloads, extracts, and indexes only the new ones.
- Near the end it asks whether to choose a language model for `loon-ask` (see [Choose the model](docs/pipeline.md#choose-the-model)). That's the only step that can ask for an API key, and only if you say yes. An AI assistant connected over MCP uses its own model, so you can skip this.
- Last, it prints the config to paste into Claude Code, Claude Desktop, or Cursor, with your folder's path filled in. [Connect an MCP client](#connect-an-mcp-client) has the config for other clients.

## Connect an MCP client

`loon-mcp` serves the archive to any Model Context Protocol client over stdio, so an assistant such as Claude, Gemini, or Copilot can search the journal and cite what it finds. The client's own model writes the answer: the server needs no model or API key. It runs on your machine and reads the local OpenSearch and Neo4j.

```sh
docker compose up -d opensearch neo4j
uv sync --extra embed --extra graph --extra mcp
```

| Tool | What it returns |
|---|---|
| `search_journal` | the best-matching passages from the journal and newsletter for a query, with optional `first_year`, `last_year`, `journal`, `section`, `publication` (`journal` or `newsletter`), and `size` |
| `get_page` | the whole text of a printed journal page by `volume` and `page`, in reading order, or of one passage, journal or newsletter, by the `chunk_id` a search hit carries; `issue` narrows the page in the few volumes that number pages per issue |
| `species_history` | a bird's current name, scientific name, family, and every other name it has had, each with its kind |
| `species_index_articles` | the articles the published species index lists under any name of a bird, oldest first, with the total count; a name that is no single species, such as "Hummingbird sp.", lists its own |

Every result carries its citation, such as `*The Loon* Vol. 90, No. 2 (2018), pp. 45-46`. A name resolves through the curated names, so "Gray Jay" finds Canada Jay and the articles indexed under either name. The species tools need Neo4j; when it is down or rejects the password they say so, and search and pages still work. The first search loads the embedding model, which takes a few seconds.

`species_index_articles` reads the species index, the same data `loon-search-score` scores search against, so it is a lookup, not a search. No tool reads the index's page lists.

Every client below starts the same command. Replace `/path/to/loon-graphrag` with your checkout. `uv run` keeps the extras `uv sync` installed.

Claude Desktop, in `claude_desktop_config.json`, and Cursor, in `~/.cursor/mcp.json` or a project's `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "loon-graphrag": {
      "command": "uv",
      "args": ["--directory", "/path/to/loon-graphrag", "run", "loon-mcp"]
    }
  }
}
```

Claude Code:

```sh
claude mcp add loon-graphrag -- uv --directory /path/to/loon-graphrag run loon-mcp
```

Gemini CLI, in `~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "loon-graphrag": {
      "command": "uv",
      "args": ["run", "loon-mcp"],
      "cwd": "/path/to/loon-graphrag"
    }
  }
}
```

VS Code (Copilot agent mode), in a workspace's `.vscode/mcp.json`:

```json
{
  "servers": {
    "loon-graphrag": {
      "type": "stdio",
      "command": "uv",
      "args": ["--directory", "/path/to/loon-graphrag", "run", "loon-mcp"]
    }
  }
}
```

Any other client that starts a stdio server needs three values: the command `uv`, the arguments `run loon-mcp`, and the working directory `/path/to/loon-graphrag`. A client with no working directory setting takes `--directory /path/to/loon-graphrag` before `run`, as above.

| Option | Meaning |
|---|---|
| `--url` | OpenSearch URL, `http://localhost:9200` by default |
| `--index` | index alias, `loon-chunks` by default |
| `--neo4j-url` | Neo4j URL, `bolt://localhost:7688` by default |
| `--neo4j-user` | Neo4j user; the password comes from `NEO4J_PASSWORD`, as for `loon-graph` |

The server writes only protocol messages to stdout and logs to stderr. Add options after `loon-mcp` in `args`. A client starts the server without your shell's environment or `.env`, so if you changed the Neo4j password, pass it in the client's config, as in `"env": {"NEO4J_PASSWORD": "..."}` beside `args`.

## Documentation

- [Evaluation and run results](docs/evaluation.md) - Full-archive runtimes, extraction gaps, newsletter and species account runs, search and QA scoring, and per-decade tagging and subject F1 tables.
- [Pipeline and CLI reference](docs/pipeline.md) - Every step on its own: fetching PDFs, MOU reference data, and bird checklists; Docling extraction; OpenSearch indexing and seasonal report accounts; hybrid search and scoring; model setup; cited QA; species tagging; article subject classification; and state checklist parsing.
- [Knowledge graph model and queries](docs/graph.md) - Neo4j setup, shared bird name resolution rules, node and relationship schema, and example Cypher queries.
- [Graph seed and evaluation design](docs/design/graph-seed-and-eval.md) - Original design document for the graph model and evaluation set.
- [Slide deck](docs/deck/index.html) - Source for the [web walkthrough](https://lizstanley.com/loon-graphrag/deck/).

## Status

Active development: extraction, OpenSearch hybrid search, species tagging, LLM subject detection, search scoring, the Neo4j reference graph, answers with citations, and the MCP server are built, and the full public archive is extracted and indexed. Chunks in the graph are next.

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```
