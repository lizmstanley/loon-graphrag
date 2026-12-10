# Graph seed and search evaluation set

The MOU's published species index, built by hand over decades, and the reference lists that go with it are a set of small files: a species index of journal articles, a species-by-page index for every year, seasonal report page ranges, issue start pages, the AOS and Clements checklists, and the county list. That's enough to seed the Neo4j graph and to grade search, before any LLM reads a page of the journal.

This doc covers how each reference file becomes nodes and relationships, how bird names resolve to one taxon, and how we'll measure search against the indexes. `loon-graph` builds the seed as described here; the counts below are what it loaded on 2026-12-08. `loon-search-score` builds and runs the evaluation set. Chunk nodes come later.

TL;DR: the indexes already use current names almost everywhere, so name resolution is mostly a problem for the journal text, which uses older names than the indexes do.

## Premises

- Volume is the year minus 1928, and printed pages run through the volume. Every citation is (volume, printed page).
- The graph is rebuilt from the seed and the extracted chunks. It's a projection of those sources, so it can be dropped and reloaded at any time.
- Chunk text lives in OpenSearch. The graph holds structure and keys only.
- The graph reads only the reference files listed below and the text extraction produces, and nothing that identifies people other than published authors.
- The target is Neo4j Community Edition, so the schema uses property uniqueness constraints and plain indexes only.

## The reference data

Counts come from the JSON Lines files under `data/reference/`, measured on 2026-12-07.

| File | Rows | What it holds |
| --- | ---: | --- |
| `article_index` | 5,991 | Species to article: species, type (`N`, `A`, `NP`, `AP`), headline, vol, page1, page2. Volumes 1 to 87, with no rows for volume 7. |
| `species_pages` | 161,503 | Species mentioned on a page range in a year: species, year, first, last. 1929 to 2025, plus 2,240 rows with year 0. |
| `seasonal_report_pages` | 320 | Seasonal report page ranges: year, season, issue (the year it was published in), first, last. |
| `issue_pages` | 97 | One row per year, 1929 to 2025: first printed page of each of the four issues, last page, seasonal report, CBC, and MOURC start pages. |
| `aou` | 2,304 | AOS checklist: name, family, scientific family, genus, species, order, and `clements_name`. |
| `clements` | 11,017 | Clements world checklist, same columns minus order. |
| `families` | 69 | The journal's family labels mapped to checklist families. |
| `counties` | 87 | County, region, half (North/South), subregion, number. |
| `seasonal_reports` | 63,811 | The seasonal reports in the MOU's [Seasonal Report Archive](https://moumn.org/loon/reports/index_99.php): one species account per row, with species as filed, year, season, and the account text as HTML. 1930 to 2025; the two most recent years are for members only. `seasonal_report_headers` holds each report's authors and summary. |
| `state_checklist` | 463 | The MOU Records Committee's annotated checklist of Minnesota birds, October 2024 edition: name, scientific name, status (`R`, `C`, `A`, `E`, `X`), evidence subscript (`S`, `O`), breeding asterisk and its superscript (`I`, `H`), annotation. 452 listed species and 11 removed ones (Appendix A), parsed by `loon-checklist`. |

A few things the data shows that aren't obvious:

- `issue_pages` columns `spring`, `summer`, `fall`, and `winter` are the first printed pages of issues 1 to 4, named by season. They match the sample PDFs: 2018 `winter` is 137, and `2018-4.pdf` shows printed page 141 on PDF page 5; 1957 `fall` is 91, and `1957-3.pdf` shows printed page 91 on PDF page 5. Twelve cells hold `noissue`, for years like 1938 that published fewer than four issues.
- The `*_season` columns in `issue_pages` are seasonal report start pages, and 285 of the 294 that are filled match a `seasonal_report_pages.first`.
- `seasonal_report_pages.issue` is the year the report was published, which is the year after the season for 196 of 320 rows. Since 1973, only the spring report comes out in its own year.
- 1,794 of the 5,991 `article_index` rows (30%) are the Records Committee proceedings, under four headline spellings across 75 (volume, page) pairs. They list many species each.
- `species_pages` ranges never cross an issue boundary (0 of 161,503), so every mention belongs to one issue.

## Graph model

### Nodes

