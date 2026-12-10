# loon-graphrag

Hybrid search and a knowledge graph over *The Flicker* (1929-1963) and *The Loon* (1964-present), the journal of the Minnesota Ornithologists' Union, and *Minnesota Birding* (2013-present), its newsletter.

The journal exists as scanned PDFs with no search. This project extracts layout-aware text from them, indexes it in OpenSearch for keyword and vector search, and maps species, historical bird names, counties, observers, and articles in Neo4j. An MCP server lets an AI assistant search the archive and cite volume and page.

## Quick start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and [Docker Desktop](https://www.docker.com/products/docker-desktop/) (on Linux, Docker Engine with the Compose plugin works too). uv installs the right Python for you.

1. Start Docker.
2. Get the code: `git clone https://github.com/lizmstanley/loon-graphrag.git`, or on the GitHub page choose Code, then Download ZIP, and unzip it.
3. In a terminal, in the `loon-graphrag` folder, run:

   ```sh
   uv run --all-extras loon-setup
   ```

   `--all-extras` installs the packages for extraction, search, the graph, and the MCP server. The first run downloads them, PyTorch among them, which comes to a few GB.

That's it. Setup starts OpenSearch and Neo4j in Docker, downloads the MOU reference data, the bird names, and the last ten public years of the journal and newsletter, extracts the text, indexes it with the seasonal report accounts, and loads the graph. Before it starts, it prints what it still has to download and about how long it will take. The default ten years download about 300 MB and take about 6 hours on a CPU, most of it extracting text from the PDFs, so leave it running. On a 12-core machine with no GPU, one year's journal took 17 minutes to extract and another took an hour.

