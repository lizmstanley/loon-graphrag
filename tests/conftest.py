import hashlib
import json
import math
from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest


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
