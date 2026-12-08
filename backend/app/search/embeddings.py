"""Embedding provider interface, sentence-transformers implementation, and offline fallback."""

import hashlib
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

EMBEDDING_DIMENSION = 384
DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class EmbeddingProvider(ABC):
    """Abstract interface for generating fixed-dimension text embeddings."""

    @property
    @abstractmethod
    def dimension(self) -> int:
        """Dimensionality of output vectors."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Identifier of the underlying embedding model."""

    @abstractmethod
    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch of texts into unit-normalized float vectors."""

    def embed_query(self, query: str) -> list[float]:
        """Embed a single search query string."""
        return self.embed_texts([query])[0]


class SentenceTransformerEmbeddingProvider(EmbeddingProvider):
    """Local 384-d sentence-transformers provider with lazy model initialization."""

    def __init__(self, model_name: str = DEFAULT_EMBEDDING_MODEL) -> None:
        self._model_name = model_name
        self._model: Any = None

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIMENSION

    @property
    def model_name(self) -> str:
        return self._model_name

    def _get_model(self) -> Any:
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self._model_name)
        return self._model

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._get_model()
        vectors = model.encode(
            list(texts),
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return [[float(x) for x in vec.tolist()] for vec in vectors]


class HashFallbackEmbeddingProvider(EmbeddingProvider):
    """Deterministic 384-d offline feature-hashing provider when model cache is unavailable."""

    def __init__(self, dimension: int = EMBEDDING_DIMENSION) -> None:
        self._dimension = dimension
        self._model_name = f"hash-fallback-{dimension}d"

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def _hash_feature(self, feature: str, weight: float, vec: list[float]) -> None:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % self._dimension
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dimension
        tokens = _TOKEN_RE.findall(text.lower())

        for tok in tokens:
            self._hash_feature(f"w:{tok}", 1.5, vec)
            if len(tok) >= 3:
                for i in range(len(tok) - 2):
                    self._hash_feature(f"c3:{tok[i : i + 3]}", 0.5, vec)

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            # Return unit vector so pgvector cosine distance never sees a zero vector
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]


def get_embedding_provider(
    model_name: str | None = None,
    *,
    use_fallback: bool = False,
) -> EmbeddingProvider:
    """Return configured SentenceTransformer provider or deterministic offline fallback."""
    if use_fallback or model_name == "hash-fallback":
        return HashFallbackEmbeddingProvider()
    return SentenceTransformerEmbeddingProvider(model_name or DEFAULT_EMBEDDING_MODEL)
