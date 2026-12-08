"""pgvector cosine similarity semantic search over 384-d chunk embeddings."""

from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import Select, and_, desc, func, select
from sqlalchemy.orm import Session

from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchResultItem
from app.db.models import Chunk, Document
from app.search.embeddings import EmbeddingProvider
from app.search.keyword import (
    SearchFilters,
    build_filter_conditions,
    make_snippet,
    primary_extraction_subquery,
)


def build_semantic_search_queries(
    query_embedding: Sequence[float],
    *,
    filters: SearchFilters | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[Select[Any], Select[Any]]:
    """Build parameterized SQLAlchemy count and pgvector cosine-distance queries."""
    effective_filters = filters or SearchFilters()
    primary_ext = primary_extraction_subquery()
    distance_expr = Chunk.embedding.cosine_distance(list(query_embedding))
    similarity_expr = (1.0 - distance_expr).label("semantic_score")

    conditions = build_filter_conditions(effective_filters, primary_ext)
    where_clause = and_(*conditions) if conditions else True

    count_stmt = (
        select(func.count(Chunk.id))
        .select_from(Chunk)
        .join(Document, Document.id == Chunk.document_id)
        .outerjoin(primary_ext, primary_ext.c.document_id == Document.id)
        .where(where_clause)
    )

    search_stmt = (
        select(
            Chunk.document_id,
            Document.filename,
            Document.status,
            Chunk.page_number,
            Chunk.chunk_index,
            Chunk.content,
            similarity_expr,
            primary_ext.c.supplier_name,
            primary_ext.c.invoice_number,
            primary_ext.c.total,
            primary_ext.c.currency,
        )
        .select_from(Chunk)
        .join(Document, Document.id == Chunk.document_id)
        .outerjoin(primary_ext, primary_ext.c.document_id == Document.id)
        .where(where_clause)
        .order_by(distance_expr.asc(), desc(Document.created_at), Chunk.chunk_index.asc())
        .limit(limit)
        .offset(offset)
    )
    return count_stmt, search_stmt


def execute_semantic_search(
    db: Session,
    query: str,
    *,
    embedding_provider: EmbeddingProvider,
    status: DocumentStatus | None = None,
    supplier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[SearchResultItem], int]:
    """Embed query and execute pgvector cosine-similarity search."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return [], 0

    query_embedding = embedding_provider.embed_query(cleaned_query)
    filters = SearchFilters(
        status=status,
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
    )
    count_stmt, search_stmt = build_semantic_search_queries(
        query_embedding,
        filters=filters,
        limit=limit,
        offset=offset,
    )
    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(search_stmt).all()

    items = [
        SearchResultItem(
            document_id=row.document_id,
            filename=row.filename,
            status=DocumentStatus(row.status),
            page_number=row.page_number,
            chunk_index=row.chunk_index,
            snippet=make_snippet(row.content, cleaned_query),
            score=round(float(row.semantic_score or 0.0), 6),
            keyword_score=None,
            semantic_score=round(float(row.semantic_score or 0.0), 6),
            supplier_name=row.supplier_name,
            invoice_number=row.invoice_number,
            total=row.total,
            currency=row.currency,
        )
        for row in rows
    ]
    return items, total