| Label | Key | Source | Other properties | Count |
| --- | --- | --- | --- | ---: |
| `Taxon` | `name` (current AOS English name) | `aou`, `state_checklist` | `sci_name`, `category` (species, spuh, slash, hybrid, form), `sort_order` (checklist order); for the 452 state species, `state_status`, `state_evidence`, `state_breeding`, `state_breeding_note`, `state_annotation` | 2,304 |
| `TaxonName` | `name` (as written) | `aou`, `aou.clements_name`, the index files, a curated synonym file | `normalized`, `kind` (current, clements, historical, renamed, split, lumped, misspelling, group, unresolved) | 2,487 |
| `Family` | `sci_name` (`aou.scifamily`) | `aou`, `families` joined on `family` | `name`, `order`, `journal_labels` | 131 |
| `County` | `name` | `counties` | `number` | 87 |
| `Region` | `region_id` (`region:Northeast`, `half:North`, `subregion:NC`) | `counties` | `scheme`, `name` | 15 |
| `Issue` | `issue_id` (`1957-3`) | `issue_pages` | `year`, `volume`, `number`, `journal`, `first_page`, `last_page` | 375 |
| `Page` | `page_id` (`1957-p91`) | `issue_pages` | `year`, `volume`, `page` | 17,020 |
| `Article` | `article_id` (`1957-p91-<headline slug>`) | `article_index` | `headline`, `year`, `first_page`, `last_page` | 3,672 |
| `SeasonalReport` | `report_id` (`2017-Winter`) | `seasonal_report_pages` | `year`, `season`, `first_page`, `last_page` | 320 |
| `SeasonalAccount` | `account_id` (`account-1984-fall-lesser-black-backed-gull`), the ID of its OpenSearch document | `seasonal_reports`, 1964 through the 2024 volume | `species` | 59,531 |
| `Author` | `name` (normalized) | seasonal report bylines, once extracted | | |
| `Chunk` | `chunk_id` (from extraction) | extracted chunks | `pdf_page`, `page_method`, `kind`, `heading` | one per chunk |

Why these nodes:

- `Taxon` stands in for a Species node. `aou` has 2,212 species plus 92 rows that aren't species: 55 with species `sp.` (genus-level birds like "Empidonax flycatcher" and named forms like "Redpoll (Hoary)"), 36 hybrids, and one slash ("Tropical/Couch's Kingbird"). The journal index points at eight of these, so they need nodes, and `category` says which kind each is.
- `Taxon` keys on the English name. The AOS name is unique across all 2,304 rows and it's what every reference file joins on. The scientific name is unique for the 2,212 species but repeats across forms (four Red-tailed Hawk forms all read `Buteo sp.`). Both change when the checklist does, and since the graph is rebuilt from the seed, a stable key across checklist editions buys nothing.
- The Clements world list gets no nodes of its own. 8,828 of its 11,017 names appear nowhere in `aou`, so they'd be birds that can't appear in Minnesota. A Clements name that `aou.clements_name` points at and that differs from the AOS name becomes a `TaxonName`. There are 50 of those ("Common Moorhen" to "Eurasian Moorhen"). Three of them ("American Herring Gull", "Cory's Shearwater", "Redpoll (Common)") are also AOS names for another row, so they resolve to their own taxon by exact match. Four more ("Antillean Palm Swift", "Blue Rock-Thrush", "Common Wood-Pigeon", "Rufous-tailed Rock-Thrush") differ from an AOS name only in a hyphen, so they resolve by normalized match with `kind` current. The other 43 get `kind` clements.
- A species' Minnesota status is a set of `Taxon` properties, not a node, since each species has one status and a query filters on it. The checklist's names resolve like any other name; all 452 resolve, "Herring Gull" to American Herring Gull and "Warbling Vireo" to Eastern Warbling-Vireo among them. Removed species (Appendix A) get no properties.
- Order is a property of `Family`, since 31 orders don't need a hop of their own.
- `Region` covers three schemes. `counties` assigns each county a region (4), a half (2), and a subregion (9). One label with a `scheme` property keeps them together.
- `SeasonalReport` is added, since seasonal reports are the journal's biggest recurring section. Its keys are the (year, season) pairs in `seasonal_report_pages`.
- `Author` comes from the seasonal report bylines, once extraction reads them. No reference file names an author.
- There's no `Volume` node. Volume is year minus 1928, so it's a property of `Issue` and `Page`.

Some columns aren't loaded. `issue_pages.cbc` and `mourc` are section start pages that no query here uses yet. `aou.alpha` and `genus`, `families.family_tag`, and every `clements` column except `bird_name` add nothing a search or a citation needs.

