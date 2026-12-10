import pytest

from loon_graphrag.graph import (
    AMBIGUOUS_SPLIT,
    GROUP,
    STATE_PROPERTIES,
    UNRESOLVED,
    article_id,
    build_seed,
)

GRAY_JAYS = "2018-p45-gray-jays-at-sax-zim"
PROCEEDINGS = "2018-p81-proceedings-of-the-minnesota-ornithologists-union"


@pytest.fixture
def seed(graph_reference_dir):
    return build_seed(graph_reference_dir)


def nodes(seed, label):
    rows = [row for group in seed.nodes if group.label == label for row in group.rows]
    key = next(iter(rows[0]))
    return {row[key]: row for row in rows}


def links(seed, kind, start):
    return {
        (row["start"], row["end"]): row["properties"]
        for group in seed.relationships
        if group.type == kind and group.start == start
        for row in group.rows
    }


def test_article_id_ignores_apostrophe_style_and_case():
    assert article_id(2018, 81, "Ornithologists' Union") == article_id(
        2018, 81, "ORNITHOLOGISTS’ UNION"
    )
    assert article_id(2018, 81, "Ornithologists' Union") == "2018-p81-ornithologists-union"


def test_taxa_keep_every_aou_row_with_its_family(seed):
    taxa = nodes(seed, "Taxon")
    assert taxa["Redpoll (Hoary)"]["category"] == "form"
    assert taxa["Common Loon"]["category"] == "species"
    assert nodes(seed, "Family")["Gaviidae"]["journal_labels"] == ["Divers", "Loons"]
    assert ("Common Loon", "Gaviidae") in links(seed, "IN_FAMILY", "Taxon")


def test_taxa_carry_their_state_checklist_status(seed):
    taxa = nodes(seed, "Taxon")
    assert {key: taxa["Merlin"][key] for key in taxa["Merlin"] if key.startswith("state_")} == {
        "state_status": "R",
        "state_evidence": None,
        "state_breeding": True,
        "state_breeding_note": "H",
        "state_annotation": "About Merlin.",
    }
    assert taxa["American Herring Gull"]["state_status"] == "C"
    duck = taxa["Long-tailed Duck"]
    assert {key: duck[key] for key in duck if key.startswith("state_")} == dict.fromkeys(
        STATE_PROPERTIES
    )
    assert seed.skipped["state_checklist: 'Carbonated Warbler' resolves to no single taxon"] == 1


def test_counties_join_one_region_per_scheme(seed):
    assert set(links(seed, "IN_REGION", "County")) == {
        ("Aitkin", "region:Northeast"),
        ("Aitkin", "half:North"),
        ("Aitkin", "subregion:NC"),
        ("Anoka", "region:Southeast"),
        ("Anoka", "half:South"),
        ("Anoka", "subregion:CE"),
    }


def test_issues_number_by_season_and_run_to_the_next_issue(seed):
    issues = nodes(seed, "Issue")
    assert sorted(issues) == ["1990-1", "1990-2", "1990-4", "2018-1", "2018-2", "2018-4"]
    assert (issues["2018-2"]["first_page"], issues["2018-2"]["last_page"]) == (40, 79)
    assert (issues["2018-4"]["first_page"], issues["2018-4"]["last_page"]) == (80, 120)
    assert issues["2018-4"]["journal"] == "The Loon"
    assert seed.skipped["issue_pages: issue with no pages"] == 1
    in_issue = links(seed, "IN_ISSUE", "Page")
    assert len(nodes(seed, "Page")) == len(in_issue) == 120 + 30
    assert ("2018-p79", "2018-2") in in_issue


def test_articles_merge_headline_spellings_and_keep_index_type(seed):
    assert set(nodes(seed, "Article")) == {
        GRAY_JAYS,
        PROCEEDINGS,
        "2018-p50-backwards",
        "2018-p60-mystery",
    }
    mentions = links(seed, "MENTIONS", "Article")
    assert mentions[GRAY_JAYS, "Gray Jay"] == {"index_type": "N"}
    assert mentions[GRAY_JAYS, "Canada Jay"] == {"index_type": "NP"}
    assert links(seed, "PUBLISHED_IN", "Article")[GRAY_JAYS, "2018-2"] == {}


def test_article_pages_skip_a_page2_before_page1_and_pages_outside_the_volume(seed):
    on_page = set(links(seed, "ON_PAGE", "Article"))
    assert {page for article, page in on_page if article == GRAY_JAYS} == {"2018-p45", "2018-p46"}
    backwards = {page for article, page in on_page if article == "2018-p50-backwards"}
    assert backwards == {"2018-p50", "2018-p51"}
    assert nodes(seed, "Article")["2018-p50-backwards"]["last_page"] == 51
    assert seed.skipped["article_index: page2 before page1, kept page1 only"] == 1
    assert seed.skipped["article_index: first page outside its volume"] == 1