- `--years 1950-1959` sets up other years. `--all` sets up every public year: about 1.4 GB, and a day and a half on a CPU.
- Stop it any time with Ctrl-C. Running the same command again picks up where it stopped, and a later run with more years downloads, extracts, and indexes only the new ones.
- Near the end it asks whether to choose a language model for `loon-ask` (see [Choose the model](#choose-the-model)). That's the only step that can ask for an API key, and only if you say yes. An AI assistant connected over MCP uses its own model, so you can skip this.
- Last, it prints the config to paste into Claude Code, Claude Desktop, or Cursor, with your folder's path filled in. [Connect an MCP client](#connect-an-mcp-client) has the config for other clients.

The rest of this README covers each step on its own, for when you want to run or change one.

## Results so far

These numbers come from the full public archive, 1929 to 2024: 373 PDFs (372 single issues and the whole of 1935), 16,800 PDF pages, and 76,476 chunks. Ground truth is the MOU's published species index, built by hand over decades, which lists the species on each page and the subject species of each article. The Neo4j graph is seeded from the reference data (17,020 pages, 3,672 articles, 375 issues, 87 counties, and 2,487 bird names pointing at 2,304 species; a full load takes about 44 seconds), but holds no chunks yet. `loon-ask` answers questions with cited passages, and the MCP server is built and answers over the full archive.

For the full write-up, see [Making 95 years of The Loon searchable](https://lizstanley.com/blog/searching-the-loon/).

### Full-archive run

| Step | Wall time | Notes |
|---|---:|---|
| `loon-extract` | 11 h 10 min | three processes over thirds of the pages, on the CPU |
| `loon-index` | 1 h 36 min | 76,476 documents, embeddings on the CPU |
| `loon-tag-score --tune` | 17 min | |
| `loon-tag` | 9 min | |
| `loon-tag-score` | 4 min | |
| `loon-subjects` | 7 h 35 min | 6,539 model requests, one at a time, 3 of them retries; 1,037 replies came from the cache |
| `loon-subjects-score` | 1 s | |
| `loon-search-score --label baseline` | 1 min | 929 questions, embeddings on the CPU |

Every PDF extracted, and none failed. Some extracted with gaps:

- *The Flicker* 1929 to 1939: in 25 issues, extraction reads a printed page number on 4 pages or fewer, so almost none of their 848 chunks can be scored against the index. Across the archive, 4,656 chunks have no printed page.
- 1981 No. 1, 1984 Nos. 2, 3, and 4, 1985 No. 1, 2011 No. 1, and 2023 No. 1: a fifth to two fifths of the pages in each have no chunks. I haven't checked whether those are photo pages or pages whose text Docling misses.

### Newsletter run

*Minnesota Birding* has 67 public issues, March 2013 to November 2024: 908 PDF pages and 4,962 chunks. Every issue extracted, and none failed. The printed page number came from the page on 805 pages, was inferred on 48, and is missing on 55. `loon-tag` put 3,904 species tags on 1,449 chunks; they aren't scored. Some 2014 to 2016 issues have stretches of text whose font encoding shifts each letter, so "the" reads "WKH". That is in the PDFs' text layer, and those stretches don't match a search.

`loon-search-score` now searches the journal only, and its scores move a little. The journal and newsletter share one index, so a journal-only search filters out newsletter documents. That filter sends the vector search down OpenSearch's filtered path, and the newsletter's documents enter the keyword search's term statistics. Against `year-season`, all 929 questions score hit@1 0.397 (+0.011), hit@10 0.790 (-0.003), recall@10 0.546 (-0.002), and MRR@10 0.531 (+0.007). Per kind and journal, hit@10 moves at most 0.029, on *The Flicker*'s articles. The run is saved as `journal-filter`, the one to compare against from here on. Holding the scores exactly would take a second index for the newsletter.

### Species account run

The seasonal reports, public in the MOU's [Seasonal Report Archive](https://moumn.org/loon/reports/index_99.php), give 59,531 accounts from 1964 to the 2024 volume, now in the same index as the page chunks. On page chunks alone the scores move a little again, for the same reason as the newsletter: the accounts' text enters the keyword search's term statistics. Against `journal-filter`, all 929 questions score hit@1 0.390 (-0.008), hit@10 0.784 (-0.006), recall@10 0.540 (-0.005), and MRR@10 0.522 (-0.009). The run is saved as `accounts-pages`, the page-chunk run to compare against from here on.

With accounts ranked too (`--accounts`, saved as `accounts`), against `accounts-pages`:

| Scope | Queries | Hit@1 | Hit@10 | Recall@10 | MRR@10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| All | 929 | 0.460 (+0.070) | 0.799 (+0.015) | 0.650 (+0.110) | 0.580 (+0.057) |
| species-season / *The Loon* | 136 | 0.353 (+0.147) | 0.949 (+0.110) | 0.945 (+0.146) | 0.552 (+0.175) |
| species-year | 204 | 0.662 (+0.162) | 0.760 (+0.000) | 0.555 (-0.005) | 0.696 (+0.096) |
| seasonal-report | 165 | 0.382 (+0.048) | 0.958 (+0.048) | 0.753 (+0.563) | 0.583 (+0.063) |
| article | 160 | 0.369 (-0.069) | 0.669 (-0.050) | 0.577 (-0.053) | 0.471 (-0.058) |

A species question about a season or a year now finds the account first far more often. The seasonal-report recall jump is mostly how it's counted: one account cites its whole report's page range, so a single hit covers most of a report's pages. Article questions lose some ground, since accounts crowd article pages out of the top 10. *The Flicker* scores don't change, since its years have no accounts.

### Search

A plain-words question returns cited passages from keyword and vector search, fused by rank (passages trimmed here):

```text
$ uv run loon-search "Lesser Black-backed Gull first state record" --size 3
1. *The Loon* Vol. 70, No. 1 (1998), p. 63 · article
   FIRST-YEAR LESSER BlACK-BACKED GULL IN ISANTI COUNTY - On 6 April
2. *The Loon* Vol. 67, No. 4 (1995), p. 249 · article
   BLACK-LEGGED KITnWAKE AT BLACK DOG LAKE - On 1 Dec. 1995, I discov
3. *The Loon* Vol. 95, No. 3 (2023), p. 125 · seasonal_report
   The 2022 Winter Season 1 December 2022 through 28 February 2023
```

The 1984 article on the first state record, which topped this search over the five sample issues, is no longer in the top three over the full archive. With `--size 10` it ranks 8th. The OCR slips in the headings ("BlACK", "KITnWAKE") are in the journal's text layer.

`loon-search-score` scores search against the pages the species index names (see [Score search](#score-search)). It asks 929 questions from the full archive: up to 20 per kind and decade, seed 12. Before sampling, 10,583 questions were left out because no chunk cites one of their pages: 151 article, 6,999 species-year, 626 historical-name, 26 seasonal-report, and 2,781 species-season. A run takes about a minute.

Every kind but `article` names a year or a season. The first run, saved as `baseline`, searched those words as plain text, so "1990" also matched 1980, 1991, and page numbers one digit off. Search now reads them as dates (see [Search](#search)). The run saved as `year-season`, beside `baseline`:

| Questions | Count | hit@1 | hit@10 | recall@10 | MRR@10 |
|---|---:|---:|---:|---:|---:|
| All | 929 | 0.080 → 0.386 | 0.187 → 0.793 | 0.124 → 0.548 | 0.108 → 0.524 |
| Held-out years | 748 | 0.087 → 0.397 | 0.195 → 0.802 | 0.127 → 0.554 | 0.116 → 0.535 |
| Tuning years | 181 | 0.050 → 0.343 | 0.155 → 0.757 | 0.110 → 0.524 | 0.074 → 0.477 |
| *The Flicker* | 306 | 0.078 → 0.232 | 0.167 → 0.552 | 0.139 → 0.442 | 0.102 → 0.341 |
| *The Loon* | 623 | 0.080 → 0.462 | 0.197 → 0.912 | 0.116 → 0.600 | 0.111 → 0.614 |

By kind and journal, in the `year-season` run:

| Kind | Journal | Count | hit@1 | hit@10 | recall@10 | MRR@10 |
|---|---|---:|---:|---:|---:|---:|
| `article` | both | 160 | 0.438 | 0.756 | 0.651 | 0.534 |
| | *The Flicker* | 68 | 0.368 | 0.662 | 0.578 | 0.446 |
| | *The Loon* | 92 | 0.489 | 0.826 | 0.704 | 0.599 |
| `species-year` | both | 204 | 0.510 | 0.755 | 0.560 | 0.609 |
| | *The Flicker* | 66 | 0.212 | 0.318 | 0.287 | 0.255 |
| | *The Loon* | 138 | 0.652 | 0.964 | 0.691 | 0.778 |
| `historical-name` | both | 200 | 0.475 | 0.730 | 0.504 | 0.585 |
| | *The Flicker* | 68 | 0.147 | 0.265 | 0.207 | 0.194 |
| | *The Loon* | 132 | 0.644 | 0.970 | 0.657 | 0.786 |
| `seasonal-report` | both | 165 | 0.315 | 0.933 | 0.204 | 0.524 |
| | *The Flicker* | 40 | 0.250 | 0.975 | 0.451 | 0.519 |
| | *The Loon* | 125 | 0.336 | 0.920 | 0.125 | 0.525 |
| `species-season` | both | 200 | 0.190 | 0.810 | 0.781 | 0.369 |
| | *The Flicker* | 64 | 0.188 | 0.719 | 0.703 | 0.365 |
| | *The Loon* | 136 | 0.191 | 0.853 | 0.817 | 0.371 |

By kind, held-out and tuning years apart, `baseline` → `year-season`. `loon-search-score` now prints these rows. Both runs were saved before it did, so both sides here were computed from the per-question ranks the runs saved:

| Kind | Years | Count | hit@10 | MRR@10 |
|---|---|---:|---:|---:|
| `article` | held-out | 130 | 0.777 → 0.777 | 0.560 → 0.566 |
| | tuning | 30 | 0.667 → 0.667 | 0.368 → 0.393 |
| `species-year` | held-out | 170 | 0.088 → 0.776 | 0.035 → 0.627 |
| | tuning | 34 | 0.088 → 0.647 | 0.025 → 0.517 |
| `historical-name` | held-out | 157 | 0.070 → 0.739 | 0.022 → 0.588 |
| | tuning | 43 | 0.070 → 0.698 | 0.030 → 0.572 |
| `seasonal-report` | held-out | 132 | 0.129 → 0.932 | 0.028 → 0.529 |
| | tuning | 33 | 0.061 → 0.939 | 0.008 → 0.501 |
| `species-season` | held-out | 159 | 0.013 → 0.805 | 0.005 → 0.365 |
| | tuning | 41 | 0.000 → 0.829 | 0.000 → 0.385 |

Held-out years gained as much as tuning years did, so the one tuned value, the rank boost for a named year's volume, did not fit the tuning years alone. Four in five questions that name a year or a season now find a relevant page in the top 10, and *The Loon*'s species-year and historical-name questions find one almost every time. *The Flicker*'s lag behind: 0.318 and 0.265. A seasonal report fills more pages than the top 10 can hold, so its recall stays low while its hit@10 is 0.933. "Summer 1936 seasonal report" now returns only pages of the 1936 summer report in its top 10, where `baseline` returned no 1936 page. Article headlines are unchanged, apart from a few that name a year. Of 8,442 pages returned, 1,865 were relevant: 1,749 of 7,537 with a header page, 116 of 638 with an inferred page, and none of 267 with no printed page.

### Answers

`loon-ask` answers from the passages search returns, and cites each claim:

```text
$ uv run loon-ask "When was the first Lesser Black-backed Gull in Minnesota?"
Minnesota's first Lesser Black-backed Gull was seen by many observers at Park Point, Duluth on October 19 (in 1985). [1]
It was recorded only once more in Minnesota, at the Superior Entry on the 23rd. [1]

[1] *The Loon* Vol. 57, No. 2 (1985), p. 87
```

The 1984 article on that record didn't make the top 10 passages, so the answer rests on the fall season report printed in 1985. That report gives no year for the sighting: the model took 1985 from the citation, and the record is from October 1984.

`loon-ask-score` asks 42 questions built from held-out article headlines (see [Score answers](#score-answers)), 14 of each kind, with `claude-haiku-5-5` and 10 journal passages per question:

| Questions | Count | Retrieved | Correct | Not found | Claims | Unsupported |
|---|---:|---:|---:|---:|---:|---:|
| All | 42 | 0.952 | 0.881 | 0 | 130 | 0.069 |
| First state records | 14 | 0.857 | 0.786 | 0 | 33 | 0.091 |
| Nesting | 14 | 1.000 | 1.000 | 0 | 60 | 0.067 |
| Unusual observations | 14 | 1.000 | 0.857 | 0 | 37 | 0.054 |

Most answers cite the article the question came from. The nesting and unusual-observation questions name the year the journal reported it, and search reads that year as a date. Before it did, the article was among the passages for 20 of the 42 questions; now it is for 40. 37 of those 40 answers cite it. The other three, on the first Inca Dove, a Northern Shrike in 1992, and an American Barn Owl in 1960, cite other pages. 9 of the 130 claims weren't supported by the passages they cite, as a second model call judged them, against 4 of 72 before search read dates. A correct answer must cite the article itself, so an answer from a later note on the same record, like the gull above, counts as wrong. With no cache, the run takes 341,750 input and 33,546 output tokens, about $0.05.

These numbers are from the run after the newsletter was indexed, with search limited to the journal. Against the run before it, two first-state-record questions changed. The Calliope Hummingbird article now makes the top 10, and its answer cites it. The Inca Dove article still makes the top 10, but the answer now cites another page. Correct stays at 37 of 42; the share of unsupported claims fell from 0.083 to 0.069.

### Species tagging

`loon-tag` finds the species named on each page, under current names, historical names, banding codes, and OCR slips. The settings were tuned with `loon-tag-score --tune` on the 19 tuning years (years ending in 4 or 7), and every other year is held out. Scored per page against the species index:

| Pages | Count | Precision | Recall | F1 |
|---|---:|---:|---:|---:|
| Held-out years | 11,739 | 0.850 | 0.898 | 0.874 |
| Tuning years | 3,129 | 0.849 | 0.890 | 0.869 |
| Held-out *The Flicker* (1929-1963) | 2,343 | 0.483 | 0.638 | 0.550 |
| Held-out *The Loon* (1964-2024) | 9,396 | 0.916 | 0.934 | 0.925 |

By decade, held-out years only:

| Decade | Pages | Precision | Recall | F1 |
|---|---:|---:|---:|---:|
| 1920s | 1 | 0.875 | 1.000 | 0.933 |
| 1930s | 132 | 0.631 | 0.884 | 0.736 |
| 1940s | 582 | 0.447 | 0.609 | 0.516 |
| 1950s | 1,125 | 0.422 | 0.575 | 0.487 |
| 1960s | 1,047 | 0.680 | 0.782 | 0.727 |
| 1970s | 1,318 | 0.873 | 0.929 | 0.900 |
| 1980s | 1,579 | 0.895 | 0.941 | 0.918 |
| 1990s | 1,885 | 0.920 | 0.941 | 0.930 |
| 2000s | 1,829 | 0.927 | 0.936 | 0.932 |
| 2010s | 1,444 | 0.950 | 0.930 | 0.940 |
| 2020s | 797 | 0.961 | 0.962 | 0.962 |

From the 1970s on, F1 is 0.90 or better. *The Flicker* years score far lower, worst in the 1940s and 1950s, where both precision and recall fall to about 0.6 or less. Single pages hold many of the disagreements, such as volume 32 page 97 (95 index species not tagged) and volume 30 page 102 (93 tags not in the index). I haven't yet sorted out how much is page alignment, tagger errors, or gaps in the index.

The five sample issues scored 0.944 held out, but that was mostly 2018, whose text is clean. Tuning on the full archive changed four settings (`title` 0.9 to 0.5, `list` 0.5 to 0.6, `historical` 0.6 to 0.5, `lowercase` 0 to 0.5), and held-out F1 now rests on 11,739 pages instead of 57.

### Article subjects

`loon-subjects` found 10,067 articles and notes in the full archive and sent the 7,573 with candidate species to `claude-haiku-5-5`. Every one got a valid reply. With no cache that's 21,028,047 input and 3,649,297 output tokens, $3.93, about a cent per issue. The run paid $3.38, since some replies were cached from earlier runs. It took 7 h 35 min, one request at a time.

`loon-subjects-score` scores the 1,980 article start pages the index has an entry for. Notes that start on one page are scored together, so a count here is start pages, not articles:

| Start pages | Count | Precision | Recall | F1 |
|---|---:|---:|---:|---:|
| Held-out years | 1,570 | 0.873 | 0.674 | 0.760 |
| Tuning years | 410 | 0.879 | 0.771 | 0.822 |
| Held-out, without Records Committee proceedings | 1,523 | 0.863 | 0.823 | 0.843 |
| Held-out *The Flicker* (1929-1963) | 372 | 0.753 | 0.712 | 0.732 |
| Held-out *The Loon* (1964-2024) | 1,198 | 0.909 | 0.665 | 0.768 |

By decade, held-out years only:

| Decade | Start pages | Precision | Recall | F1 |
|---|---:|---:|---:|---:|
| 1930s | 17 | 0.622 | 0.609 | 0.615 |
| 1940s | 113 | 0.682 | 0.694 | 0.688 |
| 1950s | 157 | 0.780 | 0.670 | 0.721 |
| 1960s | 201 | 0.876 | 0.813 | 0.843 |
| 1970s | 315 | 0.890 | 0.890 | 0.890 |
| 1980s | 386 | 0.919 | 0.685 | 0.785 |
| 1990s | 312 | 0.896 | 0.573 | 0.699 |
| 2000s | 61 | 0.941 | 0.420 | 0.581 |
| 2010s | 8 | 0.987 | 0.520 | 0.681 |

Precision holds near 0.9 from the 1960s on. Recall is the weak side, and most of the gap is the Records Committee proceedings: 47 held-out start pages, where the index lists every species the committee voted on and the model misses most of them. 12 of the 15 start pages with the most disagreements are proceedings. Leaving them out lifts held-out recall from 0.674 to 0.823. 471 index entries sit on pages no article covers, and 3,441 start pages have no index entry; neither is scored.

On the five sample issues, over 26 indexed articles, F1 was 0.923, but 24 of those were in tuning years. The full archive gives 1,570 held-out start pages instead of 2.

The first version did much worse: precision 0.349 over 14 articles, mostly because one 1984 article got 55 subject species where the index names one. Tying subjects to each article's headline and splitting notes printed under one heading fixed that (#8). That article now gets one subject, Lesser Black-backed Gull.

## Status

Active development: extraction, OpenSearch hybrid search, species tagging, LLM subject detection, search scoring, the Neo4j reference graph, answers with citations, and the MCP server are built, and the full public archive is extracted and indexed. Chunks in the graph are next.

A [slide deck](https://lizstanley.com/loon-graphrag/deck/) walks through the project so far: the pipeline, search and how it is scored, species tagging, the newsletter and seasonal report accounts, the graph, answers from any AI assistant, and setting it up with one command. Arrow keys move between slides and `n` shows the speaker notes. Its source is in [docs/deck](docs/deck/index.html). The one journal page it shows in full is from 1930 and in the public domain.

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

`text` and `heading` match current and historical bird names alike: a search for "Canada Jay" finds "Gray Jay". The names come from `src/loon_graphrag/historical_names.tsv` (see [Build the graph](#build-the-graph)) and from species in `clements.jsonl` whose `alpha` name differs from `bird_name`. Synonyms apply at search time, so a rerun of `loon-index` updates them without reindexing. To see a name's search terms:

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

`loon-search-score` builds a fixed set of questions from the reference data, runs each through search limited to the journal's page chunks, and scores the results against the pages the species index names. [The evaluation design](docs/design/graph-seed-and-eval.md#evaluation-set) has the details.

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

Checklist names resolve like any other [name](#names). `loon-graph` puts the status on each listed `Taxon`. `loon-tag-score` lists tagged species not on the state list, which are likely OCR slips or misidentified birds, with removed species apart. `loon-subjects-score` checks first state and rare records against the status.

## Build the graph

`loon-graph` loads the reference data into Neo4j Community Edition: taxa and their names, families, counties and regions, issues, printed pages, articles, seasonal reports and their species accounts, and the species index's mentions of each name on each page and in each article. [The graph seed design](docs/design/graph-seed-and-eval.md) has the model. Chunks aren't in the graph yet.

```sh
docker compose up -d neo4j              # Browser at http://localhost:7475, Bolt at localhost:7688
uv sync --extra graph
uv run loon-graph                       # data/reference; or --reference <folder>
uv run loon-graph --rebuild             # delete every node first
```

Neo4j listens on 127.0.0.1 only, on ports 7475 and 7688, since another local Neo4j often holds 7474 and 7687. The user is `neo4j` and the password comes from `NEO4J_PASSWORD`, `loon-graphrag` by default, for both the container and the command. The password is set when the `neo4j-data` volume is first created, so change it before the first start or run `docker compose down -v` to start over. `--url` points at another server; use `bolt://`, since `neo4j://` follows the address the server advertises, which is the container's own port.

Nodes merge on their key and relationships on their two ends, so a rerun adds nothing twice. A rerun without `--rebuild` keeps nodes and relationships the reference data no longer has, so run `--rebuild` after editing `historical_names.tsv`. A full load takes under a minute.

The command logs:

- reference rows it left out, by reason: `species_pages` rows with year 0, duplicate rows, and blank names; an `article_index` row whose first page is past its volume's last page; a seasonal report starting on page 0; an issue that starts on the same page as the next one;
- seasonal report accounts left out, by reason, each county name written as a county ("Ottertail Co.") that isn't in the county list, and each article reference that matches no article;
- every index name that doesn't resolve to one taxon, with its row count: group headings such as "Duck", splits with no single Minnesota species such as "Traill's Flycatcher", and unresolved names;
- every state checklist name that doesn't resolve to one taxon;
- the node count per label and relationship count per type.

### Names

Search synonyms, tagging, and the graph share one list of bird names. A name resolves by the first of these that has it, compared with case, spacing, hyphens, and apostrophes ignored:

1. `src/loon_graphrag/historical_names.tsv`, one row per old name: its `kind` (`renamed`, `split`, `lumped`, or `misspelling`), its `current` names, for a split the `minnesota` species a Minnesota record means, and a `note` with the source. It comes first because an old name can be the current name of another bird: `aou.jsonl` keeps "Common Moorhen" for the Old World species.
2. `bird_name` in `aou.jsonl`.
3. `clements_name` in `aou.jsonl`, where it differs.
4. Earlier names in `clements.jsonl`.

A split with a blank `minnesota` resolves to all its current names. A current name must be an `aou.jsonl` `bird_name` or `clements_name`; a row whose current name isn't is left out of tagging, its search synonym rule still applies, and the graph keeps its name, with its curated kind and no `REFERS_TO`.

Search synonym rules come from the same file. Names of one bird share a rule: renamings, misspellings, and splits with a Minnesota species, so "Florida Gallinule", "Common Moorhen", and "Common Gallinule" find each other. A lumped name and a split with no Minnesota species get one rule per current name, so "Myrtle Warbler" and "Audubon's Warbler" each find "Yellow-rumped Warbler" but not each other.

### Model

| Node | Key | From |
|---|---|---|
| `Taxon` | `name` | each `aou.jsonl` row, with `sci_name`, `category` (`species`, `spuh`, `slash`, `hybrid`, `form`), `sort_order`; a species on the state checklist adds `state_status`, `state_evidence`, `state_breeding`, `state_breeding_note`, and `state_annotation` |
| `TaxonName` | `name` as written | `aou.jsonl` names, differing `clements_name`s, the curated file, and every name the indexes use, with `normalized` and `kind` (`current`, `clements`, `historical`, the curated kinds, `group`, or `unresolved`) |
| `Family` | `sci_name` | `aou.jsonl`, with `name`, `order`, and `journal_labels` from `families.jsonl` |
| `County`, `Region` | `name`, `region_id` | `counties.jsonl`; regions such as `region:Northeast`, `half:North`, `subregion:NC` |
| `Issue` | `issue_id`, such as `1957-3` | `issue_pages.jsonl`; numbered by season, so a year without a summer issue has 1, 3, and 4 |
| `Page` | `page_id`, such as `1957-p91` | every printed page from the first issue's first page to the year's last page |
| `Article` | `article_id`, `<page_id>-<headline slug>` | `article_index.jsonl`; headlines that differ only in case, punctuation, or apostrophe style are one article |
| `SeasonalReport` | `report_id`, such as `2017-Winter` | `seasonal_report_pages.jsonl`; a blank season reads `Unknown` |
| `SeasonalAccount` | `account_id`, such as `account-1984-fall-lesser-black-backed-gull`, the ID of its search document | `seasonal_reports.jsonl`, with `species`; no text |

`(TaxonName)-[:REFERS_TO]->(Taxon)` links a name to the one taxon it means. An `aou.jsonl` name refers to its own row, so "Redpoll (Hoary)" keeps its taxon and is `LUMPED_INTO` the name "Redpoll". Old names link to the names they became by `RENAMED_TO`, `SPLIT_INTO`, and `LUMPED_INTO`. `MENTIONS` points from a `Page` or an `Article` at the name as the index wrote it, with the article index's type code on `index_type`. Pages are `IN_ISSUE`; articles and seasonal reports are `PUBLISHED_IN` an issue and `ON_PAGE` each page they cover. An article whose `page2` comes before its `page1` covers its first page only.

A species account is `IN_REPORT` its `SeasonalReport` and `ABOUT` the name the report filed it under, and that name is `REPORTED_IN` the report. `MENTIONS_COUNTY` links it to each county its text names: a county's exact name, with or without "Co.", that isn't part of a longer place name such as Lake Superior. A misspelled or old county name is counted, not matched. `CITES` links it to the article at each "The Loon <volume>:<page>" reference: the articles that start on that page, else any that run over it.

Every page indexed under any name of Eurasian Wigeon, including "European Wigeon" from 1942 to 1971:

```cypher
MATCH (:Taxon {name: "Eurasian Wigeon"})<-[:REFERS_TO]-(n:TaxonName)<-[:MENTIONS]-(p:Page)
RETURN n.name, p.page_id ORDER BY p.year, p.page
```

The counties where Lesser Black-backed Gull was reported, with the number of reports from each:

```cypher
MATCH (:Taxon {name: "Lesser Black-backed Gull"})<-[:REFERS_TO]-(:TaxonName)
      <-[:ABOUT]-(:SeasonalAccount)-[:MENTIONS_COUNTY]->(c:County)
RETURN c.name, count(*) AS reports ORDER BY reports DESC
```

The accidental species with articles in the journal, most articles first:

```cypher
MATCH (t:Taxon {state_status: "A"})<-[:REFERS_TO]-(:TaxonName)<-[:MENTIONS]-(a:Article)
RETURN t.name, count(DISTINCT a) AS articles ORDER BY articles DESC
```

The integration tests load a small seed into the Neo4j at `NEO4J_TEST_URL` and skip when it is unset. They delete every node there first, so point it at a server whose graph you can lose, or rerun `loon-graph` after.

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

## Development

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```
