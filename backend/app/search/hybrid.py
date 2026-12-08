"""Hybrid search combining FTS keyword and pgvector semantic rankings via RRF."""

from collections.abc import Sequence
from datetime import date
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchMode, SearchResponse, SearchResultItem
from app.search.embeddings import EmbeddingProvider, get_embedding_provider
from app.search.keyword import execute_keyword_search
from app.search.semantic import execute_semantic_search


def reciprocal_rank_fusion(
    keyword_items: Sequence[SearchResultItem],
    semantic_items: Sequence[SearchResultItem],
    *,
    k: int = 60,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[SearchResultItem], int]:
    """Fuse ranked keyword and semantic result lists using RRF: sum(1 / (k + rank))."""
    if k <= 0:
        raise ValueError("RRF constant k must be positive.")

    combined: dict[tuple[UUID, int], dict[str, object]] = {}

    for rank, item in enumerate(keyword_items, start=1):
        key = (item.document_id, item.chunk_index)
        rrf_contrib = 1.0 / (k + rank)
        combined[key] = {
            "item": item,
            "rrf": rrf_contrib,
            "keyword_score": item.keyword_score if item.keyword_score is not None else item.score,
            "semantic_score": item.semantic_score,
        }

    for rank, item in enumerate(semantic_items, start=1):
        key = (item.document_id, item.chunk_index)
        rrf_contrib = 1.0 / (k + rank)
        sem_score = item.semantic_score if item.semantic_score is not None else item.score
        if key in combined:
            entry = combined[key]
            entry["rrf"] = float(entry["rrf"]) + rrf_contrib
            entry["semantic_score"] = sem_score
        else:
            combined[key] = {
                "item": item,
                "rrf": rrf_contrib,
                "keyword_score": item.keyword_score,
                "semantic_score": sem_score,
            }

    fused_items: list[SearchResultItem] = []
    for entry in combined.values():
        base: SearchResultItem = entry["item"]  # type: ignore[assignment]
        kw_score: float | None = entry["keyword_score"]  # type: ignore[assignment]
        sem_score: float | None = entry["semantic_score"]  # type: ignore[assignment]
        rrf_score = round(float(entry["rrf"]), 6)  # type: ignore[arg-type]
        fused_items.append(
            base.model_copy(
                update={
                    "score": rrf_score,
                    "keyword_score": kw_score,
                    "semantic_score": sem_score,
                }
            )
        )

    fused_items.sort(
        key=lambda x: (
            -x.score,
            -max(x.keyword_score or 0.0, x.semantic_score or 0.0),
            str(x.document_id),
            x.chunk_index,
        )
    )
    total = len(fused_items)
    return fused_items[offset : offset + limit], total


def execute_hybrid_search(
    db: Session,
    query: str,
    *,
    embedding_provider: EmbeddingProvider,
    k: int = 60,
    candidate_pool: int = 100,
    status: DocumentStatus | None = None,
    supplier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[SearchResultItem], int]:
    """Run keyword and semantic search candidates and fuse rankings with RRF."""
    pool_size = max(candidate_pool, limit + offset)
    kw_items, _ = execute_keyword_search(
        db,
        query,
        status=status,
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
        limit=pool_size,
        offset=0,
    )
    sem_items, _ = execute_semantic_search(
        db,
        query,
        embedding_provider=embedding_provider,
        status=status,
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
        limit=pool_size,
        offset=0,
    )
    return reciprocal_rank_fusion(
        kw_items,
        sem_items,
        k=k,
        limit=limit,
        offset=offset,
    )


def search_documents(
    db: Session,
    *,
    query: str,
    mode: SearchMode = SearchMode.HYBRID,
    embedding_provider: EmbeddingProvider | None = None,
    status: DocumentStatus | None = None,
    supplier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 20,
    offset: int = 0,
) -> SearchResponse:
    """Unified search entry point supporting keyword, semantic, and hybrid RRF modes."""
    provider = embedding_provider or get_embedding_provider()

    if mode == SearchMode.KEYWORD:
        items, total = execute_keyword_search(
            db,
            query,
            status=status,
            supplier=supplier,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
    elif mode == SearchMode.SEMANTIC:
        items, total = execute_semantic_search(
            db,
            query,
            embedding_provider=provider,
            status=status,
            supplier=supplier,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
    else:
        items, total = execute_hybrid_search(
            db,
            query,
            embedding_provider=provider,
            status=status,
            supplier=supplier,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )

    return SearchResponse(
        query=query,
        mode=mode,
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )
