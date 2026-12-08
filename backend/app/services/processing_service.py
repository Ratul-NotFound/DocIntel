"""End-to-end document processing orchestration service (framework-agnostic)."""

import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.schemas.common import DocumentStatus, ExtractionMethod, PageStatus, ValidationSeverity
from app.core.schemas.extractions import ValidationIssueSchema
from app.core.state_machine import DocumentStateMachine
from app.db.repositories.documents import DocumentRepository
from app.db.repositories.extractions import ExtractionRepository, extraction_to_schema
from app.db.repositories.search import SearchRepository
from app.extraction import (
    ExtractionOrchestrator,
    ExtractionPage,
    LLMExtractor,
    SQLExtractionCache,
)
from app.pipeline import (
    CorruptFileError,
    EmptyFileError,
    OCRBackend,
    ParsedPage,
    detect_document_type,
    get_pdf_page_count,
    parse_document,
    process_pdf_page,
    render_page_png,
)
from app.search import EmbeddingProvider, chunk_pages
from app.services.extraction_service import (
    gather_validation_peers,
    normalize_spreadsheet_page_text,
)
from app.services.search_service import resolve_embedding_provider
from app.validation import validate_invoice

logger = logging.getLogger(__name__)

_TERMINAL_OR_DONE_STATUSES = frozenset(
    {
        DocumentStatus.EXTRACTED.value,
        DocumentStatus.VALIDATED.value,
        DocumentStatus.NEEDS_REVIEW.value,
        DocumentStatus.APPROVED.value,
        DocumentStatus.FAILED.value,
    }
)


@dataclass(frozen=True)
class PreparedDocumentPlan:
    """Metadata produced after claiming a document and inspecting its file type/page count."""

    document_id: UUID
    document_type: str
    page_count: int
    storage_path: str
    mime_type: str


def _map_page_method(method: str | None) -> str:
    if method == "table":
        return ExtractionMethod.SPREADSHEET.value
    if method == "ocr":
        return ExtractionMethod.OCR.value
    return ExtractionMethod.TEXT.value


def _map_page_status(status: str) -> PageStatus:
    if status == "low_quality":
        return PageStatus.LOW_QUALITY
    if status == "failed":
        return PageStatus.FAILED
    return PageStatus.COMPLETED


def _save_preview_png(
    upload_dir: Path,
    document_id: UUID,
    page_number: int,
    png_bytes: bytes,
) -> str | None:
    if not png_bytes:
        return None
    pages_dir = upload_dir / "pages" / str(document_id)
    pages_dir.mkdir(parents=True, exist_ok=True)
    target = pages_dir / f"{page_number}.png"
    target.write_bytes(png_bytes)
    return str(target)


def _process_pdf_page_io(
    storage_path: str,
    page_number: int,
    settings: Settings,
    ocr_backend: OCRBackend | None,
) -> tuple[ParsedPage, bytes]:
    """Run CPU/OCR parsing and preview PNG rendering for one PDF page without DB access."""
    parsed_page = process_pdf_page(
        storage_path,
        page_number,
        settings=settings,
        ocr_backend=ocr_backend,
    )
    png_bytes = render_page_png(storage_path, page_number)
    return parsed_page, png_bytes


