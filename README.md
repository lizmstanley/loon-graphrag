# loon-graphrag

Hybrid search and a knowledge graph over *The Flicker* (1929-1963) and *The Loon* (1964-present), the journal of the Minnesota Ornithologists' Union.

The journal exists as scanned PDFs with no search. This project extracts layout-aware text from them, indexes it in OpenSearch for keyword and vector search, and maps species, historical bird names, counties, observers, and articles in Neo4j. An MCP server answers questions with citations to volume and page.

## Status

Early development.

## Data

The PDFs and the reference data are not in this repository. Point the pipeline at a local copy.

## Download journal PDFs

The Minnesota Ornithologists' Union publishes the journal archive on [moumn.org](https://moumn.org/loon/?family=issues), one PDF per year. `loon-fetch` downloads the public years into `data/pdfs/<year>.pdf`:

```sh
uv run loon-fetch 1957                  # one year
uv run loon-fetch 1950-1959             # a range, both ends included
uv run loon-fetch 1950-1959 --dry-run   # list what would be downloaded, and how many
uv run loon-fetch --all                 # every public year, about 11 GB
```

The MOU site runs on shared hosting with bandwidth limits. Fetch only the years you need, and use `--all` only when you need the whole archive.

- One request at a time, 5 seconds apart. Server errors are retried with a longer wait. The run stops after 3 files in a row fail.
- A file already in the folder is not downloaded again. `--force` downloads it again. `--cache <folder>` picks another folder.
- The current year and the year before are for MOU members only. They are skipped with a message. No login is ever attempted.
- A year with no public PDF is recorded as missing. A year the issues page does not list is not requested.
- The command exits non-zero if any file failed. Run it again to retry those files.
- A rerun after an interruption picks up where it stopped. A download writes to `<year>.pdf.part` and is renamed only when complete.

`data/pdfs/manifest.json` records each year's URL, size, SHA-256, download time, and status (`downloaded`, `missing`, or `failed`).

`loon-extract` reads one PDF per issue (`<year>-<issue>.pdf`), so it does not read these whole-year files yet.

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

## Index chunks in OpenSearch

`docker compose up -d` starts OpenSearch and OpenSearch Dashboards 3.10.0 on this machine only: OpenSearch at <http://localhost:9200>, Dashboards at <http://localhost:5601>. Security is off, so the ports bind to 127.0.0.1. Data lives in the `opensearch-data` volume; `docker compose down -v` deletes it.

Indexing reads the chunk files and the reference data in `data/reference/`. The embedding model is an optional extra:

```sh
uv sync --extra embed
uv run loon-index                       # data/chunks; or loon-index <folder>
uv run loon-index --model <name>        # another sentence-transformers model
```

The first run downloads the model, `BAAI/bge-small-en-v1.5` by default (384 dimensions). `loon-index` creates the `loon-chunks-v1` index behind the `loon-chunks` alias if it is missing, then indexes each chunk under its chunk ID, so a rerun replaces documents in place. It deletes an issue's documents whose IDs its chunk file no longer holds. It logs documents per issue and section. The index records its model, and `loon-index` stops when `--model` names another one: delete `loon-chunks-v1` and run it again to switch.

Each document holds the chunk fields above, plus:

| Field | Meaning |
|---|---|
| `section` | `seasonal_report` when the printed page falls in a range `seasonal_report_pages.jsonl` gives for that volume, `article` otherwise, `unknown` with no printed page |
| `embedding` | the chunk text's vector, unit length, cosine similarity |

`text` and `heading` match current and historical bird names alike: a search for "Long-tailed Duck" finds "Oldsquaw". The names come from `src/loon_graphrag/historical_names.txt` and from species in `clements.jsonl` whose `alpha` name differs from `bird_name`. Synonyms apply at search time, so a rerun of `loon-index` updates them without reindexing. To see a name's search terms:

```sh
curl -s localhost:9200/loon-chunks/_analyze -H 'content-type: application/json' \
  -d '{"analyzer": "journal_search", "text": "Oldsquaw"}'
```

The integration tests index synthetic chunks into the OpenSearch at `OPENSEARCH_URL` (default `http://localhost:9200`) and skip when it is unreachable.

## Search

`loon-search` takes a question in plain words and prints the best-matching passages, each with its citation and section, query terms in bold:

```sh
uv sync --extra embed
uv run loon-search "Roseate Spoonbill Bloomington"
uv run loon-search "loons nesting on rafts" --years 1964-1990 --section article
uv run loon-search "Oldsquaw" --journal "The Flicker" --size 5
```

Each result reads `<rank>. *The Loon* Vol. 90, No. 4 (2018), p. 141 · <section>`, then the heading and up to two passages from the chunk.

Each query runs two searches at once and merges them:

- Keyword search on the chunk text and heading. It tolerates a wrong letter in a word of three to five letters and two in a longer word, so OCR misreads still match. Words of one or two letters, such as initials, must match exactly. It finds current and historical bird names alike.
- Vector search on the query's embedding, which finds passages that describe the idea in other words. The query is embedded with the model the index records, so it always matches the indexed vectors.