def test_species_pages_expand_to_each_page_and_skip_unloadable_rows(seed):
    mentions = set(links(seed, "MENTIONS", "Page"))
    assert {("2018-p2", "Gray Jay"), ("2018-p3", "Gray Jay"), ("2018-p5", "Duck")} <= mentions
    assert len(mentions) == 5
    assert seed.skipped["species_pages: year 0"] == 1
    assert seed.skipped["species_pages: duplicate row"] == 1
    assert seed.skipped["species_pages: blank name"] == 1


def test_seasonal_accounts_link_report_name_counties_and_cited_articles(seed):
    account = "account-2017-winter-gray-jay"
    assert set(nodes(seed, "SeasonalAccount")) == {account, "account-2017-winter-mallard"}
    assert (account, "2017-Winter") in links(seed, "IN_REPORT", "SeasonalAccount")
    assert (account, "Gray Jay") in links(seed, "ABOUT", "SeasonalAccount")
    assert ("Gray Jay", "2017-Winter") in links(seed, "REPORTED_IN", "TaxonName")
    county_links = links(seed, "MENTIONS_COUNTY", "SeasonalAccount")
    assert set(county_links) == {(account, "Aitkin"), (account, "Anoka")}
    assert set(links(seed, "CITES", "SeasonalAccount")) == {(account, GRAY_JAYS)}
    assert seed.skipped["seasonal_reports: article reference matches no article"] == 1
    assert seed.skipped["seasonal_reports: county 'Ottertail' not in the county list"] == 1
    assert seed.skipped["seasonal_reports: before the first account year"] == 1


def test_seasonal_reports_link_the_printing_issue(seed):
    reports = nodes(seed, "SeasonalReport")
    assert set(reports) == {"2017-Winter", "1989-Unknown"}
    assert set(links(seed, "PUBLISHED_IN", "SeasonalReport")) == {("2017-Winter", "2018-4")}
    assert seed.skipped["seasonal_report_pages: first page outside its volume"] == 1
    on_page = set(links(seed, "ON_PAGE", "SeasonalReport"))
    assert {page for report, page in on_page if report == "1989-Unknown"} == {
        "1990-p1",
        "1990-p2",
        "1990-p3",
    }


@pytest.mark.parametrize(
    ("name", "kind", "taxon"),
    [
        pytest.param("Canada Jay", "current", "Canada Jay", id="current"),
        pytest.param("Gray Jay", "renamed", "Canada Jay", id="curated-renamed"),
        pytest.param("Common Moorhen", "split", "Common Gallinule", id="curated-over-aou"),
        pytest.param("Eurasian Moorhen", "clements", "Common Moorhen", id="clements-name"),
        pytest.param("Redpoll (Hoary)", "current", "Redpoll (Hoary)", id="form-keeps-own-taxon"),
        pytest.param("Ou", "current", "Ou", id="short-aou-name"),
        pytest.param(
            "Eastern Wood Pewee", "misspelling", "Eastern Wood-Pewee", id="curated-respelling"
        ),
        pytest.param("Traill's Flycatcher", "split", None, id="split-no-minnesota-species"),
        pytest.param("Duck", GROUP, None, id="group"),
        pytest.param("Carbonated Warbler", UNRESOLVED, None, id="unresolved"),
    ],
)
def test_taxon_names_resolve_in_order(seed, name, kind, taxon):
    assert nodes(seed, "TaxonName")[name]["kind"] == kind
    refers_to = {end for start, end in links(seed, "REFERS_TO", "TaxonName") if start == name}
    assert refers_to == ({taxon} if taxon else set())


def test_name_changes_link_old_names_to_current_names(seed):
    assert ("Gray Jay", "Canada Jay") in links(seed, "RENAMED_TO", "TaxonName")
    splits = links(seed, "SPLIT_INTO", "TaxonName")
    assert {("Common Moorhen", "Common Gallinule"), ("Common Moorhen", "Eurasian Moorhen")} <= set(
        splits
    )
    assert [pair for pair in splits if pair[0] == pair[1]] == []
    lumped = links(seed, "LUMPED_INTO", "TaxonName")
    assert {("Redpoll (Hoary)", "Redpoll"), ("Hoary Redpoll", "Redpoll")} <= set(lumped)


def test_names_report_rows_that_do_not_resolve_to_one_taxon(seed):
    assert seed.names == {
        (GROUP, "Duck"): 1,
        (AMBIGUOUS_SPLIT, "Traill's Flycatcher"): 1,
        (UNRESOLVED, "Carbonated Warbler"): 1,
    }
