"""Idempotent Celery background tasks for document processing and 1000-page PDF fan-out."""

import logging
import os
from typing import Any
from uuid import UUID

from celery import chord, group

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.schemas.common import DocumentStatus
from app.core.state_machine import DocumentStateMachine
from app.db.repositories.documents import DocumentRepository
from app.db.session import create_session
from app.extraction import LLMInvalidOutputError
from app.pipeline import PipelineError
from app.services.celery_app import celery_app
from app.services.processing_service import ProcessingService

logger = logging.getLogger(__name__)

_DEFAULT_PDF_PARALLEL_THRESHOLD = 4


def _mark_failed(document_id: UUID, error_code: str, error_message: str) -> None:
    """Safely transition a document to failed in a fresh session."""
    db = create_session()
    try:
        repo = DocumentRepository(db)
        doc = repo.get_by_id(document_id)
        if doc is None or doc.status == DocumentStatus.FAILED.value:
            return
        if DocumentStateMachine.can_transition(DocumentStatus(doc.status), DocumentStatus.FAILED):
            DocumentStateMachine.transition(
                db,
                doc,
                DocumentStatus.FAILED,
                stage="worker_failed",
                error_code=error_code,
                error_message=error_message[:500],
            )
            db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "Failed to mark document as failed", extra={"document_id": str(document_id)}
        )
    finally:
        db.close()


def _should_use_chord(task: Any, document_type: str, page_count: int) -> bool:
    """Use Celery group/chord for multi-page PDFs only when running on active workers."""
    if document_type != "pdf":
        return False
    threshold = max(
        1, int(os.getenv("PDF_PARALLEL_THRESHOLD", str(_DEFAULT_PDF_PARALLEL_THRESHOLD)))
    )
    if page_count < threshold:
        return False
    req = getattr(task, "request", None)
    if getattr(req, "is_eager", False) or getattr(req, "called_directly", False):
        return False
    return not bool(celery_app.conf.task_always_eager)


@celery_app.task(
    name="app.services.worker_tasks.mark_document_failed_task",
    acks_late=True,
)
def mark_document_failed_task(
    request: Any,
    exc: Any,
    traceback: Any,
    document_id: str,
) -> dict[str, Any]:
    """Chord error callback marking a document failed if a subtask crashes."""
    del request, traceback
    doc_uuid = UUID(document_id)
    code = getattr(exc, "code", "PROCESSING_ERROR")
    message = getattr(exc, "message", None) or str(exc) or "Background processing failed."
    _mark_failed(doc_uuid, str(code), str(message))
    return {"document_id": document_id, "status": DocumentStatus.FAILED.value, "error": str(code)}


@celery_app.task(
    bind=True,
    name="app.services.worker_tasks.process_pdf_page_task",
    max_retries=3,
    acks_late=True,
)
def process_pdf_page_task(self: Any, document_id: str, page_number: int) -> dict[str, Any]:
    """Process one 1-based PDF page in isolation and update pages_done atomically."""
    doc_uuid = UUID(document_id)
    settings = get_settings()
    db = create_session()
    try:
        service = ProcessingService(db, settings)
        return service.process_single_pdf_page(doc_uuid, page_number)
    except PipelineError as exc:
        db.rollback()
        _mark_failed(doc_uuid, exc.code, exc.message)
        raise
    except Exception as exc:
        db.rollback()
        retry_count = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
        if retry_count >= int(self.max_retries):
            _mark_failed(
                doc_uuid,
                "PROCESSING_ERROR",
                f"Page {page_number} failed after retries: {type(exc).__name__}",
            )
            raise
        countdown = 5 * (2**retry_count)
        logger.warning(
            "Retrying process_pdf_page_task",
            extra={
                "document_id": document_id,
                "page_number": page_number,
                "retry": retry_count + 1,
                "countdown_sec": countdown,
                "error_type": type(exc).__name__,
            },
        )
        raise self.retry(exc=exc, countdown=countdown) from exc
    finally:
        db.close()