The `loon-chunks-hybrid` search pipeline merges the two lists with reciprocal rank fusion: a passage scores by its rank in each list, not by raw scores that are not comparable. `loon-index` creates or updates the pipeline.

| Option | Meaning |
|---|---|
| `--years` | a year or a range, such as `1957` or `1950-1959` |
| `--journal` | `The Flicker` or `The Loon` |
| `--section` | `seasonal_report`, `article`, or `unknown` |
| `--size` | results to print, 10 by default, at most 100 |

A chunk with no printed page number cites its PDF page instead, as in `PDF p. 5`.

Python code calls `loon_graphrag.search.search(client, embedder, query, filters)`, which returns `SearchResult` objects with the citation fields, the passage, and the fused score.

## Tag species on each chunk

`loon-tag` reads the chunk files and writes, for each chunk, the bird species it mentions to `data/tags/<year>-<issue>.jsonl`. It reads `aou.jsonl` and `clements.jsonl` from `data/reference/` for the names, and never the species index, so tagging works without it.

```sh
uv run loon-tag                         # data/chunks to data/tags
uv run loon-tag <folder> --out <folder>
```

A name resolves to its current species through:

- the current checklist name, and its forms ("Redpoll (Hoary)" tags Redpoll);
- historical names: `src/loon_graphrag/historical_names.txt`, then `clements_name` in `aou.jsonl` and the earlier names in `clements.jsonl` (see the search synonyms above). The curated file wins, so "Common Moorhen" tags Common Gallinule;
- four-letter banding codes built from the checklist names by the banding rule ("COLO", "BCCH"), written in capitals and standing apart from other capitalized words. A code two species share is left out;
- a name one letter off for OCR slips ("Chickadce"), on names of 7 letters or more, when no exact name fits. A one-word slip next to a capitalized word is skipped, since that is how a surname reads;
- the printed index's group-first form, "Tanager, Scarlet".

Case, spacing, hyphens, apostrophes, and plurals don't matter: "WOOD PEWEE", "Wood-Pewees", "Ross' Goose", and "Snow Geese" all match. A name can't run across punctuation or a line break. "The Loon", "THE FLICKER", and "Flicker, Vol." are the journal, not birds. A name split into two species ("Traill's Flycatcher") tags both.

A bare group word that the printed index uses as a heading, such as "ducks" or "Warbler", becomes a group tag, not a species. Groups come from the part of each `aou.jsonl` `alpha` name before the comma.

Each line of a tag file holds the chunk's `chunk_id`, `year`, `volume`, `issue`, `printed_page`, `page_source`, and `heading`, then `species` and `groups`. Each tag has the name, a `confidence` from 0 to 1, and its `mentions`: the name as written, its `position`, and its `match` (`current`, `historical`, `banding`, or `fuzzy`). A position is one of:

| Position | Where the name is |
|---|---|
| `title` | the chunk's heading, on the first chunk under it |
| `running_heading` | the heading, on later chunks that carry it on |
| `list` | at the start of a line, as in a seasonal report, or in a table |
| `caption` | on a line that starts with "Figure", "Photo", or "Plate" |
| `body` | anywhere else in the text |

A mention's weight is its position weight times its match weight, lowered for a species name written in lower case or one that resolves to more than one species. A group word keeps its weight in lower case, since groups are mostly written as plurals like "ducks". A chunk's confidence in a species combines its mentions as independent evidence, `1 - (1 - w1)(1 - w2)...`, and a tag is kept at the threshold or above. The weights, the threshold, and the tuning years are in `src/loon_graphrag/tag_settings.json`.

### Score and tune against the species index

`loon-tag-score` compares the tags with `species_pages.jsonl` by volume and printed page. It scores only pages some chunk cites, so a page the extractor skipped doesn't count against tagging. It also skips the printed index at the back of a volume (headings starting "Index to"): it lists most species as sub-entries such as "Common, 15" under "Grackle", which name no species on their own.

```sh
uv run loon-tag-score                   # read data/tags
uv run loon-tag-score --tune            # tune on data/chunks and rewrite tag_settings.json
uv run loon-tag                         # then tag again with the new settings
```

It prints precision, recall, and F1 for species and for groups, for all pages, the tuning years, the held-out years, each journal, and each issue. Then it lists the species most often missed or extra, and the pages with the most disagreements.

- Index names resolve the same way tags do, so a renamed species still matches. Group headings in the index ("Duck") score against group tags only.
- Rows with year 0 and rows with no name are left out and counted, as are index names that resolve to nothing.
- In some issues the index's page numbers sit a fixed number of pages from the printed page numbers. Each issue is scored at the shift, up to 6 pages either way, that agrees best with the index, when it beats no shift by at least 0.2 in F1. The report prints each issue's shift.
- `--tune` changes one setting at a time over a grid, keeps a change only when species F1 on the tuning years goes up, and stops when a pass changes nothing. A current-name match keeps weight 1, and a capitalized name in body text must still reach the threshold under every match kind. Without that rule, tuning learns to drop historical names, because the species index leaves out many of the pages that use them. The tuning years are the years ending in 4 or 7, and every other year is held out, so the held-out score comes from years tuning never read.

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```
