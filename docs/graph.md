# Knowledge graph model and queries

Neo4j setup, bird name resolution rules, graph schema, and example Cypher queries.
Back to [README](../README.md).

## Build the graph

`loon-graph` loads the reference data into Neo4j Community Edition: taxa and their names, families, counties and regions, issues, printed pages, articles, seasonal reports and their species accounts, and the species index's mentions of each name on each page and in each article. [The graph seed design](design/graph-seed-and-eval.md) has the model. Chunks aren't in the graph yet.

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
