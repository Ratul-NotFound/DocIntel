"""Repository for chunk persistence and keyword/semantic/hybrid search queries."""

from collections.abc import Sequence
from datetime import date
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchMode, SearchResponse
from app.db.models import Chunk
from app.search.chunker import TextChunk
from app.search.embeddings import EmbeddingProvider
from app.search.hybrid import search_documents


class SearchRepository:
    """Data-access layer for indexed search chunks and multi-mode retrieval."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def replace_document_chunks(
        self,
        document_id: UUID,
        chunks: Sequence[TextChunk],
        embeddings: Sequence[Sequence[float]],
    ) -> int:
        """Replace all indexed chunks and 384-d embeddings for a document."""
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have identical lengths.")

        self._db.execute(delete(Chunk).where(Chunk.document_id == document_id))
        rows = [
            Chunk(
                document_id=document_id,
                page_number=chunk.page_no,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                embedding=list(embedding),
                metadata_json=chunk.metadata,
            )
            for chunk, embedding in zip(chunks, embeddings, strict=True)
        ]
        if rows:
            self._db.add_all(rows)
        self._db.flush()
        return len(rows)

    def search(
        self,
        *,
        query: str,
        mode: SearchMode,
        embedding_provider: EmbeddingProvider,
        status: DocumentStatus | None = None,
        supplier: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> SearchResponse:
        """Run keyword, semantic, or hybrid RRF search against PostgreSQL chunks."""
        return search_documents(
            self._db,
            query=query,
            mode=mode,
            embedding_provider=embedding_provider,
            status=status,
            supplier=supplier,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
