# loon-graphrag

Hybrid search and a knowledge graph over *The Flicker* (1929-1963) and *The Loon* (1964-present), the journal of the Minnesota Ornithologists' Union.

The journal exists as scanned PDFs with no search. This project extracts layout-aware text from them, indexes it in OpenSearch for keyword and vector search, and maps species, historical bird names, counties, observers, and articles in Neo4j. An MCP server answers questions with citations to volume and page.

## Status

Early development.

## Data

The PDFs and the reference data are not in this repository. Point the pipeline at a local copy.

## Extract text chunks

Extraction reads each `<year>-<issue>.pdf` with Docling's layout model and the PDF's existing text layer. It writes one JSON Lines file per issue to `data/chunks/<year>-<issue>.jsonl`. Docling is an optional extra, so the default install skips it and its model weights.

```sh
uv sync --extra extract
uv run loon-extract /path/to/pdfs            # or --out <folder>
```

The first run downloads Docling's layout and table models. Each chunk is text from one page, in reading order, without the running header or footer:

| Field | Meaning |
|---|---|
| `id` | `<year>-<issue>-p<pdf page>-<position on page>`; the same on every run |
| `journal` | *The Flicker* before 1964, *The Loon* from 1964 |
| `year`, `volume`, `issue` | volume is the year minus 1928 |
| `pdf_page` | 1-based page in the PDF |
| `printed_page` | page number printed on the page, or `null` |
| `page_source` | `header`: read from the running header or footer; `inferred`: between two header pages that agree; `none` |
| `heading` | the heading the text falls under, carried across pages |
| `kind` | `text`, or `table` for a Markdown table |
| `text` | up to about 1,500 characters |

The log prints, per issue, how many pages got their printed page number each way. To run the extractor in the test suite, set `LOON_PDF_DIR` to a folder of PDFs:

```sh
LOON_PDF_DIR=/path/to/pdfs uv run pytest tests/test_extract_integration.py
```

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```
