"""Cross-document verification API routes."""

from fastapi import APIRouter, Depends, status

from app.api.deps import get_extraction_service, require_api_key
from app.core.schemas.cross_verify import CrossVerifyRequest, CrossVerifyResponse
from app.services.extraction_service import ExtractionService

router = APIRouter(
    prefix="/api/v1",
    tags=["cross-verify"],
    dependencies=[Depends(require_api_key)],
)


@router.post(
    "/cross-verify",
    status_code=status.HTTP_200_OK,
    response_model=CrossVerifyResponse,
)
def cross_verify_endpoint(
    payload: CrossVerifyRequest,
    service: ExtractionService = Depends(get_extraction_service),
) -> CrossVerifyResponse:
    """Compare source document invoices against a target PDF, image, or spreadsheet ledger."""
    return service.cross_verify(payload)
