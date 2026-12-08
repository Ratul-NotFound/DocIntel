"""Keyword, semantic, and hybrid search API routes."""

from datetime import date

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import get_search_service, rate_limit_search, require_api_key
from app.core.schemas.common import DocumentStatus
from app.core.schemas.search import SearchMode, SearchResponse
from app.services.search_service import SearchService

router = APIRouter(
    prefix="/api/v1",
    tags=["search"],
    dependencies=[Depends(require_api_key)],
)


@router.get(
    "/search",
    status_code=status.HTTP_200_OK,
    response_model=SearchResponse,
    dependencies=[Depends(rate_limit_search)],
)
def search_documents_endpoint(
    q: str = Query(..., min_length=1),
    mode: SearchMode = Query(default=SearchMode.HYBRID),
    status_filter: DocumentStatus | None = Query(default=None, alias="status"),
    supplier: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    service: SearchService = Depends(get_search_service),
) -> SearchResponse:
    """Search indexed document chunks using keyword, semantic, or hybrid RRF ranking."""
    return service.search(
        query=q,
        mode=mode,
        status=status_filter,
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )
