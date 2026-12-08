"""Google Gemini structured invoice extractor with chunking, JSON mode, and 1-shot repair."""

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from app.core.schemas.common import FieldStatus
from app.core.schemas.extractions import (
    ExtractedField,
    InvoiceExtractionSchema,
    LineItemSchema,
)
from app.extraction.base import (
    ExtractionPage,
    ExtractionResult,
    LLMExtractor,
    LLMInvalidOutputError,
)

logger = logging.getLogger(__name__)

_DEFAULT_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "invoice_v1.txt"


class _LLMSourcePayload(BaseModel):
    page: int = Field(..., ge=1)
    snippet: str = Field(..., min_length=1)


class _LLMFieldPayload(BaseModel):
    value: str | int | float | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    source: _LLMSourcePayload | None = None
    status: FieldStatus = Field(default=FieldStatus.MISSING)


class _LLMLineItemPayload(BaseModel):
    line_index: int = Field(..., ge=0)
    description: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    quantity: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    unit_price: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    line_total: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)


class _LLMInvoicePayload(BaseModel):
    invoice_number: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    invoice_date: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    supplier_name: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    customer_name: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    subtotal: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    tax: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    total: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    currency: _LLMFieldPayload = Field(default_factory=_LLMFieldPayload)
    line_items: list[_LLMLineItemPayload] = Field(default_factory=list)


class _LLMInvoicesEnvelope(BaseModel):
    invoices: list[_LLMInvoicePayload] = Field(default_factory=list)


def load_prompt(prompt_version: str = "invoice_v1") -> str:
    """Load prompt template text by version name."""
    prompt_file = Path(__file__).resolve().parent / "prompts" / f"{prompt_version}.txt"
    if prompt_file.exists():
        return prompt_file.read_text(encoding="utf-8")
    return _DEFAULT_PROMPT_PATH.read_text(encoding="utf-8")


def chunk_pages_for_llm(
    pages: Sequence[ExtractionPage],
    *,
    max_pages_per_chunk: int = 10,
    max_chars_per_chunk: int = 12000,
) -> list[list[ExtractionPage]]:
    """Split pages into bounded chunks by page count and character budget."""
    if not pages:
        return []
    chunks: list[list[ExtractionPage]] = []
    current_chunk: list[ExtractionPage] = []
    current_chars = 0

    for page in pages:
        page_len = len(page.text)
        exceeds_pages = len(current_chunk) >= max_pages_per_chunk
        exceeds_chars = bool(current_chunk) and (current_chars + page_len > max_chars_per_chunk)
        if exceeds_pages or exceeds_chars:
            chunks.append(current_chunk)
            current_chunk = []
            current_chars = 0
        current_chunk.append(page)
        current_chars += page_len

    if current_chunk:
        chunks.append(current_chunk)
    return chunks


def _format_chunk_text(chunk: Sequence[ExtractionPage]) -> str:
    parts: list[str] = []
    for page in chunk:
        header = f"[PAGE {page.page_no} | method={page.method}"
        if page.sheet_name:
            header += f" | sheet={page.sheet_name}"
        header += "]"
        parts.append(f"{header}\n{page.text}")
    return "\n\n".join(parts)


def _to_extracted_field_dict(payload: _LLMFieldPayload) -> dict[str, Any]:
    value = payload.value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    elif isinstance(value, str):
        value = value.strip() or None
    status = payload.status
    if value is None and status == FieldStatus.FOUND:
        status = FieldStatus.MISSING
    source = (
        {"page": payload.source.page, "snippet": payload.source.snippet}
        if payload.source is not None
        else None
    )
    return {
        "value": value,
        "confidence": payload.confidence,
        "source": source,
        "status": status.value,
    }


