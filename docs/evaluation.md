# Evaluation and run results

Detailed runtimes, extraction gaps, and held-out evaluation tables for the full 1929-2024 public archive.
Back to [README](../README.md).

These numbers come from the full public archive, 1929 to 2024: 373 PDFs (372 single issues and the whole of 1935), 16,800 PDF pages, and 76,476 chunks. Ground truth is the MOU's published species index, built by hand over decades, which lists the species on each page and the subject species of each article. The Neo4j graph is seeded from the reference data (17,020 pages, 3,672 articles, 375 issues, 87 counties, and 2,487 bird names pointing at 2,304 species; a full load takes about 44 seconds), but holds no chunks yet. `loon-ask` answers questions with cited passages, and the MCP server is built and answers over the full archive.

For the full write-up, see [Making 95 years of The Loon searchable](https://lizstanley.com/blog/searching-the-loon/).

## Full-archive run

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

## Newsletter run

*Minnesota Birding* has 67 public issues, March 2013 to November 2024: 908 PDF pages and 4,962 chunks. Every issue extracted, and none failed. The printed page number came from the page on 805 pages, was inferred on 48, and is missing on 55. `loon-tag` put 3,904 species tags on 1,449 chunks; they aren't scored. Some 2014 to 2016 issues have stretches of text whose font encoding shifts each letter, so "the" reads "WKH". That is in the PDFs' text layer, and those stretches don't match a search.

`loon-search-score` now searches the journal only, and its scores move a little. The journal and newsletter share one index, so a journal-only search filters out newsletter documents. That filter sends the vector search down OpenSearch's filtered path, and the newsletter's documents enter the keyword search's term statistics. Against `year-season`, all 929 questions score hit@1 0.397 (+0.011), hit@10 0.790 (-0.003), recall@10 0.546 (-0.002), and MRR@10 0.531 (+0.007). Per kind and journal, hit@10 moves at most 0.029, on *The Flicker*'s articles. The run is saved as `journal-filter`, the one to compare against from here on. Holding the scores exactly would take a second index for the newsletter.

## Species account run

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

## Search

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

`loon-search-score` scores search against the pages the species index names (see [Score search](pipeline.md#score-search)). It asks 929 questions from the full archive: up to 20 per kind and decade, seed 12. Before sampling, 10,583 questions were left out because no chunk cites one of their pages: 151 article, 6,999 species-year, 626 historical-name, 26 seasonal-report, and 2,781 species-season. A run takes about a minute.

Every kind but `article` names a year or a season. The first run, saved as `baseline`, searched those words as plain text, so "1990" also matched 1980, 1991, and page numbers one digit off. Search now reads them as dates (see [Search](pipeline.md#search)). The run saved as `year-season`, beside `baseline`:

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

## Answers

`loon-ask` answers from the passages search returns, and cites each claim:

```text
$ uv run loon-ask "When was the first Lesser Black-backed Gull in Minnesota?"
Minnesota's first Lesser Black-backed Gull was seen by many observers at Park Point, Duluth on October 19 (in 1985). [1]
It was recorded only once more in Minnesota, at the Superior Entry on the 23rd. [1]

[1] *The Loon* Vol. 57, No. 2 (1985), p. 87
```

The 1984 article on that record didn't make the top 10 passages, so the answer rests on the fall season report printed in 1985. That report gives no year for the sighting: the model took 1985 from the citation, and the record is from October 1984.

`loon-ask-score` asks 42 questions built from held-out article headlines (see [Score answers](pipeline.md#score-answers)), 14 of each kind, with `claude-haiku-5-5` and 10 journal passages per question:

| Questions | Count | Retrieved | Correct | Not found | Claims | Unsupported |
|---|---:|---:|---:|---:|---:|---:|
| All | 42 | 0.952 | 0.881 | 0 | 130 | 0.069 |
| First state records | 14 | 0.857 | 0.786 | 0 | 33 | 0.091 |
| Nesting | 14 | 1.000 | 1.000 | 0 | 60 | 0.067 |
| Unusual observations | 14 | 1.000 | 0.857 | 0 | 37 | 0.054 |

Most answers cite the article the question came from. The nesting and unusual-observation questions name the year the journal reported it, and search reads that year as a date. Before it did, the article was among the passages for 20 of the 42 questions; now it is for 40. 37 of those 40 answers cite it. The other three, on the first Inca Dove, a Northern Shrike in 1992, and an American Barn Owl in 1960, cite other pages. 9 of the 130 claims weren't supported by the passages they cite, as a second model call judged them, against 4 of 72 before search read dates. A correct answer must cite the article itself, so an answer from a later note on the same record, like the gull above, counts as wrong. With no cache, the run takes 341,750 input and 33,546 output tokens, about $0.05.

These numbers are from the run after the newsletter was indexed, with search limited to the journal. Against the run before it, two first-state-record questions changed. The Calliope Hummingbird article now makes the top 10, and its answer cites it. The Inca Dove article still makes the top 10, but the answer now cites another page. Correct stays at 37 of 42; the share of unsupported claims fell from 0.083 to 0.069.

## Species tagging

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

## Article subjects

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
