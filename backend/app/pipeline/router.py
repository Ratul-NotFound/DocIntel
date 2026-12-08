"""Unified document ingestion router returning a normalized ParsedDocument."""

import time
from pathlib import Path

from app.core.config import Settings, get_settings
from app.pipeline.csv_parser import process_csv
from app.pipeline.image_ocr import OCRBackend, process_image_file
from app.pipeline.models import (
    OverallMethod,
    ParsedDocument,
    ParsedPage,
    ParsedTable,
    StepEvent,
)
from app.pipeline.pdf import process_pdf
from app.pipeline.spreadsheet import process_xls, process_xlsx
from app.pipeline.type_detect import detect_document_type


def _resolve_overall_method(pages: list[ParsedPage]) -> OverallMethod:
    """Compute overall_method across all parsed pages."""
    methods = {page.method for page in pages}
    if len(methods) == 1:
        only_method = next(iter(methods))
        return only_method
    if not methods:
        return "text"
    return "mixed"


def _compute_mean_confidence(pages: list[ParsedPage]) -> float | None:
    """Compute mean normalized confidence (0.0..1.0) across pages with confidence."""
    values = [page.confidence for page in pages if page.confidence is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def _dedupe_warnings(warnings_iter: list[str]) -> list[str]:
    """Deduplicate warning messages while preserving order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for item in warnings_iter:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def parse_document(
    file_path: str | Path,
    mime_hint: str | None = None,
    *,
    settings: Settings | None = None,
    ocr_backend: OCRBackend | None = None,
    max_workers: int = 1,
) -> ParsedDocument:
    """Detect file type, route to the appropriate parser, and return ParsedDocument."""
    path = Path(file_path)
    cfg = settings or get_settings()
    overall_start = time.perf_counter()

    detect_start = time.perf_counter()
    detected = detect_document_type(path, mime_hint=mime_hint)
    detect_ms = max(0, int((time.perf_counter() - detect_start) * 1000))

    step_events: list[StepEvent] = [
        StepEvent(
            stage="type_detect",
            duration_ms=detect_ms,
            status="ok",
            details={
                "document_type": detected.document_type,
                "mime_type": detected.mime_type,
            },
        )
    ]

    pages: list[ParsedPage] = []
    tables: list[ParsedTable] = []
    doc_warnings: list[str] = []

    if detected.document_type == "pdf":
        pages, parser_events = process_pdf(
            path,
            settings=cfg,
            ocr_backend=ocr_backend,
            max_workers=max_workers,
        )
    elif detected.document_type in {"image", "tiff"}:
        pages, parser_events = process_image_file(
            path,
            settings=cfg,
            ocr_backend=ocr_backend,
        )
    elif detected.document_type == "xlsx":
        pages, tables, doc_warnings, parser_events = process_xlsx(path)
    elif detected.document_type == "xls":
        pages, tables, doc_warnings, parser_events = process_xls(path)
    elif detected.document_type == "csv":
        pages, tables, doc_warnings, parser_events = process_csv(path)
    else:  # pragma: no cover - defensive exhaustiveness
        raise AssertionError(f"Unhandled document_type: {detected.document_type}")

    step_events.extend(parser_events)

    all_warnings = list(doc_warnings)
    for page in pages:
        all_warnings.extend(page.warnings)

    total_ms = max(0, int((time.perf_counter() - overall_start) * 1000))
    overall_method = _resolve_overall_method(pages)
    mean_confidence = _compute_mean_confidence(pages)

    step_events.append(
        StepEvent(
            stage="pipeline_complete",
            duration_ms=total_ms,
            status="ok",
            details={
                "document_type": detected.document_type,
                "page_count": len(pages),
                "table_count": len(tables),
                "overall_method": overall_method,
                "mean_confidence": mean_confidence,
            },
        )
    )

    return ParsedDocument(
        document_type=detected.document_type,
        mime_type=detected.mime_type,
        filename=path.name,
        page_count=len(pages),
        pages=pages,
        tables=tables,
        overall_method=overall_method,
        mean_confidence=mean_confidence,
        warnings=_dedupe_warnings(all_warnings),
        step_events=step_events,
        metadata={
            "total_duration_ms": total_ms,
        },
    )
