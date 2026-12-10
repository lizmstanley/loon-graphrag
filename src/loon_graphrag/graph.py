"""Seed the Neo4j graph from the reference data: taxa and their names, families,
counties and regions, issues, pages, articles, seasonal reports, and their species
accounts."""

from __future__ import annotations

import argparse
import logging
import os
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING

from loon_graphrag import jsonl
from loon_graphrag.issue import FIRST_VOLUME_YEAR, journal_name, volume_number
from loon_graphrag.jsonl import JsonlFieldError, Row, read_rows
from loon_graphrag.seasonal_accounts import (
    UNKNOWN_SEASON,
    Accounts,
    read_accounts,
    reference_year,
    report_id,
)
from loon_graphrag.sections import SEASONAL_REPORT_PAGES
from loon_graphrag.species_names import (
    AOU,
    NameDictionary,
    NameKind,
    load_names,
    normalize,
    taxon_category,
)
from loon_graphrag.state_checklist import StateList, load_state_list
from loon_graphrag.synonyms import ChangeKind, CuratedName, curated_names
from loon_graphrag.volumes import ISSUE_PAGES, Volume, read_volumes

if TYPE_CHECKING:
    from neo4j import Driver

logger = logging.getLogger(__name__)

DEFAULT_URL = "bolt://localhost:7688"
DEFAULT_USER = "neo4j"
DEFAULT_PASSWORD = "loon-graphrag"
PASSWORD_ENV = "NEO4J_PASSWORD"
DEFAULT_REFERENCE_DIR = Path("data/reference")
ARTICLE_INDEX = "article_index.jsonl"
COUNTIES = "counties.jsonl"
FAMILIES = "families.jsonl"
SPECIES_PAGES = "species_pages.jsonl"
BATCH_ROWS = 5000
DELETE_BATCH_ROWS = 10000

REGION_SCHEMES = ("region", "half", "subregion")

KEYS: Mapping[str, str] = {
    "Taxon": "name",
    "TaxonName": "name",
    "Family": "sci_name",
    "County": "name",
    "Region": "region_id",
    "Issue": "issue_id",
    "Page": "page_id",
    "Article": "article_id",
    "SeasonalReport": "report_id",
    "SeasonalAccount": "account_id",
}
CHANGE_RELATIONSHIPS: Mapping[ChangeKind, str] = {
    ChangeKind.RENAMED: "RENAMED_TO",
    ChangeKind.SPLIT: "SPLIT_INTO",
    ChangeKind.LUMPED: "LUMPED_INTO",
}
GROUP = "group"
UNRESOLVED = "unresolved"
AMBIGUOUS_SPLIT = "split with no single Minnesota species"

_SLUG_DROP = re.compile(r"['’]")
_SLUG_SEPARATOR = re.compile(r"[^a-z0-9]+")
STATE_PROPERTIES = (
    "state_status",
    "state_evidence",
    "state_breeding",
    "state_breeding_note",
    "state_annotation",
)


@dataclass(frozen=True)
class Nodes:
    """Nodes of one label; each row holds the label's key and its other properties."""

    label: str
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class Relationships:
    """Relationships of one type between two labels. Each row holds the `start` and
    `end` node keys and the relationship's `properties`."""

    type: str
    start: str
    end: str
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class Seed:
    """
    @param skipped: reference rows left out, by reason.
    @param names: per index name that does not resolve to one taxon, keyed by (how it
        stands, name), the reference rows that use it.
    """

    nodes: tuple[Nodes, ...]
    relationships: tuple[Relationships, ...]
    skipped: Counter[str]
    names: Counter[tuple[str, str]]


class DuplicateKeyError(ValueError):
    """graph: two reference rows give one node the same key."""

    def __init__(self, label: str, key: str) -> None:
        super().__init__(f"graph: two {label} rows share the key {key!r}")
        self.label = label
        self.key = key


@dataclass(frozen=True)
class _Part:
    nodes: tuple[Nodes, ...] = ()
    relationships: tuple[Relationships, ...] = ()


@dataclass
class _Tally:
    """What the builders leave out, and how many rows use each index name."""

    skipped: Counter[str] = field(default_factory=Counter)
    name_rows: Counter[str] = field(default_factory=Counter)


def page_id(year: int, page: int) -> str:
    return f"{year}-p{page}"