def _convert_payload_to_schema(
    payload: _LLMInvoicePayload,
    *,
    invoice_index: int,
    provider: str,
    model_name: str,
) -> InvoiceExtractionSchema:
    line_items = [
        LineItemSchema.model_validate(
            {
                "line_index": idx,
                "description": _to_extracted_field_dict(item.description),
                "quantity": _to_extracted_field_dict(item.quantity),
                "unit_price": _to_extracted_field_dict(item.unit_price),
                "line_total": _to_extracted_field_dict(item.line_total),
            }
        )
        for idx, item in enumerate(payload.line_items)
    ]

    raw_invoice = {
        "invoice_index": invoice_index,
        "provider": provider,
        "model_name": model_name,
        "invoice_number": _to_extracted_field_dict(payload.invoice_number),
        "invoice_date": _to_extracted_field_dict(payload.invoice_date),
        "supplier_name": _to_extracted_field_dict(payload.supplier_name),
        "customer_name": _to_extracted_field_dict(payload.customer_name),
        "subtotal": _to_extracted_field_dict(payload.subtotal),
        "tax": _to_extracted_field_dict(payload.tax),
        "total": _to_extracted_field_dict(payload.total),
        "currency": _to_extracted_field_dict(payload.currency),
        "line_items": [item.model_dump(mode="python") for item in line_items],
    }
    schema = InvoiceExtractionSchema.model_validate(raw_invoice)
    confidences = [
        getattr(schema, name).confidence
        for name in (
            "invoice_number",
            "invoice_date",
            "supplier_name",
            "customer_name",
            "subtotal",
            "tax",
            "total",
            "currency",
        )
        if getattr(schema, name).value is not None
    ]
    schema.overall_confidence = (
        round(sum(confidences) / len(confidences), 4) if confidences else 0.0
    )
    return schema


def _merge_chunk_invoices(
    invoices: Sequence[InvoiceExtractionSchema],
) -> list[InvoiceExtractionSchema]:
    """Merge multi-chunk continuations that share the same normalized invoice_number."""
    merged: list[InvoiceExtractionSchema] = []
    by_inv_num: dict[str, int] = {}

    for inv in invoices:
        inv_num = (inv.invoice_number.value or "").strip().lower()
        if inv_num and inv_num in by_inv_num:
            target = merged[by_inv_num[inv_num]]
            for field_name in (
                "invoice_date",
                "supplier_name",
                "customer_name",
                "subtotal",
                "tax",
                "total",
                "currency",
            ):
                cur_field: ExtractedField = getattr(target, field_name)
                new_field: ExtractedField = getattr(inv, field_name)
                if cur_field.value is None and new_field.value is not None:
                    setattr(target, field_name, new_field.model_copy(deep=True))
            existing_sigs = {
                (
                    (li.description.value or "").strip().lower(),
                    str(li.line_total.value) if li.line_total.value is not None else "",
                )
                for li in target.line_items
            }
            for li in inv.line_items:
                sig = (
                    (li.description.value or "").strip().lower(),
                    str(li.line_total.value) if li.line_total.value is not None else "",
                )
                if sig not in existing_sigs:
                    copied = li.model_copy(deep=True)
                    copied.line_index = len(target.line_items)
                    target.line_items.append(copied)
                    existing_sigs.add(sig)
        else:
            copied_inv = inv.model_copy(deep=True)
            copied_inv.invoice_index = len(merged)
            if inv_num:
                by_inv_num[inv_num] = len(merged)
            merged.append(copied_inv)

    for idx, inv in enumerate(merged):
        inv.invoice_index = idx
        for li_idx, li in enumerate(inv.line_items):
            li.line_index = li_idx
    return merged


