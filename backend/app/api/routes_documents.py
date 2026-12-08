"""Document upload, listing, detail, status polling, pages, and reprocessing API routes."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, Path, Query, Response, UploadFile, status

from app.api.deps import get_document_service, rate_limit_upload, require_api_key
from app.core.schemas.common import DocumentStatus
from app.core.schemas.documents import (
    BulkReprocessRequest,
    BulkReprocessResponse,
    DocumentDetailResponse,
    DocumentPageResponse,
    DocumentSortField,
    DocumentStatusResponse,
    DocumentUploadResponse,
    PaginatedDocumentsResponse,
    ReprocessResponse,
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


@router.get(
    "/{document_id}/pages/{page_number}",
    status_code=status.HTTP_200_OK,
    response_model=DocumentPageResponse,
)
def get_document_page(
    document_id: UUID,
    page_number: int = Path(..., ge=1),
    service: DocumentService = Depends(get_document_service),
) -> DocumentPageResponse:
    """Return extracted text, method, OCR confidence, and image URL for a 1-based page."""
    return service.get_document_page(document_id, page_number)


@router.get(
    "/{document_id}/pages/{page_number}/image",
    status_code=status.HTTP_200_OK,
    responses={200: {"content": {"image/png": {}}}},
)
def get_document_page_image(
    document_id: UUID,
    page_number: int = Path(..., ge=1),
    service: DocumentService = Depends(get_document_service),
) -> Response:
    """Render and return the PNG preview image for a 1-based PDF or image page."""
    png_bytes = service.get_page_image(document_id, page_number)
    return Response(content=png_bytes, media_type="image/png")


@router.post(
    "/reprocess-failed",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=BulkReprocessResponse,
)
def reprocess_failed_documents(
    payload: BulkReprocessRequest = Body(default_factory=BulkReprocessRequest),
    service: DocumentService = Depends(get_document_service),
) -> BulkReprocessResponse:
    """Re-enqueue all failed documents or a selected subset."""
    return service.reprocess_failed(document_ids=payload.document_ids)


@router.post(
    "/{document_id}/reprocess",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ReprocessResponse,
)
def reprocess_document(
    document_id: UUID,
    service: DocumentService = Depends(get_document_service),
) -> ReprocessResponse:
    """Re-enqueue a failed document for processing."""
    return service.reprocess_document(document_id)