@celery_app.task(
    bind=True,
    name="app.services.worker_tasks.finalize_document_task",
    max_retries=3,
    acks_late=True,
)
def finalize_document_task(
    self: Any,
    page_results: list[dict[str, Any]] | None,
    document_id: str,
) -> dict[str, Any]:
    """Chord callback running extraction, validation, and chunk indexing."""
    del page_results
    doc_uuid = UUID(document_id)
    settings = get_settings()
    db = create_session()
    try:
        service = ProcessingService(db, settings)
        return service.finalize_document_processing(doc_uuid)
    except (PipelineError, LLMInvalidOutputError, AppError) as exc:
        db.rollback()
        _mark_failed(doc_uuid, exc.code, exc.message)
        return {
            "document_id": document_id,
            "status": DocumentStatus.FAILED.value,
            "error": exc.code,
        }
    except Exception as exc:
        db.rollback()
        retry_count = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
        if retry_count >= int(self.max_retries):
            _mark_failed(
                doc_uuid,
                "PROCESSING_ERROR",
                f"Finalization failed after retries: {type(exc).__name__}",
            )
            return {
                "document_id": document_id,
                "status": DocumentStatus.FAILED.value,
                "error": "PROCESSING_ERROR",
            }
        countdown = 5 * (2**retry_count)
        logger.warning(
            "Retrying finalize_document_task",
            extra={
                "document_id": document_id,
                "retry": retry_count + 1,
                "countdown_sec": countdown,
                "error_type": type(exc).__name__,
            },
        )
        raise self.retry(exc=exc, countdown=countdown) from exc
    finally:
        db.close()


@celery_app.task(
    bind=True,
    name="app.services.worker_tasks.process_document_task",
    max_retries=3,
    acks_late=True,
)
def process_document_task(self: Any, document_id: str) -> dict[str, Any]:
    """Claim and orchestrate processing for a queued document with bounded retries."""
    doc_uuid = UUID(document_id)
    settings = get_settings()
    db = create_session()
    req = getattr(self, "request", None)
    task_id = str(req.id) if getattr(req, "id", None) is not None else None
    attempt = int(getattr(req, "retries", 0) or 0) + 1

    try:
        service = ProcessingService(db, settings)
        plan = service.prepare_document_for_processing(
            doc_uuid,
            task_id=task_id,
            attempt=attempt,
        )
        if plan is None:
            repo = DocumentRepository(db)
            doc = repo.get_by_id(doc_uuid)
            if doc is None:
                logger.warning(
                    "Document not found in worker task",
                    extra={"document_id": document_id},
                )
                return {"document_id": document_id, "status": "not_found"}
            return {"document_id": document_id, "status": doc.status, "skipped": True}

        if _should_use_chord(self, plan.document_type, plan.page_count):
            page_group = group(
                process_pdf_page_task.s(document_id, page_no)
                for page_no in range(1, plan.page_count + 1)
            )
            callback = finalize_document_task.s(document_id).on_error(
                mark_document_failed_task.s(document_id)
            )
            chord_res = chord(page_group, callback).apply_async()
            return {
                "document_id": document_id,
                "status": DocumentStatus.PROCESSING.value,
                "dispatched": "chord",
                "chord_id": str(chord_res.id),
                "pages_total": plan.page_count,
            }

        service.ingest_inline(plan)
        return service.finalize_document_processing(doc_uuid)

    except (PipelineError, LLMInvalidOutputError, AppError) as exc:
        db.rollback()
        _mark_failed(doc_uuid, exc.code, exc.message)
        return {
            "document_id": document_id,
            "status": DocumentStatus.FAILED.value,
            "error": exc.code,
        }
    except Exception as exc:
        db.rollback()
        retry_count = int(getattr(req, "retries", 0) or 0)
        if retry_count >= int(self.max_retries):
            _mark_failed(
                doc_uuid,
                "PROCESSING_ERROR",
                f"Worker failed after retries: {type(exc).__name__}",
            )
            return {
                "document_id": document_id,
                "status": DocumentStatus.FAILED.value,
                "error": "PROCESSING_ERROR",
            }
        countdown = 5 * (2**retry_count)
        logger.warning(
            "Retrying process_document_task",
            extra={
                "document_id": document_id,
                "retry": retry_count + 1,
                "countdown_sec": countdown,
                "error_type": type(exc).__name__,
            },
        )
        raise self.retry(exc=exc, countdown=countdown) from exc
    finally:
        db.close()