def article_id(year: int, page: int, headline: str) -> str:
    return f"{page_id(year, page)}-{headline_slug(headline)}"


def headline_slug(headline: str) -> str:
    """Headlines that differ only in case, punctuation, or apostrophes share a slug."""
    return _SLUG_SEPARATOR.sub("-", _SLUG_DROP.sub("", headline.casefold())).strip("-")


def build_seed(reference_dir: Path) -> Seed:
    """
    @raises JsonlFieldError: a reference row lacks a field or holds the wrong type.
    @raises CuratedNameError: the curated names file is malformed.
    @raises DuplicateKeyError: two rows give one node the same key.
    @raises DuplicateTaxonError: two state checklist species resolve to one taxon.
    """
    dictionary = load_names(reference_dir)
    state = load_state_list(reference_dir, dictionary)
    curated = curated_names()
    aou = _aou_rows(reference_dir / AOU)
    tally = _Tally()
    for name in state.unresolved:
        tally.skipped[f"state_checklist: {name!r} resolves to no single taxon"] += 1
    volumes, empty_issues = read_volumes(reference_dir / ISSUE_PAGES)
    if empty_issues:
        tally.skipped["issue_pages: issue with no pages"] += empty_issues
    articles = _articles(reference_dir / ARTICLE_INDEX, volumes, tally)
    parts = [
        _taxa(aou, reference_dir / FAMILIES, state),
        _places(reference_dir / COUNTIES),
        _issues(volumes),
        articles,
        _seasonal_reports(reference_dir / SEASONAL_REPORT_PAGES, volumes, tally),
        _page_mentions(reference_dir / SPECIES_PAGES, volumes, tally),
        _seasonal_accounts(read_accounts(reference_dir), articles.nodes[0].rows, tally),
    ]
    names = [*aou, *(row["clements_name"] for row in aou.values()), *tally.name_rows]
    names += [n for row in curated for n in (row.name, *row.current)]
    parts.append(_taxon_names(names, dictionary, set(aou), curated))
    return Seed(
        nodes=tuple(nodes for part in parts for nodes in part.nodes),
        relationships=tuple(rels for part in parts for rels in part.relationships),
        skipped=tally.skipped,
        names=_name_report(tally.name_rows, dictionary, set(aou)),
    )


def _aou_rows(path: Path) -> dict[str, Row]:
    """@returns each `aou` row by bird_name, in checklist order."""
    columns = ("bird_name", "family", "scifamily", "genus", "scispecies", "order")
    rows: dict[str, Row] = {}
    for line, row in read_rows(path):
        values: Row = {name: jsonl.field(path, line, row, name, str) for name in columns}
        values["clements_name"] = jsonl.field(path, line, row, "clements_name", str)
        values["rec_id"] = jsonl.field(path, line, row, "rec_id", int)
        if values["bird_name"] in rows:
            raise DuplicateKeyError("Taxon", values["bird_name"])
        rows[values["bird_name"]] = values
    return rows


def _taxa(aou: Mapping[str, Row], families_path: Path, state: StateList) -> _Part:
    labels: dict[str, list[str]] = {}
    for line, row in read_rows(families_path):
        family = jsonl.field(families_path, line, row, "family", str)
        labels.setdefault(family, []).append(
            jsonl.field(families_path, line, row, "loon_family", str)
        )
    taxa = tuple(
        {
            "name": name,
            "sci_name": f"{row['genus']} {row['scispecies']}",
            "category": taxon_category(name, row["scispecies"]),
            "sort_order": row["rec_id"],
            **_state_properties(state, name),
        }
        for name, row in aou.items()
    )
    families = {
        row["scifamily"]: {
            "sci_name": row["scifamily"],
            "name": row["family"],
            "order": row["order"],
            "journal_labels": sorted(labels.get(row["family"], [])),
        }
        for row in aou.values()
    }
    in_family = tuple(_link(name, row["scifamily"]) for name, row in aou.items())
    return _Part(
        nodes=(Nodes("Taxon", taxa), Nodes("Family", tuple(families.values()))),
        relationships=(Relationships("IN_FAMILY", "Taxon", "Family", in_family),),
    )


