"""Loads the graph seed into the Neo4j at $NEO4J_TEST_URL, deleting every node there
first, so it must not point at a graph you want to keep. Skipped when the variable is
unset, except under CI, where the workflow starts one."""

import os
from collections import Counter

import pytest

from loon_graphrag.graph import DEFAULT_PASSWORD, DEFAULT_USER, build_seed, graph_counts, write_seed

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
