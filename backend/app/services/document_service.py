"""Document upload orchestration and query service (framework-agnostic)."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import IO
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import (
    AppError,
    DocumentNotFoundError,
    InvalidStateTransitionError,
    PageNotFoundError,
    ValidationError,
)
from app.core.schemas.common import DocumentStatus, ExtractionMethod, PageStatus
from app.core.schemas.documents import (
    BulkReprocessResponse,
    DocumentDetailResponse,
    DocumentPageResponse,
    DocumentSortField,
    DocumentStatusResponse,
    DocumentSummary,
    DocumentUploadItem,
    DocumentUploadResponse,
    PaginatedDocumentsResponse,
    RejectedFileItem,
    ReprocessResponse,
    ReviewQueueItem,
    ReviewQueueResponse,
)
from app.core.schemas.extractions import ValidationIssueSchema
from app.core.security import save_upload_stream
from app.core.state_machine import DocumentStateMachine
from app.db.repositories.documents import SPREADSHEET_MIME_TYPES, DocumentRepository
from app.pipeline import UnsupportedTypeError as PipelineUnsupportedTypeError
from app.pipeline import render_page_png
from app.services.worker_tasks import process_document_task

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UploadFileInput:
    """Framework-neutral upload descriptor passed from API routes to DocumentService."""

    filename: str
    stream: IO[bytes]
    content_type: str | None = None


def _default_enqueue(document_id: UUID) -> str:
    """Dispatch document processing job to Celery."""
    result = process_document_task.delay(str(document_id))
    return str(result.id)


class DocumentService:
    """Business service for uploading, querying, and monitoring documents."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        *,
        enqueue_fn: Callable[[UUID], str] | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._repo = DocumentRepository(db)
        self._enqueue_fn = enqueue_fn or _default_enqueue

    def upload_documents(self, files: Sequence[UploadFileInput]) -> DocumentUploadResponse:
        """Validate, store, register, and enqueue one or more uploaded documents."""
        if not files:
            raise ValidationError("At least one file must be uploaded under 'files'.")

        accepted_items: list[DocumentUploadItem] = []
        rejected_items: list[RejectedFileItem] = []
        first_error: AppError | None = None

        for item in files:
            safe_display_name = Path(item.filename or "unnamed").name
            try:
                stored = save_upload_stream(
                    item.stream,
                    original_filename=safe_display_name,
                    upload_dir=self._settings.upload_path,
                    max_upload_bytes=self._settings.max_upload_bytes,
                    declared_content_type=item.content_type,
                )
            except AppError as exc:
                if first_error is None:
                    first_error = exc
                rejected_items.append(
                    RejectedFileItem(
                        filename=safe_display_name,
                        code=exc.code,
                        message=exc.message,
                    )
                )
                continue

            doc = self._repo.create_document(
                filename=safe_display_name,
                storage_path=stored.storage_path,
                mime_type=stored.mime_type,
                file_size_bytes=stored.file_size_bytes,
                sha256=stored.sha256,
                status=DocumentStatus.UPLOADED,
            )
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.QUEUED,
                stage="upload_enqueue",
                details={"mime_type": doc.mime_type, "file_size_bytes": doc.file_size_bytes},
            )
            self._db.commit()
            self._db.refresh(doc)

            try:
                self._enqueue_fn(doc.id)
            except Exception as exc:
                logger.error(
                    "Failed to enqueue document task",
                    extra={"document_id": str(doc.id), "error_type": type(exc).__name__},
                )
                DocumentStateMachine.transition(
                    self._db,
                    doc,
                    DocumentStatus.FAILED,
                    stage="upload_enqueue",
                    error_code="ENQUEUE_FAILED",
                    error_message="Failed to enqueue document for background processing.",
                )
                self._db.commit()
                self._db.refresh(doc)

            accepted_items.append(DocumentUploadItem.model_validate(doc))

        if not accepted_items and first_error is not None:
            raise type(first_error)(
                first_error.message,
                code=first_error.code,
                status_code=first_error.status_code,
                details={
                    "rejected": [item.model_dump() for item in rejected_items],
                },
            )

        return DocumentUploadResponse(documents=accepted_items, rejected=rejected_items)

    def list_documents(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        status: DocumentStatus | None = None,
        mime: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        supplier: str | None = None,
        needs_review: bool | None = None,
        sort: DocumentSortField = DocumentSortField.CREATED_AT_DESC,
    ) -> PaginatedDocumentsResponse:
        """Return a paginated, filtered, and sorted list of documents."""
        rows, total = self._repo.list_documents(
            limit=limit,
            offset=offset,
            status=status,
            mime=mime,
            date_from=date_from,
            date_to=date_to,
            supplier=supplier,
            needs_review=needs_review,
            sort=sort,
        )
        items = [
            DocumentSummary(
                id=row.document.id,
                filename=row.document.filename,
                mime_type=row.document.mime_type,
                file_size_bytes=row.document.file_size_bytes,
                sha256=row.document.sha256,
                status=DocumentStatus(row.document.status),
                pages_total=row.document.pages_total,
                pages_done=row.document.pages_done,
                supplier_name=row.supplier_name,
                invoice_number=row.invoice_number,
                invoice_date=row.invoice_date,
                total=row.total,
                currency=row.currency,
                error_issue_count=row.error_issue_count,
                warning_issue_count=row.warning_issue_count,
                error_code=row.document.error_code,
                created_at=row.document.created_at,
                updated_at=row.document.updated_at,
            )
            for row in rows
        ]
        return PaginatedDocumentsResponse(items=items, total=total, limit=limit, offset=offset)

    def get_document_detail(self, document_id: UUID) -> DocumentDetailResponse:
        """Return full metadata and aggregated counts for a single document."""
        doc = self._repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )
        counts = self._repo.get_detail_counts(document_id)
        return DocumentDetailResponse(
            id=doc.id,
            filename=doc.filename,
            mime_type=doc.mime_type,
            file_size_bytes=doc.file_size_bytes,
            sha256=doc.sha256,
            status=DocumentStatus(doc.status),
            pages_total=doc.pages_total,
            pages_done=doc.pages_done,
            error_code=doc.error_code,
            error_message=doc.error_message,
            approved_by=doc.approved_by,
            approved_at=doc.approved_at,
            extraction_count=counts.extraction_count,
            error_issue_count=counts.error_issue_count,
            warning_issue_count=counts.warning_issue_count,
            correction_count=counts.correction_count,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        )

    def get_document_status(self, document_id: UUID) -> DocumentStatusResponse:
        """Return lightweight processing status and percentage progress."""
        doc = self._repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )
        doc_status = DocumentStatus(doc.status)
        if doc.pages_total > 0:
            progress_pct = round(min(100.0, (doc.pages_done / doc.pages_total) * 100.0), 2)
        elif doc_status in {
            DocumentStatus.EXTRACTED,
            DocumentStatus.VALIDATED,
            DocumentStatus.NEEDS_REVIEW,
            DocumentStatus.APPROVED,
        }:
            progress_pct = 100.0
        else:
            progress_pct = 0.0

        return DocumentStatusResponse(
            id=doc.id,
            status=doc_status,
            pages_total=doc.pages_total,
            pages_done=doc.pages_done,
            progress_pct=progress_pct,
            error_code=doc.error_code,
            error_message=doc.error_message,
            updated_at=doc.updated_at,
        )

    def get_document_page(self, document_id: UUID, page_number: int) -> DocumentPageResponse:
        """Return metadata, extracted text, OCR confidence, and image URL for a page."""
        doc = self._repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )
        page = self._repo.get_page(document_id, page_number)
        if page is None:
            raise PageNotFoundError(
                f"Page {page_number} of document {document_id} was not found.",
                details={"document_id": str(document_id), "page_number": page_number},
            )
        has_image = (
            page.method != ExtractionMethod.SPREADSHEET.value
            and doc.mime_type not in SPREADSHEET_MIME_TYPES
        )
        image_url = (
            f"/api/v1/documents/{document_id}/pages/{page.page_number}/image" if has_image else None
        )
        return DocumentPageResponse(
            id=page.id,
            document_id=page.document_id,
            page_number=page.page_number,
            status=PageStatus(page.status),
            method=ExtractionMethod(page.method) if page.method else None,
            ocr_confidence=float(page.ocr_confidence) if page.ocr_confidence is not None else None,
            low_quality=page.low_quality,
            text_content=page.text_content,
            image_url=image_url,
            sheet_name=page.sheet_name,
            metadata=page.metadata_json,
            error_code=page.error_code,
            duration_ms=page.duration_ms,
        )

    def get_page_image(self, document_id: UUID, page_number: int) -> bytes:
        """Return rendered PNG bytes for a 1-based PDF or image/TIFF page."""
        doc = self._repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )
        page = self._repo.get_page(document_id, page_number)
        if page is None:
            raise PageNotFoundError(
                f"Page {page_number} of document {document_id} was not found.",
                details={"document_id": str(document_id), "page_number": page_number},
            )
        if (
            page.method == ExtractionMethod.SPREADSHEET.value
            or doc.mime_type in SPREADSHEET_MIME_TYPES
        ):
            raise ValidationError(
                "Spreadsheet documents do not have rendered page images.",
                details={"document_id": str(document_id), "page_number": page_number},
            )

        if page.image_path:
            cached_path = Path(page.image_path)
            if cached_path.is_file():
                return cached_path.read_bytes()

        try:
            return render_page_png(doc.storage_path, page_number)
        except PipelineUnsupportedTypeError as exc:
            raise ValidationError(
                exc.message,
                details={"document_id": str(document_id), "page_number": page_number},
            ) from exc
        except (IndexError, FileNotFoundError) as exc:
            raise PageNotFoundError(
                f"Page image {page_number} of document {document_id} was not found.",
                details={"document_id": str(document_id), "page_number": page_number},
            ) from exc

    def get_review_queue(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        sort: str = "created_at:asc",
    ) -> ReviewQueueResponse:
        """Return paginated documents in needs_review status with top validation issues."""
        rows, total = self._repo.list_review_queue(limit=limit, offset=offset, sort=sort)
        items = [
            ReviewQueueItem(
                id=row.document.id,
                filename=row.document.filename,
                supplier_name=row.supplier_name,
                invoice_number=row.invoice_number,
                invoice_date=row.invoice_date,
                total=row.total,
                currency=row.currency,
                error_issue_count=row.error_issue_count,
                warning_issue_count=row.warning_issue_count,
                top_issues=[
                    ValidationIssueSchema.model_validate(issue) for issue in row.top_issues
                ],
                created_at=row.document.created_at,
            )
            for row in rows
        ]
        return ReviewQueueResponse(items=items, total=total, limit=limit, offset=offset)

    def reprocess_document(self, document_id: UUID) -> ReprocessResponse:
        """Re-enqueue a failed document (failed -> queued)."""
        doc = self._repo.get_by_id(document_id)
        if doc is None:
            raise DocumentNotFoundError(
                f"Document {document_id} was not found.",
                details={"document_id": str(document_id)},
            )
        if doc.status != DocumentStatus.FAILED.value:
            raise InvalidStateTransitionError(
                f"Document {document_id} is in status '{doc.status}'; only 'failed' documents "
                "can be reprocessed.",
                details={"document_id": str(document_id), "status": doc.status},
            )

        doc.pages_done = 0
        DocumentStateMachine.transition(
            self._db,
            doc,
            DocumentStatus.QUEUED,
            stage="reprocess_enqueue",
        )
        self._db.commit()
        self._db.refresh(doc)

        task_id = self._enqueue_fn(doc.id)
        return ReprocessResponse(
            id=doc.id,
            status=DocumentStatus(doc.status),
            task_id=task_id,
        )

    def reprocess_failed(self, document_ids: list[UUID] | None = None) -> BulkReprocessResponse:
        """Re-enqueue all failed documents (or a selected subset)."""
        failed_docs = self._repo.list_failed(document_ids=document_ids)
        enqueued_ids: list[UUID] = []

        for doc in failed_docs:
            doc.pages_done = 0
            DocumentStateMachine.transition(
                self._db,
                doc,
                DocumentStatus.QUEUED,
                stage="bulk_reprocess_enqueue",
            )
            self._db.commit()
            self._enqueue_fn(doc.id)
            enqueued_ids.append(doc.id)

        return BulkReprocessResponse(
            enqueued_count=len(enqueued_ids),
            document_ids=enqueued_ids,
        )
