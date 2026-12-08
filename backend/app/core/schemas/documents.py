"""Pydantic v2 schemas for document upload, listing, pages, review, and actions."""

from datetime import date, datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .common import (
    DecimalStr,
    DocumentStatus,
    ExtractionMethod,
    PageStatus,
    PaginatedResponse,
)
from .extractions import ValidationIssueSchema


class DocumentSortField(str, Enum):
    """Supported sort orders for GET /api/v1/documents."""

    CREATED_AT_DESC = "created_at:desc"
    CREATED_AT_ASC = "created_at:asc"
    TOTAL_DESC = "total:desc"
    TOTAL_ASC = "total:asc"
    INVOICE_DATE_DESC = "invoice_date:desc"
    INVOICE_DATE_ASC = "invoice_date:asc"
    FILENAME_ASC = "filename:asc"
    FILENAME_DESC = "filename:desc"


class DocumentUploadItem(BaseModel):
    """Accepted document metadata returned on upload."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    mime_type: str
    file_size_bytes: int = Field(..., gt=0)
    sha256: str = Field(..., min_length=64, max_length=64)
    status: DocumentStatus
    created_at: datetime


class RejectedFileItem(BaseModel):
    """Rejected file metadata returned in multi-file upload responses."""

    model_config = ConfigDict(extra="forbid")

    filename: str
    code: str
    message: str


class DocumentUploadResponse(BaseModel):
    """Response payload for POST /api/v1/documents (202 Accepted)."""

    documents: list[DocumentUploadItem]
    rejected: list[RejectedFileItem] = Field(default_factory=list)


class DocumentSummary(BaseModel):
    """Document row returned in paginated document lists."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    mime_type: str
    file_size_bytes: int
    sha256: str
    status: DocumentStatus
    pages_total: int = Field(default=0, ge=0)
    pages_done: int = Field(default=0, ge=0)
    supplier_name: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    total: DecimalStr | None = None
    currency: str | None = None
    error_issue_count: int = Field(default=0, ge=0)
    warning_issue_count: int = Field(default=0, ge=0)
    error_code: str | None = None
    created_at: datetime
    updated_at: datetime


class PaginatedDocumentsResponse(PaginatedResponse[DocumentSummary]):
    """Response payload for GET /api/v1/documents."""


class DocumentDetailResponse(BaseModel):
    """Detailed document view returned by GET /api/v1/documents/{id}."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    mime_type: str
    file_size_bytes: int
    sha256: str
    status: DocumentStatus
    pages_total: int = Field(default=0, ge=0)
    pages_done: int = Field(default=0, ge=0)
    error_code: str | None = None
    error_message: str | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    extraction_count: int = Field(default=0, ge=0)
    error_issue_count: int = Field(default=0, ge=0)
    warning_issue_count: int = Field(default=0, ge=0)
    correction_count: int = Field(default=0, ge=0)
    created_at: datetime
    updated_at: datetime


class DocumentStatusResponse(BaseModel):
    """Lightweight polling response for GET /api/v1/documents/{id}/status."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: DocumentStatus
    pages_total: int = Field(default=0, ge=0)
    pages_done: int = Field(default=0, ge=0)
    progress_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    error_code: str | None = None
    error_message: str | None = None
    updated_at: datetime


class DocumentPageResponse(BaseModel):
    """Page or spreadsheet unit returned by GET /api/v1/documents/{id}/pages/{n}."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    page_number: int = Field(..., ge=1)
    status: PageStatus
    method: ExtractionMethod | None = None
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    low_quality: bool = False
    text_content: str | None = None
    image_url: str | None = None
    sheet_name: str | None = None
    metadata: dict[str, Any] | None = None
    error_code: str | None = None
    duration_ms: int | None = Field(default=None, ge=0)


class ApproveDocumentRequest(BaseModel):
    """Optional request body for POST /api/v1/documents/{id}/approve."""

    model_config = ConfigDict(extra="forbid")

    approved_by: str = Field(default="reviewer", min_length=1, max_length=255)
    force: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class ApproveDocumentResponse(BaseModel):
    """Response payload for POST /api/v1/documents/{id}/approve."""

    id: UUID
    status: DocumentStatus
    approved_by: str
    approved_at: datetime


class ReprocessResponse(BaseModel):
    """Response payload for POST /api/v1/documents/{id}/reprocess."""

    id: UUID
    status: DocumentStatus
    task_id: str


class BulkReprocessRequest(BaseModel):
    """Optional request body for POST /api/v1/documents/reprocess-failed."""

    model_config = ConfigDict(extra="forbid")

    document_ids: list[UUID] | None = None


class BulkReprocessResponse(BaseModel):
    """Response payload for POST /api/v1/documents/reprocess-failed."""

    enqueued_count: int = Field(..., ge=0)
    document_ids: list[UUID]


class ReviewQueueItem(BaseModel):
    """Item in GET /api/v1/review-queue."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    supplier_name: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    total: DecimalStr | None = None
    currency: str | None = None
    error_issue_count: int = Field(default=0, ge=0)
    warning_issue_count: int = Field(default=0, ge=0)
    top_issues: list[ValidationIssueSchema] = Field(default_factory=list)
    created_at: datetime


class ReviewQueueResponse(PaginatedResponse[ReviewQueueItem]):
    """Response payload for GET /api/v1/review-queue."""
