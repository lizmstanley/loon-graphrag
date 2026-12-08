"""Text embeddings from a small local model."""

from collections.abc import Sequence
from typing import Protocol

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One unit-length vector per text, in order."""
        ...


class EmbedDependencyError(RuntimeError):
    """embed: sentence-transformers is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "embed: sentence-transformers is missing; install with `uv sync --extra embed`"
        )


class EmbedDimensionError(RuntimeError):
    """embed: the model does not report its vector size."""

    def __init__(self, model_name: str) -> None:
        super().__init__(f"embed: {model_name} does not report an embedding dimension")
        self.model_name = model_name


class SentenceTransformerEmbedder:
    """A sentence-transformers model, downloaded on first use and run on the CPU or GPU."""

    def __init__(self, model_name: str = DEFAULT_MODEL) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as err:
            raise EmbedDependencyError() from err
        self._model = SentenceTransformer(model_name)
        dimension = self._model.get_embedding_dimension()
        if dimension is None:
            raise EmbedDimensionError(model_name)
        self._dimension = dimension
        self._model_name = model_name

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = self._model.encode(
            list(texts), normalize_embeddings=True, show_progress_bar=False
        )
        return vectors.tolist()
