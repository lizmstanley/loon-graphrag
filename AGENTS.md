# loon-graphrag

Hybrid search (OpenSearch BM25 + vectors), Neo4j knowledge graph, and stdio MCP server over *The Flicker* (1929-1963), *The Loon* (1964-present), and *Minnesota Birding* (2013-present). See `README.md` for architecture and headline evals, and `docs/` (`pipeline.md`, `graph.md`, `evaluation.md`, `design/graph-seed-and-eval.md`) for full pipeline and evaluation details.

## Commands

| Command | Purpose / notes |
| --- | --- |
| `uv sync --locked --extra graph --extra mcp --extra model` | Install pinned deps matching CI (Python 3.13; add `--extra extract` or `--extra embed` for Docling/embeddings) |
| `uv run ruff check` | Lint Python files |
| `uv run ruff format --check` | Check Python formatting |
| `uv run pytest` | Run tests; set `OPENSEARCH_URL=http://localhost:9200` and `NEO4J_TEST_URL=bolt://localhost:7688` (or `7687` in CI) for integration tests |
| `docker compose up -d` | Start local OpenSearch (`127.0.0.1:9200`), Dashboards (`127.0.0.1:5601`), and Neo4j (`127.0.0.1:7475` HTTP, `127.0.0.1:7688` Bolt; default password `loon-graphrag`) |
| `uv run loon-setup` | Download and set up the public archive under gitignored `data/` |
| `uv run loon-mcp` | Run read-only stdio MCP server against local OpenSearch and Neo4j |

## Layout

- `src/loon_graphrag/`: Pipeline stages, `loon-*` CLIs (`pyproject.toml`), MCP server (`mcp_server.py`), and checked-in reference data (`counties.jsonl`, `families.jsonl`, `extra_taxa.tsv`, `historical_names.tsv`, `given_names.txt`, `tag_settings.json`).
- `tests/`: Pytest unit and integration suites (`test_*_integration.py` require OpenSearch or Neo4j).
- `docs/`: Deep reference docs (`pipeline.md`, `graph.md`, `evaluation.md`, `design/graph-seed-and-eval.md`) and interactive deck (`docs/deck/index.html`).
- Gitignored local data and working state: `data/`, `*.pdf`, `*.duckdb`, `.env`, `.factory/`, `.claude/`.

## Rules and invariants

- Never commit `data/`, journal PDFs (`*.pdf`), MOU reference exports, or `.env`.
- Respect MOU's member embargo: never scrape, ingest, or publish the most recent two years of *The Loon*.
- Preserve held-out evaluation discipline: tuning years end in `4` or `7`; all other years stay held out for scoring.
- Keep local Docker ports bound to `127.0.0.1` (security is disabled in `docker-compose.yml`); Neo4j uses host ports `7475`/`7688` to avoid colliding with another local Neo4j on `7474`/`7687`.
- Route all bird-name resolution (search synonyms, species tagging, Neo4j graph) through the shared taxonomy and synonym tables (`historical_names.tsv`, `extra_taxa.tsv`, `species_names.py`, `synonyms.py`).
- PR titles must start with a semantic prefix (`feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:`, `ci:`, `perf:`, `build:`, `style:`, `revert:`), enforced by `.github/workflows/pr-title.yml`.

## CI

`.github/workflows/ci.yml` starts OpenSearch 3.10.0 and Neo4j 2026.10.0-community containers and runs `uv sync --locked --extra graph --extra mcp --extra model`, `uv run ruff check`, `uv run ruff format --check`, and `uv run pytest` on PRs and pushes to `main`. A PR that changes only Markdown or files under `docs/` skips that job, which still reports success. `.github/workflows/pages.yml` deploys `docs/` to GitHub Pages on pushes to `main` that change `docs/`.
