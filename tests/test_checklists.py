import json
from pathlib import Path

import httpx
import pytest

from loon_graphrag import checklists
from loon_graphrag.checklists import (
    AOS_URL,
    CLEMENTS_URL,
    SORT_STEP,
    ChecklistColumnError,
    ExtraTaxon,
    UnknownAnchorError,
    UnknownFamilyError,
    alpha,
    aou_rows,
    clements_rows,
    extra_taxa,
    main,
    unmatched_curated_names,
    unmatched_families,
)
from loon_graphrag.species_names import SPECIES, taxon_category
from loon_graphrag.synonyms import ChangeKind, CuratedName

AOS_CSV = """\
id,rank,common_name,french_name,order,family,subfamily,genus,species,annotation
2,species,Snow Goose,Oie des neiges,Anseriformes,Anatidae,,Anser,Anser caerulescens,""
1,species,Ross’s Goose,Oie de Ross,Anseriformes,Anatidae,,Anser,Anser rossii,""
9,species,American Egret,Grande Aigrette,Pelecaniformes,Ardeidae,,Ardea,Ardea egretta,""
"""

CLEMENTS_CSV = """\
SCIENTIFIC_NAME,COMMON_NAME,SPECIES_CODE,CATEGORY,TAXON_ORDER,FAMILY_COM_NAME,FAMILY_SCI_NAME
Anser caerulescens,Snow Goose,snogoo,species,250.0,"Ducks, Geese, and Waterfowl",Anatidae
Anser caerulescens/rossii,Snow/Ross's Goose,y00469,slash,252.0,Ducks,Anatidae
Anser rossii,Ross's Goose,rosgoo,species,253.0,"Ducks, Geese, and Waterfowl",Anatidae
Ardea alba,Great Egret,greegr,species,7729.0,"Herons, Egrets, and Bitterns",Ardeidae
"""

HYBRID = ExtraTaxon("Snow Goose X Ross's Goose", "Ross's Goose", "caerulescens X a. rossii")
SPUH = ExtraTaxon("Anser goose", "Ross's Goose", "sp.")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("Highland Tinamou", "Tinamou, Highland", id="species"),
        pytest.param("Black-and-white Warbler", "Warbler, Black-and-white", id="hyphens"),
        pytest.param("Gray-crowned Rosy-Finch", "Rosy-Finch, Gray-crowned", id="hyphenated-group"),
        pytest.param("Merlin", "Merlin", id="one-word"),
        pytest.param("Merlin (Taiga)", "Merlin (Taiga)", id="one-word-form"),
        pytest.param("Green-winged Teal (Eurasian)", "Teal, Green-winged (Eurasian)", id="form"),
        pytest.param("Cygnus swan", "swan, Cygnus", id="spuh"),
        pytest.param("Gadwall X Mallard", "Mallard, Gadwall X", id="hybrid"),
    ],
)
def test_alpha_puts_the_last_word_first(name, expected):
    assert alpha(name) == expected


def test_clements_rows_keep_species_only():
    assert clements_rows(CLEMENTS_CSV) == [
        {
            "rec_id": 250,
            "bird_name": "Snow Goose",
            "family": "Ducks, Geese, and Waterfowl",
            "scifamily": "Anatidae",
            "genus": "Anser",
            "scispecies": "caerulescens",
            "alpha": "Snow Goose",
        },
        {
            "rec_id": 253,
            "bird_name": "Ross's Goose",
            "family": "Ducks, Geese, and Waterfowl",
            "scifamily": "Anatidae",
            "genus": "Anser",
            "scispecies": "rossii",
            "alpha": "Ross's Goose",
        },
        {
            "rec_id": 7729,
            "bird_name": "Great Egret",
            "family": "Herons, Egrets, and Bitterns",
            "scifamily": "Ardeidae",
            "genus": "Ardea",
            "scispecies": "alba",
            "alpha": "Great Egret",
        },
    ]


def test_aou_rows_follow_the_aos_order_with_extras_after_their_species():
    rows = aou_rows(AOS_CSV, clements_rows(CLEMENTS_CSV), [HYBRID, SPUH])

    assert [(row["rec_id"], row["bird_name"]) for row in rows] == [
        (SORT_STEP, "Snow Goose"),
        (2 * SORT_STEP, "Ross's Goose"),
        (2 * SORT_STEP + 1, "Snow Goose X Ross's Goose"),
        (2 * SORT_STEP + 2, "Anser goose"),
        (3 * SORT_STEP, "American Egret"),
    ]


def test_aou_rows_map_aos_fields_and_take_names_from_clements():
    rows = aou_rows(AOS_CSV, clements_rows(CLEMENTS_CSV), [])

    assert rows[1] == {
        "rec_id": 2 * SORT_STEP,
        "bird_name": "Ross's Goose",
        "family": "Ducks, Geese, and Waterfowl",
        "scifamily": "Anatidae",
        "genus": "Anser",
        "scispecies": "rossii",
        "alpha": "Goose, Ross's",
        "clements_name": "Ross's Goose",
        "order": "Anseriformes",
    }
    assert rows[2]["clements_name"] == "American Egret"