class ProcessingService:
    """Orchestrates ingestion, extraction, validation, and indexing for a document."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._doc_repo = DocumentRepository(db)
        self._ext_repo = ExtractionRepository(db)
        self._search_repo = SearchRepository(db)

    def prepare_document_for_processing(
        self,
        document_id: UUID,
        *,
        task_id: str | None = None,
        attempt: int = 1,
    ) -> PreparedDocumentPlan | None:
        """Claim a queued document, detect type, and initialize pending pages for PDFs."""
        doc = self._doc_repo.get_by_id(document_id)
        if doc is None or doc.status in _TERMINAL_OR_DONE_STATUSES:
            return None

        if doc.status == DocumentStatus.QUEUED.value:
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.PROCESSING,
                stage="worker_claim",
                details={"task_id": task_id, "attempt": attempt},
            )
            self._db.commit()

        try:
            detected = detect_document_type(doc.storage_path, mime_hint=doc.mime_type)
        except FileNotFoundError as exc:
            raise CorruptFileError(
                f"Uploaded file for document {document_id} is missing from storage.",
                details={"document_id": str(document_id)},
            ) from exc

        if detected.document_type == "pdf":
            page_count = get_pdf_page_count(doc.storage_path)
            self._doc_repo.clear_processing_artifacts(doc.id, clear_pages=True)
            self._doc_repo.init_pending_pages(doc.id, page_count)
            self._db.commit()
            return PreparedDocumentPlan(
                document_id=doc.id,
                document_type="pdf",
                page_count=page_count,
                storage_path=doc.storage_path,
                mime_type=doc.mime_type,
            )

        self._doc_repo.clear_processing_artifacts(doc.id, clear_pages=True)
        self._db.commit()
        return PreparedDocumentPlan(
            document_id=doc.id,
            document_type=detected.document_type,
            page_count=0,
            storage_path=doc.storage_path,
            mime_type=doc.mime_type,
        )

    def _persist_parsed_page(
        self,
        document_id: UUID,
        parsed_page: ParsedPage,
        *,
        png_bytes: bytes | None = None,
    ) -> int:
        image_path: str | None = None
        if png_bytes:
            image_path = _save_preview_png(
                self._settings.upload_path,
                document_id,
                parsed_page.page_no,
                png_bytes,
            )
        ocr_conf = (
            Decimal(str(round(parsed_page.confidence, 4)))
            if parsed_page.confidence is not None
            else None
        )
        mapped_status = _map_page_status(parsed_page.status)
        self._doc_repo.upsert_page(
            document_id=document_id,
            page_number=parsed_page.page_no,
            status=mapped_status,
            method=_map_page_method(parsed_page.method),
            ocr_confidence=ocr_conf,
            low_quality=mapped_status == PageStatus.LOW_QUALITY,
            text_content=parsed_page.text,
            image_path=image_path,
            sheet_name=parsed_page.sheet_name,
            metadata_json=parsed_page.metadata,
            error_code=parsed_page.error_code,
            duration_ms=parsed_page.duration_ms,
        )
        return self._doc_repo.sync_pages_done(document_id)

    def process_single_pdf_page(
        self,
        document_id: UUID,
        page_number: int,
        *,
        ocr_backend: OCRBackend | None = None,
    ) -> dict[str, Any]:
        """Process one 1-based PDF page, persist preview PNG + page row, and sync pages_done."""
        doc = self._doc_repo.get_by_id(document_id)
        if doc is None or doc.status == DocumentStatus.FAILED.value:
            return {"document_id": str(document_id), "page_number": page_number, "skipped": True}

        parsed_page, png_bytes = _process_pdf_page_io(
            doc.storage_path,
            page_number,
            self._settings,
            ocr_backend,
        )
        pages_done = self._persist_parsed_page(doc.id, parsed_page, png_bytes=png_bytes)
        self._db.commit()
        return {
            "document_id": str(document_id),
            "page_number": page_number,
            "status": _map_page_status(parsed_page.status).value,
            "pages_done": pages_done,
        }

    def ingest_inline(
        self,
        plan: PreparedDocumentPlan,
        *,
        ocr_backend: OCRBackend | None = None,
        max_workers: int = 4,
    ) -> int:
        """Ingest all pages/sheets inline with bounded memory and optional bounded parallelism."""
        doc = self._doc_repo.get_by_id(plan.document_id)
        if doc is None:
            return 0

        ingest_start = time.perf_counter()
        if plan.document_type == "pdf":
            if plan.page_count <= 1:
                self.process_single_pdf_page(plan.document_id, 1, ocr_backend=ocr_backend)
            else:
                workers = min(max_workers, plan.page_count)
                batch_size = max(workers * 2, 4)
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for start in range(1, plan.page_count + 1, batch_size):
                        end = min(plan.page_count, start + batch_size - 1)
                        futures: list[Future[tuple[ParsedPage, bytes]]] = [
                            pool.submit(
                                _process_pdf_page_io,
                                plan.storage_path,
                                page_no,
                                self._settings,
                                ocr_backend,
                            )
                            for page_no in range(start, end + 1)
                        ]
                        for future in futures:
                            parsed_page, png_bytes = future.result()
                            self._persist_parsed_page(
                                plan.document_id, parsed_page, png_bytes=png_bytes
                            )
                        self._db.commit()
            pages_total = plan.page_count
        else:
            parsed_doc = parse_document(
                plan.storage_path,
                mime_hint=plan.mime_type,
                settings=self._settings,
                ocr_backend=ocr_backend,
            )
            if not parsed_doc.pages:
                raise EmptyFileError(f"Document '{doc.filename}' produced 0 readable pages.")
            doc.pages_total = len(parsed_doc.pages)
            doc.pages_done = 0
            self._db.flush()

            for parsed_page in parsed_doc.pages:
                png_bytes: bytes | None = None
                if plan.document_type in {"image", "tiff"}:
                    png_bytes = render_page_png(plan.storage_path, parsed_page.page_no)
                self._persist_parsed_page(plan.document_id, parsed_page, png_bytes=png_bytes)
            pages_total = len(parsed_doc.pages)

        ingest_ms = max(0, int((time.perf_counter() - ingest_start) * 1000))
        DocumentStateMachine.record_event(
            self._db,
            doc,
            stage="ingest",
            duration_ms=ingest_ms,
            details={"document_type": plan.document_type, "pages_total": pages_total},
        )
        self._db.commit()
        return pages_total

    def _load_extraction_pages(
        self, document_id: UUID, batch_size: int = 50
    ) -> list[ExtractionPage]:
        """Stream document_pages via keyset pagination into ExtractionPage DTOs."""
        pages: list[ExtractionPage] = []
        last_page = 0
        while True:
            batch = self._doc_repo.get_pages_batch(
                document_id, after_page=last_page, limit=batch_size
            )
            if not batch:
                break
            for row in batch:
                raw_text = row.text_content or ""
                if row.method == ExtractionMethod.SPREADSHEET.value:
                    raw_text = normalize_spreadsheet_page_text(raw_text, row.metadata_json)
                pages.append(
                    ExtractionPage(
                        page_no=row.page_number,
                        text=raw_text,
                        method=row.method or "text",
                        confidence=(
                            float(row.ocr_confidence) if row.ocr_confidence is not None else None
                        ),
                        sheet_name=row.sheet_name,
                    )
                )
                last_page = row.page_number
        return pages

    def finalize_document_processing(
        self,
        document_id: UUID,
        *,
        extractor: LLMExtractor | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        embed_batch_size: int = 32,
    ) -> dict[str, Any]:
        """Run extraction, validation, chunking/embedding, and final status routing."""
        doc = self._doc_repo.get_by_id(document_id)
        if doc is None:
            return {"document_id": str(document_id), "status": "not_found"}

        if doc.status in {
            DocumentStatus.VALIDATED.value,
            DocumentStatus.NEEDS_REVIEW.value,
            DocumentStatus.APPROVED.value,
            DocumentStatus.FAILED.value,
        }:
            return {"document_id": str(document_id), "status": doc.status, "skipped": True}

        ext_pages = self._load_extraction_pages(doc.id)
        if not ext_pages:
            raise EmptyFileError(f"Document {document_id} has no ingested pages to extract.")

        # 1. Extraction
        extract_start = time.perf_counter()
        cache = SQLExtractionCache(self._db)
        orchestrator = ExtractionOrchestrator(
            self._settings,
            extractor=extractor,
            cache=cache,
        )
        extraction_result = orchestrator.extract_document(ext_pages)
        for inv in extraction_result.invoices:
            inv.document_id = doc.id

        persisted_exts = self._ext_repo.upsert_document_extractions(
            doc.id, extraction_result.invoices
        )
        extract_ms = max(0, int((time.perf_counter() - extract_start) * 1000))

        if DocumentStatus(doc.status) == DocumentStatus.PROCESSING:
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.EXTRACTED,
                stage="extract",
                duration_ms=extract_ms,
                details={
                    "provider": extraction_result.provider,
                    "model": extraction_result.model,
                    "cache_hit": extraction_result.cache_hit,
                    "invoice_count": len(persisted_exts),
                },
            )
        self._db.commit()

        # 2. Validation (10 rules + duplicate + cross-doc)
        val_start = time.perf_counter()
        existing_invoices, cross_peers = gather_validation_peers(
            self._db, exclude_document_id=doc.id
        )
        all_issues: list[ValidationIssueSchema] = []
        any_needs_review = False
        error_count = 0
        warning_count = 0

        if not persisted_exts:
            from uuid import uuid4

            all_issues.append(
                ValidationIssueSchema(
                    id=uuid4(),
                    extraction_id=None,
                    code="MISSING_FIELD",
                    severity=ValidationSeverity.ERROR,
                    field=None,
                    message="No invoice records could be extracted from the document.",
                    details={"invoice_count": 0},
                    resolved=False,
                    created_at=datetime.now(UTC),
                )
            )
            any_needs_review = True
            error_count = 1
        else:
            for ext_row in persisted_exts:
                schema_inv = extraction_to_schema(ext_row)
                val_res = validate_invoice(
                    schema_inv,
                    existing_invoices=existing_invoices,
                    cross_doc_peers=cross_peers,
                    confidence_threshold=self._settings.confidence_threshold,
                )
                all_issues.extend(val_res.issues)
                any_needs_review = any_needs_review or val_res.needs_review
                error_count += val_res.error_count
                warning_count += val_res.warning_count

        self._ext_repo.replace_validation_issues(doc.id, all_issues)
        val_ms = max(0, int((time.perf_counter() - val_start) * 1000))
        DocumentStateMachine.record_event(
            self._db,
            doc,
            stage="validate",
            duration_ms=val_ms,
            details={
                "error_count": error_count,
                "warning_count": warning_count,
                "issue_count": len(all_issues),
            },
        )

        # 3. Chunking & Embedding
        idx_start = time.perf_counter()
        text_chunks = chunk_pages(ext_pages)
        provider = resolve_embedding_provider(self._settings, override=embedding_provider)
        all_embeddings: list[list[float]] = []
        for idx in range(0, len(text_chunks), embed_batch_size):
            batch_texts = [chunk.content for chunk in text_chunks[idx : idx + embed_batch_size]]
            all_embeddings.extend(provider.embed_texts(batch_texts))

        chunk_count = self._search_repo.replace_document_chunks(doc.id, text_chunks, all_embeddings)
        idx_ms = max(0, int((time.perf_counter() - idx_start) * 1000))

        if DocumentStatus(doc.status) == DocumentStatus.EXTRACTED:
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.VALIDATED,
                stage="index",
                duration_ms=idx_ms,
                details={"chunk_count": chunk_count, "embedding_model": provider.model_name},
            )

        # 4. Final Review Routing
        if any_needs_review:
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.NEEDS_REVIEW,
                stage="review_flag",
                duration_ms=0,
                details={"error_count": error_count, "warning_count": warning_count},
            )
        else:
            doc.approved_by = "auto"
            doc.approved_at = datetime.now(UTC)
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.APPROVED,
                stage="auto_approve",
                duration_ms=0,
                details={"warning_count": warning_count},
            )

        self._db.commit()
        return {
            "document_id": str(doc.id),
            "status": doc.status,
            "invoice_count": len(persisted_exts),
            "chunk_count": chunk_count,
            "error_count": error_count,
            "warning_count": warning_count,
        }

    def process_document(
        self,
        document_id: UUID,
        *,
        task_id: str | None = None,
        attempt: int = 1,
        ocr_backend: OCRBackend | None = None,
        extractor: LLMExtractor | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> dict[str, Any]:
        """Execute the complete document processing pipeline end-to-end."""
        plan = self.prepare_document_for_processing(document_id, task_id=task_id, attempt=attempt)
        if plan is None:
            doc = self._doc_repo.get_by_id(document_id)
            if doc is None:
                return {"document_id": str(document_id), "status": "not_found"}
            return {"document_id": str(document_id), "status": doc.status, "skipped": True}

        self.ingest_inline(plan, ocr_backend=ocr_backend)
        return self.finalize_document_processing(
            document_id,
            extractor=extractor,
            embedding_provider=embedding_provider,
        )
