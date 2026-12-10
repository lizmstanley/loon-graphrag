import hashlib
import json
import math
import os
import uuid
from collections import deque
from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest
from opensearchpy import OpenSearch
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

from loon_graphrag.index import search_pipeline_name
from loon_graphrag.issue import journal_name, volume_number
from loon_graphrag.model_client import ModelReply, ModelRequest, Usage
from loon_graphrag.pages import PageSource
from loon_graphrag.search import Passage
from loon_graphrag.seasonal_accounts import SEASONAL_REPORTS
from loon_graphrag.sections import SEASONAL_REPORT_PAGES, Section
from loon_graphrag.state_checklist import STATE_CHECKLIST
from loon_graphrag.synonyms import CLEMENTS

OPENSEARCH_URL = os.environ.get("OPENSEARCH_URL", "http://localhost:9200")


class FakeEmbedder:
    """Unit vectors derived from a hash of the text: the same text always gets the same
    vector, with no model download."""

    model_name = "fake-hash"
    dimension = 8

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        raw = [byte - 127.5 for byte in digest[: self.dimension]]
        norm = math.sqrt(sum(x * x for x in raw))
        return [x / norm for x in raw]


class FakeModelClient:
    """Returns scripted replies in order and records each request."""

    def __init__(self, *texts: str | None, model: str = "fake-model") -> None:
        self.replies = deque(texts)
        self.requests: list[ModelRequest] = []
        self._model = model

    @property
    def model(self) -> str:
        return self._model

    @property
    def cache_scope(self) -> dict[str, str]:
        return {}

    def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        return ModelReply(self.replies.popleft(), Usage(100, 10))


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


def write_jsonl(path: Path, rows: Iterable[dict]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def aou_row(
    bird_name: str, alpha: str, clements_name: str | None = None, scispecies: str = "avis"
) -> dict:
    return {
        "bird_name": bird_name,
        "alpha": alpha,
        "clements_name": clements_name or bird_name,
        "scispecies": "sp." if "(" in bird_name else scispecies,
    }


AOU_ROWS = [
    aou_row("Common Loon", "Loon, Common"),
    aou_row("Long-tailed Duck", "Duck, Long-tailed"),
    aou_row("Canada Jay", "Jay, Canada"),
    aou_row("Wood Duck", "Duck, Wood"),
    aou_row("Snow Goose", "Goose, Snow"),
    aou_row("Common Gallinule", "Gallinule, Common"),
    aou_row("Common Moorhen", "Moorhen, Common", "Eurasian Moorhen"),
    aou_row("Eastern Wood-Pewee", "Wood-Pewee, Eastern"),
    aou_row("Black-capped Chickadee", "Chickadee, Black-capped"),
    aou_row("American Herring Gull", "Gull, American Herring", "Herring Gull"),
    aou_row("Alder Flycatcher", "Flycatcher, Alder"),
    aou_row("Willow Flycatcher", "Flycatcher, Willow"),
    aou_row("Redpoll", "Redpoll"),
    aou_row("Redpoll (Hoary)", "Redpoll (Hoary)", "Hoary Redpoll"),
    aou_row("Merlin", "Merlin"),
    aou_row("Mallard", "Mallard"),
    aou_row("Ou", "Ou"),
    aou_row("Blackburnian Warbler", "Warbler, Blackburnian"),
    aou_row("Blackpoll Warbler", "Warbler, Blackpoll"),
    aou_row("Red-tailed Hawk", "Hawk, Red-tailed"),
    aou_row("Quiscalus grackle", "grackle, Quiscalus", scispecies="sp."),
    aou_row("Common Grackle", "Grackle, Common"),
]


def checklist_row(name: str, status: str | None, **fields) -> dict:
    return {
        "name": name,
        "sci_name": "Avis avis",
        "status": status,
        "evidence": None,
        "breeding": False,
        "breeding_note": None,
        "annotation": f"About {name}.",
        **fields,
    }


STATE_CHECKLIST_ROWS = [
    checklist_row("Common Loon", "R", breeding=True, annotation="Breeds north."),
    checklist_row("Merlin", "R", breeding=True, breeding_note="H"),
    checklist_row("Mallard", "R"),
    checklist_row("Herring Gull", "C"),
    checklist_row("Redpoll", "R"),
    checklist_row("Snow Goose", "A", evidence="O"),
    checklist_row("Carbonated Warbler", "A"),
    checklist_row("Hoary Redpoll", None),
    checklist_row("Long-tailed Duck", None),
]
"""Herring Gull resolves to American Herring Gull. Carbonated Warbler resolves to no
species. Hoary Redpoll was removed but resolves to the listed Redpoll."""


def make_passage(
    chunk_id: str, text: str, *, year: int, issue: int, printed_page: int, heading=None
) -> Passage:
    return Passage(
        id=chunk_id,
        journal=journal_name(year),
        year=year,
        volume=volume_number(year),
        issue=issue,
        pdf_page=1,
        printed_page=printed_page,
        page_source=PageSource.HEADER,
        section=Section.ARTICLE,
        heading=heading,
        text=text,
    )


def chunk_row(chunk_id: str, text: str, *, year=2018, issue=4, printed_page=150) -> dict:
    return {
        "id": chunk_id,
        "journal": "The Loon",
        "year": year,
        "volume": year - 1928,
        "issue": issue,
        "pdf_page": 1,
        "printed_page": printed_page,
        "page_source": "header" if printed_page else "none",
        "heading": "Field Notes",
        "kind": "text",
        "text": text,
    }


@pytest.fixture(scope="module")
def client():
    """The OpenSearch at $OPENSEARCH_URL. Skips the test when it is unreachable, except
    under CI, where the workflow starts one."""
    client = OpenSearch(hosts=[OPENSEARCH_URL], timeout=30)
    try:
        client.info()
    except OpenSearchConnectionError:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"OpenSearch is unreachable at {OPENSEARCH_URL}")
    return client


@pytest.fixture
def alias(client):
    name = f"loon-test-{uuid.uuid4().hex[:8]}"
    yield name
    client.indices.delete(index=f"{name}-v1", ignore_unavailable=True)
    client.search_pipeline.delete(id=search_pipeline_name(name), ignore=404)


def graph_aou_row(rec_id: int, row: dict) -> dict:
    loon = row["bird_name"] == "Common Loon"
    return {
        **row,
        "rec_id": rec_id,
        "family": "Loons" if loon else "Other Birds",
        "scifamily": "Gaviidae" if loon else "Avidae",
        "genus": "Gavia" if loon else "Avis",
        "scispecies": "sp." if "(" in row["bird_name"] else "immer",
        "order": "Gaviiformes" if loon else "Aviformes",
    }


def article_row(species: str, headline: str, page1: int, page2: str = "", kind="N") -> dict:
    return {
        "species": species,
        "type": kind,
        "headline": headline,
        "vol": 90,
        "issue": "",
        "page1": page1,
        "page2": page2,
    }


def county_row(county: str, region: str, half: str, subregion: str, number: str) -> dict:
    return {
        "county": county,
        "region": region,
        "half": half,
        "subregion": subregion,
        "number": number,
    }


def account_row(year: int, season: str, species: str, note: str) -> dict:
    """A row of the seasonal report reference file."""
    return {
        "rec_id": 1,
        "species": species,
        "hybrid": "",
        "year": str(year),
        "season": season,
        "north": "",
        "south": "",
        "note": note,
    }


def issue_row(year: int, *starts: str, last: str) -> dict:
    seasons = ("spring", "summer", "fall", "winter")
    return {"year": str(year), "last": last, **dict(zip(seasons, starts, strict=True))}


