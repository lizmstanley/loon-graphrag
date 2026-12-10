"""Loads the graph seed into the Neo4j at $NEO4J_TEST_URL, deleting every node there
first, so it must not point at a graph you want to keep. Skipped when the variable is
unset, except under CI, where the workflow starts one."""

import os
from collections import Counter

import pytest

from loon_graphrag.graph import DEFAULT_PASSWORD, DEFAULT_USER, build_seed, graph_counts, write_seed
from loon_graphrag.species_graph import GraphLoginError, NameMatch, SpeciesGraph

neo4j = pytest.importorskip("neo4j")

TEST_URL = os.environ.get("NEO4J_TEST_URL")


@pytest.fixture(scope="module")
def driver():
    if not TEST_URL:
        if os.environ.get("CI"):
            pytest.fail("NEO4J_TEST_URL is unset under CI")
        pytest.skip("NEO4J_TEST_URL is unset")
    password = os.environ.get("NEO4J_PASSWORD", DEFAULT_PASSWORD)
    with neo4j.GraphDatabase.driver(TEST_URL, auth=(DEFAULT_USER, password)) as driver:
        driver.verify_connectivity()
        yield driver


@pytest.fixture
def seed(graph_reference_dir, driver):
    seed = build_seed(graph_reference_dir)
    write_seed(driver, seed, rebuild=True)
    return seed


def test_a_current_name_reaches_pages_indexed_under_an_older_name(driver, seed):
    records, _, _ = driver.execute_query(
        "MATCH (:Taxon {name: $name})<-[:REFERS_TO]-(n:TaxonName)<-[:MENTIONS]-(p:Page) "
        "RETURN n.name AS name, p.page_id AS page ORDER BY page",
        name="Canada Jay",
    )
    assert [(r["name"], r["page"]) for r in records] == [
        ("Gray Jay", "2018-p2"),
        ("Gray Jay", "2018-p3"),
        ("Canada Jay", "2018-p41"),
    ]


def test_species_of_one_state_status_reach_their_articles(driver, seed):
    records, _, _ = driver.execute_query(
        "MATCH (t:Taxon {state_status: $status})<-[:REFERS_TO]-(:TaxonName)"
        "<-[:MENTIONS]-(:Article) RETURN DISTINCT t.name AS name, t.state_breeding AS breeds "
        "ORDER BY name",
        status="R",
    )
    assert [(r["name"], r["breeds"]) for r in records] == [
        ("Common Loon", True),
        ("Mallard", False),
    ]


def test_a_current_name_reaches_the_counties_of_its_seasonal_accounts(driver, seed):
    records, _, _ = driver.execute_query(
        "MATCH (:Taxon {name: $name})<-[:REFERS_TO]-(:TaxonName)<-[:ABOUT]-(a:SeasonalAccount)"
        "-[:MENTIONS_COUNTY]->(c:County), (a)-[:IN_REPORT]->(r:SeasonalReport) "
        "RETURN r.report_id AS report, c.name AS county ORDER BY county",
        name="Canada Jay",
    )
    assert [(r["report"], r["county"]) for r in records] == [
        ("2017-Winter", "Aitkin"),
        ("2017-Winter", "Anoka"),
    ]


def test_counts_match_the_seed_and_a_rerun_adds_nothing(driver, seed):
    expected_nodes = {group.label: len(group.rows) for group in seed.nodes}
    expected_relationships = Counter()
    for group in seed.relationships:
        expected_relationships[f"{group.start}-{group.type}->{group.end}"] += len(group.rows)
    first = graph_counts(driver)
    write_seed(driver, seed, rebuild=False)
    assert graph_counts(driver) == first
    assert first[0] == expected_nodes
    assert first[1] == {kind: n for kind, n in expected_relationships.items() if n}
    assert first[1]["Page-MENTIONS->TaxonName"] == 5


def test_schema_has_a_unique_key_per_label(driver, seed):
    records, _, _ = driver.execute_query(
        "SHOW CONSTRAINTS YIELD labelsOrTypes, properties, type "
        "RETURN labelsOrTypes[0] AS label, properties[0] AS key, type"
    )
    keys = {r["label"]: r["key"] for r in records if r["type"] == "NODE_PROPERTY_UNIQUENESS"}
    assert keys["TaxonName"] == "name"
    assert keys["Page"] == "page_id"
    assert len(keys) == len({group.label for group in seed.nodes})


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        pytest.param("gray-jay", NameMatch(("Gray Jay",), ("Canada Jay",)), id="renamed"),
        pytest.param(
            "Traills Flycatcher",
            NameMatch(("Traill's Flycatcher",), ("Alder Flycatcher", "Willow Flycatcher")),
            id="split-with-no-minnesota-species",
        ),
        pytest.param(
            "Common Moorhen",
            NameMatch(("Common Moorhen",), ("Common Gallinule",)),
            id="own-taxon-wins-over-the-names-it-became",
        ),
        pytest.param("Carbonated Warbler", NameMatch(("Carbonated Warbler",), ()), id="no-taxon"),
        pytest.param("Dodo", NameMatch((), ()), id="unknown"),
    ],
)
def test_a_name_matches_its_taxa(driver, seed, asked, expected):
    assert SpeciesGraph(driver).match(asked) == expected


def test_history_lists_family_and_older_names(driver, seed):
    [jay] = SpeciesGraph(driver).history(["Canada Jay"])
    assert (jay.name, jay.family, jay.family_sci_name) == ("Canada Jay", "Other Birds", "Avidae")
    assert ("Gray Jay", "renamed") in {(n.name, n.kind) for n in jay.other_names}
    assert "Canada Jay" not in {n.name for n in jay.other_names}


def test_history_of_a_split_species_names_the_split(driver, seed):
    [alder] = SpeciesGraph(driver).history(["Alder Flycatcher"])
    assert ("Traill's Flycatcher", "split") in {(n.name, n.kind) for n in alder.other_names}


def test_articles_under_any_name_of_the_taxon_are_one_article_each(driver, seed):
    graph = SpeciesGraph(driver)
    found = graph.articles(graph.match("Canada Jay"))
    assert found.total == 1
    [article] = found.articles
    assert article.citation == "*The Loon* Vol. 90, No. 2 (2018), pp. 45-46"
    assert (article.names, article.index_types) == (("Canada Jay", "Gray Jay"), ("N", "NP"))


def test_articles_stop_at_the_limit_and_count_them_all(driver, seed):
    graph = SpeciesGraph(driver)
    found = graph.articles(graph.match("Common Loon"), limit=1)
    assert found.total == 2
    assert [a.headline for a in found.articles] == ["Backwards"]


def test_a_wrong_password_is_a_login_error(driver):
    with (
        neo4j.GraphDatabase.driver(TEST_URL, auth=(DEFAULT_USER, "wrong")) as wrong,
        pytest.raises(GraphLoginError),
    ):
        SpeciesGraph(wrong).match("Gray Jay")