def _state_properties(state: StateList, taxon: str) -> Row:
    """A taxon off the list gets nulls, so a rerun without --rebuild clears an old status."""
    entry = state.listed.get(taxon)
    if entry is None:
        return dict.fromkeys(STATE_PROPERTIES)
    values = (entry.status, entry.evidence, entry.breeding, entry.breeding_note, entry.annotation)
    return dict(zip(STATE_PROPERTIES, values, strict=True))


def _places(path: Path) -> _Part:
    counties: list[Row] = []
    regions: dict[str, Row] = {}
    in_region: list[Row] = []
    for line, row in read_rows(path):
        county = jsonl.field(path, line, row, "county", str)
        number = jsonl.field(path, line, row, "number", str)
        if not number.isdigit():
            raise JsonlFieldError(path, line, "number")
        counties.append({"name": county, "number": int(number)})
        for scheme in REGION_SCHEMES:
            name = jsonl.field(path, line, row, scheme, str)
            region_id = f"{scheme}:{name}"
            regions[region_id] = {"region_id": region_id, "scheme": scheme, "name": name}
            in_region.append(_link(county, region_id))
    return _Part(
        nodes=(Nodes("County", tuple(counties)), Nodes("Region", tuple(regions.values()))),
        relationships=(Relationships("IN_REGION", "County", "Region", tuple(in_region)),),
    )


def _issues(volumes: Mapping[int, Volume]) -> _Part:
    issues: list[Row] = []
    pages: list[Row] = []
    in_issue: list[Row] = []
    for year, volume in volumes.items():
        by_issue: dict[str, list[int]] = {}
        for page, issue_id in volume.issue_of.items():
            by_issue.setdefault(issue_id, []).append(page)
            pages.append(
                {
                    "page_id": page_id(year, page),
                    "year": year,
                    "volume": volume_number(year),
                    "page": page,
                }
            )
            in_issue.append(_link(page_id(year, page), issue_id))
        issues.extend(_issue_row(year, issue_id, numbers) for issue_id, numbers in by_issue.items())
    return _Part(
        nodes=(Nodes("Issue", tuple(issues)), Nodes("Page", tuple(pages))),
        relationships=(Relationships("IN_ISSUE", "Page", "Issue", tuple(in_issue)),),
    )


def _issue_row(year: int, issue_id: str, pages: Sequence[int]) -> Row:
    return {
        "issue_id": issue_id,
        "year": year,
        "volume": volume_number(year),
        "number": int(issue_id.rpartition("-")[2]),
        "journal": journal_name(year),
        "first_page": min(pages),
        "last_page": max(pages),
    }


def _articles(path: Path, volumes: Mapping[int, Volume], tally: _Tally) -> _Part:
    """
    An article is one (volume, first page, headline). Its last page is `page2`, or its
    first when `page2` is blank or comes before it.
    """
    articles: dict[str, Row] = {}
    published: dict[str, Row] = {}
    on_page: dict[tuple[str, int], Row] = {}
    mentions: dict[tuple[str, str], Row] = {}
    for line, row in read_rows(path):
        species = jsonl.field(path, line, row, "species", str).strip()
        headline = jsonl.field(path, line, row, "headline", str).strip()
        year = jsonl.field(path, line, row, "vol", int) + FIRST_VOLUME_YEAR - 1
        first = jsonl.field(path, line, row, "page1", int)
        last = _last_page(path, line, row, first, tally)
        volume = volumes.get(year)
        if volume is None or first not in volume.issue_of:
            tally.skipped["article_index: first page outside its volume"] += 1
            continue
        tally.name_rows[species] += 1
        key = article_id(year, first, headline)
        article = articles.setdefault(
            key,
            {
                "article_id": key,
                "headline": headline,
                "year": year,
                "first_page": first,
                "last_page": last,
            },
        )
        article["last_page"] = max(article["last_page"], last)
        published[key] = _link(key, volume.issue_of[first])
        on_page.update(((key, p), _link(key, page_id(year, p))) for p in volume.pages(first, last))
        index_type = jsonl.field(path, line, row, "type", str)
        mentions[key, species] = _link(key, species, index_type=index_type)
    return _Part(
        nodes=(Nodes("Article", tuple(articles.values())),),
        relationships=(
            Relationships("PUBLISHED_IN", "Article", "Issue", tuple(published.values())),
            Relationships("ON_PAGE", "Article", "Page", tuple(on_page.values())),
            Relationships("MENTIONS", "Article", "TaxonName", tuple(mentions.values())),
        ),
    )


def _last_page(path: Path, line: int, row: Row, first: int, tally: _Tally) -> int:
    text = jsonl.field(path, line, row, "page2", str).strip()
    if not text:
        return first
    if not text.isdigit():
        raise JsonlFieldError(path, line, "page2")
    if int(text) < first:
        tally.skipped["article_index: page2 before page1, kept page1 only"] += 1
        return first
    return int(text)


def _seasonal_reports(path: Path, volumes: Mapping[int, Volume], tally: _Tally) -> _Part:
    """A report's `issue` is the year of the volume that printed it."""
    reports: dict[str, Row] = {}
    published: list[Row] = []
    on_page: list[Row] = []
    for line, row in read_rows(path):
        year = jsonl.field(path, line, row, "year", int)
        season = jsonl.field(path, line, row, "season", str).strip() or UNKNOWN_SEASON
        first = jsonl.field(path, line, row, "first", int)
        last = jsonl.field(path, line, row, "last", int)
        key = report_id(year, season)
        if key in reports:
            raise DuplicateKeyError("SeasonalReport", key)
        reports[key] = {
            "report_id": key,
            "year": year,
            "season": season,
            "first_page": first,
            "last_page": last,
        }
        volume = volumes.get(jsonl.field(path, line, row, "issue", int))
        if volume is None:
            tally.skipped["seasonal_report_pages: no such volume"] += 1
            continue
        if first in volume.issue_of:
            published.append(_link(key, volume.issue_of[first]))
        else:
            tally.skipped["seasonal_report_pages: first page outside its volume"] += 1
        on_page.extend(_link(key, page_id(volume.year, p)) for p in volume.pages(first, last))
    return _Part(
        nodes=(Nodes("SeasonalReport", tuple(reports.values())),),
        relationships=(
            Relationships("PUBLISHED_IN", "SeasonalReport", "Issue", tuple(published)),
            Relationships("ON_PAGE", "SeasonalReport", "Page", tuple(on_page)),
        ),
    )


def _seasonal_accounts(accounts: Accounts, articles: Sequence[Row], tally: _Tally) -> _Part:
    """
    Each account ties to its report, the name it was filed under, each county it
    names, and each article it cites. The graph holds no account text.
    """
    for reason, rows in accounts.skipped.items():
        tally.skipped[f"seasonal_reports: {reason}"] += rows
    for name, count in accounts.unmatched_counties.items():
        tally.skipped[f"seasonal_reports: county {name!r} not in the county list"] += count
    by_year: dict[int, list[Row]] = {}
    for row in articles:
        by_year.setdefault(row["year"], []).append(row)
    nodes: list[Row] = []
    in_report: list[Row] = []
    about: list[Row] = []
    reported_in: dict[tuple[str, str], Row] = {}
    counties: list[Row] = []
    cites: dict[tuple[str, str], Row] = {}
    for account in accounts.accounts:
        key, report = account.account_id, account.report.report_id
        tally.name_rows[account.species] += 1
        nodes.append({"account_id": key, "species": account.species})
        in_report.append(_link(key, report))
        about.append(_link(key, account.species))
        reported_in[account.species, report] = _link(account.species, report)
        counties.extend(_link(key, county) for county in account.counties)
        for volume, page in account.references:
            cited = _cited_articles(page, by_year.get(reference_year(volume), []))
            if not cited:
                tally.skipped["seasonal_reports: article reference matches no article"] += 1
            cites.update(((key, article), _link(key, article)) for article in cited)
    return _Part(
        nodes=(Nodes("SeasonalAccount", tuple(nodes)),),
        relationships=(
            Relationships("IN_REPORT", "SeasonalAccount", "SeasonalReport", tuple(in_report)),
            Relationships("ABOUT", "SeasonalAccount", "TaxonName", tuple(about)),
            Relationships(
                "REPORTED_IN", "TaxonName", "SeasonalReport", tuple(reported_in.values())
            ),
            Relationships("MENTIONS_COUNTY", "SeasonalAccount", "County", tuple(counties)),
            Relationships("CITES", "SeasonalAccount", "Article", tuple(cites.values())),
        ),
    )


def _cited_articles(page: int, articles: Sequence[Row]) -> list[str]:
    """The articles of the cited volume that start on the page, else any that run over it."""
    starting = [row["article_id"] for row in articles if row["first_page"] == page]
    if starting:
        return starting
    return [row["article_id"] for row in articles if row["first_page"] <= page <= row["last_page"]]


