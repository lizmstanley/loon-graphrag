# Pipeline and CLI reference

Step-by-step commands and options for downloading, extracting, indexing, searching, scoring, tagging, and answering over the archive.
Back to [README](../README.md).

## Data

The PDFs and the reference data are not in this repository. `loon-fetch` downloads the PDFs and the MOU reference data from moumn.org (see [Download the MOU reference data](#download-the-mou-reference-data)), and `loon-fetch-names` downloads the bird name files.

## Download journal PDFs

The Minnesota Ornithologists' Union publishes the journal archive on [moumn.org](https://moumn.org/loon/?family=issues), one PDF per year. `loon-fetch` downloads the public years into `data/pdfs/<year>.pdf`:

```sh
uv run loon-fetch 1957                  # one year
uv run loon-fetch 1950-1959             # a range, both ends included
uv run loon-fetch 1950-1959 --dry-run   # list what would be downloaded, and how many
uv run loon-fetch --all                 # every public year, about 1.2 GB
```

The MOU site runs on shared hosting with bandwidth limits. Fetch only the years you need, and use `--all` only when you need the whole archive.

- One request at a time, 5 seconds apart. Server errors are retried with a longer wait. The run stops after 3 files in a row fail.
- A file already in the folder is not downloaded again. `--force` downloads it again. `--cache <folder>` picks another folder.
- The current year and the year before are for MOU members only. They are skipped with a message. No login is ever attempted.
- A year with no public PDF is recorded as missing. A year the issues page does not list is not requested.
- The command exits non-zero if any file failed. Run it again to retry those files.
- A rerun after an interruption picks up where it stopped. A download writes to `<year>.pdf.part` and is renamed only when complete.

`data/pdfs/manifest.json` records each year's URL, size, SHA-256, download time, and status (`downloaded`, `missing`, or `failed`).

### Download newsletter PDFs

The MOU publishes *Minnesota Birding* on [moumn.org](https://moumn.org/newsletter/issues/index_99.php), one PDF per issue, about six a year since March 2013. `--publication newsletter` downloads the public issues into `data/newsletter/pdfs/minnesota-birding-<year>-<month>.pdf`:

```sh
uv run loon-fetch --publication newsletter 2022        # every listed issue of 2022
uv run loon-fetch --publication newsletter --all       # every public issue, 67 in 2026
```

The same pacing, members-only window, retries, and manifest apply. A year counts as public by the same rule as the journal, so in 2026 the public issues run through November 2024. Only issues the newsletter page lists are requested; a year with none fetches nothing.

## Download the MOU reference data

The species index, the article index, the issue and seasonal report pages, the seasonal report accounts, and the state checklist all come from public pages on moumn.org. `--reference mou` reads them and writes the reference files the index, graph, and scoring commands read:

```sh
uv run loon-fetch --reference mou                 # data/reference
uv run loon-fetch --reference mou --out <folder>  # another folder
```

| Public page | File |
|---|---|
| The journal's page viewer, [`view_frame_99.php`](https://moumn.org/loon/view_frame_99.php?op=atomz&block=1&year=1929), which lists each volume's issue start pages and last page, and each seasonal report's pages | `issue_pages.jsonl`, `seasonal_report_pages.jsonl` |
| The [Seasonal Report Archive](https://moumn.org/loon/reports/index_99.php) and each season's page | `seasonal_reports.jsonl` |
| The [species index by family](https://moumn.org/loon/), one page per family | `article_index.jsonl` |
| The [species index](https://moumn.org/loon/index_ref_99.php), one page per species | `species_pages.jsonl` |
| The Records Committee's [annotated checklist](https://moumn.org/mourc/MOURC%20Checklist.pdf) | `MOURC Checklist.pdf`, then `state_checklist.jsonl` (see [State checklist](#state-checklist)) |

`counties.jsonl`, Minnesota's 87 counties with the MOU's regions, is in the repository at `src/loon_graphrag/counties.jsonl`, and the command copies it to the same folder.

About 870 pages, one request at a time, 5 seconds apart: a first run takes about 75 minutes. Each page is saved under `data/reference/mou-pages/` (`--cache` picks another folder), so a rerun after an interruption asks only for pages it lacks, and a rerun with every page saved makes no request. `--force` asks for every page again. Volumes in the members-only window are left out: their issue and report pages, the seasonal reports they print, and their species and article index rows. The species index lists most species by name; a form such as "Redpoll (Hoary)" has index pages too, so every name the article index and the accounts use is asked for as well.

Group headings such as "Duck" are not on any public page, so `species_pages.jsonl` has no group rows, and `loon-tag-score` scores no group tags against the index.

## Download bird names

Tagging, search synonyms, the state checklist, and the graph read three name files in `data/reference/`. `loon-fetch-names` downloads two public checklists and writes them:

```sh
uv run loon-fetch-names                        # data/reference; or --reference <folder>
uv run loon-fetch-names --force                # download the checklists again
```

| File | Source |
| --- | --- |
| `aou.jsonl` | The American Ornithological Society's [Check-list of North and Middle American Birds](https://checklist.americanornithology.org/taxa/), its current edition as CSV: one row per species, in checklist order. The English family name and `clements_name` come from the Clements species with the same scientific name. The forms, hybrids, spuhs, and slash the AOS lists no row for come from `src/loon_graphrag/extra_taxa.tsv`, each after the species it names. |
| `clements.jsonl` | The eBird/Clements checklist, 2025 edition, from the Cornell Lab of Ornithology's [eBird API](https://documenter.getpostman.com/view/664302/S1ENwy59), which serves it as CSV with no key. Species only. The checklist gives current names only, so this file holds no earlier names; `historical_names.tsv` does. |
| `families.jsonl` | `src/loon_graphrag/families.jsonl`, copied: each family label the journal prints, with the checklist family it means. |

The two CSVs are saved to `data/checklists/` and read from there on a rerun, so a run sends two requests, 5 seconds apart, with a longer wait before each retry of a server error, and no login. No reference file is written when a download or a check fails.

The command warns about each row of `historical_names.tsv` whose current name the checklists lack, since tagging then leaves it out, and each `families.jsonl` family that no `aou.jsonl` row has. It stops with an error when a download lacks a checklist column, as a sign-in or error page does, and then keeps the cached copy; when an `extra_taxa.tsv` row follows a species the AOS no longer lists; or when an AOS family has no Clements species.

The AOS publishes a supplement each summer that renames, splits, and lumps species; its site serves only the current edition. After one:

1. Run `loon-fetch-names --force`.
2. Fix each warning or error: add a `historical_names.tsv` row for each name the AOS retired, so the journal's name still resolves, and point `extra_taxa.tsv` and `families.jsonl` at the new names.
3. To move to a newer Clements edition, change the `version` in `CLEMENTS_URL` in `src/loon_graphrag/checklists.py`. The 2026 edition folds the AOS family Icteriidae (Yellow-breasted Chat) into Icteridae, so the command stops on it until the AOS does the same.
4. Rerun `loon-tag`, then `loon-index` and `loon-graph --rebuild`.

## Extract text chunks

Extraction reads each whole-year `<year>.pdf` and single-issue `<year>-<issue>.pdf` with Docling's layout model and the PDF's existing text layer. It writes one JSON Lines file per PDF to `data/chunks/<year>.jsonl` or `data/chunks/<year>-<issue>.jsonl`. A folder can hold both kinds; each is extracted, with distinct chunk IDs. A newsletter PDF, `minnesota-birding-<year>-<month>.pdf`, writes a chunk file of the same name. Docling is an optional extra, so the default install skips it and its model weights.

```sh
uv sync --extra extract
uv run loon-extract data/pdfs                # or --out <folder>
uv run loon-extract data/pdfs --force        # extract PDFs that already have a chunk file too
uv run loon-extract data/newsletter/pdfs --out data/newsletter/chunks
```

A PDF whose chunk file already exists is skipped, so a rerun after an interruption picks up where it stopped. The log says how many were skipped. `--force` extracts them again. A PDF Docling can't convert is logged with the reason and gets no chunk file. The run goes on to the next PDF and exits non-zero at the end. The first run downloads Docling's layout and table models. Each chunk is text from one page, in reading order, without the running header or footer:

| Field | Meaning |
|---|---|
| `id` | `<file name>-p<pdf page>-<position on page>`, such as `1957-p91-0`, `1957-3-p5-0`, or `minnesota-birding-2022-11-p4-0`; the same on every run |
| `publication` | `journal` or `newsletter` |
| `journal` | the title cited: *The Flicker* before 1964, *The Loon* from 1964, *Minnesota Birding* for the newsletter |
| `year`, `volume` | volume is the year minus 1928; `null` for the newsletter, which is cited by month |
| `issue` | issue number, or `null` when no page shows it; a combined issue such as Numbers 3, 4 gives its first number. For the newsletter, the month in its file name |
| `issue_source` | `file_name`: from `<year>-<issue>.pdf` or the newsletter's file name; `front_matter`: the issue's cover or masthead prints the number; `boundary`: the year's four issues are told apart by their running-header dates and numbered in order; `none` |
| `pdf_page` | 1-based page in the PDF |
| `printed_page` | page number printed on the page, or `null` |
| `page_source` | `header`: read from the running header or footer; `inferred`: between two header pages that agree; `none` |
| `heading` | the heading the text falls under, carried across pages within an issue |
| `kind` | `text`, or `table` for a Markdown table |
| `text` | up to about 1,500 characters |

In a whole-year PDF, an issue runs from the first page that names it, by a printed number or a running-header date, to the last. Pages between two issues, such as a back cover and the next cover, get no issue. When no page prints an issue's number, it is numbered by position only when the year shows all four issues and every printed number agrees; years that skipped an issue get `null` instead of a guess.

The log prints, per PDF, how many pages got their printed page number and their issue each way. To run the extractor in the test suite, set `LOON_PDF_DIR` to a folder of PDFs:

```sh
LOON_PDF_DIR=/path/to/pdfs uv run pytest tests/test_extract_integration.py
```

## Index chunks in OpenSearch

`docker compose up -d opensearch dashboards` starts OpenSearch and OpenSearch Dashboards 3.10.0 on this machine only: OpenSearch at <http://localhost:9200>, Dashboards at <http://localhost:5601>. Security is off, so the ports bind to 127.0.0.1. Data lives in the `opensearch-data` volume; `docker compose down -v` deletes it.

Indexing reads the chunk files and the reference data in `data/reference/`. The embedding model is an optional extra:

```sh
uv sync --extra embed
uv run loon-index                       # data/chunks; or loon-index <folder>
uv run loon-index --model <name>        # another sentence-transformers model
```

The first run downloads the model, `BAAI/bge-small-en-v1.5` by default (384 dimensions). `loon-index` creates the `loon-chunks-v1` index behind the `loon-chunks` alias if it is missing, then indexes each chunk under its chunk ID, so a rerun replaces documents in place. It deletes a chunk file's documents whose IDs the file no longer holds, matching on the chunk ID's file-name prefix, so a year file, an issue file, and a newsletter file of the same year never delete each other's documents. It logs documents per chunk file and section. The index records its model, and `loon-index` stops when `--model` names another one: delete `loon-chunks-v1` and run it again to switch.

`loon-setup` indexes a chunk file only when the index doesn't hold exactly its chunk IDs, and the accounts only when it doesn't hold exactly theirs, so a rerun embeds only what's new. It can't see text that changed under the same IDs, so after `loon-extract --force` or a change to how accounts are read, run `loon-index` (or `loon-index --accounts`) yourself.

The journal and the newsletter share the one index. Index each chunk folder:

```sh
uv run loon-index                            # the journal, data/chunks
uv run loon-index data/newsletter/chunks     # the newsletter
```

An index built before the newsletter gains the `publication` field on the next `loon-index` run, which sets it to `journal` on every document that lacks it. Nothing is embedded again. A document without the field still counts as the journal.

Each document holds the chunk fields above, plus:

| Field | Meaning |
|---|---|
| `publication` | `journal` or `newsletter`; `journal` for a chunk file extracted before the field existed |
| `section` | `seasonal_report` when a journal page falls in a range `seasonal_report_pages.jsonl` gives for that volume, `article` otherwise, `unknown` with no printed page. Newsletter pages are never `seasonal_report` |
| `embedding` | the chunk text's vector, unit length, cosine similarity |

`text` and `heading` match current and historical bird names alike: a search for "Canada Jay" finds "Gray Jay". The names come from `src/loon_graphrag/historical_names.tsv` (see [Build the graph](graph.md#build-the-graph)) and from species in `clements.jsonl` whose `alpha` name differs from `bird_name`. Synonyms apply at search time, so a rerun of `loon-index` updates them without reindexing. To see a name's search terms:

```sh
curl -s localhost:9200/loon-chunks/_analyze -H 'content-type: application/json' \
  -d '{"analyzer": "journal_search", "text": "Gray Jay"}'
```

The integration tests index synthetic chunks into the OpenSearch at `OPENSEARCH_URL` (default `http://localhost:9200`) and skip when it is unreachable.

### Seasonal report species accounts

Each seasonal report files one account per species, such as Lesser Black-backed Gull in the Fall 1984 report. The accounts are the ones in the MOU's public [Seasonal Report Archive](https://moumn.org/loon/reports/index_99.php), which `loon-fetch --reference mou` saves as `seasonal_reports.jsonl` in `data/reference/`, and go into the same index as their own documents, so a question about where and when a bird was seen in a season can land on the one account:

```sh
uv run loon-index --accounts            # data/reference; or --reference <folder>
```

Only the reports from 1964 that the 2024 volume or an earlier one printed load. The 2025 volume, which prints the summer, fall, and winter 2024 reports, is for members only, so those three reports stay out too. *The Flicker*'s reports name observers in full in running prose, and no rule here takes those names out reliably, so its years stay out. The page chunks still cover them.

Observer names and initials stay out of the index. The text names observers by initials after each record ("10/12 Carlton LAW"), and sometimes in full ("Photo by ..."), so before indexing, three rules take out:

1. upper-case initials such as `KE`, `MNv`, or `SLC`. Agency and count abbreviations (`CBC`, `NWR`, `WMA`, `DNR`, and a few more) stay, and so do a road code before a number (`CR 54`) and a direction before "of" or a name (`NE of Waskish`).
2. an initial or two before a surname, such as `J. Smith`, even when the surname is also a county (`J. Morrison`). `L.` before a lake's name stays (`L. Superior`). A lake's name is one the file also writes as `Lake <name>`.
3. a given name from `src/loon_graphrag/given_names.txt` before a surname, unless a place word follows it (Theodore Wirth Park) or it's one of a few places named for a person (Carlos Avery).

On the whole file the rules take out 236,215 initials, 1,518 initial-and-surname names, and 590 full names. What's left that looks like initials is the kept abbreviations and directions, `L.` before a lake, and a few places named for a person and written with initials (T. S. Roberts Sanctuary, O. L. Kipp State Park). A full name whose given name isn't on the list stays, so the list grows from what the data shows. `loon-index --accounts` logs each count and the words left that look like initials or an initial and a surname.

An account document has the chunk fields, with `kind` `account`, `heading` the species as the report filed it, and `text` the species, season, and account. Its `year`, `volume`, and `issue` are the volume and issue that printed the report, and its `printed_page` and `last_page` are the report's pages, since the reference file gives no page for one account. `report` names the season, such as `Fall 1984`. A rerun replaces each account in place and deletes the accounts the file no longer holds.

## Search

`loon-search` takes a question in plain words and prints the best-matching passages, each with its citation and section, query terms in bold:

```sh
uv sync --extra embed
uv run loon-search "Roseate Spoonbill Bloomington"
uv run loon-search "loons nesting on rafts" --years 1964-1990 --section article
uv run loon-search "Gray Jay" --journal "The Loon" --size 5
uv run loon-search "Snowy Owl irruption" --publication newsletter
```

Each result reads `<rank>. *The Loon* Vol. 90, No. 4 (2018), p. 141 · <section>`, then the heading and up to two passages from the chunk. A chunk whose issue is unknown leaves out `No.`, and one with no printed page cites its PDF page. A newsletter result reads `*Minnesota Birding*, November 2022, p. 4`. A species account cites its report: `*The Loon* Vol. 57, No. 1 (1985), pp. 18-40, Fall 1984 seasonal report`. Search covers both publications, and page chunks and accounts alike, unless `--publication` or `--kind` names one.

Each query runs two searches at once and merges them:

- Keyword search on the chunk text and heading. It tolerates a wrong letter in a word of three to five letters and two in a longer word, so OCR misreads still match. Words of one or two letters, such as initials, must match exactly. It finds current and historical bird names alike.
- Vector search on the query's embedding, which finds passages that describe the idea in other words. The query is embedded with the model the index records, so it always matches the indexed vectors.

The `loon-chunks-hybrid` search pipeline merges the two lists with reciprocal rank fusion: a passage scores by its rank in each list, not by raw scores that are not comparable. `loon-index` creates or updates the pipeline.

Years and seasons in the question become filters, and only the other words are searched:

| In the question | Searches volumes | Also |
|---|---|---|
| a year, as in "Canada Jay 1990" | 1990 and 1991 | 1990 ranks first in keyword search |
| a range, "1950-1959", "1950-59", or "1950 to 1959" | 1950 to 1959 | |
| a decade, "1950s" | 1950 to 1959 | |
| a season with a year, "Fall 1984" or "fall of 1984" | 1984 and 1985 | seasonal reports only |
| a season with a range, "winter 1984-85" | 1984 to 1986 | seasonal reports only |

A year reaches the next volume because a sighting late in the year can be printed in the next year's reports, and every seasonal report is printed in its season's year or the next. A season keeps its word in the search, since it tells apart the reports one volume prints. Seasons are spring, summer, fall, and winter. A question with several dates searches the span from the first year to the last, ranks no year first, and limits to seasonal reports only when every date is a season. Only years from 1929 to this year count, so other four-digit numbers stay words. A place name that ends in a season word reads as a season when a year follows it: "Cold Spring 1990" searches the spring 1990 reports. `--years` and `--section` win over what the question names, and the MCP server's `first_year` and `last_year` do too. `loon-ask` and the MCP server search the same way.

| Option | Meaning |
|---|---|
| `--years` | a year or a range, such as `1957` or `1950-1959` |
| `--journal` | `The Flicker` or `The Loon` |
| `--publication` | `journal` or `newsletter`; both by default |
| `--section` | `seasonal_report`, `article`, or `unknown` |
| `--kind` | `page` for page chunks or `account` for seasonal report species accounts; both by default |
| `--size` | results to print, 10 by default, at most 100 |

A chunk with no printed page number cites its PDF page instead, as in `PDF p. 5`.

Python code calls `loon_graphrag.search.search(client, embedder, query, filters)`, which returns `SearchResult` objects with the citation fields, the printed page's `page_source`, the passage, and the fused score.

### Score search

`loon-search-score` builds a fixed set of questions from the reference data, runs each through search limited to the journal's page chunks, and scores the results against the pages the species index names. [The evaluation design](design/graph-seed-and-eval.md#evaluation-set) has the details.

```sh
uv sync --extra embed
uv run loon-search-score                          # data/chunks, data/reference, data/eval
uv run loon-search-score --label baseline         # save the run as data/eval/runs/baseline.json
uv run loon-search-score --compare baseline       # print each metric's change since that run
uv run loon-search-score --regenerate             # build the question set again
uv run loon-search-score --accounts --label accounts  # rank species accounts too
```

Scores stay on page chunks by default, so they compare with earlier runs. `--accounts` ranks species accounts too: each account is its own entry, and it's relevant when its report's pages hold one of the question's pages and, for a species question, it's about that species. Recall counts each relevant page once, however many entries cite it. Save that run under its own label.

There are five kinds of question:

| Kind | Query | Relevant pages |
|---|---|---|
| `article` | an `article_index` headline that no other article shares, leaving out the Records Committee proceedings | the article's pages |
| `species-year` | "Canada Jay 1990" | the species' `species_pages` pages that year |
| `historical-name` | "Gray Jay 1990", from a renamed or lumped name in `historical_names.tsv`, for years before the change its note gives | the current species' pages that year |
| `seasonal-report` | "Winter 2017 seasonal report" | the report's pages, in the volume that printed it |
| `species-season` | "Canada Jay Winter 2017" | the species' pages inside that report |

Index names resolve as tags do. Group headings such as "Duck", names that resolve to no single species, `species_pages` rows with year 0, and seasonal reports with a blank season or a first page of 0 make no questions.

A question is kept only when some chunk in the chunk folder cites each of its relevant pages, by a `header` or `inferred` printed page. In some years the issue start pages in `issue_pages.jsonl` sit several pages off the printed headers, so the chunks decide. Then up to `--per-stratum` questions (20 by default) are drawn per kind and decade, with `--seed`. The set is written to `data/eval/questions.json` with each question's source rows, and later runs reuse it. It is built again with `--regenerate`, or when the chunk files, the seed, or the sample size change. The questions come from the MOU's index, so they stay under `data/`.

Each query takes search's top 10 chunks and collapses them to distinct pages, so three chunks from one page count once. A page is relevant when its volume and printed page are among the question's pages. A chunk with no printed page is never relevant.

| Metric | Meaning |
|---|---|
| `hit_at_1`, `hit_at_10` | share of questions with a relevant page first, or anywhere |
| `recall_at_10` | share of a question's relevant pages found, averaged |
| `mrr_at_10` | mean of 1 over the rank of the first relevant page, 0 when none |

Each metric is printed for all questions, held-out and tuning years (`tune_years` in `tag_settings.json`), each journal, each kind, each kind per journal, and each kind in held-out and in tuning years. Then it counts the pages returned by page source (`header`, `inferred`, `none`) and how many were relevant, since an inferred page can be off by one. It also prints the questions left out per kind for a page no chunk cites.

A label is letters, digits, `.`, `_`, and `-`, and a saved run is never overwritten. `--compare` refuses a run made on another question set or with other tuning years, since its numbers aren't comparable. The search runs against the index at `--url` and `--index`, so score after `loon-index` has indexed the chunk folder.

## Choose the model

`loon-ask`, `loon-ask-score`, and `loon-subjects` call a language model. It can be Claude through Anthropic's API, any service that takes OpenAI chat completions requests, such as OpenAI or Gemini, or a model running on your own computer through Ollama or LM Studio. Choose once:

```sh
uv run loon-model-setup
```

It asks for the provider, the model, and the key, which it hides as you type, then sends one small test request. Only when that succeeds does it save the choice in `.env` in the current folder, readable only by you. Git ignores `.env`. The key is never logged or printed. Other lines in `.env`, such as `NEO4J_PASSWORD`, stay as they were. Every model command run from that folder uses the saved choice until you run setup again.

| Provider | Model | Address | Key |
|---|---|---|---|
| Claude | `claude-haiku-5-5` by default | Anthropic's | `ANTHROPIC_API_KEY`, or blank to use `ant auth login`'s profile |
| OpenAI | a name from its model list | `https://api.openai.com/v1` | required |
| Gemini | a name from its model list | `https://generativelanguage.googleapis.com/v1beta/openai` | required |
| Ollama | the name `ollama list` shows, after [installing Ollama](https://ollama.com/download) and `ollama pull <model>` | `http://localhost:11434/v1` | none |
| LM Studio | the name its server lists, after [installing LM Studio](https://lmstudio.ai), downloading a model, and starting its server | `http://localhost:1234/v1` | none |
| Another OpenAI-compatible service | its name | its address, ending before `/chat/completions` | optional |

Claude needs the Anthropic SDK: add `--extra model` to `uv sync`. The others need nothing extra.

Setup fills in each known address; press Enter to keep it. A local model needs no key and sends nothing off your computer. Each reply must follow a JSON schema, sent as `response_format`. Models under about 7B parameters often fail that, and a reply that breaks the schema goes back with the reason, up to 3 attempts, so a small local model can end with articles that got no valid answer. Start with a model of 7B parameters or more.

A variable set in your environment (`LOON_MODEL_PROVIDER`, `LOON_MODEL`, `LOON_MODEL_BASE_URL`, `LOON_MODEL_API_KEY`, `ANTHROPIC_API_KEY`) wins over the same one in `.env`. The address and key come as a pair: if your environment sets either, both come from it, so a key goes only to the address set beside it, and a key with no address is refused. `--model` overrides the model for one run. To switch provider or address, run setup again, since an exported `LOON_MODEL_PROVIDER` alone keeps the saved model. There is no key flag, since your shell would keep it in its history. With nothing saved, the commands use `claude-haiku-5-5`.

Replies are cached in `data/model_cache/` under a hash of the model and the request. For an OpenAI-compatible service the hash includes its address too, so a reply from one service is never reused for another, even under the same model name. Each run logs its tokens. It logs a dollar cost only for `claude-haiku-5-5`, the one model with a known price, and "no known price" for every other model.

## Ask a question

`loon-ask` answers a question in plain words from the journal and newsletter alone, and cites each claim to its page:

```sh
uv sync --extra embed --extra model     # --extra model only for Claude
uv run loon-ask "When was the first Lesser Black-backed Gull in Minnesota?"
uv run loon-ask "Where did Gray Jays nest?" --years 1964-1990 --journal "The Loon" --size 20
```

It runs the question through hybrid search, as `loon-search` does, with the same `--years`, `--journal`, and `--publication` filters, and sends each result's whole chunk text to the [chosen model](#choose-the-model) under its chunk ID and citation. `--size` is the number of passages, 10 by default. The reply must follow a JSON schema: a list of claims, each a sentence that cites the IDs of the passages that state it. Code checks the reply again: a claim that cites no passage, or cites an ID that wasn't sent, sends the reply back with the reason, up to 3 attempts, as `loon-subjects` does. When the passages don't hold the answer, the reply says so with no claims, and the command prints that instead of an answer. A search with no results asks no model.

It prints each claim with numbers for its sources, then the numbered citations, in `loon-search`'s form. The log prints the tokens and, for a model with a known price, the cost. Replies are cached in `data/model_cache/` beside `loon-subjects`' replies, keyed the same way, so asking again costs nothing.

Python code calls `loon_graphrag.ask.answer(model, retrieve, question)`, where `retrieve` is any function from the question to passages. Plain hybrid search is one; graph-expanded search can replace it.

### Score answers

`loon-ask-score` builds a question set from `article_index.jsonl`, answers each question from journal passages only, and scores the answers:

```sh
uv sync --extra embed --extra model     # --extra model only for Claude
uv run loon-ask-score                   # data/chunks, data/reference, data/eval
uv run loon-ask-score --regenerate      # build the question set again
```

Questions come from articles in held-out years (every year not in `tune_years` in `tag_settings.json`), so prompt changes can't be tuned on them. An article qualifies when the index gives it one species, some chunk cites each of its pages, and its headline states a checkable fact:

| Kind | Headline | Question |
|---|---|---|
| `first-state-record` | "Minnesota's First Cassin's Finch", "First State Record Neotropic Cormorant"; not a first for a season, month, age, form, county, or place, nor a first specimen | "When and where was the first Cassin's Finch found in Minnesota?" |
| `nesting` | names a nest, nesting, breeding, or a brood | "What did The Loon report in 1982 about Northern Hawk Owl nesting in Minnesota?" |
| `unusual` | names something unusual, rare, early, late, in winter, a record, or a sighting | "What unusual observation of Sprague's Pipit did The Loon report in 1979?" |

Articles that would ask the same question become one. Two from one year, such as two notes on a species nesting, make one question over all their pages. Across years, such as two first records of one species, the earliest stays. Up to `--per-kind` questions (14 by default) are drawn per kind with `--seed`. The set is written to `data/eval/ask_questions.json` and reused until `--regenerate`, or until the seed, the sample size, or the tuning years change. The questions come from the MOU's index, so they stay under `data/`.

Each question gets search's top `--size` journal passages, 10 by default, with no other filter. Then a second model call judges each claim against the passages it cites, and answers only whether they state it.

| Column | Meaning |
|---|---|
| `retrieved` | share of questions where search returned a passage from the article |
| `correct` | share of questions whose answer cites a page of the article |
| `not found` | questions the answer said the passages don't hold |
| `failed` | questions with no valid reply after 3 attempts |
| `claims` | claims in all the answers |
| `unsupported` | share of judged claims their cited passages don't support |

It prints these for all questions and for each kind, then the tokens and cost, both for this run and with no cache. Each answer, its claims, their citations, and the judge's verdicts go to `data/eval/ask_results.jsonl`.

## Tag species on each chunk

`loon-tag` reads the chunk files and writes, for each chunk, the bird species it mentions to a tag file of the same name in `data/tags/`. It reads `aou.jsonl` and `clements.jsonl` from `data/reference/` for the names, and never the species index, so tagging works without it.

```sh
uv run loon-tag                         # data/chunks to data/tags
uv run loon-tag <folder> --out <folder>
uv run loon-tag data/newsletter/chunks --out data/newsletter/tags
```

Newsletter tags are not scored: the species index covers the journal only.

A name resolves to its current species through:

- the current checklist name, and its forms ("Redpoll (Hoary)" tags Redpoll);
- historical names: `src/loon_graphrag/historical_names.tsv`, then `clements_name` in `aou.jsonl` and the earlier names in `clements.jsonl` (see the search synonyms above). The curated file wins, so "Common Moorhen" tags Common Gallinule;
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

It prints precision, recall, and F1 for species and for groups, for all pages, the tuning years, the held-out years, each journal, the held-out years of each journal and each decade, and each issue. Pages from chunks with no issue are scored together per year, as `<year> no issue`. Then it lists the species most often missed or extra, and the pages with the most disagreements.

- Index names resolve the same way tags do, so a renamed species still matches. Group headings in the index ("Duck") score against group tags only.
- Rows with year 0 and rows with no name are left out and counted, as are index names that resolve to nothing.
- In some issues the index's page numbers sit a fixed number of pages from the printed page numbers. Each issue is scored at the shift, up to 6 pages either way, that agrees best with the index, when it beats no shift by at least 0.2 in F1. The report prints each issue's shift.
- `--tune` changes one setting at a time over a grid, keeps a change only when species F1 on the tuning years goes up, and stops when a pass changes nothing. A current-name match keeps weight 1, and a capitalized name in body text must still reach the threshold under every match kind. Without that rule, tuning learns to drop historical names, because the species index leaves out many of the pages that use them. The tuning years are the years ending in 4 or 7, and every other year is held out, so the held-out score comes from years tuning never read.

## Decide which species each article is about

A species tag says a chunk names a bird. It can't tell the subject of a two-paragraph note documenting a first state record from a name in a list of other birds seen. `loon-subjects` groups each chunk file's chunks into its articles and notes, never running one across two issues, then asks the [chosen model](#choose-the-model) which tagged species each one is about and what kind of record it reports.

```sh
uv run loon-model-setup                 # once; see Choose the model
uv run loon-subjects --dry-run          # list the articles and what would be sent, free
uv run loon-subjects                    # data/chunks and data/tags to data/subjects
uv run loon-subjects --model claude-sonnet-5-5
```

It reads the chunk files and the tag files `loon-tag` writes, with the same names. An article starts where the chunk heading changes, and runs over the pages its heading carries on to. A heading for a part of an article, such as "Methods" or "Literature Cited", stays in the article before it. A title whose only text is "by" runs on under the author line, which extraction sometimes reads as a heading. So does a mixed-case heading ending in a colon, such as "Lincoln Sparrow:", which is a label in the text. Text on seasonal report pages is left out, since it is lists that the tags already cover, except an article's text that runs on to a report's first page under its own heading. The printed volume index is left out too. Seasonal report pages come from `seasonal_report_pages.jsonl` in `data/reference/`. Without that file, everything is sent and the command says so. It never reads the species index.

Notes printed under one section heading carry their titles inline in the text, since extraction gives them no heading of their own. Such a run splits into one article per note, headed by the note's title. A note opens at a paragraph that starts with a title in capitals of at least two words and ten letters, then a dash or the text run straight on, as in "RUFF AT CARLOS AVERY - On". A title of five words or more always opens a note. A shorter one opens a note only after a line of asterisks or an author's address (a line that ends in a ZIP code or a state or province name, with two commas near its end), since an annotated species list inside one article titles its entries the same way. A note on a chunk with no printed page has no page to cite, so it stays in the note before it, which then keeps the run's heading. A run that opens with such a title takes it as its heading. Each subject cites the page where its text starts. A species that is the subject of notes starting on different pages appears once for each page.

An article's candidates are the species tagged on its chunks. The model sees the citation, heading, candidates, and text, with a marker at each printed page, and must choose subjects from the candidates. A subject is a species the heading names or the article is mainly about. Species listed as also seen, the birds of a trip list, and species named in passing are not subjects. An article with no candidates isn't sent. The reply must follow a JSON schema, and is checked again in code. An invalid reply is sent back with the reason, up to 3 attempts.

Each line of `data/subjects/<year>.jsonl` or `data/subjects/<year>-<issue>.jsonl`, named after its chunk file, holds one article:

| Field | Meaning |
|---|---|
| `article_id` | the ID of its first chunk; a note that opens partway through a chunk adds `#` and the paragraph's position in the chunk, as in `1984-4-p55-0#2` |
| `year`, `volume`, `issue`, `first_page`, `last_page`, `heading` | its citation; `issue` is null when unknown |
| `chunk_ids`, `candidates` | its chunks and the species tagged on them |
| `status` | `answered`; `no_candidates`, not sent; or `failed`, with the last `error` |
| `subjects` | per subject species, the `page` where its text starts, its `record_kinds`, and the `counties` the text names |
| `model`, `input_tokens`, `output_tokens`, `cached` | what answered, the tokens it took, and whether this run read it from the cache |

A record kind is one of `first_state_record`, `rare_record`, `nesting`, `unusual_date`, `high_count`, `behavior`, `status_or_study`, or `other`.

Each valid reply is cached in `data/model_cache/`, keyed by a hash of the model and everything the request sends, so a rerun pays only for articles that changed. The command exits non-zero when an article got no valid reply. Run it again to retry those.

The log prints, per chunk file, the articles sent, the tokens, and the cost in dollars, both for this run and with no cache. The default model, `claude-haiku-5-5`, costs $0.10 per million input tokens and $0.50 per million output tokens. `--dry-run` prints the characters each issue would send, about 4 to a token. The five sample issues send 80 articles and about 365,000 characters. A live run with no cache took about 234,000 input and 40,000 output tokens, thinking included: $0.04, about a cent per issue. The full archive took about 21.0 million input and 3.6 million output tokens with no cache: $3.93.

`--examples <file>` shows the model worked examples before each article. Each line holds an article's `year`, `issue`, `heading`, `first_page`, `last_page`, `candidates`, and `text`, and the `answer` it should get, as `{"subjects": [...]}`. Examples come only from tuning years, and the command refuses one from a held-out year, so the held-out score never sees its own answers. The file holds journal text, so keep it under `data/`.

### Score against the species index

`loon-subjects-score` compares the subjects with `article_index.jsonl` by volume and page:

```sh
uv run loon-subjects-score              # read data/subjects
```

An index entry belongs to the article whose pages hold its first page, the one that starts latest when two do. Articles that start on the same page score as one, as two notes sharing a page do. It scores only articles the index has an entry for, since the index leaves out many articles, most of all after 2000.

It prints precision, recall, and F1 on the held-out years, which is the reported score, then the tuning years, all years, the held-out years without the Records Committee proceedings, and the held-out years of each journal and each decade. The tuning years are the ones in `tag_settings.json`. Then it lists the species most often missed or extra, and the articles with the most disagreements. It also counts index entries on pages no article covers, articles with no index entry, failed articles, and index names that resolve to no single species.

Last, it checks each subject labeled `first_state_record` or `rare_record` against the [state checklist](#state-checklist): a rare bird should be one the checklist ranks Casual or Accidental. It lists the species that aren't, with their status, a letter, `removed`, or `not listed`. The status rests on records from 2014 to 2023, so subjects from those years are listed apart from earlier and later ones. A status measures the bird now: Barrow's Goldeneye is Regular today but was a rare record for decades. Spuhs, slashes, hybrids, and forms aren't checklist species, so they're left out.

## State checklist

The MOU Records Committee's annotated checklist of Minnesota birds is public on moumn.org as a PDF. `loon-fetch --reference mou` downloads it and writes `data/reference/state_checklist.jsonl`. `loon-checklist` does the same for a PDF already on disk, reading its text layer with pypdf:

```sh
uv run loon-checklist "data/reference/MOURC Checklist.pdf"   # or --reference <folder>
```

Each line holds one species: `name` and `sci_name` as printed, `status` (`R` Regular, `C` Casual, `A` Accidental, `E` Extirpated, `X` Extinct), `evidence` (`S` for sight records only, `O` for uncertain origin, or null), `breeding` (at least one confirmed breeding record), `breeding_note` (`I` when a breeding bird was injured, `H` when one of the pair was, or may have been, another species, or null), and the `annotation`. The October 2024 edition lists 452 species, and the command fails when the count it parses differs from the count the introduction states. Species removed from the checklist (Appendix A) follow with a null `status`. Appendix B's first records are left out.

Checklist names resolve like any other [name](graph.md#names). `loon-graph` puts the status on each listed `Taxon`. `loon-tag-score` lists tagged species not on the state list, which are likely OCR slips or misidentified birds, with removed species apart. `loon-subjects-score` checks first state and rare records against the status.
