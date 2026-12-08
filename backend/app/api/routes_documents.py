"""Document upload, listing, detail, and status polling API routes."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, UploadFile, status

from app.api.deps import get_document_service, rate_limit_upload, require_api_key
from app.core.schemas.common import DocumentStatus
from app.core.schemas.documents import (
    DocumentDetailResponse,
    DocumentSortField,
    DocumentStatusResponse,
    DocumentUploadResponse,
    PaginatedDocumentsResponse,
)
from app.services.document_service import DocumentService, UploadFileInput

router = APIRouter(
    prefix="/api/v1/documents",
    tags=["documents"],
    dependencies=[Depends(require_api_key)],
)


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentUploadResponse,
    dependencies=[Depends(rate_limit_upload)],
)
def upload_documents(
    files: list[UploadFile] = File(...),
    service: DocumentService = Depends(get_document_service),
) -> DocumentUploadResponse:
    """Accept one or more uploaded documents, validate content, store, and enqueue."""
    inputs = [
        UploadFileInput(
            filename=upload.filename or "unnamed",
            stream=upload.file,
            content_type=upload.content_type,
        )
        for upload in files
    ]
    return service.upload_documents(inputs)


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=PaginatedDocumentsResponse,
)
def list_documents(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status_filter: DocumentStatus | None = Query(default=None, alias="status"),
    mime: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    supplier: str | None = Query(default=None),
    needs_review: bool | None = Query(default=None),
    sort: DocumentSortField = Query(default=DocumentSortField.CREATED_AT_DESC),
    service: DocumentService = Depends(get_document_service),
) -> PaginatedDocumentsResponse:
    """List documents with pagination, filtering, and sorting."""
    return service.list_documents(
        limit=limit,
        offset=offset,
        status=status_filter,
        mime=mime,
        date_from=date_from,
        date_to=date_to,
        supplier=supplier,
        needs_review=needs_review,
        sort=sort,
    )


@router.get(
    "/{document_id}",
    status_code=status.HTTP_200_OK,
    response_model=DocumentDetailResponse,
)
def get_document_detail(
    document_id: UUID,
    service: DocumentService = Depends(get_document_service),
) -> DocumentDetailResponse:
    """Return full document metadata, progress, and issue/correction counts."""
    return service.get_document_detail(document_id)


@router.get(
    "/{document_id}/status",
    status_code=status.HTTP_200_OK,
    response_model=DocumentStatusResponse,
)
def get_document_status(
    document_id: UUID,
    service: DocumentService = Depends(get_document_service),
) -> DocumentStatusResponse:
    """Return lightweight document processing status and percentage progress."""
    return service.get_document_status(document_id)
