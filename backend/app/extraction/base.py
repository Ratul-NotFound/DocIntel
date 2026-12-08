"""Base abstractions, DTOs, and exceptions for document structured extraction."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.exceptions import AppError
from app.core.schemas.extractions import InvoiceExtractionSchema


class LLMInvalidOutputError(AppError):
    """Raised when an LLM fails to produce valid JSON matching the schema after retry."""

    status_code = 502
    code = "LLM_INVALID_OUTPUT"


@dataclass(frozen=True)
class ExtractionPage:
    """Lightweight page/sheet text DTO decoupled from files and database models."""

    page_no: int
    text: str
    method: str = "text"
    confidence: float | None = None
    sheet_name: str | None = None


@dataclass
class ExtractionResult:
    """Result returned by an extraction provider or orchestrator."""

    invoices: list[InvoiceExtractionSchema]
    model: str
    prompt_version: str
    cache_hit: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)
    provider: str = "rules_fallback"


class LLMExtractor(ABC):
    """Abstract interface for structured invoice extraction providers."""

    provider_name: str = "base"
    model_name: str = "unknown"

    @abstractmethod
    def extract(
        self,
        pages: Sequence[ExtractionPage],
        *,
        prompt_text: str | None = None,
        prompt_version: str = "invoice_v1",
    ) -> ExtractionResult:
        """Extract one or more structured invoices from parsed document pages."""