A county ties to journal content through the seasonal report accounts that name it. Accounts load from 1964, *The Loon*'s first year, through 2024: *The Flicker*'s reports name observers in full in running prose, and the later reports are for members only. The graph holds an account's key and links, never its text, so no observer name reaches it.

### Relationships

| Relationship | Source | Count |
| --- | --- | ---: |
| `(TaxonName)-[:REFERS_TO]->(Taxon)` | `aou`, synonym file | 2,439, one per resolved name |
| `(TaxonName)-[:RENAMED_TO]->(TaxonName)` | synonym file | 52 |
| `(TaxonName)-[:SPLIT_INTO]->(TaxonName)` | synonym file | 30 |
| `(TaxonName)-[:LUMPED_INTO]->(TaxonName)` | synonym file, `aou` forms | 51 |
| `(Taxon)-[:IN_FAMILY]->(Family)` | `aou.scifamily` | 2,304 |
| `(County)-[:IN_REGION]->(Region)` | `counties` | 261 |
| `(Page)-[:IN_ISSUE]->(Issue)` | `issue_pages` | 17,020 |
| `(Article)-[:PUBLISHED_IN]->(Issue)` | `article_index` vol and page1, `issue_pages` | 3,672 |
| `(Article)-[:ON_PAGE]->(Page)` | `article_index` page1 to page2 | 6,647 |
| `(Article)-[:MENTIONS {index_type}]->(TaxonName)` | `article_index` | 5,867 |
| `(Page)-[:MENTIONS]->(TaxonName)` | `species_pages`, expanded to each page in first to last | 173,879 |
| `(SeasonalReport)-[:PUBLISHED_IN]->(Issue)` | `seasonal_report_pages` issue and first | 318 |
| `(SeasonalReport)-[:ON_PAGE]->(Page)` | `seasonal_report_pages` first to last | 5,717 |
| `(TaxonName)-[:REPORTED_IN]->(SeasonalReport)` | `seasonal_reports` species and report | 59,531 |
| `(SeasonalAccount)-[:IN_REPORT]->(SeasonalReport)` | `seasonal_reports` year and season | 59,531 |
| `(SeasonalAccount)-[:ABOUT]->(TaxonName)` | `seasonal_reports` species | 59,531 |
| `(SeasonalAccount)-[:MENTIONS_COUNTY]->(County)` | county names in the account text | 252,363 |
| `(SeasonalAccount)-[:CITES]->(Article)` | "The Loon <volume>:<page>" in the account text | 1,455 |
| `(Author)-[:AUTHORED]->(SeasonalReport)` | seasonal report bylines, once extracted | |
| `(Chunk)-[:ON_PAGE]->(Page)` | chunk printed page | |
| `(Chunk)-[:IN_ISSUE]->(Issue)` | chunk year and issue | one per chunk |

`MENTIONS` and `REPORTED_IN` point at the `TaxonName` as the source wrote it, and the name points at the taxon. That keeps a mention of "Duck" or "European Wigeon" in the graph even when the name doesn't resolve, and it keeps the name the journal used, which search needs. A query for every page about a taxon walks one extra hop: `(:Taxon)<-[:REFERS_TO]-(:TaxonName)<-[:MENTIONS]-(:Page)`.

Each `Issue` covers its start page through the page before the next published issue's start; the last published issue ends at `issue_pages.last`. An issue's number is its season column's position, so a year without a summer issue has issues 1, 3, and 4. 1947 gives page 66 for both its fall and winter issues, so issue 1947-3 has no pages and no node, which is why there are 375 issues and not 376. `Page` nodes are every page from a year's first issue's first page to its last page; a reference to a page outside that range isn't loaded.

`Article` rows come from the distinct (vol, page1, headline) triples in `article_index`, with headlines compared by a slug that drops case, punctuation, and apostrophes. That merges 18 pairs that differ only in apostrophe style or case, such as the Records Committee proceedings' straight and curly apostrophes, so 3,691 triples make 3,672 articles, after one more is dropped: volume 65's "Baird's Sparrows at Felton Prairie" starts on page 1571, past the volume's last page. The `index_type` goes on `MENTIONS` because the same article can be indexed differently for different species. 120 `article_index` rows repeat a (vol, page1, headline, species) row, the merged headlines join 3 more pairs, and the dropped row takes one, so the 5,991 rows make 5,867 `MENTIONS`.