@pytest.fixture
def graph_reference_dir(tmp_path):
    """Reference files for 2018, whose fall issue was not published, and 1990, whose
    fall and winter issues start on the same page."""
    folder = tmp_path / "graph-reference"
    folder.mkdir()
    write_jsonl(folder / "aou.jsonl", [graph_aou_row(i, row) for i, row in enumerate(AOU_ROWS)])
    write_jsonl(folder / CLEMENTS, [{"bird_name": "Mallard", "alpha": "Mallard"}])
    write_jsonl(folder / STATE_CHECKLIST, STATE_CHECKLIST_ROWS)
    write_jsonl(
        folder / "families.jsonl",
        [
            {"loon_family": "Loons", "family": "Loons", "family_tag": "loons"},
            {"loon_family": "Divers", "family": "Loons", "family_tag": "divers"},
        ],
    )
    write_jsonl(
        folder / "counties.jsonl",
        [
            county_row("Aitkin", "Northeast", "North", "NC", "20"),
            county_row("Anoka", "Southeast", "South", "CE", "46"),
        ],
    )
    write_jsonl(
        folder / "issue_pages.jsonl",
        [
            issue_row(2018, "1", "40", "noissue", "80", last="120"),
            issue_row(1990, "1", "10", "20", "20", last="30"),
        ],
    )
    proceedings = "Proceedings of the Minnesota Ornithologists{} Union"
    write_jsonl(
        folder / "article_index.jsonl",
        [
            article_row("Gray Jay", "Gray Jays at Sax-Zim", 45, "46"),
            article_row("Canada Jay", "Gray Jays at Sax-Zim", 45, "46", kind="NP"),
            article_row("Common Loon", proceedings.format("'"), 81),
            article_row("Common Loon", proceedings.format("’"), 81),
            article_row("Common Loon", "Backwards", 50, "51"),
            article_row("Mallard", "Backwards", 50, "41"),
            article_row("Mallard", "Too Far", 500),
            article_row("Carbonated Warbler", "Mystery", 60),
        ],
    )
    write_jsonl(
        folder / "species_pages.jsonl",
        [
            {"species": "Gray Jay", "year": 2018, "first": 2, "last": 3},
            {"species": "Canada Jay", "year": 2018, "first": 41, "last": 41},
            {"species": "Duck", "year": 2018, "first": 5, "last": 5},
            {"species": "Duck", "year": 2018, "first": 5, "last": 5},
            {"species": "Traill's Flycatcher", "year": 2018, "first": 6, "last": 6},
            {"species": "Mallard", "year": 0, "first": 3, "last": 164},
            {"species": " ", "year": 2018, "first": 7, "last": 7},
        ],
    )
    write_jsonl(
        folder / SEASONAL_REPORT_PAGES,
        [
            {"year": 2017, "season": "Winter", "issue": 2018, "first": 85, "last": 90},
            {"year": 1989, "season": "", "issue": 1990, "first": 0, "last": 3},
        ],
    )
    write_jsonl(
        folder / SEASONAL_REPORTS,
        [
            account_row(2017, "Winter", "Gray Jay", "Aitkin QRS, Anoka Co. (The Loon 90:46)."),
            account_row(2017, "Winter", "Mallard", "Ottertail Co. (The Loon 90:300)."),
            account_row(1960, "Winter", "Mallard", "Before the first account year."),
        ],
    )
    return folder


@pytest.fixture
def reference_dir(tmp_path):
    folder = tmp_path / "reference"
    folder.mkdir()
    write_jsonl(
        folder / SEASONAL_REPORT_PAGES,
        [{"year": 2018, "season": "Spring", "issue": 2018, "first": 148, "last": 184}],
    )
    write_jsonl(
        folder / CLEMENTS,
        [{"bird_name": "American Barn Owl", "alpha": "Owl, Common Barn", "family": "Barn-Owls"}],
    )
    write_jsonl(
        folder / "aou.jsonl",
        [
            *AOU_ROWS,
            aou_row("American Barn Owl", "Owl, American Barn"),
        ],
    )
    write_jsonl(folder / STATE_CHECKLIST, STATE_CHECKLIST_ROWS)
    return folder
