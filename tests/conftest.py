import hashlib
import json
import math
import os
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest
from opensearchpy import OpenSearch
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

from loon_graphrag.index import search_pipeline_name
from loon_graphrag.sections import SEASONAL_REPORT_PAGES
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


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


def write_jsonl(path: Path, rows: Iterable[dict]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def aou_row(bird_name: str, alpha: str, clements_name: str | None = None) -> dict:
    return {"bird_name": bird_name, "alpha": alpha, "clements_name": clements_name or bird_name}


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
    aou_row("Quiscalus grackle", "grackle, Quiscalus"),
    aou_row("Common Grackle", "Grackle, Common"),
]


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
        [{"bird_name": "American Barn Owl", "alpha": "Owl, Barn", "family": "Barn-Owls"}],
    )
    write_jsonl(
        folder / "aou.jsonl", [*AOU_ROWS, aou_row("American Barn Owl", "Owl, American Barn")]
    )
    return folder