`species_pages` rows with year 0 (2,240), then exact duplicates of an earlier row (198), then blank names (8) aren't loaded. Counted in that order, the year-0 rows take 7 of the 205 duplicates and 2 of the 10 blank names.

Three `article_index` rows have page2 before page1. Each covers its first page only. Swapping the two would invent pages: volume 61's "Nine Owls" would run from page 101 to 189.

Every node label gets a uniqueness constraint on its key, created with `IF NOT EXISTS`, and `TaxonName.normalized` gets an index for name lookup. The loader merges each node on its key alone, then sets the other properties.

### Chunks and OpenSearch

A `Chunk` node and its OpenSearch document share the chunk ID from extraction (`loon_graphrag.extract`), which is built from year, issue, PDF page, and position on the page. The OpenSearch `_id` is that ID. Search returns IDs, and the graph picks up from there, or the reverse: a graph query ends in chunk IDs that OpenSearch fetches text for.

A chunk whose printed page was found (`header` or `inferred`) gets `ON_PAGE`. A chunk with `none` only gets `IN_ISSUE`, since there's no page to cite. Linking a chunk to its `Article` needs the headline matched against chunk headings, and that's planned with the loader.

## Name resolution

### What the index files hold

Exact string matches of each file's distinct species names against `aou.bird_name` and `clements.bird_name`:

| File | Distinct names | Exact `aou` | Exact `clements` | Case only | Unmatched | Unmatched rows |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `article_index` | 461 | 449 | 442 | 1 | 11 | 22 of 5,991 |
| `species_pages` | 499 | 456 | 454 | 0 | 43 | 9,326 of 161,503 |

No name matched Clements without also matching `aou`. The names that match `aou` but not Clements are the non-species entries ("Empidonax flycatcher", "Tropical/Couch's Kingbird"), "Redpoll", the lumped species, and "Western Cattle-Egret", which Clements spells "Western Cattle Egret".

The `article_index` misses are typos and older spellings: "Gray-crowned Rosy Finch" (9 rows), "Common Black-headed Gull", "Common Blackhawk", "Lewis' Woodpecker", "Scott’s Oriole" with a curly apostrophe, "Chestnut-collard Longspur", "Plegadis, sp.", "Hummingbird sp.", and "Caribbean Coot", which has since been lumped into American Coot. Two don't fit anything in `aou`: "Carbonated Warbler" (Audubon's mystery bird) and "Spoonbill Sandpiper".

The `species_pages` misses are almost all group names: 41 of them, such as "Duck" (748 rows), "Warbler" (725), "Gull" (641), and "Blackbird" (234), 9,289 rows in all, used in every decade. The rest are "European Wigeon" (27 rows, 1942 to 1971) and 10 rows with a blank name. "European Wigeon" is the only historical name in `species_pages`, and the index switches to "Eurasian Wigeon" from 1983 on.

So the indexes use current names. "American Barn Owl" is the current AOS name, in both `aou` and `clements`. The older names live in the journal text: "Gray Jay", "Mew Gull", "Thayer's Gull", "Common Redpoll", "Hoary Redpoll", and "Northern Goshawk" are in neither checklist file. Some of the history is still visible in the data, though. `aou` keeps lumped species as forms ("Redpoll (Common)", "Redpoll (Hoary)", "Iceland Gull (Thayer's)"), and 195 of the 205 duplicate `species_pages` rows are Iceland Gull, which looks like Thayer's Gull and Iceland Gull rows renamed into one.

`aou.clements_name` is filled on every row. 2,191 of the values are found in `clements`; the 113 that aren't are hybrids written with "X", forms like "Brant (Black)", and "Western Cattle-Egret".

### How a name resolves

Every name the loader sees, from any reference file or later from extraction, goes through the same steps, in order:

1. **Curated synonym file.** `src/loon_graphrag/historical_names.tsv`, one row per old name: the name, the relationship (`renamed`, `split`, `lumped`, `misspelling`), the current name or names it goes to, the name Minnesota usage resolves to, and a note with the source. Seeded from the search synonyms the project already had, the unmatched lists above, and the AOS supplements. Some example rows:
   - "Gray Jay" renamed to "Canada Jay"; "European Wigeon" renamed to "Eurasian Wigeon".
   - "Thayer's Gull" lumped into "Iceland Gull"; "Whistling Swan" lumped into "Tundra Swan"; "Caribbean Coot" lumped into "American Coot"; "Common Redpoll" and "Hoary Redpoll" lumped into "Redpoll".
   - "Common Moorhen" split into "Common Gallinule" and "Eurasian Moorhen", resolving to "Common Gallinule" in Minnesota; "Northern Goshawk" split, resolving to "American Goshawk".
   - "Chestnut-collard Longspur" and the index's "Plegadis, sp." as misspellings.

   The file goes first because one old name is still a current AOS name for a different bird. `aou` has "Common Moorhen" as the Old World species, so an exact match would send a 1990s Minnesota moorhen to the wrong bird. For the same reason, an old name with its own row in the synonym file takes its links and `kind` from that row only, and the `aou` row with that name adds no `REFERS_TO`. Names the file points to keep their `aou` links. The Old World bird is still reached by its Clements name, "Eurasian Moorhen".
2. **Exact AOS name.** The name is an `aou.bird_name`. It gets `REFERS_TO` that taxon, so a form such as "Redpoll (Hoary)" refers to its own taxon, and also gets `LUMPED_INTO` its species' name.
3. **Normalized match.** Fold case, turn `s's` into `s`, and keep letters only, which drops hyphens, spaces, and straight or curly apostrophes. This is `species_names.normalize`, the rule tagging uses. "Scott’s Oriole", "Gray-crowned Rosy Finch", "Common Blackhawk", and "Lewis' Woodpecker" resolve here. The normalized form is stored on every `TaxonName` so lookups at query time use the same rule.
4. **Clements name.** The name equals an `aou.clements_name` that differs from its `bird_name`, then an earlier `alpha` name in `clements`, as tagging reads them.
5. **Unresolved.** Anything left becomes a `TaxonName` with no `REFERS_TO`. Its mentions stay in the graph. The loader reports every unresolved name with its row count, so the synonym file grows from what the data shows rather than from guesses. Three are left: "Carbonated Warbler" (1 row), "Hummingbird sp." (2), and "Spoonbill Sandpiper" (1).

Steps 2 to 4 compare normalized names in one lookup, in that order, so an exact AOS name wins over a normalized or Clements match of another name. Step 1 compares normalized names too, so the curated "Red-wing" also claims the AOS "Redwing", the Eurasian thrush. In the journal, "Redwing" means Red-winged Blackbird, and no index row names the thrush, so tagging and the graph both resolve it there. A curated name's `kind` comes from its row even when the row only respells its current name, as "Eastern Wood Pewee" does; tagging counts those as current names.

A split gets `SPLIT_INTO` to each new name other than itself. It gets `REFERS_TO` only when one of the new species is the one that occurs here. "Mew Gull" is the hard case: it split into Short-billed Gull and Common Gull, and either could be meant in an old Minnesota record, so it stays split with no `REFERS_TO`. Tagging tags such a name as each of its species, as it does "Traill's Flycatcher", and its search synonyms reach each species.

The group names in `species_pages` ("Duck", "Warbler") stay unresolved with `kind` group. Some map to one family ("Loon", "Grebe"), and some don't ("Sparrow", "Warbler").

## Evaluation set

The question the evaluation answers: for a question about the journal, does search return a chunk from the page a person would cite? The reference files already say which pages those are, for thousands of questions.

### Query kinds

| Kind | Built from | Query text | Relevant pages |
| --- | --- | --- | --- |
| `article` | `article_index`, headlines that appear once | the headline | page1 to page2 of that volume |
| `species-year` | `species_pages` | "<species> <year>" | first to last in that year's volume |
| `historical-name` | `species_pages` and the synonym file | "<old name> <year>", for years before the change | same as `species-year` for the current name |
| `seasonal-report` | `seasonal_report_pages` | "<season> <year> seasonal report" | first to last in the publication year's volume |
| `species-season` | `seasonal_report_pages` and `species_pages` | "<species> <season> <year>" | `species_pages` pages for the species in the publication year that fall inside the report's range |

`article` leaves out the Records Committee proceedings and any headline shared by more than one article. Headlines compare by the article key's slug, so this leaves 3,477 headlines that identify one article. `species-year` and `species-season` use only names that resolve, and skip the group names. `historical-name` is the one that tests name resolution end to end: "Gray Jay 1990" should find the same pages as "Canada Jay 1990". It uses the renamed and lumped rows of the synonym file that resolve to one taxon, and takes the change year from the row's note ("AOS 2018"); a note with no year, such as "Older AOU name", allows every year. `seasonal-report` and `species-season` skip the reports with a blank season or a first page of 0. In `species-season`, the year in the query is the season's, and the pages are in the publication year's volume.

