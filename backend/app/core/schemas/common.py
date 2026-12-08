"""Shared primitives, enums, pagination, and error envelope schemas."""

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, WithJsonSchema

T = TypeVar("T")

DecimalStr = Annotated[
    Decimal,
    PlainSerializer(lambda v: str(v), return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "format": "decimal"}, mode="serialization"),
]


class DocumentStatus(str, Enum):
    """Lifecycle states for an ingested document."""

    UPLOADED = "uploaded"
    QUEUED = "queued"
    PROCESSING = "processing"
    EXTRACTED = "extracted"
    VALIDATED = "validated"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    FAILED = "failed"


ALLOWED_STATUS_TRANSITIONS: dict[DocumentStatus, set[DocumentStatus]] = {
    DocumentStatus.UPLOADED: {DocumentStatus.QUEUED, DocumentStatus.FAILED},
    DocumentStatus.QUEUED: {DocumentStatus.PROCESSING, DocumentStatus.FAILED},
    DocumentStatus.PROCESSING: {DocumentStatus.EXTRACTED, DocumentStatus.FAILED},
    DocumentStatus.EXTRACTED: {DocumentStatus.VALIDATED, DocumentStatus.FAILED},
    DocumentStatus.VALIDATED: {
        DocumentStatus.NEEDS_REVIEW,
        DocumentStatus.APPROVED,
        DocumentStatus.FAILED,
    },
    DocumentStatus.NEEDS_REVIEW: {DocumentStatus.APPROVED, DocumentStatus.FAILED},
    DocumentStatus.APPROVED: set(),
    DocumentStatus.FAILED: {DocumentStatus.QUEUED},
}


class PageStatus(str, Enum):
    """Processing status for a single document page or spreadsheet unit."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    LOW_QUALITY = "low_quality"
    FAILED = "failed"


class ExtractionMethod(str, Enum):
    """Text extraction method applied to a page."""

    TEXT = "text"
    OCR = "ocr"
    SPREADSHEET = "spreadsheet"


class FieldStatus(str, Enum):
    """Anti-hallucination verification status of an extracted field."""

    FOUND = "found"
    MISSING = "missing"
    UNCERTAIN = "uncertain"


class ValidationSeverity(str, Enum):
    """Severity level of a validation issue."""

    ERROR = "error"
    WARNING = "warning"


class ErrorDetail(BaseModel):
    """Structured error body inside the uniform error envelope."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., description="Machine-readable error code.")
    message: str = Field(..., description="Human-readable error description.")
    details: dict[str, Any] | None = Field(
        default=None,
        description="Optional structured diagnostic context (never stack traces).",
    )


class ErrorEnvelope(BaseModel):
    """Uniform error response envelope returned by all 4xx/5xx endpoints."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorDetail


class PaginatedResponse(BaseModel, Generic[T]):
    """Generic paginated list response container."""

    items: list[T]
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1, le=100)
    offset: int = Field(..., ge=0)


class ProcessingEventSchema(BaseModel):
    """Audit log entry for a document pipeline step or state transition."""

    model_config = ConfigDict(from_attributes=True)

    id: Any
    stage: str
    from_status: DocumentStatus | None = None
    to_status: DocumentStatus | None = None
    page_number: int | None = Field(default=None, ge=1)
    duration_ms: int | None = Field(default=None, ge=0)
    details: dict[str, Any] | None = None
    created_at: datetime