def test_an_extra_takes_its_species_family_and_genus():
    rows = aou_rows(AOS_CSV, clements_rows(CLEMENTS_CSV), [HYBRID])

    assert rows[2] == {
        "rec_id": 2 * SORT_STEP + 1,
        "bird_name": "Snow Goose X Ross's Goose",
        "family": "Ducks, Geese, and Waterfowl",
        "scifamily": "Anatidae",
        "genus": "Anser",
        "scispecies": "caerulescens X a. rossii",
        "alpha": "Goose, Snow Goose X Ross's",
        "clements_name": "Snow Goose X Ross's Goose",
        "order": "Anseriformes",
    }


def test_an_extra_after_a_name_the_aos_lacks_is_an_error():
    stray = ExtraTaxon("Marsh Wren (Western)", "Marsh Wren", "sp.")

    with pytest.raises(UnknownAnchorError) as caught:
        aou_rows(AOS_CSV, clements_rows(CLEMENTS_CSV), [HYBRID, stray])

    assert (caught.value.name, caught.value.after) == ("Marsh Wren (Western)", "Marsh Wren")


def test_an_aos_family_without_clements_species_is_an_error():
    clements = [row for row in clements_rows(CLEMENTS_CSV) if row["scifamily"] != "Ardeidae"]

    with pytest.raises(UnknownFamilyError) as caught:
        aou_rows(AOS_CSV, clements, [])

    assert caught.value.scifamily == "Ardeidae"


def test_a_page_that_is_not_the_checklist_is_an_error():
    with pytest.raises(ChecklistColumnError) as caught:
        aou_rows("<html><body>Sign in</body></html>", [], [])

    assert (caught.value.source, caught.value.column) == (AOS_URL, "common_name")


def test_the_extra_taxa_are_forms_hybrids_spuhs_and_slashes():
    extras = extra_taxa()

    assert len(extras) == 92
    assert all(extra.name and extra.after and extra.scispecies for extra in extras)
    assert [e.name for e in extras if taxon_category(e.name, e.scispecies) == SPECIES] == []


def test_unmatched_curated_names_are_those_whose_target_is_gone():
    aou = [{"bird_name": "American Egret", "clements_name": "Great Egret"}]
    curated = [
        CuratedName("Common Egret", ChangeKind.RENAMED, ("Great Egret",), None, ""),
        CuratedName("Willet", ChangeKind.SPLIT, ("Prairie Willet", "Saltmarsh Willet"), None, ""),
    ]

    assert unmatched_curated_names(curated, aou) == ["Willet"]


def test_unmatched_families_are_those_no_aou_row_has():
    families = [
        {"loon_family": "Loons", "family": "Loons"},
        {"loon_family": "Turkeys", "family": "Turkeys"},
    ]

    assert unmatched_families(families, [{"family": "Loons"}]) == ["Turkeys"]


class Publishers:
    """A fake AOS and eBird: each checklist URL answers with its CSV."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.bodies = {AOS_URL: AOS_CSV, CLEMENTS_URL: CLEMENTS_CSV}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        return httpx.Response(200, text=self.bodies[str(request.url)])


@pytest.fixture
def publishers(monkeypatch) -> Publishers:
    site = Publishers()
    real_client = checklists.make_client
    real_polite = checklists.PoliteClient
    monkeypatch.setattr(checklists, "make_client", lambda: real_client(httpx.MockTransport(site)))
    monkeypatch.setattr(
        checklists, "PoliteClient", lambda http: real_polite(http, sleep=lambda _: None)
    )
    monkeypatch.setattr(checklists, "extra_taxa", lambda: [HYBRID])
    return site


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_cli_writes_the_name_files(tmp_path, publishers):
    reference = tmp_path / "reference"

    main(["--reference", str(reference), "--cache", str(tmp_path / "cache")])

    assert [row["bird_name"] for row in read_jsonl(reference / "aou.jsonl")] == [
        "Snow Goose",
        "Ross's Goose",
        "Snow Goose X Ross's Goose",
        "American Egret",
    ]
    assert len(read_jsonl(reference / "clements.jsonl")) == 3
    families = read_jsonl(reference / "families.jsonl")
    assert {"loon_family": "Towhees, Sparrows", "family": "New World Sparrows"} in families
    assert publishers.requests == [AOS_URL, CLEMENTS_URL]


def test_cli_reads_cached_checklists_unless_forced(tmp_path, publishers):
    args = ["--reference", str(tmp_path / "reference"), "--cache", str(tmp_path / "cache")]
    main(args)

    main(args)
    assert len(publishers.requests) == 2

    main([*args, "--force"])
    assert len(publishers.requests) == 4


def test_cli_exits_when_a_publisher_refuses(tmp_path, monkeypatch):
    real_client = checklists.make_client
    refuse = httpx.MockTransport(lambda _: httpx.Response(403))
    monkeypatch.setattr(checklists, "make_client", lambda: real_client(refuse))

    with pytest.raises(SystemExit, match="403"):
        main(["--reference", str(tmp_path / "reference"), "--cache", str(tmp_path / "cache")])

    assert not (tmp_path / "reference").exists()


def test_a_download_that_is_not_the_checklist_keeps_the_cached_copy(tmp_path, publishers):
    cache = tmp_path / "cache"
    args = ["--reference", str(tmp_path / "reference"), "--cache", str(cache)]
    main(args)
    publishers.bodies[AOS_URL] = "<html><body>Sign in</body></html>"

    with pytest.raises(SystemExit, match="common_name"):
        main([*args, "--force"])

    assert (cache / "aos.csv").read_text(encoding="utf-8") == AOS_CSV
    assert not (cache / "aos.csv.part").exists()