class GeminiExtractor(LLMExtractor):
    """Gemini-backed structured invoice extractor using google-genai JSON mode."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-2.5-flash",
        max_pages_per_chunk: int = 10,
        max_chars_per_chunk: int = 12000,
        client: Any | None = None,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("GEMINI_API_KEY is required when no custom client is injected.")
        self.model_name = model_name
        self._max_pages_per_chunk = max_pages_per_chunk
        self._max_chars_per_chunk = max_chars_per_chunk
        self._client = client if client is not None else genai.Client(api_key=api_key)

    def _call_model(self, contents: str) -> str:
        response = self._client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=_LLMInvoicesEnvelope,
                temperature=0.0,
            ),
        )
        text = getattr(response, "text", None)
        if text is None:
            raise ValueError("Empty response text from Gemini API.")
        return str(text)

    def _parse_and_validate(self, raw_text: str) -> list[InvoiceExtractionSchema]:
        parsed = json.loads(raw_text)
        if isinstance(parsed, list):
            parsed = {"invoices": parsed}
        elif (
            isinstance(parsed, dict)
            and "invoices" not in parsed
            and ("invoice_number" in parsed or "total" in parsed)
        ):
            parsed = {"invoices": [parsed]}
        envelope = _LLMInvoicesEnvelope.model_validate(parsed)
        return [
            _convert_payload_to_schema(
                inv_payload,
                invoice_index=idx,
                provider=self.provider_name,
                model_name=self.model_name,
            )
            for idx, inv_payload in enumerate(envelope.invoices)
        ]

    def _extract_chunk(
        self,
        chunk: Sequence[ExtractionPage],
        *,
        prompt_text: str,
        chunk_index: int,
    ) -> tuple[list[InvoiceExtractionSchema], list[dict[str, Any]]]:
        chunk_body = _format_chunk_text(chunk)
        full_prompt = f"{prompt_text}\n\nDOCUMENT TEXT:\n{chunk_body}"
        events: list[dict[str, Any]] = []

        raw_response = self._call_model(full_prompt)
        try:
            invoices = self._parse_and_validate(raw_response)
            return invoices, events
        except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as first_exc:
            events.append(
                {
                    "stage": "extract_retry",
                    "chunk_index": chunk_index,
                    "error": str(first_exc)[:300],
                }
            )
            repair_prompt = (
                f"{full_prompt}\n\n"
                f"PREVIOUS INVALID OUTPUT:\n{raw_response}\n\n"
                f"VALIDATION ERROR:\n{first_exc}\n\n"
                "Fix the JSON structure and field types to satisfy the schema. "
                "Use only text present in the document; do not invent any values."
            )
            retry_response = self._call_model(repair_prompt)
            try:
                invoices = self._parse_and_validate(retry_response)
                return invoices, events
            except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as second_exc:
                raise LLMInvalidOutputError(
                    f"Gemini produced invalid JSON output after retry: {second_exc}",
                    details={
                        "provider": self.provider_name,
                        "model": self.model_name,
                        "chunk_index": chunk_index,
                        "first_error": str(first_exc)[:300],
                        "retry_error": str(second_exc)[:300],
                    },
                ) from second_exc

    def extract(
        self,
        pages: Sequence[ExtractionPage],
        *,
        prompt_text: str | None = None,
        prompt_version: str = "invoice_v1",
    ) -> ExtractionResult:
        """Extract invoices from pages using chunked Gemini calls with 1-shot JSON repair."""
        effective_prompt = prompt_text if prompt_text is not None else load_prompt(prompt_version)
        chunks = chunk_pages_for_llm(
            pages,
            max_pages_per_chunk=self._max_pages_per_chunk,
            max_chars_per_chunk=self._max_chars_per_chunk,
        )
        all_invoices: list[InvoiceExtractionSchema] = []
        events: list[dict[str, Any]] = []

        for idx, chunk in enumerate(chunks):
            chunk_invoices, chunk_events = self._extract_chunk(
                chunk,
                prompt_text=effective_prompt,
                chunk_index=idx,
            )
            all_invoices.extend(chunk_invoices)
            events.extend(chunk_events)

        merged = _merge_chunk_invoices(all_invoices)
        events.append(
            {
                "stage": "gemini_extract",
                "chunk_count": len(chunks),
                "invoice_count": len(merged),
            }
        )
        return ExtractionResult(
            invoices=merged,
            model=self.model_name,
            prompt_version=prompt_version,
            cache_hit=False,
            events=events,
            provider=self.provider_name,
        )
