"""Framework-agnostic search service with offline embedding fallback."""

import logging
from collections.abc import Sequence
from datetime import date

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import InvalidQueryError
from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchMode, SearchResponse
from app.db.repositories.search import SearchRepository
from app.search.embeddings import (
    EMBEDDING_DIMENSION,
    EmbeddingProvider,
    HashFallbackEmbeddingProvider,
    get_embedding_provider,
)

logger = logging.getLogger(__name__)


class SafeEmbeddingProvider(EmbeddingProvider):
    """Wraps primary EmbeddingProvider and falls back to HashFallbackEmbeddingProvider offline."""

    def __init__(
        self,
        primary: EmbeddingProvider,
        fallback: EmbeddingProvider | None = None,
    ) -> None:
        self._primary = primary
        self._fallback = fallback or HashFallbackEmbeddingProvider(dimension=EMBEDDING_DIMENSION)
        self._use_fallback = False

    @property
    def dimension(self) -> int:
        if self._use_fallback:
            return self._fallback.dimension
        return self._primary.dimension

    @property
    def model_name(self) -> str:
        if self._use_fallback:
            return self._fallback.model_name
        return self._primary.model_name

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        if self._use_fallback:
            return self._fallback.embed_texts(texts)
        try:
            return self._primary.embed_texts(texts)
        except Exception as exc:
            logger.warning(
                "Primary embedding provider unavailable; falling back to hash embeddings",
                extra={"model_name": self._primary.model_name, "error_type": type(exc).__name__},
            )
            self._use_fallback = True
            return self._fallback.embed_texts(texts)


def resolve_embedding_provider(
    settings: Settings,
    *,
    override: EmbeddingProvider | None = None,
    use_fallback: bool = False,
) -> EmbeddingProvider:
    """Resolve the configured EmbeddingProvider with offline fallback protection."""
    if override is not None:
        return override
    if use_fallback or settings.embedding_model == "hash-fallback":
        return HashFallbackEmbeddingProvider()
    primary = get_embedding_provider(settings.embedding_model, use_fallback=False)
    return SafeEmbeddingProvider(primary)


class SearchService:
    """Business service for keyword, semantic, and hybrid RRF search."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        *,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._repo = SearchRepository(db)
        self._embedding_provider = resolve_embedding_provider(settings, override=embedding_provider)

    def search(
        self,
        *,
        query: str,
        mode: SearchMode = SearchMode.HYBRID,
        status: DocumentStatus | None = None,
        supplier: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> SearchResponse:
        """Execute keyword, semantic, or hybrid search over indexed chunks."""
        cleaned = query.strip()
        if not cleaned:
            raise InvalidQueryError("Search query parameter 'q' must not be empty.")

        return self._repo.search(
            query=cleaned,
            mode=mode,
            embedding_provider=self._embedding_provider,
            status=status,
            supplier=supplier,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
