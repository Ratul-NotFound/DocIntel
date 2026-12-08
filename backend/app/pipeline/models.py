"""Normalized pipeline output models consumed by downstream extraction and indexing.

Confidence values across all pipeline models are normalized to the closed interval
``0.0..1.0`` (for Tesseract OCR, raw word confidences ``0..100`` are divided by 100.0)
so they align directly with ``document_pages.ocr_confidence`` and API schemas.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DocumentType = Literal["pdf", "image", "tiff", "xlsx", "xls", "csv"]
PageMethod = Literal["text", "ocr", "table"]
OverallMethod = Literal["text", "ocr", "table", "mixed"]
ParsedPageStatus = Literal["ok", "low_quality", "failed"]


class StepEvent(BaseModel):
    """Timing and metadata for a single ingestion pipeline step."""

    model_config = ConfigDict(extra="forbid")

    stage: str
    page_number: int | None = Field(default=None, ge=1)
    duration_ms: int = Field(default=0, ge=0)
    status: str = "ok"
    details: dict[str, Any] = Field(default_factory=dict)


class ParsedPage(BaseModel):
    """Normalized page or spreadsheet sheet output produced by ingestion."""

    model_config = ConfigDict(extra="forbid")

    page_no: int = Field(..., ge=1, description="1-based page, frame, or sheet index.")
    method: PageMethod
    text: str = ""
    confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Normalized extraction confidence in 0.0..1.0 (OCR mean / 100; 1.0 for digital)."
        ),
    )
    status: ParsedPageStatus = "ok"
    warnings: list[str] = Field(default_factory=list)
    duration_ms: int = Field(default=0, ge=0)
    sheet_name: str | None = None
    error_code: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ParsedTableRow(BaseModel):
    """Single spreadsheet or CSV data row with original 1-based row index."""

    model_config = ConfigDict(extra="forbid")

    row_index: int = Field(..., ge=1, description="1-based original row index in source sheet/CSV.")
    values: dict[str, Any] = Field(default_factory=dict)
    cells: list[Any] = Field(default_factory=list)


class ParsedTable(BaseModel):
    """Normalized tabular structure extracted from XLSX, XLS, or CSV."""

    model_config = ConfigDict(extra="forbid")

    page_no: int = Field(..., ge=1, description="1-based sheet index matching ParsedPage.page_no.")
    sheet_name: str | None = None
    header_row_index: int | None = Field(default=None, ge=1)
    headers: list[str] = Field(default_factory=list)
    rows: list[ParsedTableRow] = Field(default_factory=list)
    row_count: int = Field(default=0, ge=0)
    column_count: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ParsedDocument(BaseModel):
    """Complete normalized document returned by the ingestion pipeline."""

    model_config = ConfigDict(extra="forbid")

    document_type: DocumentType
    mime_type: str
    filename: str | None = None
    page_count: int = Field(default=0, ge=0)
    pages: list[ParsedPage] = Field(default_factory=list)
    tables: list[ParsedTable] = Field(default_factory=list)
    overall_method: OverallMethod
    mean_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    warnings: list[str] = Field(default_factory=list)
    step_events: list[StepEvent] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