### What counts as correct

A returned chunk is correct when its volume (year minus 1928) and printed page are in the query's relevant pages. Search returns 10 chunks, and they're collapsed to distinct pages before scoring, so three chunks from one page count once. A chunk with printed page method `none` can't be correct, and chunks with `inferred` pages are scored but also reported on their own, since an inferred page can be off by one: the run counts returned pages by page source and how many of each were relevant.

### Metrics

- Hit@1 and hit@10 are the share of queries with a relevant page at rank 1, and anywhere in the top 10.
- Recall@10 is the share of a query's relevant pages found in the top 10. It matters for `species-year`, where one query can have several pages.
- MRR@10 is the mean of 1 over the rank of the first relevant page, 0 when none is in the top 10.

Each metric is reported per query kind and per era, *The Flicker* (1929 to 1963) and *The Loon* (1964 on), because OCR quality and layout differ so much between them. Numbers for one kind across both eras would hide that. Held-out and tuning years are reported apart too, using the tuning years tagging and subjects use, so search isn't tuned on years held out elsewhere.

### Limiting to extracted issues

The harness reads the printed pages the chunks under the chunk folder cite, by a `header` or `inferred` page, and keeps a query only when a chunk cites every relevant page. It doesn't use the issue page ranges from `issue_pages`: in 1942 to 1950 their start pages sit 6 to 10 pages off the running headers, so a range-based filter keeps pages no chunk holds and drops pages one does. A page with no printed number can't be cited, so a query on one could never score. Dropped queries are counted by kind, so a small set is visible as small.

Sampling is stratified by query kind and decade with a fixed seed, and the generated set is written to a file with each query's source rows, so two runs compare against the same questions. It's regenerated on request, or when the set of extracted issues, the seed, or the sample size changes. A run can be saved under a label and compared with an earlier one on the same question set. The set is derived from the MOU's published index, so it lives under `data/` with the chunks, and only the generator goes in git.

For scale, the five sample PDFs (`1936-2`, `1957-3`, `1964-1`, `1984-4`, `2018-4`) cover 1,758 `species_pages` rows, 52 `article_index` rows across 49 articles, and 4 seasonal reports. `2018-4` has no `article_index` rows at all, since the index stops at volume 87 (2015).

### Keeping the answers out of the retriever

The graph seed loads `article_index` and `species_pages` as `MENTIONS` edges, and those are the evaluation's answers. A retriever that walks `MENTIONS` from a taxon to its pages would score close to perfect and tell us nothing about search. So the evaluation scores retrievers that use the graph only for names (`TaxonName`, `Taxon`, `Family`) to expand a query. A run that uses `MENTIONS` can be reported, labeled as a graph lookup, as a ceiling, but it isn't compared with the search runs.

## Open questions

- What year do the 2,240 `species_pages` rows with year 0 belong to? They cover 366 species on pages 3 to 164. They aren't loaded until we know.
- What does `issue_pages.issue` mean? 30 years fill it with page ranges, such as `1:2,13:16,30:32` for 1938, whose issues start on pages 1 and 14. My guess is unnumbered or cover pages, but nothing in the data confirms it, and nothing here uses it.
- Which is right for 1947, whose fall and winter issues both start on page 66 in `issue_pages`? The graph has no 1947-3 until the row is fixed.
- Four `seasonal_report_pages` rows from 1957 to 1960 have a blank season, and two of them start on page 0. Are they combined reports?
- Four `families.family` values ("Parrots", "Pheasants and Partridges", "Snow Buntings and Longspurs", "Turkeys") match no `aou.family`. Are they older family names, and which families do they map to?
- Should group names like "Loon" and "Grebe" link to a family when one family covers the name?
- Is there an older edition of the checklist that holds the historical names? If so, the synonym file could start from it instead of from the AOS supplements by hand.
- What do the `article_index` type codes mean? I've read `N`, `A`, `NP`, and `AP` as note, article, and each with a photo, from the headlines. That needs a check against the printed index.
- Do other headline variants split one article? 968 (volume, page) pairs carry more than one headline. The article key already merges headlines that differ only in case, punctuation, or apostrophe style, such as the Records Committee proceedings' straight and curly apostrophes. The others I looked at are separate short notes sharing a page.
