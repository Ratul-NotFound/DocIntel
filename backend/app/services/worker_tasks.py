"""Idempotent Celery background tasks for document processing."""

import logging
from typing import Any
from uuid import UUID

from app.core.exceptions import AppError
from app.core.schemas.common import DocumentStatus
from app.core.state_machine import DocumentStateMachine
from app.db.repositories.documents import DocumentRepository
from app.db.session import create_session
from app.services.celery_app import celery_app

logger = logging.getLogger(__name__)

_TERMINAL_OR_ACTIVE_DONE_STATUSES = frozenset(
    {
        DocumentStatus.EXTRACTED.value,
        DocumentStatus.VALIDATED.value,
        DocumentStatus.NEEDS_REVIEW.value,
        DocumentStatus.APPROVED.value,
    }
)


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


@celery_app.task(
    bind=True,
    name="app.services.worker_tasks.process_document_task",
    max_retries=3,
    acks_late=True,
)
def process_document_task(self: Any, document_id: str) -> dict[str, Any]:
    """Claim and orchestrate processing for a queued document with bounded retries."""
    doc_uuid = UUID(document_id)
    db = create_session()
    try:
        repo = DocumentRepository(db)
        doc = repo.get_by_id(doc_uuid)
        if doc is None:
            logger.warning("Document not found in worker task", extra={"document_id": document_id})
            return {"document_id": document_id, "status": "not_found"}

        if doc.status in _TERMINAL_OR_ACTIVE_DONE_STATUSES:
            return {"document_id": document_id, "status": doc.status, "skipped": True}

        if doc.status == DocumentStatus.FAILED.value:
            return {"document_id": document_id, "status": doc.status, "skipped": True}

        if doc.status == DocumentStatus.QUEUED.value:
            DocumentStateMachine.transition(
                db,
                doc,
                DocumentStatus.PROCESSING,
                stage="worker_claim",
                details={"task_id": str(self.request.id), "attempt": self.request.retries + 1},
            )
            db.commit()

        # P0 foundation hook: P3 wires A2 ingestion + A3 extraction/validation/search here.
        DocumentStateMachine.record_event(
            db,
            doc,
            stage="pipeline_dispatch",
            details={"task_id": str(self.request.id), "mode": "p0_foundation"},
        )
        db.commit()
        return {"document_id": document_id, "status": doc.status}

    except AppError as exc:
        db.rollback()
        _mark_failed(doc_uuid, exc.code, exc.message)
        return {
            "document_id": document_id,
            "status": DocumentStatus.FAILED.value,
            "error": exc.code,
        }
    except Exception as exc:
        db.rollback()
        retry_count = int(getattr(self.request, "retries", 0))
        if retry_count >= int(self.max_retries):
            _mark_failed(
                doc_uuid, "PROCESSING_ERROR", f"Worker failed after retries: {type(exc).__name__}"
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
