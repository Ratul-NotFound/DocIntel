"""Post-extraction anti-hallucination verification for source snippets."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from app.core.schemas.common import FieldStatus
from app.core.schemas.extractions import ExtractedField, InvoiceExtractionSchema
from app.extraction.base import ExtractionPage

TOP_LEVEL_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)

LINE_ITEM_FIELDS: tuple[str, ...] = (
    "description",
    "quantity",
    "unit_price",
    "line_total",
)

_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class SnippetFailure:
    """Record of a field whose cited snippet failed verification against page text."""

    field_path: str
    page: int | None
    snippet: str | None
    score: float
    reason: str


def normalize_for_match(text: str) -> str:
    """Collapse consecutive whitespace and lowercase for resilient snippet comparison."""
    return _WHITESPACE_RE.sub(" ", text).strip().lower()


def score_snippet_in_text(snippet: str, page_text: str) -> float:
    """Return a [0, 100] match score for snippet presence inside page_text."""
    norm_snippet = normalize_for_match(snippet)
    norm_page = normalize_for_match(page_text)
    if not norm_snippet or not norm_page:
        return 0.0
    if norm_snippet in norm_page:
        return 100.0
    return float(fuzz.partial_ratio(norm_snippet, norm_page))


def _verify_field(
    field: ExtractedField,
    *,
    field_path: str,
    page_texts: dict[int, str],
    threshold: float,
) -> SnippetFailure | None:
    """Verify one ExtractedField in-place; downgrade hallucinated values to uncertain/None."""
    if field.value is None:
        return None

    if field.source is None or not field.source.snippet.strip():
        failure = SnippetFailure(
            field_path=field_path,
            page=field.source.page if field.source else None,
            snippet=field.source.snippet if field.source else None,
            score=0.0,
            reason="missing_source_snippet",
        )
        field.value = None
        field.status = FieldStatus.UNCERTAIN
        field.confidence = round(min(field.confidence, 0.35), 4)
        return failure

    page_text = page_texts.get(field.source.page)
    if page_text is None:
        failure = SnippetFailure(
            field_path=field_path,
            page=field.source.page,
            snippet=field.source.snippet,
            score=0.0,
            reason="cited_page_not_found",
        )
        field.value = None
        field.status = FieldStatus.UNCERTAIN
        field.confidence = round(min(field.confidence, 0.35), 4)
        return failure

    score = score_snippet_in_text(field.source.snippet, page_text)
    if score < threshold:
        failure = SnippetFailure(
            field_path=field_path,
            page=field.source.page,
            snippet=field.source.snippet,
            score=round(score, 2),
            reason="snippet_not_in_page_text",
        )
        field.value = None
        field.status = FieldStatus.UNCERTAIN
        field.confidence = round(min(field.confidence, 0.35), 4)
        return failure

    return None


def verify_invoice_snippets(
    invoice: InvoiceExtractionSchema,
    pages: Sequence[ExtractionPage],
    *,
    threshold: float = 80.0,
) -> tuple[InvoiceExtractionSchema, list[SnippetFailure]]:
    """Verify all non-null fields and line items of an extracted invoice against page texts."""
    verified = invoice.model_copy(deep=True)
    page_texts = {p.page_no: p.text for p in pages}
    failures: list[SnippetFailure] = []

    for field_name in TOP_LEVEL_FIELDS:
        field = getattr(verified, field_name)
        failure = _verify_field(
            field,
            field_path=field_name,
            page_texts=page_texts,
            threshold=threshold,
        )
        if failure is not None:
            failures.append(failure)

    for item in verified.line_items:
        for field_name in LINE_ITEM_FIELDS:
            field = getattr(item, field_name)
            failure = _verify_field(
                field,
                field_path=f"line_items[{item.line_index}].{field_name}",
                page_texts=page_texts,
                threshold=threshold,
            )
            if failure is not None:
                failures.append(failure)

    confidences = [
        getattr(verified, name).confidence
        for name in TOP_LEVEL_FIELDS
        if getattr(verified, name).value is not None
    ]
    if confidences:
        verified.overall_confidence = round(sum(confidences) / len(confidences), 4)
    elif failures:
        verified.overall_confidence = 0.0

    return verified, failures
