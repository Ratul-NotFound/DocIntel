"""Pydantic v2 schemas for keyword, semantic, and hybrid search."""

from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .common import DecimalStr, DocumentStatus, PaginatedResponse


class SearchMode(str, Enum):
    """Supported search modes for GET /api/v1/search."""

    KEYWORD = "keyword"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


class SearchResultItem(BaseModel):
    """Single search hit returned by GET /api/v1/search."""

    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    filename: str
    status: DocumentStatus
    page_number: int | None = Field(default=None, ge=1)
    chunk_index: int = Field(..., ge=0)
    snippet: str
    score: float
    keyword_score: float | None = None
    semantic_score: float | None = None
    supplier_name: str | None = None
    invoice_number: str | None = None
    total: DecimalStr | None = None
    currency: str | None = None


class SearchResponse(PaginatedResponse[SearchResultItem]):
    """Response payload for GET /api/v1/search."""

    query: str
    mode: SearchMode
