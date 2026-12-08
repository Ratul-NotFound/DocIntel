"""Manual review queue and approval API routes."""

from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, status

from app.api.deps import get_document_service, get_extraction_service, require_api_key
from app.core.schemas.documents import (
    ApproveDocumentRequest,
    ApproveDocumentResponse,
    ReviewQueueResponse,
)
from app.services.document_service import DocumentService
from app.services.extraction_service import ExtractionService

router = APIRouter(
    prefix="/api/v1",
    tags=["review"],
    dependencies=[Depends(require_api_key)],
)


@router.get(
    "/review-queue",
    status_code=status.HTTP_200_OK,
    response_model=ReviewQueueResponse,
)
def get_review_queue(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    sort: str = Query(default="created_at:asc", pattern="^(created_at:asc|created_at:desc)$"),
    service: DocumentService = Depends(get_document_service),
) -> ReviewQueueResponse:
    """Return paginated documents in needs_review status with top validation issues."""
    return service.get_review_queue(limit=limit, offset=offset, sort=sort)


@router.post(
    "/documents/{document_id}/approve",
    status_code=status.HTTP_200_OK,
    response_model=ApproveDocumentResponse,
)
def approve_document(
    document_id: UUID,
    payload: ApproveDocumentRequest = Body(default_factory=ApproveDocumentRequest),
    service: ExtractionService = Depends(get_extraction_service),
) -> ApproveDocumentResponse:
    """Approve a validated or needs_review document."""
    return service.approve_document(document_id, payload)
