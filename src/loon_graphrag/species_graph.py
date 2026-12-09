"""Read a species' names, family, and the species index's articles about it from the
Neo4j graph `loon-graph` loads."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loon_graphrag.search import cite
from loon_graphrag.species_names import normalize

if TYPE_CHECKING:
    from neo4j import Driver

DEFAULT_ARTICLES = 50
MAX_ARTICLES = 500
MAX_CHANGE_HOPS = 3
CHANGES = "RENAMED_TO|SPLIT_INTO|LUMPED_INTO"

_MATCH = f"""
MATCH (start:TaxonName {{normalized: $normalized}})
OPTIONAL MATCH (start)-[:REFERS_TO]->(direct:Taxon)
OPTIONAL MATCH (start)-[:{CHANGES}*1..{MAX_CHANGE_HOPS}]->(:TaxonName)-[:REFERS_TO]->(later:Taxon)
RETURN collect(DISTINCT start.name) AS names,
       collect(DISTINCT direct.name) AS direct,
       collect(DISTINCT later.name) AS later
"""
_HISTORY = f"""
MATCH (t:Taxon)-[:IN_FAMILY]->(f:Family) WHERE t.name IN $taxa
OPTIONAL CALL (t) {{
  MATCH (n:TaxonName)-[:REFERS_TO]->(t) RETURN n
  UNION
  MATCH (n:TaxonName)-[:{CHANGES}*1..{MAX_CHANGE_HOPS}]->(:TaxonName)-[:REFERS_TO]->(t)
  WHERE NOT (n)-[:REFERS_TO]->(:Taxon)
  RETURN n
}}
WITH t, f, n ORDER BY n.name
RETURN t.name AS name, t.sci_name AS sci_name, t.category AS category,
       f.sci_name AS family_sci_name, f.name AS family, f.order AS `order`,
       collect(CASE WHEN n.name <> t.name THEN {{name: n.name, kind: n.kind}} END) AS other_names,
       t.sort_order AS sort_order
ORDER BY sort_order
"""
_HISTORY_FIELDS = ("name", "sci_name", "category", "family", "family_sci_name", "order")
_ARTICLES = """
CALL () {
  MATCH (n:TaxonName) WHERE n.name IN $names RETURN n
  UNION
  MATCH (n:TaxonName)-[:REFERS_TO]->(t:Taxon) WHERE t.name IN $taxa RETURN n
}
MATCH (n)<-[m:MENTIONS]-(a:Article)-[:PUBLISHED_IN]->(i:Issue)
WITH a, i, collect(DISTINCT n.name) AS names, collect(DISTINCT m.index_type) AS index_types
ORDER BY i.year, a.first_page, a.headline
WITH collect({
  headline: a.headline, journal: i.journal, year: i.year, volume: i.volume,
  issue: i.number, first_page: a.first_page, last_page: a.last_page,
  names: names, index_types: index_types
}) AS articles
RETURN size(articles) AS total, articles[..$limit] AS articles
"""


class GraphError(RuntimeError):
    """species graph: Neo4j cannot answer the lookup."""


class GraphUnavailableError(GraphError):
    """species graph: Neo4j does not answer."""

    def __init__(self) -> None:
        super().__init__("species graph: Neo4j is unreachable")


class GraphLoginError(GraphError):
    """species graph: Neo4j rejects the user or password."""

    def __init__(self) -> None:
        super().__init__("species graph: Neo4j rejected the login; check NEO4J_PASSWORD")


@dataclass(frozen=True)
class NameMatch:
    """
    @param names: the graph's names that match the asked name.
    @param taxa: the taxa they refer to. A name that refers to no taxon itself
        takes the taxa of the names it became, as a split with no Minnesota species.
    """

    names: tuple[str, ...]
    taxa: tuple[str, ...]


@dataclass(frozen=True)
class OtherName:
    name: str
    kind: str


@dataclass(frozen=True)
class SpeciesHistory:
    """
    @param other_names: every name that refers to the taxon, and every older name
        that became one of them but refers to no taxon itself, by name.
    """

    name: str
    sci_name: str
    category: str
    family: str
    family_sci_name: str
    order: str
    other_names: tuple[OtherName, ...]


@dataclass(frozen=True)
class IndexedArticle:
    """
    @param names: the names the species index lists the article under.
    @param index_types: the species index's type codes for those listings.
    """

    headline: str
    journal: str
    year: int
    volume: int
    issue: int
    first_page: int
    last_page: int
    names: tuple[str, ...]
    index_types: tuple[str, ...]

    @property
    def citation(self) -> str:
        if self.first_page == self.last_page:
            pages = f"p. {self.first_page}"
        else:
            pages = f"pp. {self.first_page}-{self.last_page}"
        return cite(self.journal, self.volume, self.issue, self.year, pages)


@dataclass(frozen=True)
class IndexedArticles:
    """@param total: how many articles there are, of which `articles` holds the first."""

    total: int
    articles: tuple[IndexedArticle, ...]


class SpeciesGraph:
    """
    Graph lookups. None of them walks `(Page)-[:MENTIONS]`: those pages are the
    answers search is scored against.

    @raises GraphUnavailableError: from every method, when Neo4j does not answer.
    @raises GraphLoginError: from every method, when Neo4j rejects the login.
    """

    def __init__(self, driver: Driver) -> None:
        self._driver = driver

    def match(self, name: str) -> NameMatch:
        """A name matches with case, spacing, hyphens, and apostrophes ignored."""
        [record] = self._read(_MATCH, normalized=normalize(name))
        return NameMatch(
            names=tuple(sorted(record["names"])),
            taxa=tuple(sorted(record["direct"] or record["later"])),
        )

    def history(self, taxa: Sequence[str]) -> list[SpeciesHistory]:
        """@returns each taxon in checklist order."""
        return [
            SpeciesHistory(
                **{key: record[key] for key in _HISTORY_FIELDS},
                other_names=tuple(OtherName(**name) for name in record["other_names"]),
            )
            for record in self._read(_HISTORY, taxa=list(taxa))
        ]

    def articles(self, match: NameMatch, limit: int = DEFAULT_ARTICLES) -> IndexedArticles:
        """
        The species index's articles listed under the matched names or any name of
        their taxa, oldest first.
        """
        [record] = self._read(
            _ARTICLES, names=list(match.names), taxa=list(match.taxa), limit=limit
        )
        articles = tuple(
            IndexedArticle(
                **{
                    **article,
                    "names": tuple(sorted(article["names"])),
                    "index_types": tuple(sorted(article["index_types"])),
                }
            )
            for article in record["articles"]
        )
        return IndexedArticles(total=record["total"], articles=articles)

    def _read(self, query: str, **parameters: Any) -> list[Any]:
        from neo4j import RoutingControl
        from neo4j.exceptions import AuthError, ServiceUnavailable

        try:
            records, _, _ = self._driver.execute_query(
                query, parameters, routing_=RoutingControl.READ
            )
        except ServiceUnavailable as err:
            raise GraphUnavailableError() from err
        except AuthError as err:
            raise GraphLoginError() from err
        return records
