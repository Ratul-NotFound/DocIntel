"""Pydantic v2 schemas for cross-document verification."""

from decimal import Decimal
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .common import DecimalStr, ValidationSeverity


class CrossVerifyStatus(str, Enum):
    """Overall outcome of a cross-document verification check."""

    MATCHED = "matched"
    MISMATCHED = "mismatched"
    INCONCLUSIVE = "inconclusive"


class TargetDocumentKind(str, Enum):
    """Type of target document compared against source."""

    PDF = "pdf"
    IMAGE = "image"
    SPREADSHEET = "spreadsheet"


class CrossVerifyDiscrepancy(BaseModel):
    """Individual field discrepancy discovered during cross-verification."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(default="CROSS_DOC_MISMATCH")
    severity: ValidationSeverity
    field: str
    source_value: str | None = None
    target_value: str | None = None
    difference: DecimalStr | None = None
    message: str


class CrossVerifyPairResult(BaseModel):
    """Comparison outcome for a single invoice against a target invoice or row."""

    model_config = ConfigDict(extra="forbid")

    invoice_number: str | None = None
    source_invoice_index: int = Field(default=0, ge=0)
    target_location: str | None = Field(
        default=None,
        description="Target location such as 'invoice[0]' or 'sheet:Invoices,row:14'.",
    )
    matched: bool
    discrepancies: list[CrossVerifyDiscrepancy] = Field(default_factory=list)


class CrossVerifySummary(BaseModel):
    """Aggregated counts for a cross-verification run."""

    model_config = ConfigDict(extra="forbid")

    total_checked: int = Field(..., ge=0)
    matched_count: int = Field(..., ge=0)
    mismatched_count: int = Field(..., ge=0)
    missing_in_target_count: int = Field(..., ge=0)


class CrossVerifyRequest(BaseModel):
    """Request payload for POST /api/v1/cross-verify."""

    model_config = ConfigDict(extra="forbid")

    source_document_id: UUID
    target_document_id: UUID
    tolerance: DecimalStr = Field(default=Decimal("0.01"), ge=Decimal("0"))
    match_on: list[str] = Field(default_factory=lambda: ["invoice_number"], min_length=1)


class CrossVerifyResponse(BaseModel):
    """Response payload for POST /api/v1/cross-verify."""

    source_document_id: UUID
    target_document_id: UUID
    target_kind: TargetDocumentKind
    status: CrossVerifyStatus
    comparisons: list[CrossVerifyPairResult]
    summary: CrossVerifySummary
