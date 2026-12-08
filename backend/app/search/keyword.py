"""PostgreSQL full-text keyword search using tsvector and ts_rank_cd."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy import Select, and_, desc, func, select
from sqlalchemy.orm import Session

from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchResultItem
from app.db.models import Chunk, Document, Extraction


@dataclass(frozen=True)
class SearchFilters:
    """Optional metadata filters shared across keyword, semantic, and hybrid search."""

    status: DocumentStatus | None = None
    supplier: str | None = None
    date_from: date | None = None
    date_to: date | None = None


def primary_extraction_subquery() -> Any:
    """Return subquery selecting current primary extraction metadata per document."""
    return (
        select(
            Extraction.document_id.label("document_id"),
            Extraction.supplier_name.label("supplier_name"),
            Extraction.invoice_number.label("invoice_number"),
            Extraction.total.label("total"),
            Extraction.currency.label("currency"),
        )
        .where(Extraction.is_current.is_(True), Extraction.invoice_index == 0)
        .subquery("primary_ext")
    )


def build_filter_conditions(filters: SearchFilters, primary_ext: Any) -> list[Any]:
    """Build SQLAlchemy WHERE clauses matching DocumentRepository conventions."""
    conditions: list[Any] = []
    if filters.status is not None:
        conditions.append(Document.status == filters.status.value)
    if filters.supplier:
        conditions.append(primary_ext.c.supplier_name.ilike(f"%{filters.supplier.strip()}%"))
    if filters.date_from is not None:
        conditions.append(
            Document.created_at >= datetime.combine(filters.date_from, time.min, tzinfo=UTC)
        )
    if filters.date_to is not None:
        conditions.append(
            Document.created_at <= datetime.combine(filters.date_to, time.max, tzinfo=UTC)
        )
    return conditions


def make_snippet(content: str, query: str, *, max_len: int = 240) -> str:
    """Build a compact excerpt around the first matching query term."""
    clean = re.sub(r"\s+", " ", content).strip()
    if len(clean) <= max_len:
        return clean

    terms = [t for t in re.findall(r"[A-Za-z0-9]+", query.lower()) if len(t) >= 2]
    lower_clean = clean.lower()
    hit_pos = -1
    for term in terms:
        pos = lower_clean.find(term)
        if pos != -1:
            hit_pos = pos
            break

    if hit_pos == -1:
        return clean[: max_len - 3].rstrip() + "..."

    start = max(0, hit_pos - (max_len // 3))
    end = min(len(clean), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    excerpt = clean[start:end].strip()
    if start > 0:
        excerpt = "..." + excerpt
    if end < len(clean):
        excerpt = excerpt.rstrip() + "..."
    return excerpt


def build_keyword_search_queries(
    query: str,
    *,
    filters: SearchFilters | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[Select[Any], Select[Any]]:
    """Build parameterized SQLAlchemy count and ranked search queries for PostgreSQL FTS."""
    effective_filters = filters or SearchFilters()
    primary_ext = primary_extraction_subquery()
    tsquery = func.websearch_to_tsquery("english", query)
    rank_expr = func.ts_rank_cd(Chunk.tsv, tsquery).label("keyword_score")

    conditions = [Chunk.tsv.op("@@")(tsquery)]
    conditions.extend(build_filter_conditions(effective_filters, primary_ext))
    where_clause = and_(*conditions)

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
            rank_expr,
            primary_ext.c.supplier_name,
            primary_ext.c.invoice_number,
            primary_ext.c.total,
            primary_ext.c.currency,
        )
        .select_from(Chunk)
        .join(Document, Document.id == Chunk.document_id)
        .outerjoin(primary_ext, primary_ext.c.document_id == Document.id)
        .where(where_clause)
        .order_by(desc(rank_expr), desc(Document.created_at), Chunk.chunk_index.asc())
        .limit(limit)
        .offset(offset)
    )
    return count_stmt, search_stmt


def execute_keyword_search(
    db: Session,
    query: str,
    *,
    status: DocumentStatus | None = None,
    supplier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[SearchResultItem], int]:
    """Execute PostgreSQL full-text search and return ranked SearchResultItem list + total."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return [], 0

    filters = SearchFilters(
        status=status,
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
    )
    count_stmt, search_stmt = build_keyword_search_queries(
        cleaned_query,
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
            score=round(float(row.keyword_score or 0.0), 6),
            keyword_score=round(float(row.keyword_score or 0.0), 6),
            semantic_score=None,
            supplier_name=row.supplier_name,
            invoice_number=row.invoice_number,
            total=row.total,
            currency=row.currency,
        )
        for row in rows
    ]
    return items, total