def _page_mentions(path: Path, volumes: Mapping[int, Volume], tally: _Tally) -> _Part:
    """Rows with year 0, a blank name, or the same values as an earlier row are left out."""
    seen: set[tuple[str, int, int, int]] = set()
    mentions: dict[tuple[str, str], Row] = {}
    for line, row in read_rows(path):
        species = jsonl.field(path, line, row, "species", str).strip()
        year = jsonl.field(path, line, row, "year", int)
        first = jsonl.field(path, line, row, "first", int)
        last = jsonl.field(path, line, row, "last", int)
        values = (species, year, first, last)
        reason = _page_row_skip(values, seen, volumes)
        seen.add(values)
        if reason:
            tally.skipped[f"species_pages: {reason}"] += 1
            continue
        tally.name_rows[species] += 1
        for page in volumes[year].pages(first, last):
            mentions[page_id(year, page), species] = _link(page_id(year, page), species)
    return _Part(
        relationships=(Relationships("MENTIONS", "Page", "TaxonName", tuple(mentions.values())),)
    )


def _page_row_skip(
    values: tuple[str, int, int, int],
    seen: set[tuple[str, int, int, int]],
    volumes: Mapping[int, Volume],
) -> str | None:
    species, year, first, last = values
    if year == 0:
        return "year 0"
    if values in seen:
        return "duplicate row"
    if not species:
        return "blank name"
    if year not in volumes or len(volumes[year].pages(first, last)) != last - first + 1:
        return "pages outside the volume"
    return None


def _taxon_names(
    names: Iterable[str], dictionary: NameDictionary, taxa: set[str], curated: list[CuratedName]
) -> _Part:
    """
    A name refers to its taxon only when it resolves to one. An `aou` name refers to
    its own row, so a form such as "Redpoll (Hoary)" keeps its taxon and is lumped
    into its species' name. A curated name takes its links from its row.
    """
    rows: dict[str, Row] = {}
    refers_to: list[Row] = []
    lumped_forms: list[Row] = []
    curated_kind = {row.name: row.kind.value for row in curated}
    for name in dict.fromkeys(name.strip() for name in names):
        if not name:
            continue
        kind, taxon = _resolve(name, dictionary, taxa)
        kind = curated_kind.get(name, kind)
        rows[name] = {"name": name, "normalized": normalize(name), "kind": kind}
        if taxon is None:
            continue
        refers_to.append(_link(name, taxon))
        entry = dictionary.names.get(normalize(name))
        if taxon == name and entry and entry.species[0] != name:
            lumped_forms.append(_link(name, entry.species[0]))
    changes = {
        kind: [_link(row.name, to) for row in curated if row.kind is kind for to in row.current]
        for kind in CHANGE_RELATIONSHIPS
    }
    changes[ChangeKind.LUMPED] += lumped_forms
    return _Part(
        nodes=(Nodes("TaxonName", tuple(rows.values())),),
        relationships=(
            Relationships("REFERS_TO", "TaxonName", "Taxon", tuple(refers_to)),
            *(
                Relationships(
                    CHANGE_RELATIONSHIPS[kind],
                    "TaxonName",
                    "TaxonName",
                    tuple(link for link in links if link["start"] != link["end"]),
                )
                for kind, links in changes.items()
            ),
        ),
    )


def _resolve(name: str, dictionary: NameDictionary, taxa: set[str]) -> tuple[str, str | None]:
    """
    @returns the name's kind, and the taxon it refers to, or None when it refers to no
        taxon or could mean more than one.
    """
    key = normalize(name)
    entry = dictionary.names.get(key)
    if entry is None and name in taxa:
        return NameKind.CURRENT.value, name
    if entry is None:
        return (GROUP if key in dictionary.groups else UNRESOLVED), None
    if len(entry.species) != 1:
        return entry.kind.value, None
    exact = name in taxa and entry.kind is NameKind.CURRENT
    return entry.kind.value, name if exact else entry.species[0]


def _name_report(
    name_rows: Counter[str], dictionary: NameDictionary, taxa: set[str]
) -> Counter[tuple[str, str]]:
    report: Counter[tuple[str, str]] = Counter()
    for name, rows in name_rows.items():
        kind, taxon = _resolve(name, dictionary, taxa)
        if taxon is None:
            report[kind if kind in (GROUP, UNRESOLVED) else AMBIGUOUS_SPLIT, name] += rows
    return report


def _link(start: str, end: str, **properties: str) -> Row:
    return {"start": start, "end": end, "properties": properties}


def schema_statements() -> list[str]:
    constraints = [
        f"CREATE CONSTRAINT {label.lower()}_{key} IF NOT EXISTS "
        f"FOR (n:{label}) REQUIRE n.{key} IS UNIQUE"
        for label, key in KEYS.items()
    ]
    index = "CREATE INDEX taxonname_normalized IF NOT EXISTS FOR (n:TaxonName) ON (n.normalized)"
    return [*constraints, index]


def node_statement(label: str) -> str:
    key = KEYS[label]
    return f"UNWIND $rows AS row MERGE (n:{label} {{{key}: row.{key}}}) SET n += row"


def relationship_statement(relationships: Relationships) -> str:
    start_key = KEYS[relationships.start]
    end_key = KEYS[relationships.end]
    return (
        "UNWIND $rows AS row "
        f"MATCH (a:{relationships.start} {{{start_key}: row.start}}) "
        f"MATCH (b:{relationships.end} {{{end_key}: row.end}}) "
        f"MERGE (a)-[r:{relationships.type}]->(b) SET r += row.properties"
    )


def write_seed(driver: Driver, seed: Seed, *, rebuild: bool) -> None:
    """
    Nodes merge on their key and relationships on their two nodes, so a rerun adds
    nothing twice.

    @param rebuild: delete every node first.
    """
    if rebuild:
        with driver.session() as session:
            session.run(
                "MATCH (n) CALL (n) { DETACH DELETE n } "
                f"IN TRANSACTIONS OF {DELETE_BATCH_ROWS} ROWS"
            ).consume()
    for statement in schema_statements():
        driver.execute_query(statement)
    for nodes in seed.nodes:
        _write_rows(driver, node_statement(nodes.label), nodes.rows)
    for relationships in seed.relationships:
        _write_rows(driver, relationship_statement(relationships), relationships.rows)


def _write_rows(driver: Driver, statement: str, rows: Sequence[Row]) -> None:
    for batch in batched(rows, BATCH_ROWS, strict=False):
        driver.execute_query(statement, rows=list(batch))


def graph_counts(driver: Driver) -> tuple[dict[str, int], dict[str, int]]:
    """@returns node counts by label and relationship counts by "(start)-TYPE->(end)"."""
    nodes, _, _ = driver.execute_query(
        "MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY label"
    )
    relationships, _, _ = driver.execute_query(
        "MATCH (a)-[r]->(b) "
        "RETURN labels(a)[0] + '-' + type(r) + '->' + labels(b)[0] AS kind, count(*) AS n "
        "ORDER BY kind"
    )
    return (
        {record["label"]: record["n"] for record in nodes},
        {record["kind"]: record["n"] for record in relationships},
    )


def log_report(seed: Seed, counts: tuple[dict[str, int], dict[str, int]]) -> None:
    for reason, rows in sorted(seed.skipped.items()):
        logger.info("skipped %s: %d rows", reason, rows)
    for (kind, name), rows in sorted(seed.names.items()):
        logger.info("name %s: %r, %d rows", kind, name, rows)
    for name, count in (*counts[0].items(), *counts[1].items()):
        logger.info("%s: %d", name, count)


def main(argv: Sequence[str] | None = None) -> None:
    from neo4j import GraphDatabase

    parser = argparse.ArgumentParser(description="Load the reference data into the Neo4j graph.")
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE_DIR)
    parser.add_argument("--url", default=DEFAULT_URL, help="Neo4j URL")
    parser.add_argument("--user", default=DEFAULT_USER)
    parser.add_argument("--rebuild", action="store_true", help="delete the graph first")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("neo4j").setLevel(logging.WARNING)
    seed = build_seed(args.reference)
    password = os.environ.get(PASSWORD_ENV, DEFAULT_PASSWORD)
    with GraphDatabase.driver(args.url, auth=(args.user, password)) as driver:
        driver.verify_connectivity()
        write_seed(driver, seed, rebuild=args.rebuild)
        log_report(seed, graph_counts(driver))


if __name__ == "__main__":
    main()
