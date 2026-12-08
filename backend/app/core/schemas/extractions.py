"""Pydantic v2 schemas for document extraction, validation, and corrections."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import (
    DecimalStr,
    DocumentStatus,
    FieldStatus,
    ProcessingEventSchema,
    ValidationSeverity,
)

T = TypeVar("T")


class FieldSource(BaseModel):
    """Source location and verbatim snippet backing an extracted field."""

    model_config = ConfigDict(extra="forbid")

    page: int = Field(..., ge=1, description="1-based page or sheet index.")
    snippet: str = Field(..., min_length=1, description="Verbatim excerpt from page text.")
    sheet_name: str | None = Field(
        default=None,
        description="Spreadsheet sheet name when extracted from XLSX/XLS/CSV.",
    )
    row_index: int | None = Field(
        default=None,
        ge=1,
        description="1-based spreadsheet row index when applicable.",
    )


class ExtractedField(BaseModel, Generic[T]):
    """Wrapper around every extracted field with confidence, source, and status."""

    model_config = ConfigDict(extra="forbid")

    value: T | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source: FieldSource | None = None
    status: FieldStatus = FieldStatus.MISSING

    @model_validator(mode="after")
    def _validate_status_vs_value(self) -> "ExtractedField[T]":
        if self.status == FieldStatus.FOUND and self.value is None:
            raise ValueError("status cannot be 'found' when value is None")
        return self


class LineItemSchema(BaseModel):
    """Extracted invoice line item with per-field provenance."""

    model_config = ConfigDict(extra="forbid")

    line_index: int = Field(..., ge=0)
    description: ExtractedField[str] = Field(default_factory=ExtractedField)
    quantity: ExtractedField[DecimalStr] = Field(default_factory=ExtractedField)
    unit_price: ExtractedField[DecimalStr] = Field(default_factory=ExtractedField)
    line_total: ExtractedField[DecimalStr] = Field(default_factory=ExtractedField)


class InvoiceExtractionSchema(BaseModel):
    """Structured invoice extraction matching docs/API.md."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID | None = None
    document_id: UUID | None = None
    invoice_index: int = Field(default=0, ge=0)
    provider: str = Field(default="rules_fallback")
    model_name: str | None = None
    overall_confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    invoice_number: ExtractedField[str] = Field(default_factory=ExtractedField)
    invoice_date: ExtractedField[date] = Field(default_factory=ExtractedField)
    supplier_name: ExtractedField[str] = Field(default_factory=ExtractedField)
    customer_name: ExtractedField[str] = Field(default_factory=ExtractedField)
    subtotal: ExtractedField[DecimalStr] = Field(default_factory=ExtractedField)
    tax: ExtractedField[DecimalStr] = Field(default_factory=ExtractedField)
    total: ExtractedField[DecimalStr] = Field(default_factory=ExtractedField)
    currency: ExtractedField[str] = Field(default_factory=ExtractedField)
    line_items: list[LineItemSchema] = Field(default_factory=list)

    created_at: datetime | None = None
    updated_at: datetime | None = None


class ValidationIssueSchema(BaseModel):
    """Validation rule finding associated with a document or extraction."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    extraction_id: UUID | None = None
    code: str
    severity: ValidationSeverity
    field: str | None = None
    message: str
    details: dict[str, Any] | None = None
    resolved: bool = False
    created_at: datetime


class CorrectionSchema(BaseModel):
    """Audit record for a manual reviewer correction."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    extraction_id: UUID
    field_path: str
    old_value: Any = None
    new_value: Any = None
    corrected_by: str
    reason: str | None = None
    created_at: datetime


class FieldCorrectionItem(BaseModel):
    """Single field edit inside PATCH /api/v1/documents/{id}/extraction."""

    model_config = ConfigDict(extra="forbid")

    field_path: str = Field(
        ...,
        min_length=1,
        description="Dot/index path such as 'total' or 'line_items[0].unit_price'.",
    )
    value: str | int | Decimal | None = Field(
        ...,
        description="New field value; monetary amounts should be passed as decimal strings.",
    )


class CorrectionRequest(BaseModel):
    """Request payload for PATCH /api/v1/documents/{id}/extraction."""

    model_config = ConfigDict(extra="forbid")

    extraction_id: UUID | None = Field(
        default=None,
        description="Target extraction UUID; defaults to invoice_index when omitted.",
    )
    invoice_index: int = Field(default=0, ge=0)
    corrected_by: str = Field(..., min_length=1, max_length=255)
    reason: str | None = Field(default=None, max_length=1000)
    corrections: list[FieldCorrectionItem] = Field(..., min_length=1)


class CorrectionResponse(BaseModel):
    """Response payload for PATCH /api/v1/documents/{id}/extraction."""

    document_id: UUID
    status: DocumentStatus
    extraction: InvoiceExtractionSchema
    validation_issues: list[ValidationIssueSchema]
    applied_corrections: list[CorrectionSchema]


class DocumentExtractionResponse(BaseModel):
    """Response payload for GET /api/v1/documents/{id}/extraction."""

    document_id: UUID
    status: DocumentStatus
    extractions: list[InvoiceExtractionSchema]
    validation_issues: list[ValidationIssueSchema]
    events: list[ProcessingEventSchema]
    corrections: list[CorrectionSchema]
