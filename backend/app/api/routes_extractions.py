"""Extraction retrieval and manual correction API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.api.deps import get_extraction_service, require_api_key
from app.core.schemas.extractions import (
    CorrectionRequest,
    CorrectionResponse,
    DocumentExtractionResponse,
)
from app.services.extraction_service import ExtractionService

router = APIRouter(
    prefix="/api/v1/documents",
    tags=["extractions"],
    dependencies=[Depends(require_api_key)],
)


@router.get(
    "/{document_id}/extraction",
    status_code=status.HTTP_200_OK,
    response_model=DocumentExtractionResponse,
)
def get_document_extraction(
    document_id: UUID,
    service: ExtractionService = Depends(get_extraction_service),
) -> DocumentExtractionResponse:
    """Return structured extractions, validation issues, events, and corrections."""
    return service.get_document_extraction(document_id)


@router.patch(
    "/{document_id}/extraction",
    status_code=status.HTTP_200_OK,
    response_model=CorrectionResponse,
)
def patch_document_extraction(
    document_id: UUID,
    payload: CorrectionRequest,
    service: ExtractionService = Depends(get_extraction_service),
) -> CorrectionResponse:
    """Apply manual corrections to an extracted invoice and re-run validation."""
    return service.apply_corrections(document_id, payload)
